"""Workflows — vibe/flows.py, with no network, no model and no real systemd.

  1. The line: every kind of stage parses and is written back the same; what
     cannot run is refused, with words that say why.
  2. The store: members must be on the crew, budgets and waits are checked,
     hand-offs go to a flow that exists and never round in a circle.
  3. Lanes, numbered parts, APPROVED.
  4. A line in turn: each step is handed the one before's answer, the run and
     each step are jobs, every step's records come up.
  5. route: a lane by the words in the job, or in what the step before handed on.
  6. each: at once on a cloud backend, one after another otherwise; a branch
     past the wait is left out and the result marked partial.
  7. parts: numbered parts from the step before, or a planner with no tools.
  8. turns: the next branch on each run, and preview knows which.
  9. loop: ends on APPROVED, or after its passes; one step redrafts itself.
 10. Hand-offs: the next flow runs with this one's answer; a flow that is gone
     keeps the answer.
 11. Money: the run's limit is checked before each step, and what was finished
     comes back.
 12. The gate: a step's write asks the person, naming the member; questions
     from branches at once are asked one at a time; a PLAN run writes nothing.
 13. run_flow from a turn: offered in AGENT and PLAN with flows, never in ASK
     or to a member; the run is the turn's child job.
 14. vibe run --flow, a routine with a flow, the chat app's @flow and /flows.
 15. The CLI, as separate processes; the window's /flow and /flow run.
 16. Watching a run, and the editor: every path a run of every shape reports
     is a box in the picture it was sent; branches at once show working
     together; a lane taken, a turn, each pass, a plan, a branch left out, a
     hand-off; a watcher that fails stops nothing; no box on another; the
     window's W records; every editor change through the engine, and its
     refusals in flows' own words; save.
 17. jobs.db from vibe 47 gains `flow`.

Scratch everything, as crew_test.py does.

Usage: flows_test.py            (from the vibe source tree)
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
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-flows-test-"))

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
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n"
                 + ("echo '  Next elapse: Mon 2026-12-21 08:00:00'\n" if tool == "systemd-analyze" else ""))
    f.chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg                # noqa: E402
from vibe import (channel, channeld, chibi_bridge, crew, flow_cli, flows,  # noqa: E402
                  jobs, modes, routines, runner, secrets, serve, spend)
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
# Every member answers "<member>(<what it was handed>)" unless a script says
# otherwise, so the answer at the end of a line spells out the path it took.
seen = []                       # (who, request body)
script = {}                     # who -> [reply, …]; a reply is text, a dict, or (secs, reply)
lock = threading.Lock()
active = {"now": 0, "max": 0}
COST = {"each": 0.0}


def who_of(body):
    sysmsg = next((m.get("content") or "" for m in body["messages"] if m.get("role") == "system"), "")
    m = re.search(r"you work as ([\w-]+),", sysmsg)
    return m.group(1) if m else "overseer"


def user_text(body):
    for m in reversed(body["messages"]):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
            return c or ""
    return ""


def handed(text):
    for start, stop in (("handed you this —\n", "\n— end of what"),
                        ("— your part of this job —\n", "\n— end of your part"),
                        ("— your last version —\n", "\n— ")):
        if start in text:
            seg = text.split(start, 1)[1].split(stop, 1)[0]
            return ("v:" if "last version" in start else "") + seg
    return text.split("\n")[0]


def answer(text="", calls_=None):
    msg = {"role": "assistant", "content": text}
    if calls_:
        msg["tool_calls"] = calls_
    usage = {"prompt_tokens": 50, "completion_tokens": 5}
    if COST["each"]:
        usage["cost"] = COST["each"]
    return {"model": "routed/model", "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": usage}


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
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            nxt = script.get(who, []).pop(0) if script.get(who) else None
        try:
            if isinstance(nxt, tuple):
                time.sleep(nxt[0])
                nxt = nxt[1]
            if nxt is None:
                nxt = f"{who}({handed(user_text(body))})"
            if callable(nxt):
                nxt = nxt(body)
            out = json.dumps(nxt if isinstance(nxt, dict) else answer(nxt)).encode()
        finally:
            with lock:
                active["now"] -= 1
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


def reset():
    seen.clear()
    script.clear()
    active["now"] = active["max"] = 0
    COST["each"] = 0.0


def asked(who):
    return [b for w, b in seen if w == who]


def tools_of(body):
    return [t["function"]["name"] for t in body.get("tools") or []]


def overseer(mode=modes.AGENT, confirm=None):
    cfg.BACKEND = "openrouter"
    m = VibeModel()
    m.mode = mode
    m.active_mode = mode
    m.confirm_tool = confirm
    return m


def run(name, task, mode=modes.AGENT, confirm=None, model=None):
    """conduct() on its own: (Out, pieces, job)."""
    m = model or overseer(mode, confirm)
    job = spend.new_job()
    pieces = []
    gen = flows.conduct(m, name, task, mode=mode, job=job)
    try:
        while True:
            pieces.append(next(gen))
    except StopIteration as s:
        return s.value, pieces, job


def starts(pieces):
    return [p.split("\x00")[2] for p in pieces if p.startswith("\x00TOOL_START\x00")]


def events(job, kind=None):
    return [(e["kind"], e["detail"]) for e in jobs.events(job) if kind is None or e["kind"] == kind]


def refused(text, why=""):
    try:
        flows.parse(text)
        return False
    except flows.FlowError as e:
        return why.lower() in str(e).lower()


# ── the crew every test uses ────────────────────────────────────────────────
for name in ("researcher", "writer", "reviewer", "coder"):
    crew.save({"name": name, **crew.PRESETS[name], "provider": "openrouter"})
crew.save({"name": "coder2", **crew.PRESETS["coder"], "provider": "openrouter"})
crew.save({"name": "localone", "role": "works on the local model", "provider": "synapd"})

# ─────────────────────────────────────────────────────────────────────────────
print("1. the line")
for line in ("researcher", "researcher > writer",
             "route(code: coder, research: researcher, else: writer)",
             'route("invoice, receipt": coder, else: writer)',
             "each(researcher | reviewer) > writer",
             "parts(coder | coder2) > reviewer",
             "turns(researcher | writer > reviewer)",
             "loop(writer > reviewer, 3)", "loop(writer, 2)",
             "researcher > writer > @other",
             "each(route(code: coder, else: writer) | loop(writer > reviewer, 2))"):
    t = flows.parse(line)
    check(f"{line[:46]!r} reads, and is written back the same",
          flows.render(t) == line and flows.render(flows.parse(flows.render(t))) == line,
          flows.render(t))
check("spaces and capitals do not matter",
      flows.render(flows.parse("  Researcher>WRITER ")) == "researcher > writer")
check("a loop's passes default to 3", flows.render(flows.parse("loop(writer > reviewer)"))
      == "loop(writer > reviewer, 3)")
for line, why in (("", "at least one step"),
                  ("researcher >", "member's name"),
                  ("researcher writer", "joined with >"),
                  ("foo(a | b)", "not a kind of stage"),
                  ("each(researcher)", "at least two branches"),
                  ("each(" + " | ".join(["a"] * 7) + ")", "at most 6"),
                  ("route(code: coder)", "else"),
                  ("route(else: a, code: b)", "else"),
                  ("route(code: a, code: b, else: c)", "same words"),
                  ("loop(writer > reviewer, 0)", "1 to 5"),
                  ("loop(writer > reviewer, 6)", "1 to 5"),
                  ("loop(writer > each(a | b), 2)", "reviews"),
                  ("@other > writer", "last step"),
                  ("@other", "some work"),
                  ("each(a > @x | b)", "last step"),
                  ("researcher $ writer", "cannot read"),
                  (" > ".join(["a"] * 21), "at most 20"),
                  ("each(each(each(each(each(a | b) | c) | d) | e) | f)", "deep")):
    check(f"refused: {line[:40]!r}", refused(line, why), why)
t = flows.parse("researcher > each(coder | writer > reviewer) > coder")
check("members_of: each name once, in order",
      flows.members_of(t) == ["researcher", "coder", "writer", "reviewer"], flows.members_of(t))
check("label: who an answer is from",
      flows.label(flows.parse("each(researcher | reviewer)")["stages"][0]) == "researcher and reviewer"
      and flows.label(flows.parse("loop(writer > reviewer, 2)")["stages"][0]) == "writer")

# ─────────────────────────────────────────────────────────────────────────────
print("2. the store")
check("no flows to begin with", flows.all_flows() == [] and flows.schema([]) is None)
f = flows.save({"name": "line", "steps": "researcher > writer", "description": "find, then write"})
check("a flow saves, and reads back", f["steps"] == "researcher > writer"
      and flows.load("line")["description"] == "find, then write" and f["wait"] == 10)
try:
    flows.save({"name": "x", "steps": "researcher > nobody"})
    check("a member who is not on the crew is refused, with how to add one", False)
except flows.FlowError as e:
    check("a member who is not on the crew is refused, with how to add one",
          "nobody" in str(e) and "vibe crew add nobody" in str(e), e)
try:
    flows.save({"name": "x", "steps": "researcher > coder"})
    flows.remove("x")
    check("a crew preset's name is suggested as one", True)
except flows.FlowError:
    check("a crew preset's name is suggested as one", False)
check("`assistant` needs no crew", flows.save({"name": "solo", "steps": "assistant"}) is not None)
for bad, why in (({"name": "Bad Name", "steps": "researcher"}, "name"),
                 ({"name": "assistant", "steps": "researcher"}, "assistant"),
                 ({"name": "x", "steps": "researcher", "budget": "0"}, "budget"),
                 ({"name": "x", "steps": "researcher", "budget": "lots"}, "budget"),
                 ({"name": "x", "steps": "researcher", "wait": "200"}, "wait"),
                 ({"name": "x", "steps": "researcher > @nosuch"}, "no flow"),
                 ({"name": "x", "steps": "researcher > @x"}, "itself")):
    try:
        flows.save(bad)
        check(f"refused: {why}", False)
    except flows.FlowError as e:
        check(f"refused: {why}", why in str(e).lower(), e)
check("…and nothing was written for any of them",
      sorted(p.stem for p in flows.flows_dir().glob("*.json")) == ["line", "solo"])
flows.save({"name": "fa", "steps": "researcher"})
flows.save({"name": "fb", "steps": "writer > @fa"})
try:
    flows.save({"name": "fa", "steps": "researcher > @fb"})
    check("hand-offs in a circle are refused", False)
except flows.FlowError as e:
    check("hand-offs in a circle are refused", "circle" in str(e), e)
flows.save({"name": "fc", "steps": "writer > @fb"})
flows.save({"name": "fd", "steps": "writer > @fc"})
try:
    flows.save({"name": "fe", "steps": "writer > @fd"})
    check(f"a chain longer than {flows.MAX_HANDOFFS} is refused", False)
except flows.FlowError as e:
    check(f"a chain longer than {flows.MAX_HANDOFFS} is refused", "at most" in str(e), e)
check("handed_by", flows.handed_by("fa") == ["fb"])
for n in ("fd", "fc", "fb", "fa"):
    flows.remove(n)
(flows.flows_dir() / "broken.json").write_text("{not json")
(flows.flows_dir() / "stale.json").write_text(json.dumps({"steps": "each(researcher)"}))
check("a file that does not read, or whose steps no longer do, is never offered",
      [x["name"] for x in flows.all_flows()] == ["line", "solo"]
      and flows.broken() == ["broken", "stale"])
(flows.flows_dir() / "broken.json").unlink()
(flows.flows_dir() / "stale.json").unlink()
check("every preset reads", all(flows.parse(p["steps"]) for p in flows.PRESETS.values()))

# ─────────────────────────────────────────────────────────────────────────────
print("3. lanes, parts, APPROVED")
lanes = flows.parse('route(code: a, research: b, "invoice, receipt": c, refund: d, else: e)')["stages"][0]["lanes"]
for text, want in (("fix the bug in my script", 0), ("compare these two laptops", 1),
                   ("file this receipt", 2), ("I want a refund", 3), ("write a poem", 4),
                   ("Refactor THIS", 0), ("refunded", 4), ("research why the code fails", 0)):
    check(f"lane for {text!r}", flows.lane_for(lanes, text) == want, flows.lane_for(lanes, text))
check("numbered: 1. and 2) and bold numbers, with the lines under each",
      flows.numbered("Plan:\n1. first\n   more of it\n2) second\n**3.** third")
      == ["first\nmore of it", "second", "third"])
check("numbered: one item is no list", flows.numbered("1. only one") == [])
check("APPROVED on a line of its own, however written",
      flows.approved("Looks good.\n**APPROVED**") and flows.approved("Approved.")
      and not flows.approved("Not approved yet") and not flows.approved("approved with changes"))

# ─────────────────────────────────────────────────────────────────────────────
print("4. a line in turn")
reset()
out, pieces, job = run("line", "what is using my disk?")
check("each step is handed the one before's answer",
      out.status == "done" and out.text == "writer(researcher(what is using my disk?))", out)
check("the first step is given the job itself",
      user_text(asked("researcher")[0]).startswith("what is using my disk?"))
w = user_text(asked("writer")[0])
check("a later step is given the job, and who handed it what",
      w.startswith("what is using my disk?") and "— researcher handed you this —" in w)
row = jobs.get(job)
check("the run is a job, with its flow", row["flow"] == "line" and row["status"] == "done"
      and row["result"] == out.text)
kids = jobs.children(job)
check("each step is a child job, named for its member",
      [k["agent"] for k in kids] == ["researcher", "writer"]
      and [k["id"] for k in kids] == [f"{job}.1", f"{job}.2"])
check("the steps are in its log", events(job, "step") == [("step", "researcher"), ("step", "writer")])
st = starts(pieces)
check("each step's record comes up as it starts", st == ["line › researcher", "line › writer"], st)
check("…and its end says how much it handed on",
      any("researcher handed on" in p for p in pieces if p.startswith("\x00TOOL_END\x00")))
out, _, _ = run("solo", "hello")
check("`assistant` is a step like any other", out.text == "assistant(hello)", out)
out, _, _ = run("nosuch", "x")
check("no such flow: failed, naming the ones there are",
      out.status == "failed" and "line" in out.why and "solo" in out.why, out)

# ─────────────────────────────────────────────────────────────────────────────
print("5. route")
flows.save({"name": "sort", "steps": "route(code: coder, research: researcher, else: writer)"})
for task, who in (("fix the bug in vibe", "coder"), ("compare two NAS boxes", "researcher"),
                  ("a birthday note for Sam", "writer")):
    reset()
    out, _, job = run("sort", task)
    check(f"{task!r} goes to {who}", out.text == f"{who}({task})", out)
check("the lane is in the log", events(job, "route") == [("route", "else → writer")], events(job))
flows.save({"name": "mid", "steps": "writer > route(code: coder, else: reviewer)"})
reset()
script["writer"] = ["here is a script to fix it"]
out, _, _ = run("mid", "a birthday note")
check("a route after a step goes by what that step handed on",
      out.text == "coder(here is a script to fix it)", out)

# ─────────────────────────────────────────────────────────────────────────────
print("6. each")
flows.save({"name": "both", "steps": "each(researcher | reviewer) > writer"})
reset()
script["researcher"] = [(1.2, "found A")]
script["reviewer"] = [(1.2, "found B")]
t0 = time.monotonic()
out, pieces, job = run("both", "look at it")
took = time.monotonic() - t0
check("on a cloud backend the branches run at once", active["max"] >= 2 and took < 2.3,
      (active["max"], took))
w = user_text(asked("writer")[0])
check("what goes on is both answers, each under its branch",
      "## researcher\nfound A" in w and "## reviewer\nfound B" in w, w)
check("both were given the same job", [user_text(b).split("\n")[0] for _, b in seen[:2]]
      == ["look at it", "look at it"])
check("the records of a step come up together, not inside another's",
      starts(pieces)[:2] in (["both › researcher", "both › reviewer"],
                             ["both › reviewer", "both › researcher"]))
real_remote = flows._remote_only
flows._remote_only = lambda *a: False
reset()
script["researcher"] = [(0.5, "found A")]
script["reviewer"] = [(0.5, "found B")]
out, _, _ = run("both", "look at it")
check("otherwise one after the other, with the same result",
      active["max"] == 1 and "## researcher\nfound A" in user_text(asked("writer")[0]))
flows._remote_only = real_remote
check("a member on the local model keeps branches one at a time",
      not flows._remote_only([flows.parse("localone")], "openrouter")
      and not flows._remote_only([flows.parse("assistant")], "synapd")
      and flows._remote_only([flows.parse("assistant > researcher")], "openrouter"))
flows.save({"name": "slow", "steps": "each(researcher | reviewer)", "wait": 1})
flows._MINUTE = 1.0
reset()
script["reviewer"] = [(4, "too late")]
t0 = time.monotonic()
out, _, job = run("slow", "look")
check("a branch past the wait is left out, and the run does not wait for it",
      time.monotonic() - t0 < 3 and "## researcher\nresearcher(look)" in out.text
      and "left out" in out.text and out.partial and out.status == "done", out)
check("…and the log says so", any(k == "partial" for k, _ in events(job)), events(job))
flows._MINUTE = 60
time.sleep(3.5)

# ─────────────────────────────────────────────────────────────────────────────
print("7. parts")
flows.save({"name": "halves", "steps": "researcher > parts(coder | coder2) > reviewer"})
reset()
script["researcher"] = ["Two jobs:\n1. the parser\n2. the tests"]
out, _, job = run("halves", "fix vibe")
c1, c2 = user_text(asked("coder")[0]), user_text(asked("coder2")[0])
check("each branch gets its own numbered part, and only it",
      "— your part of this job —\n1. the parser" in c1 and "the tests" not in c1
      and "2. the tests" in c2, (c1, c2))
r = user_text(asked("reviewer")[0])
check("…and what goes on is the parts in order, each under its branch",
      r.index("## part 1 — coder") < r.index("## part 2 — coder2"), r)
check("no planner when the step before wrote the parts", asked("planner") == [])
flows.save({"name": "split", "steps": "parts(coder | coder2)"})
reset()
script["planner"] = ["1. alpha\n2. beta\n3. gamma"]
out, _, job = run("split", "build three things")
check("first in a line, a planner writes the parts — with no tools",
      len(asked("planner")) == 1 and not tools_of(asked("planner")[0])
      and "into 2 parts" in user_text(asked("planner")[0]))
check("more parts than branches: the first branch takes 1 and 3",
      "## parts 1, 3 — coder" in out.text and "## part 2 — coder2" in out.text, out.text)
check("the planner is a step of the run", [k["agent"] for k in jobs.children(job)][0] == "planner")

# ─────────────────────────────────────────────────────────────────────────────
print("8. turns")
flows.save({"name": "rota", "steps": "turns(researcher | writer)"})
f = flows.load("rota")
check("preview says branch 1 is next", "turns: branch 1 of 2 is next" in flows.preview(f, "x"))
who = []
for _ in range(3):
    reset()
    out, _, job = run("rota", "go")
    who.append(out.text.split("(")[0])
check("each run goes to the next branch, round again", who == ["researcher", "writer", "researcher"],
      who)
check("…and preview knows it is the writer's turn", "turns: branch 2 of 2 is next"
      in flows.preview(f, "x"))
check("the branch taken is in the log", events(job, "turns")[0][1].startswith("branch 1 of 2"))

# ─────────────────────────────────────────────────────────────────────────────
print("9. loop")
flows.save({"name": "draft", "steps": "loop(writer > reviewer, 3)"})
reset()
script["writer"] = ["draft one", "draft two"]
script["reviewer"] = ["Too long.", "Good now.\nAPPROVED"]
out, _, job = run("draft", "a note to the landlord")
check("it ends on APPROVED, with the draft that was approved",
      out.text == "draft two" and len(asked("writer")) == 2, out)
w2 = user_text(asked("writer")[1])
check("the second draft is asked with the first and the review of it",
      "— your last version —\ndraft one" in w2 and "— reviewer said —\nToo long." in w2, w2)
check("the reviewer is told how to end it", "say APPROVED on a line of its own"
      in user_text(asked("reviewer")[0]))
check("…and the log says which pass", ("loop", "approved on pass 2") in events(job))
reset()
script["writer"] = ["d1", "d2", "d3"]
script["reviewer"] = ["no", "no", "no"]
out, _, job = run("draft", "x")
check("not approved: the last draft, after its passes",
      out.text == "d3" and len(asked("reviewer")) == 3
      and ("loop", "not approved after 3 passes") in events(job), out)
flows.save({"name": "polish", "steps": "loop(writer, 2)"})
reset()
script["writer"] = ["v1", "v2"]
out, _, _ = run("polish", "x")
check("one step: it redrafts its own last version",
      out.text == "v2" and "— your last version —\nv1" in user_text(asked("writer")[1]), out)

# ─────────────────────────────────────────────────────────────────────────────
print("10. hand-offs")
flows.save({"name": "publish", "steps": "reviewer"})
flows.save({"name": "make", "steps": "writer > @publish"})
reset()
out, _, job = run("make", "a post")
check("the next flow runs with this one's answer", out.text == "reviewer(writer(a post))", out)
nxt = [r for r in jobs.recent(5, flow="publish")][0]
check("…as a run of its own, after this one",
      nxt["origin"] == "handoff" and nxt["parent"] == job and jobs.get(job)["status"] == "done"
      and jobs.get(job)["result"] == "writer(a post)")
flows.remove("publish")
reset()
out, _, job = run("make", "a post")
check("a flow that is gone keeps this one's answer, and says it was not handed on",
      out.status == "done" and out.text == "writer(a post)" and "not handed to publish" in out.why,
      out)
flows.remove("make")

# ─────────────────────────────────────────────────────────────────────────────
print("11. money")
flows.save({"name": "dear", "steps": "researcher > writer > reviewer", "budget": "0.50"})
reset()
COST["each"] = 0.30
out, _, job = run("dear", "x")
check("the limit is checked before each step: the third never starts",
      out.status == "stopped" and "stopped before reviewer" in out.why
      and asked("reviewer") == [], out)
check("…and what was finished comes back", out.text == "writer(researcher(x))", out)
check("the run is stopped in jobs.db, with every step's cost under it",
      jobs.get(job)["status"] == "stopped" and abs(spend.job_total(job) - 0.60) < 1e-6,
      spend.job_total(job))
COST["each"] = 0.0

# ─────────────────────────────────────────────────────────────────────────────
print("12. the gate")
note = SCRATCH / "home" / "note.txt"
flows.save({"name": "build", "steps": "coder > writer"})
reset()
script["coder"] = [answer("", call("write_file", {"path": str(note), "content": "hi"})), "wrote it"]
q = []
out, pieces, job = run("build", "write the note", confirm=lambda n, a: q.append((n, a)) or True)
check("a step's write asks the person, naming the member",
      q and q[0][0] == "write_file" and q[0][1].get("crew") == "coder" and note.read_text() == "hi", q)
check("its own records come up, under its name", "coder › write_file" in starts(pieces))
note.unlink()
reset()
script["coder"] = [answer("", call("write_file", {"path": str(note), "content": "hi"})), "did not"]
out, _, _ = run("build", "write the note", confirm=lambda n, a: False)
check("a no is not written, and the answer says what was declined",
      not note.exists() and "declined" in out.why and "coder" in out.why, out)
flows.save({"name": "twin", "steps": "each(coder | coder2)"})
reset()
for who in ("coder", "coder2"):
    script[who] = [answer("", call("write_file", {"path": str(SCRATCH / f"{who}.txt"), "content": "x"})),
                   "done"]
inside = {"now": 0, "max": 0}


def slow_yes(n, a):
    inside["now"] += 1
    inside["max"] = max(inside["max"], inside["now"])
    time.sleep(0.4)
    inside["now"] -= 1
    return True


out, _, _ = run("twin", "write both", confirm=slow_yes)
check("questions from branches at once are asked one at a time",
      inside["max"] == 1 and (SCRATCH / "coder.txt").exists() and (SCRATCH / "coder2.txt").exists(),
      inside)
reset()
out, _, _ = run("build", "write the note", mode=modes.PLAN, confirm=lambda n, a: True)
check("a PLAN run offers its steps no writing tool",
      "write_file" not in tools_of(asked("coder")[0]) and "read_file" in tools_of(asked("coder")[0]))

# ─────────────────────────────────────────────────────────────────────────────
print("13. run_flow from a turn")
m = overseer()
m.active_mode = modes.AGENT
names = [t["function"]["name"] for t in m._tools_for_turn()]
check("AGENT: offered, with the flows as an enum", "run_flow" in names)
sch = next(t for t in m._tools_for_turn() if t["function"]["name"] == "run_flow")["function"]
check("…each described", "line" in sch["parameters"]["properties"]["flow"]["enum"]
      and "- line: find, then write" in sch["description"])
m.active_mode = modes.PLAN
check("PLAN: offered", "run_flow" in [t["function"]["name"] for t in m._tools_for_turn()])
m.active_mode = modes.ASK
check("ASK: not", not m._tools_for_turn())
mem = crew.load("coder")
check("a member is never offered it",
      "run_flow" not in [t["function"]["name"] for t in crew.tools_for(mem, modes.AGENT, __import__("vibe.tools").tools.TOOL_SCHEMAS)])
reset()
script["overseer"] = [answer("", call("run_flow", {"flow": "line", "task": "what is in Downloads?"})),
                      "The workflow says: done."]
m = overseer()
pieces = list(m.chat("run the line flow on my downloads"))
res = [x for _, b in seen if _ == "overseer" for x in b["messages"] if x.get("role") == "tool"]
check("the assistant runs it, and reads its answer",
      res and res[-1]["content"].startswith("The line workflow answered:\nwriter(researcher(what is in Downloads?))"),
      res[-1]["content"] if res else seen)
turn = m.job
fj = [r for r in jobs.recent(20, flow="line") if r["parent"] == turn]
check("the run is the turn's child job, its steps the run's",
      fj and fj[0]["id"] == f"{turn}.1"
      and [k["id"] for k in jobs.children(fj[0]["id"])] == [f"{turn}.1.1", f"{turn}.1.2"])
check("its records come up in the turn", "line › researcher" in starts(pieces))
g = flows.tool(type("M", (), {"member": {"name": "x"}})(), {"flow": "line", "task": "x"})
try:
    next(g)
    told = None
except StopIteration as s_:
    told = s_.value
check("a member calling it is told no, and nothing runs",
      told and told.startswith("Error: a crew member cannot run a workflow"), told)

# ─────────────────────────────────────────────────────────────────────────────
print("14. vibe run --flow, routines, the chat app")
reset()
buf = io.StringIO()
rc = runner.run("what is in Downloads?", flow="line", out=buf, notify=False, confirm=lambda n, a: True)
check("vibe run --flow: the answer, exit 0", rc == 0 and buf.getvalue().strip()
      == "writer(researcher(what is in Downloads?))", buf.getvalue())
row = jobs.recent(1)[0] if jobs.recent(1)[0]["flow"] else [r for r in jobs.recent(10) if r["flow"] == "line"][0]
check("…a job with its flow, finished once", row["flow"] == "line" and row["status"] == "done")
buf = io.StringIO()
rc = runner.run("x", flow="nosuch", out=buf, notify=False, confirm=lambda n, a: True)
check("no such flow: failed, and says how to list them", rc != 0 and "vibe flow" in buf.getvalue(),
      buf.getvalue())
r = routines.save({"name": "nightly", "schedule": "daily", "task": "tidy up", "flow": "line"})
check("a routine takes a flow", routines.load("nightly")["flow"] == "line")
for bad, why in (({"flow": "nosuch"}, "no flow"), ({"flow": "line", "agent": "writer"}, "not both")):
    try:
        routines.save({"name": "bad", "schedule": "daily", "task": "x", **bad})
        check(f"a routine refuses {why}", False)
    except routines.RoutineError as e:
        check(f"a routine refuses {why}", why in str(e), e)
reset()
from vibe import routine_cli  # noqa: E402
with contextlib.redirect_stdout(io.StringIO()):
    rc = routine_cli.verb_run(["--routine", "nightly", "--no-notify"])
last = [r for r in jobs.recent(10) if r["routine"] == "nightly"][0]
check("…and runs it", rc == 0 and last["flow"] == "line"
      and last["result"] == "writer(researcher(tidy up))", dict(last))


class Stub:
    name, title, prefix = "telegram", "Telegram", "/"

    def __init__(self):
        self.sent = []

    def send(self, chat, text, buttons=None, reply_to=0, mono=False):
        self.sent.append(text)
        return len(self.sent)

    def typing(self, chat):
        pass


OWNER = 5005
channel.save({"owners": [{"id": OWNER, "chat": OWNER, "name": "p"}]}) if hasattr(channel, "save") else None
real_load = channel.load
channel.load = lambda: dict(real_load(), owners=[{"id": OWNER, "chat": OWNER, "name": "p"}])
spawned = []
stub = Stub()
d = channeld.Daemon(stub, spawn=lambda job: spawned.append(job) or "")
ev = {"type": "message", "private": True, "chat": OWNER, "user": OWNER, "name": "p"}
d.on_message(dict(ev, text="@line what is in Downloads?"))
sp = channel.spool_take(spawned[-1]) if spawned else {}
check("@flow task in the chat app runs the flow", sp.get("flow") == "line"
      and sp.get("task") == "what is in Downloads?" and not sp.get("agent"), sp)
d.on_message(dict(ev, text="@writer a note"))
sp = channel.spool_take(spawned[-1])
check("@member is still the member's", sp.get("agent") == "writer" and not sp.get("flow"), sp)
d.on_message(dict(ev, text="@nobody do it"))
check("@nobody names the crew and the workflows", "Workflows: " in stub.sent[-1]
      and "line" in stub.sent[-1], stub.sent[-1])
d.on_message(dict(ev, text="/flows"))
check("/flows lists them", "@line — find, then write" in stub.sent[-1], stub.sent[-1])
check("/flows is in the menu", any(c[0] == "flows" for c in channeld.COMMANDS))
channel.load = real_load

# ─────────────────────────────────────────────────────────────────────────────
print("15. the CLI and the window")
env = dict(os.environ, PYTHONPATH=str(ROOT))


def cli(*args, inp=None):
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "flow", *args],
                       capture_output=True, text=True, env=env, timeout=120,
                       stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


rc, out = cli()
check("vibe flow lists them", rc == 0 and "line" in out and "researcher > writer" in out, out)
rc, out = cli("add", "second", "--preset", "second-opinion")
check("vibe flow add --preset", rc == 0 and flows.load("second")["steps"]
      == "each(researcher | reviewer) > writer", out)
rc, out = cli("add", "second", "researcher")
check("a name that is taken needs --replace", rc == 1 and "--replace" in out, out)
rc, out = cli("add", "quick", "researcher > writer", "--budget", "0.25", "--description", "fast")
check("vibe flow add NAME STEPS --budget --description",
      rc == 0 and flows.load("quick")["budget"] == 0.25, out)
rc, out = cli("add", "oops", "researcher > nobody")
check("…and says what is wrong", rc == 1 and "vibe crew add nobody" in out, out)
rc, out = cli("set", "quick", "--steps", "loop(writer > reviewer, 2)", "--budget=")
check("vibe flow set: new steps, and an empty value clears",
      rc == 0 and flows.load("quick")["steps"] == "loop(writer > reviewer, 2)"
      and flows.load("quick")["budget"] is None, out)
rc, out = cli("show", "line")
check("vibe flow show: steps, drawn, and its last runs",
      rc == 0 and "1. researcher" in out and "2. writer" in out and "last runs" in out, out)
rc, out = cli("preview", "sort", "fix the bug in my script")
check("vibe flow preview: the lane a task would take, and nothing run",
      rc == 0 and "the code lane" in out and "coder" in out and "Nothing was run" in out, out)
rc, out = cli("presets")
check("vibe flow presets", rc == 0 and all(p in out for p in flows.PRESETS), out)
reset()
rc, out = cli("run", "line", "what", "is", "here?")
check("vibe flow run", rc == 0 and "writer(researcher(what is here?))" in out, out)
rc, out = cli("rm", "quick")
check("vibe flow rm", rc == 0 and flows.load("quick") is None, out)
rc, out = cli("bogus", "x")
check("an unknown verb prints the usage", rc == 2 and "usage: vibe flow" in out, out)
r = subprocess.run([sys.executable, str(ROOT / "main.py"), "jobs"], capture_output=True,
                   text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
check("vibe jobs names a flow run", "flow line" in r.stdout, r.stdout)
fid = [x for x in jobs.recent(30) if x["flow"] == "line" and "." not in x["id"]][0]["id"]
r = subprocess.run([sys.executable, str(ROOT / "main.py"), "jobs", "show", fid[:8]],
                   capture_output=True, text=True, env=env, timeout=60, stdin=subprocess.DEVNULL)
check("vibe jobs show: the flow, and its steps", "(flow line)" in r.stdout and "  steps" in r.stdout
      and "researcher" in r.stdout, r.stdout)

wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
check("the window's /flow is the CLI's", serve.Server._SLASH.get("flow") is flow_cli.verb_flow
      and "flow" in serve.Server._SHELL_SPLIT)
check("/flow run NAME <task> is read as a run",
      serve.Server._flow_run('/flow run line "what is here?" now') == ("line", "what is here? now")
      and serve.Server._flow_run("/flow run line") is None and serve.Server._flow_run("/flow") is None)
reset()
eng.mode = modes.AGENT
eng._run_turn("/flow run line what is here?")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
said = "".join(serve.dec(r[1]) for r in recs if r[0] == "T")
xs = [serve.dec(r[1]) for r in recs if r[0] == "X" and len(r) > 1 and r[1]]
check("in the window it is a turn: its steps show, then its answer",
      "line › researcher" in xs and said.startswith("writer(researcher(what is here?))")
      and recs[-1][0] == "E", (xs, said))
reset()
script["overseer"] = ["Here it is, shorter: the researcher found it and the writer wrote it."]
wire_out.seek(0)
wire_out.truncate()
eng._run_turn("make that shorter")
last_req = asked("overseer")[0]["messages"]       # the turn's first request
check("the next turn has the run and its answer in the conversation",
      any(m.get("role") == "assistant" and m.get("content") == "writer(researcher(what is here?))"
          for m in last_req)
      and any("The line workflow was run on this" in (m.get("content") or "") for m in last_req),
      [(m.get("role"), str(m.get("content"))[:60]) for m in last_req])
wire_out.seek(0)
wire_out.truncate()
eng._run_turn("/flow")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
check("/flow on its own lists them", any(r[0] == "X" and "researcher > writer" in serve.dec(r[2])
                                         for r in recs if len(r) > 2), recs)

# ─────────────────────────────────────────────────────────────────────────────
print("16. watching a run, and the editor")
from vibe import flow_view  # noqa: E402


def watched(name, task, model=None):
    """conduct() with a watcher: (Out, events)."""
    evs = []
    m = model or overseer()
    m.flow_watch = evs.append
    out, _, _ = run(name, task, model=m)
    return out, evs


def node_of(lay, nid):
    return next((n for n in lay["nodes"] if n["id"] == nid), None)


def paths_ok(evs):
    """Every path a run reported is a box (or a frame) of the picture it was
    sent at the start: the property the window's drawing rests on."""
    lays, bad = {}, []
    for e in evs:
        if e["ev"] == "start":
            lays[e["run"]] = e["layout"]
            continue
        lay = lays.get(e["run"])
        if lay is None:
            bad.append(("no start", e))
            continue
        ids = {n["id"] for n in lay["nodes"]} | {f["id"] for f in lay["frames"]}
        if "at" in e and e["at"] not in ids:
            bad.append(("at", e))
        # `to` is a lane's label, or a branch: the boxes under it.
        if "to" in e and e["to"] not in ids and not any(i.startswith(e["to"] + ".") for i in ids):
            bad.append(("to", e))
        if e["ev"] == "step" and e.get("who"):
            n = node_of(lay, e["at"])
            if n is None or n["kind"] != "step" or n["who"] != e["who"]:
                bad.append(("who", e))
    return bad


def steps_of(evs, state=None):
    return [(e["at"], e.get("who")) for e in evs
            if e["ev"] == "step" and (state is None or e["state"] == state)]


shapes = {
    "w-line": "researcher > writer > reviewer",
    "w-route": "route(code: coder, \"invoice, receipt\": writer, else: researcher) > reviewer",
    "w-each": "each(researcher | coder > reviewer) > writer",
    "w-parts": "researcher > parts(coder | coder2) > reviewer",
    "w-plan": "parts(coder | coder2)",
    "w-turns": "turns(researcher | writer > reviewer)",
    "w-loop": "loop(writer > reviewer, 3)",
    "w-solo": "loop(writer, 2)",
    "w-deep": "loop(each(researcher | coder), 2) > route(code: coder, else: writer)",
    "w-hand": "researcher > @w-line",
}
for n, line in shapes.items():
    flows.save({"name": n, "steps": line})

for n in shapes:
    reset()
    script["researcher"] = ["1. the first half\n2. the second half"]
    script["reviewer"] = ["change the ending", "APPROVED"]
    script["planner"] = ["1. one part\n2. another part"]
    out, evs = watched(n, "fix the bug in the code")
    bad = paths_ok(evs)
    check(f"{n}: every path the run reported is a box in its picture",
          not bad and out.status == "done", bad or out)
    check(f"{n}: it starts with the picture and ends with how it went",
          evs and evs[0]["ev"] == "start" and evs[0]["layout"]["nodes"]
          and evs[-1]["ev"] == "end" and evs[-1]["status"] == "done", [e["ev"] for e in evs])
    worked = steps_of(evs, "working")
    done = steps_of(evs, "done")
    check(f"{n}: each step is working before it is done, and every one finishes",
          sorted(worked) == sorted(done)
          and all(evs.index(next(e for e in evs if e["ev"] == "step" and e["state"] == "working"
                                 and (e["at"], e["who"]) == w)) <
                  evs.index(next(e for e in evs if e["ev"] == "step" and e["state"] == "done"
                                 and (e["at"], e["who"]) == w)) for w in set(worked)),
          (worked, done))

reset()
out, evs = watched("w-route", "please fix the bug in this code")
lane = next(e for e in evs if e["ev"] == "lane")
check("route: the lane it took, by the id of its label", lane["to"] == "0.0.0"
      and node_of(evs[0]["layout"], "0.0.0")["kind"] == "lane"
      and ("0.0.0.0", "coder") in steps_of(evs, "done")
      and not any(a.startswith(("0.0.1.", "0.0.2.")) for a, _ in steps_of(evs)), evs)
reset()
script["reviewer"] = ["change the ending", "APPROVED"]
out, evs = watched("w-loop", "write it")
check("loop: each pass, and the pass it was approved on",
      [(e["n"], e["of"]) for e in evs if e["ev"] == "pass"] == [(1, 3), (2, 3)]
      and [e["n"] for e in evs if e["ev"] == "approved"] == [2]
      and steps_of(evs, "working") == [("0.0.0", "writer"), ("0.0.1", "reviewer")] * 2, evs)
reset()
script["planner"] = ["1. one part\n2. another part"]
out, evs = watched("w-plan", "two things")
check("parts with nothing numbered: the planner, then the parts",
      [e.get("state") for e in evs if e["ev"] == "plan"] == ["working", "done"]
      and any(e["ev"] == "parts" and e["n"] == 2 and e["branches"] == 2 for e in evs), evs)
reset()
_, e1 = watched("w-turns", "one")
_, e2 = watched("w-turns", "two")
t1 = next(e for e in e1 if e["ev"] == "turn")
t2 = next(e for e in e2 if e["ev"] == "turn")
check("turns: whose turn it is, a different branch the next run",
      t1["to"] != t2["to"] and {t1["to"], t2["to"]} == {"0.0.0", "0.0.1"}, (t1, t2))
reset()
out, evs = watched("w-hand", "pass it on")
starts_ = [e for e in evs if e["ev"] == "start"]
check("a hand-off: the next flow starts as a run of its own, with its own picture",
      [s["flow"] for s in starts_] == ["w-hand", "w-line"] and starts_[1]["chain"] == ["w-hand"]
      and starts_[0]["run"] != starts_[1]["run"]
      and next(e for e in evs if e["ev"] == "end" and e["run"] == starts_[0]["run"])["handoff"]
      == "w-line" and not paths_ok(evs), [(e["ev"], e.get("flow")) for e in evs])

# ⛔ The reason this is not read off the TOOL_START records: branches at once
# hold theirs back until a whole step is done, so the picture would show both
# finished and never either working.
reset()
script["researcher"] = [(1.0, "found A")]
script["reviewer"] = [(1.0, "found B")]
flows.save({"name": "w-both", "steps": "each(researcher | reviewer) > writer"})
out, evs = watched("w-both", "look")
first_done = next(i for i, e in enumerate(evs) if e["ev"] == "step" and e["state"] == "done")
working_before = {e["at"] for e in evs[:first_done] if e["ev"] == "step" and e["state"] == "working"}
check("branches at once are each shown working while the other is",
      working_before == {"0.0.0.0", "0.0.1.0"} and active["max"] >= 2, (working_before, evs))
flows.save({"name": "w-slow", "steps": "each(researcher | reviewer)", "wait": 1})
flows._MINUTE = 1.0
reset()
script["reviewer"] = [(4, "too late")]
out, evs = watched("w-slow", "look")
check("a branch past the wait is shown left out",
      any(e["ev"] == "left" and e["at"] == "0.0.1" for e in evs) and evs[-1]["partial"], evs)
flows._MINUTE = 60
time.sleep(3.5)


def broken_watch(ev):
    raise RuntimeError("the window went away")


reset()
m = overseer()
m.flow_watch = broken_watch
out, _, _ = run("w-line", "keep going", model=m)
check("a watcher that fails does not stop the run",
      out.status == "done" and out.text == "reviewer(writer(researcher(keep going)))", out)

# The picture itself.
def overlap(a, b):
    return not (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"])


for n, line in shapes.items():
    lay = flow_view.layout(flows.parse(line), {})
    ns = lay["nodes"]
    clash = [(a["id"], b["id"]) for i, a in enumerate(ns) for b in ns[i + 1:] if overlap(a, b)]
    out_of = [x["id"] for x in ns + lay["frames"]
              if x["x"] < 0 or x["y"] < 0 or x["x"] + x["w"] > lay["w"] or x["y"] + x["h"] > lay["h"]]
    ids = {x["id"] for x in ns}
    loose = [e for e in lay["edges"] if e["from"] not in ids or e["to"] not in ids]
    outside = [(f["id"], x["id"]) for f in lay["frames"] for x in ns
               if x["id"].startswith(f["id"] + ".")
               and not (f["x"] <= x["x"] and x["x"] + x["w"] <= f["x"] + f["w"]
                        and f["y"] <= x["y"] and x["y"] + x["h"] <= f["y"] + f["h"])]
    check(f"{n}: no box on another, all inside the picture and their frames, every arrow joined",
          not clash and not out_of and not loose and not outside, (clash, out_of, loose, outside))
lay = flow_view.layout(flows.parse("researcher > ghost"))
check("a name nobody on the crew has is marked, with the others' roles and levels",
      node_of(lay, "0.1")["missing"] and not node_of(lay, "0.0")["missing"]
      and node_of(lay, "0.0")["role"] and node_of(lay, "0.0")["level"] >= 1, lay["nodes"])

# The window: W records as the run goes, and the editor's requests.
wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
eng.mode = modes.AGENT
reset()
eng._run_turn("/flow run w-line what is here?")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
ws = [json.loads(serve.dec(r[1])) for r in recs if r[0] == "W"]
check("in the window a run sends W records: its picture, its steps, how it went",
      ws and ws[0]["ev"] == "start" and ws[-1]["ev"] == "end" and not paths_ok(ws)
      and steps_of(ws, "done") == [("0.0", "researcher"), ("0.1", "writer"), ("0.2", "reviewer")]
      and recs[-1][0] == "E", [r[0] for r in recs])


def ed(req):
    wire_out.seek(0)
    wire_out.truncate()
    eng.command("flow " + urllib.parse.quote(json.dumps(req)))
    recs_ = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
    fs = [json.loads(serve.dec(r[1])) for r in recs_ if r[0] == "F"]
    return fs[-1] if fs else {}


import urllib.parse  # noqa: E402
r = ed({"op": "list"})
check("the editor's list: the crew with the assistant, the flows, the presets",
      {"researcher", "writer", "assistant"} <= {m["name"] for m in r["members"]}
      and "w-line" in {f["name"] for f in r["flows"]}
      and "draft-and-review" in {p["name"] for p in r["presets"]}, r)
r = ed({"op": "open", "name": "w-loop"})
check("open: the line, its picture, its settings",
      r["line"] == "loop(writer > reviewer, 3)" and r["layout"]["frames"][0]["kind"] == "loop"
      and r["wait"] == "10" and not r["error"], r)
r = ed({"op": "new", "preset": "second-opinion"})
check("new from a preset", r["line"] == "each(researcher | reviewer) > writer" and r["name"] == "", r)
L = "researcher > writer"
steps = [
    ({"op": "add", "at": "0.0", "who": "coder"}, "researcher > coder > writer", "0.1"),
    ({"op": "wrap", "at": "0.1", "how": "each"}, "researcher > each(coder | coder) > writer", "0.1"),
    ({"op": "set", "at": "0.1.1.0", "who": "coder2"}, "researcher > each(coder | coder2) > writer", "0.1.1.0"),
    ({"op": "branch", "at": "0.1", "who": "reviewer"},
     "researcher > each(coder | coder2 | reviewer) > writer", "0.1.2.0"),
    ({"op": "remove", "at": "0.1.0"}, "researcher > each(coder2 | reviewer) > writer", ""),
    ({"op": "remove", "at": "0.1.0.0"}, "researcher > reviewer > writer", ""),
    ({"op": "move", "at": "0.1", "by": 1}, "researcher > writer > reviewer", "0.2"),
    ({"op": "wrap", "at": "0.1", "how": "loop"}, "researcher > loop(writer, 3) > reviewer", "0.1"),
    ({"op": "add", "at": "0.1.0", "who": "reviewer"},
     "researcher > loop(writer > reviewer, 3) > reviewer", "0.1.1"),
    ({"op": "passes", "at": "0.1", "n": 2}, "researcher > loop(writer > reviewer, 2) > reviewer", "0.1"),
    ({"op": "unwrap", "at": "0.1"}, "researcher > writer > reviewer > reviewer", "0.1"),
    ({"op": "wrap", "at": "0.0", "how": "route"},
     "route(code: researcher, else: researcher) > writer > reviewer > reviewer", "0.0"),
    ({"op": "branch", "at": "0.0", "who": "coder"},
     "route(code: researcher, research: coder, else: researcher) > writer > reviewer > reviewer", "0.0.1"),
    ({"op": "lane", "at": "0.0.1", "words": "invoice, receipt"},
     'route(code: researcher, "invoice, receipt": coder, else: researcher) > writer > reviewer > reviewer',
     "0.0.1"),
    ({"op": "handoff", "flow": "w-line"},
     'route(code: researcher, "invoice, receipt": coder, else: researcher) > writer > reviewer > reviewer'
     " > @w-line", "0.4"),
    ({"op": "handoff", "flow": ""},
     'route(code: researcher, "invoice, receipt": coder, else: researcher) > writer > reviewer > reviewer',
     ""),
    ({"op": "remove", "at": "0.0.0"},
     'route("invoice, receipt": coder, else: researcher) > writer > reviewer > reviewer', ""),
    ({"op": "remove", "at": "0.0.0"}, "researcher > writer > reviewer > reviewer", ""),
]
ok, got = True, []
for op, want, sel in steps:
    r = ed({**op, "line": L})
    got.append((op["op"], r.get("line"), r.get("select"), r.get("error")))
    if r.get("line") != want or r.get("select") != sel or r.get("error"):
        ok = False
        break
    L = r["line"]
check("every change the editor makes, through the engine, in the window's own words",
      ok, got[-1] if got else got)
refusals = [
    ({"op": "passes", "at": "0", "n": 9, "line": "loop(writer, 3)"}, "choose a step"),
    ({"op": "passes", "at": "0.0", "n": 9, "line": "loop(writer, 3)"}, "1 to 5"),
    ({"op": "remove", "at": "0.0", "line": "writer"}, "at least one step"),
    ({"op": "remove", "at": "0.0.1", "line": "route(code: a, else: b)"}, "keeps its else"),
    ({"op": "lane", "at": "0.0.0", "words": "else", "line": "route(code: a, else: b)"}, "else is the lane"),
    ({"op": "add", "at": "0.1", "who": "x", "line": "a > @w-line"}, "hand-off"),
    ({"op": "line", "text": "a > (b", "line": "a"}, "expected"),
    ({"op": "add", "at": "0.0", "who": "Not A Name", "line": "a"}, "a-z"),
    ({"op": "wrap", "at": "0.0", "how": "spiral", "line": "a"}, "wrap it in"),
]
bad = []
for req, why in refusals:
    r = ed(req)
    if why.lower() not in r.get("error", "").lower() or r.get("line") != flows.render(flows.parse(req["line"])):
        bad.append((req, r.get("error"), r.get("line")))
check("a change that cannot be made is refused with flows' own reason, the line kept", not bad, bad)
r = ed({"op": "save", "name": "w-made", "line": "researcher > ghost"})
check("save checks the crew, as `vibe flow add` does", "ghost" in r["error"]
      and flows.load("w-made") is None, r)
r = ed({"op": "save", "name": "w-made", "line": "loop(writer > reviewer, 2)",
        "description": "drafted in the editor", "budget": "0.5", "wait": "15"})
f = flows.load("w-made")
check("save writes the flow, and opens it",
      r.get("saved") == "w-made" and f and f["steps"] == "loop(writer > reviewer, 2)"
      and f["description"] == "drafted in the editor" and f["budget"] == 0.5 and f["wait"] == 15
      and "w-made" in {x["name"] for x in r["flows"]}, (r.get("error"), f))
r = ed({"op": "save", "name": "Bad Name", "line": "writer"})
check("…and refuses a name the CLI would", "name" in r["error"], r)
wire_out.seek(0)
wire_out.truncate()
eng.command("flow %7Bnot json")
check("a request that is not JSON is answered, not fatal",
      '"error"' in serve.dec(wire_out.getvalue().split("\t", 1)[1]), wire_out.getvalue())

# ─────────────────────────────────────────────────────────────────────────────
print("17. jobs.db from vibe 47")
old_db = SCRATCH / "jobs47.db"
con = sqlite3.connect(old_db)
con.executescript("""CREATE TABLE jobs (id TEXT PRIMARY KEY, routine TEXT, task TEXT NOT NULL,
    provider TEXT, model TEXT, mode TEXT, status TEXT NOT NULL,
    started DATETIME DEFAULT (datetime('now','localtime')), ended DATETIME,
    result TEXT, error TEXT, pid INTEGER, agent TEXT, parent TEXT, origin TEXT);
    INSERT INTO jobs (id, task, status) VALUES ('old1', 'from before', 'done');""")
con.commit()
con.close()
os.environ["VIBE_JOBS_DB"] = str(old_db)
rows = jobs.recent(5)
check("a vibe 47 jobs.db gains `flow`, and its rows still read",
      len(rows) == 1 and rows[0]["task"] == "from before" and rows[0]["flow"] is None)

httpd.shutdown()
print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
