"""routine_cli.py — `vibe run`, `vibe routine` and `vibe jobs`.

Plain print() throughout, like provider_cli: the window runs `routine` and
`jobs` through serve.py's slash table with stdout captured into a tool record.

⛔ NO argparse. argparse ends a bad command line with sys.exit(), which is a
BaseException — inside the window's turn thread it would get past the
`except Exception` that turns a slash command's error into a message. The
little parser here raises RoutineError instead.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import sys

from vibe import allow, jobs, modes, pictures, providers, routines, runner, spend
from vibe.routines import RoutineError

_VALUED = {"provider", "model", "mode", "budget", "routine", "agent", "flow",
           "allow"}
_FLAGS = {"unattended", "no-notify", "off", "replace", "background", "quiet",
          "all"}
# Options that may be given more than once, each adding one value. ⚠ NOT
# comma-split: a command rule (`bash:echo a,b`) may contain a comma.
_MULTI = {"allow", "image"}


def _opts(argv: list[str], valued=_VALUED, flags=_FLAGS) -> tuple[list[str], dict]:
    pos, opt = [], {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            pos.extend(argv[i + 1:])
            break
        if a.startswith("--") and len(a) > 2:
            key, eq, val = a[2:].partition("=")
            if key in flags and not eq:
                opt[key] = True
            elif key in valued:
                if not eq:
                    i += 1
                    if i >= len(argv):
                        raise RoutineError(f"--{key} needs a value")
                    val = argv[i]
                if key in _MULTI:
                    opt.setdefault(key, []).append(val)
                else:
                    opt[key] = val
            else:
                raise RoutineError(f"unknown option --{key}")
        else:
            pos.append(a)
        i += 1
    return pos, opt


def _budget(v) -> float | None:
    if v is None:
        return None
    try:
        b = float(str(v).lstrip("$"))
    except ValueError:
        raise RoutineError(f"a budget is dollars, e.g. 0.50: {v!r}") from None
    if b < 0:
        raise RoutineError("a budget is zero or more dollars")
    return b


def _usd(x: float) -> str:
    if x == 0:
        return "$0"
    return f"${x:.2f}" if x >= 0.01 else f"${x:.4f}"


# ── vibe run ────────────────────────────────────────────────────────────────

RUN_USAGE = """usage: vibe run "<task>" [--agent NAME | --flow NAME] [--provider P] [--model M]
                [--mode agent|plan|ask] [--budget USD] [--allow RULE]…
                [--image PATH]… [--unattended] [--no-notify]
       vibe run --routine NAME

--agent gives the task to a member of the crew (`vibe crew`); --flow carries
it through a workflow (`vibe flow`). --allow lets the run do one thing without
asking — see `vibe routine allow`. --image sends a picture with the task
(PNG, JPEG, GIF or WebP; up to four)."""


def verb_run(argv: list[str], confirm=None) -> int:
    """`confirm` is the terminal's yes/no prompt; it is used only when a person
    is at a terminal and --unattended was not given."""
    try:
        pos, opt = _opts(argv, valued=_VALUED | {"image"})
        images = []
        for path in opt.get("image") or []:
            full, why = pictures.attachable(path)
            if why:
                raise RoutineError(f"--image {path}: {why}")
            images.append(full)
        if len(images) > 4:
            raise RoutineError("at most four pictures go with one task")
        if opt.get("routine"):
            r = routines.load(opt["routine"])
            return runner.run(r["task"], routine=r["name"],
                              provider=r.get("provider", ""),
                              model=r.get("model", ""),
                              mode=r.get("mode") or "",
                              budget=_budget(r.get("budget")),
                              agent=r.get("agent", ""),
                              flow=r.get("flow", ""),
                              allow=r.get("allow"),
                              notify=not opt.get("no-notify"))
        if opt.get("agent") and opt.get("flow"):
            raise RoutineError("--agent or --flow, not both")
        task = " ".join(pos).strip()
        if not task and not sys.stdin.isatty():
            task = sys.stdin.read().strip()
        if not task:
            print(RUN_USAGE)
            return 2
        attended = (confirm is not None and not opt.get("unattended")
                    and sys.stdin.isatty() and sys.stderr.isatty())
        try:
            rules = allow.parse(opt.get("allow"))
        except allow.AllowError as e:
            raise RoutineError(str(e)) from None
        return runner.run(task, provider=opt.get("provider", ""),
                          allow=rules,
                          model=opt.get("model", ""),
                          mode=opt.get("mode") or "",
                          budget=_budget(opt.get("budget")),
                          agent=opt.get("agent", ""),
                          flow=opt.get("flow", ""),
                          notify=bool(opt.get("unattended")) and not opt.get("no-notify"),
                          confirm=confirm if attended else None, images=images)
    except RoutineError as e:
        print(f"vibe run: {e}")
        return 2


# ── vibe routine ────────────────────────────────────────────────────────────

ROUTINE_USAGE = """usage: vibe routine                       list them, with the next and last run
       vibe routine add NAME SCHEDULE "<task>" [--agent NAME | --flow NAME] [--provider P]
                        [--model M] [--mode agent|plan|ask] [--budget USD]
                        [--allow RULE]… [--off] [--replace]
       vibe routine show NAME             its settings and its last runs
       vibe routine run NAME              run it now
       vibe routine on|off NAME           start or stop its timer
       vibe routine allow NAME RULE…      let it do these without asking
       vibe routine disallow NAME RULE…|--all
       vibe routine rm NAME               remove it and its timer
       vibe routine sync                  rebuild every timer from the routines
       vibe routine linger [on|off]       run routines while you are logged out

SCHEDULE is a systemd calendar: daily, hourly, 07:30, 'Mon..Fri 08:00',
'*:0/30' (every half hour), 'Sun 21:00'. Routines run in Agent mode with
nobody at the desk: anything that would ask first is asked over the chat app
(`vibe channel`), or declined and logged when there is none.
--agent has a member of the crew do it, with its own settings; --flow carries
it through a workflow.

An allow RULE is what the routine may do without asking anyone:
  write_file                 the whole tool          mcp:SERVER   all its tools
  write_file:~/notes         writes inside a folder  (edit_file:, move_file: too)
  bash:git -C ~/notes pull   this one command        bash:ls *    with any arguments
  desktop_action:NAME        one action              desktop_setting:KEY   one setting"""


def _list() -> int:
    rows = routines.all_routines()
    if not rows:
        print("no routines — `vibe routine add NAME SCHEDULE \"<task>\"`")
        return 0
    for r in rows:
        if r.get("broken"):
            print(f"  {r['name']:<16} (its file does not read)")
            continue
        on = "on " if r.get("enabled", True) else "off"
        try:
            nxt = routines.calendar(r["schedule"]) if r.get("enabled", True) else ""
        except RoutineError:
            nxt = "(schedule no longer parses)"
        last = jobs.last_for(r["name"])
        tail = f"last {jobs.state(last)} {last['started'][5:16]}" if last else "never run"
        print(f"  {r['name']:<16} {on} {r['schedule']:<18} "
              f"{('next ' + nxt) if nxt else '':<36} {tail}")
    if not routines.linger():
        print(f"\n  {LINGER_OFF_NOTE}")
    return 0


LINGER_OFF_NOTE = ("routines run while you are logged in — `vibe routine "
                   "linger on` runs them when you are not")


def _linger(rest: list[str]) -> int:
    if not rest:
        on = routines.linger()
        print("linger on — routines run while you are logged out too" if on
              else "linger off — " + LINGER_OFF_NOTE)
        return 0
    if len(rest) != 1 or rest[0] not in ("on", "off"):
        print("usage: vibe routine linger [on|off]")
        return 2
    want = rest[0] == "on"
    why = routines.set_linger(want)
    if why:
        print(f"⚠ loginctl said: {why}")
        return 1
    print("linger on — routines run while you are logged out too, and after "
          "a restart before anyone logs in" if want else
          "linger off — routines run while you are logged in")
    return 0


def _allow(name: str, rules: list[str]) -> int:
    r = routines.load(name)
    if not rules:
        have = r.get("allow") or []
        print(f"{name} may do without asking: " + (", ".join(have) if have else "nothing"))
        return 0
    r["allow"] = [*(r.get("allow") or []), *rules]
    routines.save(r)
    print(f"{name} may now do without asking: {', '.join(r.get('allow') or [])}")
    return 0


def _disallow(name: str, rules: list[str], everything: bool) -> int:
    from vibe import allow
    r = routines.load(name)
    have = r.get("allow") or []
    if everything:
        drop = set(have)
    else:
        if not rules:
            print("usage: vibe routine disallow NAME RULE…|--all")
            return 2
        try:
            drop = set(allow.parse(rules))
        except allow.AllowError as e:
            raise RoutineError(str(e)) from None
        missing = drop - set(have)
        if missing:
            raise RoutineError(f"{name} does not allow {', '.join(sorted(missing))} — "
                               f"it allows: {', '.join(have) or 'nothing'}")
    r["allow"] = [x for x in have if x not in drop]
    routines.save(r)
    left = r.get("allow") or []
    print(f"{name} may do without asking: {', '.join(left) if left else 'nothing'}")
    return 0


def _show(name: str) -> int:
    r = routines.load(name)
    print(f"{r['name']}  ({'on' if r.get('enabled', True) else 'off'})")
    print(f"  schedule  {r['schedule']}")
    if r.get("enabled", True):
        try:
            print(f"  next      {routines.calendar(r['schedule'])}")
        except RoutineError as e:
            print(f"  next      {e}")
    theirs = "(the member's)" if r.get("agent") else ""
    if r.get("agent"):
        print(f"  crew      {r['agent']}")
    if r.get("flow"):
        print(f"  flow      {r['flow']}")
    prov = r.get("provider") or ""
    print(f"  backend   {prov or theirs or '(the current one)'}"
          + (f" · {r['model']}" if r.get("model") else ""))
    print(f"  mode      {r.get('mode') or theirs or modes.AGENT}")
    if r.get("budget") is not None:
        print(f"  budget    {_usd(float(r['budget']))} a run")
    rules = r.get("allow") or []
    print(f"  allowed   " + (rules[0] if rules else
                             "nothing — every action asks over the chat app, "
                             "or is declined"))
    for rule in rules[1:]:
        print(f"            {rule}")
    print(f"  task      {r['task']}")
    rows = jobs.recent(5, name)
    if rows:
        print("  last runs")
        for j in rows:
            n = len(jobs.declined(j["id"]))
            print(f"    {j['id'][:8]}  {j['started'][:16]}  {jobs.state(j):<8} "
                  f"{_usd(spend.job_total(j['id']))}"
                  + (f"  [{jobs.not_allowed(n)}]" if n else ""))
    return 0


def _add(pos: list[str], opt: dict) -> int:
    if len(pos) < 3:
        print(ROUTINE_USAGE)
        return 2
    name, schedule, task = pos[0], pos[1], " ".join(pos[2:]).strip()
    routines.check_name(name)
    exists = (routines.routines_dir() / f"{name}.json").exists()
    if exists and not opt.get("replace"):
        raise RoutineError(f"{name} already exists — `--replace` to overwrite it, "
                           f"or `vibe routine rm {name}`")
    r = {"name": name, "schedule": schedule, "task": task,
         "enabled": not opt.get("off")}
    if opt.get("provider"):
        r["provider"] = opt["provider"]
    if opt.get("model"):
        r["model"] = opt["model"]
    if opt.get("mode"):
        r["mode"] = opt["mode"]
    if opt.get("budget") is not None:
        r["budget"] = _budget(opt["budget"])
    if opt.get("agent"):
        r["agent"] = opt["agent"]
    if opt.get("flow"):
        r["flow"] = opt["flow"]
    if opt.get("allow"):
        r["allow"] = opt["allow"]
    routines.save(r)
    why = routines.install(r)
    nxt = routines.calendar(schedule)
    print(f"{'replaced' if exists else 'added'} {name} — "
          + (f"next run {nxt}" if r["enabled"] else "off"))
    if why:
        print(f"⚠ the timer was written but systemd said: {why}")
        return 1
    return 0


def _set_enabled(name: str, on: bool) -> int:
    r = routines.load(name)
    r["enabled"] = on
    routines.save(r)
    why = routines.install(r)
    if why:
        print(f"⚠ systemd said: {why}")
        return 1
    print(f"{name} {'on — next run ' + routines.calendar(r['schedule']) if on else 'off'}")
    return 0


def _run_now(name: str, opt: dict) -> int:
    r = routines.load(name)
    from vibe import halt
    if halt.held() is not None:
        print(f"not run: {halt.WHY} — `vibe resume` starts work again")
        return runner.EXIT_STOPPED
    if opt.get("background"):
        # The window's way: its own process, under the same unit the timer
        # starts, so it cannot touch the window's backend or block its turn.
        rc, msg = routines._systemctl("start", "--no-block",
                                      routines.service_name(name))
        if rc != 0:
            print(f"⚠ systemd said: {msg}")
            return 1
        print(f"{name} started — a notification says when it is done; "
              f"`/jobs` lists it")
        return 0
    return verb_run(["--routine", r["name"]])


def verb_routine(argv: list[str]) -> int:
    try:
        pos, opt = _opts(argv)
        if not pos or pos[0] in ("list", "ls"):
            return _list()
        sub, rest = pos[0], pos[1:]
        if sub == "add":
            return _add(rest, opt)
        if sub == "linger":
            return _linger(rest)
        if sub == "allow":
            if not rest:
                print(ROUTINE_USAGE)
                return 2
            return _allow(rest[0], [*rest[1:], *(opt.get("allow") or [])])
        if sub == "disallow":
            if not rest:
                print(ROUTINE_USAGE)
                return 2
            return _disallow(rest[0], rest[1:], bool(opt.get("all")))
        if sub in ("show", "run", "on", "off", "rm", "remove") and len(rest) != 1:
            print(ROUTINE_USAGE)
            return 2
        if sub == "show":
            return _show(rest[0])
        if sub == "run":
            return _run_now(rest[0], opt)
        if sub in ("on", "off"):
            return _set_enabled(rest[0], sub == "on")
        if sub in ("rm", "remove"):
            why = routines.remove(rest[0])
            print(f"removed {rest[0]}" + (f" (systemd said: {why})" if why else ""))
            return 0
        if sub == "sync":
            problems = routines.sync()
            for p in problems:
                print(f"⚠ {p}")
            print(f"{len(routines.all_routines())} routine(s), "
                  f"{len(problems)} problem(s)")
            return 1 if problems else 0
        print(ROUTINE_USAGE)
        return 2
    except RoutineError as e:
        print(f"vibe routine: {e}")
        return 2


# ── vibe jobs ───────────────────────────────────────────────────────────────

JOBS_USAGE = """usage: vibe jobs [N]          the last N runs (20)
       vibe jobs show ID      one run: what it was asked, did, cost and answered"""


def _jobs_show(prefix: str) -> int:
    j = jobs.get(prefix)
    if j is None:
        print(f"no single job starts with {prefix!r}")
        return 1
    print(f"job {j['id']}  {jobs.state(j)}"
          + (f"  (routine {j['routine']})" if j["routine"] else "")
          + ("  (from the chat app)" if j["origin"] == "chat" else "")
          + (f"  (webhook {j['origin'][5:]})" if (j["origin"] or "").startswith("hook:")
             else "")
          + (f"  (crew {j['agent']})" if j["agent"] else "")
          + (f"  (flow {j['flow']})" if j["flow"] else ""))
    if j["parent"]:
        up = jobs.get(j["parent"])
        print(f"  for       "
              + (f"job {jobs.short(up['id'])}" if up is not None else "a chat turn"))
    print(f"  started   {j['started']}" + (f"   ended {j['ended']}" if j["ended"] else ""))
    print(f"  backend   {j['provider']} · {j['model']}   mode {j['mode']}")
    print(f"  cost      {_usd(spend.job_total(j['id']))}")
    print(f"  task      {j['task']}")
    refused = jobs.declined(j["id"])
    if refused:
        print(f"  not allowed ({len(refused)})")
        print(jobs.declined_line(refused, keep=50, bullet="    • "))
    pics = jobs.pictures(j["id"])
    if pics:
        from vibe import pictures
        print(f"  pictures ({len(pics)})")
        for meta in pics:
            print(f"    • {meta.get('title', '')}  {pictures.wire(meta)['src']}")
    ev = jobs.events(j["id"])
    if ev:
        print("  log")
        for e in ev:
            print(f"    {e['at'][11:19]}  {e['kind']:<8} {e['detail'] or ''}")
    kids = jobs.children(j["id"])
    if kids:
        print("  steps" if j["flow"] else "  crew")
        for k in kids:
            print(f"    {jobs.short(k['id']):<11} {k['agent'] or '?':<14} "
                  f"{jobs.state(k):<8} {_usd(spend.job_total(k['id'])):>7}")
    if j["error"]:
        print(f"  why       {j['error']}")
    if j["result"]:
        print("  answer")
        for line in j["result"].splitlines():
            print(f"    {line}")
    return 0


def verb_jobs(argv: list[str]) -> int:
    if argv and argv[0] == "show":
        if len(argv) != 2:
            print(JOBS_USAGE)
            return 2
        return _jobs_show(argv[1])
    n = 20
    if argv:
        try:
            n = max(1, min(500, int(argv[0])))
        except ValueError:
            print(JOBS_USAGE)
            return 2
    rows = jobs.recent(n)
    from vibe import halt
    if halt.held() is not None:
        print(f"E-STOP: everything is stopped ({halt.since() or 'held'}) — "
              f"`vibe resume` starts work again\n")
    if not rows:
        print("no runs yet — `vibe run \"<task>\"`, or a routine")
        return 0
    for j in rows:
        who = j["routine"] or (f"crew {j['agent']}" if j["agent"]
                               else f"flow {j['flow']}" if j["flow"]
                               else "chat" if j["origin"] == "chat"
                               else f"hook {j['origin'][5:]}"
                               if (j["origin"] or "").startswith("hook:") else "-")
        task = j["task"].replace("\n", " ")
        if len(task) > 48:
            task = task[:47] + "…"
        n = len(jobs.declined(j["id"]))
        print(f"  {jobs.short(j['id']):<10}  {j['started'][5:16]}  {who:<14} "
              f"{jobs.state(j):<8} {_usd(spend.job_total(j['id'])):>7}  {task}"
              + (f"  [{jobs.not_allowed(n)}]" if n else ""))
    return 0


def verb_routine_window(argv: list[str]) -> int:
    """`/routine` in the chat window. The same verbs, except that `run` starts
    the routine's own unit instead of running it inside the window's engine —
    runner.run() sets the backend for the process it is in."""
    if argv and argv[0] == "run" and "--background" not in argv:
        argv = [*argv, "--background"]
    return verb_routine(argv)
