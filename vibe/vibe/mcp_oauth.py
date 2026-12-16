"""mcp_oauth.py — signing in to an MCP server that wants OAuth.

A remote MCP server can ask its user to sign in instead of handing out a key:
it answers 401, and the client finds the server's authorization server,
registers itself there (or uses a client id the person registered), sends
the person to a browser to approve it, and gets tokens back on a redirect to
this computer. The official SDK (python-mcp) does all of that protocol —
discovery, registration, PKCE, refresh — and this file gives it the three
things a client has to supply: somewhere to keep the tokens, a way to open the
browser, and an ear for the redirect.

    "mcpServers": {"notion": {"url": "https://mcp.example.com/mcp",
                              "oauth": true}}
    "oauth": {"client_id": "…", "client_secret": "…",      a client the person
              "scope": "read write", "callback_port": 8738}  registered themselves

    vibe mcp login NAME      opens the browser; the tokens are kept
    vibe mcp logout NAME     forgets them

⛔ ONLY `vibe mcp login` OPENS A BROWSER. Every other connection — the
window's, a routine's at 3 a.m., a chat job's — that finds it has to sign in
again stops and says so ("needs you to sign in — `vibe mcp login NAME`"). A
browser tab opening by itself on an unattended desktop would be a page
nobody asked for, asking for a password nobody is there to give.

⚠ THE TOKENS ARE CREDENTIALS, in a 0600 file beside the API keys
(`mcp-<name>-oauth.key`), NOT THE KEYRING. A routine runs while nobody is
logged in, when the keyring is locked; and the SDK writes a refreshed token
back on its own — into a file, since the keyring cannot take it then — after
which the keyring's copy is the stale one that `get()` reads first. A server
that rotates its refresh tokens would then sign the person out. One place,
always writable, is the only arrangement with one answer.

The file keeps the time the token was issued. The SDK forgets a stored
token's expiry across a restart — it would use an expired token, get a 401
and start a whole new sign-in — so the expiry is put back from that time on
load, and an expired token is refreshed instead.

⚠ THE REDIRECT LISTENS ON 127.0.0.1 ONLY, on one port (8738, or the entry's
`callback_port`): a client registered once with that redirect URI keeps
working. It takes one request carrying the state the SDK sent and closes.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import http.server
import json
import logging
import threading
import time
from urllib.parse import parse_qs, urlsplit

CALLBACK_PORT = 8738
LOGIN_WAIT = 300            # seconds the browser has to come back

# The SDK logs a failed sign-in with its whole traceback, which with no
# logging set up lands on stderr under vibe's own one-line answer.
_quiet = logging.getLogger("mcp.client.auth")
_quiet.addHandler(logging.NullHandler())
_quiet.propagate = False


class NeedsLogin(Exception):
    """The server wants a sign-in, and this connection may not open a browser."""


def settings(entry: dict) -> dict | None:
    """The entry's OAuth settings, normalised — None for a server without.
    Takes Claude Code's camelCase names too, so an imported entry works."""
    o = entry.get("oauth")
    if o is None or o is False:
        return None
    if o is True:
        o = {}
    if not isinstance(o, dict):
        return None
    pick = lambda *ks: next((o[k] for k in ks if o.get(k) not in (None, "")), None)  # noqa: E731
    return {"client_id": pick("client_id", "clientId"),
            "client_secret": pick("client_secret", "clientSecret"),
            "scope": pick("scope", "scopes"),
            "callback_port": int(pick("callback_port", "callbackPort") or CALLBACK_PORT)}


def check(o) -> None:
    """MCPConfigError for an "oauth" value that is not one."""
    from vibe.mcp_host import MCPConfigError
    if o is True or o is False or o is None:
        return
    if not isinstance(o, dict):
        raise MCPConfigError("\"oauth\" is true, or an object with client_id, "
                             "client_secret, scope, callback_port")
    for k in ("client_id", "clientId", "client_secret", "clientSecret", "scope", "scopes"):
        if k in o and not isinstance(o[k], str):
            raise MCPConfigError(f"\"oauth\".{k} is a string")
    port = o.get("callback_port", o.get("callbackPort"))
    if port is not None:
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = 0
        if not 1024 <= port <= 65535:
            raise MCPConfigError("\"oauth\".callback_port is 1024 to 65535")


def redirect_uri(entry: dict) -> str:
    return f"http://127.0.0.1:{settings(entry)['callback_port']}/callback"


# ── where the tokens are kept ───────────────────────────────────────────────

def _secret(name: str) -> str:
    return f"mcp-{name}-oauth"


def _read(name: str) -> dict:
    from vibe import secrets
    try:
        d = json.loads(secrets.file_get(_secret(name)) or "{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _write(name: str, d: dict) -> None:
    from vibe import secrets
    secrets.file_put(_secret(name), json.dumps(d, separators=(",", ":")))


def signed_in(name: str) -> bool:
    return bool((_read(name).get("tokens") or {}).get("access_token"))


def stamp(name: str) -> str:
    """Changes whenever the stored sign-in does — how a connection that is
    waiting for a sign-in learns that one happened."""
    return hashlib.sha256(json.dumps(_read(name), sort_keys=True).encode()).hexdigest()


def logout(name: str) -> None:
    from vibe import secrets
    secrets.file_clear(_secret(name))


class Store:
    """The SDK's TokenStorage, over vibe/secrets.py."""

    def __init__(self, name: str, entry: dict):
        self.name = name
        self.entry = entry

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        t = _read(self.name).get("tokens")
        if not t:
            return None
        try:
            return OAuthToken.model_validate(t)
        except ValueError:
            return None

    async def set_tokens(self, tokens) -> None:
        d = _read(self.name)
        d["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        d["issued"] = time.time()
        _write(self.name, d)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        c = _read(self.name).get("client")
        if c:
            try:
                return OAuthClientInformationFull.model_validate(c)
            except ValueError:
                pass
        o = settings(self.entry) or {}
        if o.get("client_id"):
            # A client the person registered: no dynamic registration.
            return OAuthClientInformationFull(
                client_id=o["client_id"], client_secret=o.get("client_secret"),
                redirect_uris=[redirect_uri(self.entry)],
                token_endpoint_auth_method=("client_secret_post" if o.get("client_secret")
                                            else "none"),
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"])
        return None

    async def set_client_info(self, client_info) -> None:
        d = _read(self.name)
        d["client"] = client_info.model_dump(mode="json", exclude_none=True)
        _write(self.name, d)

    def expiry(self) -> float | None:
        d = _read(self.name)
        t = d.get("tokens") or {}
        if t.get("expires_in") is None or not d.get("issued"):
            return None
        return float(d["issued"]) + float(t["expires_in"])


# ── the redirect back from the browser ──────────────────────────────────────

class _Callback:
    """One request to http://127.0.0.1:<port>/callback, then closed."""

    def __init__(self, port: int, server_name: str):
        self.result: dict | None = None
        self.done = threading.Event()
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                if parts.path != "/callback" or me.done.is_set():
                    self.send_error(404)
                    return
                q = {k: v[0] for k, v in parse_qs(parts.query).items()}
                ok = bool(q.get("code"))
                body = (f"<!doctype html><meta charset=utf-8><title>vibe</title>"
                        f"<p style='font:16px sans-serif;margin:3em'>"
                        + (f"Signed in to {html.escape(server_name)}. You can close this tab."
                           if ok else
                           f"Not signed in: {html.escape(q.get('error_description') or q.get('error') or 'no code came back')}.")
                        + "</p>").encode()
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                me.result = q
                me.done.set()

        self.httpd = http.server.HTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def provider(name: str, entry: dict, interactive: bool = False, say=print,
             callback: _Callback | None = None):
    """The SDK's OAuthClientProvider for this server. Not interactive, a
    sign-in it needs raises NeedsLogin before any browser is touched."""
    from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
    from mcp.shared.auth import OAuthClientMetadata
    o = settings(entry) or {}
    store = Store(name, entry)

    class _Provider(OAuthClientProvider):
        async def _initialize(self):
            await super()._initialize()
            # ⚠ see the module docstring: the expiry the SDK forgets.
            exp = store.expiry()
            if exp is not None and self.context.current_tokens is not None:
                self.context.token_expiry_time = exp

    async def redirect(url: str) -> None:
        if not interactive:
            raise NeedsLogin(f"{name} needs you to sign in — `vibe mcp login {name}`")
        say(f"Opening the browser to sign in to {name}. If it does not open, "
            f"visit:\n  {url}")
        from vibe import desktop
        why = desktop._spawn(["xdg-open", url])
        if why:
            say(f"(the browser did not open: {why})")

    async def come_back() -> AuthorizationCodeResult:
        if callback is None:
            raise NeedsLogin(f"{name} needs you to sign in — `vibe mcp login {name}`")
        got = await asyncio.to_thread(callback.done.wait, LOGIN_WAIT)
        if not got or not callback.result:
            wait = (f"{LOGIN_WAIT // 60} minutes" if LOGIN_WAIT >= 120
                    else f"{LOGIN_WAIT} seconds")
            raise NeedsLogin(f"nobody came back from the browser in {wait} — "
                             f"if the page said "
                             f"vibe is not a client it knows, `vibe mcp logout "
                             f"{name}` and sign in again")
        q = callback.result
        if not q.get("code"):
            raise NeedsLogin("the sign-in was refused: "
                             + (q.get("error_description") or q.get("error") or "no code"))
        return AuthorizationCodeResult(code=q["code"], state=q.get("state"), iss=q.get("iss"))

    meta = OAuthClientMetadata(
        client_name="vibe (SynapseOS)",
        redirect_uris=[redirect_uri(entry)],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope=o.get("scope"))
    return _Provider(server_url=entry["url"], client_metadata=meta, storage=store,
                     redirect_handler=redirect, callback_handler=come_back)


def login(name: str, entry: dict, say=print) -> str:
    """Sign in to `name` now: the browser, the redirect, the tokens kept.
    Returns "" or why not. Connects once, as the proof that it worked."""
    from vibe import mcp_host
    try:
        cb = _Callback(settings(entry)["callback_port"], name)
    except OSError as e:
        return (f"cannot listen for the browser on 127.0.0.1:"
                f"{settings(entry)['callback_port']}: {e.strerror or e} — set "
                f"another with \"callback_port\"")
    try:
        conn = mcp_host._Conn(name, entry)
        conn.auth = provider(name, entry, interactive=True, say=say, callback=cb)

        async def once():
            task = asyncio.create_task(conn.hold())
            while not conn.ready.is_set():
                await asyncio.sleep(0.05)
            if conn.stop is not None:
                conn.stop.set()             # it listed the tools: let go
            await task

        asyncio.run(once())
        return conn.error
    finally:
        cb.close()
