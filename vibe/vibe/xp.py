"""xp.py — experience: what the person said of the crew's work, added up.

XP comes from ONE place: a rating of finished work. After a job that did real
work — ran a tool, or handed work to the crew — the person can say NAILED IT
(▲, `up`) or MISSED (▼, `down`).

  ▲  every agent that provably did part of it gets BASE (25) XP, plus a trust
     bonus of BONUS_STEP (5) for each ▲ in a row it had before, at most
     BONUS_CAP (50) a verdict.
  ▼  nothing given and nothing taken; it ends that agent's run of ▲s.

XP never scales with how many tools ran or what was spent, and there is no
way to add it by hand: a level means work the person was pleased with, or it
means nothing.

⚠ WHO DID PART OF IT comes from the ledger (vibe/jobs.py), never from what a
model says it did:
  - the job's own agent — its crew member, or `assistant` — when the job
    finished and ran a tool or handed work on. A workflow's run has no agent
    of its own: its steps did the work.
  - every dispatch and workflow step under it (`<job>.<n>…`) that finished.
A chat turn in the window or the terminal has no ledger row; the window knows
whether the turn ran a tool, and says so with `assistant=True`. A workflow's
planner works on the run's own backend, so it counts as `assistant`.

Levels: level L needs 25·L·(L−1) XP — 50 for level 2, 150 for 3, 300 for 4,
500 for 5, 2,250 for 10. A level unlocks nothing. `you()` is every agent's XP
added up: the person's own level.

⚠ NOTHING STORES A TOTAL. jobs.db's `ratings` holds one verdict per job and
the agents it credits; every number here is worked out from those rows, so a
changed verdict (rating a job again) can never leave a total behind it.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

BASE = 25
BONUS_STEP = 5
BONUS_CAP = 50
UP, DOWN = "up", "down"
ASSISTANT = "assistant"
_AS_ASSISTANT = {"", "assistant", "planner"}

# What a person may type for each verdict.
VERDICTS = {"up": UP, "nailed": UP, "nailed-it": UP, "yes": UP, "+": UP, "▲": UP,
            "good": UP, "down": DOWN, "missed": DOWN, "no": DOWN, "-": DOWN,
            "▼": DOWN, "bad": DOWN}


class XPError(ValueError):
    pass


def need(level: int) -> int:
    """The total XP level `level` starts at."""
    return 25 * level * (level - 1)


def level_of(xp: int) -> int:
    level = 1
    while need(level + 1) <= xp:
        level += 1
    return level


def _who(name) -> str:
    name = (name or "").strip()
    return ASSISTANT if name in _AS_ASSISTANT else name


# ── adding it up ────────────────────────────────────────────────────────────

def tally(rows) -> dict:
    """{agent: {xp, level, up, down, streak, start, next}} from rating rows in
    the order they were made — each with `verdict` and `agents` (names
    separated by spaces). Pure, so station.py can hand it rows read its own
    way."""
    t: dict = {}
    for r in rows:
        for a in (r["agents"] or "").split():
            e = t.setdefault(a, {"xp": 0, "up": 0, "down": 0, "streak": 0})
            if r["verdict"] == UP:
                e["xp"] += BASE + min(BONUS_CAP, BONUS_STEP * e["streak"])
                e["up"] += 1
                e["streak"] += 1
            else:
                e["down"] += 1
                e["streak"] = 0
    for e in t.values():
        _levels(e)
    return t


def _levels(e: dict) -> dict:
    e["level"] = level_of(e["xp"])
    e["start"] = need(e["level"])
    e["next"] = need(e["level"] + 1)
    return e


def total(t: dict) -> dict:
    """The person's own: everyone's XP added up."""
    e = {"xp": sum(v["xp"] for v in t.values()),
         "up": sum(v["up"] for v in t.values()),
         "down": sum(v["down"] for v in t.values())}
    return _levels(e)


def ratings() -> list:
    from vibe import jobs
    with jobs._db() as con:
        return con.execute("SELECT job, verdict, agents, at FROM ratings"
                           " ORDER BY at, rowid").fetchall()


def table() -> dict:
    return tally(ratings())


def you() -> dict:
    return total(table())


def of(name: str) -> dict:
    """One agent's numbers — level 1 and nothing rated when it has none."""
    return table().get(name) or _levels({"xp": 0, "up": 0, "down": 0, "streak": 0})


# ── who did the work ────────────────────────────────────────────────────────

def participants(job: str, *, assistant: bool = False) -> list[str]:
    """The agents a rating of `job` credits, in the order they worked.
    Raises XPError for a job still running."""
    from vibe import jobs
    row = jobs.get(job)
    if row is not None and row["id"] != job:
        row = None
    if row is not None and row["status"] == "running":
        raise XPError(f"job {jobs.short(job)} has not finished"
                      + (" — its process is gone" if jobs.state(row) == "lost" else ""))
    kids = [k for k in jobs.under(job) if k["status"] == "done" and k["agent"]]
    out: list[str] = []

    def add(name):
        name = _who(name)
        if name not in out:
            out.append(name)

    if row is not None:
        if not row["flow"] and row["status"] == "done" and (kids or jobs.ran_tools(job)):
            add(row["agent"])
    elif assistant:
        add(ASSISTANT)
    for k in kids:
        add(k["agent"])
    return out


def resolve(job: str) -> str:
    """A job as typed (`vibe jobs` prints 8 characters) to its whole id. An
    id not in the ledger — a chat turn's — is returned as it is."""
    from vibe import jobs
    if "." in job:
        raise XPError("a whole job is rated, not one step of it — "
                      f"`vibe rate up {job.split('.')[0]}`")
    row = jobs.get(job)
    return row["id"] if row is not None else job


def last_rateable(n: int = 30):
    """The newest finished top-level ledger job a rating would credit anyone
    for, or None."""
    from vibe import jobs
    for r in jobs.recent(n):
        if "." in r["id"] or r["status"] == "running":
            continue
        try:
            if participants(r["id"]):
                return r
        except XPError:
            continue
    return None


def rated(job: str) -> str:
    """`up`, `down`, or "" when `job` has no rating."""
    from vibe import jobs
    with jobs._db() as con:
        r = con.execute("SELECT verdict FROM ratings WHERE job = ?", (job,)).fetchone()
    return r["verdict"] if r else ""


# ── rating ──────────────────────────────────────────────────────────────────

def rate(job: str, verdict: str, *, agents=None, assistant: bool = False,
         words: str = "", task: str = "", tools=None) -> dict:
    """Record the person's verdict on `job`, and say what it changed:
    {job, verdict, agents, gains {agent: xp}, levels {agent: (before, after)},
    you (before, after), again (it had a verdict already), lesson}.

    Rated again, the verdict changes and the agents stay those first
    credited.

    `lesson` is what the rating taught (vibe/learn.py's receipt), or None.
    `words` are the person's own about the work ("too long, three bullets");
    `task` and `tools` say what the work was when the ledger has no row for
    it — a turn in the window. The words never change the XP."""
    from vibe import jobs
    v = VERDICTS.get((verdict or "").strip().lower())
    if v is None:
        raise XPError("a rating is up (nailed it) or down (missed)")
    job = resolve(job)
    with jobs._db() as con:
        had = con.execute("SELECT verdict, agents FROM ratings WHERE job = ?",
                          (job,)).fetchone()
    if had is not None:
        who = had["agents"].split()
    else:
        who = [_who(a) for a in agents] if agents is not None else \
            participants(job, assistant=assistant)
        who = list(dict.fromkeys(a for a in who if a))
        if not who:
            raise XPError(f"job {jobs.short(job)} did no work to rate — it ran no "
                          f"tool and handed nothing to the crew")
    before = table()
    you_before = total(before)
    with jobs._db() as con:
        if had is not None:
            con.execute("UPDATE ratings SET verdict = ? WHERE job = ?", (v, job))
        else:
            con.execute("INSERT INTO ratings (job, verdict, agents) VALUES (?,?,?)",
                        (job, v, " ".join(who)))
    after = table()
    zero = {"xp": 0, "level": 1}
    gains = {a: after.get(a, zero)["xp"] - before.get(a, zero)["xp"] for a in who}
    levels = {a: (before.get(a, zero)["level"], after.get(a, zero)["level"]) for a in who}
    you_after = total(after)
    same = had is not None and had["verdict"] == v
    lesson = None
    if not same or words.strip():
        # ⚠ A LESSON THAT CANNOT BE KEPT DOES NOT TAKE THE RATING WITH IT.
        # The XP above is already written; this is the second half.
        try:
            from vibe import learn
            lesson = learn.record(job, v, words=words, task=task, tools=tools, agents=who)
        except Exception:                           # noqa: BLE001
            lesson = None
    return {"job": job, "verdict": v, "agents": who, "gains": gains, "levels": levels,
            "you": (you_before["level"], you_after["level"]),
            "again": had is not None and had["verdict"] != v,
            "same": same, "lesson": lesson}


def say(r: dict) -> str:
    """One line for what a rating did."""
    if r["same"]:
        return ("Already rated nailed it." if r["verdict"] == UP
                else "Already rated missed.")
    if r["verdict"] == DOWN:
        lost = [f"{a} {g:+d} XP" for a, g in r["gains"].items() if g]
        return ("Missed — noted. No XP"
                + (f"; the earlier nailed-it is taken back: {', '.join(lost)}." if lost
                   else ", and nothing taken away."))
    got = ", ".join(f"{a} {g:+d} XP" for a, g in r["gains"].items())
    ups = [f"{a} reached level {after}" for a, (before, after) in r["levels"].items()
           if after > before]
    yb, ya = r["you"]
    if ya > yb:
        ups.append(f"you reached level {ya}")
    return "Nailed it — " + got + "." + (" " + "; ".join(ups) + "." if ups else "")


def bar(e: dict, width: int = 10) -> str:
    """Progress through the current level, as blocks."""
    span = max(1, e["next"] - e["start"])
    done = int(width * (e["xp"] - e["start"]) / span)
    return "█" * done + "░" * (width - done)
