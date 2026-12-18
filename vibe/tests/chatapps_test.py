"""Discord and Slack — with a fake of each (REST and websocket), a fake
provider, and no real systemd.

  1. What a message says: Discord's Markdown escaped (a command keeps its
     underscores, a link stays a link), code blocks, Slack's &, < and >;
     long text in parts that fit once escaped; errors that never carry a
     token.
  2. Discord's Gateway: identify with the DM intent only, the heartbeat, the
     command menu registered (pair included), strangers / servers / the bot
     itself ignored, pairing by a command, a task, a stale message, commands
     typed and from the menu.
  3. Discord's questions: Allow/Decline buttons, a stranger's press, a press
     that answers, a press too late, a written no in reply; a 429 waited out.
  4. Discord reconnects: a dropped connection resumes, so does op 7; a 4009
     identifies afresh; a heartbeat nobody acknowledges reconnects.
  5. A Discord task end to end, in its own process: text ids through the
     spool, the question in reply to the task, Allow, the answer as a reply.
  6. A refused token (close 4004) stops the listener.
  7. Slack: two tokens, Socket Mode; every envelope acknowledged; /vibe pair,
     /vibe status typed in a channel, a DM task, bot messages and edits
     ignored, Slack's escaping undone on the way in.
  8. Slack's questions: blocks with Allow/Decline, the edit drops them, a
     press too late, a no in the question's thread; a refresh reconnects.
  9. A Slack task end to end, in its own process.
 10. A refused app token stops the listener.
 11. Without python-websockets: `add` refuses, the listener exits 0.
 12. The CLI: add discord (the invite link; the same bot keeps its owners,
     another forgets them), add slack (two tokens, either order, replacing
     Discord), the manifest, status, rm; the window hides both Slack tokens.

Needs python-websockets (vibe's optdepend for these two). Without it the
suite says so and exits 77, the automake code for SKIPPED.

Usage: chatapps_test.py            (from the vibe source tree)
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import queue
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone

try:
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import serve as ws_serve
except ImportError:
    print("SKIP: python-websockets is not installed — it is what vibe listens to "
          "Discord and Slack with (`sudo pacman -S python-websockets`)")
    sys.exit(77)

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-chatapps-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_BACKEND"] = "synapd"
os.environ["VIBE_CHANNEL_SPAWN"] = "exec"
os.environ["PYTHONPATH"] = str(ROOT)
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "home").mkdir()

BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send"):
    f = BIN / tool
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n")
    f.chmod(0o755)
# ⛔ A secret-tool that stores nothing — never the desktop's real keyring.
(BIN / "secret-tool").write_text("#!/bin/sh\nexit 0\n")
(BIN / "secret-tool").chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import (channel, channel_cli, channeld, chatlink, chibi_bridge,  # noqa: E402
                  discord, jobs, routines, secrets, serve, slack)

secrets.keyring_get = lambda provider: ""
secrets.keyring_put = lambda provider, key: False
secrets.keyring_clear = lambda provider: None
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:500]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


class Quiet(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class Rec:
    """Calls a fake received, and a way to wait for one."""

    def __init__(self):
        self.cond = threading.Condition()
        self.calls = []

    def add(self, c):
        with self.cond:
            self.calls.append(c)
            self.cond.notify_all()

    def mark(self):
        with self.cond:
            return len(self.calls)

    def wait_for(self, pred, since=0, timeout=15.0):
        end = time.monotonic() + timeout
        with self.cond:
            while True:
                for c in self.calls[since:]:
                    if pred(c):
                        return c
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)

    def after(self, since, pred=lambda c: True, settle=1.5):
        time.sleep(settle)
        with self.cond:
            return [c for c in self.calls[since:] if pred(c)]


def wait_until(pred, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return bool(pred())


def now_iso(ago=0.0):
    return datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat()


# ── a fake Discord: REST ────────────────────────────────────────────────────
GOOD_D = "MTAxMjM0NTY3ODkwMTIzNDU2Nzg5MA.GaBcDe." + "x" * 30
BOT_ID, APP_ID = "999999999999999999", "888888888888888888"
OWNER_D, STRANGER_D = "111111111111111111", "222222222222222222"


def dm_chan(user):
    return "7" + user[1:]


class DC:
    rest = Rec()        # (method, path, body, id, auth header)
    gw = Rec()          # ("identify"|"resume"|"heartbeat", payload)
    lock = threading.Lock()
    next_id = 5000
    seq = 0
    outbox = queue.Queue()
    current = None
    no_ack = False
    throttle = 0        # answer the next N message POSTs with a 429
    port = 0


def _dc_id():
    with DC.lock:
        DC.next_id += 1
        return str(DC.next_id)


class FakeDiscord(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=None):
        out = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def _handle(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"null") if n else None
        path = self.path
        auth = self.headers.get("Authorization") or ""
        if path == "/gateway":
            self._send(200, {"url": f"ws://127.0.0.1:{DC.port}"})
            return
        webhook = path.startswith("/interactions/") or path.startswith("/webhooks/")
        if not webhook and auth != f"Bot {GOOD_D}":
            self._send(401, {"message": "401: Unauthorized", "code": 0})
            return
        if path == "/users/@me":
            self._send(200, {"id": BOT_ID, "username": "vibe_test", "bot": True})
            return
        if path == "/applications/@me":
            self._send(200, {"id": APP_ID, "name": "vibe test"})
            return
        mid = None
        if method == "POST" and path.endswith("/messages") and path.startswith("/channels/"):
            with DC.lock:
                throttled = DC.throttle > 0
                if throttled:
                    DC.throttle -= 1
            if throttled:
                DC.rest.add(("429", path, body, None, auth))
                self._send(429, {"message": "You are being rate limited.",
                                 "retry_after": 0.2, "global": False})
                return
            mid = _dc_id()
        elif method == "PATCH" and path.endswith("/messages/@original"):
            mid = _dc_id()
        DC.rest.add((method, path, body, mid, auth))
        if mid is not None:
            self._send(200, {"id": mid, "channel_id": path.split("/")[2]})
        elif method == "PUT":
            self._send(200, body)
        else:
            self._send(204)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_PUT(self):
        self._handle("PUT")


dc_http = Quiet(("127.0.0.1", 0), FakeDiscord)
threading.Thread(target=dc_http.serve_forever, daemon=True).start()
os.environ["VIBE_DISCORD_API"] = f"http://127.0.0.1:{dc_http.server_port}"


# ── a fake Discord: the Gateway ─────────────────────────────────────────────
HEARTBEAT_MS = 400


def gateway(ws):
    me = object()
    DC.current = me
    try:
        ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": HEARTBEAT_MS}}))
        first = json.loads(ws.recv(timeout=10))
        if first.get("op") == 2:
            DC.gw.add(("identify", first["d"]))
            if first["d"].get("token") != GOOD_D:
                ws.close(4004, "Authentication failed.")
                return
            with DC.lock:
                DC.seq += 1
                s = DC.seq
            ws.send(json.dumps({"op": 0, "t": "READY", "s": s, "d": {
                "v": 10, "session_id": "sess1",
                "resume_gateway_url": f"ws://127.0.0.1:{DC.port}",
                "user": {"id": BOT_ID, "username": "vibe_test", "bot": True},
                "application": {"id": APP_ID}}}))
        elif first.get("op") == 6:
            DC.gw.add(("resume", first["d"]))
            ws.send(json.dumps({"op": 0, "t": "RESUMED", "s": DC.seq, "d": {}}))
        while True:
            if DC.current is me:
                try:
                    item = DC.outbox.get_nowait()
                except queue.Empty:
                    item = None
                if item is not None:
                    if item[0] == "close":
                        ws.close(item[1], "test")
                        return
                    if item[0] == "raw":
                        ws.send(json.dumps(item[1]))
                    else:
                        with DC.lock:
                            DC.seq += 1
                            s = DC.seq
                        ws.send(json.dumps({"op": 0, "t": item[1], "s": s, "d": item[2]}))
            try:
                raw = ws.recv(timeout=0.05)
            except TimeoutError:
                continue
            msg = json.loads(raw)
            if msg.get("op") == 1:
                DC.gw.add(("heartbeat", msg.get("d")))
                if not DC.no_ack:
                    ws.send(json.dumps({"op": 11}))
    except ConnectionClosed:
        return


dc_ws = ws_serve(gateway, "127.0.0.1", 0)
DC.port = dc_ws.socket.getsockname()[1]
threading.Thread(target=dc_ws.serve_forever, daemon=True).start()


def dispatch(t, d):
    DC.outbox.put(("dispatch", t, d))


def dm(text, user=OWNER_D, guild=None, ago=0.0, ref=None, author=None):
    mid = _dc_id()
    d = {"id": mid, "type": 19 if ref else 0, "channel_id": dm_chan(user),
         "author": author or {"id": user, "username": f"u{user[:3]}"},
         "content": text, "timestamp": now_iso(ago)}
    if guild:
        d["guild_id"] = guild
    if ref:
        d["message_reference"] = {"message_id": ref}
    dispatch("MESSAGE_CREATE", d)
    return mid


def press_d(custom_id, msg_id, user=OWNER_D):
    tok = f"tok-{_dc_id()}"
    dispatch("INTERACTION_CREATE", {
        "id": _dc_id(), "application_id": APP_ID, "type": 3, "token": tok,
        "channel_id": dm_chan(user), "user": {"id": user, "username": f"u{user[:3]}"},
        "message": {"id": msg_id}, "data": {"custom_id": custom_id, "component_type": 2}})
    return tok


def menu(name, value=None, opt="id", user=OWNER_D):
    tok = f"tok-{_dc_id()}"
    data = {"name": name, "type": 1}
    if value is not None:
        data["options"] = [{"name": opt, "type": 3, "value": value}]
    dispatch("INTERACTION_CREATE", {
        "id": _dc_id(), "application_id": APP_ID, "type": 2, "token": tok,
        "channel_id": dm_chan(user), "user": {"id": user, "username": f"u{user[:3]}"},
        "data": data})
    return tok


def d_posts(since, pred=lambda c: True):
    return [c for c in DC.rest.calls[since:] if c[0] == "POST" and c[1].endswith("/messages")
            and c[1].startswith("/channels/") and pred(c)]


def is_d_post(part, chat=None):
    return lambda c: (c[0] == "POST" and c[1].startswith("/channels/")
                      and c[1].endswith("/messages")
                      and part in ((c[2] or {}).get("content") or "")
                      and (chat is None or c[1] == f"/channels/{chat}/messages"))


def is_d_question(c):
    return (c[0] == "POST" and c[1].endswith("/messages")
            and bool((c[2] or {}).get("components")))


def d_buttons(c):
    return {b["label"]: b for b in c[2]["components"][0]["components"]}


# ── a fake Slack: the Web API and Socket Mode ──────────────────────────────
GOOD_BOT = "xoxb-1234567890-" + "a" * 24
GOOD_APP = "xapp-1-A0123-" + "b" * 30
OWNER_S, STRANGER_S = "UOWNER1", "USTRANGE"


class SL:
    api = Rec()         # (method, params, ts)
    sock = Rec()        # ("ack", envelope) | ("connect", path)
    lock = threading.Lock()
    n = 0
    outbox = queue.Queue()
    current = None
    app_ok = True
    throttle = 0
    port = 0


def _sl_n():
    with SL.lock:
        SL.n += 1
        return SL.n


def sl_ts():
    return f"{1800000000 + _sl_n()}.000100"


class FakeSlack(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, code=200, headers=None):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        params = json.loads(raw) if raw and "json" in (self.headers.get("Content-Type") or "") else {}
        method = self.path.rsplit("/", 1)[-1]
        auth = self.headers.get("Authorization") or ""
        if method == "apps.connections.open":
            if auth != f"Bearer {GOOD_APP}" or not SL.app_ok:
                self._send({"ok": False, "error": "invalid_auth"})
                return
            ticket = _sl_n()
            SL.api.add((method, {}, None))
            self._send({"ok": True, "url": f"ws://127.0.0.1:{SL.port}/link/?ticket={ticket}"})
            return
        if auth != f"Bearer {GOOD_BOT}":
            self._send({"ok": False, "error": "invalid_auth"})
            return
        if method == "auth.test":
            self._send({"ok": True, "user": "vibe", "user_id": "UBOT", "team": "Test",
                        "bot_id": "BBOT"})
            return
        if method == "chat.postMessage":
            with SL.lock:
                throttled = SL.throttle > 0
                if throttled:
                    SL.throttle -= 1
            if throttled:
                SL.api.add(("429", params, None))
                self._send({"ok": False, "error": "ratelimited"}, 429, {"Retry-After": "0"})
                return
            ch = str(params.get("channel"))
            dch = "D" + ch[1:] if ch.startswith("U") else ch
            ts = sl_ts()
            SL.api.add((method, params, ts))
            self._send({"ok": True, "channel": dch, "ts": ts})
            return
        SL.api.add((method, params, None))
        self._send({"ok": True})


sl_http = Quiet(("127.0.0.1", 0), FakeSlack)
threading.Thread(target=sl_http.serve_forever, daemon=True).start()
os.environ["VIBE_SLACK_API"] = f"http://127.0.0.1:{sl_http.server_port}/api"


def socket_mode(ws):
    me = object()
    SL.current = me
    SL.sock.add(("connect", ws.request.path))
    try:
        ws.send(json.dumps({"type": "hello", "num_connections": 1,
                            "connection_info": {"app_id": "A0123"}}))
        while True:
            if SL.current is me:
                try:
                    item = SL.outbox.get_nowait()
                except queue.Empty:
                    item = None
                if item is not None:
                    if item[0] == "close":
                        ws.close(1011, "test")
                        return
                    ws.send(json.dumps(item[1]))
            try:
                raw = ws.recv(timeout=0.05)
            except TimeoutError:
                continue
            SL.sock.add(("ack", json.loads(raw)))
    except ConnectionClosed:
        return


sl_ws = ws_serve(socket_mode, "127.0.0.1", 0)
SL.port = sl_ws.socket.getsockname()[1]
threading.Thread(target=sl_ws.serve_forever, daemon=True).start()


def envelope(kind, payload):
    eid = f"env-{_sl_n()}"
    SL.outbox.put(("send", {"envelope_id": eid, "type": kind, "payload": payload,
                            "accepts_response_payload": kind != "events_api"}))
    SL.last = eid
    return eid


def im(text, user=OWNER_S, ago=0.0, thread=None, **extra):
    ts = f"{time.time() - ago:.6f}"
    ev = {"type": "message", "channel": "D" + user[1:], "channel_type": "im",
          "user": user, "text": text, "ts": ts, "event_ts": ts, **extra}
    if thread:
        ev["thread_ts"] = thread
    envelope("events_api", {"type": "event_callback", "event": ev})
    return f"D{user[1:]}:{ts}"


def vibe_cmd(text, user=OWNER_S, chan=None):
    return envelope("slash_commands", {
        "command": "/vibe", "text": text, "user_id": user, "user_name": f"name{user[-1]}",
        "channel_id": chan or "D" + user[1:], "trigger_id": "t", "response_url": "http://x"})


def click(value, msg_id, user=OWNER_S):
    chan, _, ts = msg_id.partition(":")
    return envelope("interactive", {
        "type": "block_actions", "user": {"id": user, "username": f"name{user[-1]}"},
        "channel": {"id": chan}, "container": {"type": "message", "message_ts": ts,
                                               "channel_id": chan},
        "message": {"ts": ts}, "actions": [{"action_id": value, "value": value,
                                            "type": "button"}]})


def acked(eid, timeout=10):
    return SL.sock.wait_for(lambda c: c[0] == "ack" and c[1].get("envelope_id") == eid,
                            timeout=timeout)


def is_s_post(part, chan=None):
    return lambda c: (c[0] == "chat.postMessage" and part in (c[1].get("text") or "")
                      and (chan is None or c[1].get("channel") == chan))


def is_s_question(c):
    return c[0] == "chat.postMessage" and bool(c[1].get("blocks"))


def s_buttons(c):
    return {e["text"]["text"]: e for e in c[1]["blocks"][1]["elements"]}


def s_id(c):
    return "D" + c[1]["channel"][1:] + ":" + c[2]


# ── a fake provider (OpenRouter-shaped) for the jobs ────────────────────────
seen = []
reply = {"next": []}


class FakeLLM(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        seen.append(body)
        nxt = reply["next"].pop(0) if reply["next"] else answer("(no more replies)")
        out = json.dumps(nxt).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        except OSError:
            pass


llm = Quiet(("127.0.0.1", 0), FakeLLM)
threading.Thread(target=llm.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{llm.server_port}/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"


def answer(text="", calls_=None, cost=None):
    msg = {"role": "assistant", "content": text}
    if calls_:
        msg["tool_calls"] = calls_
    usage = {"prompt_tokens": 50, "completion_tokens": 5}
    if cost is not None:
        usage["cost"] = cost
    return {"model": "routed/model", "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": usage}


def call(name, args, cid="c1"):
    return [{"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]


res = {}


def ask_async(key, tool, args, chat=0, reply_to=0, label="routine morning"):
    def go():
        a = channel.Asker("job-" + key, label, chat=chat, reply_to=reply_to)
        res[key] = (a(tool, args), a.why)
    th = threading.Thread(target=go, daemon=True)
    th.start()
    return th


spawned = []


def fake_spawn(job):
    spawned.append(job)
    return ""


def start_daemon(t):
    d = channeld.Daemon(t, spawn=fake_spawn)
    d.poll_timeout = 1
    rc = {}
    th = threading.Thread(target=lambda: rc.setdefault("rc", d.run()), daemon=True)
    th.start()
    wait_until(lambda: (channel.ping() or {}).get("bot"), 10)
    return d, th, rc


# ─────────────────────────────────────────────────────────────────────────────
print("1. what a message says")

src = "rm *_old_* <@1>\nsee https://a_b.example/x_y and [x](y)\n# head\n1. one\n- two\n  > q"
out = discord.plain(src)
check("Discord: Markdown is escaped, so a command keeps its * and _",
      "rm \\*\\_old\\_\\* \\<@1>" in out and "\\[x\\](y)" in out, out)
check("…a link is left a link", "https://a_b.example/x_y" in out, out)
check("…and nothing at a line's start becomes a heading, a list or a quote",
      "\n\\# head\n1\\. one\n\\- two\n  \\> q" in out, out)
check("a code block cannot be ended early from inside",
      discord.fence("a```b") == "```\na``​`b\n```")
ps = chatlink.fit("*" * 5000, discord.LIMIT, discord.plain)
check("Discord: long text in parts that fit once escaped",
      len(ps) > 2 and all(len(p) <= 2000 for p in ps)
      and sum(p.count("*") for p in ps) == 5000, [len(p) for p in ps])
check("Slack: &, < and > escaped, and undone on the way in",
      slack.escape("a < b & c > d") == "a &lt; b &amp; c &gt; d"
      and slack.unescape("x &lt;b&gt; &amp; <https://e.example|e> <https://f.example>")
      == "x <b> & e https://f.example")
raw = chatlink.fit_raw("<" * 9000, slack.LIMIT, slack.escape)
check("Slack: a piece of <<< still fits once escaped",
      all(len(slack.escape(p)) <= slack.LIMIT for p in raw) and "".join(raw) == "<" * 9000)
try:
    discord.Discord("bad.token.here" + "z" * 30).me()
    check("Discord: a refused token raises", False)
except discord.DiscordError as e:
    check("Discord: a refused token raises fatal, with Discord's words and no token",
          e.fatal and e.code == 401 and "Unauthorized" in str(e) and "zzzz" not in str(e), str(e))
try:
    slack.Slack("xoxb-" + "q" * 30, GOOD_APP).me()
    check("Slack: a refused bot token raises", False)
except slack.SlackError as e:
    check("Slack: a refused bot token raises fatal, naming which token, not its text",
          e.fatal and "invalid_auth" in str(e) and "bot token" in str(e) and "qqqq" not in str(e),
          str(e))
try:
    slack.Slack(GOOD_BOT, "").check_app_token()
    check("Slack: no app-level token raises", False)
except slack.SlackError as e:
    check("Slack: no app-level token is fatal and says what to do",
          e.fatal and "vibe channel add slack" in str(e), str(e))

# ─────────────────────────────────────────────────────────────────────────────
print("2. Discord: the Gateway")

secrets.put("discord", GOOD_D)
channel.save({"kind": "discord", "bot": "vibe_test"})
code = channel.new_code()
td = channel.transport()
check("channel.transport() makes the Discord client", isinstance(td, discord.Discord))
since_rest = DC.rest.mark()
d, dth, drc = start_daemon(td)
check("it listens, and says as whom", (channel.ping() or {}).get("bot") == "vibe_test",
      channel.ping())
ident = DC.gw.wait_for(lambda c: c[0] == "identify")
check("it identifies with the bot token and the direct-messages intent only",
      ident is not None and ident[1]["token"] == GOOD_D and ident[1]["intents"] == 1 << 12,
      ident)
check("…and keeps the heartbeat, with the last sequence number",
      DC.gw.wait_for(lambda c: c[0] == "heartbeat" and c[1] is not None, timeout=5) is not None)
put = DC.rest.wait_for(lambda c: c[0] == "PUT", since_rest)
cmds = {c["name"]: c for c in (put[2] if put else [])}
check("the menu is registered: each command for the bot's DMs, /pair among them",
      put is not None and put[1] == f"/applications/{APP_ID}/commands"
      and {"status", "jobs", "stop", "run", "help", "pair"} <= set(cmds)
      and all(c["contexts"] == [1] for c in cmds.values()), put and put[2])
check("…/pair takes a required code, /stop an optional id",
      cmds.get("pair", {}).get("options", [{}])[0].get("required") is True
      and cmds.get("stop", {}).get("options", [{}])[0] == {
          "type": 3, "name": "id", "description": cmds["stop"]["description"],
          "required": False}, cmds.get("stop"))

since = DC.rest.mark()
dm("delete everything", user=STRANGER_D)
dm("/status", user=STRANGER_D)
dm("hello from a server", user=OWNER_D, guild="444")
dm("my own words", author={"id": BOT_ID, "username": "vibe_test", "bot": True})
check("a stranger, a server channel and the bot itself: no reply, nothing started",
      DC.rest.after(since, lambda c: c[0] == "POST") == [] and spawned == [])

since = DC.rest.mark()
tok = menu("pair", code, opt="code")
cb = DC.rest.wait_for(lambda c: c[1].startswith("/interactions/") and tok in c[1], since)
check("a command is acknowledged at once as 'thinking…', without the bot token",
      cb is not None and cb[2] == {"type": 5} and cb[4] == "", cb)
got = DC.rest.wait_for(lambda c: c[0] == "PATCH" and c[1] == f"/webhooks/{APP_ID}/{tok}/messages/@original",
                       since)
check("/pair from the menu pairs, and the answer fills in the 'thinking…'",
      got is not None and "Paired" in got[2]["content"] and channel.is_owner(OWNER_D)
      and got[4] == "", got)
own = channel.owners()
check("…the owner is kept as Discord's text id, reached in the DM channel",
      own and own[0]["id"] == OWNER_D and own[0]["chat"] == dm_chan(OWNER_D), own)

since = DC.rest.mark()
m1 = dm("check the disk")
wait_until(lambda: spawned)
spool = json.loads((channel.spool_dir() / f"{spawned[0]}.json").read_text()) if spawned else {}
check("a task becomes a job, its chat and message ids as Discord gave them",
      spool.get("task") == "check the disk" and spool.get("chat") == dm_chan(OWNER_D)
      and spool.get("msg") == m1, spool)
check("…and the DM shows the bot typing",
      DC.rest.wait_for(lambda c: c[1] == f"/channels/{dm_chan(OWNER_D)}/typing", since) is not None)
for j in spawned:
    channel.spool_take(j)
d.started.clear()
d.convo.clear()

since = DC.rest.mark()
m2 = dm("what is the time", ago=3600)
got = DC.rest.wait_for(is_d_post("Send it again"), since)
check("a message from an hour ago (a resumed session's replay) is not run",
      got is not None and got[2].get("message_reference", {}).get("message_id") == m2
      and len(spawned) == 1, got and got[2])

since = DC.rest.mark()
m3 = dm("/status")
got = DC.rest.wait_for(is_d_post("Spent:"), since)
check("/status typed as text works too, as a reply, with no pings and no previews",
      got is not None and got[2]["message_reference"]["message_id"] == m3
      and got[2]["allowed_mentions"] == {"parse": []} and got[2]["flags"] == 4, got and got[2])
routines.save({"name": "morning", "schedule": "daily", "task": "say good morning"})
since = DC.rest.mark()
tok = menu("routines")
got = DC.rest.wait_for(lambda c: c[0] == "PATCH" and tok in c[1], since)
check("/routines from the menu answers in a code block",
      got is not None and got[2]["content"].startswith("```\n"), got and got[2])
since = DC.rest.mark()
tok = menu("help")
got = DC.rest.wait_for(lambda c: c[0] == "PATCH" and tok in c[1], since)
check("/help says the commands with a /",
      got is not None and "/status — what is running" in got[2]["content"].replace("\\", ""),
      got and got[2])

# ─────────────────────────────────────────────────────────────────────────────
print("3. Discord: questions")

since = DC.rest.mark()
th = ask_async("d-allow", "bash", {"command": "rm *_old_*"})
q = DC.rest.wait_for(is_d_question, since)
b = d_buttons(q) if q else {}
check("a question goes to the owner's DM with Allow (green) and Decline (red)",
      q is not None and q[1] == f"/channels/{dm_chan(OWNER_D)}/messages"
      and b.get("Allow", {}).get("style") == 3 and b.get("Decline", {}).get("style") == 4,
      q and q[2])
check("…the command shown exactly, its * and _ escaped",
      q is not None and "rm \\*\\_old\\_\\*" in q[2]["content"], q and q[2]["content"])
since = DC.rest.mark()
tok = press_d(b["Allow"]["custom_id"], q[3], user=STRANGER_D)
got = DC.rest.wait_for(lambda c: c[1] == f"/webhooks/{APP_ID}/{tok}", since)
check("a stranger's press answers nothing, and only they are told why",
      got is not None and got[2]["flags"] == 64 and "owner" in got[2]["content"]
      and "d-allow" not in res, got and got[2])
since = DC.rest.mark()
tok = press_d(b["Allow"]["custom_id"], q[3])
th.join(10)
check("Allow is a yes", res.get("d-allow") == (True, ""), res.get("d-allow"))
ed = DC.rest.wait_for(lambda c: c[0] == "PATCH" and c[1] == f"/channels/{dm_chan(OWNER_D)}/messages/{q[3]}",
                      since)
check("…the question is edited to say so, its buttons gone",
      ed is not None and "Allowed" in ed[2]["content"] and ed[2]["components"] == [], ed and ed[2])
check("…the press acknowledged, and no extra 'Allowed.' message",
      DC.rest.wait_for(lambda c: tok in c[1] and c[1].startswith("/interactions/"), since) is not None
      and not DC.rest.after(since, lambda c: c[1] == f"/webhooks/{APP_ID}/{tok}", settle=0.5))
since = DC.rest.mark()
tok = press_d(b["Decline"]["custom_id"], q[3])
check("a press after the answer: told it is no longer open",
      DC.rest.wait_for(lambda c: c[1] == f"/webhooks/{APP_ID}/{tok}"
                       and "no longer open" in c[2]["content"], since) is not None)

since = DC.rest.mark()
th1 = ask_async("d1", "bash", {"command": "a"})
th2 = ask_async("d2", "bash", {"command": "b"})
wait_until(lambda: len([c for c in DC.rest.calls[since:] if is_d_question(c)]) == 2)
qs = [c for c in DC.rest.calls[since:] if is_d_question(c)]
qb = next((c for c in qs if "\n\nb\n" in c[2]["content"]), None)
dm("no", ref=qb[3] if qb else "0")
th2.join(10)
check("a written no in reply to one question answers that one",
      res.get("d2") == (False, channel.WHY_NO) and "d1" not in res, res)
qa = next(c for c in qs if c is not qb)
press_d(d_buttons(qa)["Allow"]["custom_id"], qa[3])
th1.join(10)
check("…and the other is still open until answered", res.get("d1") == (True, ""))

since = DC.rest.mark()
with DC.lock:
    DC.throttle = 1
mid = td.send(dm_chan(OWNER_D), "after a 429")
check("a 429 is waited out and the message sent",
      mid and DC.rest.wait_for(lambda c: c[0] == "429", since) is not None
      and DC.rest.wait_for(is_d_post("after a 429"), since) is not None)

# ─────────────────────────────────────────────────────────────────────────────
print("4. Discord: reconnecting")

since_gw = DC.gw.mark()
last_seq = DC.seq
DC.outbox.put(("close", 4000))
r = DC.gw.wait_for(lambda c: c[0] == "resume", since_gw, timeout=20)
check("a dropped connection resumes: the session and the last sequence number",
      r is not None and r[1]["session_id"] == "sess1" and r[1]["seq"] >= last_seq
      and r[1]["token"] == GOOD_D, r)
wait_until(td.up.is_set, 5)
since = DC.rest.mark()
dm("/crew")
check("…and messages arrive after it",
      DC.rest.wait_for(is_d_post("No crew"), since, timeout=10) is not None)
since_gw = DC.gw.mark()
DC.outbox.put(("raw", {"op": 7, "d": None}))
check("op 7 (reconnect): it resumes",
      DC.gw.wait_for(lambda c: c[0] == "resume", since_gw, timeout=20) is not None)
wait_until(td.up.is_set, 5)
since_gw = DC.gw.mark()
DC.outbox.put(("close", 4009))
r = DC.gw.wait_for(lambda c: c[0] in ("resume", "identify"), since_gw, timeout=20)
check("a 4009 (session timed out) identifies afresh instead", r is not None and r[0] == "identify",
      r)
wait_until(td.up.is_set, 5)
since_gw = DC.gw.mark()
DC.no_ack = True
r = DC.gw.wait_for(lambda c: c[0] == "resume", since_gw, timeout=20)
DC.no_ack = False
check("a heartbeat nobody acknowledges: it reconnects and resumes", r is not None)
wait_until(td.up.is_set, 5)
check("the listener stayed up through all of it", dth.is_alive() and channel.ping() is not None)

# ─────────────────────────────────────────────────────────────────────────────
print("5. a Discord task end to end")

d.spawn = channeld.spawn_job
os.environ["VIBE_BACKEND"] = "openrouter"
note = SCRATCH / "home" / "note.txt"
seen.clear()
reply["next"] = [answer("", call("write_file", {"path": str(note), "content": "hello"})),
                 answer("I wrote hello to note.txt.", cost=0.012)]
since = DC.rest.mark()
m1 = dm("write hello to my note")
q = DC.rest.wait_for(is_d_question, since, timeout=60)
check("the job's question reaches the DM, in reply to the task",
      q is not None and "This task wants to run write\\_file" in q[2]["content"]
      and q[2].get("message_reference", {}).get("message_id") == m1, q and q[2])
check("…and nothing is written before the answer", not note.exists())
if q:
    press_d(d_buttons(q)["Allow"]["custom_id"], q[3])
got = DC.rest.wait_for(is_d_post("I wrote hello"), since, timeout=60)
check("Allow: the file is written", note.exists() and note.read_text() == "hello")
check("the answer comes back as a reply to the task, with its cost and /job id",
      got is not None and got[2].get("message_reference", {}).get("message_id") == m1
      and "$0.01" in got[2]["content"] and "/job " in got[2]["content"], got and got[2])
os.environ["VIBE_BACKEND"] = "synapd"
d.spawn = fake_spawn

# ─────────────────────────────────────────────────────────────────────────────
print("6. Discord: a refused token")

DC.outbox.put(("close", 4004))
dth.join(20)
check("close 4004 stops the listener with 1, and takes its socket with it",
      not dth.is_alive() and drc.get("rc") == 1 and not channel.sock_path().exists(), drc)

# ─────────────────────────────────────────────────────────────────────────────
print("7. Slack: Socket Mode")

secrets.clear("discord")
secrets.put("slack", GOOD_BOT)
secrets.put(channel.SLACK_APP, GOOD_APP)
channel.save({"kind": "slack", "bot": "vibe"})
check("two tokens and nobody paired: not configured", not channel.configured())
code = channel.new_code()
ts_ = channel.transport()
check("channel.transport() makes the Slack client, with both tokens",
      isinstance(ts_, slack.Slack) and ts_._app == GOOD_APP)
spawned.clear()
d, dth, drc = start_daemon(ts_)
check("it connects through Socket Mode and listens",
      SL.sock.wait_for(lambda c: c[0] == "connect" and "ticket=" in c[1]) is not None
      and wait_until(ts_.up.is_set, 10) and channel.ping() is not None)

since = SL.api.mark()
im("delete everything", user=STRANGER_S)
e1 = SL.last
e2 = vibe_cmd("status", user=STRANGER_S)
im("edited", subtype="message_changed")
e3 = SL.last
im("from a bot", bot_id="BOTHER")
e4 = SL.last
missing = [e for e in (e1, e2, e3, e4) if not acked(e)]
check("every envelope is acknowledged, whatever is in it", not missing,
      (missing, [c for c in SL.sock.calls if c[0] == "ack"][-6:]))
check("a stranger, an edit and a bot's message: no reply, nothing started",
      SL.api.after(since, lambda c: c[0] == "chat.postMessage") == [] and spawned == [])

since = SL.api.mark()
vibe_cmd(f"pair {code}")
got = SL.api.wait_for(is_s_post("Paired"), since)
check("/vibe pair CODE pairs, the answer in the owner's DM, saying /vibe help",
      got is not None and got[1]["channel"] == OWNER_S and "/vibe help" in got[1]["text"]
      and got[1]["mrkdwn"] is False and channel.is_owner(OWNER_S), got and got[1])
check("…the owner kept as their user id, reached at it",
      channel.owners()[0]["id"] == OWNER_S and channel.owners()[0]["chat"] == OWNER_S)
check("now configured", channel.configured())

since = SL.api.mark()
mt = im("check &lt;disk&gt; &amp; tidy")
wait_until(lambda: spawned)
spool = json.loads((channel.spool_dir() / f"{spawned[0]}.json").read_text()) if spawned else {}
check("a DM task becomes a job: Slack's escaping undone, keyed by the user",
      spool.get("task") == "check <disk> & tidy" and spool.get("chat") == OWNER_S
      and spool.get("msg") == mt, spool)
for j in spawned:
    channel.spool_take(j)
d.started.clear()
d.convo.clear()

since = SL.api.mark()
eid = vibe_cmd("status", chan="C0PUBLIC")
ack = acked(eid)
got = SL.api.wait_for(is_s_post("Spent:"), since)
check("/vibe status typed in a channel: the ack says where the answer is, and it goes to the DM",
      ack is not None and "Messages tab" in ack[1].get("payload", {}).get("text", "")
      and got is not None and got[1]["channel"] == OWNER_S, (ack, got and got[1]))
since = SL.api.mark()
vibe_cmd("")
got = SL.api.wait_for(is_s_post("/vibe status — what is running"), since)
check("/vibe alone is /vibe help, its commands written /vibe …", got is not None)
since = SL.api.mark()
vibe_cmd("routines")
got = SL.api.wait_for(lambda c: c[0] == "chat.postMessage" and c[1]["text"].startswith("```"),
                      since)
check("/vibe routines answers in a code block", got is not None and got[1]["mrkdwn"] is True,
      got and got[1])
since = SL.api.mark()
im("what is the time", ago=3600)
check("a message from an hour ago is not run",
      SL.api.wait_for(is_s_post("Send it again"), since) is not None and len(spawned) == 1)

# ─────────────────────────────────────────────────────────────────────────────
print("8. Slack: questions")

since = SL.api.mark()
th = ask_async("s-allow", "bash", {"command": "echo <x> & y"})
q = SL.api.wait_for(is_s_question, since)
b = s_buttons(q) if q else {}
check("a question goes to the owner with Allow (primary) and Decline (danger)",
      q is not None and q[1]["channel"] == OWNER_S
      and b.get("Allow", {}).get("style") == "primary"
      and b.get("Decline", {}).get("style") == "danger", q and q[1])
check("…the command shown as written in the block, escaped in the fallback text",
      q is not None and "echo <x> & y" in q[1]["blocks"][0]["text"]["text"]
      and q[1]["blocks"][0]["text"]["type"] == "plain_text"
      and "echo &lt;x&gt; &amp; y" in q[1]["text"], q and q[1])
since = SL.api.mark()
eid = click(b["Allow"]["value"], s_id(q))
th.join(10)
check("Allow is a yes, and the press acknowledged", res.get("s-allow") == (True, "")
      and acked(eid) is not None, res.get("s-allow"))
ed = SL.api.wait_for(lambda c: c[0] == "chat.update", since)
check("…the question is edited in its DM channel, its buttons gone",
      ed is not None and ed[1]["channel"] == "D" + OWNER_S[1:] and ed[1]["ts"] == q[2]
      and "Allowed" in ed[1]["text"]
      and [bl["type"] for bl in ed[1]["blocks"]] == ["section"], ed and ed[1])
check("…and no extra 'Allowed.' message",
      not SL.api.after(since, is_s_post("Allowed."), settle=0.5))
since = SL.api.mark()
click(b["Decline"]["value"], s_id(q))
check("a press after the answer: told it is no longer open",
      SL.api.wait_for(is_s_post("no longer open", OWNER_S), since) is not None)

since = SL.api.mark()
th1 = ask_async("s1", "bash", {"command": "a"})
th2 = ask_async("s2", "bash", {"command": "b"})
wait_until(lambda: len([c for c in SL.api.calls[since:] if is_s_question(c)]) == 2)
qs = [c for c in SL.api.calls[since:] if is_s_question(c)]
qb = next((c for c in qs if "\n\nb\n" in c[1]["blocks"][0]["text"]["text"]), None)
im("no", thread=qb[2] if qb else "0")
th2.join(10)
check("a no in one question's thread answers that one",
      res.get("s2") == (False, channel.WHY_NO) and "s1" not in res, res)
qa = next(c for c in qs if c is not qb)
click(s_buttons(qa)["Allow"]["value"], s_id(qa))
th1.join(10)
check("…and the other is still open until answered", res.get("s1") == (True, ""))

since = SL.api.mark()
with SL.lock:
    SL.throttle = 1
mid = ts_.send(OWNER_S, "after a 429")
check("a 429 is waited out and the message sent",
      mid.startswith("D") and SL.api.wait_for(lambda c: c[0] == "429", since) is not None
      and SL.api.wait_for(is_s_post("after a 429"), since) is not None)

since_sock = SL.sock.mark()
SL.outbox.put(("send", {"type": "disconnect", "reason": "refresh_requested"}))
check("a refresh: a new URL and a new connection, at once",
      SL.sock.wait_for(lambda c: c[0] == "connect", since_sock, timeout=10) is not None)
wait_until(ts_.up.is_set, 5)
since = SL.api.mark()
vibe_cmd("crew")
check("…and commands arrive after it", SL.api.wait_for(is_s_post("No crew"), since) is not None)
since_sock = SL.sock.mark()
SL.outbox.put(("close",))
check("a dropped connection: it connects again",
      SL.sock.wait_for(lambda c: c[0] == "connect", since_sock, timeout=20) is not None)
wait_until(ts_.up.is_set, 5)

# ─────────────────────────────────────────────────────────────────────────────
print("9. a Slack task end to end")

d.spawn = channeld.spawn_job
os.environ["VIBE_BACKEND"] = "openrouter"
note.unlink()
seen.clear()
reply["next"] = [answer("", call("write_file", {"path": str(note), "content": "slack"})),
                 answer("Wrote it.", cost=0.02)]
since = SL.api.mark()
im("write slack to my note")
q = SL.api.wait_for(is_s_question, since, timeout=60)
check("the job's question reaches the owner's DM",
      q is not None and q[1]["channel"] == OWNER_S and "write_file" in q[1]["text"],
      q and q[1])
if q:
    click(s_buttons(q)["Allow"]["value"], s_id(q))
got = SL.api.wait_for(is_s_post("Wrote it."), since, timeout=60)
check("Allow: the file is written", note.exists() and note.read_text() == "slack")
check("the answer comes to the DM, its job written /vibe job …",
      got is not None and got[1]["channel"] == OWNER_S and "/vibe job " in got[1]["text"],
      got and got[1])
os.environ["VIBE_BACKEND"] = "synapd"
d.spawn = fake_spawn

# ─────────────────────────────────────────────────────────────────────────────
print("10. Slack: a refused app token")

SL.app_ok = False
SL.outbox.put(("close",))
dth.join(30)
SL.app_ok = True
check("an app token Slack refuses stops the listener with 1",
      not dth.is_alive() and drc.get("rc") == 1 and not channel.sock_path().exists(), drc)

# ─────────────────────────────────────────────────────────────────────────────
print("11. without python-websockets")

hidden = sys.modules.get("websockets.sync.client")
sys.modules["websockets.sync.client"] = None
try:
    check("it is noticed, and the fix named",
          "sudo pacman -S python-websockets" in channel.websockets_missing())
    try:
        chatlink.connect("ws://127.0.0.1:9", "Slack")
        check("a socket without it raises", False)
    except channel.TransportError as e:
        check("a socket without it is a fatal error, not a retry loop", e.fatal, str(e))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = channel_cli.verb_channel(["add", "discord", GOOD_D])
    check("`vibe channel add discord` refuses before it asks for a token",
          rc == 1 and "python-websockets" in buf.getvalue(), buf.getvalue())
    check("the listener exits 0 — restarting would not install it",
          channeld.serve() == 0 and not channel.sock_path().exists())
    check("…but sending still works: it needs no websocket",
          channel.say("sent without a socket") == ""
          and SL.api.wait_for(is_s_post("sent without a socket")) is not None)
finally:
    if hidden is not None:
        sys.modules["websockets.sync.client"] = hidden
    else:
        del sys.modules["websockets.sync.client"]

# ─────────────────────────────────────────────────────────────────────────────
print("12. the CLI and the window")


def vibe(*args, stdin=None):
    env = dict(os.environ, VIBE_BACKEND="synapd")
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], input=stdin,
                       capture_output=True, text=True, env=env, timeout=120)
    return r.returncode, r.stdout, r.stderr


rc, out, err = vibe("channel")
check("`vibe channel` shows Slack, both tokens, the owner",
      rc == 0 and out.startswith("slack") and "bot token: file, app token: file" in out
      and f"({OWNER_S})" in out, out + err)
(SCRATCH / "systemctl.log").write_text("")
channel._write_private(channel.state_path(), {"offset": 4242})
rc, out, err = vibe("channel", "add", "discord", "-", stdin="not a token\n")
check("a malformed Discord token is refused before Discord is asked",
      rc == 2 and "does not look like" in out, out)
rc, out, err = vibe("channel", "add", "discord", "-", stdin="Q" * 24 + ".Gabcd." + "z" * 30 + "\n")
check("…and one Discord refuses is not stored, the Slack app left as it was",
      rc == 1 and "did not accept" in out and secrets.get("discord") == ""
      and channel.kind() == "slack", out)
rc, out, err = vibe("channel", "add", "discord", "-", stdin=GOOD_D + "\n")
check("`vibe channel add discord -` checks it, replaces Slack, forgets its tokens and owners",
      rc == 0 and "connected @vibe_test" in out and "replacing the Slack bot" in out
      and channel.kind() == "discord" and secrets.get("slack") == ""
      and secrets.get(channel.SLACK_APP) == "" and not channel.owners()
      and (cfg.key_path("discord").stat().st_mode & 0o777) == 0o600, out + err)
check("…prints the link that adds the bot to a server, and /pair CODE",
      f"client_id={APP_ID}" in out and "scope=bot+applications.commands" in out
      and "/pair " in out and GOOD_D not in out, out)
check("…starts the listener, and forgets the old update offset",
      "restart vibe-channel.service" in (SCRATCH / "systemctl.log").read_text()
      and not channel.state_path().exists())
channel.try_code(channel.new_code(), OWNER_D, dm_chan(OWNER_D), "@owner")
rc, out, err = vibe("channel", "add", "discord", "-", stdin=GOOD_D + "\n")
check("the same Discord bot again keeps its paired accounts",
      rc == 0 and channel.is_owner(OWNER_D) and channel.load().get("bot_id") == BOT_ID
      and "forgotten" not in out, out)
c = channel.load()
c["bot_id"] = "123123123123123123"
channel.save(c)
rc, out, err = vibe("channel", "add", "discord", "-", stdin=GOOD_D + "\n")
check("…another bot of the same app forgets them: they were paired with the old one",
      rc == 0 and not channel.owners() and "pair again" in out
      and channel.load().get("bot_id") == BOT_ID, out)
c = channel.load()
c["reports"], c["wait"] = "failures", 7
channel.save(c)
rc, out, err = vibe("channel", "add", "slack", "-", stdin=GOOD_BOT + "\n")
check("Slack with one token: says it takes two, and how to make them",
      rc == 2 and "two tokens" in out and "manifest" in out and channel.kind() == "discord", out)
rc, out, err = vibe("channel", "add", "slack", "-", stdin=f"{GOOD_APP}\n{GOOD_BOT}\n")
check("`vibe channel add slack -` takes the two in either order, checks both, replaces Discord",
      rc == 0 and "connected @vibe" in out and channel.kind() == "slack"
      and secrets.get("slack") == GOOD_BOT and secrets.get(channel.SLACK_APP) == GOOD_APP
      and secrets.get("discord") == "", out + err)
check("…keeps the settings, and says to pair with /vibe pair CODE",
      channel.reports() == "failures" and channel.wait_minutes() == 7
      and "/vibe pair " in out and "invite" not in channel.load(), out)
rc, out, err = vibe("channel", "add", "slack", "-", stdin=f"{GOOD_BOT}\nxapp-1-" + "c" * 30 + "\n")
check("an app token Slack refuses is not stored",
      rc == 1 and "app-level token" in out and secrets.get(channel.SLACK_APP) == GOOD_APP, out)
rc, out, err = vibe("channel", "manifest", "slack")
try:
    man = json.loads(out)
except ValueError:
    man = {}
check("`vibe channel manifest slack` is a manifest: Socket Mode, /vibe, the DM event, the scopes"
      " (files:read and files:write for pictures)",
      rc == 0 and man.get("settings", {}).get("socket_mode_enabled") is True
      and man["features"]["slash_commands"][0]["command"] == "/vibe"
      and "url" not in man["features"]["slash_commands"][0]
      and man["settings"]["event_subscriptions"]["bot_events"] == ["message.im"]
      and set(man["oauth_config"]["scopes"]["bot"]) == {"chat:write", "im:history",
                                                       "im:write", "commands", "files:read",
                                                       "files:write"}
      and man["features"]["app_home"]["messages_tab_read_only_enabled"] is False, out)
rc, out, err = vibe("channel", "rm")
check("`vibe channel rm` forgets both Slack tokens",
      rc == 0 and secrets.get("slack") == "" and secrets.get(channel.SLACK_APP) == ""
      and not channel.config_path().exists(), out)

wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
wire_out.seek(0)
wire_out.truncate()
eng._slash(f"/channel add slack {GOOD_BOT} {GOOD_APP}")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
xs = "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)
check("the window's /channel add slack takes both tokens and connects",
      "connected @vibe" in xs and "/vibe pair " in xs, xs)
check("…and neither token appears in anything the window gets",
      GOOD_BOT not in wire_out.getvalue() and GOOD_APP not in wire_out.getvalue()
      and "b" * 30 not in wire_out.getvalue(), wire_out.getvalue()[:300])
wire_out.seek(0)
wire_out.truncate()
eng._slash("/channel add discord")
xs = "\n".join(serve.dec(r[2]) for r in [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
               if r[0] == "X" and len(r) > 2)
check("/channel add discord with no token says where to make one",
      "discord.com/developers/applications" in xs and "/channel add discord <token>" in xs, xs)

for srv in (dc_http, sl_http, llm):
    srv.shutdown()
dc_ws.shutdown()
sl_ws.shutdown()
print(f"\n  {npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
