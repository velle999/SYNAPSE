"""crew_cli.py — `vibe crew`: the members the assistant can hand work to.

Plain print() like routine_cli: the window runs it through serve.py's slash
table with stdout captured into a tool record. The same no-argparse rule, for
the same reason — see routine_cli.py.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

from vibe import crew, jobs, providers, spend
from vibe.crew import CrewError
from vibe.routines import RoutineError
from vibe.routine_cli import _opts, _usd

_VALUED = {"preset", "role", "instructions", "provider", "model", "mode",
           "tools", "budget"}
_FLAGS = {"replace"}

CREW_USAGE = """usage: vibe crew                         list the crew
       vibe crew add NAME (--preset P | --role "<what it does>")
                     [--instructions "<its brief>"] [--provider P] [--model M]
                     [--mode agent|plan|ask] [--tools a,b,...] [--budget USD]
                     [--replace]
       vibe crew set NAME [--role ...] [--provider P] ...   change some of it
       vibe crew show NAME               its settings and its last jobs
       vibe crew rm NAME                 remove it
       vibe crew presets                 the starting points --preset takes
       vibe crew tools                   the tools a member can be given

Once there is a crew, the assistant can hand a task to a member with its
dispatch tool. A member works in its own mode or the conversation's, whichever
does less, and asks you before anything that would ask you anyway. An empty
value clears a setting: --provider= goes back to the assistant's backend."""


def _list() -> int:
    rows = crew.members()
    bad = crew.broken()
    if not rows and not bad:
        print("no crew — `vibe crew add NAME --preset researcher`, "
              "or `vibe crew presets`")
        return 0
    from vibe import xp
    t = xp.table()
    for m in rows:
        where = m.get("provider") or "(current)"
        if m.get("model"):
            where += f" · {m['model']}"
        role = m["role"]
        if len(role) > 48:
            role = role[:47] + "…"
        lv = t.get(m["name"], {}).get("level", 1)
        print(f"  {m['name']:<14} lv {lv:<3} {m.get('mode', 'agent'):<6} {where:<24} {role}")
    for name in bad:
        print(f"  {name:<14} (its file does not read)")
    return 0


def _show(name: str) -> int:
    m = crew.load(name)
    if m is None:
        crew.check_name(name)
        raise CrewError(f"nobody on the crew is called {name!r}")
    print(m["name"])
    print(f"  role      {m['role']}")
    current = "(the assistant's current one)"
    print(f"  backend   {m.get('provider') or current}"
          + (f" · {m['model']}" if m.get("model") else ""))
    print(f"  mode      {m.get('mode', 'agent')}")
    from vibe import xp
    e = xp.of(m["name"])
    print(f"  level     {e['level']} · {e['xp']} XP, {e['next'] - e['xp']} to level "
          f"{e['level'] + 1}" + (f" · {e['up']} ▲ {e['down']} ▼" if e["up"] or e["down"] else ""))
    print(f"  tools     {', '.join(m['tools']) if m.get('tools') else '(all its mode allows)'}")
    if m.get("budget") is not None:
        print(f"  budget    {_usd(float(m['budget']))} a task")
    if m.get("instructions"):
        print("  brief")
        for line in m["instructions"].splitlines():
            print(f"    {line}")
    rows = jobs.recent(5, agent=name)
    if rows:
        print("  last jobs")
        for j in rows:
            task = j["task"].replace("\n", " ")
            if len(task) > 44:
                task = task[:43] + "…"
            print(f"    {jobs.short(j['id']):<11} {j['started'][5:16]}  "
                  f"{jobs.state(j):<8} {_usd(spend.job_total(j['id'])):>7}  {task}")
    return 0


def _fields(opt: dict, base: dict) -> dict:
    """`base` with every option given laid over it; an empty value clears."""
    m = dict(base)
    for k in ("role", "instructions", "provider", "model", "mode", "tools",
              "budget"):
        if k in opt:
            if opt[k] == "":
                m.pop(k, None)
            else:
                m[k] = opt[k]
    return m


def _add(pos: list[str], opt: dict) -> int:
    if len(pos) != 1:
        print(CREW_USAGE)
        return 2
    name = crew.check_name(pos[0])
    exists = (crew.crew_dir() / f"{name}.json").exists()
    if exists and not opt.get("replace"):
        raise CrewError(f"{name} is already on the crew — `vibe crew set {name} "
                        f"…` changes it, `--replace` starts it over")
    base = {}
    if opt.get("preset"):
        p = crew.PRESETS.get(opt["preset"])
        if p is None:
            raise CrewError(f"no preset {opt['preset']!r} — there are "
                            f"{', '.join(crew.PRESETS)}")
        base = dict(p)
    if not base and not opt.get("role"):
        raise CrewError("a crew member needs --role \"<what it does>\" "
                        "(or --preset, which has one)")
    m = crew.save({"name": name, **_fields(opt, base)})
    print(f"{'replaced' if exists else 'added'} {name} — {m['role']}")
    return 0


def _set(pos: list[str], opt: dict) -> int:
    if len(pos) != 1:
        print(CREW_USAGE)
        return 2
    m = crew.load(pos[0])
    if m is None:
        crew.check_name(pos[0])
        raise CrewError(f"nobody on the crew is called {pos[0]!r} — "
                        f"`vibe crew add {pos[0]} …` adds it")
    if "preset" in opt:
        raise CrewError("--preset is for `vibe crew add`")
    m = crew.save(_fields(opt, m))
    print(f"changed {m['name']}")
    return _show(m["name"])


def _presets() -> int:
    for name, p in crew.PRESETS.items():
        print(f"  {name:<11} {p['mode']:<6} {p['role']}")
    print("\n`vibe crew add NAME --preset P` starts a member from one; any "
          "other option given replaces the preset's.")
    return 0


def _tools() -> int:
    from vibe.modes import READ_ONLY_TOOLS
    from vibe.llm import VibeModel
    for t in sorted(crew.tool_names()):
        if t == "use_skill":
            modes_, asks = "agent, plan", "loads a skill"
        elif t == "mcp" or t.startswith("mcp:"):
            modes_ = "agent, plan"
            asks = ("every MCP server's tools" if t == "mcp"
                    else f"{t[4:]}'s tools") + "; plan: read-only ones"
        else:
            modes_ = "agent, plan" if t in READ_ONLY_TOOLS else "agent"
            asks = "asks you first" if t in VibeModel._CONFIRM_TOOLS else ""
        print(f"  {t:<16} {modes_:<12} {asks}")
    print("\nThe modes each tool is offered in; ask mode has none. --tools "
          "narrows a member to some of them.")
    return 0


def verb_crew(argv: list[str]) -> int:
    try:
        pos, opt = _opts(argv, _VALUED, _FLAGS)
        if not pos or pos[0] in ("list", "ls"):
            return _list()
        sub, rest = pos[0], pos[1:]
        if sub == "add":
            return _add(rest, opt)
        if sub == "set":
            return _set(rest, opt)
        if sub == "presets":
            return _presets()
        if sub == "tools":
            return _tools()
        if sub in ("show", "rm", "remove") and len(rest) != 1:
            print(CREW_USAGE)
            return 2
        if sub == "show":
            return _show(rest[0])
        if sub in ("rm", "remove"):
            gone = crew.remove(rest[0])
            print(f"removed {rest[0]}" if gone else f"nobody on the crew is called {rest[0]!r}")
            return 0 if gone else 1
        print(CREW_USAGE)
        return 2
    except (CrewError, RoutineError) as e:
        print(f"vibe crew: {e}")
        return 2
