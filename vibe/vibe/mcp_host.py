"""mcp_host.py — vibe as an MCP client: the tools of the MCP servers a person
adds, offered to the model beside its own.

  ~/.config/synui/ai/mcp.json   the servers (0600), in the format Claude
                                Desktop and Claude Code use, so a config can
                                be pasted or imported:
      {"mcpServers": {
         "files":  {"command": "npx", "args": ["-y", "@x/server"], "env": {…}},
         "remote": {"url": "https://example.com/mcp", "headers": {…}},
         "older":  {"type": "sse", "url": "https://example.com/sse"},
         "signin": {"url": "https://example.com/mcp", "oauth": true}}}
                                plus vibe's own keys on a server: "disabled",
                                "allow" (tools that run without asking, or
                                ["*"]) and "timeout" (seconds a call may take).

A server is either a COMMAND (stdio: vibe starts it and talks over its stdin
and stdout) or a URL — Streamable HTTP, or the older SSE transport when its
"type" says "sse". A URL server may want an OAuth sign-in ("oauth", see
mcp_oauth.py). The official SDK (python-mcp, an optdepend) does the protocol;
this file holds the connections.

⛔ EVERY MCP TOOL ASKS FIRST. Nothing in a server's description of a tool says
what it really does — `readOnlyHint` is, in the spec's own word, a hint — so a
tool is behind the same confirm gate as bash and write_file until the person
says otherwise with `vibe mcp allow`. With nobody at the desk the question goes
to the chat app, like any other.

⛔ PLAN MODE OFFERS ONLY THE TOOLS THE SERVER CALLS READ-ONLY, and they still
ask first. A server that lies about a tool gets a question, not a write.

⛔ A SERVER GETS ONLY THE ENVIRONMENT IT IS GIVEN. The SDK passes HOME, PATH,
LOGNAME, SHELL, TERM and USER, plus the server's own "env" — never vibe's
API keys. A server's stderr goes to its own log, not to the REPL's screen.

⛔ ONE THREAD, ONE EVENT LOOP. vibe is synchronous; the SDK is async, and an
anyio task group must be left by the task that entered it. So each server's
connection is held open by ONE coroutine on a background loop for as long as
the process lives, and a call is a future submitted to that loop. The window's
process keeps its servers up between turns; `vibe run` starts them for the run.

A turn waits for a server only while it is first connecting, and at most
CONNECT_WAIT seconds; one that is slower is left out of that turn and offered
in the next. A server that failed is tried again after RETRY seconds.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

CONNECT_WAIT = 20.0         # seconds a turn waits for a server's first connect
RETRY = 60.0                # seconds before a failed server is tried again
CALL_TIMEOUT = 60           # seconds a tool call may take, unless "timeout" says
CALL_TIMEOUT_MAX = 900
RESULT_MAX = 20000          # characters of a result the model is given
MAX_TOOLS = 200             # tools taken from one server
PREFIX = "mcp__"

# A server's name: lowercase words joined by single - or _, so "__" can only
# ever be the separator in mcp__<server>__<tool>.
_NAME_RE = re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")
_LOOPBACK = re.compile(r"^http://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|$)")


class MCPConfigError(Exception):
    """Something the person has to fix, said in words they can act on."""


# ── mcp.json ────────────────────────────────────────────────────────────────

def config_path() -> Path:
    home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(home) / "synui" / "ai" / "mcp.json"


def log_dir() -> Path:
    from vibe.store import data_dir
    return data_dir() / "mcp"


def log_path(name: str) -> Path:
    return log_dir() / f"{name}.log"


def _read() -> dict:
    """mcp.json as it is, or MCPConfigError when it does not read. A file that
    is not there, is empty, or names no servers yet is one with none."""
    p = config_path()
    try:
        text = p.read_text(encoding="utf-8")
        c = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        c = {}
    except json.JSONDecodeError as e:
        raise MCPConfigError(f"{p} does not read: line {e.lineno}, column "
                             f"{e.colno}: {e.msg}") from None
    except (OSError, ValueError) as e:
        raise MCPConfigError(f"{p} does not read: "
                             f"{getattr(e, 'strerror', None) or e}") from None
    if not isinstance(c, dict) or not isinstance(c.setdefault("mcpServers", {}), dict):
        raise MCPConfigError(f"{p} does not read: \"mcpServers\" is an object, "
                             f"a server's name to its settings")
    return c


def load() -> dict:
    """The file for a turn: one that does not read has no servers in it.
    ⛔ NEVER SAVE WHAT THIS RETURNS — that writes "no servers" over a file with
    one typo in it. A change starts from _read()."""
    try:
        return _read()
    except MCPConfigError:
        return {"mcpServers": {}}


def problem() -> str:
    """Why mcp.json does not read, or ""."""
    try:
        _read()
    except MCPConfigError as e:
        return str(e)
    return ""


def save(c: dict) -> None:
    from vibe.channel import _write_private
    _write_private(config_path(), c)


def servers(c: dict | None = None) -> dict:
    """{name: entry} — every server, on or off, whose entry reads."""
    c = load() if c is None else c
    return {n: e for n, e in c["mcpServers"].items()
            if isinstance(e, dict) and _NAME_RE.match(n) and kind(e)}


def kind(entry: dict) -> str:
    """"stdio", "http", or "" for an entry that is neither."""
    if isinstance(entry.get("command"), str) and entry["command"].strip():
        return "stdio"
    if isinstance(entry.get("url"), str) and entry["url"].strip():
        return "http"
    return ""


def transport(entry: dict) -> str:
    """"stdio", "sse" (the older HTTP transport), "http" (Streamable), or ""."""
    k = kind(entry)
    if k == "http" and str(entry.get("type") or "").lower() == "sse":
        return "sse"
    return k


def check_name(name: str) -> None:
    if not _NAME_RE.match(name or "") or len(name) > 32:
        raise MCPConfigError(f"a server's name is lowercase letters and digits, words "
                             f"joined by - or _, at most 32 characters: {name!r}")


def check_entry(entry: dict) -> dict:
    """The entry, cleaned, or MCPConfigError. Keeps the keys other clients
    write that vibe does not use, so an imported config round-trips."""
    if not isinstance(entry, dict):
        raise MCPConfigError("a server is a JSON object")
    e = dict(entry)
    t = str(e.get("type") or "").lower()
    if t and t not in ("stdio", "http", "sse", "streamable-http", "streamablehttp"):
        raise MCPConfigError(f"a server's \"type\" is stdio, http or sse, not {t!r}")
    k = kind(e)
    if not k:
        raise MCPConfigError("a server has a \"command\" (it runs on this computer) "
                             "or a \"url\" (it runs elsewhere)")
    if k == "stdio":
        if not isinstance(e.get("args", []), list) or \
                not all(isinstance(a, str) for a in e.get("args", [])):
            raise MCPConfigError("\"args\" is a list of strings")
        env = e.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise MCPConfigError("\"env\" maps names to strings")
        if e.get("oauth"):
            raise MCPConfigError("\"oauth\" is for a server at a URL")
    else:
        url = e["url"].strip()
        if not (url.startswith("https://") or _LOOPBACK.match(url)):
            raise MCPConfigError("a server's URL is https:// — plain http:// only to "
                                 "this computer (localhost)")
        e["url"] = url
        h = e.get("headers", {})
        if not isinstance(h, dict) or not all(isinstance(v, str) for v in h.values()):
            raise MCPConfigError("\"headers\" maps names to strings")
        from vibe import mcp_oauth
        mcp_oauth.check(e.get("oauth"))
    allow = e.get("allow", [])
    if not isinstance(allow, list) or not all(isinstance(a, str) for a in allow):
        raise MCPConfigError("\"allow\" is a list of tool names, or [\"*\"]")
    if "timeout" in e:
        try:
            e["timeout"] = max(1, min(CALL_TIMEOUT_MAX, int(e["timeout"])))
        except (TypeError, ValueError):
            raise MCPConfigError("\"timeout\" is whole seconds") from None
    return e


def put(name: str, entry: dict) -> dict:
    check_name(name)
    e = check_entry(entry)
    c = _read()
    c["mcpServers"][name] = e
    save(c)
    return e


def update(name: str, fn) -> dict:
    """Change one server's entry with `fn(entry)`; MCPConfigError if none."""
    c = _read()
    e = c["mcpServers"].get(name)
    if not isinstance(e, dict):
        raise MCPConfigError(f"no server called {name} — `vibe mcp` lists them")
    fn(e)
    c["mcpServers"][name] = check_entry(e)
    save(c)
    return c["mcpServers"][name]


def remove(name: str) -> bool:
    c = _read()
    if c["mcpServers"].pop(name, None) is None:
        return False
    save(c)
    return True


def missing() -> str:
    """"" when the SDK is here, else what to do."""
    try:
        import mcp  # noqa: F401
    except ImportError:
        return "MCP servers need python-mcp — `sudo pacman -S python-mcp`"
    return ""


# ── names the model sees ────────────────────────────────────────────────────

def exposed(server: str, tool: str) -> str:
    """mcp__<server>__<tool>: what every provider takes as a function name
    (letters, digits, _ and -, at most 64)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool) or "tool"
    name = f"{PREFIX}{server}__{safe}"
    if len(name) <= 64 and safe == tool:
        return name
    tag = hashlib.sha1(tool.encode()).hexdigest()[:6]
    return f"{PREFIX}{server}__{safe}"[:57] + "_" + tag


def is_mcp(name: str) -> bool:
    return name.startswith(PREFIX)


def server_of(name: str) -> str:
    """The server an exposed name belongs to ("" if it is not one)."""
    if not is_mcp(name):
        return ""
    return name[len(PREFIX):].split("__", 1)[0]


# ── the connections ─────────────────────────────────────────────────────────

def _root(e: BaseException) -> BaseException:
    """The exception inside the task groups' wrapping."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def _status(e: BaseException) -> int:
    """The HTTP status a failed connect was answered with, or 0."""
    r = getattr(_root(e), "response", None)
    return int(getattr(r, "status_code", 0) or 0)


def _why(e: BaseException) -> str:
    """One line for what went wrong, from inside the task groups' wrapping."""
    e = _root(e)
    if isinstance(e, FileNotFoundError):
        return f"cannot start it: {e.filename or e} is not installed"
    if isinstance(e, PermissionError):
        return f"cannot start it: {e}"
    msg = str(e).strip() or type(e).__name__
    return msg.splitlines()[0][:300]


class _Conn:
    """One server, held open by hold() on the loop."""

    def __init__(self, name: str, entry: dict):
        self.name = name
        self.entry = entry
        self.key = json.dumps({k: v for k, v in entry.items()
                               if k not in ("allow", "disabled", "timeout")},
                              sort_keys=True)
        self.tools: list = []
        self.error = ""
        self.ready = threading.Event()
        self.client = None
        self.stop: asyncio.Event | None = None
        self.future = None
        self.started = time.monotonic()
        # Cleared by Host._stop. hold() looks at it once its stop event exists:
        # a server removed before hold() began has no event to be told with.
        self.wanted = True
        # OAuth: the provider `vibe mcp login` gives (the only one that may
        # open a browser); and, when this connect stopped for want of a
        # sign-in, the stored sign-in it saw — Host.sync tries again when
        # that changes, not every RETRY seconds.
        self.auth = None
        self.needs_login = False
        self.login_stamp = ""
        # The last HTTP status the server answered with: the SDK turns a 401
        # or a 405 into "Server returned an error response", which says
        # nothing a person can act on.
        self.http_status = 0

    async def _saw(self, response) -> None:
        self.http_status = response.status_code

    def live(self) -> bool:
        return self.client is not None

    def done(self) -> bool:
        return self.future is not None and self.future.done()

    async def _target(self, stack: contextlib.AsyncExitStack):
        e = self.entry
        if kind(e) == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
            params = StdioServerParameters(
                command=e["command"], args=list(e.get("args") or []),
                env=dict(e.get("env") or {}) or None, cwd=e.get("cwd") or None)
            log_dir().mkdir(parents=True, exist_ok=True)
            log = stack.enter_context(open(log_path(self.name), "a", encoding="utf-8"))
            log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} vibe starts "
                      f"{e['command']}\n")
            log.flush()
            return stdio_client(params, errlog=log)
        auth = self.auth
        from vibe import mcp_oauth
        if auth is None and mcp_oauth.settings(e) is not None:
            self.login_stamp = mcp_oauth.stamp(self.name)
            if not mcp_oauth.signed_in(self.name):
                raise mcp_oauth.NeedsLogin(f"{self.name} needs you to sign in — "
                                           f"`vibe mcp login {self.name}`")
            auth = mcp_oauth.provider(self.name, e)
        if transport(e) == "sse":
            from mcp.client.sse import sse_client
            return sse_client(e["url"], headers=dict(e.get("headers") or {}),
                              timeout=30, sse_read_timeout=300, auth=auth)
        import httpx2
        from mcp.client.streamable_http import streamable_http_client
        http = await stack.enter_async_context(httpx2.AsyncClient(
            headers=dict(e.get("headers") or {}), auth=auth,
            event_hooks={"response": [self._saw]},
            timeout=httpx2.Timeout(30, read=300)))
        return streamable_http_client(e["url"], http_client=http)

    async def hold(self) -> None:
        from mcp import Client
        from mcp_types import Implementation
        self.stop = asyncio.Event()
        if not self.wanted:
            self.ready.set()
            return
        try:
            async with contextlib.AsyncExitStack() as stack:
                client = await stack.enter_async_context(Client(
                    await self._target(stack), read_timeout_seconds=30,
                    client_info=Implementation(name="vibe", version="1")))
                tools, cursor = [], None
                while True:
                    page = await client.list_tools(cursor=cursor)
                    tools += list(page.tools)
                    cursor = page.next_cursor
                    if not cursor or len(tools) >= MAX_TOOLS:
                        break
                self.tools = tools[:MAX_TOOLS]
                self.client = client
                self.error = ""
                self.ready.set()
                await self.stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as e:                 # noqa: BLE001
            from vibe import mcp_oauth
            self.error = _why(e)
            if isinstance(_root(e), mcp_oauth.NeedsLogin):
                self.needs_login = True
            elif 401 in (_status(e), self.http_status) and kind(self.entry) == "http":
                self.error = (f"it refused vibe (401) — if it signs in with OAuth, "
                              f"`vibe mcp login {self.name}`; if it takes a key, "
                              f"give it with --header")
            else:
                if self.http_status >= 400 and "error response" in self.error:
                    self.error = f"it answered HTTP {self.http_status}"
                if transport(self.entry) == "http" and \
                        self.entry["url"].split("?")[0].rstrip("/").endswith("/sse"):
                    self.error += (" — a URL ending in /sse is the older SSE "
                                   "transport: add it again with --sse --replace")
        finally:
            self.client = None
            self.ready.set()


class Host:
    """Every server this process talks to. One per process: `host()`."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._conns: dict[str, _Conn] = {}
        self._names: dict[str, tuple[str, str]] = {}

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            threading.Thread(target=self._loop.run_forever, daemon=True,
                             name="vibe-mcp").start()
            atexit.register(self.close)
        return self._loop

    def _start(self, name: str, entry: dict) -> _Conn:
        c = _Conn(name, entry)
        c.future = asyncio.run_coroutine_threadsafe(c.hold(), self._get_loop())
        self._conns[name] = c
        return c

    def _stop(self, c: _Conn) -> None:
        c.wanted = False
        if c.stop is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(c.stop.set)

    def sync(self, want: dict | None = None) -> None:
        """Bring the connections in line with mcp.json: start the servers
        that are on, stop the ones that are off, gone or changed, and try a
        failed one again once RETRY has passed. Never waits."""
        if want is None:
            want = {n: e for n, e in servers().items() if not e.get("disabled")}
        with self._lock:
            for n, c in list(self._conns.items()):
                e = want.get(n)
                if e is None or _Conn(n, e).key != c.key:
                    self._stop(c)
                    del self._conns[n]
                else:
                    c.entry = e             # allow/timeout changes need no reconnect
            if missing():
                return
            for n, e in want.items():
                c = self._conns.get(n)
                if c is None or (c.done() and self._again(c)):
                    self._start(n, e)

    @staticmethod
    def _again(c: _Conn) -> bool:
        """Whether a server that is not connected is worth another try now. One
        waiting for a sign-in is tried when the stored sign-in changes (`vibe
        mcp login` in another process), and not before: each try would only
        say the same thing again."""
        if c.live():
            return False
        if c.needs_login:
            from vibe import mcp_oauth
            return mcp_oauth.stamp(c.name) != c.login_stamp
        return time.monotonic() - c.started > RETRY

    def conn(self, name: str, entry: dict | None = None, wait: float = CONNECT_WAIT) -> _Conn:
        """The connection to one server, made now if need be (`vibe mcp tools`
        on a server that is off), waiting for its first connect."""
        with self._lock:
            c = self._conns.get(name)
            if c is None or (c.done() and not c.live()):
                c = self._start(name, entry if entry is not None else servers()[name])
        c.ready.wait(wait)
        return c

    def schemas(self, mode: str) -> list:
        """The tool schemas for a turn in `mode`: all of them in AGENT, the
        read-only ones in PLAN, none otherwise."""
        from vibe import modes
        if mode not in (modes.AGENT, modes.PLAN):
            return []
        want = {n: e for n, e in servers().items() if not e.get("disabled")}
        if not want:
            if self._conns:
                self.sync(want)
            return []
        self.sync(want)
        with self._lock:
            conns = list(self._conns.values())
        now = time.monotonic()
        for c in conns:
            c.ready.wait(max(0.0, c.started + CONNECT_WAIT - now))
        out, names = [], {}
        for c in conns:
            if not c.live():
                continue
            for t in c.tools:
                ro = bool(getattr(t.annotations, "read_only_hint", False)) \
                    if t.annotations is not None else False
                if mode == modes.PLAN and not ro:
                    continue
                name = exposed(c.name, t.name)
                names[name] = (c.name, t.name)
                out.append(_schema(name, c.name, t))
        with self._lock:
            self._names.update(names)
        return out

    def lookup(self, name: str) -> tuple[str, str]:
        with self._lock:
            hit = self._names.get(name)
        if hit:
            return hit
        server = server_of(name)
        return server, name[len(PREFIX) + len(server) + 2:]

    def call(self, name: str, args: dict) -> str:
        server, tool = self.lookup(name)
        with self._lock:
            c = self._conns.get(server)
        client = c.client if c is not None else None     # one read: it can drop
        if client is None:
            why = (c.error if c is not None and c.error else "it is not connected")
            return f"Error: the MCP server {server} is not available: {why}"
        # From mcp.json as it is now: `vibe mcp timeout` in another process
        # changes it without a reconnect, and c.entry is only brought up to
        # date when a turn lists the tools.
        entry = servers().get(server) or c.entry
        try:
            timeout = int(entry.get("timeout") or CALL_TIMEOUT)
        except (TypeError, ValueError):
            timeout = CALL_TIMEOUT
        fut = asyncio.run_coroutine_threadsafe(
            client.call_tool(tool, args or {}, read_timeout_seconds=timeout), self._loop)
        try:
            r = fut.result(timeout + 15)
        except TimeoutError:
            fut.cancel()
            return f"Error: {server}'s {tool} did not answer in {timeout} s"
        except BaseException as e:                 # noqa: BLE001
            return f"Error from {server}'s {tool}: {_why(e)}"
        return format_result(server, tool, r)

    def close(self) -> None:
        with self._lock:
            conns = list(self._conns.values())
            self._conns.clear()
        for c in conns:
            self._stop(c)
        for c in conns:
            if c.future is not None:
                try:
                    c.future.result(5)
                except BaseException:              # noqa: BLE001
                    pass
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop = None


_HOST: Host | None = None
_HOST_LOCK = threading.Lock()


def host() -> Host:
    global _HOST
    with _HOST_LOCK:
        if _HOST is None:
            _HOST = Host()
        return _HOST


# ── what the rest of vibe calls ─────────────────────────────────────────────

def warm() -> None:
    """Start connecting now, so the first turn need not wait: called when a
    model is built. Nothing at all happens with no server configured."""
    try:
        if config_path().exists() and any(not e.get("disabled") for e in servers().values()):
            host().sync()
    except Exception:                               # noqa: BLE001
        pass


def schemas(mode: str) -> list:
    if not config_path().exists() and _HOST is None:
        return []
    try:
        return host().schemas(mode)
    except Exception:                               # noqa: BLE001
        return []


def call(name: str, args: dict) -> str:
    return host().call(name, args)


def needs_confirm(name: str) -> bool:
    """True unless the person said this tool may run without asking."""
    server, tool = host().lookup(name)
    e = servers().get(server)
    if e is None:
        return True
    allow = e.get("allow") or []
    return not ("*" in allow or tool in allow)


def _schema(name: str, server: str, tool) -> dict:
    params = tool.input_schema if isinstance(tool.input_schema, dict) else {}
    params = {k: v for k, v in params.items() if k != "$schema"}
    params.setdefault("type", "object")
    params.setdefault("properties", {})
    desc = (tool.description or tool.title or tool.name or "").strip()
    return {"type": "function", "function": {
        "name": name,
        "description": f"[{server}] {desc}"[:1024],
        "parameters": params}}


def format_result(server: str, tool: str, r) -> str:
    """A CallToolResult as the text a model reads."""
    out = []
    for part in getattr(r, "content", None) or []:
        t = getattr(part, "type", "")
        if t == "text":
            out.append(part.text)
        elif t in ("image", "audio"):
            out.append(f"[{t}: {getattr(part, 'mime_type', '') or 'unknown type'}, "
                       f"{len(getattr(part, 'data', '') or '') * 3 // 4:,} bytes]")
        elif t == "resource":
            res = part.resource
            text = getattr(res, "text", None)
            out.append(text if text is not None else
                       f"[resource {getattr(res, 'uri', '')}: "
                       f"{getattr(res, 'mime_type', '') or 'binary'}]")
        elif t == "resource_link":
            out.append(f"[link {part.name}: {part.uri}]")
    if not out and getattr(r, "structured_content", None) is not None:
        out.append(json.dumps(r.structured_content, ensure_ascii=False, indent=1))
    text = "\n".join(out).strip() or "(no output)"
    if len(text) > RESULT_MAX:
        text = text[:RESULT_MAX] + f"\n… ({len(text) - RESULT_MAX:,} more characters)"
    if getattr(r, "is_error", False):
        return f"Error from {server}'s {tool}: {text}"
    return text
