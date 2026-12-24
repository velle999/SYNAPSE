"""mcp_cli.py — `vibe mcp`: the MCP servers whose tools the assistant may use.

Plain print() like crew_cli: the window runs it through serve.py's slash table
with stdout captured into a tool record. See mcp_host.py for what a server is.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from vibe import mcp_host
from vibe.mcp_host import MCPConfigError

MCP_USAGE = """usage: vibe mcp                          list the servers
       vibe mcp add NAME [--env KEY=VALUE]... -- COMMAND [ARG...]
                                         a server this computer runs
       vibe mcp add NAME --url URL [--header "Name: value"]... [--sse]
                    [--oauth [--client-id ID] [--client-secret]]
                                         a server at a URL: Streamable HTTP,
                                         or the older SSE transport; --oauth
                                         for one you sign in to
       vibe mcp login NAME               sign in to it in the browser
       vibe mcp logout NAME              forget the sign-in
       vibe mcp import FILE [NAME...]    servers from another client's config
                                         (Claude Desktop, Claude Code, Cursor)
       vibe mcp tools NAME               connect, and list its tools
       vibe mcp allow NAME TOOL...|--all let tools run without asking
       vibe mcp ask NAME TOOL...|--all   ask before them again
       vibe mcp on|off NAME              offer its tools, or stop
       vibe mcp timeout NAME SECONDS     how long one call may take (60)
       vibe mcp log NAME                 what the server printed
       vibe mcp rm NAME                  remove it

The assistant uses a server's tools in agent mode, and in plan mode the ones
the server marks read-only. Every tool asks you first until you allow it.
--replace on add or import overwrites a server of the same name.
--client-id is for a server that does not register vibe by itself; with
--client-secret, vibe asks for the secret."""


def _say_missing() -> None:
    m = mcp_host.missing()
    if m:
        print(f"⚠ {m}")


def _target(e: dict) -> str:
    """What it runs or where it is, with the names of its env or headers in
    front — never their values, which are often keys."""
    if mcp_host.kind(e) == "stdio":
        t = " ".join([e["command"], *e.get("args", [])])
        names = sorted(e.get("env") or {})
    else:
        t = e["url"] + (" (SSE)" if mcp_host.transport(e) == "sse" else "")
        names = sorted(e.get("headers") or {})
    return (f"[{', '.join(names)}] " if names else "") + t


def _signin(name: str, e: dict) -> str:
    """"signed in", "not signed in", or "" for a server without OAuth."""
    from vibe import mcp_oauth
    if mcp_oauth.settings(e) is None:
        return ""
    return "signed in" if mcp_oauth.signed_in(name) else "not signed in"


def _list() -> int:
    why = mcp_host.problem()
    if why:
        raise MCPConfigError(f"{why}. No server in it is used until it does.")
    rows = mcp_host.servers()
    if not rows:
        print("no MCP servers — `vibe mcp add NAME -- COMMAND ARGS`, "
              "`vibe mcp add NAME --url URL`, or `vibe mcp import FILE`")
        _say_missing()
        return 0
    for name, e in sorted(rows.items()):
        state = "off" if e.get("disabled") else "on"
        allow = e.get("allow") or []
        asks = ("runs without asking" if "*" in allow else
                f"{len(allow)} allowed" if allow else "")
        asks = ", ".join(x for x in (_signin(name, e), asks) if x)
        t = _target(e)
        if len(t) > 60:
            t = t[:59] + "…"
        print(f"  {name:<14} {state:<4} {t:<60} {asks}".rstrip())
    print(f"\n{mcp_host.config_path()}")
    _say_missing()
    return 0


def _pairs(vals: list[str], sep: str, what: str) -> dict:
    out = {}
    for v in vals:
        k, s, val = v.partition(sep)
        if not s or not k.strip():
            raise MCPConfigError(f"{what} is NAME{sep}VALUE: {v!r}")
        out[k.strip()] = val.strip() if sep == ":" else val
    return out


def _connect_report(name: str, e: dict) -> None:
    """Connect once and say what came of it."""
    if mcp_host.missing():
        return
    c = mcp_host.host().conn(name, e)
    if c.live():
        n = len(c.tools)
        print(f"connected: {n} tool{'s' if n != 1 else ''} — `vibe mcp tools {name}`")
    elif c.needs_login:
        print(f"it signs in with OAuth — `vibe mcp login {name}` opens the browser")
    elif c.error:
        print(f"⚠ it did not connect: {c.error}")
        if mcp_host.kind(e) == "stdio":
            print(f"  what it printed: `vibe mcp log {name}`")
    else:
        print(f"still starting after {int(mcp_host.CONNECT_WAIT)} s — "
              f"`vibe mcp tools {name}` in a moment")


def _add(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-"):
        print(MCP_USAGE)
        return 2
    name, rest = argv[0], argv[1:]
    mcp_host.check_name(name)
    env, headers, url, replace, cmd = [], [], None, False, None
    sse = oauth = ask_secret = False
    client_id = None
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == "--":
            cmd = rest[i + 1:]
            break
        key, eq, val = a.partition("=") if a.startswith("--") else (a, "", "")
        if key in ("--env", "--header", "--url", "--client-id"):
            if not eq:
                i += 1
                if i >= len(rest):
                    raise MCPConfigError(f"{key} needs a value")
                val = rest[i]
            {"--env": env, "--header": headers}.get(key, []).append(val)
            if key == "--url":
                url = val
            if key == "--client-id":
                client_id, oauth = val, True
        elif a == "--replace":
            replace = True
        elif a == "--sse":
            sse = True
        elif a == "--oauth":
            oauth = True
        elif a == "--client-secret":
            ask_secret = oauth = True
        elif a.startswith("-"):
            raise MCPConfigError(f"unknown option {a} — the server's own command "
                                 f"goes after --")
        else:
            # `vibe mcp add NAME npx -y pkg`: a command without the `--`.
            cmd = rest[i:]
            break
        i += 1
    if bool(cmd) == bool(url):
        raise MCPConfigError("give the server a command (after --) or a --url, not both")
    if url and env:
        raise MCPConfigError("--env is for a server this computer runs")
    if cmd and (headers or sse or oauth):
        raise MCPConfigError("--header, --sse and --oauth are for a server at a URL")
    if name in mcp_host.servers() and not replace:
        raise MCPConfigError(f"there is a server called {name} already — "
                             f"--replace to overwrite it")
    if cmd:
        e = {"command": cmd[0], "args": cmd[1:]}
        if env:
            e["env"] = _pairs(env, "=", "--env")
    else:
        e = {"type": "sse" if sse else "http", "url": url}
        if headers:
            e["headers"] = _pairs(headers, ":", "--header")
        if oauth:
            o = {}
            if client_id:
                o["client_id"] = client_id
            if ask_secret:
                o["client_secret"] = _read_secret()
            e["oauth"] = o or True
    e = mcp_host.put(name, e)
    print(f"added {name}: {_target(e)}")
    _say_missing()
    _connect_report(name, e)
    return 0


def _read_secret() -> str:
    """The client secret, asked for — never taken as an argument, where it
    would sit in the shell's history and in `ps` for anyone to read."""
    if not sys.stdin.isatty():
        v = sys.stdin.readline().strip()
    else:
        import getpass
        v = getpass.getpass("client secret: ").strip()
    if not v:
        raise MCPConfigError("no client secret given")
    return v


def _login(name: str, say=print) -> int:
    """`say` takes the browser's address as soon as there is one: the
    window draws it while the sign-in is still going on."""
    from vibe import mcp_oauth
    e = _need(name)
    if mcp_host.kind(e) != "http":
        raise MCPConfigError(f"{name} runs on this computer — there is nothing to sign in to")
    m = mcp_host.missing()
    if m:
        print(m)
        return 1
    if mcp_oauth.settings(e) is None:
        e = mcp_host.update(name, lambda x: x.__setitem__("oauth", True))
    why = mcp_oauth.login(name, e, say=say)
    if why:
        print(f"not signed in to {name}: {why}")
        return 1
    print(f"signed in to {name} — the assistant can use its tools "
          f"(`vibe mcp tools {name}`)")
    return 0


def _logout(name: str) -> int:
    from vibe import mcp_oauth
    _need(name)
    was = mcp_oauth.signed_in(name)
    mcp_oauth.logout(name)
    print(f"signed out of {name}" if was else f"{name} had no sign-in kept")
    return 0


def _import(argv: list[str], replace: bool) -> int:
    if not argv:
        print(MCP_USAGE)
        return 2
    path = Path(argv[0]).expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise MCPConfigError(f"{path} does not read: {e.strerror}") from None
    except ValueError as e:
        raise MCPConfigError(f"{path} is not JSON: {e}") from None
    found = None
    if isinstance(data, dict):
        for key in ("mcpServers", "servers"):
            if isinstance(data.get(key), dict):
                found = data[key]
                break
        if found is None and data and all(isinstance(v, dict) and mcp_host.kind(v)
                                          for v in data.values()):
            found = data
    if not found:
        raise MCPConfigError(f"no servers in {path} — it needs an \"mcpServers\" object")
    want = set(argv[1:])
    have = mcp_host.servers()
    added = 0
    for name, e in found.items():
        if want and name not in want:
            continue
        try:
            mcp_host.check_name(name)
            if name in have and not replace:
                print(f"  {name}: skipped — there is one already (--replace)")
                continue
            mcp_host.put(name, e)
        except MCPConfigError as err:
            print(f"  {name}: skipped — {err}")
            continue
        print(f"  {name}: {_target(mcp_host.servers()[name])}")
        added += 1
    missing = want - set(found)
    if missing:
        print(f"  not in {path.name}: {', '.join(sorted(missing))}")
    print(f"imported {added} server{'s' if added != 1 else ''}"
          + (" — `vibe mcp tools NAME` connects one" if added else ""))
    _say_missing()
    return 0 if added else 1


def _need(name: str) -> dict:
    e = mcp_host.servers().get(name)
    if e is None:
        raise MCPConfigError(mcp_host.problem() or
                             f"no server called {name} — `vibe mcp` lists them")
    return e


def _tools(name: str) -> int:
    e = _need(name)
    m = mcp_host.missing()
    if m:
        print(m)
        return 1
    c = mcp_host.host().conn(name, e)
    if not c.live():
        print(f"{name} did not connect: {c.error or 'it is still starting — try again'}")
        if c.needs_login:
            return 1
        if mcp_host.kind(e) == "stdio":
            print(f"what it printed: `vibe mcp log {name}`")
        return 1
    allow = e.get("allow") or []
    print(f"{name}: {len(c.tools)} tool{'s' if len(c.tools) != 1 else ''}"
          + ("  (off — the assistant is not offered them)" if e.get("disabled") else ""))
    for t in c.tools:
        ro = bool(t.annotations is not None and t.annotations.read_only_hint)
        runs = "runs" if ("*" in allow or t.name in allow) else "asks"
        desc = " ".join((t.description or t.title or "").split())
        if len(desc) > 60:
            desc = desc[:59] + "…"
        print(f"  {t.name:<26} {'read-only' if ro else '':<9} {runs:<4}  {desc}")
    print("\nasks: asks you first. read-only: also offered in plan mode.")
    return 0


def _allow(name: str, tools: list[str], all_: bool, on: bool) -> int:
    _need(name)
    if not tools and not all_:
        raise MCPConfigError(f"which tools? `vibe mcp {'allow' if on else 'ask'} "
                             f"{name} TOOL...` or --all")

    def fn(e):
        cur = [t for t in (e.get("allow") or []) if isinstance(t, str)]
        if all_:
            cur = ["*"] if on else []
        elif on:
            cur = sorted(set(cur) | set(tools))
        else:
            if "*" in cur:
                raise MCPConfigError(f"every tool of {name} runs without asking — "
                                     f"`vibe mcp ask {name} --all` first")
            cur = [t for t in cur if t not in tools]
        if cur:
            e["allow"] = cur
        else:
            e.pop("allow", None)
    e = mcp_host.update(name, fn)
    allow = e.get("allow") or []
    if "*" in allow:
        print(f"every tool of {name} runs without asking")
    elif allow:
        print(f"{name} runs without asking: {', '.join(allow)}; the rest ask")
    else:
        print(f"every tool of {name} asks first")
    return 0


def _toggle(name: str, on: bool) -> int:
    def fn(e):
        if on:
            e.pop("disabled", None)
        else:
            e["disabled"] = True
    mcp_host.update(name, fn)
    print(f"{name}: {'on — the assistant is offered its tools' if on else 'off'}")
    return 0


def _timeout(name: str, secs: str) -> int:
    try:
        n = int(secs)
    except ValueError:
        raise MCPConfigError(f"a timeout is whole seconds: {secs!r}") from None
    if not 1 <= n <= mcp_host.CALL_TIMEOUT_MAX:
        raise MCPConfigError(f"a timeout is 1 to {mcp_host.CALL_TIMEOUT_MAX} seconds")
    mcp_host.update(name, lambda e: e.__setitem__("timeout", n))
    print(f"{name}: a call may take {n} s")
    return 0


def _log(name: str) -> int:
    _need(name)
    p = mcp_host.log_path(name)
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        print(f"{name} has printed nothing ({p})")
        return 0
    for line in lines[-40:]:
        print(line)
    print(f"\n{p}")
    return 0


def verb_mcp(argv: list[str]) -> int:
    try:
        if not argv or argv[0] in ("list", "ls"):
            return _list()
        sub, rest = argv[0], argv[1:]
        flags = {a for a in rest if a in ("--all", "--replace")}
        pos = [a for a in rest if a not in flags]
        if sub == "add":
            return _add(rest)
        if sub == "import":
            return _import(pos, "--replace" in flags)
        if sub in ("help", "-h", "--help"):
            print(MCP_USAGE)
            return 0
        if not pos:
            print(MCP_USAGE)
            return 2
        name = pos[0]
        if sub == "tools":
            return _tools(name)
        if sub in ("allow", "ask"):
            return _allow(name, pos[1:], "--all" in flags, sub == "allow")
        if sub in ("on", "off"):
            return _toggle(name, sub == "on")
        if sub == "timeout" and len(pos) == 2:
            return _timeout(name, pos[1])
        if sub == "log":
            return _log(name)
        if sub == "login":
            return _login(name)
        if sub == "logout":
            return _logout(name)
        if sub in ("rm", "remove"):
            if not mcp_host.remove(name):
                raise MCPConfigError(f"no server called {name} — `vibe mcp` lists them")
            from vibe import mcp_oauth
            mcp_oauth.logout(name)
            print(f"removed {name}")
            return 0
        print(MCP_USAGE)
        return 2
    except MCPConfigError as e:
        print(f"vibe mcp: {e}")
        return 1
