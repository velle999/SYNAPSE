"""What was used, day by day: the jobs run, what the paid backends cost and
their tokens, over the last weeks — a calendar, as StarNet 0.16.0's
SETTINGS › USAGE has one.

Read only, from the two ledgers vibe already keeps:

  jobs.db   every job — `vibe run`, a routine, a crew member's or a workflow
            step's part, a task from the chat app or a webhook. A crew
            dispatch or a step is a child of its job and is not counted again.
  spend.db  every request to a paid or cloud backend, with its tokens and its
            cost (None where no price is known: those tokens are `unpriced`).

A conversation in the chat window or at the prompt is not a job: on a cloud
backend it shows as spend and tokens, and on the local model, which nothing
meters, not at all.

    vibe usage                 jobs per day, the last 20 weeks
    vibe usage spend|tokens    what the paid backends cost, or their tokens
    vibe usage DAY             one day (YYYY-MM-DD, today, yesterday)
    vibe usage --weeks N       1 to 53 weeks
    vibe usage --json          the calendar as JSON — the window's D record
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import subprocess
import sys

WEEKS = 20
METRICS = ("jobs", "spend", "tokens")
# ⚠ ENGLISH ON PURPOSE, and not strftime's %a/%b: those are translated, and the
# window, the chat app and every other line vibe prints are in English.
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
SHADES = "·░▒▓█"          # level 0 (nothing) to 4 (the busiest days)
FAILED = ("failed", "stopped")

_first = None


def first_weekday() -> int:
    """The first day of the week where this machine is, 0 = Monday … 6 =
    Sunday. glibc names it as an offset from a reference day (`locale
    first_weekday`, `locale week-1stday`): en_US starts on Sunday, en_GB on
    Monday. Where that cannot be read, Monday."""
    global _first
    if _first is not None:
        return _first
    _first = 0
    try:
        out = subprocess.run(["locale", "week-1stday", "first_weekday"],
                             capture_output=True, text=True, timeout=3).stdout.split()
        base = dt.date(int(out[0][:4]), int(out[0][4:6]), int(out[0][6:8]))
        _first = (base.weekday() + int(out[1]) - 1) % 7
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return _first


def _ro(path):
    """⚠ READ ONLY. Looking at the calendar never creates a ledger or adds a
    table to one, and a ledger that is not there is a calendar of nothing."""
    if not path.exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=0.5)


def _rows(path, sql: str, args: tuple) -> list:
    try:
        con = _ro(path)
        if con is None:
            return []
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []


def _jobs(since: str) -> dict:
    from vibe import jobs
    rows = _rows(jobs.db_path(),
                 "SELECT date(started), COUNT(*),"
                 " SUM(CASE WHEN status IN (?, ?) THEN 1 ELSE 0 END)"
                 " FROM jobs WHERE (parent IS NULL OR parent = '') AND date(started) >= ?"
                 " GROUP BY 1", (*FAILED, since))
    return {d: (int(n or 0), int(f or 0)) for d, n, f in rows if d}


def _spend(since: str) -> dict:
    from vibe import spend
    rows = _rows(spend.db_path(),
                 "SELECT day, COUNT(*), COALESCE(SUM(cost), 0),"
                 " COALESCE(SUM(tokens_in + tokens_out), 0),"
                 " COALESCE(SUM(CASE WHEN cost IS NULL THEN tokens_in + tokens_out END), 0)"
                 " FROM spend WHERE day >= ? GROUP BY day", (since,))
    return {d: (int(n), float(c), int(t), int(u)) for d, n, c, t, u in rows if d}


def _levels(values: list) -> callable:
    """0 for nothing, then 1–4 by the quarters of the days that had any, the
    busiest always 4 — so one expensive day does not flatten the rest."""
    nz = sorted(v for v in values if v > 0)
    if not nz:
        return lambda v: 0
    top = nz[-1]
    q = [nz[min(len(nz) - 1, int(len(nz) * k / 4))] for k in (1, 2, 3)]

    def level(v):
        if v <= 0:
            return 0
        if v >= top:
            return 4
        return 1 + sum(v > t for t in q)
    return level


def _label(d: dt.date) -> str:
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def calendar(weeks: int = WEEKS, *, today: dt.date | None = None,
             first: int | None = None) -> dict:
    """The last `weeks` weeks, a column a week, a row a weekday.

    {"weeks", "today", "first", "rows": ["Mon", …], "months": [[col, "Dec"]],
     "days": [{"day", "label", "col", "row", "jobs", "failed", "requests",
               "spend", "tokens", "unpriced", "lv": {metric: 0-4}, "over"}],
     "totals": {metric: n, "failed", "requests", "unpriced", "active"},
     "top": {metric: {"day", "label", "value"} or None},
     "limits": {"job", "day", "today", "month"}}

    Days after today are not in it: the last column stops at today."""
    from vibe import spend
    weeks = max(1, min(53, int(weeks)))
    today = today or dt.date.today()
    first = first_weekday() if first is None else first
    week0 = today - dt.timedelta(days=(today.weekday() - first) % 7)
    start = week0 - dt.timedelta(weeks=weeks - 1)
    since = start.isoformat()
    jd, sd = _jobs(since), _spend(since)
    try:
        job_cap, day_cap = spend.limits()
    except Exception:
        job_cap = day_cap = None
    days = []
    for i in range((today - start).days + 1):
        d = start + dt.timedelta(days=i)
        key = d.isoformat()
        n, failed = jd.get(key, (0, 0))
        req, cost, tok, unp = sd.get(key, (0, 0.0, 0, 0))
        days.append({"day": key, "label": _label(d), "col": i // 7, "row": i % 7,
                     "jobs": n, "failed": failed, "requests": req,
                     "spend": round(cost, 4), "tokens": tok, "unpriced": unp,
                     "over": bool(day_cap and cost > day_cap)})
    level = {m: _levels([x[m] for x in days]) for m in METRICS}
    for x in days:
        x["lv"] = {m: level[m](x[m]) for m in METRICS}
    # A month is named over the column its 1st falls in — and the first
    # column too, unless the next name is too close to leave it room.
    months = []
    for c in range((len(days) + 6) // 7):
        week = [start + dt.timedelta(weeks=c, days=k) for k in range(7)]
        first_of = next((e for e in week if e.day == 1 and e <= today), None)
        if first_of:
            months.append([c, MONTHS[first_of.month - 1]])
        elif c == 0:
            months.append([0, MONTHS[start.month - 1]])
    if len(months) > 1 and months[1][0] - months[0][0] < 3:
        months.pop(0)
    totals = {m: (round(sum(x[m] for x in days), 4) if m == "spend"
                  else sum(x[m] for x in days)) for m in METRICS}
    totals.update(failed=sum(x["failed"] for x in days),
                  requests=sum(x["requests"] for x in days),
                  unpriced=sum(x["unpriced"] for x in days),
                  active=sum(1 for x in days if x["jobs"] or x["requests"]))
    top = {}
    for m in METRICS:
        best = max(days, key=lambda x: (x[m], x["day"]))
        top[m] = ({"day": best["day"], "label": best["label"], "value": best[m]}
                  if best[m] > 0 else None)
    t_today = sd.get(today.isoformat(), (0, 0.0, 0, 0))[1]
    m_total = sum(v[1] for d, v in sd.items() if d[:7] == today.isoformat()[:7])
    if start > today.replace(day=1):
        m_total += sum(float(c or 0) for (c,) in _rows(
            spend.db_path(), "SELECT SUM(cost) FROM spend WHERE day >= ? AND day < ?",
            (today.replace(day=1).isoformat(), since)))
    return {"weeks": weeks, "today": today.isoformat(), "first": first,
            "rows": [DAYS[(first + r) % 7] for r in range(7)],
            "months": months, "days": days, "totals": totals, "top": top,
            "limits": {"job": job_cap, "day": day_cap,
                       "today": round(t_today, 4), "month": round(m_total, 4)}}


# ── words ───────────────────────────────────────────────────────────────────

def usd(v) -> str:
    v = float(v or 0)
    return f"${v:,.2f}" if v >= 0.01 or v == 0 else f"${v:.4f}"


def amount(metric: str, v) -> str:
    if metric == "spend":
        return usd(v)
    n = int(v or 0)
    return f"{n:,} {'job' if metric == 'jobs' else 'token'}{'' if n == 1 else 's'}"


def day_line(x: dict) -> str:
    """One day, in a sentence: what ran, and what it cost."""
    bits = []
    if x["jobs"]:
        bits.append(amount("jobs", x["jobs"])
                    + (f" ({x['failed']} failed or stopped)" if x["failed"] else ""))
    if x["requests"]:
        bits.append(f"{x['requests']:,} paid request{'' if x['requests'] == 1 else 's'}")
        bits.append(usd(x["spend"]) + (" — over the day's limit" if x.get("over") else ""))
        bits.append(amount("tokens", x["tokens"])
                    + (f", {x['unpriced']:,} with no price" if x["unpriced"] else ""))
    return f"{x['label']}: " + (" · ".join(bits) if bits else "nothing")


TITLE = {"jobs": "Jobs per day", "spend": "What paid backends cost, per day",
         "tokens": "Tokens on paid backends, per day"}


def summary(cal: dict, metric: str, limits: bool = True) -> list[str]:
    """What the calendar adds up to, in sentences: the total, the busiest day,
    and for spend today against the limits (`limits`; the window has a card of
    its own for them)."""
    t = cal["totals"]
    if metric == "jobs":
        s = amount("jobs", t["jobs"])
        if t["failed"]:
            s += f", {t['failed']} failed or stopped"
    elif metric == "spend":
        s = f"{usd(t['spend'])} on {t['requests']:,} paid request{'' if t['requests'] == 1 else 's'}"
    else:
        s = amount("tokens", t["tokens"])
        if t["unpriced"]:
            s += f" ({t['unpriced']:,} with no price)"
    lines = [f"In all: {s}."]
    top = cal["top"][metric]
    if top:
        lines.append(f"The busiest day: {top['label']}, {amount(metric, top['value'])}.")
    if metric == "spend" and limits:
        lim = cal["limits"]
        lines.append(f"Today {usd(lim['today'])}"
                     + (f" of {usd(lim['day'])} a day" if lim["day"] else ", no daily limit")
                     + (f", {usd(lim['job'])} a job" if lim["job"] else "")
                     + f"; {usd(lim['month'])} this month.")
    if metric != "jobs" and not t["requests"]:
        lines.append("Nothing was paid for: the local model is not metered.")
    return lines


def render(cal: dict, metric: str = "jobs", cell: int = 2) -> str:
    """The calendar as text: a column a week, a row a weekday, darker for
    more. `cell` is each day's width: 2 in a terminal, 1 on a phone."""
    ncol = (len(cal["days"]) + 6) // 7
    w = 4
    head = [" "] * (w + ncol * cell)
    for c, name in cal["months"]:
        at = w + c * cell
        if at + len(name) <= len(head) and all(ch == " " for ch in head[at:at + len(name)]) \
                and (at == w or head[at - 1] == " "):
            head[at:at + len(name)] = name
    grid = [[" " * cell] * ncol for _ in range(7)]
    for x in cal["days"]:
        ch = SHADES[x["lv"][metric]]
        grid[x["row"]][x["col"]] = (ch * cell if ch != "·" else "·" + " " * (cell - 1))
    lines = [f"{TITLE[metric]}, the last {cal['weeks']} week{'' if cal['weeks'] == 1 else 's'}",
             "".join(head).rstrip()]
    for r in range(7):
        lines.append(f"{cal['rows'][r]:<{w}}" + "".join(grid[r]).rstrip())
    lines.append(" " * w + "less " + " ".join(SHADES) + " more")
    lines += summary(cal, metric)
    return "\n".join(lines)


def _day(word: str, today: dt.date) -> dt.date | None:
    w = word.lower()
    if w == "today":
        return today
    if w == "yesterday":
        return today - dt.timedelta(days=1)
    try:
        return dt.date.fromisoformat(word)
    except ValueError:
        return None


USAGE = """\
vibe usage                 jobs per day, the last 20 weeks
vibe usage spend|tokens    what the paid backends cost, or their tokens
vibe usage DAY             one day (YYYY-MM-DD, today, yesterday)
vibe usage --weeks N       1 to 53 weeks
vibe usage --json          the calendar as JSON"""


def verb_usage(argv: list[str], *, today: dt.date | None = None) -> int:
    metric, weeks, as_json, day = "jobs", WEEKS, False, None
    today = today or dt.date.today()
    args = list(argv)
    while args:
        a = args.pop(0)
        if a in ("-h", "--help", "help"):
            print(USAGE)
            return 0
        if a == "--json":
            as_json = True
        elif a in ("--weeks", "-w"):
            try:
                weeks = int(args.pop(0))
                if not 1 <= weeks <= 53:
                    raise ValueError
            except (IndexError, ValueError):
                print("vibe usage: --weeks takes a number from 1 to 53")
                return 1
        elif a.lower() in METRICS:
            metric = a.lower()
        elif a.lower() in ("runs", "cost", "money"):
            metric = "jobs" if a.lower() == "runs" else "spend"
        elif _day(a, today):
            day = _day(a, today)
        else:
            print(f"vibe usage: {a!r} is not a day or one of {', '.join(METRICS)}\n\n{USAGE}")
            return 1
    if day:
        if day > today:
            print(f"vibe usage: {day.isoformat()} has not happened yet")
            return 1
        weeks = max(weeks, (today - day).days // 7 + 2)
        if weeks > 53:
            print("vibe usage: a day in the last year")
            return 1
    cal = calendar(weeks, today=today)
    if day:
        x = next((x for x in cal["days"] if x["day"] == day.isoformat()), None)
        if as_json:
            print(json.dumps(x))
        else:
            print(day_line(x) if x else f"{_label(day)}: nothing")
        return 0
    if as_json:
        print(json.dumps(cal))
        return 0
    print(render(cal, metric))
    return 0


if __name__ == "__main__":
    sys.exit(verb_usage(sys.argv[1:]))
