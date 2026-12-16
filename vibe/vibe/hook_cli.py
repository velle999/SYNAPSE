"""hook_cli.py — `vibe hook`: tasks started by a web request.

Plain print() like routine_cli: the window runs it through serve.py's slash
table with stdout captured into a tool record. The same no-argparse rule —
see routine_cli.py.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
import urllib.request

from vibe import hooks, jobs, spend
from vibe.hooks import HookError
from vibe.routines import RoutineError
from vibe.routine_cli import _budget, _opts, _usd

_VALUED = {"task", "agent", "flow", "provider", "model", "mode", "budget",
           "allow", "per-hour"}
_FLAGS = {"off", "replace", "new", "all"}

USAGE = """usage: vibe hook                          the webhooks, where they listen, their last call
       vibe hook add NAME [--task "<what to do with it>"] [--agent NAME | --flow NAME]
                     [--provider P] [--model M] [--mode agent|plan|ask] [--budget USD]
                     [--allow RULE]… [--per-hour N] [--off] [--replace]
       vibe hook show NAME              its settings, its address, its last calls
       vibe hook token NAME [--new]     its token; --new makes another (the old one stops)
       vibe hook on|off NAME            take calls, or refuse them
       vibe hook allow NAME RULE…       let it do these without asking
       vibe hook disallow NAME RULE…|--all
       vibe hook test NAME ["<body>"]   call it, as a sender would
       vibe hook listen [IP:PORT|default]   where the listener is (127.0.0.1:8737)
       vibe hook rm NAME

A call is POST <address>/hook/NAME with the token as `Authorization: Bearer
TOKEN` (or X-Vibe-Token, X-Gitlab-Token, ?token=, or a GitHub, Gitea or
Forgejo signature with the token as the webhook's secret),
and a body of up to 64 KB. The answer is the job's id; the result goes to the
job log, a notification and the chat app, never back to the caller.
--task says what to do with what arrives; {body} puts it at that point, and
{event} is the sender's event name. --per-hour caps the calls (12)."""


def _target(h: dict) -> str:
    if h.get("agent"):
        return f"crew {h['agent']}"
    if h.get("flow"):
        return f"flow {h['flow']}"
    return "assistant"


def _list() -> int:
    rows = hooks.all_hooks()
    if not rows:
        print("no webhooks — `vibe hook add NAME --task \"<what to do with it>\"`")
        return 0
    for h in rows:
        if h.get("broken"):
            print(f"  {h['name']:<16} (its file does not read)")
            continue
        on = "on " if h.get("enabled", True) else "off"
        last = hooks.last_call(h["name"])
        tail = (f"last {jobs.state(last)} {last['started'][5:16]}" if last
                else "never called")
        print(f"  {h['name']:<16} {on} {_target(h):<22} {tail}")
    print(f"\n  listening on {hooks.listen()}"
          + ("" if hooks.is_loopback(hooks.listen()) else
             " — reachable from the network"))
    return 0


def _show(name: str) -> int:
    h = hooks.load(name)
    print(f"{name}  ({'on' if h.get('enabled', True) else 'off'})")
    print(f"  address   POST {hooks.url(name)}")
    print(f"  goes to   {_target(h)}")
    theirs = "(the member's)" if h.get("agent") else ""
    print(f"  backend   {h.get('provider') or theirs or '(the current one)'}"
          + (f" · {h['model']}" if h.get("model") else ""))
    print(f"  mode      {h.get('mode') or theirs or 'agent'}")
    if h.get("budget") is not None:
        print(f"  budget    {_usd(float(h['budget']))} a call")
    print(f"  calls     at most {h.get('per_hour') or hooks.PER_HOUR} an hour")
    rules = h.get("allow") or []
    print("  allowed   " + (rules[0] if rules else
                             "nothing — every action asks over the chat app, "
                             "or is declined"))
    for r in rules[1:]:
        print(f"            {r}")
    print(f"  task      {h.get('task') or '(what arrives, as it is)'}")
    print(f"  token     `vibe hook token {name}`")
    print(f"\n  curl -H \"Authorization: Bearer $(vibe hook token {name})\" "
          f"--data-binary @payload.json {hooks.url(name)}")
    rows = hooks.recent(name)
    if rows:
        print("\n  last calls")
        for j in rows:
            print(f"    {j['id'][:8]}  {j['started'][:16]}  {jobs.state(j):<8} "
                  f"{_usd(spend.job_total(j['id']))}")
    return 0


def _add(pos: list[str], opt: dict) -> int:
    if len(pos) != 1:
        print(USAGE)
        return 2
    name = hooks.check_name(pos[0])
    exists = (hooks.hooks_dir() / f"{name}.json").exists()
    if exists and not opt.get("replace"):
        raise HookError(f"{name} already exists — `--replace` to change it "
                        f"(its token stays), or `vibe hook rm {name}`")
    h = {"name": name, "enabled": not opt.get("off")}
    for k in ("task", "agent", "flow", "provider", "model", "mode"):
        if opt.get(k):
            h[k] = opt[k]
    if opt.get("budget") is not None:
        h["budget"] = _budget(opt["budget"])
    if opt.get("allow"):
        h["allow"] = opt["allow"]
    if opt.get("per-hour") is not None:
        try:
            h["per_hour"] = int(opt["per-hour"])
        except ValueError:
            raise HookError("--per-hour is a number of calls") from None
    hooks.save(h)
    tok = hooks.token(name) if exists else ""
    if not tok:
        tok = hooks.new_token(name)
    why = hooks.socket_on()
    print(f"{'replaced' if exists else 'added'} {name} — POST {hooks.url(name)}")
    if not exists:
        print(f"  token  {tok}")
        print("  Send it as `Authorization: Bearer <token>`. `vibe hook token "
              f"{name}` shows it again.")
    if why:
        print(f"⚠ the listener did not start: {why}")
        return 1
    return 0


def _token(name: str, new: bool) -> int:
    hooks.load(name)
    tok = hooks.new_token(name) if new or not hooks.token(name) else hooks.token(name)
    print(tok)
    if new:
        print("the old token no longer works", file=sys.stderr)
    return 0


def _set_enabled(name: str, on: bool) -> int:
    h = hooks.load(name)
    h["enabled"] = on
    hooks.save(h)
    print(f"{name} {'on — takes calls' if on else 'off — refuses calls (403)'}")
    return 0


def _allow(name: str, rules: list[str]) -> int:
    h = hooks.load(name)
    if not rules:
        have = h.get("allow") or []
        print(f"{name} may do without asking: " + (", ".join(have) if have else "nothing"))
        return 0
    h["allow"] = [*(h.get("allow") or []), *rules]
    hooks.save(h)
    print(f"{name} may now do without asking: {', '.join(h.get('allow') or [])}")
    return 0


def _disallow(name: str, rules: list[str], everything: bool) -> int:
    from vibe import allow
    h = hooks.load(name)
    have = h.get("allow") or []
    if everything:
        drop = set(have)
    else:
        if not rules:
            print("usage: vibe hook disallow NAME RULE…|--all")
            return 2
        try:
            drop = set(allow.parse(rules))
        except allow.AllowError as e:
            raise HookError(str(e)) from None
        missing = drop - set(have)
        if missing:
            raise HookError(f"{name} does not allow {', '.join(sorted(missing))} — "
                            f"it allows: {', '.join(have) or 'nothing'}")
    h["allow"] = [x for x in have if x not in drop]
    hooks.save(h)
    left = h.get("allow") or []
    print(f"{name} may do without asking: {', '.join(left) if left else 'nothing'}")
    return 0


def _test(name: str, body: str) -> int:
    """POST to this hook as a sender would — through the real listener."""
    hooks.load(name)
    data = (body or '{"test": true}').encode()
    req = urllib.request.Request(hooks.url(name), data=data, method="POST",
                                 headers={"Authorization": f"Bearer {hooks.token(name)}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            code, text = r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        code, text = e.code, e.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as e:
        print(f"nothing answered at {hooks.url(name)}: {getattr(e, 'reason', e)} — "
              f"`systemctl --user status {hooks.SOCKET}`")
        return 1
    try:
        said = json.loads(text)
    except ValueError:
        said = {"error": text.strip()}
    if code == 202:
        print(f"accepted — job {said.get('job', '?')[:8]}; `vibe jobs show "
              f"{said.get('job', '')[:8]}` follows it")
        return 0
    print(f"{code}: {said.get('error', text.strip())}")
    return 1


def _listen(rest: list[str]) -> int:
    if not rest:
        print(f"listening on {hooks.listen()}")
        return 0
    if len(rest) != 1:
        print("usage: vibe hook listen [IP:PORT|default]")
        return 2
    why = hooks.set_listen(rest[0])
    addr = hooks.listen()
    print(f"listening on {addr}" + (" — note: any machine that can reach this "
                                     "address can try a token" if not hooks.is_loopback(addr)
                                     else ""))
    if why:
        print(f"⚠ systemd said: {why}")
        return 1
    return 0


def run_job(job: str) -> int:
    """`vibe hook job <id>`: one call's task, in its own process. The listener
    wrote the task to the spool and started this."""
    from vibe import channel, runner
    d = channel.spool_take(job, kind="hook")
    if d is None:
        print(f"vibe hook job: no task waiting for {job}", file=sys.stderr)
        return 1
    name = str(d.get("hook") or "")
    try:
        h = hooks.load(name)
    except HookError as e:
        jobs.create(job, str(d.get("task", "")), origin=f"hook:{name}")
        jobs.event(job, "error", str(e))
        jobs.finish(job, "failed", error=str(e))
        return 1
    return runner.run(str(d.get("task", "")), job=job, hook=name,
                      agent=h.get("agent", ""), flow=h.get("flow", ""),
                      provider=h.get("provider", ""), model=h.get("model", ""),
                      mode=h.get("mode") or "",
                      budget=_budget(h.get("budget")), allow=h.get("allow"),
                      origin=f"hook:{name}", out=io.StringIO())


# Each is a process of its own, never the window's engine. serve.py reads this
# too: a hint naming one of them stays `vibe hook …` in the window.
WINDOW_REFUSES = ("serve", "job")


def verb_hook(argv: list[str], window: bool = False) -> int:
    try:
        pos, opt = _opts(argv, _VALUED, _FLAGS)
        if not pos or pos[0] in ("list", "ls"):
            return _list()
        sub, rest = pos[0], pos[1:]
        if sub in WINDOW_REFUSES and window:
            print(f"`vibe hook {sub}` runs on its own, not in the window")
            return 2
        if sub == "add":
            return _add(rest, opt)
        if sub == "listen":
            return _listen(rest)
        if sub == "serve":
            from vibe import hookd
            return hookd.serve()
        if sub == "job" and len(rest) == 1:
            return run_job(rest[0])
        if sub == "allow" and rest:
            return _allow(rest[0], [*rest[1:], *(opt.get("allow") or [])])
        if sub == "disallow" and rest:
            return _disallow(rest[0], rest[1:], bool(opt.get("all")))
        if sub == "test" and rest:
            return _test(rest[0], " ".join(rest[1:]))
        if sub in ("show", "token", "on", "off", "rm", "remove") and len(rest) == 1:
            if sub == "show":
                return _show(rest[0])
            if sub == "token":
                return _token(rest[0], bool(opt.get("new")))
            if sub in ("on", "off"):
                return _set_enabled(rest[0], sub == "on")
            hooks.remove(rest[0])
            print(f"removed {rest[0]} — its token no longer works")
            if not hooks.all_hooks():
                why = hooks.socket_off()
                print("no webhooks left — the listener is off"
                      + (f" (systemd said: {why})" if why else ""))
            return 0
        print(USAGE)
        return 2
    except (HookError, RoutineError) as e:
        print(f"vibe hook: {e}")
        return 2


def verb_hook_window(argv: list[str]) -> int:
    return verb_hook(argv, window=True)
