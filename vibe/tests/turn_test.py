"""One Agent-mode turn and its two retries — no network, no model.

The tool-shaped retry re-asks a turn that TALKED about a tool instead of
calling one; the code-shaped retry re-asks a short or narrating reply for a
fenced program. Both were written for a turn that has done nothing yet.

  1. After a real tool call, the reply is a report and is never retried:
     a listing after list_dir, an offer after it, a "Done." after write_file.
  2. After a real tool call, the unmistakable stall still is: "I'll use the
     `desktop_open` tool" with no call behind it — once.
  3. Before any tool, both retries work as they did: an invented listing is
     re-asked for a tool call; a short reply in Agent mode for a program.
  4. A code-shaped retry takes back ONLY this turn: every earlier turn is
     still in the conversation, and the stalled request is there once.

Usage: turn_test.py            (from the vibe source tree)
"""
import http.server
import json
import os
import pathlib
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-turn-test-"))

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
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "box").mkdir()
# ⚠ AN AUTO-SAVED PROGRAM LANDS IN THE WORKING DIRECTORY — the code-shaped
# retry's answer below is one — so this test works in its scratch.
os.chdir(SCRATCH)
(SCRATCH / "box" / "a.txt").write_text("a")

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import chibi_bridge, modes, secrets   # noqa: E402
from vibe import llm as _llm            # noqa: E402
from vibe.llm import VibeModel          # noqa: E402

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


seen = []
reply = {"next": []}


def answer(text="", calls_=None):
    msg = {"role": "assistant", "content": text}
    if calls_:
        msg["tool_calls"] = calls_
    return {"model": "routed/model",
            "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 5, "cost": 0}}


def call(name, args, cid="c1"):
    return [{"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(json.loads(self.rfile.read(n)))
        nxt = reply["next"].pop(0) if reply["next"] else answer("(no more replies)")
        out = json.dumps(nxt).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


httpd = http.server.HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{httpd.server_port}/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"


def model(confirm=None, code_retry=True):
    cfg.BACKEND = "openrouter"
    m = VibeModel()
    m.mode = modes.AGENT
    m.confirm_tool = confirm
    m.code_retry = code_retry
    return m


def turn(m, text, replies):
    seen.clear()
    reply["next"] = list(replies)
    pieces = list(m.chat(text))
    return pieces, sum(1 for p in pieces if p.startswith("\x00RETRY"))


BOX = str(SCRATCH / "box")
LIST = call("list_dir", {"path": BOX})


# ─────────────────────────────────────────────────────────────────────────────
print("1. after a real tool call, the reply is the answer")
for said in ("Here are the files in the box folder: a.txt.",
             "The box folder holds a.txt. Would you like me to open it?",
             "It holds a.txt — let me know if you want me to run `bash` on it.",
             "Done."):
    pieces, retries = turn(model(), "what is in the box?",
                           [answer("", LIST), answer(said)])
    check(f"no retry after list_dir: {said[:40]!r}",
          retries == 0 and len(seen) == 2, f"{retries} retries, {len(seen)} requests")

target = SCRATCH / "written.txt"
m = model(confirm=lambda name, args: True)
pieces, retries = turn(m, "write hi to the file",
                       [answer("", call("write_file", {"path": str(target), "content": "hi"})),
                        answer("Done.")])
check("a 'Done.' after write_file is not retried as a program",
      retries == 0 and len(seen) == 2 and target.read_text() == "hi",
      f"{retries} retries, {len(seen)} requests")
check("…and the turn is in the conversation as it happened",
      [x["role"] for x in m._messages[1:]] == ["user", "assistant", "tool", "assistant"],
      [x["role"] for x in m._messages])


# ─────────────────────────────────────────────────────────────────────────────
print("2. after a real tool call, a narrated next step is still caught")
pieces, retries = turn(model(), "open the file in the box",
                       [answer("", LIST),
                        answer("It holds a.txt. I'll use the `desktop_open` tool to open it."),
                        answer("", call("desktop_open", {"target": "no-such-thing-xyz"}, "c2")),
                        answer("It could not be opened.")])
check("'I'll use the `desktop_open` tool' with no call is re-asked, once",
      retries == 1 and len(seen) == 4, f"{retries} retries, {len(seen)} requests")
check("…and the re-ask forces a tool call",
      seen[2].get("tool_choice") not in (None, "auto"), seen[2].get("tool_choice"))
pieces, retries = turn(model(), "open the file in the box",
                       [answer("", LIST),
                        answer("**Tool result:** opened a.txt"),
                        answer("Opened.")])
check("a forged 'Tool result:' after a real call is re-asked",
      retries == 1, f"{retries} retries")
for said, want in (("I used `list_dir` and found a.txt.", False),
                   ("Let me know if you want me to run `bash` there.", False),
                   ("Now I'll call `desktop_open` on it.", True),
                   ("<tool_call> would go here", True)):
    check(f"the after-a-tool test on {said[:36]!r} is {want}",
          bool(_llm._TOOL_STALL_AFTER_RE.search(said)) == want)


# ─────────────────────────────────────────────────────────────────────────────
print("3. before any tool, both retries still work")
pieces, retries = turn(model(), "what is in the box?",
                       [answer("Here are the files in your box folder: a.txt, b.txt"),
                        answer("", LIST),
                        answer("It holds a.txt.")])
check("an invented listing with no tool call is re-asked for a call",
      retries == 1 and len(seen) == 3 and "list_dir" in [
          (p.split("\x00") + ["", ""])[2] for p in pieces if p.startswith("\x00TOOL_START")],
      f"{retries} retries, {len(seen)} requests")
pieces, retries = turn(model(), "write me a tiny game",
                       [answer("I'll write it."),
                        answer("```python\n# file: game.py\nprint('a game')\n" + "#" * 120 + "\n```")])
check("a short reply in Agent mode is still re-asked for a program",
      retries == 1 and len(seen) == 2, f"{retries} retries, {len(seen)} requests")
check("…with the tools off for that one request",
      not seen[1].get("tools"), list(seen[1]))
pieces, retries = turn(model(code_retry=False), "write me a tiny game",
                       [answer("I'll write it.")])
check("an unattended run (code_retry off) is never re-asked for a program",
      retries == 0 and len(seen) == 1)


# ─────────────────────────────────────────────────────────────────────────────
print("4. a code-shaped retry takes back only this turn")
m = model()
turn(m, "my name is Ada", [answer("Nice to meet you, Ada — what are we making?")])
pieces, retries = turn(m, "write me a tiny game",
                       [answer("Sure."),
                        answer("```python\n# file: game.py\nprint('a game')\n" + "#" * 120 + "\n```")])
retry_req = seen[1]["messages"] if len(seen) > 1 else []
users = [x.get("content") or "" for x in retry_req if x.get("role") == "user"]
check("the retry still carries the earlier turn",
      retries == 1 and any("my name is Ada" in u for u in users)
      and any("Nice to meet you, Ada" in (x.get("content") or "")
              for x in retry_req if x.get("role") == "assistant"),
      [(x.get("role"), (x.get("content") or "")[:30]) for x in retry_req])
check("…and the stalled request once, as the retry",
      sum("write me a tiny game" in u for u in users) == 1
      and "COMPLETE code" in users[-1], users)
check("…and the conversation afterwards still begins with Ada",
      any("my name is Ada" in (x.get("content") or "") for x in m._messages
          if x.get("role") == "user"))


httpd.shutdown()
print(f"\n{npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
