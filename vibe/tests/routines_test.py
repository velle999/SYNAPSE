"""`vibe run`, routines and the job ledger — with no network, no model and no
real systemd.

  1. The job ledger records a run, its events, and tells a dead run from a
     live one.
  2. An unattended run DECLINES everything that would ask first — including
     the desktop launchers, which do not ask in the window — logs each one,
     and answers with plain text, no tool records.
  3. A person at the terminal is asked, and their yes is logged.
  4. A routine's own budget stops it; the day limit stops it before it starts.
  5. A game: a local run is skipped before any model is built, a cloud run
     goes ahead without a toast.
  6. Routines: nothing unchecked reaches a unit file — a bad name, a schedule
     systemd refuses, a schedule with a newline in it — and the timer is
     written, enabled, disabled, removed and rebuilt.
  7. The CLI verbs, as separate processes, with stdout holding only the answer.
  8. The window: quoted /routine arguments, and /routine run starting the
     routine's unit instead of running inside the window's engine.
  9. The allow list: what a rule allows and refuses (one command, never a
     line that can do two things; a folder by its real path), an unattended
     run doing what it allows and declining the rest, the CLI verbs.
 10. Linger: read from logind's file, set with loginctl without a password,
     said in the routine list and drawn in the window's menu.

Scratch everything: XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_RUNTIME_DIR, the spend
and job ledgers, and HOME for the child processes (chibi's memory lives under
it). systemctl and notify-send are fakes on PATH that write down what they were
asked; systemd-analyze is the real one, which only parses.

Usage: routines_test.py            (from the vibe source tree)
"""
import http.server
import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-routines-test-"))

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

# The fakes: each appends its argv, one line per call, to a log.
BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send"):
    f = BIN / tool
    f.write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n"
                 + ("echo 1\n" if tool == "notify-send" else ""))
    f.chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"


def calls(tool):
    p = SCRATCH / f"{tool}.log"
    return p.read_text().splitlines() if p.exists() else []


def forget(tool):
    (SCRATCH / f"{tool}.log").unlink(missing_ok=True)


sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg               # noqa: E402
from vibe import (chibi_bridge, jobs, modes, routine_cli, routines, runner,  # noqa: E402
                  secrets, serve, spend)

# ⛔ The keyring may hold the desktop's real keys, and chibi's memory is a real
# person's: neither is read here.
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


# ── a fake OpenAI-shaped provider ────────────────────────────────────────────
seen = []
reply = {"next": []}


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(json.loads(self.rfile.read(n)))
        nxt = reply["next"].pop(0) if reply["next"] else answer("(no more replies)")
        body = json.dumps(nxt).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


httpd = http.server.HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{httpd.server_port}/api/v1"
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


def run(task, **kw):
    out = io.StringIO()
    rc = runner.run(task, out=out, **kw)
    cfg.BACKEND = "synapd"
    return rc, out.getvalue()


def last_job():
    return jobs.recent(1)[0]


# ─────────────────────────────────────────────────────────────────────────────
print("1. the job ledger")
jobs.create("aaaa1111", "a task", routine="r1", provider="openrouter",
            model="m", mode="agent")
jobs.event("aaaa1111", "tool", "list_dir {}")
j = jobs.get("aaaa")
check("a job is found by the start of its id", j is not None and j["task"] == "a task")
check("…and is running while this process lives", jobs.state(j) == "running")
jobs.finish("aaaa1111", "done", result="the answer")
check("finish() records the answer", jobs.get("aaaa1111")["result"] == "the answer")
check("events are kept in order", [e["kind"] for e in jobs.events("aaaa1111")] == ["tool"])
jobs.create("bbbb2222", "dead", provider="x")
with jobs._db() as con:
    con.execute("UPDATE jobs SET pid = 999999999 WHERE id = 'bbbb2222'")
check("a running row whose process is gone shows as lost",
      jobs.state(jobs.get("bbbb2222")) == "lost")
check("last_for(routine) is that routine's newest run",
      jobs.last_for("r1")["id"] == "aaaa1111")
check("an ambiguous prefix finds nothing rather than the wrong job",
      jobs.get("") is None)


# ─────────────────────────────────────────────────────────────────────────────
print("2. an unattended run")
target = SCRATCH / "written-by-the-model.txt"
reply["next"] = [answer("Let me write that file first.",
                        call("write_file", {"path": str(target), "content": "x"})),
                 answer("", call("desktop_open", {"target": "downloads"}, "c2")),
                 answer("", call("list_dir", {"path": str(SCRATCH)}, "c3")),
                 answer("I would have written the file and opened downloads.")]
forget("notify-send")
before = len(seen)
rc, out = run("write a file", provider="openrouter")
j = last_job()
ev = [(e["kind"], e["detail"]) for e in jobs.events(j["id"])]
check("it answers, exit 0, status done", rc == 0 and j["status"] == "done", (rc, out))
check("write_file was DECLINED and the file was not written",
      not target.exists() and any(k == "declined" and d.startswith("write_file") for k, d in ev), ev)
check("desktop_open was declined too — it does not ask in the window",
      any(k == "declined" and d.startswith("desktop_open") for k, d in ev), ev)
check("a read-only tool ran, and is in the log",
      any(k == "tool" and d.startswith("list_dir") for k, d in ev), ev)
check("the model was told nobody could be asked",
      any("nobody could be asked" in (m.get("content") or "")
          for m in seen[-1]["messages"] if m.get("role") == "tool"),
      [m.get("content") for m in seen[-1]["messages"] if m.get("role") == "tool"])
check("the answer is plain text — no tool records in it",
      "\x00" not in out and out.startswith("I would have written"), repr(out[:200]))
check("the answer is the LAST round's text, not the narration before a tool",
      "Let me write that file first" not in out
      and "Let me write that file first" not in (j["result"] or ""), out)
check("…and says what it was not allowed to do, each in words, and where the list is",
      "2 actions not allowed — nobody to ask:" in out
      and f"  • Create {target} (1 line)" in out and "  • Open downloads" in out
      and "vibe jobs show" in out, out)
with sqlite3.connect(os.environ["VIBE_SPEND_DB"]) as con:
    n_req = con.execute("SELECT count(*) FROM spend WHERE job = ?", (j["id"],)).fetchone()[0]
check("the job is one spending job: all four of its requests under its id",
      n_req == 4 == len(seen) - before, (n_req, len(seen) - before))
check("a toast said it was done", any("done" in c for c in calls("notify-send")),
      calls("notify-send"))
check("the job row names its backend and mode",
      j["provider"] == "openrouter" and j["mode"] == "agent")
check("its backend was the run's own, and the process's was put back",
      cfg.BACKEND == "synapd")

reply["next"] = [answer("plan: nothing to do")]
rc, out = run("plan it", provider="openrouter", mode="nonsense")
check("an unknown mode falls back to Agent", last_job()["mode"] == "agent")


# ─────────────────────────────────────────────────────────────────────────────
print("3. a person at the terminal")
asked = []
reply["next"] = [answer("", call("write_file", {"path": str(target), "content": "yes"})),
                 answer("written")]
rc, out = run("write it", provider="openrouter",
              confirm=lambda n, a: asked.append(n) or True)
ev = [e["kind"] for e in jobs.events(last_job()["id"])]
check("they were asked, and their yes ran it",
      asked == ["write_file"] and target.read_text() == "yes", (asked, out))
check("…and the yes is in the log", "approved" in ev, ev)
reply["next"] = [answer("", call("desktop_open", {"target": "downloads"})), answer("ok")]
asked.clear()
run("open downloads", provider="openrouter", confirm=lambda n, a: asked.append(n) or False)
check("with a person there the launchers do not ask, as in the window",
      asked == [], asked)
target.unlink()


# ─────────────────────────────────────────────────────────────────────────────
print("4. budgets and limits")
reply["next"] = [answer("", call("list_dir", {"path": str(SCRATCH)}), cost=0.05),
                 answer("never sent")]
before = len(seen)
rc, out = run("look around", provider="openrouter", budget=0.01)
j = last_job()
check("a routine's own budget stops it after the request that reached it",
      rc == runner.EXIT_STOPPED and j["status"] == "stopped" and len(seen) - before == 1,
      (rc, j["status"], len(seen) - before))
check("…and says so", "spending limit" in (j["error"] or "") and "[stopped:" in out, out)
reply["next"] = []
spend.set_limit("day", "0.01")
before = len(seen)
rc, out = run("anything", provider="openrouter")
check("over the day limit, a run stops before its first request",
      rc == runner.EXIT_STOPPED and len(seen) == before and "today" in out, out)
spend.set_limit("day", "off")
spend.set_limit("job", "off")
del os.environ["OPENROUTER_API_KEY"]
rc, out = run("anything", provider="openrouter")
check("no key: the run FAILS, exit 1, and says why",
      rc == runner.EXIT_FAILED and last_job()["status"] == "failed"
      and "vibe key openrouter" in (last_job()["error"] or ""), out)
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
rc, out = run("anything", provider="no-such-thing")
check("an unknown provider is refused", rc == runner.EXIT_FAILED and "no such provider" in out)


# ─────────────────────────────────────────────────────────────────────────────
print("5. a game is running")
game = SCRATCH / "run" / "synui-game"
game.write_text("state=on\nmode=auto\napp=steam_app_1\nai=suspended\n")
built = []
orig_init = runner.__dict__.get("VibeModel")
import vibe.llm as llm                     # noqa: E402
real_init = llm.VibeModel.__init__


def spy_init(self, *a, **k):
    built.append(cfg.BACKEND)
    return real_init(self, *a, **k)


llm.VibeModel.__init__ = spy_init
rc, out = run("summarise my day")                     # the local backend
j = last_job()
check("a local run is SKIPPED, exit 0", rc == 0 and j["status"] == "skipped", (rc, out))
check("…before any model was built — synapd is not woken into the game's VRAM",
      built == [], built)
forget("notify-send")
reply["next"] = [answer("cloud answer")]
before = len(seen)
rc, out = run("summarise", provider="openrouter")
check("a cloud run goes ahead during a game", rc == 0 and "cloud answer" in out, out)
check("⛔ a short answer is the answer — not retried into a code block",
      len(seen) - before == 1 and out.strip() == "cloud answer", (len(seen) - before, out))
check("…and puts no toast over it", calls("notify-send") == [], calls("notify-send"))
llm.VibeModel.__init__ = real_init
game.write_text("state=off\nmode=auto\napp=\nai=running\n")
check("state=off is not a game", not runner.game_running())


# ─────────────────────────────────────────────────────────────────────────────
print("6. routines and their timers")


def refused(fn, *a):
    try:
        fn(*a)
        return False
    except routines.RoutineError:
        return True


check("a name with a slash is refused", refused(routines.check_name, "a/b"))
check("a name with an @ is refused", refused(routines.check_name, "a@b"))
check("an upper-case name is refused", refused(routines.check_name, "Morning"))
check("a schedule systemd cannot parse is refused",
      refused(routines.calendar, "every tuesday-ish"))
check("⛔ a schedule with a newline is refused before systemd sees it",
      refused(routines.calendar, "daily\nExecStart=/bin/sh -c evil"))
check("a schedule systemd takes gives its next run",
      routines.calendar("Mon..Fri 08:00") != "")
forget("systemctl")
r = {"name": "morning", "schedule": "07:30", "task": "what is on my list today",
     "provider": "xai", "budget": 0.25, "enabled": True}
routines.save(r)
why = routines.install(r)
saved = json.loads((routines.routines_dir() / "morning.json").read_text())
unit = (routines.units_dir() / "vibe-routine-morning.timer").read_text()
check("the routine is saved, with the provider's canonical name",
      saved["provider"] == "grok" and saved["budget"] == 0.25 and "name" not in saved, saved)
check("the timer fires the routine's unit at its schedule",
      "OnCalendar=07:30\n" in unit and "Unit=vibe-routine@morning.service\n" in unit
      and "Persistent=true" in unit, unit)
check("⛔ the task is NOT in the unit", "what is on my list" not in unit)
v = subprocess.run(["systemd-analyze", "verify", "--user", "--man=no",
                    str(routines.units_dir() / "vibe-routine-morning.timer")],
                   capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
check("systemd knows every key in the generated timer",
      "nknown" not in v.stdout + v.stderr, v.stdout + v.stderr)
check("systemd was reloaded and the timer enabled",
      why == "" and calls("systemctl")[-2:] == ["--user daemon-reload",
                                                "--user enable --now vibe-routine-morning.timer"],
      calls("systemctl"))
r["enabled"] = False
routines.install(r)
check("off disables it", calls("systemctl")[-1] == "--user disable --now vibe-routine-morning.timer")
check("an unknown provider is refused on save",
      refused(routines.save, {**r, "name": "x", "provider": "nope"}))
check("a negative budget is refused", refused(routines.save, {**r, "name": "x", "budget": -1}))
check("an empty task is refused", refused(routines.save, {**r, "name": "x", "task": "  "}))
(routines.units_dir() / "vibe-routine-gone.timer").write_text("[Timer]\n")
(routines.units_dir() / "vibe-routine-morning.timer").unlink()
forget("systemctl")
problems = routines.sync()
check("sync rebuilds a timer that went missing",
      (routines.units_dir() / "vibe-routine-morning.timer").exists() and problems == [], problems)
check("…and takes away a timer whose routine is gone",
      not (routines.units_dir() / "vibe-routine-gone.timer").exists()
      and "--user disable --now vibe-routine-gone.timer" in calls("systemctl"), calls("systemctl"))
(routines.routines_dir() / "broken.json").write_text("{not json")
check("a routine file that does not read is reported, not fatal",
      any("broken" in p for p in routines.sync()))
(routines.routines_dir() / "broken.json").unlink()
routines.remove("morning")
check("remove takes the routine and its timer",
      not (routines.routines_dir() / "morning.json").exists()
      and not (routines.units_dir() / "vibe-routine-morning.timer").exists())


# ─────────────────────────────────────────────────────────────────────────────
print("7. the CLI")


def vibe(*args, stdin=None):
    env = dict(os.environ, VIBE_BACKEND="synapd", PYTHONPATH=str(ROOT),
               HOME=str(SCRATCH / "home"))
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), *args], input=stdin,
                       capture_output=True, text=True, env=env, timeout=120)
    return r.returncode, r.stdout, r.stderr


forget("systemctl")
rc, out, err = vibe("routine", "add", "tidy", "Sun 21:00", "list my downloads",
                    "--provider", "openrouter", "--budget", "$0.50")
check("`vibe routine add` writes it and says when it next runs",
      rc == 0 and "added tidy — next run" in out, out + err)
check("…and turns its timer on", "--user enable --now vibe-routine-tidy.timer" in calls("systemctl"))
rc, out, err = vibe("routine", "add", "tidy", "daily", "again")
check("adding a name twice is refused without --replace", rc != 0 and "--replace" in out, out)
rc, out, err = vibe("routine", "add", "bad", "daily\nExecStart=x", "task")
check("⛔ the CLI refuses a schedule with a newline", rc != 0
      and not (routines.units_dir() / "vibe-routine-bad.timer").exists(), out)
rc, out, err = vibe("routine")
check("`vibe routine` lists it, on, with its next run and never run",
      rc == 0 and "tidy" in out and " on " in out and "never run" in out, out)
reply["next"] = [answer("", call("list_dir", {"path": str(SCRATCH)})),
                 answer("Your downloads hold three files.")]
rc, out, err = vibe("routine", "run", "tidy")
check("`vibe routine run` runs it now, and stdout is ONLY the answer",
      rc == 0 and out.strip() == "Your downloads hold three files.", repr(out) + err[-300:])
check("…recorded under the routine", jobs.last_for("tidy") is not None
      and jobs.last_for("tidy")["status"] == "done")
rc, out, err = vibe("routine", "show", "tidy")
check("`vibe routine show` gives its settings and the run",
      rc == 0 and "budget    $0.50 a run" in out and "done" in out, out)
rc, out, err = vibe("routine", "off", "tidy")
check("`vibe routine off`", rc == 0 and "tidy off" in out
      and "--user disable --now vibe-routine-tidy.timer" in calls("systemctl"), out)
rc, out, err = vibe("jobs")
check("`vibe jobs` lists the runs, the routine's by name", rc == 0 and "tidy" in out, out)
jid = jobs.last_for("tidy")["id"]
rc, out, err = vibe("jobs", "show", jid[:6])
check("`vibe jobs show <prefix>` gives the task, the log and the answer",
      rc == 0 and "list my downloads" in out and "list_dir" in out
      and "three files" in out, out)
reply["next"] = [answer("piped answer")]
rc, out, err = vibe("run", "--provider", "openrouter", "--unattended", stdin="a task on stdin")
check("`vibe run` takes the task on stdin", rc == 0 and out.strip() == "piped answer",
      repr(out) + err[-300:])
rc, out, err = vibe("run", "--bogus", "x")
check("an unknown option is refused, not a traceback",
      rc == 2 and "unknown option --bogus" in out and "Traceback" not in err, out + err)
rc, out, err = vibe("routine", "rm", "tidy")
check("`vibe routine rm`", rc == 0 and not (routines.routines_dir() / "tidy.json").exists())


# ─────────────────────────────────────────────────────────────────────────────
print("8. the window")
wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))


def slash(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._slash(text)
    recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
    return "\n".join(serve.dec(r[2]) for r in recs if r[0] == "X" and len(r) > 2)


forget("systemctl")
x = slash('/routine add news "Mon..Fri 08:00" "the headlines, three lines"')
saved = json.loads((routines.routines_dir() / "news.json").read_text())
check("/routine keeps quoted words together",
      saved["schedule"] == "Mon..Fri 08:00" and saved["task"] == "the headlines, three lines", x)
forget("systemctl")
x = slash("/routine run news")
check("/routine run starts the routine's unit, outside the window's engine",
      calls("systemctl") == ["--user start --no-block vibe-routine@news.service"]
      and cfg.BACKEND == "synapd", (calls("systemctl"), x))
x = slash("/jobs")
check("/jobs lists the runs", "piped answer" not in x and len(x.splitlines()) >= 3, x)
x = slash("/routine")
check("/routine lists them", "news" in x, x)
routines.remove("news")



# ─────────────────────────────────────────────────────────────────────────────
print("9. the allow list")
from vibe import allow                  # noqa: E402
NOTES = SCRATCH / "notes"
NOTES.mkdir()
(SCRATCH / "elsewhere").mkdir()
(NOTES / "escape").symlink_to(SCRATCH / "elsewhere")
check("rules are checked and tidied",
      allow.parse(["write_file", " bash:git  -C ~/notes   pull ", "bash:ls *",
                   f"write_file:{NOTES}", "mcp:github", "desktop_action:screenshot",
                   "mcp__github__list_issues", "write_file"])
      == ["write_file", "bash:git -C ~/notes pull", "bash:ls *", f"write_file:{NOTES}",
          "mcp:github", "desktop_action:screenshot", "mcp__github__list_issues"])
for bad, why in (("list_dir", "it never asks"), ("bash:ls; rm -rf ~", "two commands"),
                 ("bash:echo $(id)", "a substitution"), ("bash:cat < x", "a redirection"),
                 ("write_file:notes", "a relative path"), ("todo_add:milk", "no scope"),
                 ("mcp:Not A Server", "a bad server name"), ("bash:", "nothing after :"),
                 ("write_file\nbash", "a line break")):
    try:
        allow.parse([bad])
        ok = False
    except allow.AllowError:
        ok = True
    check(f"…and refused: {why}", ok)
rules = allow.parse(["bash:git -C ~/notes pull", "bash:ls *", f"write_file:{NOTES}",
                     f"move_file:{NOTES}", "desktop_action:screenshot", "mcp:github"])
for name, args, want in (
        ("bash", {"command": "git -C ~/notes pull"}, True),
        ("bash", {"command": "git  -C ~/notes  pull"}, True),
        ("bash", {"command": "git -C ~/notes pull --rebase"}, False),
        ("bash", {"command": "ls -la /tmp"}, True),
        ("bash", {"command": "ls"}, True),
        ("bash", {"command": "lsblk"}, False),
        ("bash", {"command": "ls; rm -rf ~"}, False),
        ("bash", {"command": "ls && rm -rf ~"}, False),
        ("bash", {"command": "ls `rm -rf ~`"}, False),
        ("bash", {"command": "ls\nrm -rf ~"}, False),
        ("write_file", {"path": str(NOTES / "today.md")}, True),
        ("write_file", {"path": str(NOTES / "deep" / "er.md")}, True),
        ("write_file", {"path": str(NOTES / ".." / "elsewhere" / "x")}, False),
        ("write_file", {"path": str(NOTES / "escape" / "x")}, False),
        ("write_file", {"path": str(NOTES) + "-other/x"}, False),
        ("edit_file", {"path": str(NOTES / "today.md")}, False),
        ("move_file", {"source": str(NOTES / "a"), "dest": str(NOTES / "b")}, True),
        ("move_file", {"source": str(NOTES / "a"), "dest": str(SCRATCH / "b")}, False),
        ("desktop_action", {"action": "screenshot"}, True),
        ("desktop_action", {"action": "lock"}, False),
        ("mcp__github__list_issues", {}, True),
        ("mcp__gitlab__list_issues", {}, False)):
    check(f"{name} {json.dumps(args)[:52]} is {'allowed' if want else 'not'}",
          bool(allow.permits(rules, name, args)) == want)

inside, outside = NOTES / "summary.md", SCRATCH / "elsewhere" / "summary.md"
reply["next"] = [answer("", call("write_file", {"path": str(inside), "content": "in"})),
                 answer("", call("write_file", {"path": str(outside), "content": "out"}, "c2")),
                 answer("Wrote the summary.")]
rc, out = run("write the summary", provider="openrouter", allow=[f"write_file:{NOTES}"])
ev = [(e["kind"], e["detail"]) for e in jobs.events(last_job()["id"])]
check("an unattended run writes what its allow list allows",
      inside.read_text() == "in", (out, ev))
kinds = [k for k, _ in ev]
check("…logged as allowed, with the rule, and never as a question",
      any(k == "allowed" and f"by write_file:{NOTES}" in d for k, d in ev)
      and kinds[:2] == ["tool", "allowed"] and kinds.count("ask") == 1, kinds)
check("…and still declines what it does not",
      not outside.exists() and any(k == "declined" and str(outside) in d for k, d in ev), ev)
reply["next"] = [answer("", call("desktop_open", {"target": "downloads"})), answer("ok")]
rc, out = run("open downloads", provider="openrouter", allow=["desktop_open"])
ev = [e["kind"] for e in jobs.events(last_job()["id"])]
check("a desktop launcher can be allowed too", "allowed" in ev and "declined" not in ev, ev)
rc, out = run("x", provider="openrouter", allow=["bash:ls; rm -rf ~"])
check("a run whose allow list does not read fails before it starts",
      rc == runner.EXIT_FAILED and "allow list" in (last_job()["error"] or ""), out)

forget("systemctl")
buf = io.StringIO()
import contextlib                       # noqa: E402
with contextlib.redirect_stdout(buf):
    routine_cli.verb_routine(["add", "notes", "daily", "write today's notes",
                              "--allow", f"write_file:{NOTES}", "--allow", "bash:ls *"])
check("routine add --allow keeps each rule, commas and all",
      routines.load("notes")["allow"] == [f"write_file:{NOTES}", "bash:ls *"], buf.getvalue())


def rcli(*argv):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        rc_ = routine_cli.verb_routine(list(argv))
    return rc_, b.getvalue()


rc, out = rcli("allow", "notes", "bash:echo a,b")
check("routine allow adds one", routines.load("notes")["allow"][-1] == "bash:echo a,b"
      and rc == 0, out)
rc, out = rcli("allow", "notes", "list_dir")
check("…and refuses a tool that never asks, saying which do",
      rc == 2 and "bash" in out and routines.load("notes")["allow"][-1] == "bash:echo a,b", out)
rc, out = rcli("show", "notes")
check("routine show lists what it may do", f"allowed   write_file:{NOTES}" in out
      and "bash:echo a,b" in out, out)
rc, out = rcli("disallow", "notes", "bash:ls *")
check("routine disallow takes one away", "bash:ls *" not in routines.load("notes")["allow"]
      and rc == 0, out)
rc, out = rcli("disallow", "notes", "bash:pwd")
check("…and says so when it was never there", rc == 2 and "does not allow" in out, out)
rc, out = rcli("disallow", "notes", "--all")
check("disallow --all empties it", "allow" not in routines.load("notes")
      and "nothing" in out, out)
rc, out = rcli("show", "notes")
check("…and show says every action asks", "allowed   nothing" in out, out)
routines.save({**routines.load("notes"), "allow": [f"write_file:{NOTES}"],
               "provider": "openrouter"})
reply["next"] = [answer("", call("write_file", {"path": str(NOTES / "r.md"), "content": "r"})),
                 answer("ok")]
b = io.StringIO()
with contextlib.redirect_stdout(b):
    rc = routine_cli.verb_run(["--routine", "notes", "--no-notify"])
cfg.BACKEND = "synapd"
check("the routine's run carries its allow list", (NOTES / "r.md").exists(), b.getvalue())
reply["next"] = [answer("", call("bash", {"command": "id"})), answer("ok")]
b = io.StringIO()
with contextlib.redirect_stdout(b):
    routine_cli.verb_run(["--routine", "notes", "--no-notify"])
cfg.BACKEND = "synapd"
check("a declined action names the verb that would allow it",
      "vibe routine allow notes TOOL" in b.getvalue(), b.getvalue())


# ─────────────────────────────────────────────────────────────────────────────
print("10. linger")
import getpass                          # noqa: E402
routines.LINGER_DIR = SCRATCH / "linger"
routines.LINGER_DIR.mkdir()
(BIN / "loginctl").write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/loginctl.log'\n")
(BIN / "loginctl").chmod(0o755)
check("off: logind keeps no file for this account", routines.linger() is False)
rc, out = rcli()
check("the routine list says routines stop when you log out",
      "linger on" in out, out)
rc, out = rcli("linger", "on")
check("linger on asks logind, never for a password",
      calls("loginctl") == ["--no-ask-password enable-linger"] and rc == 0, (calls("loginctl"), out))
(routines.LINGER_DIR / getpass.getuser()).touch()
check("on: logind's file for this account", routines.linger() is True)
rc, out = rcli()
check("…and the list no longer says it", "linger on" not in out, out)
forget("loginctl")
rc, out = rcli("linger", "off")
check("linger off", calls("loginctl") == ["--no-ask-password disable-linger"], calls("loginctl"))
(BIN / "loginctl").write_text("#!/bin/sh\necho 'Interactive authentication required.' >&2\nexit 1\n")
rc, out = rcli("linger", "on")
check("a refusal is said, not hidden", rc == 1 and "Interactive authentication" in out, out)
(routines.LINGER_DIR / getpass.getuser()).unlink()
routines.remove("notes")
x = slash("/routine linger")
recs = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
check("the window's Routines menu is told the state after /routine",
      ["S", "linger", "off"] in recs, recs)

httpd.shutdown()
print(f"\n  {npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
