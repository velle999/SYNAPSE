"""learn_cli.py — `vibe learn`: what ratings and corrections taught the crew,
and the person's own standing rules. See vibe/learn.py.

Plain print(), like xp_cli: the window and the REPL run it as `/learn` with
stdout captured.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

from vibe import learn

USAGE = """usage: vibe learn                    everything it has learned, newest first
       vibe learn show ID            one lesson whole
       vibe learn add WORDS          a rule of your own: "always answer in metric"
       vibe learn forget ID          remove a lesson
       vibe learn forget --all       remove every lesson
       vibe learn undo [ID]          take back the last change to a lesson
       vibe learn on|off             learn and use lessons, or neither

A lesson is made when you rate a job (`vibe rate down --say "too long"`), when
the line after a piece of work corrects it ("you forgot the footer"), or by
`vibe learn add`. Every later turn is told the newest of them."""

_MARK = {"keep": "▲", "avoid": "▼", "rule": "•"}
_KIND = {learn.UP: "nailed it", learn.DOWN: "missed",
         learn.CORRECTION: "correction", learn.RULE: "your rule"}


def _one(ls: dict) -> str:
    s = learn.show(ls)
    used = f" · used {ls['used']}×" if ls["used"] else ""
    return f"  {ls['id']:>4}  {_MARK[s['tone']]} {s['text']}" + (
        f"\n        on: {learn.clean(ls['task'], 70)}" if ls["task"] and ls["words"] else "") + (
        f"\n        {_KIND[ls['verdict']]} · {', '.join(ls['agents']) or 'everyone'}"
        f" · {str(ls['updated'])[:16]}{used}")


def verb_learn(argv: list[str]) -> int:
    if argv[:1] in (["-h"], ["--help"], ["help"]):
        print(USAGE)
        return 0
    if not argv or argv[0] in ("list", "ls"):
        rows = learn.lessons()
        state = "on" if learn.enabled() else "off — nothing is learned or used until `vibe learn on`"
        print(f"Learning is {state}.")
        if not rows:
            print("\nNothing learned yet. Rate a job (`vibe rate down --say \"too long\"`), "
                  "correct a piece of work in the next line, or `vibe learn add \"…\"`.")
            return 0
        print()
        for ls in rows:
            print(_one(ls))
        return 0
    verb, rest = argv[0], argv[1:]
    if verb in ("on", "off"):
        why = learn.set_enabled(verb == "on")
        if why:
            print(f"vibe learn: {why}")
            return 1
        print("Learning is on: ratings and corrections are kept, and later work is told them."
              if verb == "on" else
              "Learning is off: nothing new is kept, and nothing kept is used. "
              "Every lesson stays for `vibe learn on`.")
        return 0
    if verb == "add":
        try:
            rc = learn.add_rule(" ".join(rest))
        except ValueError as e:
            print(f"vibe learn: {e}")
            return 2
        print(f"{learn.say(rc)}  (`vibe learn undo {rc['id']}` takes it back)")
        if not learn.enabled():
            print("  Learning is off, so nothing uses it until `vibe learn on`.")
        return 0
    if verb == "show" and len(rest) == 1:
        ls = learn.get(rest[0])
        if ls is None:
            print(f"vibe learn: no lesson {rest[0]} — `vibe learn` lists them")
            return 1
        print(_one(ls).strip())
        if ls["words"]:
            print("  your words")
            for w in ls["words"]:
                print(f"    “{w}”")
        if ls["task"]:
            print(f"  the work: {ls['task']}")
        if ls["tools"]:
            print(f"  it used: {', '.join(ls['tools'])}")
        if ls["job"]:
            from vibe import jobs
            print(f"  job {jobs.short(ls['job'])}")
        print(f"  told to later work as: {learn.line(ls)}")
        return 0
    if verb == "forget" and rest == ["--all"]:
        n = 0
        for ls in learn.lessons():
            if learn.forget(ls["id"]):
                n += 1
        print(f"Forgot {n} lesson{'s' if n != 1 else ''}." if n else "Nothing to forget.")
        return 0
    if verb == "forget" and len(rest) == 1:
        had = learn.forget(rest[0])
        if had is None:
            print(f"vibe learn: no lesson {rest[0]} — `vibe learn` lists them")
            return 1
        print(f"Forgot: {learn.show(had)['text']}")
        return 0
    if verb == "undo" and len(rest) <= 1:
        lid = rest[0] if rest else ""
        if not lid:
            rows = learn.lessons()
            if not rows:
                print("Nothing to undo.")
                return 0
            lid = rows[0]["id"]
        what, ls = learn.undo(lid)
        if not what:
            print(f"vibe learn: no lesson {lid} — `vibe learn` lists them")
            return 1
        print(f"Removed: {learn.show(ls)['text']}" if what == "removed"
              else f"Put back: {learn.show(ls)['text']}")
        return 0
    print(USAGE)
    return 2
