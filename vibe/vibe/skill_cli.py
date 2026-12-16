"""skill_cli.py — `vibe skill`: the skills the assistant can load.

Plain print() like crew_cli: the window runs it through serve.py's slash table
with stdout captured into a tool record. See skills.py for what a skill is.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

from pathlib import Path

from vibe import skills
from vibe.skills import SkillError

SKILL_USAGE = """usage: vibe skill                        list the skills
       vibe skill show NAME              what it says, and its files
       vibe skill new NAME ["<what it does, and when to use it>"]
                                         start one, then edit its SKILL.md
       vibe skill add PATH               copy in a skill folder
       vibe skill on|off NAME            offer it, or stop
       vibe skill rm NAME                delete one of vibe's own

A skill is a folder with a SKILL.md: a name, a description, and instructions.
The assistant sees each description in agent and plan mode and loads the
instructions when a task matches. Skills are read from
~/.config/synui/ai/skills and ~/.agents/skills."""


def _home(p: str) -> str:
    h = str(Path.home())
    return "~" + p[len(h):] if p.startswith(h + "/") else p


def _list() -> int:
    rows = skills.all_skills()
    if not rows:
        print("no skills — `vibe skill new NAME \"<what it does>\"`, "
              "or `vibe skill add PATH`")
        print(f"\nfolders: {_home(str(skills.own_dir()))}, {_home(str(skills.shared_dir()))}")
        return 0
    for s in rows:
        if "shadowed" in s:
            state = "hidden"
        elif not s["ok"]:
            state = "broken"
        else:
            state = "on" if s["enabled"] else "off"
        d = s["description"] or "; ".join(s["problems"])
        if len(d) > 64:
            d = d[:63] + "…"
        print(f"  {s['name']:<22} {state:<6} {s['source']:<6} {d}")
    if any("shadowed" in s for s in rows):
        print("\nhidden: a skill of the same name in ~/.config/synui/ai/skills "
              "is used instead.")
    if any(not s["ok"] for s in rows):
        print("broken: `vibe skill show NAME` says what to fix.")
    return 0


def _show(name: str) -> int:
    s = skills.find(name)
    if s is None:
        raise SkillError(f"no skill called {name} — `vibe skill` lists them")
    print(f"{s['name']}  ({'on' if s['enabled'] else 'off'}, {s['source']})")
    print(f"  {_home(s['path'])}/SKILL.md")
    print(f"  {s['description'] or '(no description)'}")
    for p in s["problems"]:
        print(f"  ⚠ {p}")
    res = skills._resources(Path(s["path"]))
    if res:
        print("  files: " + ", ".join(res[:20]) + (" …" if len(res) > 20 else ""))
    body = s["body"].strip().splitlines()
    if body:
        print()
        for line in body[:30]:
            print(f"  {line}")
        if len(body) > 30:
            print(f"  … {len(body) - 30} more lines")
    return 0


def verb_skill(argv: list[str]) -> int:
    try:
        if not argv or argv[0] in ("list", "ls"):
            return _list()
        sub, rest = argv[0], argv[1:]
        if sub in ("help", "-h", "--help"):
            print(SKILL_USAGE)
            return 0
        if not rest:
            print(SKILL_USAGE)
            return 2
        if sub == "show":
            return _show(rest[0])
        if sub == "new":
            folder = skills.new(rest[0], " ".join(rest[1:]))
            print(f"made {_home(str(folder))}/SKILL.md — write what the skill does "
                  f"in it; the description says when to use it")
            return 0
        if sub == "add":
            s = skills.add(" ".join(rest))
            print(f"added {s['name']}: {s['description']}")
            for p in s["problems"]:
                print(f"  ⚠ {p}")
            return 0
        if sub in ("on", "off"):
            skills.set_enabled(rest[0], sub == "on")
            print(f"{rest[0]}: {sub}")
            return 0
        if sub in ("rm", "remove"):
            path = skills.remove(rest[0])
            print(f"removed {rest[0]} ({_home(str(path))})")
            return 0
        print(SKILL_USAGE)
        return 2
    except SkillError as e:
        print(f"vibe skill: {e}")
        return 1
