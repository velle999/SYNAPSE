"""xp_cli.py — `vibe rate` and `vibe xp`: rating the crew's work, and the
levels it adds up to. See vibe/xp.py for where XP comes from.

Plain print(), like crew_cli: the window runs both through serve.py's slash
table with stdout captured.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

from vibe import jobs, xp
from vibe.xp import XPError

RATE_USAGE = """usage: vibe rate                     the last job to rate, and how
       vibe rate up [JOB]            nailed it: XP for every agent that worked on it
       vibe rate down [JOB]          missed: noted, no XP, nothing taken away
       vibe rate down [JOB] --say WORDS
                                     and what it should do differently

JOB is the newest finished job that did real work unless given (`vibe jobs`
lists them). Rating a job again changes the verdict.

A rating is also a lesson: later work is told what was liked and what was
missed, in the words given with --say (`vibe learn` lists them)."""

XP_USAGE = """usage: vibe xp                       every agent's level and XP, and yours
       vibe xp show NAME             one agent's rated jobs

XP comes only from rating finished work (`vibe rate`): nailed it gives each
agent that worked on it 25 XP, and 5 more for each nailed-it in a row before
it, up to 50 more. Missed gives none and takes none. Level L starts at
25·L·(L−1) XP: 50 for level 2, 150 for 3, 500 for 5."""


def _task(job: str) -> str:
    r = jobs.get(job)
    t = (r["task"] if r is not None else "") or ""
    t = " ".join(t.split())
    return t[:60] + ("…" if len(t) > 60 else "")


def verb_rate(argv: list[str]) -> int:
    try:
        if argv[:1] in (["-h"], ["--help"], ["help"]):
            print(RATE_USAGE)
            return 0
        if not argv:
            r = xp.last_rateable()
            if r is None:
                print("nothing to rate — a job is rated once it has finished, "
                      "after it ran a tool or handed work to the crew")
                return 0
            who = ", ".join(xp.participants(r["id"]))
            was = xp.rated(r["id"])
            print(f"{jobs.short(r['id'])}  {_task(r['id'])}")
            print(f"  worked on by {who}"
                  + (f" · rated {'nailed it' if was == xp.UP else 'missed'}" if was else ""))
            print("  `vibe rate up` — nailed it · `vibe rate down` — missed")
            return 0
        words = ""
        for flag in ("--say", "-m"):
            if flag in argv:
                i = argv.index(flag)
                words = " ".join(argv[i + 1:]).strip()
                argv = argv[:i]
                if not words:
                    raise XPError(f"{flag} needs the words — "
                                  f"`vibe rate down --say \"too long, three bullets\"`")
                break
        if len(argv) > 2 or not argv:
            print(RATE_USAGE)
            return 2
        verdict = argv[0]
        if len(argv) == 2:
            job = argv[1]
        else:
            r = xp.last_rateable()
            if r is None:
                raise XPError("nothing to rate yet — `vibe jobs` lists the runs")
            job = r["id"]
        out = xp.rate(job, verdict, words=words)
        print(f"{jobs.short(out['job'])}  {xp.say(out)}")
        if out.get("lesson"):
            from vibe import learn
            print(f"  {learn.say(out['lesson'])}  (`vibe learn undo {out['lesson']['id']}` "
                  f"takes it back)")
        return 0
    except XPError as e:
        print(f"vibe rate: {e}")
        return 1


def _row(name: str, e: dict, mark: str = "") -> str:
    tail = f"{e['up']} ▲ {e['down']} ▼" if (e["up"] or e["down"]) else "not rated yet"
    return (f"  {name:<16} level {e['level']:<3} {e['xp']:>6} XP  {xp.bar(e)} "
            f"{e['next'] - e['xp']:>4} to {e['level'] + 1}   {tail}{mark}")


def verb_xp(argv: list[str]) -> int:
    try:
        if argv[:1] in (["-h"], ["--help"], ["help"]):
            print(XP_USAGE)
            return 0
        t = xp.table()
        if not argv or argv[0] in ("list", "ls"):
            from vibe import crew
            names = [xp.ASSISTANT] + [m["name"] for m in crew.members()]
            names += [n for n in t if n not in names]
            print(_row("you", xp.total(t)))
            from vibe import quests
            st = quests.stats()
            if st["done"]:
                print(f"  {'':<16} {quests.score_line(st)} (quests give no XP)")
            zero = xp._levels({"xp": 0, "up": 0, "down": 0, "streak": 0})
            on_crew = {m["name"] for m in crew.members()} | {xp.ASSISTANT}
            for n in names:
                print(_row(n, t.get(n, zero), "" if n in on_crew else "  (not on the crew)"))
            if not t:
                print("\nNothing rated yet. `vibe rate up` after a job that went well.")
            return 0
        if argv[0] == "show" and len(argv) == 2:
            name = argv[1].lower()
            e = t.get(name)
            if e is None:
                print(f"{name}: level 1, nothing rated yet")
                return 0
            print(_row(name, e).strip())
            streak = e["streak"]
            if streak:
                bonus = min(xp.BONUS_CAP, xp.BONUS_STEP * streak)
                print(f"  {streak} nailed-it in a row: the next is worth {xp.BASE + bonus} XP")
            rows = [r for r in xp.ratings() if name in r["agents"].split()]
            print("  rated")
            for r in rows[-15:][::-1]:
                print(f"    {jobs.short(r['job']):<10} {r['at'][:16]}  "
                      f"{'▲ nailed it' if r['verdict'] == xp.UP else '▼ missed   '}  "
                      f"{_task(r['job'])}")
            return 0
        print(XP_USAGE)
        return 2
    except XPError as e:
        print(f"vibe xp: {e}")
        return 1
