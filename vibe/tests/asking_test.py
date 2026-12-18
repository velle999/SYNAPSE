"""An ask says what it wants, and how long it has — vibe/asking.py and the
window engine's C records. No network but a fake provider.

  1. The sentence, for every tool that asks first, an MCP tool and any other.
  2. The window: the C record carries the seconds left and the sentence; an
     answer runs or refuses the tool; no answer in time is a no, and the
     window is told (C id "" timeout).
  3. A run that finished with actions declined says which ones, in those
     words: its chat-app reply and report ("failures" reports it too), `vibe
     jobs`, `vibe jobs show`, and the station chibi reads.

Usage: asking_test.py            (from the vibe source tree)
"""
import http.server
import io
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-asking-test-"))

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

sys.path.insert(0, str(ROOT))
os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg                # noqa: E402
from vibe import asking, chibi_bridge, modes, secrets, serve  # noqa: E402

secrets.keyring_get = lambda provider: ""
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


# ─────────────────────────────────────────────────────────────────────────────
print("1. the sentence")
HOME = os.environ["HOME"]
(pathlib.Path(HOME) / "there.md").write_text("old\n")
for name, args, want in (
        ("bash", {"command": "ls -la   ~/Music"}, "Run a command: ls -la ~/Music"),
        ("write_file", {"path": f"{HOME}/new.md", "content": "a\nb\nc\n"}, "Create ~/new.md (3 lines)"),
        ("write_file", {"path": f"{HOME}/there.md", "content": "one line"}, "Replace ~/there.md (1 line)"),
        ("write_file", {"path": "/etc/hosts.new", "content": ""}, "Create /etc/hosts.new (0 lines)"),
        ("edit_file", {"path": f"{HOME}/x.py", "old_string": "a", "new_string": "b\nc"},
         "Edit ~/x.py: change 1 line to 2 lines"),
        ("move_file", {"source": f"{HOME}/a", "dest": f"{HOME}/b/a"}, "Move ~/a to ~/b/a"),
        ("desktop_setting", {"key": "night_light", "value": "on"}, "Change a setting: night_light to on"),
        ("desktop_action", {"action": "lock"}, "On the desktop: lock"),
        ("desktop_action", {"action": "workspace", "arg": "3"}, "On the desktop: workspace 3"),
        ("desktop_open", {"target": "firefox"}, "Open firefox"),
        ("play_music", {"query": "lo-fi"}, "Play music: lo-fi"),
        ("todo_add", {"content": "buy milk"}, "Add a to-do: buy milk"),
        ("todo_complete", {"id": 4}, "Tick off to-do 4"),
        ("habit_check", {"id": 2}, "Check off habit 2"),
        ("pomodoro_start", {"task": "write", "minutes": 25}, "Start a focus timer of 25 min: write"),
        ("pomodoro_stop", {}, "Stop the focus timer"),
        ("mcp__github__create_issue", {"title": "x"}, "Use create_issue from the MCP server github"),
        ("market_quote", {"symbol": "AAPL"}, "Use market_quote: symbol=AAPL"),
        ("something_new", {}, "Use something_new"),
        ("bash", None, "Run a command: ")):
    got = asking.wants(name, args)
    check(f"{name}: {want!r}", got == want, got)
check("a long command is cut, with an ellipsis",
      asking.wants("bash", {"command": "x" * 500}).endswith("…")
      and len(asking.wants("bash", {"command": "x" * 500})) < 140)
check("the time left as m:ss", [asking.clock(s) for s in (300, 272.6, 7, -3)]
      == ["5:00", "4:32", "0:07", "0:00"])
from vibe.llm import VibeModel           # noqa: E402
from vibe.runner import DESKTOP_LAUNCHERS  # noqa: E402
plain = {n for n in set(VibeModel._CONFIRM_TOOLS) | set(DESKTOP_LAUNCHERS)
         if not asking.wants(n, {}).startswith(f"Use {n}")}
check("every tool the gate asks about has a sentence of its own, but one that only looks up a price",
      (set(VibeModel._CONFIRM_TOOLS) | set(DESKTOP_LAUNCHERS)) - plain == {"market_quote"},
      (set(VibeModel._CONFIRM_TOOLS) | set(DESKTOP_LAUNCHERS)) - plain)

# ─────────────────────────────────────────────────────────────────────────────
print("2. the window")
script = []


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        nxt = script.pop(0) if script else "Done."
        msg = {"role": "assistant", "content": nxt if isinstance(nxt, str) else ""}
        if not isinstance(nxt, str):
            msg["tool_calls"] = [{"id": "c1", "type": "function", "function": {
                "name": nxt[0], "arguments": json.dumps(nxt[1])}}]
        out = json.dumps({"model": "m", "choices": [{"message": msg, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 5, "completion_tokens": 5}}).encode()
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


class Wire:
    """The engine's records, as they are written, for a test to wait on."""
    def __init__(self):
        self.buf, self.lock = io.StringIO(), threading.Lock()

    def write(self, s):
        with self.lock:
            self.buf.write(s)

    def flush(self):
        pass

    def recs(self):
        with self.lock:
            return [ln.split("\t") for ln in self.buf.getvalue().splitlines()]


def wait_for(pred, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        hit = pred()
        if hit:
            return hit
        time.sleep(0.05)
    return None


target = pathlib.Path(HOME) / "made.md"
w = Wire()
eng = serve.Server(serve.Wire(w))
eng.mode = modes.AGENT
script[:] = [("write_file", {"path": str(target), "content": "hello\nworld\n"}), "Wrote it."]
t = threading.Thread(target=eng._run_turn, args=("write made.md",), daemon=True)
t.start()
c = wait_for(lambda: next((r for r in w.recs() if r[0] == "C"), None))
f = [serve.dec(x) for x in c[1:]] if c else []
check("the C record: id, tool, arguments, the seconds it waits, what it wants",
      len(f) == 5 and f[1] == "write_file" and json.loads(f[2])["path"] == str(target)
      and f[3] == str(asking.WINDOW_SECONDS) and f[4] == "Create ~/made.md (2 lines)", f)
eng.answer_confirm(f[0], True)
t.join(10)
check("allowed: it ran", target.read_text() == "hello\nworld\n")
check("…and no timeout was said", not [r for r in w.recs() if r[0] == "C" and len(r) > 2
                                       and serve.dec(r[2]) == ""])

asking.WINDOW_SECONDS = 1
w2 = Wire()
eng2 = serve.Server(serve.Wire(w2))
eng2.mode = modes.AGENT
other = pathlib.Path(HOME) / "never.md"
script[:] = [("write_file", {"path": str(other), "content": "x"}), "It was not allowed, so I stopped."]
t0 = time.monotonic()
eng2._run_turn("write never.md")
took = time.monotonic() - t0
cs = [[serve.dec(x) for x in r[1:]] for r in w2.recs() if r[0] == "C"]
check("the ask says the seconds it was given", cs and cs[0][3] == "1", cs)
check("no answer in time: a no — nothing written", not other.exists())
check("…the window is told, under the same id", len(cs) == 2 and cs[1] == [cs[0][0], "", "timeout"], cs)
check("…and the turn went on, a second later, not five minutes", 0.9 <= took < 15, took)
check("…an answer that comes after is ignored", eng2.answer_confirm(cs[0][0], True) is None
      and not other.exists())

# ─────────────────────────────────────────────────────────────────────────────
print("3. what a run was not allowed")
import contextlib                         # noqa: E402
from vibe import channel, jobs, routine_cli, runner, station  # noqa: E402

jobs.create("r1", "tidy up", routine="tidy")
jobs.event("r1", "tool", "list_dir {}")
jobs.event("r1", "declined", 'bash {"command": "rm -rf ~/old"}')
jobs.event("r1", "approved", 'bash {"command": "ls"}')
jobs.event("r1", "declined", 'write_file {"path": "/tmp/n\u00e9w.md", "content": "' + "x\\n" * 300 + "…")
jobs.create("r1.1", "a part", parent="r1", agent="coder")
jobs.event("r1.1", "declined", 'move_file {"source": "a", "dest": "b"}')
jobs.finish("r1.1", "done", result="")
jobs.finish("r1", "done", result="Tidied what I could.")
jobs.create("r2", "fine", routine="tidy")
jobs.finish("r2", "done", result="All done.")
got = jobs.declined("r1")
check("its own and its crew's, oldest first, each in words",
      [d["says"] for d in got] == ["Run a command: rm -rf ~/old", "Create /tmp/néw.md", "Move a to b"]
      and [d["job"] for d in got] == ["r1", "r1", "r1.1"], [d["says"] for d in got])
check("…a body cut at 400 characters is not counted as if it were whole",
      "content" not in got[1]["args"] and "lines" not in got[1]["says"])
check("…what was allowed is not in it", all(d["tool"] != "bash" or "rm" in d["says"] for d in got))
check("a run with none: nothing", jobs.declined("r2") == [])
check("in lines, the first few and how many more", jobs.declined_line(got, keep=2)
      == "• Run a command: rm -rf ~/old\n• Create /tmp/néw.md\n• and 1 more")
check("one action, several actions", jobs.not_allowed(1) == "1 action not allowed"
      and jobs.not_allowed(3) == "3 actions not allowed")

reply = channel.reply_for("r1")
check("the chat app's reply names them, and where the rest is",
      "Tidied what I could.\n\nNot allowed:\n• Run a command: rm -rf ~/old\n• Create /tmp/néw.md"
      "\n• Move a to b" in reply and reply.rstrip().endswith("job r1"), reply)
check("…a run with none says nothing of it", "Not allowed" not in channel.reply_for("r2"))

sent = []
saved = (channel.reports, channel.configured, channel.say)
channel.configured = lambda: True
channel.say = lambda text, buttons=None: sent.append(text) or ""
for rep in ("failures", "all", "none"):
    channel.reports = lambda rep=rep: rep
    sent.clear()
    runner._report("tidy", "r1", "done")
    runner._report("tidy", "r2", "done")
    heads = [t.split("\n")[0] for t in sent]
    want = {"failures": ["Routine tidy — done, but 3 actions not allowed"],
            "all": ["Routine tidy — done, but 3 actions not allowed", "Routine tidy — done"],
            "none": []}[rep]
    check(f"reports {rep}: " + (", ".join(want) or "nothing"), heads == want, heads)
channel.reports, channel.configured, channel.say = saved

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    routine_cli.verb_jobs([])
lines = {ln.split()[0]: ln for ln in buf.getvalue().splitlines() if ln.strip()}
check("vibe jobs: a run that was not allowed some of it says how many",
      lines["r1"].endswith("[3 actions not allowed]") and "not allowed" not in lines["r2"],
      buf.getvalue())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    routine_cli.verb_jobs(["show", "r1"])
check("vibe jobs show: each of them, in words",
      "  not allowed (3)\n    • Run a command: rm -rf ~/old\n    • Create /tmp/néw.md\n"
      "    • Move a to b" in buf.getvalue(), buf.getvalue())
s = station.snapshot()
fin = {f["job"]: f for f in s["finished"]}
check("the station: how many, for chibi", fin["r1"]["declined"] == 3 and fin["r2"]["declined"] == 0,
      fin)

httpd.shutdown()
print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
