"""quests.py — the active quest: the next step toward one of your goals.

⛔ A QUEST IS A GOAL'S STEP. There is no second list: a milestone of an active
goal (vibe/productivity.py, `vibe goal milestone`) that is not done is an open
quest, and finishing a quest finishes the milestone — so `/goal` and `/quest`
can never disagree. What a step may also carry lives beside it, in
quest_steps (vibe/store.py):

  task       what to hand the assistant when it is played; without one, the
             step's own words are the task
  done_when  a path that exists once the step is done; with one, a finished
             run whose file is there is offered as done
  suggested  proposed by `vibe quest suggest`, not written by the person

ONE IS ACTIVE (quest_state "active"): the one a new conversation opens on, in
the window, at the prompt and in the chat app, with Play, Done and Next. When
it is finished or gone, the next open step of the same goal takes its place,
then the first open step of any goal.

WHERE QUESTS COME FROM: the person's own steps, and `suggest` — ONE model call,
made only when asked, that adds at most three steps to one goal, marked as
suggested. Nothing proposes quests in the background.

⚠ NO XP. xp.py's rule stands: XP comes only from a rating of finished work. A
quest's payoff is the count of quests done and the daily quest streak (days in
a row with one done), shown with the quest and on /xp. The run that did the
work can be rated as any other.

⚠ DONE IS THE PERSON'S WORD. A run never finishes a quest by itself: after a
quest is played, the person is asked — "its file is there" when done_when
exists, "did that finish it?" when there is none — the question first, so
a narrow window cuts the path rather than the question.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""
from __future__ import annotations

import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from vibe import productivity as P
from vibe.store import connect, one, rows


class QuestError(Exception):
    pass


SUGGEST_MAX = 3

_OPEN = """
SELECT m.id, m.title, m.goal_id, g.title AS goal, m.completed, m.completed_at,
       q.task, q.done_when, COALESCE(q.suggested, 0) AS suggested, q.last_job
FROM milestones m JOIN goals g ON g.id = m.goal_id
LEFT JOIN quest_steps q ON q.milestone_id = m.id
"""


def _q(r: dict | None) -> dict | None:
    if r is None:
        return None
    r["suggested"] = bool(r.get("suggested"))
    r["looks_done"] = looks_done(r)
    return r


def looks_done(q: dict) -> bool:
    """Whether the step's done_when file is there."""
    w = (q.get("done_when") or "").strip()
    return bool(w) and Path(os.path.expanduser(w)).exists()


def open_quests() -> list[dict]:
    """Every open step of every active goal, the oldest goal first."""
    with connect() as c:
        out = rows(c.execute(_OPEN + " WHERE m.completed = 0 AND g.status = 'active'"
                             " ORDER BY g.id, m.id"))
    return [_q(r) for r in out]


def get(mid: int) -> dict | None:
    with connect() as c:
        return _q(one(c.execute(_OPEN + " WHERE m.id = ?", (int(mid),))))


def _state(key: str) -> str:
    with connect() as c:
        r = one(c.execute("SELECT value FROM quest_state WHERE key = ?", (key,)))
    return (r or {}).get("value") or ""


def _set_state(key: str, value: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO quest_state (key, value) VALUES (?, ?)"
                  " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def active() -> dict | None:
    """The active quest: the one chosen, while it is open; else the first open."""
    qs = open_quests()
    if not qs:
        return None
    want = _state("active")
    for q in qs:
        if str(q["id"]) == want:
            return q
    return qs[0]


def set_active(mid: int) -> dict:
    q = get(mid)
    if q is None or q["completed"]:
        raise QuestError(f"no open quest #{mid}")
    _set_state("active", str(q["id"]))
    return q


def next_quest() -> dict | None:
    """Another open quest, after the active one (round again at the end)."""
    qs = open_quests()
    if not qs:
        return None
    cur = active()
    i = next((n for n, q in enumerate(qs) if cur and q["id"] == cur["id"]), -1)
    q = qs[(i + 1) % len(qs)]
    _set_state("active", str(q["id"]))
    return q


def _goal_for(goal_id: int | None) -> dict:
    if goal_id:
        g = P.goal_get(int(goal_id))
        if g is None or g["status"] != "active":
            raise QuestError(f"no active goal #{goal_id}")
        return g
    a = active()
    if a:
        return P.goal_get(a["goal_id"])
    goals = sorted(P.goal_all("active"), key=lambda g: g["id"])
    if not goals:
        raise QuestError("No goal to add it to — a quest is a step toward one. "
                         "`vibe goal add <goal>` first.")
    return goals[0]


def _side(mid: int, **fields) -> None:
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO quest_steps (milestone_id) VALUES (?)", (mid,))
        for k, v in fields.items():
            assert k in ("task", "done_when", "suggested", "last_job")
            c.execute(f"UPDATE quest_steps SET {k} = ? WHERE milestone_id = ?", (v, mid))


def add(title: str, goal_id: int | None = None, task: str = "", done_when: str = "",
        suggested: bool = False) -> dict:
    title = " ".join((title or "").split())
    if not title:
        raise QuestError("a quest needs words: what the step is")
    g = _goal_for(goal_id)
    before = {m["id"] for m in g["milestones"]}
    g = P.goal_milestone(g["id"], title)
    mid = max(m["id"] for m in g["milestones"] if m["id"] not in before)
    _side(mid, task=(task or "").strip() or None, done_when=(done_when or "").strip() or None,
          suggested=1 if suggested else 0)
    return get(mid)


def set_fields(mid: int, task: str | None = None, done_when: str | None = None) -> dict:
    """Change what a step hands over or how it is known done; "-" clears one."""
    q = get(mid)
    if q is None:
        raise QuestError(f"no quest #{mid}")
    if task is not None:
        _side(q["id"], task=None if task.strip() in ("", "-") else task.strip())
    if done_when is not None:
        _side(q["id"], done_when=None if done_when.strip() in ("", "-") else done_when.strip())
    return get(mid)


def played(mid: int, job: str = "") -> None:
    """Remember the run that played it (`vibe jobs show` names the quest too)."""
    _side(int(mid), last_job=job or None)
    _set_state("active", str(int(mid)))


def done(mid: int | None = None) -> tuple[dict, dict | None]:
    """Finish a quest (the active one by default): its milestone is done, and
    the next open step of the same goal, else of any goal, is active.
    Returns (the quest, the one now active or None)."""
    q = get(mid) if mid else active()
    if q is None:
        raise QuestError(f"no quest #{mid}" if mid else "no open quest")
    if q["completed"]:
        raise QuestError(f"#{q['id']} is done already")
    P.goal_milestone_done(q["id"])
    rest = open_quests()
    nxt = next((x for x in rest if x["goal_id"] == q["goal_id"]), rest[0] if rest else None)
    _set_state("active", str(nxt["id"]) if nxt else "")
    return get(q["id"]), nxt


def drop(mid: int) -> dict:
    q = get(mid)
    if q is None:
        raise QuestError(f"no quest #{mid}")
    P.goal_milestone_delete(q["id"])
    with connect() as c:
        c.execute("DELETE FROM quest_steps WHERE milestone_id = ?", (q["id"],))
    return q


def stats(today: date | None = None) -> dict:
    """{"done": quests done, ever; "streak": days in a row with one done,
    up to today — or up to yesterday, while today has none yet; "today"}."""
    today = today or date.today()
    with connect() as c:
        n = c.execute("SELECT COUNT(*) FROM milestones WHERE completed = 1").fetchone()[0]
        days = {r[0] for r in c.execute(
            "SELECT DISTINCT date(completed_at) FROM milestones"
            " WHERE completed = 1 AND completed_at IS NOT NULL")}
    d = today if today.isoformat() in days else today - timedelta(days=1)
    streak = 0
    while d.isoformat() in days:
        streak += 1
        d -= timedelta(days=1)
    return {"done": n, "streak": streak, "today": today.isoformat() in days}


def score_line(st: dict | None = None) -> str:
    st = st or stats()
    s = f"{st['done']} quest{'' if st['done'] == 1 else 's'} done"
    if st["streak"]:
        s += f" · {st['streak']}-day streak"
    return s


def task_text(q: dict) -> str:
    """What the assistant is handed when a quest is played."""
    return (f"{q.get('task') or q['title']}\n\n"
            f"(This is a step toward my goal “{q['goal']}”: “{q['title']}”.)")


def ask_after(q: dict) -> str:
    """The question after a quest was played."""
    if q.get("done_when") and looks_done(q):
        return f"Is the quest “{q['title']}” done? Its file is there: {q['done_when']}"
    return f"Did that finish the quest “{q['title']}”?"


def card(q: dict | None) -> str:
    """The active quest, as text: the window's fallback, the prompt, the phone."""
    if q is None:
        goals = P.goal_all("active")
        return ("No open quest: every step of your goals is done. Add one with /quest add, "
                "or /quest suggest." if goals else
                "No quest yet. A quest is a step toward a goal: /goal add <goal>, then "
                "/quest add <step>.")
    mark = " ✦ suggested" if q["suggested"] else ""
    out = [f"Quest #{q['id']}{mark} — {q['title']}", f"  toward: {q['goal']}"]
    if q.get("task"):
        out.append(f"  hands over: {q['task']}")
    if q.get("done_when"):
        out.append(f"  done when: {q['done_when']} exists"
                   + (" — it does: looks done" if q["looks_done"] else ""))
    out.append(f"  {score_line()}")
    return "\n".join(out)


def wire(q: dict | None) -> dict | None:
    """The window's S quest record: the active quest and the score, or None."""
    if q is None:
        return None
    st = stats()
    return {"id": q["id"], "title": q["title"], "goal": q["goal"],
            "task": q.get("task") or "", "done_when": q.get("done_when") or "",
            "looks_done": q["looks_done"], "suggested": q["suggested"],
            "open": len(open_quests()), "done": st["done"], "streak": st["streak"]}


# ── suggest: ONE model call, made only when asked ───────────────────────────
_PLAN_ONLY = re.compile(r"^(make|create|write|draft|define|decide on)?\s*(a |the )?"
                        r"(plan|outline|roadmap|list of (next )?steps)\b|^plan\b|"
                        r"^break (it |this |the goal )?down\b|^(set|define) (the )?(next )?steps\b",
                        re.I)


def _prompt(g: dict) -> str:
    steps = "\n".join(f"- {'[done] ' if m['completed'] else ''}{m['title']}"
                      for m in g["milestones"]) or "(none yet)"
    return (f"My goal: {g['title']}\n"
            + (f"About it: {g['description']}\n" if g.get("description") else "")
            + f"Its steps so far:\n{steps}\n\n"
            f"Propose up to {SUGGEST_MAX} next steps toward it that are not on that list. "
            "Each must be one concrete piece of work, finishable in one sitting — "
            "something you could do on this computer, or that I can do — never a step "
            "that only plans, outlines or breaks the goal down further. Answer with "
            "nothing but the steps, one per line, as:\n"
            "- <the step, in a few words> | <what to tell you to do it, or nothing "
            "if it is mine to do>")


def parse_suggestions(text: str) -> list[tuple[str, str]]:
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        m = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", line)
        if not m:
            continue
        title, _, task = m.group(1).partition("|")
        title = re.sub(r"\*\*|__|`", "", title).strip().rstrip(".")
        task = task.strip()
        if not title or len(title) > 160 or _PLAN_ONLY.search(title):
            continue
        out.append((title, task))
    return out


def suggest(goal_id: int | None = None, ask=None) -> list[dict]:
    """At most SUGGEST_MAX new steps for one goal (the active quest's, by
    default), added as suggested quests. `ask(prompt) -> text` is the model;
    by default a fresh VibeModel on the chosen backend, in Ask mode — no
    tools, inside the spending limits like any turn."""
    from vibe import halt
    if halt.held() is not None:
        raise QuestError(halt.WHY)
    g = _goal_for(goal_id)
    have = {m["title"].lower() for m in g["milestones"]}
    if ask is None:
        ask = _ask_model
    text = ask(_prompt(g))
    added = []
    # The cap after the steps already there are left out: a repeat does not
    # take the place of a new one.
    for title, task in parse_suggestions(text):
        if len(added) == SUGGEST_MAX:
            break
        if title.lower() in have:
            continue
        added.append(add(title, g["id"], task=task, suggested=True))
        have.add(title.lower())
    return added


def _ask_model(prompt: str) -> str:
    from vibe import modes
    from vibe.llm import VibeModel
    m = VibeModel(verbose=False)
    m.mode = modes.ASK
    out = "".join(x for x in m.chat(prompt) if isinstance(x, str) and not x.startswith("\x00"))
    if m.stop_reason:
        raise QuestError(f"no suggestions: {m.stop_reason}")
    return out


# ── vibe quest ──────────────────────────────────────────────────────────────
USAGE = """usage: vibe quest                          the active quest, and the open ones
       vibe quest play [ID]                hand it to the assistant, then say whether it is done
       vibe quest done [ID]                finish it; the goal's next step is active
       vibe quest next                     make another open quest the active one
       vibe quest add [--goal ID] "<step>" [--task "<what to hand over>"] [--done-when PATH]
       vibe quest set ID [--task "…"|-] [--done-when PATH|-]
       vibe quest suggest [--goal ID]      up to 3 next steps, from one model call
       vibe quest drop ID                  take a step off its goal

A quest is a step of one of your goals (`vibe goal`): the steps there are the
quests here. Finishing one counts toward the quests-done total and the daily
streak; it gives no XP — rate the run that did the work for that."""


def _opts(argv: list[str]) -> tuple[list[str], dict]:
    pos, opt, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("--goal", "--task", "--done-when"):
            if i + 1 >= len(argv):
                raise QuestError(f"{a} needs a value")
            opt[a[2:]] = argv[i + 1]
            i += 2
            continue
        if a.startswith("--"):
            raise QuestError(f"unknown option {a}")
        pos.append(a)
        i += 1
    return pos, opt


def _id(s: str) -> int:
    try:
        return int(str(s).lstrip("#"))
    except ValueError:
        raise QuestError(f"not a quest number: {s}") from None


def list_text() -> str:
    a = active()
    qs = open_quests()
    lines = [card(a)]
    others = [q for q in qs if not a or q["id"] != a["id"]]
    if others:
        lines.append("\nOpen:")
        lines += [f"  #{q['id']}  {q['title']}  ({q['goal']})" + ("  ✦" if q["suggested"] else "")
                  for q in others[:20]]
        if len(others) > 20:
            lines.append(f"  … and {len(others) - 20} more")
    return "\n".join(lines)


def verb_quest(argv: list[str], confirm=None) -> int:
    """`confirm` is a person at a terminal: `play` then asks them whether it is done."""
    try:
        if not argv or argv[0] in ("list", "ls", "show"):
            print(list_text())
            return 0
        if argv[0] in ("-h", "--help", "help"):
            print(USAGE)
            return 0
        sub, rest = argv[0], argv[1:]
        pos, opt = _opts(rest)
        if sub == "add":
            q = add(" ".join(pos), _id(opt["goal"]) if opt.get("goal") else None,
                    task=opt.get("task", ""), done_when=opt.get("done-when", ""))
            print(f"added quest #{q['id']} to “{q['goal']}”")
            return 0
        if sub == "set":
            if len(pos) != 1 or not ({"task", "done-when"} & set(opt)):
                print(USAGE)
                return 2
            q = set_fields(_id(pos[0]), opt.get("task"), opt.get("done-when"))
            print(card(q))
            return 0
        if sub == "done":
            q, nxt = done(_id(pos[0]) if pos else None)
            print(f"Quest done: {q['title']}. {score_line()}.")
            print(f"Next: #{nxt['id']} {nxt['title']}" if nxt else "No open quest left.")
            return 0
        if sub == "next":
            q = next_quest()
            print(card(q))
            return 0
        if sub == "drop":
            if len(pos) != 1:
                print(USAGE)
                return 2
            q = drop(_id(pos[0]))
            print(f"dropped #{q['id']} {q['title']}")
            return 0
        if sub == "suggest":
            got = suggest(_id(opt["goal"]) if opt.get("goal") else None)
            if not got:
                print("No new steps came back.")
                return 0
            print(f"Suggested for “{got[0]['goal']}”:")
            for q in got:
                print(f"  ✦ #{q['id']}  {q['title']}" + (f"\n        hands over: {q['task']}" if q["task"] else ""))
            print("`vibe quest drop ID` takes one off.")
            return 0
        if sub == "play":
            return _play_here(_id(pos[0]) if pos else None, confirm)
        print(USAGE)
        return 2
    except QuestError as e:
        print(f"vibe quest: {e}")
        return 1


def _play_here(mid: int | None, confirm) -> int:
    """`vibe quest play`: the quest as a run, as `vibe run` would; then, with
    a person at the terminal, whether it is done."""
    from vibe import jobs, runner, spend
    q = get(mid) if mid else active()
    if q is None or q["completed"]:
        raise QuestError(f"no open quest #{mid}" if mid else "no open quest")
    job = spend.new_job()
    played(q["id"], job)
    attended = confirm is not None and sys.stdin.isatty()
    rc = runner.run(task_text(q), job=job, origin="quest", confirm=confirm if attended else None,
                    notify=not attended)
    jobs.event(job, "quest", f"#{q['id']} {q['title']}")
    q = get(q["id"])
    if not attended:
        print(f"\n{ask_after(q)} `vibe quest done {q['id']}` if so.")
        return rc
    try:
        yes = input(f"\n{ask_after(q)} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        yes = False
    if yes:
        q, nxt = done(q["id"])
        print(f"Quest done. {score_line()}." + (f" Next: #{nxt['id']} {nxt['title']}" if nxt else ""))
    return rc
