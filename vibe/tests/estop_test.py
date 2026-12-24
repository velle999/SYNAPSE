"""E-STOP (vibe/halt.py): stop every run, and start none until resumed.

  1. Which lines ask for one, and which end it (only while held).
  2. The hold: kept in a file that outlasts a reboot; an unreadable one is
     still a hold; what it says back.
  3. Which processes are stopped: a run's own process — never the window's
     engine, a REPL or this process.
  4. Held, nothing starts: a run, a routine turned on again, `vibe routine
     run`; `vibe jobs` says so; `vibe estop` / `vibe resume` / status.
  5. A turn going stops at its next round; a run stopped by a signal while
     held records that E-STOP stopped it.
  6. A webhook is answered 503.
  7. The chat app: /estop, "stop everything", a task refused, /status, /run,
     "resume" — and "resume" when nothing is held is just a task.
  8. The window: /estop and the phrases, S halted, a line refused without a
     model, the engine noticing a hold made elsewhere.

Scratch everything, as channel_test.py does.
"""
import contextlib
import http.client
import http.server
import io
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-estop-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_BACKEND"] = "openrouter"
os.environ["VIBE_CHANNEL_SPAWN"] = "exec"
os.environ["PYTHONPATH"] = str(ROOT)
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "home").mkdir()
BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send", "systemd-run"):
    (BIN / tool).write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n")
    (BIN / tool).chmod(0o755)
(BIN / "secret-tool").write_text("#!/bin/sh\nexit 0\n")
(BIN / "secret-tool").chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"
sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen


class Quiet(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


seen, replies = [], []
ON_REQUEST = {"fn": None}


class FakeLLM(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(json.loads(self.rfile.read(n)))
        if ON_REQUEST["fn"]:
            ON_REQUEST["fn"]()
        nxt = replies.pop(0) if replies else {"role": "assistant", "content": "(no more)"}
        out = json.dumps({"model": "m", "choices": [{"message": nxt, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 5, "completion_tokens": 5}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


llm_srv = Quiet(("127.0.0.1", 0), FakeLLM)
threading.Thread(target=llm_srv.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{llm_srv.server_port}/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"

import vibe.config as cfg  # noqa: E402
cfg.BACKEND = "openrouter"
from vibe import (channel, channeld, chibi_bridge, halt, hookd, hooks, jobs,  # noqa: E402
                  llm, routine_cli, routines, runner, secrets, serve, tools)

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


def printed(fn, *a):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = fn(*a)
    return rc, out.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
print("1. the lines that ask")

for line in ("stop everything", "Stop everything.", "E-STOP!", "estop", "e stop", "/estop",
             "emergency stop", "stop it all", "stop all runs", "halt"):
    check(f"{line!r} is an E-STOP", halt.asked(line) == "estop", halt.asked(line))
for line in ("stop", "stop the timer", "what time is it", "stop everything you're doing and summarise",
             "resume", "my resume needs work"):
    check(f"{line!r} is not one" + (" (and nothing is held)" if "resume" in line else ""),
          halt.asked(line) == "", halt.asked(line))

# ─────────────────────────────────────────────────────────────────────────────
print("2. the hold")

check("not held to begin with", halt.held() is None and halt.why() == "" and halt.since() == "")
stopped = halt.hold("the terminal")
check("held: in a file that outlasts a reboot", halt.path().is_file()
      and str(halt.path()).startswith(str(SCRATCH / "data")))
check("…saying since when and from where",
      halt.since().startswith("since ") and halt.since().endswith("from the terminal"), halt.since())
check("…and why a run is not started", halt.why() == halt.WHY)
check("\"resume\" ends it now that it is held", halt.asked("resume") == "resume"
      and halt.asked("Resume.") == "resume")
halt.hold("somewhere else")
check("held again, the first hold's place is kept", halt.since().endswith("from the terminal"))
check("released", halt.release() and halt.held() is None and not halt.release())
halt.path().write_text("{not json")
check("a file that does not read is still a hold", halt.held() is not None)
halt.release()
s = halt.said_estop(["1a2b3c4d  routine morning: what is on"], "`vibe resume`")
check("what an E-STOP says: everything stopped, how to resume, what it stopped",
      s.startswith("E-STOP: everything is stopped") and "`vibe resume`" in s
      and "routine morning" in s, s)
check("…and when nothing ran on its own, that a turn stops at its next step",
      "next step" in halt.said_estop([], "/resume"))

# ─────────────────────────────────────────────────────────────────────────────
print("3. which processes are stopped")

SLEEP = "import time; time.sleep(60)"


def proc(*argv):
    return subprocess.Popen([sys.executable, "-c", SLEEP, *argv])


run_p = proc(str(ROOT / "main.py"), "run", "do a thing")
chat_p = proc("/usr/bin/vibe", "channel", "job", "abc")
hook_p = proc(str(ROOT / "main.py"), "hook", "job", "abc")
flow_p = proc("/usr/bin/vibe", "flow", "run", "review", "x")
serve_p = proc(str(ROOT / "main.py"), "serve")
repl_p = proc("/usr/bin/vibe")
other_p = proc("run", "something")      # "run", but not vibe's
time.sleep(0.3)
check("a run's own process is one to stop: vibe run, a chat job, a webhook's, a workflow run",
      all(halt.is_runner(p.pid) for p in (run_p, chat_p, hook_p, flow_p)))
check("⛔ never the window's engine, a REPL, or a process that is not vibe's",
      not any(halt.is_runner(p.pid) for p in (serve_p, repl_p, other_p)))
check("…nor a pid that is gone", not halt.is_runner(999999999))


def row(job, pid, **kw):
    jobs.create(job, kw.pop("task", "a task"), **kw)
    with jobs._db() as con:
        con.execute("UPDATE jobs SET pid = ? WHERE id = ?", (pid, job))


row("j-run", run_p.pid, task="tidy the downloads folder")
row("j-chat", chat_p.pid, origin="chat")
row("j-serve", serve_p.pid, task="the window's own")
row("j-self", os.getpid(), routine="here")
row("j-done", run_p.pid)
jobs.finish("j-done", "done", result="ok")
stopped = halt.hold("the test")
time.sleep(0.5)
check("an E-STOP stops each run going in a process of its own",
      run_p.poll() == -signal.SIGTERM and chat_p.poll() == -signal.SIGTERM, (run_p.poll(), chat_p.poll()))
check("…and says which", any("tidy the downloads folder" in s for s in stopped)
      and len(stopped) == 2, stopped)
check("⛔ the window's engine and this process are left alone", serve_p.poll() is None)
hook_p2 = proc(str(ROOT / "main.py"), "hook", "job", "later")
time.sleep(0.3)
row("j-later", hook_p2.pid, origin="hook:gh")
stopped = halt.hold("again")
time.sleep(0.5)
check("held already, an E-STOP still stops what started since",
      hook_p2.poll() == -signal.SIGTERM and any("webhook gh" in s for s in stopped), stopped)
for p in (hook_p, flow_p, serve_p, repl_p, other_p):
    p.kill()
halt.release()

# ─────────────────────────────────────────────────────────────────────────────
print("4. held, nothing starts")

halt.hold("the test")
seen.clear()
out = io.StringIO()
with contextlib.redirect_stderr(io.StringIO()):
    rc = runner.run("what is on my list?", job="held-run", out=out)
j = jobs.get("held-run")
check("a run is not started, and says why", rc == runner.EXIT_STOPPED and j["status"] == "skipped"
      and j["error"] == halt.WHY and "vibe resume" in out.getvalue(), (rc, dict(j)))
check("…without a word to the model", seen == [])
routines.save({"name": "morning", "schedule": "07:30", "task": "what is on my list today",
               "enabled": True})
r = routines.load("morning")
with contextlib.redirect_stderr(io.StringIO()):
    rc = runner.run(r["task"], routine="morning", job="held-routine", out=io.StringIO())
check("⛔ a routine turned on again is still held (it is checked where a run starts)",
      jobs.get("held-routine")["status"] == "skipped" and seen == [])
rc, said = printed(routine_cli.verb_routine, ["run", "morning"])
check("`vibe routine run` says it is not run", rc == runner.EXIT_STOPPED and "not run" in said, said)
rc, said = printed(routine_cli.verb_jobs, [])
check("`vibe jobs` says everything is stopped, first", said.startswith("E-STOP: everything is stopped"),
      said[:120])
rc, said = printed(halt.verb_estop, ["status"])
check("`vibe estop status` says so", rc == 0 and said.startswith("E-STOP: everything is stopped"), said)
rc, said = printed(halt.verb_resume, [])
check("`vibe resume` ends it", rc == 0 and said.startswith("Resumed") and halt.held() is None, said)
rc, said = printed(halt.verb_estop, ["status"])
check("…and status says runs start as usual", said.startswith("not stopped"), said)
rc, said = printed(halt.verb_estop, [])
check("`vibe estop` holds, and says how to resume", rc == 0 and halt.held() is not None
      and "`vibe resume`" in said, said)
halt.release()

# ─────────────────────────────────────────────────────────────────────────────
print("5. a turn going stops at its next round")

real_list = tools.TOOL_MAP["list_dir"]
tools.TOOL_MAP["list_dir"] = lambda args: (halt.hold("the phone"), "a.txt\nb.txt")[1]
replies[:] = [{"role": "assistant", "content": "", "tool_calls": [{
    "id": "c1", "type": "function", "function": {"name": "list_dir", "arguments": "{\"path\": \".\"}"}}]},
    {"role": "assistant", "content": "There are two files."}]
seen.clear()
with contextlib.redirect_stderr(io.StringIO()):
    vm = llm.VibeModel(verbose=False)
    vm.mode = "agent"
    said = "".join(x for x in vm.chat("what is in this folder?") if isinstance(x, str))
tools.TOOL_MAP["list_dir"] = real_list
check("the tool ran, then the turn stopped before asking the model again",
      len(seen) == 1 and "[stopped: E-STOP" in said and "two files" not in said, (len(seen), said[-200:]))
check("…and the turn's last word says so", vm.stop_reason == halt.WHY
      and vm._messages[-1]["content"].startswith("[stopped: E-STOP"))
halt.release()
replies.clear()

# A workflow: the first step's own work sets the hold (as the phone would
# mid-run); the second step is never started.
from vibe import crew, flows, modes, spend  # noqa: E402
crew.save({"name": "researcher", **crew.PRESETS["researcher"], "provider": "openrouter"})
crew.save({"name": "writer", **crew.PRESETS["writer"], "provider": "openrouter"})
flows.save({"name": "line", "steps": "researcher > writer"})
ON_REQUEST["fn"] = lambda: halt.hold("the phone")
replies[:] = [{"role": "assistant", "content": "Found three sources."},
              {"role": "assistant", "content": "A draft."}]
seen.clear()
with contextlib.redirect_stderr(io.StringIO()):
    om = llm.VibeModel(verbose=False)
    om.mode = om.active_mode = modes.AGENT
    fjob = spend.new_job()
    gen = flows.conduct(om, "line", "write up the sources", mode=modes.AGENT, job=fjob)
    try:
        while True:
            next(gen)
    except StopIteration as st:
        fout = st.value
ON_REQUEST["fn"] = None
stops = [e["detail"] for e in jobs.events(fjob) if e["kind"] == "stopped"]
check("a workflow stops before its next step, saying E-STOP stopped it",
      len(seen) == 1 and any("before writer" in x and "E-STOP" in x for x in stops), (len(seen), stops))
halt.release()
replies.clear()

# A run in this (main) thread, stopped by SIGTERM while held — as `vibe
# estop` stops a run's own process.
ON_REQUEST["fn"] = lambda: (halt.hold("the phone"), os.kill(os.getpid(), signal.SIGTERM))
replies[:] = [{"role": "assistant", "content": "never seen"}]
with contextlib.redirect_stderr(io.StringIO()):
    rc = runner.run("a long task", job="sig-run", out=io.StringIO())
ON_REQUEST["fn"] = None
j = jobs.get("sig-run")
check("a run stopped while held records that E-STOP stopped it",
      j["status"] == "stopped" and j["error"] == halt.STOPPED, dict(j))
toasts = (SCRATCH / "notify-send.log").read_text()
check("…and the toast says E-STOP stopped it, not its spending limit",
      "stopped by E-STOP" in toasts and "spending limit" not in toasts, toasts[-300:])
halt.release()

# ─────────────────────────────────────────────────────────────────────────────
print("6. a webhook")

hooks.save({"name": "gh", "task": "Summarise: {body}", "enabled": True})
tok = hooks.new_token("gh")
srv = hookd.Server(("127.0.0.1", 0))
threading.Thread(target=srv.serve_forever, daemon=True).start()


def post_hook():
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
    c.request("POST", "/hook/gh", body=b"hello", headers={"Authorization": f"Bearer {tok}"})
    r = c.getresponse()
    out = (r.status, r.read().decode())
    c.close()
    return out


halt.hold("the test")
st, body = post_hook()
check("held, a webhook is answered 503, saying why", st == 503 and "E-STOP" in body, (st, body))
halt.release()

# ─────────────────────────────────────────────────────────────────────────────
print("7. the chat app")

OWNER = 4242
secrets.put("telegram", "123:" + "A" * 35)
channel.save({"kind": "telegram", "bot": "test_vibe_bot",
              "owners": [{"id": OWNER, "chat": OWNER, "name": "o"}]})
spawned, said_back = [], []
d = channeld.Daemon(channel.transport(), spawn=lambda job: spawned.append(job) or "")
d.reply = lambda ev, text, mono=False: said_back.append(text)


def msg(text):
    d.handle({"type": "message", "user": OWNER, "chat": OWNER, "private": True, "name": "o",
              "text": text, "msg": len(said_back) + 1, "date": int(time.time())})
    return said_back[-1] if said_back else ""


check("the menu has /estop and /resume", {"estop", "resume"} <= {c[0] for c in channeld.COMMANDS})
got = msg("stop everything")
check("\"stop everything\" from the phone is an E-STOP, saying how to resume",
      halt.held() is not None and got.startswith("E-STOP") and "/resume" in got, got)
check("…from the chat app, by name", halt.since().endswith("from the chat app (o)"), halt.since())
got = msg("what is on my list today?")
check("held, a task is not started, and the answer says how to resume",
      not spawned and "not started" in got and "/resume" in got, got)
got = msg("/status")
check("/status says everything is stopped", "E-STOP: everything is stopped" in got, got)
got = msg("/run morning")
check("/run NAME is refused", "not started" in got, got)
got = msg("resume")
check("\"resume\" ends it", halt.held() is None and got.startswith("Resumed"), got)
msg("resume")
check("\"resume\" when nothing is held is a task like any other", len(spawned) == 1)
got = msg("/estop")
check("/estop holds too", halt.held() is not None and got.startswith("E-STOP"))
got = msg("/resume")
check("…and /resume ends it", halt.held() is None and got.startswith("Resumed"))

# ─────────────────────────────────────────────────────────────────────────────
print("8. the window")

wout = io.StringIO()
eng = serve.Server(serve.Wire(wout))


def recs(tag):
    return [[serve.dec(f) for f in ln.split("\t")[1:]]
            for ln in wout.getvalue().splitlines() if ln.split("\t")[0] == tag]


def ask(text):
    wout.truncate(0)
    wout.seek(0)
    eng.command("ask " + urllib.parse.quote(text))
    eng._turn.join(timeout=30)


eng.emit_state()
check("the window is told, at start, that nothing is held", ["halted", ""] in recs("S"))
ask("stop everything")
k = recs("K")
check("\"stop everything\" in the window is an E-STOP, saying Resume is above",
      halt.held() is not None and k and k[-1][0].startswith("E-STOP") and "Resume, above" in k[-1][0], k)
h = [r for r in recs("S") if r[0] == "halted"]
check("…and S halted says since when and from where",
      h and json.loads(h[-1][1])["since"].endswith("from the chat window"), h)
seen.clear()
ask("what time is it in Tokyo?")
a = recs("A")
check("held, a line reaches no model, and the answer says how to resume",
      not seen and a and "not started" in a[-1][0] and "Resume, above" in a[-1][0], (len(seen), a))
wout.truncate(0)
wout.seek(0)
eng.command("resume")
check("the Resume button's command ends it, and the window is told",
      halt.held() is None and recs("S")[-1] == ["halted", ""]
      and recs("K")[-1][0].startswith("Resumed"), (recs("S"), recs("K")))
ask("/estop")
check("/estop in the window holds", halt.held() is not None)
ask("/resume")
check("…and /resume ends it", halt.held() is None)

wout.truncate(0)
wout.seek(0)
watcher = threading.Thread(target=eng._watch_halt, daemon=True)
watcher.start()
halt.hold("the phone")
end = time.time() + 6
while time.time() < end and not any(r[0] == "halted" and r[1] for r in recs("S")):
    time.sleep(0.1)
check("an E-STOP from elsewhere reaches the open window within seconds",
      any(r[0] == "halted" and "from the phone" in r[1] for r in recs("S")), recs("S"))
halt.release()
end = time.time() + 6
while time.time() < end and recs("S")[-1] != ["halted", ""]:
    time.sleep(0.1)
check("…and so does the resume", recs("S")[-1] == ["halted", ""])
eng._stop.set()

import shutil  # noqa: E402
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
