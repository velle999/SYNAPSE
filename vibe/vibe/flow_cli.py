"""flow_cli.py — `vibe flow`: workflows, a task carried through the crew.

Plain print() like crew_cli: the window runs it through serve.py's slash table
with stdout captured into a tool record. `vibe flow run` is `vibe run --flow`;
in the window and the REPL, `/flow run` is a turn of its own (serve.py,
main.py), so its steps show as they happen and ask in the window.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

from vibe import flows, jobs, spend
from vibe.flows import FlowError
from vibe.routine_cli import _opts, _usd
from vibe.routines import RoutineError

_VALUED = {"preset", "steps", "description", "budget", "wait"}
_FLAGS = {"replace"}

FLOW_USAGE = """usage: vibe flow                          list the workflows
       vibe flow add NAME "<steps>" [--description "…"] [--budget USD]
                     [--wait MIN] [--replace]
       vibe flow add NAME --preset P       start from a ready-made one
       vibe flow set NAME [--steps "…"] [--description "…"] [--budget USD]
                     [--wait MIN]          change some of it
       vibe flow show NAME                 its steps, drawn, and its last runs
       vibe flow preview NAME "<task>"     the steps a task would take; runs nothing
       vibe flow run NAME "<task>"         run it now
       vibe flow rm NAME                   remove it
       vibe flow presets                   the ready-made ones

The steps are one line, joined with >:
  researcher > writer                each hands its answer to the next
  route(code: coder, else: writer)   one lane, by the words in the work
  each(researcher | reviewer)        both on the same work at once, then together
  parts(coder | coder)               the work as numbered parts, a part to each
  turns(alice | bob)                 each run goes to the next in turn
  loop(writer > reviewer, 3)         draft and review, until APPROVED or 3 passes
  writer > @publish                  hand the result to another flow
A name is a member of the crew (`vibe crew`), or `assistant`. A run's spending
limit is --budget, or the per-job limit; --wait (10 min) is how long branches
running at once are waited for."""


def _list() -> int:
    rows = flows.all_flows()
    bad = flows.broken()
    if not rows and not bad:
        print("no workflows — `vibe flow add NAME --preset research-line`, "
              "or `vibe flow presets`")
        return 0
    for f in rows:
        steps = f["steps"]
        if len(steps) > 54:
            steps = steps[:53] + "…"
        budget = _usd(float(f["budget"])) if f.get("budget") else ""
        print(f"  {f['name']:<16} {steps:<54} {budget}".rstrip())
    for name in bad:
        print(f"  {name:<16} (its file does not read, or its steps no longer do)")
    return 0


def draw(tree: dict, pad: str = "  ") -> list[str]:
    """The steps as an indented outline."""
    out: list[str] = []

    def walk(t, depth, num=""):
        p = pad + "   " * depth
        k = t["kind"]
        if k == "seq":
            stages = t["stages"]
            for i, st in enumerate(stages):
                walk(st, depth, f"{i + 1}. " if len(stages) > 1 else "")
            return
        if k == "step":
            out.append(f"{p}{num}{t['who']}")
        elif k == "handoff":
            out.append(f"{p}{num}→ hand the result to the {t['flow']} flow")
        elif k == "route":
            out.append(f"{p}{num}one lane, by the words in the work:")
            for ln in t["lanes"]:
                key = ln.get("lane") or ", ".join(ln["words"])
                out.append(f"{p}   {key}: {flows.render(ln['then'])}")
        elif k == "loop":
            out.append(f"{p}{num}up to {t['passes']} passes, until the last says "
                       f"{flows.APPROVED}:")
            walk(t["body"], depth + 1)
        else:
            what = {"each": "at once, each on the same work, then together:",
                    "parts": "the work in numbered parts, a part to each, then together:",
                    "turns": "each run to the next branch in turn:"}[k]
            out.append(f"{p}{num}{what}")
            for b in t["branches"]:
                out.append(f"{p}   • {flows.render(b)}")
    walk(tree, 0)
    return out


def _show(name: str) -> int:
    f = flows.load(name)
    if f is None:
        raise FlowError(f"no flow called {name} — `vibe flow` lists them")
    print(f"{f['name']}" + (f" — {f['description']}" if f["description"] else ""))
    print(f"  steps     {f['steps']}")
    for line in draw(f["tree"], "            "):
        print(line)
    gone = flows.missing_members(f["tree"])
    if gone:
        print(f"  ⚠ not on the crew: {', '.join(gone)}")
    print(f"  budget    {_usd(float(f['budget'])) + ' a run' if f.get('budget') else '(the per-job limit)'}")
    if f["wait"] != flows.WAIT_DEFAULT:
        print(f"  wait      {f['wait']} min for branches running at once")
    by = flows.handed_by(name)
    if by:
        print(f"  handed to by {', '.join(by)}")
    rows = jobs.recent(5, flow=name)
    if rows:
        print("  last runs")
        for j in rows:
            print(f"    {jobs.short(j['id']):<10} {j['started'][5:16]}  {jobs.state(j):<8} "
                  f"{_usd(spend.job_total(j['id'])):>7}")
    return 0


def _add(pos: list[str], opt: dict) -> int:
    if not pos:
        print(FLOW_USAGE)
        return 2
    name = pos[0].lower()
    flows.check_name(name)
    f = {"name": name}
    if opt.get("preset"):
        p = flows.PRESETS.get(opt["preset"])
        if p is None:
            raise FlowError(f"no preset called {opt['preset']} — "
                            + ", ".join(flows.PRESETS))
        f.update(p)
    steps = " ".join(pos[1:]).strip() or opt.get("steps", "")
    if steps:
        f["steps"] = steps
    if not f.get("steps"):
        raise FlowError('a flow needs its steps: vibe flow add NAME "researcher > writer"')
    for k in ("description", "budget", "wait"):
        if opt.get(k) not in (None, ""):
            f[k] = opt[k]
    exists = flows._path(name).exists()
    if exists and not opt.get("replace"):
        raise FlowError(f"{name} already exists — --replace to overwrite it, or "
                        f"`vibe flow set {name} --steps …`")
    saved = flows.save(f)
    print(f"{'replaced' if exists else 'added'} {name}: {saved['steps']}")
    return 0


def _set(pos: list[str], opt: dict) -> int:
    if len(pos) != 1:
        print(FLOW_USAGE)
        return 2
    name = pos[0].lower()
    cur = flows.load(name)
    if cur is None:
        raise FlowError(f"no flow called {name} — `vibe flow` lists them")
    f = {"name": name, "steps": cur["steps"], "description": cur["description"],
         "budget": cur["budget"], "wait": cur["wait"]}
    changed = False
    for k in ("steps", "description", "budget", "wait"):
        if k in opt:
            f[k] = opt[k] or None
            changed = True
    if not changed:
        print(FLOW_USAGE)
        return 2
    saved = flows.save(f)
    print(f"{name}: {saved['steps']}")
    return 0


def _preview(pos: list[str]) -> int:
    if len(pos) < 2:
        print(FLOW_USAGE)
        return 2
    f = flows.load(pos[0].lower())
    if f is None:
        raise FlowError(f"no flow called {pos[0]} — `vibe flow` lists them")
    task = " ".join(pos[1:])
    print(f"{f['name']} on: {task[:70]}{'…' if len(task) > 70 else ''}")
    for line in flows.preview(f, task):
        print(f"  {line}")
    print("\nNothing was run. Lanes after the first step are chosen by what "
          "the step before hands on.")
    return 0


def _presets() -> int:
    for name, p in flows.PRESETS.items():
        print(f"  {name:<17} {p['steps']}")
        print(f"  {'':<17} {p['description']}")
    print("\n`vibe flow add NAME --preset P`. A preset uses the crew presets' "
          "names: `vibe crew presets`.")
    return 0


def verb_flow(argv: list[str], confirm=None) -> int:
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
        if sub in ("help", "-h", "--help"):
            print(FLOW_USAGE)
            return 0
        if sub == "run":
            if len(rest) < 2:
                print(FLOW_USAGE)
                return 2
            from vibe import routine_cli
            return routine_cli.verb_run(["--flow", rest[0].lower(), *rest[1:]],
                                        confirm=confirm)
        if not rest:
            print(FLOW_USAGE)
            return 2
        if sub == "show":
            return _show(rest[0].lower())
        if sub == "preview":
            return _preview(rest)
        if sub in ("rm", "remove"):
            name = rest[0].lower()
            by = flows.handed_by(name)
            if not flows.remove(name):
                raise FlowError(f"no flow called {name} — `vibe flow` lists them")
            print(f"removed {name}"
                  + (f" — {', '.join(by)} handed to it, and now end without handing on"
                     if by else ""))
            return 0
        print(FLOW_USAGE)
        return 2
    except (FlowError, RoutineError) as e:
        print(f"vibe flow: {e}")
        return 1
