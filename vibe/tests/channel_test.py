"""The chat app — with a fake Telegram, a fake provider, and no real systemd.

  1. telegram.py: long text in parts, a monospaced table, what an error says
     (and that the token never appears in one).
  2. channel.json and pairing: a code is kept as a hash, 0600; five wrong
     tries burn it; it expires; a right one makes an owner.
  3. With no listener, a question is a no at once, and says why.
  4. The listener: strangers and groups get nothing, a stale message is not
     run, a task becomes a job with the conversation before it, /new ends
     it, a crew member by @name, at most three at once.
  5. Questions: Allow and Decline buttons, a stranger's press answers
     nothing, a written yes or no, two open questions, no answer in time, a
     job that went away.
  6. The commands: /help /status /jobs /job /routines /run /crew, an unknown
     one, and a second listener refused.
  7. A task end to end, in its own process: the question reaches the phone,
     Allow writes the file, the answer comes back as a reply; the next task
     carries the conversation, and a written "no" declines its command.
  8. /stop ends a running task as `stopped`, and its reply says so.
  9. A routine's result is sent as --reports says; with the chat app paired
     and its listener down, a gated tool is declined and the model told why.
 10. The CLI as separate processes, and the window's /channel (the token is
     not echoed); a refused token stops the listener.
 11. jobs.db from vibe 44 gains `origin`.

Scratch everything, as routines_test.py does.

Usage: channel_test.py            (from the vibe source tree)
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-channel-test-"))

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
# Children of this test (the tasks the listener starts) run THIS tree, with a
# scratch HOME — chibi's memory lives under it.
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
# ⛔ A secret-tool that stores nothing — the real one would write the test's
# token into the desktop's keyring. Like a box with no keyring: it says
# nothing and exits 0, so the token goes to the 0600 file.
(BIN / "secret-tool").write_text("#!/bin/sh\nexit 0\n")
(BIN / "secret-tool").chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import (channel, channel_cli, channeld, chibi_bridge, crew, jobs,  # noqa: E402
                  routines, runner, secrets, serve, spend, telegram)

secrets.keyring_get = lambda provider: ""
secrets.keyring_put = lambda provider, key: False
secrets.keyring_clear = lambda provider: None
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:400]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


class Quiet(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


# ── a fake Telegram ─────────────────────────────────────────────────────────
GOOD = "123456:" + "A" * 35
OWNER, STRANGER = 1001, 2002


class TG:
    cond = threading.Condition()
    updates = []
    next_update = 1
    next_msg = 500
    calls = []          # (method, params, message id or None)


def _new_msg_id():
    with TG.cond:
        TG.next_msg += 1
        return TG.next_msg


class FakeTelegram(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        params = json.loads(self.rfile.read(n) or b"{}")
        _, bot, method = self.path.split("/", 2)
        if bot != f"bot{GOOD}":
            self._send(401, {"ok": False, "error_code": 401,
                             "description": "Unauthorized"})
            return
        if method == "getMe":
            self._send(200, {"ok": True, "result": {"id": 123456, "is_bot": True,
                                                    "username": "test_vibe_bot"}})
            return
        if method == "getUpdates":
            off = int(params.get("offset") or 0)
            end = time.monotonic() + min(float(params.get("timeout") or 0), 1.0)
            with TG.cond:
                TG.updates = [u for u in TG.updates if u["update_id"] >= off]
                while not TG.updates and time.monotonic() < end:
                    TG.cond.wait(max(0.01, end - time.monotonic()))
                got = list(TG.updates)
            self._send(200, {"ok": True, "result": got})
            return
        mid = None
        if method == "sendMessage":
            mid = _new_msg_id()
            result = {"message_id": mid, "chat": {"id": params.get("chat_id")},
                      "text": params.get("text")}
        else:
            result = True
        with TG.cond:
            TG.calls.append((method, params, mid))
            TG.cond.notify_all()
        self._send(200, {"ok": True, "result": result})


tg = Quiet(("127.0.0.1", 0), FakeTelegram)
threading.Thread(target=tg.serve_forever, daemon=True).start()
os.environ["VIBE_TELEGRAM_API"] = f"http://127.0.0.1:{tg.server_port}"


def push(update):
    with TG.cond:
        update["update_id"] = TG.next_update
        TG.next_update += 1
        TG.updates.append(update)
        TG.cond.notify_all()


def say_to_bot(text, user=OWNER, chat=None, private=True, date=None, reply_to=0):
    mid = _new_msg_id()
    m = {"message_id": mid, "from": {"id": user, "username": f"u{user}"},
         "chat": {"id": chat or user, "type": "private" if private else "group"},
         "date": int(date if date is not None else time.time()), "text": text}
    if reply_to:
        m["reply_to_message"] = {"message_id": reply_to}
    push({"message": m})
    return mid


def press(data, msg_id, user=OWNER):
    push({"callback_query": {"id": f"q{_new_msg_id()}",
                             "from": {"id": user, "username": f"u{user}"},
                             "message": {"message_id": msg_id, "chat": {"id": user}},
                             "data": data}})


def mark():
    with TG.cond:
        return len(TG.calls)


def wait_for(pred, since=0, timeout=15.0):
    """The first call after `since` that `pred` accepts, or None."""
    end = time.monotonic() + timeout
    with TG.cond:
        while True:
            for c in TG.calls[since:]:
                if pred(c):
                    return c
            left = end - time.monotonic()
            if left <= 0:
                return None
            TG.cond.wait(left)


def sent_after(since, settle=1.5):
    time.sleep(settle)
    with TG.cond:
        return [c for c in TG.calls[since:] if c[0] == "sendMessage"]


def is_send(text_part, chat=None):
    return lambda c: (c[0] == "sendMessage" and text_part in (c[1].get("text") or "")
                      and (chat is None or c[1].get("chat_id") == chat))


def is_question(c):
    return c[0] == "sendMessage" and "reply_markup" in c[1]


def buttons(c):
    row = c[1]["reply_markup"]["inline_keyboard"][0]
    return {b["text"]: b["callback_data"] for b in row}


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
        if isinstance(nxt, tuple) and nxt[0] == "sleep":
            time.sleep(nxt[1])
            nxt = answer("too late")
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


# ─────────────────────────────────────────────────────────────────────────────
print("1. telegram.py")

ps = telegram.parts("x" * 9000)
check("long text goes in parts Telegram takes", [len(p) for p in ps] == [3900, 3900, 1200], ps and len(ps))
ps = telegram.parts(("a line\n" * 1000))
check("…split at a line break", all(not p.startswith("\n") and len(p) <= 3900 for p in ps)
      and sum(len(p) for p in ps) + len(ps) - 1 == 7000, [len(p) for p in ps])
t = telegram.Telegram(GOOD)
since = mark()
mid = t.send(OWNER, "naïve 🙂 table", mono=True)
c = wait_for(lambda c: c[2] == mid, since)
check("a table goes out monospaced, its length in UTF-16 units",
      c is not None and c[1]["entities"] == [{"type": "pre", "offset": 0, "length": 14}]
      and "parse_mode" not in c[1], c and c[1])
try:
    telegram.Telegram("999999:" + "B" * 35).me()
    check("a refused token raises", False)
except telegram.TelegramError as e:
    check("a refused token raises with Telegram's words and code 401, never the token",
          e.code == 401 and "Unauthorized" in str(e) and "BBBB" not in str(e), str(e))
os.environ["VIBE_TELEGRAM_API"] = "http://127.0.0.1:9"
try:
    telegram.Telegram(GOOD).me()
    check("an unreachable Telegram raises", False)
except telegram.TelegramError as e:
    check("an unreachable Telegram raises code 0, without the token",
          e.code == 0 and "AAAA" not in str(e) and "cannot reach" in str(e), str(e))
os.environ["VIBE_TELEGRAM_API"] = f"http://127.0.0.1:{tg.server_port}"

# ─────────────────────────────────────────────────────────────────────────────
print("2. channel.json and pairing")

check("nothing set up: not configured", not channel.configured() and channel.kind() == "")
secrets.put("telegram", GOOD)
channel.save({"kind": "telegram", "bot": "test_vibe_bot"})
check("a token and no owner is still not configured", not channel.configured())
code = channel.new_code()
raw = channel.config_path().read_text()
check("the code is kept as a hash, the file 0600",
      code not in raw and (channel.config_path().stat().st_mode & 0o777) == 0o600, raw)
check("a wrong code", channel.try_code("000000" if code != "000000" else "111111",
                                       STRANGER, STRANGER, "x") == "wrong")
for _ in range(channel.PAIR_TRIES - 1):
    channel.try_code("bad", STRANGER, STRANGER, "x")
check("five wrong tries burn the code: the right one no longer works",
      channel.try_code(code, OWNER, OWNER, "o") == "none" and not channel.owners())
code = channel.new_code()
c = channel.load()
c["pairing"]["expires"] = time.time() - 1
channel.save(c)
check("an expired code says so", channel.try_code(code, OWNER, OWNER, "o") == "expired"
      and not channel.owners())
code = channel.new_code()
check("the right code pairs", channel.try_code(code, OWNER, OWNER, "@owner") == "paired"
      and channel.owner_ids() == {str(OWNER)} and "pairing" not in channel.load())
check("…an owner is the same id as a number or as text (Discord's and Slack's are text)",
      channel.is_owner(OWNER) and channel.is_owner(str(OWNER)) and not channel.is_owner(STRANGER)
      and not channel.is_owner("") and channel.same(OWNER, str(OWNER)) and not channel.same(0, "0"))
check("…once: no code is waiting afterwards", channel.try_code(code, STRANGER, STRANGER, "x") == "none")
check("now it is configured", channel.configured())

# ─────────────────────────────────────────────────────────────────────────────
print("3. no listener")

a = channel.Asker("j0", "routine x")
t0 = time.monotonic()
ok = a("bash", {"command": "ls"})
check("with no listener a question is a no, at once, saying the chat app is not running",
      ok is False and a.why == channel.WHY_DOWN and time.monotonic() - t0 < 3)
check("no listener: ping is None", channel.ping() is None)

# ─────────────────────────────────────────────────────────────────────────────
print("4. the listener")

spawned = []


def fake_spawn(job):
    spawned.append(job)
    return ""


d = channeld.Daemon(channel.transport(), spawn=fake_spawn)
d.poll_timeout = 1
dthread = threading.Thread(target=d.run, daemon=True)
dthread.start()
end = time.monotonic() + 10
# It answers on its socket before it has asked the bot API who it is (a ping
# then says bot ""), so wait for the name, not for the first answer.
while not (channel.ping() or {}).get("bot") and time.monotonic() < end:
    time.sleep(0.05)
p = channel.ping()
check("it listens, and says as whom", p is not None and p.get("bot") == "test_vibe_bot", p)
check("the socket is the owner's alone",
      (channel.sock_path().stat().st_mode & 0o777) == 0o600
      and (channel.sock_path().parent.stat().st_mode & 0o777) == 0o700)
check("it set the command menu", wait_for(lambda c: c[0] == "setMyCommands") is not None)

since = mark()
say_to_bot("delete everything", user=STRANGER)
say_to_bot("/status", user=STRANGER)
say_to_bot("hi from a group", user=OWNER, chat=-555, private=False)
check("a stranger, and a group, get no reply and start nothing",
      sent_after(since) == [] and spawned == [])

since = mark()
say_to_bot("/pair 000", user=STRANGER)
check("a stranger's pairing code with none waiting gets no reply", sent_after(since) == [])
code = channel.new_code()
since = mark()
say_to_bot("/pair 999999" if code != "999999" else "/pair 888888", user=STRANGER)
check("a wrong code is told so", wait_for(is_send("not the code", STRANGER), since) is not None)
STRANGER2 = 3003
since = mark()
say_to_bot(f"/start {code}", user=STRANGER2)
check("/start CODE pairs (the link the CLI prints sends that)",
      wait_for(is_send("Paired", STRANGER2), since) is not None
      and channel.is_owner(STRANGER2))
c = channel.load()
c["owners"] = [o for o in c["owners"] if o["id"] != STRANGER2]
channel.save(c)

since = mark()
say_to_bot("what is the time", date=time.time() - 3600)
check("a message from an hour ago is not run, and says to send it again",
      wait_for(is_send("Send it again", OWNER), since) is not None and spawned == [])

since = mark()
m1 = say_to_bot("check the disk")
end = time.monotonic() + 10
while not spawned and time.monotonic() < end:
    time.sleep(0.05)
job1 = spawned[0] if spawned else ""
spool1 = json.loads((channel.spool_dir() / f"{job1}.json").read_text()) if job1 else {}
check("a task becomes a job: spooled with the chat and message, no history",
      spool1.get("task") == "check the disk" and spool1.get("chat") == OWNER
      and spool1.get("msg") == m1 and spool1.get("history") == [], spool1)
check("the spool file is 0600 in a 0700 directory",
      job1 and ((channel.spool_dir() / f"{job1}.json").stat().st_mode & 0o777) == 0o600
      and (channel.spool_dir().stat().st_mode & 0o777) == 0o700)
check("…and the chat shows it typing", wait_for(lambda c: c[0] == "sendChatAction", since) is not None)
say_to_bot("and the other disk")
end = time.monotonic() + 10
while len(spawned) < 2 and time.monotonic() < end:
    time.sleep(0.05)
spool2 = channel.spool_take(spawned[1]) if len(spawned) > 1 else {}
check("the next task carries the conversation", spool2.get("history") == [job1], spool2)
since = mark()
say_to_bot("/new")
wait_for(is_send("Starting fresh"), since)
say_to_bot("something else")
end = time.monotonic() + 10
while len(spawned) < 3 and time.monotonic() < end:
    time.sleep(0.05)
spool3 = channel.spool_take(spawned[2]) if len(spawned) > 2 else {}
check("/new: the next one starts fresh", spool3.get("history") == [], spool3)
since = mark()
say_to_bot("one too many")
check("a fourth at once is refused while three are starting",
      wait_for(is_send("already running"), since) is not None and len(spawned) == 3)
d.started.clear()

crew.save({"name": "scout", "role": "finds things"})
say_to_bot("@scout find my notes")
end = time.monotonic() + 10
while len(spawned) < 4 and time.monotonic() < end:
    time.sleep(0.05)
spool4 = channel.spool_take(spawned[3]) if len(spawned) > 3 else {}
check("@name gives it to that member of the crew",
      spool4.get("agent") == "scout" and spool4.get("task") == "find my notes", spool4)
since = mark()
say_to_bot("@ghost do it")
check("@ an unknown name says who is on the crew",
      wait_for(is_send("scout"), since) is not None and len(spawned) == 4)
d.started.clear()
d.convo.clear()
for j in spawned:
    channel.spool_take(j)

# ─────────────────────────────────────────────────────────────────────────────
print("5. questions")

res = {}


def ask_async(key, tool, args, chat=0, reply_to=0, label="routine morning"):
    def go():
        a = channel.Asker("job-" + key, label, chat=chat, reply_to=reply_to)
        res[key] = (a(tool, args), a.why)
    th = threading.Thread(target=go, daemon=True)
    th.start()
    return th


since = mark()
th = ask_async("allow", "bash", {"command": "df -h", "crew": "scout"})
q = wait_for(is_question, since)
check("a question reaches every owner, saying who asks and the command",
      q is not None and q[1]["chat_id"] == OWNER
      and q[1]["text"].startswith("Scout (crew, working on routine morning) wants to run bash")
      and "df -h" in q[1]["text"] and "No answer in" in q[1]["text"], q and q[1].get("text"))
check("…with Allow and Decline", q is not None and set(buttons(q)) == {"Allow", "Decline"})
since = mark()
press(buttons(q)["Allow"], q[2], user=STRANGER)
check("a stranger's press answers nothing",
      wait_for(lambda c: c[0] == "answerCallbackQuery" and "owner" in c[1].get("text", ""), since)
      is not None and "allow" not in res)
press(buttons(q)["Allow"], q[2])
th.join(10)
check("Allow is a yes", res.get("allow") == (True, ""), res.get("allow"))
check("…the question is edited to say so, buttons gone",
      wait_for(lambda c: c[0] == "editMessageText" and c[1]["message_id"] == q[2]
               and "Allowed" in c[1]["text"]
               and c[1].get("reply_markup") == {"inline_keyboard": []}, since) is not None)
since = mark()
press(buttons(q)["Decline"], q[2])
check("pressing again: no longer open",
      wait_for(lambda c: c[0] == "answerCallbackQuery" and "no longer open" in c[1].get("text", ""), since)
      is not None)

since = mark()
th = ask_async("decline", "write_file", {"path": "/tmp/x.txt", "content": "hello there"})
q = wait_for(is_question, since)
check("a write shows the file and its start", q is not None and "/tmp/x.txt" in q[1]["text"]
      and "hello there" in q[1]["text"])
press(buttons(q)["Decline"], q[2])
th.join(10)
check("Decline is a no, and says the person declined",
      res.get("decline") == (False, channel.WHY_NO), res.get("decline"))

since = mark()
th = ask_async("text", "bash", {"command": "uptime"}, chat=OWNER, reply_to=4242)
q = wait_for(is_question, since)
check("a task's question replies to the task's message",
      q is not None and q[1].get("reply_parameters", {}).get("message_id") == 4242)
say_to_bot("Yes!")
th.join(10)
check("a written yes answers the one open question", res.get("text") == (True, ""), res.get("text"))
since = mark()
say_to_bot("no")
check("a written no with nothing open says so", wait_for(is_send("Nothing is waiting"), since) is not None)

since = mark()
th1 = ask_async("two1", "bash", {"command": "a"})
th2 = ask_async("two2", "bash", {"command": "b"})
end = time.monotonic() + 10
qs = []
while len(qs) < 2 and time.monotonic() < end:
    time.sleep(0.05)
    with TG.cond:
        qs = [c for c in TG.calls[since:] if is_question(c)]
since2 = mark()
say_to_bot("yes")
check("two open questions and a bare yes: asked which",
      wait_for(is_send("2 questions are waiting"), since2) is not None
      and "two1" not in res and "two2" not in res)
qb = next(c for c in qs if "\n\nb\n" in c[1]["text"] or c[1]["text"].split("\n\n")[1] == "b")
say_to_bot("no", reply_to=qb[2])
th2.join(10)
check("a no in reply to one of them answers that one",
      res.get("two2") == (False, channel.WHY_NO) and "two1" not in res, res)
qa = next(c for c in qs if c is not qb)
press(buttons(qa)["Allow"], qa[2])
th1.join(10)
check("…and the other is still open until answered", res.get("two1") == (True, ""))

since = mark()
r = channel._request({"op": "ask", "job": "j", "label": "job j", "tool": "bash",
                      "args": {"command": "x"}, "wait": 1}, timeout=15)
check("no answer in time is a no", r == {"ok": False, "answer": "timeout"}, r)
check("…and the question says so",
      wait_for(lambda c: c[0] == "editMessageText" and "No answer in time" in c[1]["text"], since)
      is not None)
since = mark()
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(str(channel.sock_path()))
s.sendall(json.dumps({"op": "ask", "job": "j", "label": "job j", "tool": "bash",
                      "args": {"command": "y"}, "wait": 60}).encode() + b"\n")
wait_for(is_question, since)
s.close()
check("a job that goes away: its question says so, and closes",
      wait_for(lambda c: c[0] == "editMessageText" and "ended before an answer" in c[1]["text"], since)
      is not None)

# ─────────────────────────────────────────────────────────────────────────────
print("6. commands")

for cmd, want in (("/help", "Allow and Decline"), ("/status", "Nothing is running"),
                  ("/jobs", "No runs yet"), ("/routines", "No routines"),
                  ("/crew", "@scout — finds things"), ("/frobnicate", "I don't know /frobnicate"),
                  ("/job", "Which one"), ("/run", "Which routine"),
                  ("/status@test_vibe_bot", "Spent:")):
    since = mark()
    say_to_bot(cmd)
    got = wait_for(is_send(want), since)
    check(f"{cmd} answers", got is not None, [c[1].get("text") for c in TG.calls[since:]])
since = mark()
say_to_bot("/status@someone_else_bot")
check("a command addressed to another bot is a task, not this bot's command",
      wait_for(lambda c: c[0] == "sendChatAction", since) is not None)
end = time.monotonic() + 5
while not d.started and time.monotonic() < end:
    time.sleep(0.05)
for j in list(d.started):
    channel.spool_take(j)
d.started.clear()
d.convo.clear()

routines.save({"name": "morning", "schedule": "daily", "task": "say good morning"})
(SCRATCH / "systemctl.log").write_text("")
since = mark()
say_to_bot("/run morning")
got = wait_for(is_send("Started morning"), since)
check("/run NAME starts the routine's unit", got is not None
      and "start --no-block vibe-routine@morning.service" in (SCRATCH / "systemctl.log").read_text())
since = mark()
say_to_bot("/run nope")
check("/run an unknown routine says so", wait_for(is_send("nope"), since) is not None)
since = mark()
say_to_bot("/routines")
got = wait_for(is_send("morning"), since)
check("/routines lists it, monospaced", got is not None and got[1].get("entities"))

d2 = channeld.Daemon(channel.transport(), spawn=fake_spawn)
try:
    d2.listen()
    check("a second listener is refused", False)
except channel.ChannelError as e:
    check("a second listener is refused, and the first keeps its socket",
          "already running" in str(e) and channel.ping() is not None)

# ─────────────────────────────────────────────────────────────────────────────
print("7. a task end to end")

d.spawn = channeld.spawn_job
os.environ["VIBE_BACKEND"] = "openrouter"
note = SCRATCH / "home" / "note.txt"
seen.clear()
reply["next"] = [answer("", call("write_file", {"path": str(note), "content": "hello"})),
                 answer("I wrote hello to note.txt.", cost=0.012)]
since = mark()
m1 = say_to_bot("write hello to my note")
q = wait_for(is_question, since, timeout=60)
check("the job's question reaches the phone, in reply to the task",
      q is not None and str(note) in q[1]["text"] and "This task wants to run write_file" in q[1]["text"]
      and q[1].get("reply_parameters", {}).get("message_id") == m1,
      q and q[1].get("text"))
check("…and nothing is written before the answer", not note.exists())
if q:
    press(buttons(q)["Allow"], q[2])
got = wait_for(is_send("I wrote hello"), since, timeout=60)
check("Allow: the file is written", note.exists() and note.read_text() == "hello")
check("the answer comes back as a reply to the task, with its cost and id",
      got is not None and got[1].get("reply_parameters", {}).get("message_id") == m1
      and "$0.01" in got[1]["text"] and "/job " in got[1]["text"], got and got[1].get("text"))
rows = [r for r in jobs.recent(20) if r["origin"] == "chat" and r["task"] == "write hello to my note"]
check("the ledger has it: from the chat, done, its write approved",
      len(rows) == 1 and rows[0]["status"] == "done"
      and any(e["kind"] == "approved" for e in jobs.events(rows[0]["id"])), rows and dict(rows[0]))

seen.clear()
reply["next"] = [answer("", call("bash", {"command": f"rm {note}"})),
                 answer("I left the note where it is.")]
since = mark()
m2 = say_to_bot("now delete it")
q = wait_for(is_question, since, timeout=60)
check("the next task's command is asked", q is not None and f"rm {note}" in q[1]["text"])
say_to_bot("no")
got = wait_for(is_send("left the note"), since, timeout=60)
check("a written no: the command does not run", note.exists())
check("…the answer says what was not allowed, in words",
      got is not None and f"Not allowed:\n• Run a command: rm {note}" in got[1]["text"],
      got and got[1].get("text"))
msgs = seen[0]["messages"] if seen else []
check("…and the conversation came with it: the first task and its answer",
      any(m.get("role") == "user" and m.get("content") == "write hello to my note" for m in msgs)
      and any(m.get("role") == "assistant" and "I wrote hello" in (m.get("content") or "")
              for m in msgs), [m.get("role") for m in msgs])
tool_msgs = [m for m in (seen[1]["messages"] if len(seen) > 1 else []) if m.get("role") == "tool"
             or "[skipped:" in str(m.get("content"))]
check("the model is told the person declined",
      any(channel.WHY_NO in str(m.get("content")) for m in tool_msgs), tool_msgs)

# ─────────────────────────────────────────────────────────────────────────────
print("8. /stop")

seen.clear()
reply["next"] = [("sleep", 20)]
since = mark()
m3 = say_to_bot("think about it for a long time")
end = time.monotonic() + 60
while not seen and time.monotonic() < end:
    time.sleep(0.1)
say_to_bot("/stop")
got = wait_for(is_send("Stopping"), since, timeout=20)
check("/stop names what it stops", got is not None and "think about it" in got[1]["text"],
      got and got[1].get("text"))
got = wait_for(is_send("Stopped:"), since, timeout=30)
check("the task's reply says it was stopped, in reply to it",
      got is not None and "a person stopped it" in got[1]["text"]
      and got[1].get("reply_parameters", {}).get("message_id") == m3, got and got[1].get("text"))
rows = [r for r in jobs.recent(20) if r["task"] == "think about it for a long time"]
check("…and the ledger says stopped, not running",
      len(rows) == 1 and rows[0]["status"] == "stopped" and rows[0]["error"] == "a person stopped it",
      rows and dict(rows[0]))
since = mark()
say_to_bot("/stop")
check("/stop with nothing running says so", wait_for(is_send("Nothing is running"), since) is not None)

# ─────────────────────────────────────────────────────────────────────────────
print("9. routines and the chat app")

os.environ["VIBE_BACKEND"] = "synapd"
reply["next"] = [answer("Good morning.")]
since = mark()
rc = runner.run("say good morning", routine="morning", provider="openrouter", notify=False,
                out=io.StringIO())
got = wait_for(is_send("Routine morning — done"), since)
check("a routine's result goes to the owner", rc == 0 and got is not None
      and "Good morning." in got[1]["text"] and got[1]["chat_id"] == OWNER, got and got[1].get("text"))
with contextlib.redirect_stdout(io.StringIO()):
    channel_cli.verb_channel(["set", "--reports", "failures"])
reply["next"] = [answer("Fine.")]
since = mark()
runner.run("say good morning", routine="morning", provider="openrouter", notify=False,
           out=io.StringIO())
check("--reports failures: a routine that went fine sends nothing",
      not [c for c in sent_after(since, 1) if "Routine" in (c[1].get("text") or "")])
since = mark()
rc = runner.run("say good morning", routine="morning", agent="ghost", notify=False,
                out=io.StringIO())
got = wait_for(is_send("Routine morning — failed"), since)
check("…and one that failed is sent, with why", rc == 1 and got is not None
      and "ghost" in got[1]["text"], got and got[1].get("text"))
with contextlib.redirect_stdout(io.StringIO()):
    channel_cli.verb_channel(["set", "--reports", "none"])
since = mark()
runner.run("x", routine="morning", agent="ghost", notify=False, out=io.StringIO())
check("--reports none: nothing", not [c for c in sent_after(since, 1)
                                      if "Routine" in (c[1].get("text") or "")])
with contextlib.redirect_stdout(io.StringIO()):
    channel_cli.verb_channel(["set", "--reports", "all"])

# The listener goes away; the chat app is still paired.
d.done.set()
dthread.join(10)
check("the listener stops, and takes its socket with it",
      not dthread.is_alive() and not channel.sock_path().exists())
seen.clear()
reply["next"] = [answer("", call("bash", {"command": "uptime"})), answer("Could not ask.")]
out = io.StringIO()
runner.run("check uptime", routine="morning", provider="openrouter", notify=False, out=out)
tools_said = [m for m in (seen[1]["messages"] if len(seen) > 1 else []) if m.get("role") == "tool"]
check("paired but no listener: the gated tool is declined, and the model told why",
      any("the chat app is not running" in str(m.get("content")) for m in tools_said), tools_said)

# ─────────────────────────────────────────────────────────────────────────────
print("10. the CLI and the window")


def vibe(*args, stdin=None):
    env = dict(os.environ, VIBE_BACKEND="synapd")
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], input=stdin,
                       capture_output=True, text=True, env=env, timeout=120)
    return r.returncode, r.stdout, r.stderr


rc, out, err = vibe("channel")
check("`vibe channel` shows the bot, the owner, a listener that is down",
      rc == 0 and "@test_vibe_bot" in out and f"({OWNER})" in out and "not running" in out, out + err)
rc, out, err = vibe("channel", "rm")
check("`vibe channel rm` forgets the token and the owners, and disables the listener",
      rc == 0 and not channel.config_path().exists() and secrets.get("telegram") == ""
      and "disable --now vibe-channel.service" in (SCRATCH / "systemctl.log").read_text(), out + err)
rc, out, err = vibe("channel")
check("then: no chat app, and how to add one", rc == 0 and "vibe channel add telegram" in out, out)
rc, out, err = vibe("channel", "add", "telegram", "-", stdin="not-a-token\n")
check("a malformed token is refused before Telegram is asked", rc == 2 and "does not look like" in out, out)
rc, out, err = vibe("channel", "add", "telegram", "-", stdin="999999:" + "B" * 35 + "\n")
check("a token Telegram refuses is not stored", rc == 1 and "did not accept" in out
      and secrets.get("telegram") == "", out)
(SCRATCH / "systemctl.log").write_text("")
rc, out, err = vibe("channel", "add", "telegram", "-", stdin=GOOD + "\n")
key_file = cfg.key_path("telegram")
check("`vibe channel add telegram -` checks it, stores it 0600, names the bot",
      rc == 0 and "connected @test_vibe_bot" in out and key_file.exists()
      and (key_file.stat().st_mode & 0o777) == 0o600 and GOOD not in out, out + err)
check("…enables and starts the listener",
      "enable vibe-channel.service" in (SCRATCH / "systemctl.log").read_text()
      and "restart vibe-channel.service" in (SCRATCH / "systemctl.log").read_text())
check("…and prints a pairing code and the link that sends it",
      "/pair " in out and "https://t.me/test_vibe_bot?start=" in out and channel.pairing_left() > 500, out)
rc, out, err = vibe("channel", "pair")
check("`vibe channel pair` makes a new code, and says the listener is down",
      rc == 0 and "/pair " in out and "not running" in out, out)
rc, out, err = vibe("channel", "set", "--wait", "5", "--reports", "failures")
check("`vibe channel set` changes the wait and the reports",
      rc == 0 and channel.wait_minutes() == 5 and channel.reports() == "failures", out)
rc, out, err = vibe("channel", "set", "--wait", "0")
check("…and refuses a wait out of range", rc == 2 and "1 to 120" in out, out)
rc, out, err = vibe("channel", "set", "--reports", "sometimes")
check("…and reports that are not one of the three", rc == 2 and "all, failures, none" in out, out)
rc, out, err = vibe("channel", "test")
check("`vibe channel test` with nobody paired says so", rc == 1 and "nobody is paired" in out, out)
channel.try_code(channel.new_code(), OWNER, OWNER, "@owner")
since = mark()
rc, out, err = vibe("channel", "test")
check("`vibe channel test` sends to the owner", rc == 0 and out.strip() == "sent"
      and wait_for(is_send("this desktop can reach you", OWNER), since) is not None, out + err)
rc, out, err = vibe("channel", "unpair")
check("`vibe channel unpair` forgets the owners", rc == 0 and not channel.owners(), out)
rc, out, err = vibe("channel", "job", "nonexistent")
check("`vibe channel job` with no task waiting fails quietly", rc == 1)

wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))


def slash(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._slash(text)
    return [ln.split("\t") for ln in wire_out.getvalue().splitlines()]


recs = slash(f"/channel add telegram {GOOD}")
xs = "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)
check("the window's /channel add takes the token and connects",
      "connected @test_vibe_bot" in xs and "/pair " in xs, xs)
check("…and the token appears in no record the window gets",
      GOOD not in wire_out.getvalue() and GOOD.split(":")[1] not in wire_out.getvalue()
      and any(r[0] == "U" and "••••••" in serve.dec(r[1]) for r in recs if len(r) > 1),
      wire_out.getvalue()[:300])
recs = slash("/channel serve")
xs = "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)
check("the window refuses /channel serve and /channel job", "not in the window" in xs, xs)
recs = slash("/channel add telegram")
xs = "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)
check("/channel add telegram with no token says where to get one",
      "@BotFather" in xs and "/channel add telegram <token>" in xs, xs)

channel.try_code(channel.new_code(), OWNER, OWNER, "@owner")
secrets.put("telegram", "999999:" + "C" * 35)
rc = channeld.serve()
check("the listener with a token Telegram refuses exits 1, leaving no socket",
      rc == 1 and not channel.sock_path().exists())

# ─────────────────────────────────────────────────────────────────────────────
print("11. jobs.db from vibe 44")

old_db = SCRATCH / "jobs44.db"
con = sqlite3.connect(old_db)
con.executescript("""CREATE TABLE jobs (id TEXT PRIMARY KEY, routine TEXT, task TEXT NOT NULL,
    provider TEXT, model TEXT, mode TEXT, status TEXT NOT NULL,
    started DATETIME DEFAULT (datetime('now','localtime')), ended DATETIME,
    result TEXT, error TEXT, pid INTEGER, agent TEXT, parent TEXT);
    INSERT INTO jobs (id, task, status) VALUES ('old1', 'from before', 'done');""")
con.commit()
con.close()
os.environ["VIBE_JOBS_DB"] = str(old_db)
rows = jobs.recent(5)
check("a vibe 44 jobs.db gains `origin`, and its rows still read",
      len(rows) == 1 and rows[0]["task"] == "from before" and rows[0]["origin"] is None)

# ─────────────────────────────────────────────────────────────────────────────
print("12. an answer that arrives while its question is still being sent")


class Racing:
    """A transport whose person answers before send() has returned: a "yes"
    typed in the first chat while the question to the second is in flight."""
    name, title, prefix = "telegram", "Telegram", "/"

    def __init__(self, how):
        self.how, self.d, self.sent, self.edits = how, None, [], []

    def send(self, chat, text, buttons=None, reply_to=0, mono=False):
        self.sent.append(chat)
        if buttons and len(self.sent) == 1:
            if self.how == "text":
                self.d.handle({"type": "message", "private": True, "chat": chat,
                               "user": chat, "name": "p", "text": "yes"})
            else:
                self.d.handle({"type": "button", "user": chat, "name": "p", "query": "q",
                               "chat": chat, "data": buttons[0][1]})
        return 100 + len(self.sent)

    def edit(self, chat, mid, text, **kw):
        self.edits.append(text)

    def answer_button(self, *a, **kw):
        pass


for how in ("text", "button"):
    rt = Racing(how)
    rd = channeld.Daemon(rt, spawn=fake_spawn)
    rt.d = rd
    two = {"owners": [{"id": OWNER, "chat": OWNER, "name": "p"},
                      {"id": OWNER + 1, "chat": OWNER + 1, "name": "q"}]}
    real_load = channel.load
    channel.load = lambda: dict(real_load(), **two)
    try:
        got = rd.ask({"label": "race", "tool": "bash", "args": {"command": "true"}, "wait": 5})
    finally:
        channel.load = real_load
    check(f"a {how} answer in the gap is taken, not told nothing is waiting",
          got == {"ok": True, "answer": "yes"}, got)
    check(f"…the second chat is not asked a question already answered",
          rt.sent == [OWNER], rt.sent)

tg.shutdown()
llm.shutdown()
print(f"\n  {npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
