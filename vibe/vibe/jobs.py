"""jobs.py — every unattended run: what it was asked, what it did, how it ended.

One row per job in `jobs`, and a line per thing that happened in
`job_events`: each tool it ran, each action it was refused, and why it
stopped. `vibe jobs` reads them; the cost of a job is the spend ledger's rows
under the same id (spend.job_total), so the two never disagree about money.

Statuses:

  running   started and not finished — or the process died; `state()` tells
            the two apart by its pid
  done      answered
  stopped   a spending limit ended it before it finished
  failed    an error ended it (no key, a provider down, a crash)
  skipped   it did not start: a game is running and the backend is the local
            model synui has stopped for it

⚠ Connections are per call and short-lived — the store.py rule. A timer can
start two routines in the same second, and the window reads this while they
run.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os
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
    pid INTEGER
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
"""

STATUSES = ("running", "done", "stopped", "failed", "skipped")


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
        yield con
        con.commit()
    finally:
        con.close()


def create(job: str, task: str, *, routine: str = "", provider: str = "",
           model: str = "", mode: str = "") -> None:
    with _db() as con:
        con.execute("INSERT INTO jobs (id, routine, task, provider, model, mode,"
                    " status, pid) VALUES (?,?,?,?,?,?, 'running', ?)",
                    (job, routine or None, task, provider, model, mode, os.getpid()))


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


def get(prefix: str):
    """The job whose id starts with `prefix`, or None (also when ambiguous)."""
    with _db() as con:
        rows = con.execute("SELECT * FROM jobs WHERE id LIKE ? ORDER BY started DESC",
                           (prefix + "%",)).fetchall()
    return rows[0] if len(rows) == 1 else None


def recent(n: int = 20, routine: str = "") -> list:
    with _db() as con:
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
