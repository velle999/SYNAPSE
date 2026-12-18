"""jobs.py — every unattended run: what it was asked, what it did, how it ended.

One row per job in `jobs`, and a line per thing that happened in
`job_events`: each tool it ran, each action it was refused, and why it
stopped. `vibe jobs` reads them; the cost of a job is the spend ledger's rows
under the same id (spend.job_total), so the two never disagree about money.

Statuses:

  running   started and not finished — or the process died; `state()` tells
            the two apart by its pid
  done      answered
  stopped   a spending limit ended it before it finished, or a person
            stopped it (`/stop` in the chat app, `systemctl --user stop`)
  failed    an error ended it (no key, a provider down, a crash)
  skipped   it did not start: a game is running and the backend is the local
            model synui has stopped for it

`origin` says where a job came from when that is not a routine: `chat` for a
task sent from the chat app (vibe/channel.py), `window` for a workflow run
with /flow run, `handoff` for one a workflow handed on.

A workflow run (vibe/flows.py) has `flow` set; its steps are its children,
`<job>.<n>`, with `agent` the member who did each.

`ratings` holds what the person said of a finished job — `up` (nailed it) or
`down` (missed) — and the agents it credits. XP is worked out from it
(vibe/xp.py); nothing keeps a running total.

`lessons` is what those ratings, and the corrections typed after a piece of
work, taught: one per job, plus the person's standing rules (job NULL). Later
turns are briefed with them (vibe/learn.py); a `briefed` event says which.

A crew dispatch (vibe/crew.py) is a job too: id `<parent>.<n>`, `agent` the
member, `parent` the job or chat turn that sent it. A member given a task
directly (`vibe run --agent`, a routine with an agent) has `agent` and no
parent.

⚠ Connections are per call and short-lived — the store.py rule. A timer can
start two routines in the same second, and the window reads this while they
run.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    routine TEXT,
    task TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    mode TEXT,
    status TEXT NOT NULL,
    started DATETIME DEFAULT (datetime('now','localtime')),
    ended DATETIME,
    result TEXT,
    error TEXT,
    pid INTEGER,
    agent TEXT,
    parent TEXT,
    origin TEXT,
    flow TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_routine ON jobs(routine);
CREATE INDEX IF NOT EXISTS idx_jobs_started ON jobs(started);
CREATE TABLE IF NOT EXISTS job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT NOT NULL,
    at DATETIME DEFAULT (datetime('now','localtime')),
    kind TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_job ON job_events(job);
CREATE TABLE IF NOT EXISTS ratings (
    job TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    agents TEXT NOT NULL,
    at DATETIME DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job TEXT,
    verdict TEXT NOT NULL,
    words TEXT NOT NULL DEFAULT '[]',
    task TEXT,
    tools TEXT,
    agents TEXT,
    at DATETIME DEFAULT (datetime('now','localtime')),
    updated DATETIME DEFAULT (datetime('now','localtime')),
    used INTEGER NOT NULL DEFAULT 0,
    last_used DATETIME,
    prev TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_lessons_job ON lessons(job) WHERE job IS NOT NULL;
"""

STATUSES = ("running", "done", "stopped", "failed", "skipped")

# Columns added after the table first shipped, for a jobs.db made before them.
_ADDED = (("agent", "TEXT"), ("parent", "TEXT"), ("origin", "TEXT"),
          ("flow", "TEXT"))


def db_path() -> Path:
    """VIBE_JOBS_DB overrides it — the tests run against a scratch file."""
    env = os.environ.get("VIBE_JOBS_DB")
    if env:
        return Path(env)
    from vibe.store import data_dir
    return data_dir() / "jobs.db"


@contextmanager
def _db():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(SCHEMA)
        have = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
        for col, typ in _ADDED:
            if col not in have:
                con.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
        yield con
        con.commit()
    finally:
        con.close()


def create(job: str, task: str, *, routine: str = "", provider: str = "",
           model: str = "", mode: str = "", agent: str = "",
           parent: str = "", origin: str = "", flow: str = "") -> None:
    with _db() as con:
        con.execute("INSERT INTO jobs (id, routine, task, provider, model, mode,"
                    " status, pid, agent, parent, origin, flow)"
                    " VALUES (?,?,?,?,?,?, 'running', ?,?,?,?,?)",
                    (job, routine or None, task, provider, model, mode,
                     os.getpid(), agent or None, parent or None, origin or None,
                     flow or None))


def finish(job: str, status: str, result: str = "", error: str = "") -> None:
    assert status in STATUSES
    with _db() as con:
        con.execute("UPDATE jobs SET status = ?, result = ?, error = ?,"
                    " ended = datetime('now','localtime') WHERE id = ?",
                    (status, result or None, error or None, job))


def event(job: str, kind: str, detail: str = "") -> None:
    """One line in a job's log. ⚠ Never raises: a log that cannot be written
    must not end a run that is otherwise going fine."""
    try:
        with _db() as con:
            con.execute("INSERT INTO job_events (job, kind, detail) VALUES (?,?,?)",
                        (job, kind, detail[:2000]))
    except sqlite3.Error:
        pass


def _alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError):
        return True
    return True


def state(row) -> str:
    """The status to SHOW: a `running` row whose process is gone is `lost`."""
    if row["status"] == "running" and not _alive(row["pid"]):
        return "lost"
    return row["status"]


def short(job: str) -> str:
    """The id as `vibe jobs` prints it: 8 characters, and a crew dispatch's
    number after them — `1a2b3c4d.2`."""
    head, dot, n = job.partition(".")
    return head[:8] + (f".{n}" if dot else "")


def get(prefix: str):
    """The job `prefix` names, or None (also when ambiguous): a whole id, the
    start of one, or a dispatch as `short()` prints it (`1a2b3c4d.2`).

    ⚠ A PLAIN PREFIX NAMES A TOP-LEVEL JOB. Every dispatch's id begins with
    its parent's, so without this `vibe jobs show 1a2b3c4d` would match the
    run and its whole crew, and answer nothing."""
    prefix = prefix.strip()
    if not prefix:
        return None
    with _db() as con:
        row = con.execute("SELECT * FROM jobs WHERE id = ?", (prefix,)).fetchone()
        if row is not None:
            return row
        head, dot, n = prefix.partition(".")
        if dot:
            rows = con.execute(
                "SELECT * FROM jobs WHERE substr(id, 1, ?) = ?"
                " AND substr(id, instr(id, '.') + 1) = ?",
                (len(head), head, n)).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM jobs WHERE substr(id, 1, ?) = ? AND instr(id, '.') = 0",
                (len(prefix), prefix)).fetchall()
    return rows[0] if len(rows) == 1 else None


def children(job: str) -> list:
    """The crew dispatches a job made, in order."""
    with _db() as con:
        return con.execute("SELECT * FROM jobs WHERE parent = ?"
                           " ORDER BY started, rowid", (job,)).fetchall()


def under(job: str) -> list:
    """Every job below `job` — its dispatches and workflow steps, nested ones
    included (`<job>.<n>`, `<job>.<n>.<m>`), in order. Not a hand-off: that is
    a run of its own, with an id of its own."""
    with _db() as con:
        return con.execute("SELECT * FROM jobs WHERE substr(id, 1, ?) = ?"
                           " ORDER BY started, rowid",
                           (len(job) + 1, job + ".")).fetchall()


def ran_tools(job: str) -> bool:
    """True when `job` ran at least one tool."""
    with _db() as con:
        return con.execute("SELECT 1 FROM job_events WHERE job = ? AND kind = 'tool'"
                           " LIMIT 1", (job,)).fetchone() is not None


def recent(n: int = 20, routine: str = "", agent: str = "", flow: str = "") -> list:
    with _db() as con:
        if flow:
            return con.execute("SELECT * FROM jobs WHERE flow = ?"
                               " ORDER BY started DESC, rowid DESC LIMIT ?",
                               (flow, int(n))).fetchall()
        if agent:
            return con.execute("SELECT * FROM jobs WHERE agent = ?"
                               " ORDER BY started DESC, rowid DESC LIMIT ?",
                               (agent, int(n))).fetchall()
        if routine:
            return con.execute("SELECT * FROM jobs WHERE routine = ?"
                               " ORDER BY started DESC, rowid DESC LIMIT ?",
                               (routine, int(n))).fetchall()
        return con.execute("SELECT * FROM jobs ORDER BY started DESC, rowid DESC"
                           " LIMIT ?", (int(n),)).fetchall()


def last_for(routine: str):
    rows = recent(1, routine)
    return rows[0] if rows else None


def events(job: str) -> list:
    with _db() as con:
        return con.execute("SELECT at, kind, detail FROM job_events WHERE job = ?"
                           " ORDER BY id", (job,)).fetchall()


_BODIES = ("content", "old_string", "new_string")
_FIELD = re.compile(r'"(\w+)":\s*(?:"((?:[^"\\]|\\.)*)|(-?\d+(?:\.\d+)?))')


def _args_of(text: str) -> dict:
    """A `declined` event's arguments. runner.py and crew.py cut the JSON at
    400 characters, so a long command or file is not valid JSON: what can be
    read of each field is kept."""
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else {}
    except ValueError:
        pass
    out = {}
    for k, s, n in _FIELD.findall(text or ""):
        if k in out or k in _BODIES:
            continue        # a body cut short would be counted wrong
        if n and not s:
            out[k] = n
            continue
        try:
            out[k] = json.loads(f'"{s}"')
        except ValueError:
            out[k] = s
    return out


def declined(job: str) -> list[dict]:
    """What a job was not allowed to do — its own actions and its crew's or
    steps' — oldest first: [{"job", "tool", "args", "says"}], `says` the ask
    in a sentence (vibe/asking.py). From the `declined` events runner.py and
    crew.py write as "TOOL {json}"."""
    from vibe import asking
    with _db() as con:
        rows = con.execute(
            "SELECT job, detail FROM job_events WHERE kind = 'declined' AND"
            " (job = ? OR substr(job, 1, ?) = ?) ORDER BY id",
            (job, len(job) + 1, job + ".")).fetchall()
    out = []
    for j, detail in rows:
        tool, _, rest = (detail or "").partition(" ")
        args = _args_of(rest)
        out.append({"job": j, "tool": tool, "args": args, "says": asking.wants(tool, args)})
    return out


def pictures(job: str) -> list[dict]:
    """The pictures a job drew or showed — its own and its crew's or steps' —
    oldest first, as vibe/pictures.py keeps them; one that has since been
    cleared away is left out. From the `picture` events runner.py writes."""
    from vibe import pictures as pics
    with _db() as con:
        rows = con.execute(
            "SELECT detail FROM job_events WHERE kind = 'picture' AND"
            " (job = ? OR substr(job, 1, ?) = ?) ORDER BY id",
            (job, len(job) + 1, job + ".")).fetchall()
    out, seen = [], set()
    for (pid,) in rows:
        if pid in seen:
            continue
        seen.add(pid)
        meta = pics.get(pid or "")
        if meta is not None:
            out.append(meta)
    return out


def declined_line(items: list[dict], *, keep: int = 5, bullet: str = "• ") -> str:
    """The declined actions as lines, the first `keep` of them and how many
    more."""
    lines = [bullet + d["says"] for d in items[:keep]]
    if len(items) > keep:
        lines.append(f"{bullet}and {len(items) - keep} more")
    return "\n".join(lines)


def not_allowed(n: int) -> str:
    return f"{n} action{'' if n == 1 else 's'} not allowed"
