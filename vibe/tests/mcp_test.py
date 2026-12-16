"""MCP servers — vibe as an MCP client, against real servers built on the SDK.

  1. mcp.json: what an entry may be, 0600, an import from another client's
     config, an entry that does not read is left out.
  2. The names the model sees: mcp__<server>__<tool>, cut and tagged when a
     tool's own name is too long or has characters providers refuse.
  3. A stdio server: its tools in AGENT, the read-only ones in PLAN, none in
     ASK; the schema the model gets.
  4. Calls: text, an error, an unknown tool, a long result cut, an image, a
     call past its timeout, a tool whose name had to change.
  5. What the server is given: not vibe's API keys; its own env; its stderr
     in its own log.
  6. A server that cannot start: left out, and says why; the others still come.
  7. Changes to mcp.json: allow needs no reconnect, off takes the tools away,
     a new command reconnects.
  8. The gate: every MCP tool asks until allowed, by name or all.
  9. A whole turn on a fake provider: the tools offered, a yes runs the call
     and its result goes back, a no does not; PLAN offers only read-only.
     The local model gets what fits its context, and is told what did not.
 10. The crew: `mcp`, `mcp:<server>`, or nothing of MCP for a short list.
 11. A Streamable HTTP server that wants a header: refused without it, used
     with it; http:// only to this computer.
 12. The older SSE transport, and an OAuth sign-in against a real SDK
     authorization server: no browser unless `vibe mcp login`; the browser's
     round trip (read from the dry-run desktop log, so nothing opens); tokens
     in a 0600 file; an expired token refreshed in a NEW process; a server
     that forgot the sign-in says so and opens nothing; a waiting connection
     comes up once a sign-in happens; a refusal; logout and rm forget it.
 13. The CLI as separate processes, and the window's /mcp (which hides a
     header's value) — and without python-mcp, what to install.
 14. Closing stops the servers.

Needs python-mcp (exit 77 without it). Scratch everything.

Usage: mcp_test.py            (from the vibe source tree)
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time

try:
    import mcp  # noqa: F401
    import uvicorn  # noqa: F401
except ImportError:
    print("SKIP: python-mcp is not installed")
    sys.exit(77)

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-mcp-test-"))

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
os.environ["VIBE_BACKEND"] = "synapd"
(SCRATCH / "home").mkdir()
(SCRATCH / "run").mkdir(mode=0o700)

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg                # noqa: E402
from vibe import (chibi_bridge, crew, mcp_cli, mcp_host, modes,  # noqa: E402
                  secrets, serve)
from vibe.llm import VibeModel           # noqa: E402

secrets.keyring_get = lambda provider: ""
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None
mcp_host.CONNECT_WAIT = 30.0

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:400]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


# ── the fixture server ──────────────────────────────────────────────────────
LONG = "a_tool_whose_name_is_much_longer_than_any_provider_will_take_as_a_function"
SERVER = SCRATCH / "fixture_server.py"
SERVER.write_text(f'''
import os, sys, time
from mcp.server.mcpserver import MCPServer, Image
from mcp_types import ToolAnnotations
RO = ToolAnnotations(read_only_hint=True)
srv = MCPServer("fixture")

@srv.tool(annotations=RO)
def echo(text: str) -> str:
    """Say the text back."""
    return text

@srv.tool()
def write_note(path: str, text: str) -> str:
    """Write a note to a file."""
    with open(path, "w") as f:
        f.write(text)
    return "wrote " + path

@srv.tool()
def boom() -> str:
    """Always fails."""
    raise ValueError("it broke on purpose")

@srv.tool(annotations=RO)
def slow(seconds: float) -> str:
    """Sleeps."""
    time.sleep(seconds)
    return "done"

@srv.tool(annotations=RO)
def big() -> str:
    """A long answer."""
    return "y" * 30000

@srv.tool(annotations=RO)
def picture() -> Image:
    """A picture."""
    return Image(data=b"\\x89PNG" + b"0" * 96, format="png")

@srv.tool(annotations=RO)
def envkeys() -> str:
    """The environment's names."""
    return " ".join(sorted(os.environ))

@srv.tool(annotations=RO)
def pid() -> str:
    """Its process id."""
    return str(os.getpid())

@srv.tool(name="dotted.name")
def dotted() -> str:
    """A name with a dot."""
    return "dotted ok"

@srv.tool(name="{LONG}")
def long_one() -> str:
    """A long name."""
    return "long ok"

if __name__ == "__main__":
    if sys.argv[1:2] == ["http"]:
        import uvicorn
        port, key = int(sys.argv[2]), sys.argv[3]
        app = srv.streamable_http_app()

        async def gate(scope, receive, send):
            if scope["type"] == "http" and dict(scope["headers"]).get(b"x-test-key") != key.encode():
                await send({{"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]}})
                await send({{"type": "http.response.body", "body": b"no key"}})
                return
            await app(scope, receive, send)
        uvicorn.run(gate, host="127.0.0.1", port=port, log_level="error")
    else:
        print("fixture server starting", file=sys.stderr, flush=True)
        srv.run()
''')
PY = sys.executable


def stdio_entry(**kw):
    return {"command": PY, "args": [str(SERVER)], **kw}


# ── a fake OpenRouter ───────────────────────────────────────────────────────
seen = []
reply = {"next": []}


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
os.environ["OPENROUTER_API_KEY"] = "sk-or-test-must-not-leak"


def answer(text="", calls_=None):
    msg = {"role": "assistant", "content": text}
    if calls_:
        msg["tool_calls"] = calls_
    return {"model": "routed/model", "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 5}}


def call(name, args, cid="c1"):
    return [{"id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]


def names_of(schemas):
    return [s["function"]["name"] for s in schemas or []]


def out_of(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a)
    return rc, buf.getvalue()


H = mcp_host.host()

# ─────────────────────────────────────────────────────────────────────────────
print("1. mcp.json")
check("no servers to begin with", mcp_host.servers() == {}
      and mcp_host.schemas(modes.AGENT) == [])
for name, entry, why in (
        ("Bad Name", stdio_entry(), "a name with a space"),
        ("a__b", stdio_entry(), "a name with __ in it"),
        ("ok", {"args": ["x"]}, "no command and no url"),
        ("ok", {"command": "x", "args": "not a list"}, "args that are not a list"),
        ("ok", {"command": "x", "env": {"A": 1}}, "env that is not strings"),
        ("ok", {"url": "http://example.com/mcp"}, "plain http to another host"),
        ("ok", {"type": "websocket", "url": "wss://example.com/ws"}, "a transport vibe has not got"),
        ("ok", {"command": "x", "oauth": True}, "OAuth for a server on this computer"),
        ("ok", {"url": "https://example.com/mcp", "oauth": "yes"}, "oauth that is not true or settings"),
        ("ok", {"url": "https://example.com/mcp", "oauth": {"callback_port": 80}}, "a callback port below 1024"),
        ("ok", {"url": "https://example.com/mcp", "oauth": {"client_id": 5}}, "a client id that is not a string"),
        ("ok", {"url": "https://example.com/mcp", "headers": ["x"]}, "headers that are not a map"),
        ("ok", {"command": "x", "allow": "echo"}, "allow that is not a list"),
        ("ok", {"command": "x", "timeout": "soon"}, "a timeout that is not seconds")):
    try:
        mcp_host.put(name, entry)
        check(f"refused: {why}", False)
    except mcp_host.MCPConfigError:
        check(f"refused: {why}", True)
check("…and nothing was written for any of them", not mcp_host.config_path().exists())
mcp_host.put("fx", stdio_entry(env={"EXTRA_VAR": "given"}))
check("a good one is written, 0600",
      (mcp_host.config_path().stat().st_mode & 0o777) == 0o600 and "fx" in mcp_host.servers())
e = mcp_host.put("local", {"url": "http://localhost:9/mcp", "timeout": 99999})
check("http:// to localhost is allowed, and a timeout is held to the maximum",
      e["timeout"] == mcp_host.CALL_TIMEOUT_MAX)
mcp_host.remove("local")
c = mcp_host.load()
c["mcpServers"]["junk"] = "not an object"
c["mcpServers"]["half"] = {"note": "no command"}
mcp_host.save(c)
check("an entry that does not read is left out", sorted(mcp_host.servers()) == ["fx"])
c["mcpServers"].pop("junk")
c["mcpServers"].pop("half")
mcp_host.save(c)

# ─────────────────────────────────────────────────────────────────────────────
print("2. the names the model sees")
check("mcp__<server>__<tool>", mcp_host.exposed("fx", "echo") == "mcp__fx__echo")
for t in (LONG, "dotted.name", "weird name/with:stuff"):
    n = mcp_host.exposed("fx", t)
    check(f"{t[:20]!r} becomes a name every provider takes",
          len(n) <= 64 and all(ch.isalnum() or ch in "_-" for ch in n) and n.startswith("mcp__fx__"), n)
check("two long names do not collide",
      mcp_host.exposed("fx", LONG + "1") != mcp_host.exposed("fx", LONG + "2"))
check("server_of", mcp_host.server_of("mcp__fx__echo") == "fx" and mcp_host.server_of("bash") == "")

# ─────────────────────────────────────────────────────────────────────────────
print("3. a stdio server")
t0 = time.monotonic()
agent = mcp_host.schemas(modes.AGENT)
names = names_of(agent)
check("AGENT: every tool", {"mcp__fx__echo", "mcp__fx__write_note", "mcp__fx__boom",
                            "mcp__fx__big", "mcp__fx__picture"} <= set(names), names)
check(f"…and it connected in {time.monotonic() - t0:.1f} s", time.monotonic() - t0 < 30)
plan = names_of(mcp_host.schemas(modes.PLAN))
check("PLAN: only what the server calls read-only",
      "mcp__fx__echo" in plan and "mcp__fx__write_note" not in plan and "mcp__fx__boom" not in plan, plan)
check("ASK: none", mcp_host.schemas(modes.ASK) == [])
echo = next(s for s in agent if s["function"]["name"] == "mcp__fx__echo")["function"]
check("the description names its server", echo["description"] == "[fx] Say the text back.", echo)
check("the parameters are the server's schema, an object",
      echo["parameters"]["type"] == "object" and "text" in echo["parameters"]["properties"]
      and echo["parameters"].get("required") == ["text"], echo["parameters"])
conn1 = H._conns["fx"]
mcp_host.schemas(modes.AGENT)
check("a second turn uses the same connection", H._conns["fx"] is conn1)

# ─────────────────────────────────────────────────────────────────────────────
print("4. calls")
check("text", mcp_host.call("mcp__fx__echo", {"text": "hello there"}) == "hello there")
r = mcp_host.call("mcp__fx__boom", {})
check("an error says whose", r.startswith("Error from fx's boom:"), r)
r = mcp_host.call("mcp__fx__nosuch", {})
check("an unknown tool is an error", r.startswith("Error from fx's nosuch"), r)
r = mcp_host.call("mcp__nosrv__echo", {})
check("an unknown server is an error", r.startswith("Error: the MCP server nosrv"), r)
r = mcp_host.call("mcp__fx__big", {})
check("a long result is cut, and says so",
      len(r) < 30000 and r.endswith("more characters)") and r.startswith("y" * 100), r[-60:])
r = mcp_host.call("mcp__fx__picture", {})
check("an image is described, not pasted", r.startswith("[image: image/png, ") and "bytes]" in r, r)
r = mcp_host.call(mcp_host.exposed("fx", "dotted.name"), {})
check("a tool whose name had to change is still called by its own", r == "dotted ok", r)
r = mcp_host.call(mcp_host.exposed("fx", LONG), {})
check("…and a long one", r == "long ok", r)
mcp_host.update("fx", lambda e: e.__setitem__("timeout", 1))
t0 = time.monotonic()
r = mcp_host.call("mcp__fx__slow", {"seconds": 4})
check("a call past its timeout is an error, in about that time",
      r.startswith("Error") and time.monotonic() - t0 < 4, (r, time.monotonic() - t0))
mcp_host.update("fx", lambda e: e.pop("timeout"))
time.sleep(3.5)
r = mcp_host.call("mcp__fx__echo", {"text": "still here"})
check("…and the server is still there afterwards", r == "still here", r)

# ─────────────────────────────────────────────────────────────────────────────
print("5. what the server is given")
keys = mcp_host.call("mcp__fx__envkeys", {}).split()
check("not vibe's API keys", not any(k.endswith("_API_KEY") for k in keys), keys)
check("its own env, and HOME and PATH", {"EXTRA_VAR", "HOME", "PATH"} <= set(keys), keys)
log = mcp_host.log_path("fx")
check("its stderr goes to its own log",
      log.exists() and "fixture server starting" in log.read_text(), log)

# ─────────────────────────────────────────────────────────────────────────────
print("6. a server that cannot start")
mcp_host.put("gone", {"command": str(SCRATCH / "no-such-program")})
names = names_of(mcp_host.schemas(modes.AGENT))
check("left out, and the others still come",
      "mcp__fx__echo" in names and not any(n.startswith("mcp__gone__") for n in names), names)
check("it says why", "not installed" in H._conns["gone"].error, H._conns["gone"].error)
r = mcp_host.call("mcp__gone__x", {})
check("a call to it says it is not available", "not available" in r and "not installed" in r, r)
t0 = time.monotonic()
mcp_host.schemas(modes.AGENT)
check("the next turn does not wait for it again", time.monotonic() - t0 < 2)
mcp_host.remove("gone")

# ─────────────────────────────────────────────────────────────────────────────
print("7. changes to mcp.json")
mcp_host.update("fx", lambda e: e.__setitem__("allow", ["echo"]))
mcp_host.schemas(modes.AGENT)
check("allow needs no reconnect", H._conns["fx"] is conn1)
mcp_host.update("fx", lambda e: e.__setitem__("disabled", True))
check("off takes its tools away", mcp_host.schemas(modes.AGENT) == [] and "fx" not in H._conns)
mcp_host.update("fx", lambda e: e.pop("disabled"))
check("on brings them back", "mcp__fx__echo" in names_of(mcp_host.schemas(modes.AGENT)))
conn2 = H._conns["fx"]
mcp_host.update("fx", lambda e: e.__setitem__("env", {"EXTRA_VAR": "changed"}))
mcp_host.schemas(modes.AGENT)
check("a changed env reconnects", H._conns["fx"] is not conn2 and H._conns["fx"].live())

# ─────────────────────────────────────────────────────────────────────────────
print("8. the gate")
model = VibeModel.__new__(VibeModel)
model.member = None
asked = []
model.confirm_tool = lambda n, a: asked.append(n) or True
mcp_host.update("fx", lambda e: e.pop("allow", None))
model._gate("mcp__fx__echo", {"text": "x"})
check("an MCP tool asks first", asked == ["mcp__fx__echo"], asked)
mcp_host.update("fx", lambda e: e.__setitem__("allow", ["echo"]))
asked.clear()
model._gate("mcp__fx__echo", {"text": "x"})
model._gate("mcp__fx__write_note", {})
check("allowed by name: that one runs, the rest still ask", asked == ["mcp__fx__write_note"], asked)
mcp_host.update("fx", lambda e: e.__setitem__("allow", ["*"]))
asked.clear()
model._gate("mcp__fx__write_note", {})
model._gate(mcp_host.exposed("fx", LONG), {})
check("allowed all: none ask", asked == [], asked)
model.confirm_tool = lambda n, a: (_ for _ in ()).throw(RuntimeError("dialog broke"))
mcp_host.update("fx", lambda e: e.pop("allow"))
check("a broken dialog is a no", model._gate("mcp__fx__write_note", {}) is False)

# ─────────────────────────────────────────────────────────────────────────────
print("9. a whole turn")
cfg.BACKEND = "openrouter"
answers = []
m = VibeModel()
m.mode = modes.AGENT
m.confirm_tool = lambda n, a: answers.append((n, a)) or True
note = SCRATCH / "note.txt"
seen.clear()
reply["next"] = [answer("", call("mcp__fx__write_note", {"path": str(note), "text": "from the model"})),
                 answer("Written.")]
pieces = list(m.chat("write a note"))
check("the turn offers the server's tools beside vibe's own",
      {"mcp__fx__write_note", "mcp__fx__echo", "read_file"} <= set(names_of(seen[0].get("tools"))),
      names_of(seen[0].get("tools")))
check("it asked first, naming the tool", answers and answers[0][0] == "mcp__fx__write_note", answers)
check("a yes runs it", note.exists() and note.read_text() == "from the model")
tool_msgs = [x for x in seen[1]["messages"] if x.get("role") == "tool"]
check("its result goes back to the model", tool_msgs and tool_msgs[-1]["content"] == f"wrote {note}",
      tool_msgs)
check("and the model's answer is the turn's", "Written." in "".join(p for p in pieces if not p.startswith("\x00")))
note.unlink()
m.confirm_tool = lambda n, a: False
reply["next"] = [answer("", call("mcp__fx__write_note", {"path": str(note), "text": "no"})),
                 answer("Not done.")]
seen.clear()
list(m.chat("write a note"))
check("a no does not run it", not note.exists())
check("…and the model is told", any("[skipped" in (x.get("content") or "")
                                    for x in seen[1]["messages"] if x.get("role") == "tool"))
m.mode = modes.PLAN
reply["next"] = [answer("1. Read it.")]
seen.clear()
list(m.chat("plan how to write a note"))
offered = names_of(seen[0].get("tools"))
check("PLAN offers the read-only MCP tools and no other",
      "mcp__fx__echo" in offered and "mcp__fx__write_note" not in offered, offered)
m.mode = modes.ASK
reply["next"] = [answer("An answer.")]
seen.clear()
list(m.chat("what is MCP?"))
check("ASK offers none", not any(n.startswith("mcp__") for n in names_of(seen[0].get("tools"))))

loc = VibeModel.__new__(VibeModel)
loc.member = None
loc.active_mode = modes.AGENT
cfg.BACKEND = "synapd"
loc._ADDED_SHARE = 0.01                  # ~330 characters: room for two or three
kept = names_of(loc._added_tools())
every = names_of(mcp_host.schemas(modes.AGENT))
check("the local model: what does not fit its context is left out",
      0 < len(kept) < len(every), (len(kept), len(every)))
check("…and the next turn says so, once",
      loc._tools_note.startswith(f"{len(every) - len(kept)} of your MCP tools are left out"),
      loc._tools_note)
loc._tools_note = ""
loc._added_tools()
check("…not again while the same ones are out", loc._tools_note == "")
cfg.BACKEND = "openrouter"
check("a cloud backend gets them all", len(names_of(loc._added_tools())) == len(every))

# ─────────────────────────────────────────────────────────────────────────────
print("10. the crew")
ext = mcp_host.schemas(modes.AGENT)


def member_tools(tools_):
    mem = {"name": "x", "role": "r"}
    if tools_ is not None:
        mem["tools"] = tools_
    return names_of(crew.tools_for(mem, modes.AGENT, __import__("vibe.tools").tools.TOOL_SCHEMAS, ext))


check("a member with no list gets the server's tools", "mcp__fx__echo" in member_tools(None))
check("a short list gets none", not any(n.startswith("mcp__") for n in member_tools(["read_file"])))
check("`mcp` gets every server's", "mcp__fx__echo" in member_tools(["read_file", "mcp"]))
check("`mcp:fx` gets fx's", "mcp__fx__write_note" in member_tools(["mcp:fx"]))
check("`mcp:other` does not", not any(n.startswith("mcp__") for n in member_tools(["mcp:other"])))
saved = crew.save({"name": "tooler", "role": "uses the server", "tools": "read_file,mcp:fx"})
check("crew add --tools takes mcp:<server>", saved["tools"] == ["mcp:fx", "read_file"], saved)
try:
    crew.save({"name": "tooler2", "role": "r", "tools": "mcp:nosuch"})
    check("…and refuses a server that is not there", False)
except crew.CrewError:
    check("…and refuses a server that is not there", True)
crew.remove("tooler")

# ─────────────────────────────────────────────────────────────────────────────
print("11. a Streamable HTTP server")
with socket.socket() as s_:
    s_.bind(("127.0.0.1", 0))
    port = s_.getsockname()[1]
web = subprocess.Popen([PY, str(SERVER), "http", str(port), "k-123"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(100):
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 0.2):
        break
    time.sleep(0.1)
url = f"http://127.0.0.1:{port}/mcp"
mcp_host.put("web", {"url": url})
c = H.conn("web", mcp_host.servers()["web"])
check("without its header: not connected, and says why",
      not c.live() and c.error, c.error)
mcp_host.put("web", {"url": url, "headers": {"X-Test-Key": "k-123"}})
names = names_of(mcp_host.schemas(modes.AGENT))
check("with it: its tools", "mcp__web__echo" in names, names)
check("…and a call", mcp_host.call("mcp__web__echo", {"text": "over http"}) == "over http")
mcp_host.remove("web")
mcp_host.schemas(modes.AGENT)
web.terminate()
web.wait(10)

# ─────────────────────────────────────────────────────────────────────────────
print("12. the older SSE transport, and an OAuth sign-in")
from vibe import mcp_oauth  # noqa: E402

e = mcp_host.put("old", {"type": "sse", "url": "https://example.com/sse"})
check("an SSE server is taken", mcp_host.transport(e) == "sse")
e = mcp_host.put("cc", {"type": "http", "url": "https://example.com/mcp",
                        "oauth": {"clientId": "abc", "callbackPort": 9999}})
check("…and Claude Code's OAuth keys", mcp_oauth.settings(e) == {
    "client_id": "abc", "client_secret": None, "scope": None, "callback_port": 9999},
    mcp_oauth.settings(e))
mcp_host.remove("old")
mcp_host.remove("cc")


def free_port():
    with socket.socket() as s_:
        s_.bind(("127.0.0.1", 0))
        return s_.getsockname()[1]


def up(port):
    for _ in range(100):
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 0.2):
            return True
        time.sleep(0.1)
    return False


# The older transport: the same fixture tools, over sse_app().
SSE_SERVER = SCRATCH / "sse_server.py"
SSE_SERVER.write_text(f"""
import sys
sys.path.insert(0, {str(SCRATCH)!r})
from fixture_server import srv
import uvicorn
uvicorn.run(srv.sse_app(), host="127.0.0.1", port=int(sys.argv[1]), log_level="error")
""")
sport = free_port()
sse = subprocess.Popen([PY, str(SSE_SERVER), str(sport)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
up(sport)
rc, out = out_of(mcp_cli.verb_mcp, ["add", "old", "--url", f"http://127.0.0.1:{sport}/sse", "--sse"])
check("vibe mcp add --sse: connected", rc == 0 and "connected:" in out, out)
check("…and the list says SSE", "(SSE)" in out_of(mcp_cli.verb_mcp, [])[1])
names = names_of(mcp_host.schemas(modes.AGENT))
check("its tools are offered", "mcp__old__echo" in names, names)
check("…and a call goes over it", mcp_host.call("mcp__old__echo", {"text": "over sse"}) == "over sse")
rc, out = out_of(mcp_cli.verb_mcp, ["add", "old2", "--url", f"http://127.0.0.1:{sport}/sse"])
check("the same URL as Streamable HTTP: not connected, and told to use --sse",
      "--sse" in out and "did not connect" in out, out)
mcp_host.remove("old")
mcp_host.remove("old2")
mcp_host.schemas(modes.AGENT)
sse.terminate()
sse.wait(10)

# An MCP server that is its own authorization server (the SDK's), handing out
# tokens that last LIFE seconds, rotating refresh tokens, approving at once.
OAUTH_SERVER = SCRATCH / "oauth_server.py"
OAUTH_SERVER.write_text('''
import secrets as _s, sys, time, warnings
warnings.simplefilter("ignore")
from mcp.server.mcpserver import MCPServer
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, RefreshToken,
                                      construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.shared.auth import OAuthToken

port, life = int(sys.argv[1]), int(sys.argv[2])
base = f"http://127.0.0.1:{port}"


class P:
    def __init__(self):
        self.clients, self.codes, self.access, self.refresh = {}, {}, {}, {}

    async def get_client(self, cid):
        return self.clients.get(cid)

    async def register_client(self, info):
        self.clients[info.client_id] = info
        print("REGISTER", flush=True)

    async def authorize(self, client, params):
        code = _s.token_urlsafe(24)
        self.codes[code] = AuthorizationCode(
            code=code, scopes=params.scopes or [], expires_at=time.time() + 300,
            client_id=client.client_id, code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource)
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, code):
        return self.codes.get(code)

    def _issue(self, cid, scopes, resource):
        a, r = "at-" + _s.token_urlsafe(16), "rt-" + _s.token_urlsafe(16)
        self.access[a] = AccessToken(token=a, client_id=cid, scopes=scopes,
                                     expires_at=int(time.time()) + life, resource=resource)
        self.refresh[r] = RefreshToken(token=r, client_id=cid, scopes=scopes, resource=resource)
        print("ISSUE", flush=True)
        return OAuthToken(access_token=a, expires_in=life, refresh_token=r,
                          scope=" ".join(scopes) or None)

    async def exchange_authorization_code(self, client, code):
        self.codes.pop(code.code, None)
        return self._issue(client.client_id, code.scopes, code.resource)

    async def load_refresh_token(self, client, rt):
        return self.refresh.get(rt)

    async def exchange_refresh_token(self, client, rt, scopes):
        self.refresh.pop(rt.token, None)
        print("REFRESH", flush=True)
        return self._issue(client.client_id, scopes or rt.scopes, rt.resource)

    async def load_access_token(self, token):
        a = self.access.get(token)
        if a and a.expires_at and a.expires_at < time.time():
            return None
        return a

    async def revoke_token(self, token):
        pass


srv = MCPServer("signin", auth_server_provider=P(), auth=AuthSettings(
    issuer_url=base, resource_server_url=f"{base}/mcp", validate_token_resource=True,
    client_registration_options=ClientRegistrationOptions(enabled=True)))


@srv.tool()
def whoami() -> str:
    """Says it worked."""
    return "signed-in ok"


import uvicorn
uvicorn.run(srv.streamable_http_app(), host="127.0.0.1", port=port, log_level="error")
''')
DESK = SCRATCH / "desktop.log"


def oauth_server(port, life):
    log = open(SCRATCH / f"oauth-{port}.log", "a")
    p = subprocess.Popen([PY, str(OAUTH_SERVER), str(port), str(life)],
                         stdout=log, stderr=subprocess.STDOUT)
    up(port)
    return p


def said(port):
    return (SCRATCH / f"oauth-{port}.log").read_text()


def opened():
    try:
        return [json.loads(x) for x in DESK.read_text().splitlines() if x.strip()]
    except OSError:
        return []


def browser(n_before):
    """What a person does in the browser: load the address vibe asked
    xdg-open to show, which the fixture approves and sends back."""
    import urllib.request
    for _ in range(300):
        got = opened()
        if len(got) > n_before:
            with contextlib.suppress(Exception):
                urllib.request.urlopen(got[-1][-1], timeout=10).read()
            return
        time.sleep(0.05)


def signing_in(fn, n_before, *a):
    th = threading.Thread(target=fn, args=(n_before,), daemon=True)
    th.start()
    r = out_of(*a)
    th.join(30)
    return r


os.environ["VIBE_DESKTOP_LOG"] = str(DESK)
oport, cport = free_port(), free_port()
osrv = oauth_server(oport, 4)
ourl = f"http://127.0.0.1:{oport}/mcp"
rc, out = out_of(mcp_cli.verb_mcp, ["add", "signin", "--url", ourl, "--oauth"])
check("vibe mcp add --oauth: added, and told to sign in",
      rc == 0 and "vibe mcp login signin" in out, out)
mcp_host.update("signin", lambda x: x.__setitem__("oauth", {"callback_port": cport}))
c = H.conn("signin", mcp_host.servers()["signin"])
check("before a sign-in: not connected, waiting for one",
      not c.live() and c.needs_login and "vibe mcp login signin" in c.error, c.error)
check("…and no browser was opened for it", opened() == [], opened())
check("…and nothing was asked of the server (it never registered vibe)",
      "REGISTER" not in said(oport), said(oport))
rc, out = out_of(mcp_cli.verb_mcp, [])
check("the list says not signed in", "not signed in" in out, out)
names = names_of(mcp_host.schemas(modes.AGENT))
check("…and a turn is offered none of its tools", not any("signin" in n for n in names), names)

rc, out = signing_in(browser, 0, mcp_cli.verb_mcp, ["login", "signin"])
check("vibe mcp login: the browser's round trip, signed in",
      rc == 0 and "signed in to signin" in out, out)
check("…the browser was asked to show the server's /authorize, with PKCE",
      len(opened()) == 1 and opened()[0][0] == "xdg-open"
      and f"127.0.0.1:{oport}/authorize?" in opened()[0][1]
      and "code_challenge_method=S256" in opened()[0][1], opened())
check("…the redirect came to 127.0.0.1 on the callback port",
      f"redirect_uri=http%3A%2F%2F127.0.0.1%3A{cport}%2Fcallback" in opened()[0][1])
check("…vibe registered itself once, and got a token",
      said(oport).count("REGISTER") == 1 and said(oport).count("ISSUE") == 1, said(oport))
kf = cfg.key_path("mcp-signin-oauth")
kept = json.loads(kf.read_text())
check("the tokens are kept in a 0600 file, with the time they came",
      (kf.stat().st_mode & 0o777) == 0o600 and kept["tokens"]["access_token"]
      and kept["tokens"]["refresh_token"] and kept["issued"] > 0, oct(kf.stat().st_mode))
names = names_of(mcp_host.schemas(modes.AGENT))
check("the waiting connection comes up by itself after the sign-in",
      "mcp__signin__whoami" in names, names)
check("…and a call goes through", mcp_host.call("mcp__signin__whoami", {}) == "signed-in ok")
rc, out = out_of(mcp_cli.verb_mcp, [])
check("the list says signed in", " signed in" in out and "not signed in" not in out, out)

time.sleep(5)        # past the 4-second life: the token kept has expired
env1 = dict(os.environ, PYTHONPATH=str(ROOT))
r = subprocess.run([PY, str(ROOT / "main.py"), "mcp", "tools", "signin"],
                   capture_output=True, text=True, env=env1, timeout=120)
check("a NEW process with an expired token refreshes it — no new sign-in",
      r.returncode == 0 and "whoami" in r.stdout and said(oport).count("REFRESH") == 1,
      r.stdout + r.stderr + said(oport))
check("…the refreshed token was written back",
      json.loads(kf.read_text())["tokens"]["access_token"] != kept["tokens"]["access_token"])
check("…and no browser was opened", len(opened()) == 1, opened())

# The server restarts, and has forgotten every token and client.
osrv.terminate()
osrv.wait(10)
osrv = oauth_server(oport, 4)
time.sleep(5)
r = subprocess.run([PY, str(ROOT / "main.py"), "mcp", "tools", "signin"],
                   capture_output=True, text=True, env=env1, timeout=120)
check("a server that forgot the sign-in: not connected, told to sign in again",
      r.returncode == 1 and "vibe mcp login signin" in r.stdout, r.stdout + r.stderr)
check("…and still no browser opened by anything but `vibe mcp login`",
      len(opened()) == 1, opened())

rc, out = out_of(mcp_cli.verb_mcp, ["logout", "signin"])
check("vibe mcp logout: forgets it", rc == 0 and not kf.exists()
      and not mcp_oauth.signed_in("signin"), out)
rc, out = signing_in(browser, 1, mcp_cli.verb_mcp, ["login", "signin"])
check("…and signing in again registers afresh with the server that forgot",
      rc == 0 and said(oport).count("REGISTER") == 2, out + said(oport))


def refuse(n_before):
    """The person says no: the authorization server sends back an error."""
    import urllib.parse
    import urllib.request
    for _ in range(300):
        got = opened()
        if len(got) > n_before:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(got[-1][-1]).query)
            with contextlib.suppress(Exception):
                urllib.request.urlopen(
                    f"http://127.0.0.1:{cport}/callback?error=access_denied&error_description="
                    f"the+person+said+no&state={q['state'][0]}", timeout=10).read()
            return
        time.sleep(0.05)


mcp_oauth.logout("signin")
rc, out = signing_in(refuse, len(opened()), mcp_cli.verb_mcp, ["login", "signin"])
check("a sign-in refused in the browser: not signed in, and says why",
      rc == 1 and "refused" in out and "the person said no" in out, out)
saved_wait = mcp_oauth.LOGIN_WAIT
mcp_oauth.LOGIN_WAIT = 1
rc, out = out_of(mcp_cli.verb_mcp, ["login", "signin"])
mcp_oauth.LOGIN_WAIT = saved_wait
check("nobody comes back from the browser: it gives up and says so",
      rc == 1 and "nobody came back" in out, out)

# Without "oauth" in its entry, a 401 says what to do.
mcp_host.put("plain", {"url": ourl})
c = H.conn("plain", mcp_host.servers()["plain"])
check("a server that answers 401: told it may sign in with OAuth",
      not c.live() and "vibe mcp login plain" in c.error, c.error)
mcp_host.remove("plain")

# The window: the address shows at once, as a note; a secret is never read
# from the window's own pipe.
wbuf = io.StringIO()
srvw = serve.Server(serve.Wire(wbuf))
th = threading.Thread(target=browser, args=(len(opened()),), daemon=True)
th.start()
srvw._slash("/mcp login signin")
th.join(30)
recs = [ln.split("\t") for ln in wbuf.getvalue().splitlines()]
tags = [r_[0] for r_ in recs]
check("the window's /mcp login: the address as a note, then the result",
      "N" in tags and "X" in tags and tags.index("N") < tags.index("X")
      and "/authorize" in serve.dec(recs[tags.index("N")][1])
      and "signed in to signin" in serve.dec(recs[tags.index("X")][2]), recs)
wbuf.seek(0)
wbuf.truncate(0)
srvw._slash("/mcp add z --url https://example.com/mcp --client-id a --client-secret")
check("…and /mcp add --client-secret is sent to a terminal",
      "A" in [ln.split("\t")[0] for ln in wbuf.getvalue().splitlines()]
      and "z" not in mcp_host.servers(), wbuf.getvalue())

r = subprocess.run([PY, str(ROOT / "main.py"), "mcp", "add", "reg", "--url", ourl,
                    "--client-id", "my-app", "--client-secret"],
                   input="s3cret-value\n", capture_output=True, text=True, env=env1, timeout=120)
e = mcp_host.servers().get("reg") or {}
check("vibe mcp add --client-id --client-secret: the secret read from stdin, not argv",
      (e.get("oauth") or {}).get("client_id") == "my-app"
      and (e.get("oauth") or {}).get("client_secret") == "s3cret-value", r.stdout + r.stderr)
check("…and the list shows neither", "s3cret" not in out_of(mcp_cli.verb_mcp, [])[1])
mcp_host.remove("reg")

rc, out = out_of(mcp_cli.verb_mcp, ["rm", "signin"])
check("vibe mcp rm forgets its sign-in too", rc == 0 and not kf.exists(), out)
mcp_host.schemas(modes.AGENT)
osrv.terminate()
osrv.wait(10)
os.environ["VIBE_DESKTOP_LOG"] = os.devnull

# ─────────────────────────────────────────────────────────────────────────────
print("13. the CLI")
env = dict(os.environ, PYTHONPATH=str(ROOT))
env.pop("OPENROUTER_API_KEY", None)


def cli(*args):
    r = subprocess.run([PY, str(ROOT / "main.py"), "mcp", *args],
                       capture_output=True, text=True, env=env, timeout=120)
    return r.returncode, r.stdout + r.stderr


rc, out = cli("add", "cli1", "--env", "TOKEN=hunter2", "--", PY, str(SERVER))
check("vibe mcp add NAME -- COMMAND: added, and connected", rc == 0 and "connected:" in out
      and "tools" in out, out)
rc, out = cli()
check("vibe mcp lists them, env names and not values",
      rc == 0 and "cli1" in out and "TOKEN" in out and "hunter2" not in out, out)
rc, out = cli("add", "cli1", "--", PY, str(SERVER))
check("a name that is taken is refused without --replace", rc == 1 and "--replace" in out, out)
rc, out = cli("add", "web2", "--url", "https://example.invalid/mcp", "--header", "Authorization: Bearer s3cret")
check("vibe mcp add NAME --url: added even when it cannot connect, and says why",
      rc == 0 and "did not connect" in out and "s3cret" not in out, out)
check("…its header kept", mcp_host.servers()["web2"]["headers"] == {"Authorization": "Bearer s3cret"})
rc, out = cli("add", "both", "--url", "https://x.invalid/mcp", "--", "cmd")
check("a command and a url: refused", rc == 1 and "not both" in out, out)
rc, out = cli("add", "x", "--bogus", "1")
check("an unknown option: refused", rc == 1 and "unknown option" in out, out)
rc, out = cli("tools", "cli1")
check("vibe mcp tools: each tool, read-only and asks marked",
      rc == 0 and "echo" in out and "read-only" in out and "asks" in out, out)
rc, out = cli("allow", "cli1", "echo", "pid")
check("vibe mcp allow NAME TOOL...", rc == 0 and mcp_host.servers()["cli1"]["allow"] == ["echo", "pid"], out)
rc, out = cli("ask", "cli1", "pid")
check("vibe mcp ask NAME TOOL", rc == 0 and mcp_host.servers()["cli1"]["allow"] == ["echo"], out)
rc, out = cli("allow", "cli1", "--all")
check("vibe mcp allow --all", rc == 0 and mcp_host.servers()["cli1"]["allow"] == ["*"], out)
rc, out = cli("ask", "cli1", "echo")
check("…and ask for one of them then says how", rc == 1 and "--all" in out, out)
rc, out = cli("ask", "cli1", "--all")
check("vibe mcp ask --all", rc == 0 and "allow" not in mcp_host.servers()["cli1"], out)
rc, out = cli("off", "cli1")
check("vibe mcp off", rc == 0 and mcp_host.servers()["cli1"].get("disabled") is True, out)
rc, out = cli("on", "cli1")
check("vibe mcp on", rc == 0 and "disabled" not in mcp_host.servers()["cli1"], out)
rc, out = cli("timeout", "cli1", "120")
check("vibe mcp timeout", rc == 0 and mcp_host.servers()["cli1"]["timeout"] == 120, out)
rc, out = cli("log", "cli1")
check("vibe mcp log", rc == 0 and "fixture server starting" in out, out)
imp = SCRATCH / "claude_desktop_config.json"
imp.write_text(json.dumps({"mcpServers": {
    "imported": {"command": PY, "args": [str(SERVER)]},
    "Bad Name": {"command": "x"},
    "cli1": {"command": "other"}}}))
rc, out = cli("import", str(imp))
check("vibe mcp import: the good one, and why the others were not",
      rc == 0 and "imported 1 server" in out and "Bad Name: skipped" in out
      and "cli1: skipped" in out and "imported" in mcp_host.servers(), out)
check("…a server that is there already is left as it was",
      mcp_host.servers()["cli1"]["command"] == PY)
rc, out = cli("import", str(imp), "cli1", "--replace")
check("…unless --replace, and only the one named",
      rc == 0 and mcp_host.servers()["cli1"]["command"] == "other", out)
imp.write_text(json.dumps({"servers": {"vscode-style": {"type": "stdio", "command": PY}}}))
rc, out = cli("import", str(imp))
check("a VS Code style \"servers\" object", rc == 0 and "vscode-style" in mcp_host.servers(), out)
imp.write_text("{}")
rc, out = cli("import", str(imp))
check("a file with no servers says so", rc == 1 and "no servers" in out, out)
for n in ("cli1", "web2", "imported", "vscode-style"):
    cli("rm", n)
rc, out = cli("rm", "cli1")
check("vibe mcp rm, and rm of what is gone", rc == 1 and "no server" in out
      and sorted(mcp_host.servers()) == ["fx"], out)
r = subprocess.run([PY, "-c", "import sys, runpy; sys.modules['mcp'] = None; "
                    f"sys.argv = ['vibe', 'mcp', 'tools', 'fx']; runpy.run_path({str(ROOT / 'main.py')!r}, run_name='__main__')"],
                   capture_output=True, text=True, env=env, timeout=60)
check("without python-mcp: what to install", r.returncode == 1 and "python-mcp" in r.stdout, r.stdout + r.stderr)

rc, out = out_of(mcp_cli.verb_mcp, ["tools", "fx"])
check("the window's /mcp is the same function", rc == 0 and "echo" in out, out)
check("…and is in the window's slash table",
      serve.Server._SLASH.get("mcp") is mcp_cli.verb_mcp and "mcp" in serve.Server._SHELL_SPLIT)
shown = serve._hide_mcp_values('add gh --url https://x/mcp --header "Authorization: Bearer abc123"')
check("…which shows a header's name, not its value",
      "Authorization" in shown and "abc123" not in shown, shown)
shown = serve._hide_mcp_values("add fs --env API_KEY=sk-123 -- npx -y pkg")
check("…nor an env value", "API_KEY" in shown and "sk-123" not in shown and "npx -y pkg" in shown, shown)

# ─────────────────────────────────────────────────────────────────────────────
print("14. closing")
pid = int(mcp_host.call("mcp__fx__pid", {}))
H.close()


def alive(p):
    try:
        os.kill(p, 0)
    except ProcessLookupError:
        return False
    st = pathlib.Path(f"/proc/{p}/stat")
    return st.exists() and st.read_text().split(")")[-1].split()[0] != "Z"


for _ in range(50):
    if not alive(pid):
        break
    time.sleep(0.1)
check("close() stops the servers", not alive(pid), pid)

print(f"\n{npass} passed, {nfail} failed")
import shutil  # noqa: E402
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
