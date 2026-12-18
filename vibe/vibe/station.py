"""station.py — who on the crew is working right now, and on what.

`snapshot()` is everything a picture of the crew at work needs, read off the
job ledger and nothing else: chibi polls it about once a second (through her
assistant_bridge) and draws her crew around her from it; `vibe station` prints
it.

⛔ ONLY WHAT THE LEDGER PROVES. An agent is shown working when its job's row
says running AND that row's process is alive; its tool is the last `tool`
event of that job; it is waiting on the person between an `ask` event and the
`answered` after it (llm.VibeModel._gate writes both). When nothing is shown,
nothing is running. A chat turn in the window or the terminal has no row, so
it is not shown — unless it handed work to the crew, whose rows prove the turn
is still going.

⛔ READ-ONLY, ALWAYS. chibi calls this from another program, as often as she
draws: it must never create jobs.db, never migrate it, never hold a lock a
run is waiting on. The connection is opened `mode=ro`, a ledger that does not
exist yet is an empty snapshot, and every failure is one too — a picture is
not worth an exception in the program drawing it.

The snapshot (plain data; `v` changes only if a field changes meaning):

  {"v": 1, "now": epoch,
   "working": [{"agent", "job", "head", "task", "since", "tool", "asking",
                "flow", "origin", "routine"}],
   "finished": [{"job", "agents", "task", "status", "ended", "rateable",
                 "declined"}],
   "agents": {name: {"xp", "level", "start", "next", "up", "down", "streak"}},
   "you": {"xp", "level", "start", "next"},
   "ratings": [{"job", "verdict", "at", "agents"}],
   "lessons": [{"id", "updated", "agents", "tone", "text"}]}

`finished` is top-level jobs that ended in the last FINISHED_WINDOW seconds;
`ratings` the last few, newest last — a watcher that remembers which it has
seen can tell a new rating, and work out what it gave, from `agents`.
`lessons` is the last few lessons changed (vibe/learn.py), newest last: a
new (id, updated) pair is something just learned.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os
import sqlite3
import time

FINISHED_WINDOW = 600
RATINGS_KEPT = 5
LESSONS_KEPT = 3


def _epoch(stamp) -> float:
    """jobs.db's local `YYYY-MM-DD HH:MM:SS` as seconds since the epoch."""
    try:
        return time.mktime(time.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S"))
    except (TypeError, ValueError):
        return 0.0


def _alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError, OSError):
        return True
    return True


def _connect():
    from vibe import jobs
    path = jobs.db_path()
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)
    con.row_factory = sqlite3.Row
    return con


def empty() -> dict:
    from vibe import xp
    return {"v": 1, "now": time.time(), "working": [], "finished": [], "agents": {},
            "you": xp.total({}), "ratings": [], "lessons": []}


def snapshot() -> dict:
    try:
        con = _connect()
    except sqlite3.Error:
        return empty()
    if con is None:
        return empty()
    try:
        return _read(con)
    except sqlite3.Error:
        return empty()
    finally:
        con.close()


def _read(con) -> dict:
    from vibe import xp
    out = empty()
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}

    def col(row, name):
        return row[name] if name in cols else None

    running = [r for r in con.execute("SELECT * FROM jobs WHERE status = 'running'"
                                      " ORDER BY started, rowid")
               if _alive(r["pid"])]
    have = {r["id"] for r in running}
    heads_seen = set()
    for r in running:
        jid = r["id"]
        head = jid.split(".")[0]
        if "." in jid and head not in have and head not in heads_seen:
            # A chat turn that handed work on: its dispatch's row proves it.
            heads_seen.add(head)
            out["working"].append({"agent": xp.ASSISTANT, "job": head, "head": head,
                                   "task": "", "since": _epoch(r["started"]), "tool":
                                   "dispatch", "asking": False, "flow": "",
                                   "origin": "window", "routine": ""})
        if col(r, "flow") and not col(r, "agent"):
            continue                       # a workflow's run: its steps work
        ev = con.execute("SELECT kind, detail FROM job_events WHERE job = ? AND kind IN"
                         " ('tool', 'ask', 'answered') ORDER BY id DESC LIMIT 6",
                         (jid,)).fetchall()
        tool = next(((e["detail"] or "").split(" ")[0] for e in ev if e["kind"] == "tool"), "")
        asking = bool(ev) and ev[0]["kind"] == "ask"
        if asking:
            tool = ev[0]["detail"] or tool
        out["working"].append({
            "agent": xp._who(col(r, "agent")), "job": jid, "head": head,
            "task": " ".join((r["task"] or "").split())[:200],
            "since": _epoch(r["started"]), "tool": tool, "asking": asking,
            "flow": col(r, "flow") or "", "origin": col(r, "origin") or "",
            "routine": r["routine"] or ""})

    since = time.strftime("%Y-%m-%d %H:%M:%S",
                          time.localtime(time.time() - FINISHED_WINDOW))
    for r in con.execute("SELECT * FROM jobs WHERE ended >= ? AND instr(id, '.') = 0"
                         " AND status != 'running' ORDER BY ended, rowid", (since,)):
        kids = con.execute("SELECT agent FROM jobs WHERE substr(id, 1, ?) = ?"
                           " AND status = 'done' AND agent IS NOT NULL ORDER BY started,"
                           " rowid", (len(r["id"]) + 1, r["id"] + ".")).fetchall()
        agents = []
        if not col(r, "flow") and r["status"] == "done":
            tools = con.execute("SELECT 1 FROM job_events WHERE job = ? AND kind = 'tool'"
                                " LIMIT 1", (r["id"],)).fetchone()
            if kids or tools:
                agents.append(xp._who(col(r, "agent")))
        for k in kids:
            name = xp._who(k["agent"])
            if name not in agents:
                agents.append(name)
        # What it was not allowed to do, its crew's and steps' included: a
        # run that finished like that is not drawn as a plain "done".
        refused = con.execute("SELECT COUNT(*) FROM job_events WHERE kind = 'declined'"
                              " AND (job = ? OR substr(job, 1, ?) = ?)",
                              (r["id"], len(r["id"]) + 1, r["id"] + ".")).fetchone()[0]
        out["finished"].append({"job": r["id"], "agents": agents,
                                "task": " ".join((r["task"] or "").split())[:200],
                                "status": r["status"], "ended": _epoch(r["ended"]),
                                "rateable": bool(agents), "declined": int(refused or 0)})

    have_ratings = con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                               " AND name = 'ratings'").fetchone()
    if have_ratings:
        rows = con.execute("SELECT job, verdict, agents, at FROM ratings"
                           " ORDER BY at, rowid").fetchall()
        t = xp.tally(rows)
        out["agents"] = {k: {f: v[f] for f in ("xp", "level", "start", "next", "up",
                                                  "down", "streak")} for k, v in t.items()}
        y = xp.total(t)
        out["you"] = {f: y[f] for f in ("xp", "level", "start", "next")}
        out["ratings"] = [{"job": r["job"], "verdict": r["verdict"], "at": r["at"],
                           "agents": r["agents"].split()} for r in rows[-RATINGS_KEPT:]]
    # ⚠ A LEDGER FROM BEFORE vibe 59 HAS NO `lessons`, and this never makes
    # one (read-only): no table is no lessons, not an empty picture.
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                   " AND name = 'lessons'").fetchone():
        from vibe import learn
        rows = con.execute("SELECT * FROM lessons ORDER BY updated DESC, id DESC"
                           " LIMIT ?", (LESSONS_KEPT,)).fetchall()
        for r in reversed(rows):
            ls = learn._row(r)
            out["lessons"].append({"id": ls["id"], "updated": ls["updated"],
                                   "agents": ls["agents"], **learn.show(ls)})
    out["now"] = time.time()
    return out


# ── vibe station ────────────────────────────────────────────────────────────

USAGE = """usage: vibe station             who on the crew is working now, and on what
       vibe station --json      the same, as the JSON chibi reads"""


def _clock(secs: float) -> str:
    secs = max(0, int(secs))
    return f"{secs // 60}:{secs % 60:02d}" if secs < 3600 else \
        f"{secs // 3600}h{secs % 3600 // 60:02d}"


def verb_station(argv: list[str]) -> int:
    import json
    from vibe import jobs
    if argv[:1] in (["-h"], ["--help"], ["help"]):
        print(USAGE)
        return 0
    s = snapshot()
    if argv[:1] == ["--json"]:
        print(json.dumps(s, ensure_ascii=False))
        return 0
    if argv:
        print(USAGE)
        return 2
    lv = s["agents"]
    if not s["working"]:
        print("Nobody is working.")
    for w in s["working"]:
        e = lv.get(w["agent"])
        what = ("waiting for your answer on " + w["tool"]) if w["asking"] else \
            (w["tool"] or "thinking")
        print(f"  {w['agent']:<14} {('lv ' + str(e['level'])) if e else 'lv 1':<6} "
              f"{_clock(s['now'] - w['since']):>6}  {what:<28} "
              f"{jobs.short(w['job'])}  {w['task'][:40]}")
    done = [f for f in s["finished"] if f["status"] != "running"][-5:]
    if done:
        print("\nLately")
        for f in done:
            ago = _clock(s["now"] - f["ended"])
            print(f"  {jobs.short(f['job']):<10} {f['status']:<8} {ago:>6} ago  "
                  f"{', '.join(f['agents']) or '-':<24} {f['task'][:40]}"
                  + (f"  [{jobs.not_allowed(f['declined'])}]" if f.get("declined") else ""))
    return 0
