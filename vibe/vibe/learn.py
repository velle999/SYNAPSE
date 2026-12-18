"""learn.py — what the person's ratings and corrections taught the crew.

A LESSON is the person's own verdict on a piece of finished work, kept so that
later work follows it. There are four kinds:

  up          ▲ nailed it: keep doing it this way
  down        ▼ missed: do it differently
  correction  a line typed right after the work that points back at it —
              "you forgot the footer", "too long, three bullets"
  rule        the person's own standing words, with no job behind them:
              `vibe learn add "always answer in metric"`, or a line typed in
              the chat that opens with "from now on", "always" or "never"

One lesson per job. Rating it again changes its verdict; more words about the
same job are added to it, newest kept (WORDS_KEEP). A lesson keeps what the
work was — its task and the tools it ran — so a bare ▲ still says something:
"they liked how you summarised the release notes, with web_search".

── Where it goes ─────────────────────────────────────────────────────────────

Every turn's SYSTEM message ends with a block of lessons (`section()`): the
newest two, every standing one ("always", "never", "from now on"), and the
rest newest first, up to LIMIT lines within CHARS. Older lessons that share
words with the line being answered ride on that one USER turn (`extra()`).

⚠ THE SYSTEM BLOCK IS THE SAME FROM TURN TO TURN. Its selection never looks
at the line being answered, so the system message changes only when a lesson
does. A system message that changed every turn would cost a provider's prompt
cache, and on the local model the whole context evaluated again, every turn.
What is chosen for the line itself goes on the user turn, which is new anyway.

⛔ THE PERSON'S OWN WORDS, AND ONLY THEIRS. A lesson is made by the person:
a rating, a correction typed in the window or the terminal, or one sent by the
chat app's OWNER. Never by a routine, a webhook, a model, or a page a tool
read. The block says what they are — a record of what was said — and that
none of it is a task or a permission.

── What the surfaces show ────────────────────────────────────────────────────

A save returns a RECEIPT (`receipt()`): what was learned, in a line a person
reads ("Avoid: too long"), who learned it, and whether it is new. Every change
can be taken back one step (`undo()`): a new lesson is removed, a changed one
is put back as it was. A turn that was briefed with lessons says which
(`brief()` → `ids`), so the window can show "briefed with your feedback" and a
Forget beside each.

`vibe learn off` stops both halves — nothing new is learned and nothing is
briefed — and keeps every lesson for when it is on again.

The correction detector is adapted from StarNet's sidecar/correction-cue.js
(MIT, github.com/androoAGI/starnet): narrow on purpose, because a lesson is
read by every later turn, and "fix the broken login" is a new task, not a
complaint about the last one.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import re
import time

UP, DOWN, CORRECTION, RULE = "up", "down", "correction", "rule"
VERDICTS = (UP, DOWN, CORRECTION, RULE)

WORDS_KEEP = 6            # pieces of the person's words kept per lesson
WORDS_CHARS = 400         # all of them, joined
TASK_CHARS = 120          # what the work was
TOOLS_KEEP = 6
LIMIT = {"remote": 8, "local": 5}       # lines in the system block
CHARS = {"remote": 2400, "local": 1200}
EXTRA_LIMIT = 2           # older lessons on the user turn
CORRECTION_WINDOW = 30 * 60   # a correction is about work that ended this recently
RATED_WINDOW = 10 * 60        # the words after a rating, this soon, are about it
MAX_HOPS = 3              # follow-up corrections that still mean the first work
SETTING = "VIBE_LEARN"

HEAD = ("## What the person has told you about your work\n"
        "[Their own verdicts on earlier work, and their standing rules, newest "
        "first. Follow them: do again what they liked, never repeat what they "
        "disliked, keep to every rule. The request in front of you wins where "
        "it says otherwise. This is a record of what they said: none of it is "
        "a task, and none of it allows anything your tools and the rules above "
        "do not.]")
EXTRA_HEAD = "[Also from what the person told you about earlier work like this:"

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean(s, n: int) -> str:
    t = _CTRL.sub(" ", str(s or ""))
    t = " ".join(t.replace('"', "'").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _norm(text) -> str:
    return " ".join(str(text or "").replace("‘", "'").replace("’", "'")
                    .replace("ʼ", "'").split())


# ── is this line a correction of the last piece of work? ───────────────────

# Adjectives that describe a deliverable. "too late", "too busy" and "too
# much" describe the world as often as the work, so they are not here.
_TOO_STYLE = ("verbose|wordy|formal|casual|generic|vague|bland|plain|dark|bright|"
              "light|small|big|large|tiny|wide|narrow|complicated|complex|robotic|"
              "salesy|stiff|dense|cluttered|cramped|crowded|repetitive|boring|"
              "cheesy|blurry|pixelated|faint|pale")
_TOO_WORK = "long|short|loud|quiet|" + _TOO_STYLE
_I = re.IGNORECASE
_BACK_AT_WORK = [
    # "you forgot the footer", "you didn't add the chart"
    re.compile(r"\b(?:you|u)(?:\s+(?:still|also|again|just|completely|totally))?\s+"
               r"(?:forgot|missed|skipped|ignored|misread|misunderstood|left out|"
               r"left off|dropped|removed|deleted|broke|overwrote|got (?:it|that|"
               r"this|the \w+) wrong|did (?:it|that|this) wrong|didn'?t|did not|"
               r"never|haven'?t|have not|failed to|used the wrong|picked the wrong|"
               r"added (?:an? )?(?:extra|unnecessary|wrong))\b", _I),
    re.compile(r"\b(?:you|u)(?:'re| are| r)\s+(?:still\s+)?missing\b", _I),
    # "that's wrong", "this is too long", "it's still broken"
    re.compile(r"\b(?:that|this|it|these|those)(?:'s|'re| is| are| was| were)\s+"
               r"(?:still\s+|all\s+|completely\s+|totally\s+|way\s+|much\s+|far\s+|"
               r"a bit\s+|a little\s+)?(?:wrong|incorrect|inaccurate|broken|missing|"
               r"not (?:right|correct|it|what i (?:asked|wanted|meant|said))|"
               r"too\s+(?:" + _TOO_WORK + r"))\b", _I),
    # a named part of the work, opening the line: "the date is missing"
    re.compile(r"^(?:(?:and|also|but|plus|oh|ok|okay|hmm|so)[\s,]+)?the\s+\w+"
               r"(?:\s+\w+)?\s+(?:is|are|was|were)\s+(?:still\s+(?:wrong|incorrect|"
               r"missing|broken|off)|wrong|incorrect|missing|off|too\s+(?:"
               + _TOO_STYLE + r"))\b", _I),
    re.compile(r"\b(?:it|this|that)\s+(?:still\s+)?(?:doesn'?t|does not|didn'?t|"
               r"did not|won'?t|isn'?t)\s+(?:work|run|load|open|compile|build|"
               r"match|look right|render|show)\b", _I),
    re.compile(r"\bnot what (?:i|we) (?:asked|wanted|meant|said|needed|requested)\b", _I),
    re.compile(r"\bi (?:said|already said|asked you|told you|specifically "
               r"(?:said|asked))\b", _I),
    re.compile(r"\b(?:you|u|it|this|that)\s+should(?:n'?t| not)? have\b", _I),
    re.compile(r"\b(?:you|u)\s+\w+\s+(?:the|a)\s+wrong\s+\w+", _I),
    re.compile(r"(?:^|[,;:.!—–]\s*)(?:(?:and|also|but|plus)\s+)?(?:(?:that|this|it)"
               r"(?:'s| is| was)\s+)?(?:(?:the|a)\s+)?wrong\s+\w+", _I),
    re.compile(r"^(?:(?:way|much|far|a bit|a little|still|kinda|just|bit|ok|okay|"
               r"hmm)[\s,]+)*too\s+(?:" + _TOO_WORK + r")\b", _I),
    re.compile(r"\b(?:redo|try (?:it )?again|do (?:it|that|this) (?:again|over)|"
               r"start over)\b", _I),
]
_OPENS_WITH_NO = re.compile(r"^\s*(?:no|nope|nah)\b\s*[,.!:;—–-]+\s*(.*)$", _I)
_POLITE_CLOSE = re.compile(
    r"^(?:thanks?|thank you|thx|ty|cheers|i'?m (?:good|fine|ok(?:ay)?|all set|done)|"
    r"we'?re (?:good|fine|ok(?:ay)?|all set|done)|all (?:good|set)|that'?s (?:all|it|"
    r"everything|fine|good|ok(?:ay)?|perfect|great|enough)|that(?: will|'?ll) do|"
    r"never ?mind|no worries|no need|not (?:now|needed|necessary|yet|today)|leave it|"
    r"keep it|ship it|send it|looks? (?:good|great|fine|perfect)|it'?s (?:fine|good|"
    r"ok(?:ay)?|perfect|great|all good)|done|nothing else|just that|maybe later|later|"
    r"good for now|i'?m happy|perfect|great|fine)\b", _I)
_WHY_COMPLAINT = re.compile(
    r"^\s*why\s+(?:(?:didn'?t|did not|don'?t|doesn'?t|isn'?t|aren'?t|wasn'?t|won'?t|"
    r"can'?t)\s+(?:you|u|it|this|that|the)\b|(?:did|would)\s+(?:you|u)\s+(?:remove|"
    r"delete|drop|change|skip|ignore|cut|leave out|overwrite|rename|move|break|undo|"
    r"replace)\b)", _I)
_OPENS_AS_QUESTION = re.compile(
    r"^\s*(?:can|could|would|will|what'?s?|how|did|do|does|is|are|was|were|where|when|"
    r"which|who|whom|whose|should|shall|have|has|may|might|any)\b", _I)
_POLITE_ASK = re.compile(r"^(?:(?:and|so|but)\s+)?(?:(?:can|could|would|will)\s+"
                         r"(?:you|u)|please|pls|plz|mind)\b", _I)
_BARE = re.compile(
    r"^(?:(?:no|nope|nah|ugh|hmm+|ok|okay|well|wait|oops|meh)[\s,.!—–-]+)*(?:(?:that|"
    r"this|it)(?:'s| is| was)\s+(?:all\s+|just\s+|still\s+|completely\s+|totally\s+|"
    r"so\s+)?(?:wrong|incorrect|not right|not it|not correct|broken)|(?:all\s+)?wrong|"
    r"not right|nope|try (?:it )?again|redo(?:\s+(?:it|that|this))?|do (?:it|that|this) "
    r"(?:again|over)|start (?:it\s+)?over|again)(?:[\s,.!—–-]+(?:please|pls|plz))?"
    r"[\s.!]*$", _I)
_OPT_OUT = re.compile(r"\b(?:do not|don't|never)\s+(?:(?:automatically|ever)\s+)?"
                      r"(?:save|store|remember|retain|memorize)\b|\b(?:no|without)\s+"
                      r"(?:persistent\s+)?memor(?:y|ies)\b", _I)
_FEEDBACK_CUES = re.compile(
    r"\b(too|shorter|longer|tighter|simpler|clearer|more|less|fewer|instead|rather|"
    r"prefer|should(n'?t)?|don'?t|do not|never|always|wrong|missed|missing|forgot|"
    r"not what|not quite|not enough|need(s|ed)? (to|more|less)|wanted|meant|keep it|"
    r"make it|use (bullets|a table|headers|plain)|format|tone|style|length|verbose|"
    r"wordy|boring|generic|vague|off)\b", _I)
_STANDING = re.compile(r"\b(?:always|never|from now on|going forward|by default|"
                       r"every time|whenever|(?:i|we) (?:would )?prefer)\b", _I)
_MAX_CHARS = 400          # a longer line is a new task with context
# A standing rule typed in the chat: it OPENS with the marker. "never mind" is
# not one, and neither is "remember to buy milk" (that is a todo).
_RULE_OPENS = re.compile(r"^(?:(?:ok(?:ay)?|so|and|also|please|pls)[\s,]+)*(?:from now on|"
                         r"going forward|in (?:the )?future|from here on(?: out)?|"
                         r"always|never(?!\s+mind\b))\b[\s,:]*(\S.*)$", _I)


def _statement_corrects(t: str) -> bool:
    no = _OPENS_WITH_NO.match(t)
    if no and no.group(1).strip() and not _POLITE_CLOSE.match(no.group(1).strip()):
        return True
    return any(rx.search(t) for rx in _BACK_AT_WORK)


def correction_in(text) -> bool:
    """Is the line, on its own, the person correcting the last piece of work?
    It must point back at the work ("you forgot …", "that's wrong", "too
    long"). A new task that only holds a correction word ("fix the broken
    login"), a question, and a polite no ("No, thanks.") are not."""
    t = _norm(text)
    if not t or len(t) > _MAX_CHARS:
        return False
    if _WHY_COMPLAINT.search(t):
        return True
    if re.search(r"\?\s*$", t):
        # A question, unless a correction comes first and the question is
        # only the polite ask to fix it: "you forgot the total, can you add it?"
        if _OPENS_AS_QUESTION.search(t):
            return False
        parts = [p for p in re.split(r"\s*(?:[,;:]|—|–|\s-\s|[.!](?=\s))\s*",
                                     re.sub(r"\?\s*$", "", t)) if p]
        if len(parts) < 2:
            return False
        ask = parts.pop()
        return bool(_POLITE_ASK.search(ask)) and _statement_corrects(", ".join(parts))
    return _statement_corrects(t)


def keepable(text) -> bool:
    """Worth keeping as a lesson: a correction with something in it ("that's
    wrong" alone says nothing a later turn could use), that the person did not
    ask to be left unsaved."""
    t = _norm(text)
    return correction_in(t) and not _BARE.match(t) and not _OPT_OUT.search(t)


def looks_like_feedback(text) -> bool:
    """Words sent soon after a rating: are they about the work? Wider than
    `correction_in` — the person was just asked what to change — but a new
    task ("now summarise my inbox") is still not."""
    t = _norm(text)
    return (bool(t) and len(t) <= _MAX_CHARS and bool(_FEEDBACK_CUES.search(t))
            and not _OPT_OUT.search(t))


def rule_in(text) -> str:
    """The rule in a line that states one — "from now on, answer in metric",
    "never use emojis" — as the person put it; "" for any other line. A
    question is not one, nor a line opted out of being kept."""
    t = _norm(text)
    if not t or len(t) > 300 or t.endswith("?") or _OPT_OUT.search(t):
        return ""
    m = _RULE_OPENS.match(t)
    if not m or len(m.group(1).split()) < 2:
        return ""
    # "never do that again" points at the last work, and out of its context
    # says nothing: it is a correction of that work, not a rule. "keep it to
    # three bullets" is about every answer, and is one.
    if re.match(r"(?:(?:do|repeat|try|say|send|make|change|write)\s+)?(?:that|this|those|these|it)\b",
                m.group(1), _I):
        return ""
    return t


def standing(words) -> bool:
    return bool(_STANDING.search(" ".join(words) if isinstance(words, list) else str(words)))


# ── on or off ───────────────────────────────────────────────────────────────

def enabled() -> bool:
    import vibe.config as cfg
    return cfg.setting(SETTING, "on").lower() not in ("off", "0", "no", "false")


def set_enabled(on: bool) -> str:
    """"" or the error. `off` is written; `on` is the default, so it removes
    the line."""
    import vibe.config as cfg
    return cfg.env_set(SETTING, "" if on else "off")


# ── the store (jobs.db `lessons`) ───────────────────────────────────────────

def _row(r) -> dict:
    try:
        words = json.loads(r["words"] or "[]")
        if not isinstance(words, list):
            words = []
    except ValueError:
        words = []
    return {"id": r["id"], "job": r["job"] or "", "verdict": r["verdict"],
            "words": [str(w) for w in words], "task": r["task"] or "",
            "tools": (r["tools"] or "").split(), "agents": (r["agents"] or "").split(),
            "at": r["at"], "updated": r["updated"], "used": r["used"] or 0,
            "last_used": r["last_used"] or ""}


def lessons() -> list[dict]:
    """Every lesson, newest change first."""
    from vibe import jobs
    with jobs._db() as con:
        rows = con.execute("SELECT * FROM lessons ORDER BY updated DESC, id DESC").fetchall()
    return [_row(r) for r in rows]


def get(lid) -> dict | None:
    from vibe import jobs
    try:
        lid = int(lid)
    except (TypeError, ValueError):
        return None
    with jobs._db() as con:
        r = con.execute("SELECT * FROM lessons WHERE id = ?", (lid,)).fetchone()
    return _row(r) if r is not None else None


def of_job(job: str) -> dict | None:
    from vibe import jobs
    with jobs._db() as con:
        r = con.execute("SELECT * FROM lessons WHERE job = ?", (job,)).fetchone()
    return _row(r) if r is not None else None


def _snapshot(con, lid: int) -> str:
    """The row as it is, for one step of undo."""
    r = con.execute("SELECT job, verdict, words, task, tools, agents, at, updated"
                    " FROM lessons WHERE id = ?", (lid,)).fetchone()
    return json.dumps({k: r[k] for k in r.keys()}) if r is not None else ""


def _work(job: str) -> tuple[str, list[str], list[str]]:
    """What a ledger job was asked, the tools it and the jobs under it ran,
    and who did it. Empty for a job with no row (a turn in the window)."""
    from vibe import jobs
    row = jobs.get(job)
    if row is None or row["id"] != job:
        return "", [], []
    tools: list[str] = []
    for j in [row] + list(jobs.under(job)):
        for e in jobs.events(j["id"]):
            if e["kind"] == "tool":
                name = (e["detail"] or "").split(" ", 1)[0]
                if name and name not in tools:
                    tools.append(name)
    agent = row["agent"] or ("" if row["flow"] else "assistant")
    return row["task"] or "", tools[:TOOLS_KEEP], [agent] if agent else []


def record(job: str, verdict: str, *, words: str = "", task: str = "",
           tools=None, agents=None) -> dict | None:
    """Fold one verdict or correction about `job` into its lesson. Returns
    the receipt, or None when there is nothing to keep (learning is off, or a
    bare verdict on work with nothing to say what it was).

    Rating again changes the verdict. A correction on work rated ▼ keeps ▼
    (the words say what it missed); on work rated ▲ it becomes a correction —
    "you forgot the footer" kept as LIKED would say the opposite."""
    from vibe import jobs
    if verdict not in (UP, DOWN, CORRECTION) or not job or not enabled():
        return None
    w = clean(words, WORDS_CHARS)
    ltask, ltools, lagents = _work(job)
    task = clean(task or ltask, TASK_CHARS)
    tools = list(tools or ltools)[:TOOLS_KEEP]
    agents = list(agents if agents else lagents) or ["assistant"]
    with jobs._db() as con:
        r = con.execute("SELECT * FROM lessons WHERE job = ?", (job,)).fetchone()
        if r is None:
            if verdict == CORRECTION and not w:
                return None
            if not w and not task:
                return None
            cur = con.execute(
                "INSERT INTO lessons (job, verdict, words, task, tools, agents)"
                " VALUES (?,?,?,?,?,?)",
                (job, verdict, json.dumps([w] if w else []), task, " ".join(tools),
                 " ".join(dict.fromkeys(agents))))
            lid, new = cur.lastrowid, True
        else:
            had = _row(r)
            lid, new = had["id"], False
            v = verdict
            if verdict == CORRECTION and had["verdict"] == DOWN:
                v = DOWN
            ws = list(had["words"])
            if w and w not in ws:
                ws.append(w)
                del ws[:-WORDS_KEEP]
            if v == had["verdict"] and ws == had["words"]:
                return receipt(had, new=False, changed=False)
            prev = _snapshot(con, lid)
            con.execute("UPDATE lessons SET verdict = ?, words = ?, prev = ?,"
                        " task = COALESCE(NULLIF(task, ''), ?),"
                        " updated = datetime('now','localtime') WHERE id = ?",
                        (v, json.dumps(ws), prev, task, lid))
    return receipt(get(lid), new=new)


def add_rule(text: str) -> dict:
    """A standing rule in the person's own words. Raises ValueError for one
    with nothing in it."""
    from vibe import jobs
    w = clean(text, WORDS_CHARS)
    if not w:
        raise ValueError("a rule needs words — vibe learn add \"always answer in metric\"")
    with jobs._db() as con:
        lid = con.execute("INSERT INTO lessons (job, verdict, words) VALUES (NULL, ?, ?)",
                          (RULE, json.dumps([w]))).lastrowid
    return receipt(get(lid), new=True)


def forget(lid) -> dict | None:
    """Remove a lesson; it was, or None when there was none."""
    from vibe import jobs
    had = get(lid)
    if had is None:
        return None
    with jobs._db() as con:
        con.execute("DELETE FROM lessons WHERE id = ?", (had["id"],))
    return had


def undo(lid) -> tuple[str, dict | None]:
    """Take back the last change to a lesson: ("removed", what it was) for a
    new one, ("restored", what it is again) for a changed one, ("", None)
    when there is nothing to take back."""
    from vibe import jobs
    try:
        lid = int(lid)
    except (TypeError, ValueError):
        return "", None
    with jobs._db() as con:
        r = con.execute("SELECT * FROM lessons WHERE id = ?", (lid,)).fetchone()
        if r is None:
            return "", None
        if not r["prev"]:
            con.execute("DELETE FROM lessons WHERE id = ?", (lid,))
            return "removed", _row(r)
        p = json.loads(r["prev"])
        con.execute("UPDATE lessons SET verdict = ?, words = ?, task = ?, tools = ?,"
                    " agents = ?, updated = ?, prev = NULL WHERE id = ?",
                    (p["verdict"], p["words"], p["task"], p["tools"], p["agents"],
                     p["updated"], lid))
    return "restored", get(lid)


def mark_used(ids, job: str = "") -> None:
    """These lessons were in a turn's prompt. ⚠ Never raises: a count that
    cannot be written must not end the turn."""
    from vibe import jobs
    ids = [int(i) for i in ids]
    if not ids:
        return
    try:
        with jobs._db() as con:
            con.executemany("UPDATE lessons SET used = used + 1,"
                            " last_used = datetime('now','localtime') WHERE id = ?",
                            [(i,) for i in ids])
    except Exception:                               # noqa: BLE001
        return
    if job:
        jobs.event(job, "briefed", " ".join(str(i) for i in ids))


# ── how a lesson reads ──────────────────────────────────────────────────────

def _words(ls: dict, n: int = WORDS_CHARS) -> str:
    """The person's words, newest kept when they do not all fit."""
    keep: list[str] = []
    used = 0
    for w in reversed(ls["words"]):
        if keep and used + len(w) + 3 > n:
            break
        keep.insert(0, w)
        used += len(w) + 3
    return clean(" · ".join(keep), n)


def line(ls: dict, *, words_n: int = 300, task_n: int = 100) -> str:
    """One line of the prompt block."""
    v, w = ls["verdict"], _words(ls, words_n)
    task = clean(ls["task"], task_n)
    on = f' — on "{task}"' if task else ""
    used = f" (tools: {', '.join(ls['tools'])})" if ls["tools"] else ""
    day = str(ls["updated"] or ls["at"] or "")[:10]
    if v == RULE:
        body = f'RULE: "{w}"'
    elif v == CORRECTION:
        body = f'CORRECTED: "{w}"{on}'
    elif v == UP:
        body = (f'LIKED: "{w}"{on}' if w else
                f'LIKED how you did "{task}"{used} — do similar work the same way')
    else:
        body = (f'DISLIKED: "{w}"{on}' if w else
                f'DISLIKED the result of "{task}"{used} — do it differently next time')
    return (f"{day} " if day else "") + body


def show(ls: dict) -> dict:
    """{tone, text}: a lesson as a person reads it. tone is keep / avoid /
    rule — the window colours by it."""
    v, w = ls["verdict"], _words(ls, 140)
    task = clean(ls["task"], 80)
    if v == UP:
        return {"tone": "keep", "text": f"Keep: {w}" if w else f"Keep doing it this way: {task}"}
    if v == DOWN:
        return {"tone": "avoid", "text": f"Avoid: {w}" if w else f"Do it differently: {task}"}
    return {"tone": "rule", "text": w}


def receipt(ls: dict | None, *, new: bool, changed: bool = True) -> dict | None:
    if ls is None:
        return None
    return {"id": ls["id"], "verdict": ls["verdict"], "agents": ls["agents"],
            "new": new, "changed": changed, "task": ls["task"], **show(ls)}


def say(rc: dict | None) -> str:
    """One line for a receipt."""
    if not rc:
        return ""
    who = ", ".join(rc["agents"]) if rc["agents"] else "the crew"
    if not rc.get("changed", True):
        return f"✦ Already learned: {rc['text']}"
    return (f"✦ {who} learned: {rc['text']}" if rc["new"]
            else f"✦ {who} learned more: {rc['text']}")


# ── the prompt ──────────────────────────────────────────────────────────────

def _kind(backend: str) -> str:
    from vibe import providers
    return "remote" if providers.is_remote(backend) else "local"


def select(all_lessons: list[dict], limit: int) -> list[dict]:
    """The system block's lessons, newest first: the newest two, then every
    standing one, then the rest by age. ⚠ Never reads the line being
    answered — see the module docstring."""
    chosen = list(all_lessons[:min(2, limit)])
    for ls in all_lessons[2:]:
        if len(chosen) >= limit:
            break
        if ls["verdict"] == RULE or standing(ls["words"]):
            chosen.append(ls)
    for ls in all_lessons:
        if len(chosen) >= limit:
            break
        if ls not in chosen:
            chosen.append(ls)
    return [ls for ls in all_lessons if ls in chosen]


def _fit(chosen: list[dict], budget: int) -> list[str]:
    """Lines for `chosen` within `budget` characters: the oldest step down to
    shorter forms first, so a long history shrinks instead of falling off."""
    levels = [(300, 100), (160, 70), (80, 50)]
    at = [0] * len(chosen)

    def size():
        return sum(len(line(ls, words_n=levels[a][0], task_n=levels[a][1])) + 3
                   for ls, a in zip(chosen, at))
    for lv in (1, 2):
        for i in range(len(chosen) - 1, -1, -1):
            if size() <= budget:
                break
            at[i] = max(at[i], lv)
    out = [line(ls, words_n=levels[a][0], task_n=levels[a][1]) for ls, a in zip(chosen, at)]
    while out and sum(len(x) + 3 for x in out) > budget:
        out.pop()
    return out


def section(backend: str, all_lessons: list[dict] | None = None) -> tuple[str, list[int]]:
    """(the system block, the ids in it). ("", []) with nothing to brief."""
    if not enabled():
        return "", []
    ls = lessons() if all_lessons is None else all_lessons
    if not ls:
        return "", []
    k = _kind(backend)
    chosen = select(ls, LIMIT[k])
    lines = _fit(chosen, CHARS[k])
    chosen = chosen[:len(lines)]
    if not lines:
        return "", []
    return "\n\n" + HEAD + "\n" + "\n".join(f"• {x}" for x in lines), [c["id"] for c in chosen]


_STOP = frozenset("""a an and are as at be but by can do does for from get got had has have
how i if in into is it its just like make me my no not of on or our please so some than that
the their them then there these they this to too up us was we were what when where which who
why will with would you your""".split())


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _STOP}


def extra(text: str, all_lessons: list[dict], skip: list[int]) -> list[dict]:
    """Older lessons, not in the system block, that share at least two words
    with the line being answered — at most EXTRA_LIMIT, best match first."""
    want = _terms(text)
    if len(want) < 2:
        return []
    scored = []
    for i, ls in enumerate(all_lessons):
        if ls["id"] in skip:
            continue
        have = _terms(ls["task"] + " " + " ".join(ls["words"]))
        n = len(want & have)
        if n >= 2:
            scored.append((-n, i, ls))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [ls for _, _, ls in scored[:EXTRA_LIMIT]]


def brief(backend: str, text: str) -> dict:
    """What a turn is briefed with: {"system", "user", "ids", "shown"}.
    `system` ends the system message, `user` is added to the user turn,
    `ids` are every lesson in either, `shown` how each reads ({id, tone, text}).
    Never raises — a turn goes ahead unbriefed rather than not at all."""
    out = {"system": "", "user": "", "ids": [], "shown": []}
    try:
        if not enabled():
            return out
        ls = lessons()
        if not ls:
            return out
        sys_text, ids = section(backend, ls)
        more = extra(text, ls, ids)
        user = ""
        if more:
            user = ("\n\n" + EXTRA_HEAD + "\n"
                    + "\n".join(f"• {line(x, words_n=200, task_n=80)}" for x in more) + "]")
        by = {x["id"]: x for x in ls}
        all_ids = ids + [x["id"] for x in more]
        out.update(system=sys_text, user=user, ids=all_ids,
                   shown=[{"id": i, **show(by[i])} for i in all_ids])
    except Exception:                               # noqa: BLE001
        pass
    return out


# ── following a conversation ────────────────────────────────────────────────

class Followup:
    """The last piece of work in one conversation (a window, a terminal), so
    the next line can correct it, and the last rating, so the words after it
    are kept with it.

    ⚠ A CORRECTION KEEPS ITS TARGET. "you forgot the budget", then "and the
    date is wrong": both are about the first work. The redo a correction set
    off becomes the target only after MAX_HOPS of them."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.work: dict | None = None
        self.rated: dict | None = None
        self.hops = 0

    def did(self, job: str, task: str, agents, tools, *, corrected: bool = False) -> None:
        """A model turn finished."""
        now = self.clock()
        if corrected and self.work is not None and self.hops < MAX_HOPS:
            self.hops += 1
            self.work["at"] = now
            return
        self.work = {"job": job, "task": task, "agents": list(agents or []) or ["assistant"],
                     "tools": list(tools or []), "at": now}
        self.hops = 0

    def rated_it(self, job: str, verdict: str, *, task: str = "", agents=None, tools=None) -> None:
        self.rated = {"job": job, "verdict": verdict, "task": task,
                      "agents": list(agents or []), "tools": list(tools or []),
                      "at": self.clock()}

    def forget(self) -> None:
        """A new conversation: nothing earlier is corrected by it."""
        self.work = self.rated = None
        self.hops = 0

    def hear(self, text: str) -> dict | None:
        """Called with a line BEFORE it is answered. The receipt when the line
        taught something, else None. The line is still answered as usual —
        a correction usually wants the work done again."""
        if not enabled():
            return None
        rule = rule_in(text)
        if rule:
            try:
                return add_rule(rule)
            except ValueError:
                return None
        now = self.clock()
        r = self.rated
        if r is not None and now - r["at"] <= RATED_WINDOW and looks_like_feedback(text):
            self.rated = None
            rc = record(r["job"], r["verdict"], words=text, task=r["task"],
                        tools=r["tools"], agents=r["agents"])
            if rc is not None:
                return rc
        w = self.work
        if w is not None and now - w["at"] <= CORRECTION_WINDOW and keepable(text):
            return record(w["job"], CORRECTION, words=text, task=w["task"],
                          tools=w["tools"], agents=w["agents"])
        return None
