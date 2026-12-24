"""The providers, the spend ledger and the limits — with no network and no model.

  1. providers.py is the only list, and every name in it survives the
     launcher's reader, the window and `vibe key`.
  2. Settings come from the environment, then vibe.env, then the default.
  3. A cost is computed from Anthropic's table, reported by the provider, or
     set by the person — and is NEVER guessed.
  4. The ledger adds up, and the two limits stop the next paid request.
  5. compat_stream speaks the OpenAI shape to a local fake server, reports its
     usage, and believes a cost only from a provider known to report one.
  6. Claude Code runs with none of the person's Claude Code setup, from an
     empty directory, and its reported cost reaches the ledger.
  7. A whole agent turn on a paid backend writes the ledger and is STOPPED by
     the job limit before its next model call.
  8. The CLI verbs and the window's records.

Every file this touches is a scratch one: XDG_CONFIG_HOME, XDG_DATA_HOME,
VIBE_SPEND_DB and VIBE_DB are set before vibe is imported, every provider key
variable is cleared, and the keyring lookup is replaced — a test that found the
desktop's real key would send a real request.

Usage: providers_test.py            (from the vibe source tree)
"""
import http.server
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-providers-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_BACKEND"] = "synapd"
(SCRATCH / "run").mkdir(mode=0o700)

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import providers, spend, secrets, cloud, serve, modes   # noqa: E402

# ⛔ The keyring may hold the desktop's real keys.
secrets.keyring_get = lambda provider: ""

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{detail}]" if not cond and detail else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


def reset_ledger():
    p = pathlib.Path(os.environ["VIBE_SPEND_DB"])
    if p.exists():
        p.unlink()


def write_env(text):
    cfg.ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    cfg.ENV_FILE.write_text(text, encoding="utf-8")


print("1. one list")
names = providers.NAMES
check("names are unique", len(names) == len(set(names)))
check("every kind is one of four",
      all(p.kind in ("local", "anthropic", "compat", "cli")
          for p in providers.PROVIDERS.values()))
import re                                # noqa: E402
check("every name survives the launcher's VIBE_BACKEND reader ([A-Za-z_])",
      all(re.fullmatch(r"[A-Za-z_]+", n) for n in names))
check("every compat provider has a host and a key variable",
      all(p.host and p.key_env for p in providers.PROVIDERS.values()
          if p.kind == "compat"))
check("every paid provider says where its cost comes from",
      all(p.cost in ("reported", "table", "priced")
          for p in providers.PROVIDERS.values() if p.kind != "local"))
check("the StarNet set is all here",
      {"openrouter", "anthropic", "openai", "claude_code", "gemini", "grok",
       "kimi", "mistral", "deepseek", "groq", "ollama"} <= set(names))
check("Claude's default is Opus 5.6, until a model is chosen",
      providers.PROVIDERS["anthropic"].model == "claude-opus-5-6"
      and cfg.env_set("VIBE_ANTHROPIC_MODEL", "claude-sonnet-5-6") == ""
      and providers.model("anthropic") == "claude-sonnet-5-6"
      and cfg.env_set("VIBE_ANTHROPIC_MODEL", "") == ""
      and providers.model("anthropic") == "claude-opus-5-6", providers.model("anthropic"))
# By prefix it would find an older family's row, and bill at that one's rate.
check("…and the default has a price row of its own",
      providers.PROVIDERS["anthropic"].model in spend.ANTHROPIC_PRICES)
check("aliases resolve: claude-code, xai, moonshot",
      (providers.resolve("claude-code"), providers.resolve("xai"),
       providers.resolve("moonshot")) == ("claude_code", "grok", "kimi"))
check("an unknown name resolves to nothing", providers.resolve("nope") == "")
check("keys are for keyed providers only — not local, not Claude Code",
      "claude_code" not in providers.keyed() and "synapd" not in providers.keyed()
      and "openrouter" in providers.keyed())
check("Claude Code counts as remote (the words leave the machine)",
      providers.is_remote("claude_code") and not providers.is_remote("ollama"))

qml = (ROOT / "data" / "vibe.qml").read_text(encoding="utf-8")
check("the window draws the engine's list, not one of its own",
      "model: root.providerList" in qml
      and '["synapd", "ollama", "anthropic", "openai"]' not in qml)
srcs = "".join((ROOT / "vibe" / f).read_text(encoding="utf-8")
               for f in ("serve.py", "llm.py"))
check("no backend tuple is written out in serve.py or llm.py",
      '("anthropic", "openai")' not in srcs
      and '"synapd", "ollama", "llama_cpp", "anthropic", "openai"' not in srcs)


print("2. settings: environment, then vibe.env, then the default")
write_env("VIBE_GROQ_MODEL=from-file\nVIBE_GEMINI_MODEL=bad id with spaces\n")
check("vibe.env sets a model", providers.model("groq") == "from-file")
os.environ["VIBE_GROQ_MODEL"] = "from-env"
check("the environment outranks vibe.env", providers.model("groq") == "from-env")
del os.environ["VIBE_GROQ_MODEL"]
check("a value that is not a model id is ignored, not sent",
      providers.model("gemini") == providers.PROVIDERS["gemini"].model)
check("an unset model is the shipped default",
      providers.model("mistral") == "mistral-medium-latest")
os.environ["VIBE_OPENAI_HOST"] = "https://proxy.example"
check("VIBE_OPENAI_HOST with no path still gets /v1, as it always did",
      providers.host("openai") == "https://proxy.example/v1")
os.environ["VIBE_OPENAI_HOST"] = "https://proxy.example/custom/v9/"
check("…and one with a path is taken as given",
      providers.host("openai") == "https://proxy.example/custom/v9")
del os.environ["VIBE_OPENAI_HOST"]
os.environ["GROQ_API_KEY"] = "gsk-test"
check("each provider's own key variable is read",
      secrets.get("groq") == "gsk-test" and secrets.where("groq") == "environment")
del os.environ["GROQ_API_KEY"]
check("env_set merges: the backend line survives a model write",
      cfg.env_set("VIBE_BACKEND", "synapd") == ""
      and cfg.env_set("VIBE_KIMI_MODEL", "kimi-x") == ""
      and "VIBE_BACKEND=synapd" in cfg.ENV_FILE.read_text())
write_env("")


print("3. a cost is computed, reported or set — never guessed")
U = spend.usage
usd, basis = spend.cost_of("anthropic", "claude-opus-5-5", U(1_000_000, 1_000_000))
check("Opus 5.5: 1M in + 1M out is $24 from the table",
      basis == "table" and abs(usd - 24.0) < 1e-9, usd)
usd, _ = spend.cost_of("anthropic", "claude-opus-5-5", U(cache_read=1_000_000))
check("Opus 5.5 cache reads are $0.20 per million", abs(usd - 0.20) < 1e-9, usd)
# 5.6 is a longer id than "claude-opus-5", which prices it 25% high when the
# table has no row of its own for it — and its cache reads 2.5 times over.
usd, basis = spend.cost_of("anthropic", "claude-opus-5-6",
                           U(1_000_000, 1_000_000, cache_read=1_000_000))
check("Opus 5.6 has its own row: $4 in, $20 out, $0.20 cache reads",
      basis == "table" and abs(usd - 24.20) < 1e-9, usd)
usd, basis = spend.cost_of("anthropic", "claude-sonnet-5-6",
                           U(1_000_000, 1_000_000, cache_read=1_000_000))
check("Sonnet 5.6 has its own row: $2 in, $10 out, $0.10 cache reads",
      basis == "table" and abs(usd - 12.10) < 1e-9, usd)
usd, _ = spend.cost_of("anthropic", "claude-opus-5", U(cache_write=1_000_000,
                                                        cache_write_1h=1_000_000))
check("cache writes: 1.25x input for 5 minutes, 2x for an hour",
      abs(usd - (5 * 1.25 + 5 * 2.0)) < 1e-9, usd)
usd, _ = spend.cost_of("anthropic", "claude-haiku-5-5", U(50_000, 10_000))
check("Haiku 5.5 under 100k prompt: the short rates",
      abs(usd - (50_000 * 0.10 + 10_000 * 0.50) / 1e6) < 1e-12, usd)
usd, _ = spend.cost_of("anthropic", "claude-haiku-5-5", U(150_000, 10_000))
check("Haiku 5.5 over 100k prompt: the long rates on ALL tokens",
      abs(usd - (150_000 * 0.50 + 10_000 * 2.50) / 1e6) < 1e-12, usd)
usd, _ = spend.cost_of("anthropic", "claude-opus-4-5-20251101", U(1_000_000))
check("a dated id finds its family by prefix", abs(usd - 5.0) < 1e-9, usd)
usd, basis = spend.cost_of("anthropic", "my-model", U(100, 100, model="claude-sonnet-5-5"))
check("…and the model that ANSWERED is tried after the one asked for",
      basis == "table" and usd > 0, (usd, basis))
usd, basis = spend.cost_of("openrouter", "openrouter/auto", U(10, 10, cost=0.0123))
check("a reported cost wins", (usd, basis) == (0.0123, "reported"))
usd, basis = spend.cost_of("groq", "openai/gpt-oss-120b", U(1000, 1000))
check("an unpriced provider is unknown, not zero, not guessed",
      usd is None and basis == "")
check("set_price refuses a negative and a non-provider",
      spend.set_price("groq", "m", -1, 1) and spend.set_price("nope", "m", 1, 1))
check("set_price stores one", spend.set_price("groq", "openai/gpt-oss-120b", 0.15, 0.6) == "")
usd, basis = spend.cost_of("groq", "openai/gpt-oss-120b", U(1_000_000, 1_000_000))
check("…and it is used", basis == "priced" and abs(usd - 0.75) < 1e-9, usd)
spend.prices_path().write_text(spend.prices_path().read_text()
                               + "garbage line\ngroq x notanumber 1\n")
check("a hand-edited line that does not parse is skipped, not fatal",
      ("groq", "openai/gpt-oss-120b") in spend.user_prices()
      and ("groq", "x") not in spend.user_prices())

# Setting one price changes that one line. It used to write back only the lines
# that parsed, so a typo and every comment in the file went with it.
_kept = spend.prices_path().read_text()
spend.prices_path().write_text("# checked in March\ngroq x notanumber 1\n"
                               "groq a/b 0.10 0.20\n\nkimi k2 0.6 2.5  # promo\n")
check("set_price on a hand-edited file", spend.set_price("groq", "a/b", 0.3, 0.4) == ""
      and spend.set_price("groq", "c/d", 1, 2) == "")
txt = spend.prices_path().read_text()
check("…changes its own line and adds a new one",
      "groq a/b 0.3 0.4\n" in txt and "0.10 0.20" not in txt and txt.endswith("groq c/d 1 2\n")
      and txt.count("groq a/b") == 1, txt)
check("…and keeps the comments and the lines that do not parse",
      txt.startswith("# checked in March\ngroq x notanumber 1\n")
      and "kimi k2 0.6 2.5  # promo\n" in txt, txt)
spend.prices_path().write_text(_kept)


print("4. the ledger and the limits")
reset_ledger()
spend.record("anthropic", "claude-opus-5-5", U(100_000, 50_000), "jobA")   # $1.40
spend.record("openrouter", "openrouter/auto", U(10, 10, cost=0.5), "jobA")
spend.record("kimi", "kimi-k3", U(700, 300), "jobB")                        # unpriced
today, unpriced = spend.day_total()
check("today adds the priced rows", abs(today - 1.9) < 1e-9, today)
check("…and counts what it could not price", unpriced == 1000, unpriced)
check("a job's total is its own rows", abs(spend.job_total("jobA") - 1.9) < 1e-9)
check("the defaults are $2 a job and $25 a day", spend.limits() == (2.0, 25.0))
check("under both limits, nothing stops", spend.over("jobA") == "")
check("set_limit refuses nonsense", spend.set_limit("job", "lots") != ""
      and spend.set_limit("week", "1") != "")
check("set_limit job 1.50", spend.set_limit("job", "$1.50") == ""
      and spend.limits()[0] == 1.5)
check("the job limit stops the job that reached it",
      "this job" in spend.over("jobA"))
check("…and not another job", spend.over("jobB") == "")
spend.set_limit("day", "1.00")
check("the day limit stops every job", "today" in spend.over("jobB"))
spend.set_limit("day", "off")
spend.set_limit("job", "off")
check("`off` turns both off", spend.limits() == (0.0, 0.0) and spend.over("jobA") == "")
check("the window's line says today and the unpriced tokens",
      spend.summary_line().startswith("$1.90 today")
      and "1,000 tokens unpriced" in spend.summary_line(), spend.summary_line())
write_env("")


print("5. compat_stream against a fake provider")
seen = []
reply = {}


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append((self.path, dict(self.headers), json.loads(self.rfile.read(n))))
        body = json.dumps(reply["next"].pop(0)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        seen.append((self.path, dict(self.headers), None))
        body = json.dumps({"data": [{"id": "b-model"}, {"id": "models/a-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


httpd = http.server.HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{httpd.server_port}/api/v1"


def answer(text="", calls=None, usage=None, model="routed/model"):
    msg = {"role": "assistant", "content": text}
    if calls:
        msg["tool_calls"] = calls
    return {"model": model, "choices": [{"message": msg, "finish_reason": "stop"}],
            "usage": usage or {"prompt_tokens": 11, "completion_tokens": 7}}


for prov in ("openrouter", "groq", "openai"):
    os.environ[f"VIBE_{prov.upper()}_HOST"] = BASE
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
os.environ["GROQ_API_KEY"] = "gsk-test"
os.environ["OPENAI_API_KEY"] = "sk-test"

reply["next"] = [answer("hi", usage={"prompt_tokens": 11, "completion_tokens": 7,
                                     "cost": 0.0042})]
chunks = list(cloud.compat_stream("openrouter", [{"role": "user", "content": "x"}], None))
path, headers, body = seen[-1]
check("it posts to <host>/chat/completions", path == "/api/v1/chat/completions", path)
check("with the provider's key as a bearer token",
      headers.get("Authorization") == "Bearer sk-or-test")
check("and the provider's model", body["model"] == "openrouter/auto")
u = [c["vibe_usage"] for c in chunks if "vibe_usage" in c]
check("one usage chunk, with OpenRouter's reported cost",
      len(u) == 1 and u[0]["cost"] == 0.0042 and u[0]["in"] == 11
      and u[0]["model"] == "routed/model", u)
check("the text still arrives",
      "".join(c["choices"][0]["delta"].get("content", "") for c in chunks) == "hi")

reply["next"] = [answer("ok", usage={"prompt_tokens": 5, "completion_tokens": 5,
                                     "cost": 99.0})]
chunks = list(cloud.compat_stream("groq", [{"role": "user", "content": "x"}], None))
u = [c["vibe_usage"] for c in chunks if "vibe_usage" in c][0]
check("a `cost` from a provider not known to report one is NOT believed",
      u["cost"] is None, u)
check("no max_tokens is sent unless one is set (each provider caps differently)",
      "max_tokens" not in seen[-1][2])
reply["next"] = [answer("ok")]
list(cloud.compat_stream("openai", [{"role": "user", "content": "x"}], None))
check("…except to OpenAI, which always had one", "max_tokens" in seen[-1][2])

del os.environ["GROQ_API_KEY"]
try:
    list(cloud.compat_stream("groq", [{"role": "user", "content": "x"}], None))
    check("no key is a sentence, not a request", False)
except cloud.CloudError as e:
    check("no key is a sentence naming `vibe key groq`", "vibe key groq" in str(e), str(e))
os.environ["GROQ_API_KEY"] = "gsk-test"

ids = cloud.list_models("openrouter")
check("`vibe models` asks <host>/models and strips Gemini's models/ prefix",
      seen[-1][0] == "/api/v1/models" and ids == ["a-model", "b-model"], ids)


print("6. Claude Code, with none of the person's setup")
bindir = SCRATCH / "bin"
bindir.mkdir()
fake_claude = bindir / "claude"
fake_claude.write_text(f"""#!{sys.executable}
import json, os, sys
stdin = sys.stdin.read()
json.dump({{"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(),
           "claudecode": os.environ.get("CLAUDECODE")}},
          open({str(SCRATCH / 'claude-call.json')!r}, "w"))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                  "result": "Sure.<tool_call>{{\\"name\\": \\"list_dir\\", \\"arguments\\": {{\\"path\\": \\".\\"}}}}</tool_call>",
                  "total_cost_usd": 0.0123, "stop_reason": "end_turn",
                  "usage": {{"input_tokens": 20, "output_tokens": 30,
                            "cache_read_input_tokens": 5,
                            "cache_creation_input_tokens": 100,
                            "cache_creation": {{"ephemeral_1h_input_tokens": 100}}}},
                  "modelUsage": {{"claude-opus-5-5": {{}}}}}}))
""")
fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IXUSR)
os.environ["PATH"] = f"{bindir}:{os.environ['PATH']}"
os.environ["CLAUDECODE"] = "1"

tools = [{"type": "function", "function": {"name": "list_dir",
          "description": "list", "parameters": {"type": "object", "properties": {}}}}]
msgs = [{"role": "system", "content": "SYSTEM-PROMPT"},
        {"role": "user", "content": "what is here"}]
chunks = list(cloud.claude_code_stream(msgs, tools))
call = json.loads((SCRATCH / "claude-call.json").read_text())
argv = call["argv"]


def flag(name):
    return argv[argv.index(name) + 1] if name in argv else None


check("print mode, JSON out", "-p" in argv and flag("--output-format") == "json")
check("Claude Code's own tools are OFF (--tools \"\")", flag("--tools") == "")
check("no settings file is loaded, so no hooks or plugins run",
      flag("--setting-sources") == "")
check("no MCP server starts", "--strict-mcp-config" in argv and "--mcp-config" not in argv)
check("nothing is left in their session list", "--no-session-persistence" in argv)
check("--bare is NOT used (it cannot read the sign-in)", "--bare" not in argv)
check("vibe's system prompt AND the tool protocol go in --system-prompt",
      "SYSTEM-PROMPT" in (flag("--system-prompt") or "")
      and "<tool_call>" in (flag("--system-prompt") or ""))
check("the conversation goes on stdin, not argv", "what is here" in call["stdin"]
      and not any("what is here" in a for a in argv))
check("it runs in an empty private directory, where no CLAUDE.md can be",
      pathlib.Path(call["cwd"]).name.startswith("vibe-claude-")
      and stat.S_IMODE(pathlib.Path(call["cwd"]).stat().st_mode) == 0o700)
check("a parent Claude Code session's marker is not inherited",
      call["claudecode"] is None)
u = [c["vibe_usage"] for c in chunks if "vibe_usage" in c]
check("its reported cost and the model that answered reach the usage chunk",
      len(u) == 1 and u[0]["cost"] == 0.0123 and u[0]["model"] == "claude-opus-5-5"
      and u[0]["cache_write_1h"] == 100 and u[0]["cache_write"] == 0, u)
check("the reply text, tool call included, comes through for llm.py to parse",
      "<tool_call>" in "".join(c["choices"][0]["delta"].get("content", "")
                               for c in chunks))
del os.environ["CLAUDECODE"]


print("7. a whole agent turn on a paid backend")
from vibe.llm import VibeModel          # noqa: E402

reset_ledger()
cfg.BACKEND = "openrouter"
spend.set_limit("job", "0.01")
spend.set_limit("day", "off")
call_list_dir = [{"id": "c1", "type": "function",
                  "function": {"name": "list_dir", "arguments": json.dumps({"path": str(SCRATCH)})}}]
reply["next"] = [answer("", calls=call_list_dir,
                        usage={"prompt_tokens": 100, "completion_tokens": 10, "cost": 0.02}),
                 answer("should never be asked for")]
before = len(seen)
m = VibeModel()
m.mode = modes.AGENT
out = "".join(m.chat("list the files in the scratch folder"))
posts = [s for s in seen[before:] if s[2] is not None]
check("the first request ran and its tool ran", len(posts) == 1 and "TOOL_END" in out, out[-200:])
check("the second request was STOPPED by the job limit, before it was sent",
      "[stopped: this job's spending limit" in out and len(reply["next"]) == 1, out[-200:])
rows = spend.recent(5)
check("the ledger has the request, with OpenRouter's cost",
      len(rows) == 1 and rows[0][1] == "openrouter" and rows[0][5] == 0.02, rows)
check("the stop is in the conversation, so the next turn sees it",
      m._messages[-1]["content"].startswith("[stopped:"))
reply["next"] = []

spend.set_limit("job", "off")
spend.set_limit("day", "0.01")
m2 = VibeModel()
before = len(seen)
out = "".join(m2.chat("hello"))
check("a new turn after the DAY limit is refused before any request",
      "today's spending limit" in out and len(seen) == before, out)
spend.set_limit("day", "off")

cfg.BACKEND = "openrouter"
del os.environ["OPENROUTER_API_KEY"]
try:
    VibeModel()
    check("a keyed backend with no key will not start", False)
except RuntimeError as e:
    check("a keyed backend with no key will not start, and says `vibe key`",
          "vibe key openrouter" in str(e), str(e))
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
cfg.BACKEND = "claude_code"
try:
    VibeModel()
    check("Claude Code needs no key of vibe's", True)
except RuntimeError as e:
    check("Claude Code needs no key of vibe's", False, str(e))
cfg.BACKEND = "synapd"


print("8. the CLI and the window")


def vibe(*args):
    env = dict(os.environ, VIBE_BACKEND="synapd", PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args],
                       capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


rc, out = vibe("provider")
check("`vibe provider` lists every provider",
      rc == 0 and all(n in out for n in providers.NAMES), out)
rc, out = vibe("provider", "claude-code")
check("`vibe provider claude-code` stores the canonical name",
      rc == 0 and "VIBE_BACKEND=claude_code" in cfg.ENV_FILE.read_text())
rc, out = vibe("model", "groq", "llama-3.3-70b-versatile")
check("`vibe model groq <id>` writes it", rc == 0
      and "VIBE_GROQ_MODEL=llama-3.3-70b-versatile" in cfg.ENV_FILE.read_text())
rc, out = vibe("model", "groq", "--default")
check("`--default` takes it back out", "VIBE_GROQ_MODEL" not in cfg.ENV_FILE.read_text())
rc, out = vibe("model", "groq", "bad id")
check("a model id with a space is refused", rc != 0)
rc, out = vibe("spend", "limit", "day", "7")
check("`vibe spend limit day 7` writes it", rc == 0 and spend.limits()[1] == 7.0, out)
rc, out = vibe("spend", "price", "kimi", "kimi-k3", "0.6", "2.5")
check("`vibe spend price` stores a price", rc == 0
      and spend.user_prices().get(("kimi", "kimi-k3")) == (0.6, 2.5))
rc, out = vibe("spend")
check("`vibe spend` reports today against the limit", rc == 0 and "of $7.00" in out, out)
rc, out = vibe("key", "claude_code")
check("`vibe key claude_code` refuses, and says it is the sign-in",
      rc != 0 and "sign-in" in out, out)
write_env("")

wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
eng.emit_state()
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
s_rec = {serve.dec(r[1]): serve.dec(r[2]) for r in recs if r[0] == "S" and len(r) > 2}
check("the window is sent the provider list",
      s_rec.get("providers", "").split() == list(providers.NAMES))
check("…and today's spend", s_rec.get("spend", "").endswith("today of $25.00")
      or "today" in s_rec.get("spend", ""), s_rec.get("spend"))
eng.set_provider("xai")
check("the window's backend switch takes an alias", cfg.BACKEND == "grok")
cfg.BACKEND = "synapd"

# ⚠ CLAUDE CODE'S FIGURE IS LIST PRICE; on a Claude plan it is not a bill.
import contextlib                         # noqa: E402
from vibe import provider_cli             # noqa: E402
note = providers.get("claude_code").note
check("Claude Code carries a note about plan usage and list price",
      "not billed" in note and "list price" in note, note)
for argv, where in (([], "the provider list"), (["limit"], "vibe spend limit")):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        (provider_cli.verb_spend if argv else provider_cli.verb_provider)(argv)
    check(f"…shown in {where}", note in buf.getvalue(), buf.getvalue()[-300:])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    provider_cli.verb_provider(["claude_code"])
check("…and when it is picked", note in buf.getvalue(), buf.getvalue())
wire_out.seek(0)
wire_out.truncate()
eng.set_provider("claude_code")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
check("…and in the window, as a note under the switch",
      any(r[0] == "N" and serve.dec(r[1]) == note for r in recs), recs)
eng.set_provider("synapd")
cfg.BACKEND = "synapd"

httpd.shutdown()
print(f"\n  {npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
