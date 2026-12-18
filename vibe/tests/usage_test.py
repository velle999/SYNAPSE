"""The usage calendar — vibe/usage.py, against scratch ledgers, no network.

  1. The grid: 20 weeks to today, a column a week, a row a weekday, the week
     starting where the locale says; months named over their 1st.
  2. What is counted: jobs (a crew part or a step is not counted again),
     failed and stopped, paid requests, cost, tokens and unpriced tokens,
     nothing outside the weeks shown.
  3. Shades: nothing is 0, the busiest day 4, quarters between; a day over
     the daily limit is marked.
  4. Read only: no ledger is a calendar of nothing, and no file or table is
     made by looking.
  5. Words: the text calendar, a terminal's and a phone's, its sums, one day.
  6. `vibe usage`, every argument and every refusal.
  7. The window's D record, and /usage typed in the window.
  8. The REPL and the chat app.

Usage: usage_test.py            (from the vibe source tree)
"""
import contextlib
import datetime as dt
import io
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-usage-test-"))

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
(SCRATCH / "home").mkdir()
(SCRATCH / "run").mkdir(mode=0o700)
BIN = SCRATCH / "bin"
BIN.mkdir()
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, str(ROOT))
os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
import vibe.config as cfg                # noqa: E402
from vibe import channel, channeld, jobs, serve, spend, usage  # noqa: E402

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:400]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


def out_of(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a, **k)
    return rc, buf.getvalue()


TODAY = dt.date(2026, 12, 18)          # a Friday


def ago(n):
    return (TODAY - dt.timedelta(days=n)).isoformat()


# ─────────────────────────────────────────────────────────────────────────────
print("4. read only (first, while there is no ledger)")
cal = usage.calendar(today=TODAY, first=0)
check("no ledger: a calendar of nothing", cal["totals"]["jobs"] == 0
      and cal["totals"]["requests"] == 0 and all(x["lv"]["jobs"] == 0 for x in cal["days"]))
check("…and looking made no ledger", not (SCRATCH / "jobs.db").exists()
      and not (SCRATCH / "spend.db").exists())
old = SCRATCH / "old-jobs.db"
con = sqlite3.connect(old)
con.executescript("CREATE TABLE jobs (id TEXT PRIMARY KEY, task TEXT, status TEXT,"
                  " started DATETIME, parent TEXT);"
                  f"INSERT INTO jobs VALUES ('a', 't', 'done', '{ago(1)} 09:00:00', NULL);")
con.close()
os.environ["VIBE_JOBS_DB"] = str(old)
before = old.read_bytes()
cal = usage.calendar(today=TODAY, first=0)
check("an old ledger is read as it is", cal["totals"]["jobs"] == 1)
check("…and not changed: no table added, not a byte", old.read_bytes() == before)
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")

# ── the ledgers ─────────────────────────────────────────────────────────────
for job, back, status, parent in (
        ("a1", 0, "done", None), ("a2", 0, "failed", None), ("a3", 0, "done", None),
        ("a1.1", 0, "done", "a1"), ("a1.2", 0, "done", "a1"),     # crew parts
        ("b1", 2, "stopped", None), ("c1", 9, "done", None),
        ("c2", 9, "done", None), ("c3", 9, "done", None), ("c4", 9, "done", None),
        ("c5", 9, "done", None), ("c6", 9, "done", None),
        ("d1", 40, "done", None), ("z1", 200, "done", None)):    # z1: long before
    jobs.create(job, "a task", parent=parent) if parent else jobs.create(job, "a task")
    if status != "running":
        jobs.finish(job, status, result="r")
    with jobs._db() as con:
        con.execute("UPDATE jobs SET started = ? WHERE id = ?", (f"{ago(back)} 10:00:00", job))
with spend._db() as con:
    for back, tin, tout, cost in ((0, 1000, 200, 0.25), (0, 500, 100, None),
                                  (2, 5000, 900, 1.5), (40, 100, 10, 0.01), (300, 9, 9, 9.0)):
        con.execute("INSERT INTO spend (day, job, provider, model, tokens_in, tokens_out, cost)"
                    " VALUES (?, 'x', 'openrouter', 'm', ?, ?, ?)", (ago(back), tin, tout, cost))
os.environ["VIBE_SPEND_DAY"] = "1"
os.environ["VIBE_SPEND_JOB"] = "0.5"

# ─────────────────────────────────────────────────────────────────────────────
print("1. the grid")
cal = usage.calendar(today=TODAY, first=0)
days = cal["days"]
check("20 weeks, ending today", cal["weeks"] == 20 and days[-1]["day"] == TODAY.isoformat()
      and len(days) == 19 * 7 + 5, len(days))
check("a Monday-first week: the first square is a Monday, today is row 4 of column 19",
      dt.date.fromisoformat(days[0]["day"]).weekday() == 0
      and (days[-1]["col"], days[-1]["row"]) == (19, 4) and cal["rows"][0] == "Mon")
check("every square in its own place", len({(x["col"], x["row"]) for x in days}) == len(days)
      and all(x["col"] * 7 + x["row"] == i for i, x in enumerate(days)))
sun = usage.calendar(today=TODAY, first=6)
check("a Sunday-first week: Sunday on top, today on row 5, the rows named in that order",
      sun["rows"] == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
      and dt.date.fromisoformat(sun["days"][0]["day"]).weekday() == 6
      and sun["days"][-1]["row"] == 5)
check("months over the week their 1st is in", ["Aug", "Sep", "Oct", "Nov", "Dec"]
      == [m for _, m in cal["months"]] and
      all(any(dt.date.fromisoformat(x["day"]).day == 1 and x["col"] == c for x in days)
          for c, m in cal["months"] if c > 0), cal["months"])
short = usage.calendar(8, today=TODAY, first=6)
check("the first column's month is dropped when the next name is too close to leave it room",
      [m for _, m in short["months"]] == ["Nov", "Dec"] and short["months"][0][0] == 1,
      short["months"])
check("weeks are kept between 1 and 53", usage.calendar(0, today=TODAY)["weeks"] == 1
      and usage.calendar(99, today=TODAY)["weeks"] == 53)
check("each day is named in English, whatever the locale",
      days[-1]["label"] == "Fri 18 Dec")
locale = BIN / "locale"
for out, want, name in (("19971130\n2", 0, "en_GB-like: Monday"),
                        ("19971130\n1", 6, "en_US-like: Sunday"),
                        ("19971130\n7", 5, "a Saturday-first locale")):
    locale.write_text(f"#!/bin/sh\nprintf '{out}\\n'\n")
    locale.chmod(0o755)
    usage._first = None
    check(f"the first weekday from the locale ({name})", usage.first_weekday() == want,
          usage.first_weekday())
locale.write_text("#!/bin/sh\nexit 1\n")
usage._first = None
check("…and Monday where the locale says nothing", usage.first_weekday() == 0)
locale.unlink()
usage._first = None

# ─────────────────────────────────────────────────────────────────────────────
print("2. what is counted")
by = {x["day"]: x for x in days}
t = by[ago(0)]
check("today: three jobs — the crew's parts are not counted again", t["jobs"] == 3, t)
check("…one failed", t["failed"] == 1)
check("two days ago: a stopped job counts as failed or stopped", by[ago(2)]["failed"] == 1)
check("today: two paid requests, $0.25, 1,800 tokens, 600 of them with no price",
      (t["requests"], t["spend"], t["tokens"], t["unpriced"]) == (2, 0.25, 1800, 600), t)
check("in all: only the weeks shown", cal["totals"]["jobs"] == 11
      and cal["totals"]["requests"] == 4 and cal["totals"]["spend"] == 1.76, cal["totals"])
check("active days: a job or a request", cal["totals"]["active"] == 4, cal["totals"]["active"])
check("the busiest day for each", cal["top"]["jobs"]["day"] == ago(9)
      and cal["top"]["spend"]["day"] == ago(2) and cal["top"]["tokens"]["value"] == 5900)
check("the limits and today's and this month's spend",
      cal["limits"] == {"job": 0.5, "day": 1.0, "today": 0.25, "month": 1.75}, cal["limits"])
check("a day older than the weeks shown is not this month's either, unless it is",
      usage.calendar(1, today=TODAY, first=0)["limits"]["month"] == 1.75)

# ─────────────────────────────────────────────────────────────────────────────
print("3. shades")
check("a day with nothing is 0", by[ago(5)]["lv"] == {"jobs": 0, "spend": 0, "tokens": 0})
check("the busiest day is 4", by[ago(9)]["lv"]["jobs"] == 4 and by[ago(2)]["lv"]["spend"] == 4)
lv = usage._levels([1, 2, 3, 4, 5, 6, 7, 8, 100])
check("quarters between, in order, so one big day does not flatten the rest",
      [lv(v) for v in (1, 2, 3, 5, 8, 100)] == [1, 1, 1, 2, 4, 4]
      and all(lv(a) <= lv(b) for a, b in zip(range(1, 99), range(2, 100))))
check("every day the same: all of them 4", {usage._levels([2, 2, 2])(2)} == {4})
check("over the daily limit is marked, and only that day", by[ago(2)]["over"]
      and sum(x["over"] for x in days) == 1)
os.environ["VIBE_SPEND_DAY"] = "off"
check("no daily limit: nothing is over", not any(x["over"] for x in usage.calendar(today=TODAY)["days"]))
os.environ["VIBE_SPEND_DAY"] = "1"

# ─────────────────────────────────────────────────────────────────────────────
print("5. words")
txt = usage.render(cal, "jobs")
lines = txt.splitlines()
check("a title, the months, seven rows, the shades, the sums",
      lines[0] == "Jobs per day, the last 20 weeks" and lines[1].split() == ["Aug", "Sep", "Oct", "Nov", "Dec"]
      and [ln[:3] for ln in lines[2:9]] == list(usage.DAYS) and "less · ░ ▒ ▓ █ more" in lines[9], txt)
check("two characters a day in a terminal: twenty weeks in 44 columns",
      max(len(ln) for ln in lines[1:9]) <= 4 + 2 * 20)
check("the busiest day is the darkest", "█" in lines[2 + dt.date.fromisoformat(ago(9)).weekday()])
check("the last column stops at today", len(lines[2 + 5]) < len(lines[2 + 4]))
check("the sums: jobs, failed or stopped, the busiest day",
      "In all: 11 jobs, 2 failed or stopped." in txt and "The busiest day: Wed 9 Dec, 6 jobs." in txt, txt)
phone = usage.render(cal, "jobs", cell=1)
check("a character a day on a phone: twenty weeks in 24", max(len(ln) for ln in phone.splitlines()[1:9]) <= 24)
sp = usage.render(cal, "spend")
check("spend: the money, the requests, today against the limits",
      "In all: $1.76 on 4 paid requests." in sp and "Today $0.25 of $1.00 a day, $0.50 a job; $1.75 this month." in sp, sp)
check("…and the window leaves the limits to its own card",
      not any("Today" in s for s in usage.summary(cal, "spend", limits=False)))
tk = usage.render(cal, "tokens")
check("tokens: with the ones no price is known for", "7,810 tokens (600 with no price)" in tk, tk)
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "none.db")
check("nothing paid for: it says the local model is not metered",
      "the local model is not metered" in usage.render(usage.calendar(today=TODAY), "spend"))
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
check("one day in a sentence", usage.day_line(t)
      == "Fri 18 Dec: 3 jobs (1 failed or stopped) · 2 paid requests · $0.25 · 1,800 tokens, 600 with no price",
      usage.day_line(t))
check("…over its limit says so", "over the day's limit" in usage.day_line(by[ago(2)]))
check("…a day of nothing", usage.day_line(by[ago(5)]).endswith(": nothing"))
check("a cent is still shown as money", usage.usd(0.004) == "$0.0040" and usage.usd(12.5) == "$12.50")

# ─────────────────────────────────────────────────────────────────────────────
print("6. vibe usage")
rc, o = out_of(usage.verb_usage, [], today=TODAY)
check("vibe usage: jobs, 20 weeks", rc == 0 and o.startswith("Jobs per day, the last 20 weeks"))
rc, o = out_of(usage.verb_usage, ["spend"], today=TODAY)
check("vibe usage spend", rc == 0 and o.startswith("What paid backends cost"))
rc, o = out_of(usage.verb_usage, ["cost"], today=TODAY)
check("…`cost` is spend, `runs` is jobs", o.startswith("What paid backends cost")
      and out_of(usage.verb_usage, ["runs"], today=TODAY)[1].startswith("Jobs"))
rc, o = out_of(usage.verb_usage, ["tokens", "--weeks", "8"], today=TODAY)
check("vibe usage tokens --weeks 8", rc == 0 and "the last 8 weeks" in o)
for bad, why in ((["--weeks", "0"], "1 to 53"), (["--weeks"], "1 to 53"),
                 (["--weeks", "x"], "1 to 53"), (["pizza"], "is not a day")):
    rc, o = out_of(usage.verb_usage, bad, today=TODAY)
    check(f"refused: {' '.join(bad)}", rc == 1 and why in o, o)
rc, o = out_of(usage.verb_usage, [ago(2)], today=TODAY)
check("vibe usage DAY: that day", rc == 0 and o.startswith("Wed 16 Dec: 1 job (1 failed or stopped)"), o)
rc, o = out_of(usage.verb_usage, ["yesterday"], today=TODAY)
check("vibe usage yesterday", rc == 0 and o.startswith("Thu 17 Dec: "), o)
rc, o = out_of(usage.verb_usage, [ago(40)], today=TODAY)
check("a day before the 20 weeks is still found", rc == 0 and "1 job" in o, o)
rc, o = out_of(usage.verb_usage, ["2026-12-25"], today=TODAY)
check("a day not yet: said", rc == 1 and "has not happened yet" in o)
rc, o = out_of(usage.verb_usage, ["2024-01-01"], today=TODAY)
check("a day over a year ago: said", rc == 1 and "the last year" in o)
rc, o = out_of(usage.verb_usage, ["--json"], today=TODAY)
check("--json: the calendar", rc == 0 and json.loads(o)["totals"]["jobs"] == 11)
rc, o = out_of(usage.verb_usage, ["today", "--json"], today=TODAY)
check("DAY --json: that day", rc == 0 and json.loads(o)["jobs"] == 3)
rc, o = out_of(usage.verb_usage, ["--help"], today=TODAY)
check("--help", rc == 0 and "vibe usage DAY" in o)

# ─────────────────────────────────────────────────────────────────────────────
print("7. the window")
wire_out = io.StringIO()
eng = serve.Server(serve.Wire(wire_out))


def recs():
    out = [ln.split("\t") for ln in wire_out.getvalue().splitlines()]
    wire_out.seek(0)
    wire_out.truncate()
    return out


eng.command("usage")
d = [json.loads(serve.dec(r[1])) for r in recs() if r[0] == "D"]
check("`usage`: one D record, the calendar", len(d) == 1 and d[0]["weeks"] == 20
      and d[0]["days"][-1]["day"] == dt.date.today().isoformat())
check("…each day with its sentence", all(x["say"].startswith(x["label"] + ":") for x in d[0]["days"]))
check("…and the sums for each figure, the limits left to the card",
      set(d[0]["say"]) == set(usage.METRICS)
      and not any(s.startswith("Today") for s in d[0]["say"]["spend"]))
eng.command("usage 6")
d = [json.loads(serve.dec(r[1])) for r in recs() if r[0] == "D"]
check("`usage 6`: six weeks", d and d[0]["weeks"] == 6)
eng.command("usage lots")
r = recs()
check("`usage` with nonsense: said, not a crash", [x for x in r if x[0] == "A"] and not
      [x for x in r if x[0] == "D"], r)
eng._run_turn("/usage tokens")
x = [serve.dec(f[-1]) for f in recs() if f[0] == "X"]
check("/usage typed in the window: the text calendar", x and x[0].startswith("Tokens on paid backends"), x)

# ─────────────────────────────────────────────────────────────────────────────
print("8. the REPL and the chat app")
sys.argv = ["vibe"]
import main as vibe_main                 # noqa: E402
check("vibe usage is a verb, and /usage a REPL command",
      vibe_main._VERBS["usage"] is vibe_main._verb_usage and "usage" in vibe_main._REPL_VERBS)
rc, o = out_of(vibe_main._verb_usage, ["spend"])
check("…that runs it", rc == 0 and o.startswith("What paid backends cost"))


class Stub:
    name, title, prefix = "telegram", "Telegram", "/"

    def __init__(self):
        self.sent = []

    def send(self, chat, text, buttons=None, reply_to=0, mono=False):
        self.sent.append((text, mono))
        return len(self.sent)

    def typing(self, chat):
        pass

    def answer_button(self, query, text, notice=True):
        pass


OWNER = 5005
real_load = channel.load
channel.load = lambda: dict(real_load(), owners=[{"id": OWNER, "chat": OWNER, "name": "p"}],
                            app="telegram")
stub = Stub()
dm = channeld.Daemon(stub, spawn=lambda job: "")
ev = {"type": "message", "private": True, "chat": OWNER, "user": OWNER, "name": "p"}
dm.on_message(dict(ev, text="/usage"))
text, mono = stub.sent[-1]
grid = text.splitlines()[1:9]
check("/usage from the phone: the calendar, in monospace, a character a day",
      mono and text.startswith("Jobs per day") and max(len(g) for g in grid) <= 24, text)
dm.on_message(dict(ev, text="/usage spend"))
check("/usage spend", stub.sent[-1][0].startswith("What paid backends cost"))
dm.on_message(dict(ev, text="/usage pizza"))
check("/usage with nonsense: what it takes", "/usage spend" in stub.sent[-1][0]
      and not stub.sent[-1][1])
n = len(stub.sent)
dm.on_message(dict(ev, user=999, chat=999, text="/usage"))
check("a stranger is shown nothing", not any(s[0].startswith("Jobs per day") for s in stub.sent[n:]))
check("/usage is in the menu and the help", any(c[0] == "usage" for c in channeld.COMMANDS)
      and "{p}usage" in channeld.HELP)
channel.load = real_load

print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
