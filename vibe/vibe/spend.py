"""spend.py — what the paid backends have cost, and the limits that stop them.

Every request to a paid provider writes one row: which provider and model, the
tokens it used, and what it cost when that can be known. Two limits read the
rows back before each request:

  per job   one assistant turn, with every tool round inside it (and, for an
            unattended run, the whole run). Default $2.00.
  per day   everything on this calendar day, local time. Default $25.00.

`0` turns a limit off. They live in vibe.env as VIBE_SPEND_JOB and
VIBE_SPEND_DAY; `vibe spend limit job|day <usd|off>` writes them.

⚠ A LIMIT STOPS THE NEXT REQUEST, NOT THE ONE IN FLIGHT. The cost of a request
is known only once it has answered, so a turn already over the line finishes
the answer it is receiving and is refused the next model call. The overshoot is
at most one request.

⛔ A COST IS NEVER GUESSED. Where it comes from:

  reported   the provider said (OpenRouter's usage.cost, Claude Code's
             total_cost_usd).
  table      Anthropic's published per-model prices, below.
  priced     a price set with `vibe spend price <provider> <model> <in> <out>`.

Anything else is recorded with its tokens and a NULL cost, and `vibe spend`
says how many tokens it could not price. Third-party price lists move monthly
(time-of-day rates, renamed models, long-prompt tiers) and a stale number in a
spending limit is worse than an honest blank.

⚠ Connections are per call and short-lived, the store.py rule: the window, the
CLI and an unattended run all write here at once.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

import vibe.config as cfg
from vibe import providers

DEFAULT_JOB_USD = 2.00
DEFAULT_DAY_USD = 25.00


# ── Anthropic's prices, USD per million tokens ──────────────────────────────
#
# (input, output, cache read). From platform.claude.com/docs/en/about-claude/
# pricing, checked 2026-12-24. Cache WRITES are priced from input: 1.25x for
# the 5-minute cache, 2x for the 1-hour one. Matched by the longest prefix, so
# a dated id (claude-opus-4-5-20251101) finds its family.
ANTHROPIC_PRICES = {
    "claude-fable-5-2":  (8.00, 40.00, 0.20),
    "claude-mythos-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5-1":  (10.00, 50.00, 0.25),
    "claude-mythos-5-1": (10.00, 50.00, 0.25),
    "claude-fable-5":    (10.00, 50.00, 1.00),
    "claude-mythos-5":   (10.00, 50.00, 1.00),
    "claude-opus-5-6":   (4.00, 20.00, 0.20),
    "claude-opus-5-5":   (4.00, 20.00, 0.20),
    "claude-opus-5":     (5.00, 25.00, 0.50),
    "claude-opus-4-8":   (5.00, 25.00, 0.50),
    "claude-opus-4-7":   (5.00, 25.00, 0.50),
    "claude-opus-4-6":   (5.00, 25.00, 0.50),
    "claude-opus-4-5":   (5.00, 25.00, 0.50),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5":   (2.00, 10.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 0.30),
    "claude-sonnet-4-5": (3.00, 15.00, 0.30),
    "claude-haiku-5-5":  (0.10, 0.50, 0.01),
    "claude-haiku-4-5":  (1.00, 5.00, 0.10),
}
# ⚠ Haiku 5.5 is priced by prompt length: a request whose prompt (input + cache
# reads + cache writes) is over 100,000 tokens pays these for ALL its tokens.
_HAIKU_55_LONG = (0.50, 2.50, 0.05)
_HAIKU_55_THRESHOLD = 100_000


def _anthropic_rates(model: str, prompt_tokens: int):
    best = ""
    for k in ANTHROPIC_PRICES:
        if model.startswith(k) and len(k) > len(best):
            best = k
    if not best:
        return None
    if best == "claude-haiku-5-5" and prompt_tokens > _HAIKU_55_THRESHOLD:
        return _HAIKU_55_LONG
    return ANTHROPIC_PRICES[best]


# ── Prices the person set ───────────────────────────────────────────────────

def prices_path() -> Path:
    return cfg.KEY_DIR / "prices"


def user_prices() -> dict:
    """{(provider, model): (in, out)} from ~/.config/synui/ai/prices.

    One line each: `provider model in out`, USD per million tokens. A line that
    does not parse is skipped rather than fatal — the file is hand-editable,
    and one typo must not stop every paid request."""
    out = {}
    try:
        text = prices_path().read_text(encoding="utf-8")
    except OSError:
        return out
    for ln in text.splitlines():
        parts = ln.split()
        if len(parts) != 4 or ln.lstrip().startswith("#"):
            continue
        try:
            out[(parts[0], parts[1])] = (float(parts[2]), float(parts[3]))
        except ValueError:
            continue
    return out


def set_price(provider: str, model: str, pin: float, pout: float) -> str:
    """Store a price. "" on success, else the error."""
    name = providers.resolve(provider)
    if not name:
        return f"no such provider: {provider}"
    if not providers.model_ok(model):
        return f"not a model id: {model}"
    if pin < 0 or pout < 0:
        return "a price cannot be negative"
    # ⛔ THIS LINE ONLY. The file is hand-editable: its comments, and a line
    # with a typo in it, are the person's, and were lost when this wrote back
    # the lines that parsed.
    mine = f"{name} {model} {pin:g} {pout:g}"
    path = prices_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            old = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            old = ["# vibe spend price — provider model in out (USD per million tokens)"]
        lines, put = [], False
        for ln in old:
            if ln.split()[:2] != [name, model]:
                lines.append(ln)
            elif not put:
                lines.append(mine)
                put = True
        if not put:
            lines.append(mine)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return f"cannot write {path}: {e}"
    return ""


# ── What one request cost ───────────────────────────────────────────────────

def usage(tokens_in: int = 0, tokens_out: int = 0, cache_read: int = 0,
          cache_write: int = 0, cache_write_1h: int = 0,
          cost: float | None = None, model: str = "") -> dict:
    """The one shape every backend reports usage in.

    `model` is the model that ANSWERED, where the provider says: OpenRouter's
    auto router and Claude Code's aliases answer with a model nobody named."""
    return {"in": int(tokens_in or 0), "out": int(tokens_out or 0),
            "cache_read": int(cache_read or 0),
            "cache_write": int(cache_write or 0),
            "cache_write_1h": int(cache_write_1h or 0),
            "cost": None if cost is None else float(cost),
            "model": model or ""}


def cost_of(provider: str, model: str, u: dict):
    """(usd, basis) for one request, or (None, "") when it cannot be known."""
    if u.get("cost") is not None:
        return float(u["cost"]), "reported"

    name = providers.resolve(provider)
    tin, tout = u.get("in", 0), u.get("out", 0)
    cread, cw5, cw1h = (u.get("cache_read", 0), u.get("cache_write", 0),
                        u.get("cache_write_1h", 0))

    # The model that was asked for first — that is what a price is set
    # against — then the one that answered (a dated id, a routed model).
    candidates = [m for m in (model, u.get("model") or "") if m]
    table = user_prices()
    mine = next((table[(name, m)] for m in candidates if (name, m) in table), None)
    if mine:
        pin, pout = mine
        # Cache reads and writes are charged at the input price here: a
        # provider's cache discount is not something a two-number price can
        # say, and erring high is the safe side of a spending limit.
        return ((tin + cread + cw5 + cw1h) * pin + tout * pout) / 1e6, "priced"

    if name == "anthropic":
        rates = None
        for m in candidates:
            rates = _anthropic_rates(m, tin + cread + cw5 + cw1h)
            if rates:
                break
        if rates:
            pin, pout, pread = rates
            usd = (tin * pin + tout * pout + cread * pread
                   + cw5 * pin * 1.25 + cw1h * pin * 2.0) / 1e6
            return usd, "table"
    return None, ""


# ── The ledger ──────────────────────────────────────────────────────────────

SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at DATETIME DEFAULT (datetime('now','localtime')),
    day TEXT DEFAULT (date('now','localtime')),
    job TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    cost REAL,
    basis TEXT
);
CREATE INDEX IF NOT EXISTS idx_spend_day ON spend(day);
CREATE INDEX IF NOT EXISTS idx_spend_job ON spend(job);
"""


def db_path() -> Path:
    """VIBE_SPEND_DB overrides it — every test runs against a scratch file."""
    env = os.environ.get("VIBE_SPEND_DB")
    if env:
        return Path(env)
    from vibe.store import data_dir
    return data_dir() / "spend.db"


@contextmanager
def _db():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=10)
    try:
        con.executescript(SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


def new_job() -> str:
    return uuid.uuid4().hex[:12]


def record(provider: str, model: str, u: dict, job: str) -> float | None:
    """Write one request's row. Returns its cost, or None if unknown.

    ⚠ A LEDGER THAT CANNOT BE WRITTEN DOES NOT STOP THE ANSWER. The request has
    already been paid for by the time this runs; refusing to show its answer
    would cost the money and lose the result."""
    usd, basis = cost_of(provider, model, u)
    try:
        with _db() as con:
            con.execute(
                "INSERT INTO spend (job, provider, model, tokens_in, tokens_out,"
                " cost, basis) VALUES (?,?,?,?,?,?,?)",
                (job, providers.resolve(provider) or provider,
                 u.get("model") or model,
                 u.get("in", 0) + u.get("cache_read", 0) + u.get("cache_write", 0)
                 + u.get("cache_write_1h", 0),
                 u.get("out", 0), usd, basis or None))
    except sqlite3.Error:
        pass
    return usd


def _one(sql: str, args=()):
    try:
        with _db() as con:
            return con.execute(sql, args).fetchone()
    except sqlite3.Error:
        return None


def _all(sql: str, args=()):
    try:
        with _db() as con:
            return con.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def day_total(day: str = "") -> tuple:
    """(usd, unpriced tokens) for `day` (YYYY-MM-DD, default today)."""
    if day:
        row = _one("SELECT COALESCE(SUM(cost),0),"
                   " COALESCE(SUM(CASE WHEN cost IS NULL THEN tokens_in+tokens_out END),0)"
                   " FROM spend WHERE day = ?", (day,))
    else:
        row = _one("SELECT COALESCE(SUM(cost),0),"
                   " COALESCE(SUM(CASE WHEN cost IS NULL THEN tokens_in+tokens_out END),0)"
                   " FROM spend WHERE day = date('now','localtime')")
    return (float(row[0]), int(row[1])) if row else (0.0, 0)


def month_total() -> float:
    row = _one("SELECT COALESCE(SUM(cost),0) FROM spend"
               " WHERE substr(day,1,7) = strftime('%Y-%m','now','localtime')")
    return float(row[0]) if row else 0.0


def job_total(job: str) -> float:
    """What a job cost — ⚠ ITS CREW INCLUDED. A crew dispatch is job
    `<job>.<n>` (vibe/crew.py), and the per-job limit bounds the whole of a
    piece of work, so the parent's total is its own rows and every child's.
    substr, not LIKE: an id is never a pattern."""
    row = _one("SELECT COALESCE(SUM(cost),0) FROM spend"
               " WHERE job = ? OR substr(job, 1, ?) = ?",
               (job, len(job) + 1, job + "."))
    return float(row[0]) if row else 0.0


def by_provider(day: str = "") -> list:
    """[(provider, model, requests, tokens, usd or None)] for one day."""
    where = "day = ?" if day else "day = date('now','localtime')"
    args = (day,) if day else ()
    return _all("SELECT provider, model, COUNT(*), SUM(tokens_in+tokens_out),"
                " CASE WHEN COUNT(cost) = 0 THEN NULL ELSE SUM(cost) END"
                f" FROM spend WHERE {where} GROUP BY provider, model"
                " ORDER BY provider, model", args)


def recent(n: int = 20) -> list:
    return _all("SELECT at, provider, model, tokens_in, tokens_out, cost, basis"
                " FROM spend ORDER BY id DESC LIMIT ?", (int(n),))


# ── The limits ──────────────────────────────────────────────────────────────

def _limit(key: str, default: float) -> float:
    raw = cfg.setting(key, "")
    if not raw:
        return default
    if raw.lower() in ("off", "none", "no"):
        return 0.0
    try:
        v = float(raw)
    except ValueError:
        return default
    return v if v >= 0 else default


def limits() -> tuple:
    """(per job, per day) in USD. 0 means that limit is off."""
    return (_limit("VIBE_SPEND_JOB", DEFAULT_JOB_USD),
            _limit("VIBE_SPEND_DAY", DEFAULT_DAY_USD))


def set_limit(which: str, value: str) -> str:
    """`job` or `day`, to a USD amount or `off`. "" on success, else the error."""
    key = {"job": "VIBE_SPEND_JOB", "day": "VIBE_SPEND_DAY"}.get(which)
    if not key:
        return "which limit? job or day"
    v = value.strip().lower().lstrip("$")
    if v in ("off", "none", "0"):
        v = "0"
    else:
        try:
            f = float(v)
        except ValueError:
            return f"not an amount: {value}"
        if f < 0:
            return "a limit cannot be negative"
        v = f"{f:.2f}"
    return cfg.env_set(key, v)


def over(job: str, job_cap: float | None = None) -> str:
    """Why the next paid request must not go, or "" if it may.

    `job_cap`, when given, replaces vibe.env's per-job limit for this check —
    a routine's own budget. The day limit always applies: it is the one that
    bounds everything, routines included."""
    env_job, day_cap = limits()
    job_cap = env_job if job_cap is None else job_cap
    if day_cap > 0:
        today, _ = day_total()
        if today >= day_cap:
            return (f"today's spending limit is reached (${today:.2f} of "
                    f"${day_cap:.2f}) — `vibe spend limit day <usd|off>` "
                    f"changes it")
    if job_cap > 0 and job:
        spent = job_total(job)
        if spent >= job_cap:
            return (f"this job's spending limit is reached (${spent:.2f} of "
                    f"${job_cap:.2f}) — `vibe spend limit job <usd|off>` "
                    f"changes it")
    return ""


def summary_line() -> str:
    """One line for the window: what today has cost against the limit."""
    today, unpriced = day_total()
    _, day_cap = limits()
    s = f"${today:.2f} today"
    if day_cap > 0:
        s += f" of ${day_cap:.2f}"
    if unpriced:
        s += f" (+{unpriced:,} tokens unpriced)"
    return s
