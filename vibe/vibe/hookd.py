"""hookd.py — `vibe hook serve`: the webhook listener.

Started by vibe-hooks.socket on the first connection (systemd hands it the
listening socket as fd 3) and gone again after ten minutes with no call, so
nothing runs while nobody calls. Run by hand, it binds `vibe hook listen`'s
address itself.

One request, in order — every refusal is a status and one short line of JSON,
and none of them says more than it must:

  404  not POST /hook/<name>, or no such hook
  405  any method but POST
  411  no Content-Length (a chunked body is not read)
  413  a body over 64 KB — refused before it is read
  401  no token, or the wrong one
  403  the hook is turned off
  429  over the hook's calls an hour (Retry-After)
  503  three webhook jobs already running (Retry-After)
  202  {"job": "<id>"} — the task is spooled and its job started

⛔ THE QUERY STRING IS NEVER LOGGED. A sender that cannot set a header puts
the token in the URL, and http.server's own log line is the whole request
line — the token, into the journal, on every call.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import http.server
import json
import os
import socket
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

from vibe import hooks

IDLE = 600          # seconds with no request before a socket-started server exits
READ_TIMEOUT = 15   # seconds to send the request and its body


def log(msg: str) -> None:
    print(f"vibe hook: {msg}", file=sys.stderr, flush=True)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "vibe-hooks"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = READ_TIMEOUT

    def log_message(self, fmt, *args):     # ⛔ see the module docstring
        pass

    def log_error(self, fmt, *args):
        pass

    def _send(self, code: int, data: dict, extra: dict | None = None) -> None:
        body = (json.dumps(data) + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True
        path = urlsplit(self.path).path
        log(f"{self.command} {path[:80]} → {code}")

    def _no(self):
        self._send(405, {"error": "POST only"}, {"Allow": "POST"})

    do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _no

    def do_POST(self):
        self.server.touch()
        try:
            self._post()
        finally:
            self.server.touch()

    def _post(self):
        parts = urlsplit(self.path)
        seg = parts.path.strip("/").split("/")
        if len(seg) != 2 or seg[0] != "hook" or not hooks.NAME_RE.fullmatch(seg[1]):
            return self._send(404, {"error": "no such webhook"})
        name = seg[1]
        length = self.headers.get("Content-Length")
        if length is None:
            return self._send(411, {"error": "a Content-Length is needed"})
        try:
            n = int(length)
        except ValueError:
            return self._send(400, {"error": "a bad Content-Length"})
        if n < 0:
            return self._send(400, {"error": "a bad Content-Length"})
        if n > hooks.MAX_BODY:
            return self._send(413, {"error": f"at most {hooks.MAX_BODY} bytes"})
        try:
            body = self.rfile.read(n) if n else b""
        except (OSError, socket.timeout):
            self.close_connection = True
            return
        if len(body) != n:
            return self._send(400, {"error": "the body ended early"})
        try:
            h = hooks.load(name)
        except hooks.HookError:
            return self._send(404, {"error": "no such webhook"})
        q = parse_qs(parts.query).get("token", [""])[0]
        if not hooks.authorised(name, self.headers, body, q):
            return self._send(401, {"error": "a valid token is needed"},
                              {"WWW-Authenticate": "Bearer"})
        if not h.get("enabled", True):
            return self._send(403, {"error": "this webhook is turned off"})
        from vibe import halt
        if halt.held() is not None:
            return self._send(503, {"error": "everything is stopped (E-STOP) until it is resumed"})
        with self.server.lock:
            if hooks.running() >= hooks.MAX_RUNNING:
                return self._send(503, {"error": "busy — try again shortly"},
                                  {"Retry-After": "60"})
            wait = hooks.take_slot(name, int(h.get("per_hour") or hooks.PER_HOUR))
            if wait:
                return self._send(429, {"error": "too many calls this hour"},
                                  {"Retry-After": str(wait)})
            from vibe import channel, channeld, spend
            job = spend.new_job()
            channel.spool_write(job, {"hook": name,
                                      "task": hooks.task_for(h, body, self.headers)},
                                kind="hook")
            why = channeld.spawn_job(job, kind="hook")
        if why:
            channel.spool_take(job, kind="hook")
            log(f"{name}: the job did not start: {why}")
            return self._send(500, {"error": "the job did not start"})
        return self._send(202, {"job": job})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # The socket came from systemd already bound and listening.
    allow_reuse_address = True

    def __init__(self, addr, sock: socket.socket | None = None):
        self.lock = threading.Lock()
        self._last = time.monotonic()
        self._busy = 0
        if sock is None:
            fam = socket.AF_INET6 if ":" in addr[0] else socket.AF_INET
            self.address_family = fam
            super().__init__(addr, Handler)
        else:
            self.address_family = sock.family
            super().__init__(sock.getsockname()[:2], Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = sock

    def touch(self):
        self._last = time.monotonic()

    def idle_for(self) -> float:
        return time.monotonic() - self._last


def _inherited() -> socket.socket | None:
    """The listening socket systemd passed, if this process was given one."""
    try:
        if int(os.environ.get("LISTEN_PID", "0")) != os.getpid():
            return None
        if int(os.environ.get("LISTEN_FDS", "0")) < 1:
            return None
    except ValueError:
        return None
    for k in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(k, None)
    return socket.socket(fileno=3)


def serve(idle: float | None = None) -> int:
    if idle is None:
        # VIBE_HOOK_IDLE: the tests' way to see a socket-started server stop.
        try:
            idle = float(os.environ.get("VIBE_HOOK_IDLE") or IDLE)
        except ValueError:
            idle = IDLE
    sock = _inherited()
    if sock is None:
        try:
            host, port = hooks.parse_listen(hooks.listen())
        except hooks.HookError as e:
            log(str(e))
            return 2
        srv = Server((host, port))
        log(f"listening on {hooks.listen()}")
    else:
        srv = Server(None, sock)
        log("listening on the socket systemd passed")

    def watch():
        # ⚠ ONLY WHEN SOCKET-STARTED: the socket stays open and starts the
        # service again on the next call. Run by hand there is nothing to
        # bring it back, so it stays up.
        while True:
            time.sleep(min(5.0, max(0.2, idle / 4)))
            if srv.idle_for() > idle:
                log("idle — stopping until the next call")
                srv.shutdown()
                return

    if sock is not None:
        threading.Thread(target=watch, daemon=True).start()
    try:
        srv.serve_forever(poll_interval=1)
    except KeyboardInterrupt:
        pass
    finally:
        if sock is None:
            srv.server_close()
    return 0
