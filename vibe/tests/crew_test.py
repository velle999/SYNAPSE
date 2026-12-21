"""The crew and `dispatch` — with no network, no model and no real systemd.

  1. The crew store: presets, a role is required, names and tools and
     providers are checked, `set` changes and an empty value clears, a broken
     file is never offered.
  2. What a turn is offered: no crew, no dispatch — the tools are exactly what
     they were; a crew adds dispatch to AGENT and PLAN, never ASK; a member
     gets its own narrowed list and no dispatch.
  3. A dispatch: the member runs on ITS provider and model, with its brief and
     none of the conversation, its tool records come up renamed, its answer is
     the tool result, the backend is untouched afterwards, and the ledger has
     the child job and its cost under the parent.
  4. The gate: a member's write asks the same person, naming the member; a no
     is logged and not written, a yes is written.
  5. A member cannot do more than its dispatcher: a coder from a PLAN turn
     gets no writing tools.
  6. Money: a member's budget stops the member and not the turn; the turn's
     limit, reached by its crew, stops both.
  7. Errors: no such member, no task, a member's own dispatch, a member that
     cannot start.
  8. A game: a local member is refused before anything runs; a cloud one
     goes ahead.
  9. A turn stopped while a member works leaves its job `stopped`, not running.
 10. `vibe run --agent` and a routine with an agent.
 11. The CLI, as separate processes; and the window's /crew.

Scratch everything, as routines_test.py does.

Usage: crew_test.py            (from the vibe source tree)
"""
import http.server
import io
import json
import os
import contextlib
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-crew-test-"))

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
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "home").mkdir()

BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send"):
    f = BIN / tool
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n")
    f.chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import (chibi_bridge, crew, crew_cli, jobs, modes, routine_cli, routines,  # noqa: E402
                  runner, secrets, serve, spend)
from vibe.llm import VibeModel          # noqa: E402

secrets.keyring_get = lambda provider: ""
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:300]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


# ── two fake OpenAI-shaped providers on one server ──────────────────────────
# OpenRouter under /or, Groq under /groq — every request is kept with its path,
# so a test can say which provider a model asked.
seen = []
reply = {"next": []}


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        body["_path"] = self.path
        seen.append(body)
        nxt = reply["next"].pop(0) if reply["next"] else answer("(no more replies)")
        out = json.dumps(nxt).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


httpd = http.server.HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_port}"
os.environ["VIBE_OPENROUTER_HOST"] = f"{BASE}/or/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
os.environ["VIBE_GROQ_HOST"] = f"{BASE}/groq/v1"
os.environ["GROQ_API_KEY"] = "gsk-test"
spend.set_price("groq", "member/model", 100, 100)   # 55 tokens = $0.0055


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


def tools_of(req):
    return [t["function"]["name"] for t in req.get("tools") or []]


def system_of(req):
    return next((m.get("content") or "" for m in req["messages"]
                 if m.get("role") == "system"), "")


def tool_results(req):
    return [m.get("content") or "" for m in req["messages"] if m.get("role") == "tool"]


def overseer(mode=modes.AGENT, confirm=None):
    cfg.BACKEND = "openrouter"
    m = VibeModel()
    m.mode = mode
    m.confirm_tool = confirm
    return m


def starts(pieces):
    return [p.split("\x00")[2] for p in pieces if p.startswith("\x00TOOL_START\x00")]


def text_of(pieces):
    return "".join(p for p in pieces if not p.startswith("\x00"))


# ─────────────────────────────────────────────────────────────────────────────
print("1. the crew store")
check("no crew to begin with", crew.members() == [])
m = crew.save({"name": "researcher", **crew.PRESETS["researcher"],
               "provider": "groq", "model": "member/model"})
check("a preset saves, with its provider resolved",
      m["provider"] == "groq" and m["mode"] == "plan" and "list_dir" in m["tools"], m)
check("…and reads back with its name", crew.load("researcher")["role"].startswith("looks things up"))
for bad, why in (({"name": "Bad/Name", "role": "x"}, "name"),
                 ({"name": "nobody-role"}, "role"),
                 ({"name": "x", "role": "r", "tools": ["rm_rf"]}, "tool"),
                 ({"name": "x", "role": "r", "provider": "nosuch"}, "provider"),
                 ({"name": "x", "role": "r", "mode": "auto"}, "mode"),
                 ({"name": "x", "role": "r", "budget": "-1"}, "budget"),
                 ({"name": "x", "role": "r", "model": "has space"}, "model")):
    try:
        crew.save(bad)
        check(f"a bad {why} is refused", False)
    except crew.CrewError:
        check(f"a bad {why} is refused", True)
check("…and nothing was written for any of them",
      sorted(p.stem for p in crew.crew_dir().glob("*.json")) == ["researcher"])
(crew.crew_dir() / "broken.json").write_text("{not json")
check("a broken file is never offered", [x["name"] for x in crew.members()] == ["researcher"]
      and crew.broken() == ["broken"])
(crew.crew_dir() / "broken.json").unlink()
crew.save({"name": "coder", **crew.PRESETS["coder"], "provider": "openrouter"})
check("tools are kept sorted and unique",
      crew.load("coder")["tools"] == sorted(set(crew.PRESETS["coder"]["tools"])))
old_db = SCRATCH / "jobs-43.db"
con = sqlite3.connect(old_db)
con.executescript("""CREATE TABLE jobs (id TEXT PRIMARY KEY, routine TEXT,
    task TEXT NOT NULL, provider TEXT, model TEXT, mode TEXT, status TEXT NOT NULL,
    started DATETIME DEFAULT (datetime('now','localtime')), ended DATETIME,
    result TEXT, error TEXT, pid INTEGER);
    INSERT INTO jobs (id, task, status) VALUES ('old0', 'from vibe 43', 'done');""")
con.commit()
con.close()
os.environ["VIBE_JOBS_DB"] = str(old_db)
jobs.create("new0", "t", agent="researcher", parent="p")
check("a jobs.db from vibe 43 gains the crew columns, and keeps its rows",
      jobs.get("old0")["task"] == "from vibe 43" and jobs.get("new0")["agent"] == "researcher")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
check("ceiling(): the lower mode wins",
      (crew.ceiling("plan", "agent"), crew.ceiling("agent", "plan"),
       crew.ceiling("agent", "ask"), crew.ceiling("plan", "plan")) ==
      ("plan", "plan", "ask", "plan"))


# ─────────────────────────────────────────────────────────────────────────────
print("2. what a turn is offered")
saved_dir = crew.crew_dir().rename(SCRATCH / "crew-aside")
o = overseer()
o.active_mode = modes.AGENT
check("no crew: no dispatch, and exactly the tools there always were",
      o._tools_for_turn() == modes.tools_for(modes.AGENT, __import__("vibe.tools").tools.TOOL_SCHEMAS))
saved_dir.rename(crew.crew_dir())
names = [t["function"]["name"] for t in o._tools_for_turn()]
check("a crew adds dispatch in AGENT", "dispatch" in names, names)
d = next(t for t in o._tools_for_turn() if t["function"]["name"] == "dispatch")
check("…naming each member and its role",
      d["function"]["parameters"]["properties"]["agent"]["enum"] == ["coder", "researcher"]
      and "researcher — looks things up" in d["function"]["description"], d)
o.active_mode = modes.PLAN
names = [t["function"]["name"] for t in o._tools_for_turn() or []]
check("…and in PLAN, beside the read-only tools only",
      "dispatch" in names and "write_file" not in names, names)
o.active_mode = modes.ASK
check("…and never in ASK, which has no tools", o._tools_for_turn() is None)


# ─────────────────────────────────────────────────────────────────────────────
print("3. a dispatch")
(SCRATCH / "box").mkdir()
(SCRATCH / "box" / "a.txt").write_text("a")
seen.clear()
reply["next"] = [
    answer("", call("dispatch", {"agent": "researcher",
                                 "task": f"List {SCRATCH / 'box'} and say what is in it."}),
           cost=0.01),
    answer("", call("list_dir", {"path": str(SCRATCH / "box")})),
    answer("It holds one file, a.txt."),
    answer("Your researcher found one file: a.txt.", cost=0.01),
]
o = overseer()
pieces = list(o.chat("what is in the box folder? ask the researcher"))
check("four requests: overseer, member, member, overseer", len(seen) == 4,
      [r["_path"] for r in seen])
check("the overseer asks OpenRouter, the member asks Groq",
      [r["_path"].split("/")[1] for r in seen] == ["or", "groq", "groq", "or"],
      [r["_path"] for r in seen])
check("the member asks for ITS model", seen[1]["model"] == "member/model", seen[1].get("model"))
check("the member's brief is in its system block, not the overseer's",
      "## On the crew" in system_of(seen[1]) and "researcher" in system_of(seen[1])
      and "## On the crew" not in system_of(seen[0]))
check("the member sees only its task — none of the conversation",
      not any("ask the researcher" in (mm.get("content") or "") for mm in seen[1]["messages"]))
task_line = next(mm["content"] for mm in seen[1]["messages"] if mm["role"] == "user")
check("a member made read-only is told to look and report — not to write a plan",
      "## This task" in task_line and "numbered steps" not in task_line, task_line)
check("the member is offered its own tools, read-only (plan), and no dispatch",
      sorted(tools_of(seen[1])) == ["glob", "grep", "list_dir", "read_file", "system_info"],
      tools_of(seen[1]))
check("the member's tool came up renamed, inside the dispatch",
      starts(pieces) == ["dispatch", "researcher › list_dir"], starts(pieces))
check("its answer is the overseer's tool result, closed",
      "researcher answered:\nIt holds one file, a.txt.\n[end of researcher's answer]"
      in tool_results(seen[3]), tool_results(seen[3]))
check("the overseer's own answer is the turn's text, not the member's",
      text_of(pieces).strip() == "Your researcher found one file: a.txt.", text_of(pieces))
check("the process's backend is untouched", cfg.BACKEND == "openrouter")
child = jobs.get(f"{o.job}.1")
check("the ledger has the dispatch as job <turn>.1, by researcher, for the turn",
      child is not None and child["agent"] == "researcher" and child["parent"] == o.job
      and child["status"] == "done" and child["result"] == "It holds one file, a.txt.",
      dict(child) if child else None)
check("…with the member's tool in its log",
      [e["kind"] for e in jobs.events(child["id"])] == ["tool"])
check("…and its provider and mode", child["provider"] == "groq" and child["mode"] == "plan")
own = spend.job_total(child["id"])
check("the member's spend is under its own job", abs(own - 0.011) < 1e-9, own)
check("⛔ and the turn's total counts it", abs(spend.job_total(o.job) - (0.02 + own)) < 1e-9,
      spend.job_total(o.job))
check("a short id names the dispatch", jobs.get(jobs.short(child["id"]))["id"] == child["id"])


# ─────────────────────────────────────────────────────────────────────────────
print("4. the gate")
asked = []


def say(yes):
    def confirm(name, args):
        asked.append((name, args))
        return yes
    return confirm


target = SCRATCH / "coder-wrote.txt"
reply["next"] = [
    answer("", call("dispatch", {"agent": "coder", "task": f"Write hi to {target}"})),
    answer("", call("write_file", {"path": str(target), "content": "hi"})),
    answer("I could not write it — it was declined."),
    answer("The coder was not allowed to write it."),
]
o = overseer(confirm=say(False))
list(o.chat("have the coder write the file"))
check("the person was asked, and the ask names the member",
      asked and asked[0][0] == "write_file" and asked[0][1].get("crew") == "coder", asked)
check("a no: nothing was written", not target.exists())
child = jobs.get(f"{o.job}.1")
check("…the no is in the member's log",
      any(e["kind"] == "declined" and e["detail"].startswith("write_file")
          for e in jobs.events(child["id"])), [tuple(e) for e in jobs.events(child["id"])])
check("…and the overseer is told",
      any("1 of coder's actions were declined: write_file" in r for r in tool_results(seen[-1])),
      tool_results(seen[-1]))
asked.clear()
reply["next"] = [
    answer("", call("dispatch", {"agent": "coder", "task": f"Write hi to {target}"})),
    answer("", call("write_file", {"path": str(target), "content": "hi"})),
    answer("Written."),
    answer("Done."),
]
seen.clear()
o = overseer(confirm=say(True))
list(o.chat("have the coder write the file"))
check("a yes: it is written", target.exists() and target.read_text() == "hi")
check("…and logged as approved",
      any(e["kind"] == "approved" for e in jobs.events(f"{o.job}.1")))
wrote = [json.loads(tc["function"]["arguments"])
         for mm in seen[2]["messages"] for tc in mm.get("tool_calls") or []
         if tc["function"]["name"] == "write_file"]
check("the member's own call never carried its name — only the ask did",
      wrote and all("crew" not in a for a in wrote), wrote)
check("a short answer after a dispatch is the answer — not retried as a program",
      len(seen) == 4, [[mm.get("role") for mm in r["messages"]] for r in seen])
reply["next"] = [
    answer("", call("dispatch", {"agent": "researcher", "task": "list the box"})),
    answer("", call("list_dir", {"path": str(SCRATCH / "box")})),
    answer("It holds a.txt."),
    answer("Here are the files the researcher found in the box folder: a.txt."),
]
seen.clear()
pieces = list(overseer().chat("what is in the box?"))
check("…nor is a report of the crew's files taken for an invented listing",
      len(seen) == 4 and not any(p.startswith("\x00RETRY") for p in pieces),
      len(seen))


# ─────────────────────────────────────────────────────────────────────────────
print("5. no more than its dispatcher")
reply["next"] = [
    answer("", call("dispatch", {"agent": "coder", "task": "fix the bug in x.py"})),
    answer("I would edit x.py line 3."),
    answer("1. edit x.py line 3."),
]
seen.clear()
o = overseer(mode=modes.PLAN)
list(o.chat("plan the fix"))
check("a coder dispatched from a PLAN turn is offered no writing tools",
      not {"write_file", "edit_file", "bash"} & set(tools_of(seen[1]))
      and "read_file" in tools_of(seen[1]), tools_of(seen[1]))
check("…and its job says plan", jobs.get(f"{o.job}.1")["mode"] == "plan")
task_line = next(mm["content"] for mm in seen[1]["messages"] if mm["role"] == "user")
check("…held to PLAN by the turn, it gets PLAN's own instruction — what it would do",
      "## This turn — PLAN" in task_line, task_line)


# ─────────────────────────────────────────────────────────────────────────────
print("6. money")
crew.save({**crew.load("coder"), "budget": 0.001})
reply["next"] = [
    answer("", call("dispatch", {"agent": "coder", "task": "look"})),
    answer("", call("list_dir", {"path": str(SCRATCH)}), cost=0.01),
    # the member's second round is never sent: this is the overseer's
    answer("The coder ran out of budget, so I stopped there."),
]
seen.clear()
o = overseer()
pieces = list(o.chat("have the coder look"))
check("a member's budget stops the member after one round",
      len(seen) == 3 and jobs.get(f"{o.job}.1")["status"] == "stopped", len(seen))
check("…the overseer is told and answers, not stopped itself",
      any(r.startswith("coder was stopped:") for r in tool_results(seen[2]))
      and o.stop_reason == "" and "ran out of budget" in text_of(pieces), tool_results(seen[2]))
crew.save({**{k: v for k, v in crew.load("coder").items() if k != "budget"}})
reply["next"] = [
    answer("", call("dispatch", {"agent": "coder", "task": "look"}), cost=0.01),
    answer("", call("list_dir", {"path": str(SCRATCH)}), cost=0.01),
    answer("never sent"),
    answer("never sent either"),
]
seen.clear()
o = overseer()
o.job_cap = 0.015
pieces = list(o.chat("have the coder look"))
check("⛔ the turn's limit, reached by its crew, stops the member",
      jobs.get(f"{o.job}.1")["status"] == "stopped", dict(jobs.get(f"{o.job}.1")))
check("…and the turn: two requests in all, and the turn says why",
      len(seen) == 2 and "spending limit" in o.stop_reason, (len(seen), o.stop_reason))
reply["next"] = []


# ─────────────────────────────────────────────────────────────────────────────
print("7. errors")
o = overseer()
o.active_mode = modes.AGENT
o.job = "e1"


def dispatch(args):
    g = crew.dispatch(o, args)
    try:
        while True:
            next(g)
    except StopIteration as stop:
        return stop.value


r = dispatch({"agent": "ghost", "task": "x"})
check("no such member: an error naming the crew",
      r.startswith("Error: nobody on the crew is called 'ghost'") and "researcher" in r, r)
check("…and no job for it", jobs.get("e1.1") is None)
r = dispatch({"agent": "researcher", "task": "  "})
check("no task: an error", r.startswith("Error: dispatch needs a task"), r)
crew.save({"name": "nokey", "role": "has no key", "provider": "mistral"})
r = dispatch({"agent": "nokey", "task": "x"})
check("a member that cannot start: an error, and its job failed",
      r.startswith("Error: nokey could not start") and jobs.get("e1.1")["status"] == "failed", r)
crew.remove("nokey")
reply["next"] = [answer("", call("dispatch", {"agent": "coder", "task": "x"})),
                 answer("I cannot hand it on.")]
seen.clear()
r = dispatch({"agent": "researcher", "task": "hand this to the coder"})
check("a member's own dispatch is not a tool it has",
      any("unknown tool 'dispatch'" in t for t in tool_results(seen[-1])), tool_results(seen[-1]))


# ─────────────────────────────────────────────────────────────────────────────
print("8. a game")
crew.save({"name": "local", "role": "works on the local model", "provider": "synapd"})
(SCRATCH / "run" / "synui-game").write_text("state=on\n")
seen.clear()
o.job = "g1"
r = dispatch({"agent": "local", "task": "x"})
check("⛔ a local member is refused while a game runs, before anything starts",
      r.startswith("Error: local works on the local model, and a game is running")
      and jobs.get("g1.1") is None, r)
reply["next"] = [answer("Cloud work is fine.")]
r = dispatch({"agent": "researcher", "task": "x"})
check("…a cloud member goes ahead", r.startswith("researcher answered:\nCloud work is fine."), r)
(SCRATCH / "run" / "synui-game").unlink()
crew.remove("local")


# ─────────────────────────────────────────────────────────────────────────────
print("9. stopped mid-dispatch")
reply["next"] = [
    answer("", call("dispatch", {"agent": "researcher", "task": "look"})),
    answer("", call("list_dir", {"path": str(SCRATCH)})),
    answer("never read"),
]
o = overseer()
g = o.chat("look")
for p in g:
    if p.startswith("\x00TOOL_START\x00researcher › "):
        break
g.close()
check("a turn stopped while a member works leaves its job stopped",
      jobs.get(f"{o.job}.1")["status"] == "stopped"
      and jobs.get(f"{o.job}.1")["error"] == "the turn was stopped",
      dict(jobs.get(f"{o.job}.1")))
reply["next"] = []


# ─────────────────────────────────────────────────────────────────────────────
print("10. vibe run --agent, and a routine with one")


def run(task, **kw):
    out = io.StringIO()
    rc = runner.run(task, out=out, **kw)
    cfg.BACKEND = "synapd"
    return rc, out.getvalue()


reply["next"] = [answer("Nothing to report.")]
seen.clear()
rc, out = run("look around", agent="researcher", notify=False)
j = jobs.recent(1)[0]
check("`vibe run --agent` runs as the member: its provider, its mode, its brief",
      rc == 0 and seen[0]["_path"].startswith("/groq") and j["agent"] == "researcher"
      and j["mode"] == "plan" and "## On the crew" in system_of(seen[0])
      and "dispatch" not in tools_of(seen[0]), (rc, out, dict(j)))
reply["next"] = [answer("Short answer.")]
seen.clear()
rc, out = run("look around", agent="researcher", mode="ask", notify=False)
check("…the run's own mode beats the member's", rc == 0 and "tools" not in seen[0]
      and jobs.recent(1)[0]["mode"] == "ask", seen[0].get("tools"))
rc, out = run("x", agent="ghost", notify=False)
j = jobs.recent(1)[0]
check("an unknown member fails, and the ledger says why",
      rc == runner.EXIT_FAILED and j["status"] == "failed" and "ghost" in j["error"], (rc, out))
reply["next"] = [answer("", call("dispatch", {"agent": "researcher", "task": "look"})),
                 answer("Nothing new."),
                 answer("The researcher found nothing new today.")]
rc, out = run("have the researcher look", provider="openrouter", notify=False)
j = jobs.recent(5)
run_job = next(x for x in j if x["parent"] is None and x["agent"] is None)
check("a run's dispatch is a child of the run in the ledger",
      rc == 0 and [k["agent"] for k in jobs.children(run_job["id"])] == ["researcher"]
      and out.strip() == "The researcher found nothing new today.", (rc, out))
check("…and its tool record reached the run's log, named by the member",
      any(e["kind"] == "tool" and e["detail"].startswith("dispatch")
          for e in jobs.events(run_job["id"])))
try:
    routines.save({"name": "r-ghost", "schedule": "daily", "task": "t", "agent": "ghost"})
    check("a routine naming nobody on the crew is refused", False)
except routines.RoutineError:
    check("a routine naming nobody on the crew is refused", True)
routines.save({"name": "r-crew", "schedule": "daily", "task": "the weekly look",
               "agent": "researcher"})
reply["next"] = [answer("All quiet.")]
seen.clear()
with contextlib.redirect_stdout(io.StringIO()):
    rc = routine_cli.verb_run(["--routine", "r-crew", "--no-notify"])
j = jobs.recent(1)[0]
check("a routine with an agent runs as that member",
      rc == 0 and j["routine"] == "r-crew" and j["agent"] == "researcher"
      and seen[0]["_path"].startswith("/groq"), dict(j))
cfg.BACKEND = "synapd"


# ─────────────────────────────────────────────────────────────────────────────
print("11. the CLI and the window")


def vibe(*args):
    env = dict(os.environ, VIBE_BACKEND="synapd", PYTHONPATH=str(ROOT),
               HOME=str(SCRATCH / "home"))
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args],
                       capture_output=True, text=True, env=env, timeout=120)
    return r.returncode, r.stdout, r.stderr


rc, out, err = vibe("crew", "add", "helper", "--role", "does small jobs", "--mode", "plan")
check("`vibe crew add` writes it", rc == 0 and "added helper" in out
      and crew.load("helper")["mode"] == "plan", out + err)
rc, out, err = vibe("crew", "add", "helper", "--role", "again")
check("adding a name twice is refused, and says how to change it",
      rc == 2 and "vibe crew set helper" in out, out)
rc, out, err = vibe("crew", "set", "helper", "--mode=", "--budget", "$0.25")
h = crew.load("helper")
check("`vibe crew set` changes some of it; an empty value clears",
      rc == 0 and h["mode"] == "agent" and h["budget"] == 0.25
      and h["role"] == "does small jobs", (out, h))
rc, out, err = vibe("crew", "add", "x", "--preset", "nope")
check("an unknown preset is refused, naming the ones there are",
      rc == 2 and "researcher" in out and not (crew.crew_dir() / "x.json").exists(), out)
rc, out, err = vibe("crew", "add", "y")
check("no role and no preset is refused", rc == 2 and "--role" in out, out)
rc, out, err = vibe("crew")
check("`vibe crew` lists them", rc == 0 and all(n in out for n in ("coder", "helper", "researcher")), out)
rc, out, err = vibe("crew", "show", "researcher")
check("`vibe crew show` has its settings and its last jobs",
      rc == 0 and "groq · member/model" in out and "last jobs" in out, out)
rc, out, err = vibe("crew", "presets")
check("`vibe crew presets` lists the four", rc == 0 and all(
    p in out for p in ("researcher", "coder", "reviewer", "writer")), out)
rc, out, err = vibe("crew", "tools")
check("`vibe crew tools` says which ask first",
      rc == 0 and any("write_file" in ln and "asks you first" in ln for ln in out.splitlines()), out)
rc, out, err = vibe("jobs")
check("`vibe jobs` lists crew jobs by member, with a short dispatch id",
      rc == 0 and "crew researcher" in out and ".1 " in out, out)
rc, out, err = vibe("jobs", "show", run_job["id"][:8])
check("`vibe jobs show` on a run lists its crew — a plain prefix names the run",
      rc == 0 and "  crew" in out and jobs.short(jobs.children(run_job["id"])[0]["id"]) in out, out)
rc, out, err = vibe("crew", "rm", "helper")
check("`vibe crew rm` removes it", rc == 0 and crew.load("helper") is None, out)

wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))


def slash(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._slash(text)
    recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
    return "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)


x = slash('/crew add scout --role "finds things, fast" --mode plan')
check("/crew keeps quoted words together",
      crew.load("scout") is not None and crew.load("scout")["role"] == "finds things, fast", x)
x = slash("/crew")
check("/crew lists them", "scout" in x and "researcher" in x, x)
x = slash("/crew rm scout")
check("/crew rm removes it", crew.load("scout") is None, x)

# ── The window's own form (serve.window_form / as_slash) ─────────────────────
# `/crew presets` ended with `vibe crew add NAME --preset P`; typed into the
# window, that line went to the model and added nothing.
V = serve.Server._WINDOW_VERBS
x = slash("/crew presets")
check("/crew presets: the hint is the window's form",
      "`/crew add NAME --preset P`" in x and "`vibe crew" not in x, x)
x = slash("/crew frobnicate")
check("a usage block in the window says /crew, not vibe crew",
      "usage: /crew" in x and "       /crew add NAME" in x and "vibe crew" not in x, x)
cols = [ln.index("list the crew") for block in (crew_cli.CREW_USAGE, x)
        for ln in block.splitlines() if "list the crew" in ln]
check("its description column does not move",
      len(cols) == 2 and cols[0] == cols[1], cols)
check("a command the window refuses keeps its terminal form",
      serve.window_form("`vibe channel serve` runs on its own", V) == "`vibe channel serve` runs on its own"
      and serve.window_form("`vibe hook job <id>`", V) == "`vibe hook job <id>`"
      and serve.window_form("`vibe mcp add N --url U --client-secret` there", V)
      == "`vibe mcp add N --url U --client-secret` there")
check("a window verb's other hints are rewritten, a terminal-only verb's are not",
      serve.window_form("`vibe channel add telegram`, `vibe run --agent a \"x\"`", V)
      == "`/channel add telegram`, `vibe run --agent a \"x\"`")
check("prose that says vibe is left alone",
      serve.window_form("vibe crew members work alone", V) == "vibe crew members work alone")

for line, want in (("vibe crew add w --preset writer", "/crew add w --preset writer"),
                   ("$ vibe crew presets", "/crew presets"),
                   ("vibe model", "/model"),
                   ("vibe run hello", "vibe run hello"),
                   ("vibe is slow today", "vibe is slow today"),
                   ("what does vibe crew do?", "what does vibe crew do?")):
    check(f"as_slash: {line!r} -> {want!r}", serve.as_slash(line, V) == want,
          serve.as_slash(line, V))


def turn(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._run_turn(text)
    return [ln.split("\t") for ln in wire_out.getvalue().splitlines()]


recs = turn("vibe crew add penman --preset writer")
check("`vibe crew add …` typed in the window adds the member",
      crew.load("penman") is not None and crew.load("penman")["mode"] == "ask", recs)
check("... shows the line as /crew, and never loads a model",
      ["U", serve.enc("/crew add penman --preset writer")] in [r[:2] for r in recs]
      and eng.model is None, recs)
recs = turn("$ vibe crew rm penman")
check("a pasted `$ vibe crew rm …` removes it", crew.load("penman") is None, recs)

# ── The REPL's own form (main._REPL_VERBS, main._cli) ───────────────────────
# The same trap at the terminal prompt: `/crew presets` printed `vibe crew
# add …`, and that line typed at `vibe ❯` went to the model.
import main as repl                      # noqa: E402
from vibe import slashform               # noqa: E402

R = repl._REPL_VERBS
src = (ROOT / "main.py").read_text()
missing = [v for v in sorted(R) if f'"/{v}"' not in src]
check("every _REPL_VERBS name is a slash command the REPL's chain handles", not missing, missing)
check("/model is not one — at the REPL it shows the backend, `vibe model` sets one",
      "model" not in R and slashform.as_slash("vibe model x", R) == "vibe model x")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    repl._cli(repl._verb_crew, ["presets"])
x = buf.getvalue()
check("/crew presets at the REPL: the hint is the REPL's form",
      "`/crew add NAME --preset P`" in x and "`vibe crew" not in x, x)
check("the REPL reads an MCP client secret itself, so that hint is rewritten there",
      slashform.rewrite("`vibe mcp add N --url U --client-secret`", R, repl._repl_keeps)
      == "`/mcp add N --url U --client-secret`")
check("...but serve and job stay a shell's at the REPL too",
      slashform.rewrite("`vibe channel serve`, `vibe hook job <id>`", R, repl._repl_keeps)
      == "`vibe channel serve`, `vibe hook job <id>`")
check("as_slash at the REPL: `vibe crew add …` is /crew add …",
      slashform.as_slash("vibe crew add w --preset writer", R) == "/crew add w --preset writer")

# ⛔ Streamed, not captured: `/mcp login` prints an address and then WAITS.
out = io.StringIO()
w = slashform.LineRewriter(out, lambda ln: slashform.rewrite(ln, R))
w.write("open this: https://example.com/authorize\n")
check("a whole line goes out the moment it is written",
      out.getvalue() == "open this: https://example.com/authorize\n", out.getvalue())
w.write("then `vibe mcp tools signin`")
check("a partial line waits for its newline or a flush",
      out.getvalue().count("\n") == 1 and "tools" not in out.getvalue(), out.getvalue())
w.flush()
check("...and is rewritten when it goes", out.getvalue().endswith("then `/mcp tools signin`"),
      out.getvalue())
check("isatty and friends are the real stream's", w.isatty() is out.isatty())

# ─────────────────────────────────────────────────────────────────────────────
# ⛔ WHAT THIS EXISTS TO CATCH. On the local model "Hand this to the researcher:
# what files are in my Documents folder?" never reached the researcher: the
# assistant listed the folder itself, and the rating credited "assistant".
print("12. a line that names who should do it")
on_crew = sorted(x["name"] for x in crew.members())
check("the crew this section names", {"coder", "researcher"} <= set(on_crew), on_crew)
for line, want in (
        ("Hand this to the researcher: what files are in my Documents folder?",
         ("researcher", "what files are in my Documents folder")),
        ("Ask the researcher to read Documents/Budget 2026.csv and tell me which month cost the most",
         ("researcher", "read Documents/Budget 2026.csv and tell me which month cost the most")),
        ("Ask the researcher what is in my Budget 2026.csv",
         ("researcher", "what is in my Budget 2026.csv")),
        ("please have the coder fix the typo in a.txt", ("coder", "fix the typo in a.txt")),
        ("give it to my researcher — find the boiler manual",
         ("researcher", "find the boiler manual")),
        ("@coder rename a.txt to b.txt", ("coder", "rename a.txt to b.txt")),
        ("Researcher: look up the boiler's model number",
         ("researcher", "look up the boiler's model number")),
        ("hey vibe, ask the researcher to check the box folder",
         ("researcher", "check the box folder"))):
    check(f"{line[:46]!r} is handed to {want[0]}", crew.addressed(line) == want,
          crew.addressed(line))
for line in ("ask the writer of Dune who Paul is",          # nobody called writer
             "ask the researcher of the year what she found",
             "the researcher's notes are in Documents",
             "what does a researcher do?",
             "ask the researcher",                          # no task
             "!ask the researcher to list /tmp",            # synsh's: a command
             "?ask the researcher to list /tmp",            # synsh's: the model
             "/crew add researcher --preset researcher",
             "researchers: who are they"):
    check(f"{line[:46]!r} is not a hand-off", crew.addressed(line) is None,
          crew.addressed(line))
aside = crew.crew_dir().rename(SCRATCH / "crew-aside-12")
check("with no crew, nothing is a hand-off",
      crew.addressed("ask the researcher to check the box folder") is None)
aside.rename(crew.crew_dir())

seen.clear()
reply["next"] = [
    answer("", call("list_dir", {"path": str(SCRATCH / "box")})),
    answer("It holds one file, a.txt."),
]
o = overseer()
o.job = ""
pieces = list(crew.direct(o, "researcher", f"list {SCRATCH / 'box'} and say what is in it"))
check("only the member is asked — no model chooses whether to dispatch",
      [r["_path"].split("/")[1] for r in seen] == ["groq", "groq"], [r["_path"] for r in seen])
check("the member sees the task, and only the task",
      any(f"list {SCRATCH / 'box'}" in (mm.get("content") or "")
          for mm in seen[0]["messages"] if mm["role"] == "user"))
check("the window sees the dispatch and the member's tool, as a model's call shows them",
      starts(pieces) == ["dispatch", "researcher › list_dir"], starts(pieces))
check("the member's answer is the reply", text_of(pieces).strip() == "It holds one file, a.txt.",
      text_of(pieces))
ends = [p.split("\x00")[2] for p in pieces if p.startswith("\x00TOOL_END\x00")]
check("…and the dispatch record says who answered", ends[-1:] == ["researcher answered"], ends)
child = jobs.get(f"{o.job}.1")
check("the ledger has it as job <turn>.1, by researcher, done",
      child is not None and child["agent"] == "researcher" and child["status"] == "done", child)
from vibe import xp                     # noqa: E402
check("⛔ a rating credits the researcher, not the assistant",
      xp.participants(o.job, assistant=bool(o.worked)) == ["researcher"],
      xp.participants(o.job, assistant=bool(o.worked)))
check("the conversation carries it for the next line",
      o._messages[-1]["content"] == "It holds one file, a.txt."
      and "Handed to researcher" in o._messages[-2]["content"], o._messages[-2:])
pieces = list(crew.direct(o, "nobody", "x"))
check("a name not on the crew is an error record, and nothing is asked",
      any("nobody on the crew is called 'nobody'" in p for p in pieces) and len(seen) == 2)

# The window: the line is the member's turn, and the rating names the member.
seen.clear()
reply["next"] = [
    answer("", call("list_dir", {"path": str(SCRATCH / "box")})),
    answer("One file: a.txt."),
]
eng.model = None
recs = turn(f"Hand this to the researcher: list {SCRATCH / 'box'}")
check("the window hands it over: only the member is asked",
      [r["_path"].split("/")[1] for r in seen] == ["groq", "groq"], [r["_path"] for r in seen])
check("…its records are the dispatch and the member's tool",
      [serve.dec(r[1]) for r in recs if r[0] == "X" and len(r) > 2 and serve.dec(r[2]) == "…"]
      == ["dispatch", "researcher › list_dir"], recs)
check("…the answer is the member's",
      "".join(serve.dec(r[1]) for r in recs if r[0] == "T") == "One file: a.txt.", recs)
rate = [r for r in recs if r[0] == "R"]
check("…and the rating offered names the researcher",
      len(rate) == 1 and serve.dec(rate[0][2]) == "researcher", rate)
seen.clear()
reply["next"] = [answer("A researcher looks things up.")]
recs = turn("what does a researcher do?")
check("a line that only mentions a member is the assistant's as before",
      [r["_path"].split("/")[1] for r in seen] == ["or"], [r["_path"] for r in seen])

httpd.shutdown()
print(f"\n  {npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
