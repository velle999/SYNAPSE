"""What feedback teaches — vibe/learn.py, no network but a fake provider.

  1. Reading a line: a correction of the last work, a polite no, a new task,
     a question, words after a rating, a standing rule.
  2. The store: a lesson per job, rating again, words added (newest kept),
     a correction after ▼ and after ▲, a rule, forget, undo one step.
  3. What a turn is told: the system block (newest, standing, by age, within
     its size), the same block turn after turn, older lessons that match the
     line on the user turn, uses counted, `briefed` in a run's ledger.
  4. Following a conversation: a correction within its window and not after,
     follow-ups that still mean the first work, words after a rating, a rule.
  5. Ratings teach: xp.rate's lesson, `vibe rate --say`, `vibe learn`.
  6. The window: a correction kept before its answer, a briefing shown once,
     ▼ asks, the next line answers it, Undo / Forget / add / on-off.
  7. The REPL: /rate --say, a correction, the briefing line.
  8. The chat app: a correction from the phone, Undo under it, ▼ asks,
     /learned and /forget, a stranger teaches nothing.
  9. The station: the newest lessons, for chibi; an old ledger has none.
 10. Off: nothing learned, nothing told, every lesson kept.
 11. jobs.db from vibe 58 gains `lessons`.

Usage: learn_test.py            (from the vibe source tree)
"""
import contextlib
import http.server
import io
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import threading

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-learn-test-"))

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
from vibe import (channel, channeld, chibi_bridge, jobs, learn, learn_cli,  # noqa: E402
                  modes, secrets, serve, station, xp, xp_cli)
from vibe.llm import VibeModel           # noqa: E402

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


# ── a fake OpenRouter that keeps what it was sent ───────────────────────────
seen = []
script = []
lock = threading.Lock()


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
        with lock:
            seen.append(body)
            nxt = script.pop(0) if script else None
        if nxt is None:
            nxt = "Here is the whole of the answer you asked for, in full."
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


def wipe():
    with jobs._db() as con:
        con.execute("DELETE FROM lessons")
        con.execute("DELETE FROM ratings")


def ledger(job, task="", *, agent="", tool=True, status="done"):
    jobs.create(job, task or f"task {job}", agent=agent)
    if tool:
        jobs.event(job, "tool", "web_search {\"q\": \"x\"}")
    jobs.finish(job, status, result="ok")


def cli(fn, argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = fn(argv)
    return rc, out.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
print("1. reading a line")
for t in ("you forgot the footer", "that's too long", "too long, use three bullets",
          "No, the other folder", "you forgot the total, can you add it?",
          "why didn't you include the sources?", "the date is wrong",
          "not what I asked for", "I said three bullets", "it doesn't work"):
    check(f"a correction: {t!r}", learn.correction_in(t) and learn.keepable(t))
for t in ("fix the broken login", "No, thanks.", "Nah, leave it as is.",
          "can you find the wrong dates in the sheet?", "my calendar is too busy, move the 2pm",
          "what's missing?", "summarise my inbox", "x" * 401 + " that's wrong"):
    check(f"not a correction: {t[:50]!r}", not learn.correction_in(t))
check("\"that's wrong\" corrects, but says nothing to keep",
      learn.correction_in("that's wrong") and not learn.keepable("that's wrong"))
check("…nor \"try again\"", not learn.keepable("try again"))
check("a correction asked not to be kept is not kept",
      not learn.keepable("you forgot the footer, don't remember this"))
check("words after a rating: about the work", learn.looks_like_feedback("shorter, and in a table"))
check("…a new task is not", not learn.looks_like_feedback("now summarise my inbox"))
for t, want in (("from now on, answer in metric", True), ("never use emojis", True),
                ("going forward keep it to three bullets", True), ("never mind", False),
                ("remember to buy milk", False), ("from now on can you be brief?", False),
                ("never do that again", False), ("always", False)):
    check(f"a rule? {t!r}: {want}", bool(learn.rule_in(t)) == want, learn.rule_in(t))

# ─────────────────────────────────────────────────────────────────────────────
print("2. the store")
ledger("s1", "summarise the release notes")
rc = learn.record("s1", learn.UP)
check("▲ with no words: a lesson about what the work was, from the ledger",
      rc and rc["new"] and rc["tone"] == "keep" and rc["agents"] == ["assistant"]
      and learn.get(rc["id"])["tools"] == ["web_search"]
      and rc["text"] == "Keep doing it this way: summarise the release notes", rc)
lid = rc["id"]
rc = learn.record("s1", learn.DOWN, words="too long, three bullets")
check("rated again with words: the same lesson, changed, not new",
      rc["id"] == lid and not rc["new"] and rc["tone"] == "avoid"
      and rc["text"] == "Avoid: too long, three bullets", rc)
for i in range(8):
    learn.record("s1", learn.DOWN, words=f"note {i}")
ls = learn.get(lid)
check("words are added, and only the newest six kept",
      len(ls["words"]) == learn.WORDS_KEEP and ls["words"][-1] == "note 7"
      and ls["words"][0] == "note 2", ls["words"])
rc = learn.record("s1", learn.CORRECTION, words="and no table")
check("a correction of work rated ▼ stays ▼", learn.get(lid)["verdict"] == learn.DOWN
      and rc["tone"] == "avoid")
check("the same words twice: nothing changes",
      not learn.record("s1", learn.CORRECTION, words="and no table")["changed"])
ledger("s2", "draft the invite")
learn.record("s2", learn.UP)
rc = learn.record("s2", learn.CORRECTION, words="you forgot the date")
check("a correction of work rated ▲ becomes a correction — not LIKED: you forgot",
      learn.get(rc["id"])["verdict"] == learn.CORRECTION and rc["tone"] == "rule")
check("a correction with no words keeps nothing", learn.record("s9", learn.CORRECTION) is None)
check("a bare rating of work nobody can describe keeps nothing",
      learn.record("nowhere", learn.UP) is None)
rc = learn.record("w1", learn.DOWN, words="", task="a turn in the window", tools=["list_dir"],
                  agents=["assistant"])
check("a window turn (no ledger row) is described by its caller",
      rc and rc["text"] == "Do it differently: a turn in the window"
      and learn.get(rc["id"])["tools"] == ["list_dir"], rc)
rule = learn.add_rule("always answer in metric")
check("a rule: the person's words, nobody's job", rule["verdict"] == learn.RULE
      and rule["text"] == "always answer in metric" and learn.get(rule["id"])["job"] == "")
try:
    learn.add_rule("   ")
    check("a rule with no words is refused", False)
except ValueError:
    check("a rule with no words is refused", True)
what, back = learn.undo(lid)
check("undo a change: put back as it was",
      what == "restored" and back["words"][-1] == "note 7" and back["verdict"] == learn.DOWN,
      (what, back))
what, _ = learn.undo(lid)
check("…once: the step before that is not kept, so the lesson goes", what == "removed"
      and learn.get(lid) is None)
check("undo a new lesson: it goes", learn.undo(rule["id"])[0] == "removed"
      and learn.get(rule["id"]) is None)
check("undo what is not there: nothing", learn.undo(99999) == ("", None)
      and learn.undo("x") == ("", None))
had = learn.forget(rc["id"])
check("forget: gone, and what it was is said", had and had["id"] == rc["id"]
      and learn.get(rc["id"]) is None and learn.forget(rc["id"]) is None)
check("a person's quotes and control characters are made safe in a lesson",
      learn.clean('say "hi"\x00\x1b[31m there', 50) == "say 'hi' [31m there")

# ─────────────────────────────────────────────────────────────────────────────
print("3. what a turn is told")
wipe()
for i in range(10):
    ledger(f"p{i}", f"job number {i} about llamas")
    learn.record(f"p{i}", learn.DOWN, words=f"lesson {i}")
learn.add_rule("never use emojis")              # newest, standing
with jobs._db() as con:                         # an old standing correction
    con.execute("UPDATE lessons SET words = ? WHERE job = 'p0'",
                (json.dumps(["always cite the source"]),))
    con.execute("UPDATE lessons SET updated = datetime('now','-1 day') WHERE job = 'p0'")
allx = learn.lessons()
sel = learn.select(allx, learn.LIMIT["local"])
ids = [x["id"] for x in sel]
check("the newest two, then the standing ones, then by age — within the limit",
      len(sel) == 5 and allx[0]["id"] in ids and allx[1]["id"] in ids
      and learn.of_job("p0")["id"] in ids and learn.of_job("p6")["id"] not in ids, ids)
text, ids_r = learn.section("openrouter")
check("a remote model is told more than the local one",
      len(ids_r) == learn.LIMIT["remote"] and len(learn.section("synapd")[1]) == learn.LIMIT["local"])
check("the block says what it is: their own words, a record, never a task",
      learn.HEAD in text and 'RULE: "never use emojis"' in text and "none of it is" in text)
check("…newest first", text.index("never use emojis") < text.index("lesson 9"))
with jobs._db() as con:
    con.execute("UPDATE lessons SET words = ? WHERE job LIKE 'p%'",
                (json.dumps(["x" * 380]),))
text, ids_l = learn.section("synapd")
check("a long history shrinks to fit the local model's share, and nothing is dropped",
      len(text) <= learn.CHARS["local"] + len(learn.HEAD) + 10 and len(ids_l) == 5,
      (len(text), len(ids_l)))
wipe()
for i in range(10):
    learn.record(f"p{i}", learn.DOWN, words=f"lesson {i}")
learn.record("p0", learn.DOWN, words="the llama chart needs axis labels")
with jobs._db() as con:
    con.execute("UPDATE lessons SET updated = datetime('now','-2 day') WHERE job = 'p0'")
b = learn.brief("synapd", "draw the llama chart again with labels")
old = learn.of_job("p0")["id"]
check("an older lesson that shares the line's words rides on the user turn",
      old not in learn.section("synapd")[1] and old in b["ids"]
      and "axis labels" in b["user"] and learn.EXTRA_HEAD in b["user"], b["user"][:200])
check("…and one that does not, does not", learn.brief("synapd", "what time is it")["user"] == "")

m = VibeModel()
m.mode = modes.ASK
script[:] = ["First answer, with enough words to count."] * 3
seen.clear()
list(m.chat("tell me about llamas"))
sys1 = seen[-1]["messages"][0]["content"]
list(m.chat("and alpacas, how are they different?"))
sys2 = seen[-1]["messages"][0]["content"]
check("the system message ends with the lessons", learn.HEAD in sys1 and "lesson 9" in sys1)
check("…and is the same turn after turn while no lesson changes", sys1 == sys2)
learn.add_rule("answer in metric")
list(m.chat("how tall are they?"))
sys3 = seen[-1]["messages"][0]["content"]
check("a new lesson: the block changes, once, in place",
      sys3 != sys2 and "answer in metric" in sys3 and sys3.count(learn.HEAD) == 1
      and sys3.startswith(sys1.split(learn.HEAD)[0].rstrip()), sys3[-300:])
check("the briefing is the model's to read: briefed ids and how each reads",
      m.briefed["ids"] and m.briefed["shown"][0]["text"] == "answer in metric")
used = learn.lessons()[0]["used"]
check("a turn counts a use of every lesson it was told", used >= 1, used)
told = []
m.on_brief = told.append
script[:] = ["Answer."]
list(m.chat("one more"))
check("on_brief hears each turn's lessons", told and told[-1][0]["text"] == "answer in metric")
run = VibeModel()
run.mode = modes.ASK
run.fixed_job = "runjob1"
jobs.create("runjob1", "a run")
script[:] = ["Done with the run, here is what it found."]
list(run.chat("do the run"))
ev = [e for e in jobs.events("runjob1") if e["kind"] == "briefed"]
check("a run's ledger says which lessons it was told", ev and ev[0]["detail"].split()
      == [str(i) for i in run.briefed["ids"]], ev)

# ─────────────────────────────────────────────────────────────────────────────
print("4. following a conversation")
wipe()
now = [1000.0]
f = learn.Followup(clock=lambda: now[0])
check("nothing before any work", f.hear("you forgot the footer") is None)
f.did("f1", "write the newsletter", ["writer"], ["write_file"])
now[0] += 60
check("a new task after work teaches nothing", f.hear("summarise my inbox") is None)
rc = f.hear("you forgot the footer")
check("a correction of the work: kept, as the work's lesson, by who did it",
      rc and rc["tone"] == "rule" and rc["agents"] == ["writer"]
      and learn.of_job("f1")["task"] == "write the newsletter"
      and learn.of_job("f1")["tools"] == ["write_file"], rc)
f.did("f2", "you forgot the footer", ["writer"], [], corrected=True)
rc = f.hear("and the date is wrong")
check("a follow-up correction still means the first work",
      rc and learn.of_job("f1")["words"] == ["you forgot the footer", "and the date is wrong"]
      and learn.of_job("f2") is None, learn.of_job("f1"))
now[0] += learn.CORRECTION_WINDOW + 1
check("…but not half an hour after it ended", f.hear("you forgot the logo") is None)
f.did("f3", "plan the trip", ["assistant"], [])
f.rated_it("f3", learn.DOWN, task="plan the trip", agents=["assistant"])
now[0] += 30
rc = f.hear("shorter, and in a table")
check("words soon after ▼ are that rating's, kept with it",
      rc and learn.of_job("f3")["verdict"] == learn.DOWN
      and learn.of_job("f3")["words"] == ["shorter, and in a table"], learn.of_job("f3"))
check("…once", f.hear("shorter still") is None)
f.rated_it("f3", learn.DOWN, task="plan the trip")
now[0] += learn.RATED_WINDOW + 1
check("…and not ten minutes on", f.hear("shorter, and in a table please") is None)
rc = f.hear("from now on, always use 24-hour times")
check("a rule typed in the chat: kept as a rule, with no work needed",
      rc and rc["verdict"] == learn.RULE and rc["text"] == "from now on, always use 24-hour times")
f.forget()
check("a new conversation corrects nothing earlier", f.work is None and f.rated is None)

# ─────────────────────────────────────────────────────────────────────────────
print("5. ratings teach")
wipe()
ledger("r1", "find a cheap flight")
out = xp.rate("r1", "up")
check("a rating returns its lesson", out["lesson"] and out["lesson"]["tone"] == "keep"
      and out["lesson"]["text"] == "Keep doing it this way: find a cheap flight", out["lesson"])
out = xp.rate("r1", "up")
check("the same rating again: no lesson to show", out["same"] and out["lesson"] is None)
out = xp.rate("r1", "up", words="loved the price table")
check("…unless it brings words", out["lesson"]["text"] == "Keep: loved the price table")
check("the words never change the XP", out["gains"] == {"assistant": 0})
ledger("r2", "tidy the notes", agent="writer")
rc, txt = cli(xp_cli.verb_rate, ["down", "r2", "--say", "too", "wordy"])
check("vibe rate down JOB --say WORDS: rated, and the lesson said with its undo",
      rc == 0 and xp.rated("r2") == "down" and "writer learned: Avoid: too wordy" in txt
      and "vibe learn undo" in txt, txt)
rc, txt = cli(xp_cli.verb_rate, ["down", "--say"])
check("--say with no words is refused", rc == 1 and "needs the words" in txt, txt)
rc, txt = cli(learn_cli.verb_learn, [])
check("vibe learn: every lesson, newest first, with what kind and who",
      rc == 0 and txt.index("too wordy") < txt.index("price table")
      and "missed · writer" in txt and "Learning is on" in txt, txt)
rc, txt = cli(learn_cli.verb_learn, ["add", "never", "use", "emojis"])
rid = learn.lessons()[0]["id"]
check("vibe learn add: a rule", rc == 0 and learn.get(rid)["verdict"] == learn.RULE
      and "never use emojis" in txt)
rc, txt = cli(learn_cli.verb_learn, ["show", str(learn.of_job("r2")["id"])])
check("vibe learn show: the words, the work, and how later work is told it",
      rc == 0 and "“too wordy”" in txt and "the work: tidy the notes" in txt
      and 'told to later work as:' in txt and 'DISLIKED: "too wordy"' in txt, txt)
rc, txt = cli(learn_cli.verb_learn, ["undo"])
check("vibe learn undo: the newest change taken back", "Removed: never use emojis" in txt
      and learn.get(rid) is None, txt)
rc, txt = cli(learn_cli.verb_learn, ["forget", "424242"])
check("vibe learn forget: an id that is not there is said", rc == 1 and "no lesson" in txt)
rc, txt = cli(learn_cli.verb_learn, ["off"])
check("vibe learn off: written, and said", rc == 0 and not learn.enabled()
      and "off" in cfg.env_file_get(learn.SETTING), txt)
cli(learn_cli.verb_learn, ["on"])
check("vibe learn on: the line goes", learn.enabled() and cfg.env_file_get(learn.SETTING) == "")

# ─────────────────────────────────────────────────────────────────────────────
print("6. the window")
wipe()
wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))
eng.mode = modes.AGENT


def turn(text):
    wire_out.seek(0)
    wire_out.truncate()
    eng._run_turn(text)
    return [ln.split("\t") for ln in wire_out.getvalue().splitlines()]


def cmd(line):
    wire_out.seek(0)
    wire_out.truncate()
    eng.command(line)
    return [ln.split("\t") for ln in wire_out.getvalue().splitlines()]


def L(recs, kind=None):
    out = [json.loads(serve.dec(r[1])) for r in recs if r[0] == "L"]
    return [x for x in out if kind is None or x["kind"] == kind]


script[:] = [answer("", call("list_dir", {"path": str(SCRATCH)})),
             "There are several files in the scratch folder."]
recs = turn("what is in the scratch folder?")
check("a first turn with nothing learned shows no briefing", L(recs, "briefed") == [])
script[:] = ["Here it is again, in three short bullets as you asked."]
recs = turn("too long, three bullets")
tags = [r[0] for r in recs]
lr = L(recs, "learned")
check("a correction: kept and shown before its answer",
      lr and lr[0]["tone"] == "rule" and lr[0]["text"] == "too long, three bullets"
      and tags.index("L") < tags.index("T"), recs)
br = L(recs, "briefed")
check("…and the redo is told it: a briefing with that lesson",
      br and br[0]["rules"][0]["text"] == "too long, three bullets", br)
check("the window's list comes with it", L(recs, "list") and
      L(recs, "list")[0]["lessons"][0]["text"] == "too long, three bullets")
script[:] = ["Another plain answer about the weather today."]
recs = turn("what's the weather like?")
check("a turn told the same lessons shows no briefing again", L(recs, "briefed") == [], recs)
script[:] = [answer("", call("list_dir", {"path": str(SCRATCH)})), "Listed it for you here."]
recs = turn("list the scratch folder")
job = [serve.dec(f) for r in recs if r[0] == "R" for f in r[1:]][0]
recs = cmd(f"rate {job} down")
rr = [[serve.dec(f) for f in r[1:]] for r in recs if r[0] == "R"]
check("▼ in the window asks what it should have done, marked for the input box",
      rr and rr[0][0] == "" and "Say what it should have done" in rr[0][1]
      and rr[0][2] == "ask", rr)
lr = L(recs, "learned")
check("…and keeps the miss as a lesson about that turn",
      lr and lr[0]["tone"] == "avoid" and lr[0]["task"] == "list the scratch folder", lr)
script[:] = ["Sorted by size, biggest first, as you like it."]
recs = turn("it should have sorted them by size")
lr = L(recs, "learned")
check("the next line answers it: the words kept with that rating",
      lr and lr[0]["text"] == "Avoid: it should have sorted them by size" and not lr[0]["new"], lr)
lid = lr[0]["id"]
recs = cmd(f"unlearn {lid}")
check("unlearn: the change taken back, and the list re-sent",
      L(recs, "undone") and L(recs, "undone")[0]["what"] == "restored"
      and learn.get(lid)["words"] == [], recs)
recs = cmd(f"forget {lid}")
check("forget: gone, and said", L(recs, "forgot") and learn.get(lid) is None)
recs = cmd("learn " + serve.enc("always answer in metric"))
check("learn TEXT: a rule, shown as learned", L(recs, "learned")
      and L(recs, "learned")[0]["verdict"] == learn.RULE)
recs = cmd("learning off")
check("learning off: off, and the S record says so", not learn.enabled()
      and ["S", "learning", "off"] in recs and L(recs, "list")[0]["on"] is False, recs)
cmd("learning on")
recs = turn("/learn")
xs = [serve.dec(r[-1]) for r in recs if r[0] == "X"]
check("/learn lists in the window", xs and "always answer in metric" in xs[0]
      and "too long, three bullets" in xs[0], xs)
recs = turn("/learn add never use emojis")
xs = [serve.dec(r[-1]) for r in recs if r[0] == "X"]
check("/learn add: kept, and its undo said in the window's own form",
      xs and "never use emojis" in xs[0] and "/learn undo" in xs[0]
      and "vibe learn undo" not in xs[0] and L(recs, "list"), xs)
recs = cmd("reset")
check("a reset: the next line corrects nothing before it", eng.follow.work is None)

# ─────────────────────────────────────────────────────────────────────────────
print("7. the REPL")
wipe()
sys.argv = ["vibe"]
import main as vibe_main                 # noqa: E402

out = io.StringIO()
vibe_main.console.file = out
rm = VibeModel()
rm.mode = rm.active_mode = modes.AGENT
script[:] = [answer("", call("list_dir", {"path": str(SCRATCH)})), "Listed the folder for you."]
with contextlib.redirect_stdout(io.StringIO()):
    list(rm.chat("list it"))
target = {}
with contextlib.redirect_stdout(out):
    vibe_main._offer_rating(rm, target, "list it")
fol = learn.Followup()
with contextlib.redirect_stdout(out):
    vibe_main._rate_here(["down", "--say", "biggest", "first"], target, fol)
check("/rate down --say: rated, kept, and said with its undo",
      xp.rated(rm.job) == "down" and "Avoid: biggest first" in out.getvalue()
      and "/learn undo" in out.getvalue(), out.getvalue())
out.truncate(0)
with contextlib.redirect_stdout(out):
    vibe_main._rate_here(["down"], target, fol)
check("…rated again with no words: nothing new to say", "learned" not in out.getvalue())
on_brief = vibe_main._briefer()
out.truncate(0)
on_brief([{"id": 1, "tone": "avoid", "text": "Avoid: biggest first"}])
on_brief([{"id": 1, "tone": "avoid", "text": "Avoid: biggest first"}])
check("the briefing line, once while the lessons are the same",
      out.getvalue().count("briefed with your feedback") == 1, out.getvalue())
on_brief.reset()
on_brief([{"id": 1, "tone": "avoid", "text": "Avoid: biggest first"}])
check("…and again after a reset", out.getvalue().count("briefed with your feedback") == 2)
check("/learn is a REPL verb", "learn" in vibe_main._REPL_VERBS and "learn" in vibe_main._VERBS)

# ─────────────────────────────────────────────────────────────────────────────
print("8. the chat app")
wipe()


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
d = channeld.Daemon(stub, spawn=lambda job: "")
ev = {"type": "message", "private": True, "chat": OWNER, "user": OWNER, "name": "p"}
d.on_message(dict(ev, text="write the newsletter"))
first = d.convo[OWNER]["jobs"][-1]
channel.spool_take(first)
ledger(first, "write the newsletter", agent="writer")
n = len(stub.sent)
d.on_message(dict(ev, text="you forgot the footer"))
said = stub.sent[n:]
check("a correction from the phone: kept, said, with Undo under it",
      said and "writer learned: you forgot the footer" in said[0][0]
      and "write the newsletter" in said[0][0]
      and said[0][1] and said[0][1][0][1].startswith("lu:"), said)
check("…and still run as a task", d.convo[OWNER]["jobs"][-1] != first)
second = d.convo[OWNER]["jobs"][-1]
channel.spool_take(second)
ledger(second, "you forgot the footer", agent="writer")
d.on_message(dict(ev, text="and the date is wrong"))
check("a follow-up still means the first work",
      learn.of_job(first)["words"] == ["you forgot the footer", "and the date is wrong"]
      and learn.of_job(second) is None)
lid = learn.of_job(first)["id"]
d.on_button({"user": OWNER, "chat": OWNER, "query": "q", "data": f"lu:{lid}", "name": "p"})
check("Undo: the last change taken back, and the toast says so",
      stub.acks[-1].startswith("Put back as it was") and
      learn.of_job(first)["words"] == ["you forgot the footer"], stub.acks)
d.on_button({"user": 999, "chat": 999, "query": "q", "data": f"lu:{lid}", "name": "x"})
check("…an account that is not paired undoes nothing", "owner" in stub.acks[-1]
      and learn.get(lid) is not None)
ledger("c-ok", "find the receipts", agent="researcher")
n = len(stub.sent)
d.on_button({"user": OWNER, "chat": OWNER, "query": "q", "data": "r-:c-ok", "name": "p"})
check("▼ Missed: the lesson said, with Undo, and asked what it should have done",
      stub.sent[n:] and "researcher learned" in stub.sent[n][0]
      and "Reply with what it should have done" in stub.sent[n][0], stub.sent[n:])
n = len(stub.sent)
d.on_message(dict(ev, text="should have searched the email too"))
check("…the reply is kept with that rating",
      learn.of_job("c-ok")["words"] == ["should have searched the email too"], learn.of_job("c-ok"))
d.on_message(dict(ev, text="from now on, put totals at the top"))
check("a rule from the phone", learn.lessons()[0]["verdict"] == learn.RULE)
d.on_message(dict(ev, text="/learned"))
lst = stub.sent[-1][0]
check("/learned lists them, newest first, with their numbers",
      "put totals at the top" in lst and "/forget ID" in lst and "should have searched" in lst
      and lst.index("put totals") < lst.index("should have searched"), lst)
rid = learn.lessons()[0]["id"]
d.on_message(dict(ev, text=f"/forget {rid}"))
check("/forget ID", learn.get(rid) is None and "Forgot: " in stub.sent[-1][0])
before = len(learn.lessons())
d.on_message(dict(ev, user=999, chat=999, text="you forgot the footer"))
check("a stranger's message teaches nothing", len(learn.lessons()) == before)
check("/learned and /forget are in the menu",
      {"learned", "forget"} <= {c[0] for c in channeld.COMMANDS})
d.on_message(dict(ev, text="/new"))
check("/new: the next message corrects nothing before it", OWNER not in d.follow)
channel.load = real_load

# ─────────────────────────────────────────────────────────────────────────────
print("9. the station")
wipe()
learn.record("st1", learn.DOWN, words="too long", task="a task", agents=["coder"])
learn.add_rule("never use emojis")
s = station.snapshot()
check("the newest lessons, newest last, as chibi reads them",
      [x["text"] for x in s["lessons"]] == ["Avoid: too long", "never use emojis"]
      and s["lessons"][0]["agents"] == ["coder"] and s["lessons"][0]["updated"], s["lessons"])
v58 = SCRATCH / "v58.db"
con = sqlite3.connect(v58)
con.executescript(jobs.SCHEMA.split("CREATE TABLE IF NOT EXISTS lessons")[0])
con.close()
os.environ["VIBE_JOBS_DB"] = str(v58)
s = station.snapshot()
check("a ledger from before lessons: none, and it is not given the table",
      s["lessons"] == [] and "lessons" not in [r[0] for r in sqlite3.connect(v58).execute(
          "SELECT name FROM sqlite_master WHERE type='table'")])
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")

# ─────────────────────────────────────────────────────────────────────────────
print("10. off")
learn.set_enabled(False)
before = len(learn.lessons())
ledger("o1", "something")
out = xp.rate("o1", "down", words="nope, too long")
f = learn.Followup()
f.did("o1", "something", ["assistant"], [])
check("off: a rating keeps its XP and teaches nothing", out["lesson"] is None
      and xp.rated("o1") == "down" and len(learn.lessons()) == before)
check("…a correction teaches nothing", f.hear("you forgot the footer") is None)
check("…no turn is told anything", learn.brief("openrouter", "x")["ids"] == []
      and learn.section("openrouter") == ("", []))
check("…and every lesson is kept for later", len(learn.lessons()) == before > 0)
learn.set_enabled(True)
check("on again: they are used", learn.section("openrouter")[1])

# ─────────────────────────────────────────────────────────────────────────────
print("11. jobs.db from vibe 58")
os.environ["VIBE_JOBS_DB"] = str(v58)
jobs.recent(1)
tables = [r[0] for r in sqlite3.connect(v58).execute("SELECT name FROM sqlite_master WHERE type='table'")]
check("a vibe 58 ledger gains `lessons` the first time vibe writes to it",
      "lessons" in tables and learn.lessons() == [])

httpd.shutdown()
print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
