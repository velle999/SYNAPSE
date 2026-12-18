"""Quests (vibe/quests.py): the next step toward one of your goals.

  1. A quest IS a goal's step: added, finished and dropped through the
     milestones, so `vibe goal` and `vibe quest` agree.
  2. The active quest: chosen, moved on by Next, and after Done the goal's
     next step, then any goal's.
  3. Done when: a file that exists looks done; what is asked after a play.
  4. The score: quests done, and the daily streak — no XP.
  5. Suggest: ONE model call, at most three steps, none that only plan,
     none already there; refused under E-STOP.
  6. `vibe quest`: add, set, done, next, drop, play (a run, then the question).
  7. The window: S quest, Play as a turn then S questask, Done as S
     questdone, Not yet, /quest typed, a new conversation.
  8. The chat app: /quest with Play / Done / Next, the buttons, the question
     after a played quest, /new, /xp.
  9. The prompt: the quest line, /quest play as a turn of this conversation.

Scratch everything, as estop_test.py does.
"""
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import urllib.parse
import http.server

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-quests-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_STATE_HOME"] = str(SCRATCH / "state")
os.environ["XDG_CACHE_HOME"] = str(SCRATCH / "cache")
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


class FakeLLM(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(json.loads(self.rfile.read(n)))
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
from vibe import (channel, channel_cli, channeld, chibi_bridge, halt, jobs,  # noqa: E402
                  quests, secrets, serve, xp, xp_cli)
from vibe import productivity as P  # noqa: E402
from vibe.store import connect  # noqa: E402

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


def printed(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = fn(*a, **kw)
    return rc, out.getvalue()


def wipe():
    with connect() as c:
        for t in ("milestones", "goals", "quest_steps", "quest_state"):
            c.execute(f"DELETE FROM {t}")


# ─────────────────────────────────────────────────────────────────────────────
print("1. a quest is a goal's step")

check("no goal: a quest says to make one first", "/goal add" in quests.card(None))
try:
    quests.add("Pick a generator")
    check("a quest with no goal to go toward is refused", False)
except quests.QuestError as e:
    check("a quest with no goal to go toward is refused", "vibe goal add" in str(e), e)
site = P.goal_add("Ship the photo site")
q1 = quests.add("Pick a static site generator",
                task="Compare Hugo, Zola and Eleventy for a photo gallery")
q2 = quests.add("Write the index page", done_when=str(SCRATCH / "site" / "index.html"))
g = P.goal_get(site["id"])
check("each quest is a milestone of the goal, in order",
      [m["title"] for m in g["milestones"]] == ["Pick a static site generator", "Write the index page"]
      and [m["id"] for m in g["milestones"]] == [q1["id"], q2["id"]], g["milestones"])
check("…carrying its task and done-when beside it",
      q1["task"].startswith("Compare Hugo") and q2["done_when"].endswith("index.html")
      and not q1["suggested"], (q1, q2))
check("a step added with `vibe goal milestone` is a quest too",
      quests.get(P.goal_milestone(site["id"], "Buy the domain")["milestones"][-1]["id"])["task"] is None)
check("open_quests lists all three", len(quests.open_quests()) == 3)
try:
    quests.add("   ")
    check("a quest with no words is refused", False)
except quests.QuestError:
    check("a quest with no words is refused", True)
other = P.goal_add("Run a 10k")
q4 = quests.add("Run 5k twice this week", goal_id=other["id"])
check("--goal puts it on that goal", q4["goal"] == "Run a 10k", q4)
try:
    quests.add("x", goal_id=999)
    check("an unknown goal is refused", False)
except quests.QuestError as e:
    check("an unknown goal is refused", "#999" in str(e), e)

# ─────────────────────────────────────────────────────────────────────────────
print("2. the active quest")

check("the first open step is active when none was chosen", quests.active()["id"] == q1["id"])
check("next moves on", quests.next_quest()["id"] == q2["id"] and quests.active()["id"] == q2["id"])
quests.next_quest()
quests.next_quest()
check("…through every goal's steps", quests.active()["id"] == q4["id"])
check("…and round again at the end", quests.next_quest()["id"] == q1["id"])
quests.set_active(q2["id"])
done_q, nxt = quests.done()
check("done finishes the active quest's milestone",
      done_q["completed"] and P.goal_get(site["id"])["milestones"][1]["completed"], done_q)
check("…and the same goal's next open step is active",
      nxt["id"] == q1["id"] and quests.active()["id"] == q1["id"], nxt)
check("…and the goal's progress follows its steps (1 of 3)",
      P.goal_get(site["id"])["progress"] == 33, P.goal_get(site["id"])["progress"])
try:
    quests.done(q2["id"])
    check("a quest done twice is refused", False)
except quests.QuestError as e:
    check("a quest done twice is refused", "done already" in str(e), e)
try:
    quests.set_active(q2["id"])
    check("a done quest cannot be made active", False)
except quests.QuestError:
    check("a done quest cannot be made active", True)
quests.done(q1["id"])
_, nxt = quests.done(quests.open_quests()[0]["id"])    # Buy the domain: the last of the site
check("the goal's last step done: it is completed, and another goal's step is active",
      P.goal_get(site["id"])["status"] == "completed" and nxt["id"] == q4["id"], nxt)
check("a completed goal's steps are not open quests",
      [q["id"] for q in quests.open_quests()] == [q4["id"]])
quests.done(q4["id"])
check("nothing open: no active quest, and the card says how to add one",
      quests.active() is None and "/quest add" in quests.card(None))

# ─────────────────────────────────────────────────────────────────────────────
print("3. done when")

g3 = P.goal_add("Write the blog")
target = SCRATCH / "blog" / "post.md"
q5 = quests.add("Draft the first post", done_when=str(target))
check("a missing file does not look done", not q5["looks_done"])
check("…so the question after a play asks", quests.ask_after(q5).startswith("Did that finish"))
target.parent.mkdir(parents=True)
target.write_text("# hello\n")
q5 = quests.get(q5["id"])
check("the file there: it looks done", q5["looks_done"])
check("…and the question, first, then that its file is there",
      quests.ask_after(q5).startswith("Is the quest “Draft the first post” done? Its file is there: ")
      and quests.ask_after(q5).endswith("post.md"), quests.ask_after(q5))
check("the card says it looks done", "looks done" in quests.card(q5))
check("~ is the home folder", quests.looks_done({"done_when": "~"}))
q5 = quests.set_fields(q5["id"], task="Draft the first post in post.md", done_when="-")
check("set: a task, and '-' clears done-when", q5["task"].startswith("Draft") and q5["done_when"] is None, q5)
check("the played task names the goal and the step",
      "Write the blog" in quests.task_text(q5) and quests.task_text(q5).startswith("Draft the first post in"))

# ─────────────────────────────────────────────────────────────────────────────
print("4. the score")

wipe()
today = time.strftime("%Y-%m-%d")
from datetime import date, timedelta  # noqa: E402
td = date.fromisoformat(today)
check("nothing done: no score", quests.stats() == {"done": 0, "streak": 0, "today": False})
gs = P.goal_add("Streaks")
ids = [quests.add(f"step {i}", gs["id"])["id"] for i in range(6)]


def done_on(mid, d):
    with connect() as c:
        c.execute("UPDATE milestones SET completed = 1, completed_at = ? WHERE id = ?",
                  (f"{d.isoformat()} 12:00:00", mid))


done_on(ids[0], td - timedelta(days=1))
done_on(ids[1], td - timedelta(days=2))
st = quests.stats(td)
check("two days in a row up to yesterday: a 2-day streak, still alive today",
      st == {"done": 2, "streak": 2, "today": False}, st)
done_on(ids[2], td)
done_on(ids[3], td)
st = quests.stats(td)
check("two today: still one day, the streak is 3", st["streak"] == 3 and st["done"] == 4 and st["today"], st)
check("a gap ends it", quests.stats(td + timedelta(days=2))["streak"] == 0)
done_on(ids[4], td - timedelta(days=4))
check("a day before the gap does not count", quests.stats(td)["streak"] == 3)
check("the score line", quests.score_line(quests.stats(td)) == "5 quests done · 3-day streak",
      quests.score_line(quests.stats(td)))
before = xp.table()
quests.done(ids[5])
check("a quest done gives no XP", xp.table() == before)
rc, out = printed(xp_cli.verb_xp, [])
check("/xp shows quests done and the streak, and says they give no XP",
      "6 quests done · 3-day streak (quests give no XP)" in out, out)

# ─────────────────────────────────────────────────────────────────────────────
print("5. suggest")

wipe()
gg = P.goal_add("Learn Rust")
quests.add("Install rustup", gg["id"])
asked = []


def fake(prompt):
    asked.append(prompt)
    return ("Here you go:\n"
            "- **Read chapter 3 of the Book** | Summarise chapter 3 of the Rust Book for me\n"
            "- Make a plan for the next month\n"
            "- Install rustup\n"
            "2. Write a guessing game |\n"
            "- Break it down into smaller steps\n"
            "* Solve five Rustlings exercises | List the first five Rustlings exercises\n"
            "- One step too many\n")


got = quests.suggest(ask=fake)
check("one call", len(asked) == 1)
check("the prompt names the goal and the steps it has", "Learn Rust" in asked[0]
      and "- Install rustup" in asked[0] and "up to 3" in asked[0], asked[0])
check("at most three come back, without plans, without one already there",
      [q["title"] for q in got] == ["Read chapter 3 of the Book", "Write a guessing game",
                                    "Solve five Rustlings exercises"], [q["title"] for q in got])
check("…marked suggested, with the task to hand over when there is one",
      all(q["suggested"] for q in got) and got[0]["task"].startswith("Summarise chapter 3")
      and not got[1]["task"], got)
check("…on the goal, as its steps", len(P.goal_get(gg["id"])["milestones"]) == 4)
check("the card marks a suggested quest", "✦ suggested" in quests.card(quests.get(got[0]["id"])))
asked.clear()
check("nothing new back: nothing added", quests.suggest(ask=lambda p: "- Install rustup\n") == [])
halt.hold("the test")
try:
    quests.suggest(ask=lambda p: asked.append(p) or "")
    check("under E-STOP suggest is refused, and no model is asked", False)
except quests.QuestError as e:
    check("under E-STOP suggest is refused, and no model is asked", not asked and "E-STOP" in str(e), e)
halt.release()
seen.clear()
replies[:] = [{"role": "assistant", "content": "- Build a CLI todo app | Start a cargo project"}]
got = quests.suggest()
check("by default: one request to the chosen model, with no tools",
      len(seen) == 1 and not seen[0].get("tools") and got and got[0]["title"] == "Build a CLI todo app",
      (len(seen), seen[0].get("tools") if seen else None, got))

# ─────────────────────────────────────────────────────────────────────────────
print("6. vibe quest")

wipe()
rc, out = printed(quests.verb_quest, ["add", "Something"])
check("add with no goal says to make one", rc == 1 and "vibe goal add" in out, out)
P.goal_add("Tidy the garage")
rc, out = printed(quests.verb_quest, ["add", "Sort", "the", "shelves", "--task", "Make a shelf list",
                                      "--done-when", str(SCRATCH / "shelves.txt")])
q = quests.active()
check("add: the words, --task, --done-when", rc == 0 and q["title"] == "Sort the shelves"
      and q["task"] == "Make a shelf list" and q["done_when"].endswith("shelves.txt"), (out, q))
printed(quests.verb_quest, ["add", "Sweep"])
rc, out = printed(quests.verb_quest, [])
check("with no words: the active quest, then the open ones",
      out.startswith(f"Quest #{q['id']} — Sort the shelves") and "Open:" in out and "Sweep" in out, out)
rc, out = printed(quests.verb_quest, ["set", str(q["id"]), "--task", "-"])
check("set --task - clears it", rc == 0 and quests.get(q["id"])["task"] is None, out)
rc, out = printed(quests.verb_quest, ["set", str(q["id"])])
check("set with nothing to set prints usage", rc == 2 and "usage" in out)
rc, out = printed(quests.verb_quest, ["next"])
check("next", "Sweep" in out.splitlines()[0], out)
rc, out = printed(quests.verb_quest, ["done"])
check("done: says the score, and what is next",
      rc == 0 and "Quest done: Sweep." in out and "Next: #" in out and "Sort the shelves" in out, out)
rc, out = printed(quests.verb_quest, ["done", "#999"])
check("done of an unknown one fails", rc == 1 and "no quest #999" in out, out)
rc, out = printed(quests.verb_quest, ["drop", "nope"])
check("drop of a word fails", rc == 1 and "not a quest number" in out, out)
rc, out = printed(quests.verb_quest, ["add", "x", "--goal"])
check("an option with no value fails", rc == 1 and "--goal needs a value" in out, out)
rc, out = printed(quests.verb_quest, ["help"])
check("help says quests give no XP", "no XP" in out)
sw = quests.add("Throw out the paint")
rc, out = printed(quests.verb_quest, ["drop", str(sw["id"])])
check("drop takes the step off its goal",
      rc == 0 and quests.get(sw["id"]) is None
      and all(m["title"] != "Throw out the paint" for m in P.goal_all()[0]["milestones"]), out)
seen.clear()
replies[:] = [{"role": "assistant", "content": "Shelf list: tools, paint, bikes."}]
q = quests.active()
rc, out = printed(quests.verb_quest, ["play"])
j = jobs.recent(1)[0] if hasattr(jobs, "recent") else None
check("play: the quest's words to the model, naming the goal",
      len(seen) == 1 and "Tidy the garage" in json.dumps(seen[0]), len(seen))
last = quests.get(q["id"])
check("…the run is remembered on the quest", bool(last["last_job"]), last)
jj = jobs.get(last["last_job"])
check("…as a run from the quest, whose events name it",
      jj["origin"] == "quest" and any(e["kind"] == "quest" and "Sort the shelves" in e["detail"]
                                      for e in jobs.events(jj["id"])), dict(jj))
check("…and with nobody at the terminal it says how to finish it, and finishes nothing",
      f"vibe quest done {q['id']}" in out and not quests.get(q["id"])["completed"], out)

# ─────────────────────────────────────────────────────────────────────────────
print("7. the window")

wipe()
wout = io.StringIO()
eng = serve.Server(serve.Wire(wout))


def recs(tag):
    return [[serve.dec(f) for f in ln.split("\t")[1:]]
            for ln in wout.getvalue().splitlines() if ln.split("\t")[0] == tag]


def S(name):
    return [r[1] for r in recs("S") if r[0] == name]


def clear():
    wout.truncate(0)
    wout.seek(0)


def ask(text):
    clear()
    eng.command("ask " + urllib.parse.quote(text))
    eng._turn.join(timeout=30)


def cmd(c):
    clear()
    eng.command(c)


eng.emit_state()
check("no quest: S quest is empty", S("quest") == [""], S("quest"))
P.goal_add("Ship the photo site")
qa = quests.add("Pick a generator", task="Compare Hugo and Zola for a photo gallery")
qb = quests.add("Write the index page")
cmd("quest")
w = json.loads(S("quest")[-1])
check("S quest: the active one, its goal, task and the score",
      w["id"] == qa["id"] and w["goal"] == "Ship the photo site" and w["task"].startswith("Compare")
      and w["open"] == 2 and w["done"] == 0 and w["streak"] == 0 and w["looks_done"] is False, w)
seen.clear()
replies[:] = [{"role": "assistant", "content": "Zola: one binary, fast."}]
cmd(f"quest play {qa['id']}")
eng._turn.join(timeout=30)
check("Play is a turn: the quest's task reaches the model",
      seen and "Compare Hugo and Zola" in json.dumps(seen[0]["messages"][-1]), len(seen))
check("…as work for the assistant, never the shell", "shell" not in [r[0] for r in recs("M")]
      and not recs("C"), (recs("M"), recs("C")))
check("…shown as the person's line", any("Compare Hugo and Zola" in r[0] for r in recs("U")), recs("U"))
qs = S("questask")
check("…and when it ends, S questask asks whether it is done",
      qs and json.loads(qs[-1])["id"] == qa["id"] and json.loads(qs[-1])["ask"].startswith("Did that finish"), qs)
check("…and nothing is done by the run", not quests.get(qa["id"])["completed"])
cmd("quest later")
check("Not yet: the question goes, the quest stays", S("questask") == [""] and not quests.get(qa["id"])["completed"])
cmd(f"quest done {qa['id']}")
check("Done: S questdone says it and what is next",
      S("questdone") and S("questdone")[-1].startswith("Quest done: Pick a generator. 1 quest done · 1-day streak")
      and "Next: Write the index page" in S("questdone")[-1], S("questdone"))
check("…and S quest is the next one", json.loads(S("quest")[-1])["id"] == qb["id"])
check("…with no line in the conversation", not recs("K"))
cmd("quest next")
check("Next with one open quest leaves it", json.loads(S("quest")[-1])["id"] == qb["id"])
ask("/quest")
x = recs("X")
check("/quest typed: the card, as the other verbs' records",
      x and x[-1][1].startswith(f"Quest #{qb['id']} — Write the index page"), x)
ask("vibe quest add Upload the photos")
check("`vibe quest add` typed in the window is /quest add",
      any(q["title"] == "Upload the photos" for q in quests.open_quests()), recs("X"))
seen.clear()
replies[:] = [{"role": "assistant", "content": "Here is index.html."}]
ask("/quest play")
check("/quest play typed is a turn of its own, then the question",
      seen and "Write the index page" in json.dumps(seen[0]["messages"][-1])
      and json.loads(S("questask")[-1])["id"] == qb["id"], (len(seen), S("questask")))
ask("/quest done")
k = recs("K")
check("/quest done typed is a line of the conversation",
      k and k[-1][0].startswith("Quest done: Write the index page."), k)
check("…and the question goes", S("questask")[:1] == [""], S("questask"))
seen.clear()
ask("/quest play 999")
check("/quest play of no open quest reaches no model, and says so",
      not seen and recs("A") and "No open quest" in recs("A")[-1][0], recs("A"))
act = quests.active()
quests.played(act["id"], "earlier-run")
halt.hold("the test")
seen.clear()
cmd("quest play")
eng._turn.join(timeout=30)
check("under E-STOP Play reaches no model, and asks nothing",
      not seen and not [s for s in S("questask") if s], (len(seen), S("questask")))
check("…and the quest keeps the run it had", quests.get(act["id"])["last_job"] == "earlier-run",
      quests.get(act["id"])["last_job"])
halt.release()
cmd("reset")
check("a new conversation opens on the quest", S("quest") and json.loads(S("quest")[-1])["title"] == "Upload the photos",
      S("quest"))

# ─────────────────────────────────────────────────────────────────────────────
print("8. the chat app")

wipe()
OWNER = 4242
secrets.put("telegram", "123:" + "A" * 35)
channel.save({"kind": "telegram", "bot": "test_vibe_bot",
              "owners": [{"id": OWNER, "chat": OWNER, "name": "o"}]})
spawned, said_back, sent, acks = [], [], [], []
d = channeld.Daemon(channel.transport(), spawn=lambda job: spawned.append(job) or "")
d.reply = lambda ev, text, mono=False: said_back.append(text)
d.t.send = lambda chat, text, reply_to=0, mono=False, buttons=None: sent.append((text, buttons)) or {}
d.t.answer_button = lambda q, text="", notice=True: acks.append(text)
d.t.typing = lambda chat: None


def msg(text):
    d.handle({"type": "message", "user": OWNER, "chat": OWNER, "private": True, "name": "o",
              "text": text, "msg": len(said_back) + 1, "date": int(time.time())})


def press(data):
    d.handle({"type": "button", "user": OWNER, "chat": OWNER, "data": data, "query": "q1",
              "msg": 7})


check("the menu has /quest", "quest" in {c[0] for c in channeld.COMMANDS})
msg("/quest")
check("no goal: /quest says to make one, with no buttons",
      sent and "/goal add" in sent[-1][0] and sent[-1][1] is None, sent[-1:])
P.goal_add("Ship the photo site")
qa = quests.add("Pick a generator", task="Compare Hugo and Zola")
qb = quests.add("Write the index page")
msg("/quest")
text, buttons = sent[-1]
check("/quest: the card with Play / Done / Next",
      text.startswith(f"Quest #{qa['id']} — Pick a generator")
      and [b[1] for b in buttons] == [f"qp:{qa['id']}", f"qd:{qa['id']}", "qn:"], sent[-1])
press("qn:")
check("Next: the next one's card", sent[-1][0].startswith(f"Quest #{qb['id']}"), sent[-1])
taught = []
real_learn = d.learn_from
d.learn_from = lambda ev, text, conv, job: taught.append(text)
press(f"qp:{qa['id']}")
d.learn_from = real_learn
spool = json.loads((channel.spool_dir() / f"{spawned[-1]}.json").read_text()) if spawned else {}
check("Play starts the quest as a task of this chat, marked with the quest",
      spawned and "Compare Hugo and Zola" in spool.get("task", "") and spool.get("quest") == qa["id"],
      spool)
check("…acknowledged as started", acks[-1] == "Started.", acks)
check("…and a played quest's words are not read as a correction", taught == [], taught)

# The job's own process: the answer, then the question.
said = []
channel.say = lambda text, chat=0, reply_to=0, mono=False, buttons=None: said.append((text, buttons)) or ""
replies[:] = [{"role": "assistant", "content": "Zola."}]
job = spawned[-1]
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    channel_cli.run_job(job)
check("after the run: whether it is done, with Done and Not yet",
      said and said[-1][0].startswith("Did that finish the quest “Pick a generator”")
      and [b[1] for b in said[-1][1]] == [f"qd:{qa['id']}", f"qx:{qa['id']}"], said[-1:])
check("…the run is remembered on the quest", quests.get(qa["id"])["last_job"] == job)
check("…and the run finished nothing", not quests.get(qa["id"])["completed"])
press(f"qx:{qa['id']}")
check("Not yet leaves it open", acks[-1] == "Still open." and not quests.get(qa["id"])["completed"])
press(f"qd:{qa['id']}")
check("Done finishes it, and shows the next with its buttons",
      quests.get(qa["id"])["completed"] and sent[-1][0].startswith("Quest done: Pick a generator.")
      and f"Quest #{qb['id']}" in sent[-1][0] and sent[-1][1][0][1] == f"qp:{qb['id']}", sent[-1])
press(f"qd:{qa['id']}")
check("Done twice says so", "done already" in acks[-1], acks[-1:])
halt.hold("the test")
n = len(spawned)
press(f"qp:{qb['id']}")
check("under E-STOP Play starts nothing and is not acknowledged as started",
      len(spawned) == n and acks[-1] == "Not started.", acks[-1:])
halt.release()
msg("/new")
check("/new opens on the quest", sent[-1][0].startswith(f"Quest #{qb['id']}"), sent[-1])
msg("/quest add Upload the photos")
up = [q for q in quests.open_quests() if q["title"] == "Upload the photos"]
check("/quest add adds a step to the active quest's goal",
      up and said_back[-1] == f"Added quest #{up[0]['id']} toward “Ship the photo site”.", said_back[-1:])
msg("/quest done")
check("/quest done finishes the active one, and shows the next",
      quests.get(qb["id"])["completed"] and sent[-1][0].startswith("Quest done: Write the index page.")
      and "Upload the photos" in sent[-1][0], sent[-1:])
quests.done()
msg("/xp")
check("/xp shows quests done", "3 quests done · 1-day streak" in said_back[-1], said_back[-1])
n = len(sent)
msg("/new")
check("/new with no open quest shows no card", len(sent) == n and said_back[-1].startswith("Starting fresh"),
      sent[n:])

# ─────────────────────────────────────────────────────────────────────────────
print("9. the prompt")

import main as vibe_main  # noqa: E402

wipe()
P.goal_add("Ship the photo site")
qa = quests.add("Pick a generator", task="Compare Hugo and Zola")
buf = io.StringIO()
vibe_main.console.file = buf
vibe_main._quest_line()
check("a new conversation at the prompt opens on the quest",
      "Quest: Pick a generator" in buf.getvalue() and "/quest play" in buf.getvalue(), buf.getvalue())
said_turns = []


class M:
    def chat(self, text, images=None):
        said_turns.append(text)
        yield "Zola."


vibe_main.stream_response = lambda it: "".join(it)
answers = iter(["y"])
import builtins  # noqa: E402
real_input = builtins.input
builtins.input = lambda prompt="": (said_turns.append(("asked", prompt)), next(answers))[1]
try:
    vibe_main._quest_here(M(), "play")
finally:
    builtins.input = real_input
check("/quest play at the prompt is a turn of this conversation",
      said_turns and isinstance(said_turns[0], str) and said_turns[0].startswith("Compare Hugo and Zola"),
      said_turns)
check("…then asks whether it is done, and y finishes it",
      said_turns[1][0] == "asked" and "Did that finish" in said_turns[1][1]
      and quests.get(qa["id"])["completed"], said_turns)
check("/quest is a REPL verb", "quest" in vibe_main._REPL_VERBS and "quest" in vibe_main._VERBS)

print(f"\n{npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
