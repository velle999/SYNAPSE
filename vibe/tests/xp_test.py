"""XP and the station — vibe/xp.py and vibe/station.py, no network, no model.

  1. Levels: 25·L·(L−1); the trust bonus grows by 5 a nailed-it in a row and
     stops at 50; a miss gives nothing, takes nothing, and ends the run.
  2. Who did the work: from the ledger — the job's agent when it ran a tool or
     handed work on, every step under it that finished; a workflow run has no
     agent; a planner is the assistant; a hand-off is not part of it.
  3. Rating: what it gives, rating again, level-ups, the person's own level.
  4. The gate's questions are in the ledger while they wait.
  5. The station: who is working, on what, waiting on whom; nothing that the
     ledger does not prove; read-only, a missing ledger is an empty picture.
  6. The CLI: vibe rate, vibe xp, vibe station, levels in vibe crew.
  7. The window: a turn that ran a tool is offered for rating, a turn of talk
     is not; rate and /rate; /flow run's steps.
  8. The REPL's /rate.
  9. The chat app: buttons under an answer that did work, the button and
     /rate and /xp.
 10. jobs.db from vibe 49 gains `ratings`.

Usage: xp_test.py            (from the vibe source tree)
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-xp-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["HOME"] = str(SCRATCH / "home")
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_BACKEND"] = "openrouter"
(SCRATCH / "home").mkdir()
(SCRATCH / "run").mkdir(mode=0o700)
BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send", "systemd-analyze"):
    f = BIN / tool
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n")
    f.chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg                # noqa: E402
from vibe import (channel, channeld, chibi_bridge, crew, flows, jobs, modes,  # noqa: E402
                  runner, secrets, serve, spend, station, xp)
from vibe.llm import VibeModel           # noqa: E402

secrets.keyring_get = lambda provider: ""
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None
runner.game_running = lambda: False

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:400]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


# ── a fake OpenRouter that knows who is asking ──────────────────────────────
seen = []
script = {}
lock = threading.Lock()


def who_of(body):
    sysmsg = next((m.get("content") or "" for m in body["messages"] if m.get("role") == "system"), "")
    m = re.search(r"you work as ([\w-]+),", sysmsg)
    return m.group(1) if m else "overseer"


def answer(text="", calls_=None):
    msg = {"role": "assistant", "content": text}
    if calls_:
        msg["tool_calls"] = calls_
    return {"model": "routed/model", "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 5}}


def call(name, args, cid="c1"):
    return [{"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        who = who_of(body)
        with lock:
            seen.append((who, body))
            nxt = script.get(who, []).pop(0) if script.get(who) else None
        if nxt is None:
            nxt = f"{who} has answered the question in full."
        out = json.dumps(nxt if isinstance(nxt, dict) else answer(nxt)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{httpd.server_port}/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
cfg.BACKEND = "openrouter"

for name in ("researcher", "writer", "coder"):
    crew.save({"name": name, **crew.PRESETS[name], "provider": "openrouter"})


def ledger(job, *, status="done", agent="", flow="", pid=None, tool=False, ended=True,
           parent=""):
    """A row as a run leaves it."""
    jobs.create(job, f"task {job}", agent=agent, flow=flow, parent=parent)
    if pid is not None:
        with jobs._db() as con:
            con.execute("UPDATE jobs SET pid = ? WHERE id = ?", (pid, job))
    if tool:
        jobs.event(job, "tool", "read_file {\"path\": \"x\"}")
    if ended:
        jobs.finish(job, status, result="ok")


def dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def reset_ratings():
    with jobs._db() as con:
        con.execute("DELETE FROM ratings")


# ─────────────────────────────────────────────────────────────────────────────
print("1. levels")
check("level L starts at 25·L·(L−1): 2=50, 3=150, 4=300, 5=500, 10=2250",
      [xp.need(n) for n in (1, 2, 3, 4, 5, 10)] == [0, 50, 150, 300, 500, 2250])
check("level_of at and either side of each step",
      [xp.level_of(v) for v in (0, 49, 50, 149, 150, 299, 300, 2249, 2250)]
      == [1, 1, 2, 2, 3, 3, 4, 9, 10])
R = lambda v, a="ann": {"verdict": v, "agents": a}           # noqa: E731
t = xp.tally([R("up")])
check("one nailed-it: 25 XP", t["ann"]["xp"] == 25 and t["ann"]["level"] == 1)
t = xp.tally([R("up")] * 4)
check("in a row: 25, 30, 35, 40", t["ann"]["xp"] == 130 and t["ann"]["streak"] == 4)
t = xp.tally([R("up")] * 14)
check("the bonus stops at +50: the 12th on are 75 each",
      t["ann"]["xp"] == sum(25 + min(50, 5 * i) for i in range(14)))
t = xp.tally([R("up"), R("up"), R("down"), R("up")])
check("a miss gives nothing, takes nothing, and ends the run of nailed-its",
      t["ann"]["xp"] == 25 + 30 + 25 and t["ann"]["down"] == 1 and t["ann"]["streak"] == 1)
t = xp.tally([R("up", "ann bob"), R("up", "bob")])
check("each agent a verdict credits gets it, and its own streak",
      t["ann"]["xp"] == 25 and t["bob"]["xp"] == 55)
check("yours is everyone's added up", xp.total(t)["xp"] == 80 and xp.total(t)["level"] == 2)

# ─────────────────────────────────────────────────────────────────────────────
print("2. who did the work")
ledger("j-tool", tool=True)
check("a run that ran a tool: the assistant", xp.participants("j-tool") == ["assistant"])
ledger("j-talk")
check("a run that only talked: nobody", xp.participants("j-talk") == [])
ledger("j-mem", agent="researcher", tool=True)
check("a crew member's run: the member", xp.participants("j-mem") == ["researcher"])
ledger("j-crew")
ledger("j-crew.1", agent="researcher")
ledger("j-crew.2", agent="coder", status="failed")
ledger("j-crew.3", agent="writer")
check("a run that handed work on: it, and each member that finished, in order",
      xp.participants("j-crew") == ["assistant", "researcher", "writer"],
      xp.participants("j-crew"))
ledger("j-flow", flow="line")
ledger("j-flow.1", agent="planner")
ledger("j-flow.2", agent="writer")
ledger("j-flow.2.1", agent="coder")
check("a workflow run: its steps, nested ones too; the planner is the assistant",
      xp.participants("j-flow") == ["assistant", "writer", "coder"], xp.participants("j-flow"))
ledger("j-hand", flow="other", parent="j-flow", tool=True)
check("a hand-off is a run of its own, not part of the one before",
      "j-hand" not in [r["id"] for r in jobs.under("j-flow")])
ledger("j-stop", status="stopped", tool=True)
check("a run stopped before it finished credits nobody of its own",
      xp.participants("j-stop") == [])
ledger("j-run", pid=os.getpid(), ended=False, tool=True)
try:
    xp.participants("j-run")
    check("a run still going cannot be rated", False)
except xp.XPError as e:
    check("a run still going cannot be rated", "not finished" in str(e), e)
jobs.finish("j-run", "done", result="ok")
ledger("turn1.1", agent="coder")
check("a chat turn has no row: the window says whether the assistant worked",
      xp.participants("turn1") == ["coder"]
      and xp.participants("turn1", assistant=True) == ["assistant", "coder"])

# ─────────────────────────────────────────────────────────────────────────────
print("3. rating")
r = xp.rate("j-crew", "up")
check("nailed it: every agent credited, 25 each",
      r["gains"] == {"assistant": 25, "researcher": 25, "writer": 25} and not r["again"], r)
check("…and kept, with the agents it credited",
      xp.rated("j-crew") == "up" and xp.ratings()[-1]["agents"] == "assistant researcher writer")
check("say: who got what, and a level the person reached",
      xp.say(r) == "Nailed it — assistant +25 XP, researcher +25 XP, writer +25 XP. "
      "you reached level 2.", xp.say(r))
r = xp.rate("j-crew", "up")
check("the same verdict again changes nothing", r["same"] and xp.of("writer")["xp"] == 25
      and xp.say(r) == "Already rated nailed it.")
r = xp.rate("j-crew", "down")
check("rated again as missed: the nailed-it is taken back",
      r["again"] and xp.of("writer")["xp"] == 0 and "taken back" in xp.say(r), xp.say(r))
r = xp.rate("j-mem", "missed")
check("missed: noted, no XP, nothing taken away",
      r["gains"] == {"researcher": 0} and xp.say(r).startswith("Missed — noted. No XP, and nothing"))
try:
    xp.rate("j-talk", "up")
    check("a run that did no work cannot be rated, and says why", False)
except xp.XPError as e:
    check("a run that did no work cannot be rated, and says why", "did no work" in str(e), e)
for bad, why in (("j-crew", "sideways"), ("j-crew.1", "up")):
    try:
        xp.rate(bad, why)
        check(f"refused: {bad} {why}", False)
    except xp.XPError as e:
        check(f"refused: {bad} {why}", True)
reset_ratings()
for i in range(2):
    ledger(f"lv{i}", agent="coder", tool=True)
r1 = xp.rate("lv0", "up")
r2 = xp.rate("lv1", "up")
check("a level reached is said", r2["levels"]["coder"] == (1, 2)
      and "coder reached level 2" in xp.say(r2) and "you reached level 2" in xp.say(r2), xp.say(r2))
check("the job as `vibe jobs` prints it is enough", xp.resolve(jobs.short("lv0")[:8]) == "lv0")
reset_ratings()

# ─────────────────────────────────────────────────────────────────────────────
print("4. the gate's questions are in the ledger")
note = SCRATCH / "home" / "n.txt"
script["overseer"] = [answer("", call("write_file", {"path": str(note), "content": "x"})),
                      "Wrote the note to the file as asked."]
buf = io.StringIO()
asked = []


def confirm(n, a):
    asked.append(station.snapshot()["working"])
    return True


rc = runner.run("write the note", out=buf, notify=False, confirm=confirm)
job = jobs.recent(1)[0]["id"]
ev = [(e["kind"], e["detail"]) for e in jobs.events(job)]
check("ask before, answered after", ("ask", "write_file") in ev and ("answered", "yes") in ev
      and ev.index(("ask", "write_file")) < ev.index(("answered", "yes")), ev)
w = next((x for x in (asked[0] if asked else []) if x["job"] == job), {})
check("while it waits the station shows the assistant waiting, on that tool",
      w.get("asking") is True and w.get("tool") == "write_file" and w.get("agent") == "assistant", w)
check("…and once answered it is not waiting", not any(x["asking"] for x in station.snapshot()["working"]))
check("the run is rateable: it ran a tool", xp.participants(job) == ["assistant"])

# ─────────────────────────────────────────────────────────────────────────────
print("5. the station")
ledger("s-main", pid=os.getpid(), ended=False, agent="researcher", tool=True)
ledger("s-dead", pid=dead_pid(), ended=False, agent="coder", tool=True)
ledger("s-flow", pid=os.getpid(), ended=False, flow="line")
ledger("s-flow.1", pid=os.getpid(), ended=False, agent="writer")
jobs.event("s-flow.1", "tool", "glob {}")
jobs.event("s-flow.1", "ask", "bash")
ledger("t9.1", pid=os.getpid(), ended=False, agent="coder")
s = station.snapshot()
who = {(w["agent"], w["job"]) for w in s["working"]}
check("a running member, with its tool", any(w["agent"] == "researcher" and w["tool"] == "read_file"
                                            for w in s["working"]), s["working"])
check("a row whose process is gone is not shown", ("coder", "s-dead") not in who)
check("a workflow's run is not an agent; its step is, waiting on the person for bash",
      ("", "s-flow") not in who and ("assistant", "s-flow") not in who
      and any(w["job"] == "s-flow.1" and w["asking"] and w["tool"] == "bash" for w in s["working"]))
check("a chat turn shows through its dispatch: the assistant, and the member",
      ("assistant", "t9") in who and ("coder", "t9.1") in who, who)
check("a finished run is listed, with who worked on it and whether it can be rated",
      any(f["job"] == "j-crew" and f["agents"] == ["assistant", "researcher", "writer"]
          and f["rateable"] for f in s["finished"])
      and any(f["job"] == "j-talk" and not f["rateable"] for f in s["finished"]))
xp.rate("j-crew", "up")
s = station.snapshot()
check("levels and the last ratings come with it",
      s["agents"]["researcher"]["xp"] == 25 and s["you"]["xp"] == 75
      and s["ratings"][-1]["job"] == "j-crew" and s["ratings"][-1]["agents"][0] == "assistant")
for j in ("s-main", "s-flow", "s-flow.1", "t9.1"):
    jobs.finish(j, "done", result="ok")
check("when nothing runs, nobody is working", station.snapshot()["working"] == [])
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "nowhere" / "jobs.db")
s = station.snapshot()
check("no ledger yet: an empty picture, and no ledger made",
      s["working"] == [] and s["you"]["level"] == 1
      and not (SCRATCH / "nowhere").exists())
old = SCRATCH / "old49.db"
con = sqlite3.connect(old)
con.executescript("""CREATE TABLE jobs (id TEXT PRIMARY KEY, routine TEXT, task TEXT NOT NULL,
    provider TEXT, model TEXT, mode TEXT, status TEXT NOT NULL,
    started DATETIME DEFAULT (datetime('now','localtime')), ended DATETIME,
    result TEXT, error TEXT, pid INTEGER, agent TEXT, parent TEXT, origin TEXT);
    CREATE TABLE job_events (id INTEGER PRIMARY KEY AUTOINCREMENT, job TEXT NOT NULL,
    at DATETIME DEFAULT (datetime('now','localtime')), kind TEXT NOT NULL, detail TEXT);""")
con.execute("INSERT INTO jobs (id, task, status, pid, agent) VALUES ('o1', 'x', 'running', ?, 'coder')",
            (os.getpid(),))
con.commit()
con.close()
os.environ["VIBE_JOBS_DB"] = str(old)
s = station.snapshot()
cols = [r[1] for r in sqlite3.connect(old).execute("PRAGMA table_info(jobs)")]
tables = [r[0] for r in sqlite3.connect(old).execute("SELECT name FROM sqlite_master WHERE type='table'")]
check("an older ledger is read as it is, and never changed by reading it",
      [w["agent"] for w in s["working"]] == ["coder"] and "flow" not in cols
      and "ratings" not in tables, (s["working"], cols, tables))
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")

# ─────────────────────────────────────────────────────────────────────────────
print("6. the CLI")
env = dict(os.environ, PYTHONPATH=str(ROOT))


def cli(*args):
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], capture_output=True,
                       text=True, env=env, timeout=120, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


reset_ratings()
ledger("c-last", agent="coder", tool=True)
rc, out = cli("rate")
check("vibe rate: the last job to rate, who worked on it, and how",
      rc == 0 and jobs.short("c-last") in out and "worked on by coder" in out
      and "vibe rate up" in out, out)
rc, out = cli("rate", "up")
check("vibe rate up: the last one", rc == 0 and "coder +25 XP" in out and xp.rated("c-last") == "up", out)
rc, out = cli("rate", "down", "j-mem")
check("vibe rate down JOB", rc == 0 and "Missed" in out and xp.rated("j-mem") == "down", out)
rc, out = cli("rate", "up", "j-crew.1")
check("a step is not rated on its own", rc == 1 and "a whole job is rated" in out, out)
rc, out = cli("xp")
check("vibe xp: you, the assistant and the crew, with levels",
      rc == 0 and out.splitlines()[0].split()[0] == "you" and "coder" in out
      and "level 1" in out and "1 ▲ 0 ▼" in out, out)
rc, out = cli("xp", "show", "coder")
check("vibe xp show: its rated jobs", rc == 0 and "▲ nailed it" in out and "the next is worth 30 XP" in out, out)
rc, out = cli("crew")
check("vibe crew: each member's level", rc == 0 and re.search(r"coder\s+lv 1", out), out)
rc, out = cli("crew", "show", "coder")
check("vibe crew show: level and XP", rc == 0 and "level     1 · 25 XP, 25 to level 2" in out, out)
ledger("c-live", pid=os.getpid(), ended=False, agent="writer", tool=True)
rc, out = cli("station")
check("vibe station: who is working", rc == 0 and "writer" in out and "read_file" in out, out)
rc, out = cli("station", "--json")
line = next((ln for ln in out.splitlines() if ln.startswith("{")), "{}")
check("vibe station --json: the snapshot chibi reads",
      rc == 0 and json.loads(line).get("working", [{}])[0].get("agent") == "writer", out)
jobs.finish("c-live", "done", result="ok")

# ─────────────────────────────────────────────────────────────────────────────
print("7. the window")
wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
eng.mode = modes.AGENT


def turn(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._run_turn(text)
    return [ln.split("\t") for ln in wire_out.getvalue().splitlines()]


def recs_of(recs, tag):
    return [[serve.dec(f) for f in r[1:]] for r in recs if r[0] == tag]


script["overseer"] = [answer("", call("list_dir", {"path": str(SCRATCH)})),
                      "There are several files in the scratch folder."]
recs = turn("what is in the scratch folder?")
rr = recs_of(recs, "R")
check("a turn that ran a tool is offered for rating, before its end",
      rr and rr[0][1] == "assistant" and [r[0] for r in recs].index("R")
      < [r[0] for r in recs].index("E"), recs)
tjob = rr[0][0] if rr else ""
script["overseer"] = ["Paris is the capital of France, as it has been for centuries."]
recs = turn("what is the capital of France?")
check("a turn of talk is not", recs_of(recs, "R") == [], recs)
wire_out.seek(0)
wire_out.truncate()
eng.command(f"rate {tjob} up")
rr = recs_of([ln.split("\t") for ln in wire_out.getvalue().splitlines()], "R")
check("rate JOB up: kept, and said", len(rr) == 1 and rr[0][0] == ""
      and rr[0][1].startswith("Nailed it — assistant +25 XP.") and xp.rated(tjob) == "up", rr)
recs = turn("/rate down")
xs = [x for x in recs_of(recs, "X")]
check("/rate down rates the last turn here", xp.rated(tjob) == "down"
      and any("Missed" in x[-1] for x in xs), xs)
recs = turn("/xp")
check("/xp in the window", any("assistant" in x[-1] and "level" in x[-1] for x in recs_of(recs, "X")))
flows.save({"name": "pair", "steps": "researcher > writer"})
recs = turn("/flow run pair look into it")
rr = recs_of(recs, "R")
check("/flow run: its steps are offered for rating", rr and rr[0][1] == "researcher writer", recs)

# ─────────────────────────────────────────────────────────────────────────────
print("8. the REPL")
sys.argv = ["vibe"]
import main as vibe_main                 # noqa: E402

m = VibeModel()
m.mode = m.active_mode = modes.AGENT
script["overseer"] = [answer("", call("list_dir", {"path": str(SCRATCH)})), "Listed the folder for you."]
target = {}
with contextlib.redirect_stdout(io.StringIO()):
    list(m.chat("list it"))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    vibe_main.console.file = out
    vibe_main._offer_rating(m, target)
check("after a turn that did work: the line, and the turn remembered",
      target.get("job") == m.job and target.get("agents") == ["assistant"]
      and "/rate up" in out.getvalue(), (target, out.getvalue()))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    vibe_main._rate_here(["up"], target)
check("/rate up rates it", xp.rated(m.job) == "up" and "assistant +" in out.getvalue(), out.getvalue())
script["overseer"] = ["Just a chat answer here, nothing more to it."]
with contextlib.redirect_stdout(io.StringIO()):
    list(m.chat("hi"))
t2 = {}
with contextlib.redirect_stdout(io.StringIO()):
    vibe_main._offer_rating(m, t2)
check("…and a turn of talk is not offered", t2 == {})

# ─────────────────────────────────────────────────────────────────────────────
print("9. the chat app")
check("buttons under an answer that did work", channel.rate_buttons("c-last")
      == [("▲ Nailed it", "r+:c-last"), ("▼ Missed", "r-:c-last")])
check("none under one that did not", channel.rate_buttons("j-talk") is None)


class Stub:
    name, title, prefix = "telegram", "Telegram", "/"

    def __init__(self):
        self.sent, self.acks = [], []

    def send(self, chat, text, buttons=None, reply_to=0, mono=False):
        self.sent.append((text, buttons))
        return len(self.sent)

    def typing(self, chat):
        pass

    def answer_button(self, query, text, notice=True):
        self.acks.append(text)


OWNER = 5005
real_load = channel.load
channel.load = lambda: dict(real_load(), owners=[{"id": OWNER, "chat": OWNER, "name": "p"}],
                            app="telegram")
stub = Stub()
real_transport = channel.transport
channel.transport = lambda *a, **k: stub
why = channel.say("done", chat=OWNER, buttons=channel.rate_buttons("c-last"))
check("say() carries the buttons to the app", why == "" and stub.sent[-1][1][0][1] == "r+:c-last",
      (why, stub.sent))
d = channeld.Daemon(stub, spawn=lambda job: "")
reset_ratings()
d.on_button({"user": OWNER, "query": "q1", "data": "r+:c-last", "name": "p"})
check("▲ Nailed it: rated, and the toast says what it gave",
      xp.rated("c-last") == "up" and stub.acks[-1] == "Nailed it — coder +25 XP.", stub.acks)
d.on_button({"user": 999, "query": "q2", "data": "r-:c-last", "name": "x"})
check("a button from an account that is not paired changes nothing",
      xp.rated("c-last") == "up" and "owner" in stub.acks[-1])
d.on_button({"user": OWNER, "query": "q3", "data": "r+:j-talk", "name": "p"})
check("a job that did no work: told so", "did no work" in stub.acks[-1], stub.acks[-1])
ev = {"type": "message", "private": True, "chat": OWNER, "user": OWNER, "name": "p"}
d.on_message(dict(ev, text="/xp"))
check("/xp lists the levels", "You: level" in stub.sent[-1][0] and "coder: level 1 · 25 XP"
      in stub.sent[-1][0], stub.sent[-1][0])
ledger("c-next", agent="writer", tool=True)
d.on_message(dict(ev, text="/rate down"))
check("/rate down: the last job that did work", xp.rated("c-next") == "down"
      and "Missed" in stub.sent[-1][0], stub.sent[-1][0])
check("/rate and /xp are in the menu", {"rate", "xp"} <= {c[0] for c in channeld.COMMANDS})
channel.load, channel.transport = real_load, real_transport

# ─────────────────────────────────────────────────────────────────────────────
print("10. jobs.db from vibe 49")
os.environ["VIBE_JOBS_DB"] = str(old)
jobs.recent(1)
tables = [r[0] for r in sqlite3.connect(old).execute("SELECT name FROM sqlite_master WHERE type='table'")]
check("a vibe 49 ledger gains `ratings` the first time vibe writes to it",
      "ratings" in tables and xp.ratings() == [])

httpd.shutdown()
print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
