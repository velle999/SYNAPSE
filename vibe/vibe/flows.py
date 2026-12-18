"""flows.py — workflows: one task carried through several members of the crew,
sorted, split, joined and looped on the way.

  ~/.config/synui/ai/flows/<name>.json   {"steps": "<the line>", "description",
                                          "budget", "wait"}

A flow's steps are written as one line:

  researcher > writer                 in turn: each hands its answer to the next
  route(code: coder, research: researcher, else: writer)
                                      one lane, chosen by the words in the work
  each(researcher | reviewer) > writer
                                      both work on the same thing at once, and
                                      what they hand on is both answers
  parts(coder | coder) > reviewer     the work as numbered parts, a part to each
  turns(alice | bob)                  each run goes to the next branch in turn
  loop(writer > reviewer, 3)          draft and review, up to 3 passes; the
                                      reviewer ends it early with APPROVED
  researcher > writer > @publish      hand the result to another flow

A name is a crew member (`vibe crew`), or `assistant` — the assistant itself,
on its own backend. A branch or a lane is itself a line: `each(a > b | c)`.

⛔ ONE JOB, ONE LIMIT. A run is a job in jobs.db (`flow` set); each step is a
child job `<job>.<n>` run exactly as a crew dispatch is (crew.run_member), so
every step's spend counts toward the run, and the run's limit — the flow's
budget, or the per-job limit — is checked before each step. At the limit it
stops, and hands back what was finished and where it stopped.

⛔ NOTHING ASKS LESS THAN IT WOULD. A step works in its own mode or the run's,
whichever does less, and every tool that asks first asks the same person —
the window, the terminal, or the chat app with nobody at the desk. Questions
from branches running at once are asked one at a time.

⚠ BRANCHES RUN AT ONCE only when every member in them works on a cloud
backend: the local model answers one request at a time, and a llama_cpp model
cannot be shared between threads. `wait` (minutes, 10) bounds branches that
run at once; a branch still working then is left out and the result is marked
partial.

A hand-off starts the other flow as a separate run with its own budget, only
when this one finished cleanly; a chain is at most MAX_HANDOFFS long and never
comes back to a flow already in it.

WATCHING A RUN. A model with a `flow_watch` callable (the window's) is told
as the run goes: {"ev": "start", layout…}, then "step" with the step's path
and working / done / failed / stopped, "lane", "turn", "pass", "approved",
"parts", "left", and "end". The path is the id flow_view.layout gives the
same box. ⚠ It is called from branch threads too, and must not raise into
the run: a picture that cannot be drawn is no reason to stop the work.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ASSISTANT = "assistant"
SPLITS = ("each", "parts", "turns")
MAX_STEPS = 20          # member steps in one flow's line
MAX_DEPTH = 4           # brackets inside brackets
MAX_BRANCHES = 6
MAX_PASSES = 5
MAX_HANDOFFS = 4        # flows in one chain
WAIT_DEFAULT = 10       # minutes for branches running at once
WAIT_MAX = 120
_MINUTE = 60            # seconds in a minute of `wait` (the tests shorten it)
APPROVED = "APPROVED"
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")     # a routine's and a member's

# The two lanes with words of their own. A lane named anything else matches
# that word; a quoted lane matches any of its comma-separated words.
LANE_WORDS = {
    "code": ("code", "coding", "program", "programming", "script", "function",
             "bug", "fix", "refactor", "implement", "compile", "deploy", "repo",
             "commit", "pull request", "unit test", "python", "rust",
             "javascript", "typescript", "golang", "c++", "sql", "regex",
             "stack trace", "api"),
    "research": ("research", "find out", "look up", "look into", "compare",
                 "comparison", "investigate", "dig up", "sources", "survey",
                 "pros and cons", "what is", "what are", "who is", "why does",
                 "how does", "summarise", "summarize"),
}

PRESETS = {
    "research-line": {
        "steps": "researcher > writer",
        "description": "one member finds out, the next writes it up"},
    "sorting-office": {
        "steps": "route(code: coder, research: researcher, else: writer)",
        "description": "coding to the coder, research to the researcher, the rest to the writer"},
    "second-opinion": {
        "steps": "each(researcher | reviewer) > writer",
        "description": "two members look at it at once, and the writer answers from both"},
    "draft-and-review": {
        "steps": "loop(writer > reviewer, 3)",
        "description": "the writer drafts, the reviewer reviews, up to three passes"},
    "split-the-work": {
        "steps": "parts(coder | coder) > reviewer",
        "description": "the job split in two, a coder on each half, then a review"},
}


class FlowError(Exception):
    """Something the person has to fix, said in words they can act on."""


# ── the line ────────────────────────────────────────────────────────────────

_TOK = re.compile(r'\s*(?:(?P<str>"[^"]*")|(?P<num>\d+)|(?P<name>[A-Za-z0-9][A-Za-z0-9_-]*)'
                  r'|(?P<sym>[>|(),:@]))')


def _tokens(text: str) -> list[tuple[str, str]]:
    out, i = [], 0
    text = text.strip()
    while i < len(text):
        m = _TOK.match(text, i)
        if not m or m.end() == i:
            raise FlowError(f"cannot read the steps at {text[i:i + 12]!r}")
        kind = m.lastgroup
        val = m.group(kind)
        out.append((kind, val[1:-1] if kind == "str" else
                    val.lower() if kind == "name" else val))
        i = m.end()
        while i < len(text) and text[i].isspace():
            i += 1
    return out


class _Parser:
    def __init__(self, text: str):
        self.t = _tokens(text)
        self.i = 0
        if not self.t:
            raise FlowError("a flow needs at least one step, e.g. \"researcher > writer\"")

    def peek(self, k: int = 0) -> tuple[str, str]:
        j = self.i + k
        return self.t[j] if j < len(self.t) else ("end", "")

    def take(self, want: str | None = None) -> tuple[str, str]:
        tok = self.peek()
        if want is not None and tok[1] != want:
            got = tok[1] or "the end"
            raise FlowError(f"expected {want!r} but found {got!r}")
        self.i += 1
        return tok

    def done(self) -> dict:
        tree = self.seq()
        if self.peek()[0] != "end":
            raise FlowError(f"cannot read the steps from {self.peek()[1]!r} on — "
                            f"stages are joined with >")
        return tree

    def seq(self) -> dict:
        stages = [self.stage()]
        while self.peek() == ("sym", ">"):
            self.take()
            stages.append(self.stage())
        return {"kind": "seq", "stages": stages}

    def stage(self) -> dict:
        kind, val = self.peek()
        if (kind, val) == ("sym", "@"):
            self.take()
            k, name = self.take()
            if k != "name":
                raise FlowError("@ is followed by the name of the flow to hand to")
            return {"kind": "handoff", "flow": name}
        if kind != "name":
            raise FlowError(f"expected a member's name but found {val or 'the end'!r}")
        if self.peek(1) == ("sym", "("):
            if val in SPLITS:
                return self.split(val)
            if val == "route":
                return self.route()
            if val == "loop":
                return self.loop()
            raise FlowError(f"{val}(…) is not a kind of stage — each, parts, turns, "
                            f"route or loop")
        self.take()
        return {"kind": "step", "who": val}

    def split(self, how: str) -> dict:
        self.take()
        self.take("(")
        branches = [self.seq()]
        while self.peek() == ("sym", "|"):
            self.take()
            branches.append(self.seq())
        self.take(")")
        return {"kind": how, "branches": branches}

    def route(self) -> dict:
        self.take()
        self.take("(")
        lanes = []
        while True:
            k, v = self.take()
            if k not in ("name", "str"):
                raise FlowError("a lane starts with its words, then a colon: "
                                "route(code: coder, else: writer)")
            self.take(":")
            if k == "str":
                words = [w.strip().lower() for w in v.split(",") if w.strip()]
                if not words:
                    raise FlowError("a quoted lane needs words in it")
                key = {"words": words}
            else:
                key = {"lane": v}
            lanes.append({**key, "then": self.seq()})
            if self.peek() == ("sym", ","):
                self.take()
                continue
            break
        self.take(")")
        return {"kind": "route", "lanes": lanes}

    def loop(self) -> dict:
        self.take()
        self.take("(")
        body = self.seq()
        passes = 3
        if self.peek() == ("sym", ","):
            self.take()
            k, v = self.take()
            if k != "num":
                raise FlowError("a loop's second part is how many passes, 1 to 5")
            passes = int(v)
        self.take(")")
        return {"kind": "loop", "body": body, "passes": passes}


def _check(tree: dict, top: bool = True, depth: int = 0) -> int:
    """Raise FlowError for a line that parses but cannot run; return its
    number of member steps."""
    if depth > MAX_DEPTH:
        raise FlowError(f"brackets go at most {MAX_DEPTH} deep")
    k = tree["kind"]
    if k == "seq":
        n = 0
        last = len(tree["stages"]) - 1
        for i, st in enumerate(tree["stages"]):
            if st["kind"] == "handoff":
                if not top or i != last:
                    raise FlowError("a hand-off (@flow) is the last step of a flow")
                if i == 0:
                    raise FlowError("a flow does some work before it hands it on")
                continue
            n += _check(st, top=False, depth=depth)
        return n
    if k == "step":
        return 1
    if k in SPLITS:
        b = tree["branches"]
        if len(b) < 2:
            raise FlowError(f"{k}(…) has at least two branches, joined with |")
        if len(b) > MAX_BRANCHES:
            raise FlowError(f"{k}(…) has at most {MAX_BRANCHES} branches")
        return sum(_check(x, top=False, depth=depth + 1) for x in b)
    if k == "route":
        lanes = tree["lanes"]
        elses = [i for i, ln in enumerate(lanes) if ln.get("lane") == "else"]
        if elses != [len(lanes) - 1]:
            raise FlowError("a route ends with one else lane: what the others do not take")
        if len(lanes) < 2:
            raise FlowError("a route has a lane besides else")
        keys = [json.dumps(ln.get("lane") or ln.get("words")) for ln in lanes]
        if len(set(keys)) != len(keys):
            raise FlowError("two lanes of a route have the same words")
        return sum(_check(ln["then"], top=False, depth=depth + 1) for ln in lanes)
    if k == "loop":
        if not 1 <= tree["passes"] <= MAX_PASSES:
            raise FlowError(f"a loop makes 1 to {MAX_PASSES} passes")
        body = tree["body"]["stages"]
        if len(body) > 1 and body[-1]["kind"] != "step":
            raise FlowError("a loop's last step is the member who reviews the work")
        return _check(tree["body"], top=False, depth=depth + 1)
    raise FlowError(f"unknown stage {k}")


def parse(text: str) -> dict:
    """The line as a tree, checked. FlowError if it cannot run."""
    tree = _Parser(text).done()
    n = _check(tree)
    if n > MAX_STEPS:
        raise FlowError(f"a flow has at most {MAX_STEPS} steps; this one has {n}")
    return tree


def render(tree: dict) -> str:
    """The tree written back as a line, in the form `vibe flow` shows."""
    k = tree["kind"]
    if k == "seq":
        return " > ".join(render(s) for s in tree["stages"])
    if k == "step":
        return tree["who"]
    if k == "handoff":
        return f"@{tree['flow']}"
    if k in SPLITS:
        return f"{k}(" + " | ".join(render(b) for b in tree["branches"]) + ")"
    if k == "route":
        parts = []
        for ln in tree["lanes"]:
            key = ln.get("lane") or ('"' + ", ".join(ln["words"]) + '"')
            parts.append(f"{key}: {render(ln['then'])}")
        return "route(" + ", ".join(parts) + ")"
    if k == "loop":
        return f"loop({render(tree['body'])}, {tree['passes']})"
    return "?"


def members_of(tree: dict) -> list[str]:
    """Every name the line uses, in order, once."""
    out: list[str] = []

    def walk(t):
        k = t["kind"]
        if k == "step" and t["who"] not in out:
            out.append(t["who"])
        for s in t.get("stages", ()):
            walk(s)
        for b in t.get("branches", ()):
            walk(b)
        for ln in t.get("lanes", ()):
            walk(ln["then"])
        if k == "loop":
            walk(t["body"])
    walk(tree)
    return out


def handoff_of(tree: dict) -> str:
    last = tree["stages"][-1]
    return last["flow"] if last["kind"] == "handoff" else ""


# ── the store ───────────────────────────────────────────────────────────────

def flows_dir() -> Path:
    home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(home) / "synui" / "ai" / "flows"


def state_path() -> Path:
    from vibe.store import data_dir
    return data_dir() / "flows-state.json"


def check_name(name: str) -> None:
    if not _NAME_RE.match(name or "") or name == ASSISTANT:
        raise FlowError(f"a flow's name is 1-40 of a-z 0-9 _ - (starting with a letter "
                        f"or digit), and not `assistant`: {name!r}")


def _path(name: str) -> Path:
    return flows_dir() / f"{name}.json"


def missing_members(tree: dict) -> list[str]:
    from vibe import crew
    return [n for n in members_of(tree) if n != ASSISTANT and crew.load(n) is None]


def load(name: str) -> dict | None:
    """{name, steps, tree, description, budget, wait}, or None if there is no
    such flow or its file does not read or its steps no longer parse."""
    try:
        check_name(name)
        d = json.loads(_path(name).read_text(encoding="utf-8"))
        tree = parse(str(d["steps"]))
    except (FlowError, OSError, ValueError, KeyError, TypeError):
        return None
    return {"name": name, "steps": render(tree), "tree": tree,
            "description": str(d.get("description") or ""),
            "budget": d.get("budget"), "wait": int(d.get("wait") or WAIT_DEFAULT)}


def all_flows() -> list[dict]:
    d = flows_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        f = load(p.stem)
        if f is not None:
            out.append(f)
    return out


def broken() -> list[str]:
    d = flows_dir()
    if not d.is_dir():
        return []
    return [p.stem for p in sorted(d.glob("*.json")) if load(p.stem) is None]


def _chain_back_to(start: str, steps_of) -> list[str]:
    """The hand-off chain from `start`, by `steps_of(name) -> tree | None`."""
    chain, name = [], start
    while name and name not in chain:
        chain.append(name)
        tree = steps_of(name)
        name = handoff_of(tree) if tree is not None else ""
    if name:
        chain.append(name)          # the repeat: a cycle
    return chain


def save(f: dict) -> dict:
    """Write a flow: {name, steps, description?, budget?, wait?}. Checked
    first — the line, its members, where it hands on — and FlowError if not."""
    name = str(f.get("name") or "").strip().lower()
    check_name(name)
    tree = parse(str(f.get("steps") or ""))
    gone = missing_members(tree)
    if gone:
        raise FlowError(
            "nobody on the crew is called " + ", ".join(gone) + " — "
            + "; ".join(f"`vibe crew add {n} --preset {n}`" if _crew_preset(n)
                        else f"`vibe crew add {n} --role \"…\"`" for n in gone))
    target = handoff_of(tree)
    if target:
        if target == name:
            raise FlowError("a flow cannot hand its work to itself")

        def steps_of(n):
            if n == name:
                return tree
            other = load(n)
            return other["tree"] if other else None
        chain = _chain_back_to(name, steps_of)
        if len(chain) != len(set(chain)):
            raise FlowError("the hand-offs go round in a circle: " + " → ".join(chain))
        if load(target) is None:
            raise FlowError(f"there is no flow called {target} to hand to")
        if len(chain) > MAX_HANDOFFS:
            raise FlowError(f"a chain of hand-offs is at most {MAX_HANDOFFS} flows: "
                            + " → ".join(chain))
    data = {"steps": render(tree)}
    if f.get("description"):
        data["description"] = " ".join(str(f["description"]).split())[:300]
    if f.get("budget") not in (None, ""):
        try:
            b = float(str(f["budget"]).lstrip("$"))
        except ValueError:
            raise FlowError(f"a budget is dollars, e.g. 1.50: {f['budget']!r}") from None
        if b <= 0:
            raise FlowError("a flow's budget is more than zero dollars")
        data["budget"] = b
    if f.get("wait") not in (None, ""):
        try:
            w = int(f["wait"])
        except (TypeError, ValueError):
            raise FlowError(f"wait is whole minutes: {f['wait']!r}") from None
        if not 1 <= w <= WAIT_MAX:
            raise FlowError(f"wait is 1 to {WAIT_MAX} minutes")
        if w != WAIT_DEFAULT:
            data["wait"] = w
    d = flows_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{name}.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(_path(name))
    return load(name)


def _crew_preset(name: str) -> bool:
    from vibe import crew
    return name in crew.PRESETS


def remove(name: str) -> bool:
    check_name(name)
    try:
        _path(name).unlink()
    except FileNotFoundError:
        return False
    return True


def handed_by(name: str) -> list[str]:
    """The flows that hand their work to `name`."""
    return [f["name"] for f in all_flows() if handoff_of(f["tree"]) == name]


# ── which branch is next, for turns(…) ──────────────────────────────────────

def _next_turn(flow: str, path: str, n: int) -> int:
    import fcntl
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(st, dict):
                st = {}
        except (OSError, ValueError):
            st = {}
        mine = st.setdefault(flow, {})
        i = int(mine.get(path, 0)) % n
        mine[path] = (i + 1) % n
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(json.dumps(st, indent=1) + "\n", encoding="utf-8")
        tmp.replace(p)
    return i


def _peek_turn(flow: str, path: str, n: int) -> int:
    try:
        st = json.loads(state_path().read_text(encoding="utf-8"))
        return int(st.get(flow, {}).get(path, 0)) % n
    except (OSError, ValueError, AttributeError, TypeError):
        return 0


# ── a run ───────────────────────────────────────────────────────────────────

def lane_for(lanes: list, text: str) -> int:
    """The first lane whose words are in `text`; else the else lane."""
    low = " " + text.lower() + " "
    for i, ln in enumerate(lanes):
        if ln.get("lane") == "else":
            return i
        words = ln.get("words") or LANE_WORDS.get(ln["lane"], (ln["lane"],))
        for w in words:
            if re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", low):
                return i
    return len(lanes) - 1


def numbered(text: str) -> list[str]:
    """The items of a numbered list in `text` ("1. …", "2) …"), each with the
    lines under it; [] when there is no list of two or more."""
    items: list[list[str]] = []
    for line in text.splitlines():
        m = re.match(r"^\s*(?:\*\*)?(\d{1,2})[.)](?:\*\*)?\s+(.*\S)", line)
        if m:
            items.append([m.group(2)])
        elif items and line.strip():
            items[-1].append(line.strip())
    return ["\n".join(i) for i in items] if len(items) >= 2 else []


def approved(text: str) -> bool:
    for line in text.splitlines():
        if re.sub(r"[^A-Za-z]", "", line).upper() == APPROVED:
            return True
    return False


def label(tree: dict) -> str:
    """Who a stage's answer is from, for the next step's brief."""
    k = tree["kind"]
    if k == "step":
        return tree["who"]
    if k == "seq":
        real = [s for s in tree["stages"] if s["kind"] != "handoff"]
        return label(real[-1]) if real else "?"
    if k in SPLITS:
        names = [label(b) for b in tree["branches"]]
        return names[0] if len(set(names)) == 1 else " and ".join(dict.fromkeys(names))
    if k == "loop":
        body = tree["body"]["stages"]
        return label(body[0] if len(body) == 1 else {"kind": "seq", "stages": body[:-1]})
    if k == "route":
        return "the lane it took"
    return "?"


@dataclass
class Out:
    text: str
    status: str = "done"        # done | stopped | failed
    why: str = ""
    by: str = ""
    partial: bool = False


class Conductor:
    """What crew.run_member needs of a parent, for one flow run: the run's
    job and limit, the person's gate — one question at a time — and child job
    ids that are safe to hand out from several threads."""

    member = None

    def __init__(self, model, job: str, cap, mode: str):
        self.backend = model.backend
        self._llm = getattr(model, "_llm", None)
        self.model_id = model.model_id
        self.active_mode = mode
        self.job = job
        self.job_cap = cap
        self.extra_confirm = set(getattr(model, "extra_confirm", ()) or ())
        self.declined_by = model.declined_by
        self.allowed = getattr(model, "allowed", ()) or ()
        ask = model.confirm_tool
        self._one = threading.Lock()
        if ask is None:
            self.confirm_tool = None
        else:
            def confirm(name, args):
                with self._one:
                    return ask(name, args)
            self.confirm_tool = confirm
        self._n = 0
        self._lock = threading.Lock()

    def next_child_job(self) -> str:
        with self._lock:
            self._n += 1
            return f"{self.job}.{self._n}"


@dataclass
class _Ctx:
    flow: str
    task: str
    conductor: Conductor
    wait: int
    turn_job: str = ""
    turn_cap: float | None = None
    declined: list = field(default_factory=list)
    stop: threading.Event = field(default_factory=threading.Event)
    watch: object = None


def _w(ctx: _Ctx, ev: str, **kw) -> None:
    """Tell the watcher, if there is one. Never raises into the run."""
    if ctx.watch is None:
        return
    try:
        ctx.watch({"ev": ev, "run": ctx.conductor.job, "flow": ctx.flow, **kw})
    except Exception:                               # noqa: BLE001
        pass


def _start(name: str, args: dict) -> str:
    return f"\x00TOOL_START\x00{name}\x00{json.dumps(args, ensure_ascii=False)}\x00"


def _end(text: str) -> str:
    return f"\x00TOOL_END\x00{text}\x00"


def _brief(ctx: _Ctx, inp: str, frm: str, how: str, note: str = "") -> str:
    """What a step is asked. `how`: job (it is the job itself), handed (a step
    before handed it `inp`), part (its share of the job), revise (its last
    version and the review of it)."""
    if how == "job":
        body = ctx.task
    elif how == "part":
        body = (f"{ctx.task}\n\n— your part of this job —\n{inp}\n— end of your part —\n\n"
                f"Do only your part, and answer with your result.")
    elif how == "revise":
        body = (f"{ctx.task}\n\n{inp}\n\nRevise your version with this in mind, and "
                f"answer with the whole new version.")
    else:
        body = (f"{ctx.task}\n\n— {frm} handed you this —\n{inp}\n— end of what "
                f"{frm} handed you —\n\nDo your part of this job with it, and answer "
                f"with your result.")
    return body + note


def _over(ctx: _Ctx) -> str:
    """Why the workflow stops before its next step: E-STOP, or a spending
    limit; "" to go on."""
    from vibe import halt, spend
    why = halt.why()
    if why:
        return why
    why = spend.over(ctx.conductor.job, ctx.conductor.job_cap)
    if not why and ctx.turn_job:
        why = spend.over(ctx.turn_job, ctx.turn_cap)
    return why


def _step(st: dict, inp: str, frm: str, how: str, ctx: _Ctx, note: str = "",
          path: str = ""):
    from vibe import crew, jobs
    who = st["who"]
    if ctx.stop.is_set():
        _w(ctx, "step", at=path, who=who, state="stopped")
        return Out("", "stopped", "left out: the branch ran past its wait", who)
    why = _over(ctx)
    if why:
        jobs.event(ctx.conductor.job, "stopped", f"before {who}: {why}")
        _w(ctx, "step", at=path, who=who, state="stopped", why=why)
        return Out("", "stopped", f"stopped before {who}: {why}", who)
    if who == ASSISTANT:
        m = {"name": ASSISTANT, "role": "the desktop assistant, doing one step of the "
                                       f"workflow {ctx.flow}"}
    else:
        m = crew.load(who)
        if m is None:
            _w(ctx, "step", at=path, who=who, state="failed")
            return Out("", "failed", f"nobody on the crew is called {who} any more", who)
    task = _brief(ctx, inp, frm, how, note)
    jobs.event(ctx.conductor.job, "step", who)
    yield _start(f"{ctx.flow} › {who}", {"step": who})
    _w(ctx, "step", at=path, who=who, state="working")
    r = yield from crew.run_member(ctx.conductor, m, task)
    if r["declined"]:
        ctx.declined.extend(f"{who}: {d}" for d in r["declined"])
    if r["status"] == "done":
        _w(ctx, "step", at=path, who=who, state="done", chars=len(r["text"]))
        yield _end(f"{who} handed on {len(r['text']):,} characters")
        return Out(r["text"], by=who)
    _w(ctx, "step", at=path, who=who,
       state="stopped" if r["status"] == "stopped" else "failed")
    yield _end(f"Error: {who} {r['status']}: {r['error']}")
    return Out(r["text"], r["status"], f"{who} {r['status']}: {r['error']}", who)


def _seq(tree: dict, inp: str, frm: str, how: str, ctx: _Ctx, path: str):
    cur, by, h = inp, frm, how
    done_any = partial = False
    for i, st in enumerate(tree["stages"]):
        if st["kind"] == "handoff":
            continue
        out = yield from _stage(st, cur, by, h, ctx, f"{path}.{i}")
        partial = partial or out.partial
        if out.status != "done":
            # What was FINISHED is what comes back: the step before's answer,
            # or — when the first step stopped — whatever it had.
            text = cur if done_any else out.text
            return Out(text, out.status, out.why, by if done_any else out.by, partial)
        cur, by, h = out.text, out.by or label(st), "handed"
        done_any = True
    return Out(cur, by=by, partial=partial)


def _stage(st: dict, inp: str, frm: str, how: str, ctx: _Ctx, path: str):
    from vibe import jobs
    k = st["kind"]
    if k == "step":
        return (yield from _step(st, inp, frm, how, ctx, path=path))
    if k == "seq":
        return (yield from _seq(st, inp, frm, how, ctx, path))
    if k == "route":
        i = lane_for(st["lanes"], inp)
        ln = st["lanes"][i]
        key = ln.get("lane") or ", ".join(ln["words"])
        jobs.event(ctx.conductor.job, "route", f"{key} → {render(ln['then'])}")
        _w(ctx, "lane", at=path, lane=i, to=f"{path}.{i}")
        return (yield from _seq(ln["then"], inp, frm, how, ctx, f"{path}.{i}"))
    if k == "loop":
        return (yield from _loop(st, inp, frm, how, ctx, path))
    if k in SPLITS:
        return (yield from _split(st, inp, frm, how, ctx, path))
    return Out("", "failed", f"unknown stage {k}")


def _loop(st: dict, inp: str, frm: str, how: str, ctx: _Ctx, path: str):
    from vibe import jobs
    body = st["body"]["stages"]
    passes = st["passes"]
    if len(body) == 1:
        cur, by, h = inp, frm, how
        for p in range(passes):
            _w(ctx, "pass", at=path, n=p + 1, of=passes)
            out = yield from _stage(body[0], cur, by, h, ctx, f"{path}.0")
            if out.status != "done":
                return out if p == 0 else Out(cur, out.status, out.why, by)
            if p + 1 < passes:
                cur = f"— your last version —\n{out.text}\n— end —"
                h, by = "revise", out.by
            else:
                cur, by = out.text, out.by
        return Out(cur, by=by)
    draft_seq = {"kind": "seq", "stages": body[:-1]}
    critic = body[-1]
    note = (f"\n\nYou are reviewing this. If it needs no more changes, say "
            f"{APPROVED} on a line of its own; otherwise say what to change.")
    cur, by, h = inp, frm, how
    draft = None
    for p in range(passes):
        _w(ctx, "pass", at=path, n=p + 1, of=passes)
        d = yield from _seq(draft_seq, cur, by, h, ctx, path)
        if d.status != "done":
            if draft is None:
                return d
            return Out(draft.text, d.status, d.why, draft.by)
        draft = d
        r = yield from _step(critic, d.text, d.by, "handed", ctx, note,
                             path=f"{path}.{len(body) - 1}")
        if r.status != "done":
            return Out(d.text, r.status, r.why, d.by)
        if approved(r.text):
            jobs.event(ctx.conductor.job, "loop", f"approved on pass {p + 1}")
            _w(ctx, "approved", at=path, n=p + 1)
            return Out(d.text, by=d.by)
        if p + 1 < passes:
            cur = (f"— your last version —\n{d.text}\n— {critic['who']} said —\n"
                   f"{r.text}\n— end —")
            h, by = "revise", critic["who"]
    jobs.event(ctx.conductor.job, "loop", f"not approved after {passes} passes")
    return Out(draft.text, by=draft.by)


def _remote_only(trees: list, backend: str) -> bool:
    """True when every member in `trees` works on a cloud backend — a member
    with no provider of its own, and the assistant, work on `backend`."""
    from vibe import crew, providers
    for t in trees:
        for who in members_of(t):
            m = None if who == ASSISTANT else crew.load(who)
            b = providers.resolve(m["provider"]) if m and m.get("provider") else backend
            if not b or not providers.is_remote(b):
                return False
    return True


def _drive(gen, q: queue.Queue, ctx: _Ctx, stop: threading.Event, i: int):
    """Run one branch on a thread. Records go to `q` a whole step at a time,
    so steps running at once do not interleave inside one another."""
    held, depth = [], 0
    try:
        while True:
            if stop.is_set():
                gen.close()
                q.put(("done", i, Out("", "stopped", "left out: still working at the wait")))
                return
            piece = next(gen)
            held.append(piece)
            if piece.startswith("\x00TOOL_START\x00"):
                depth += 1
            elif piece.startswith("\x00TOOL_END\x00"):
                depth -= 1
            if depth <= 0:
                q.put(("pieces", i, held))
                held, depth = [], 0
    except StopIteration as s:
        if held:
            q.put(("pieces", i, held))
        q.put(("done", i, s.value))
    except BaseException as e:                  # noqa: BLE001
        q.put(("done", i, Out("", "failed", f"{type(e).__name__}: {e}")))


def _split(st: dict, inp: str, frm: str, how: str, ctx: _Ctx, path: str):
    from vibe import jobs
    k = st["kind"]
    branches = st["branches"]
    n = len(branches)
    if k == "turns":
        i = _next_turn(ctx.flow, path, n)
        jobs.event(ctx.conductor.job, "turns", f"branch {i + 1} of {n}: {render(branches[i])}")
        _w(ctx, "turn", at=path, branch=i, to=f"{path}.{i}")
        return (yield from _seq(branches[i], inp, frm, how, ctx, f"{path}.{i}"))

    if k == "each":
        inputs = [(inp, frm, how)] * n
        heads = [render(b) for b in branches]
    else:
        parts = numbered(inp) if how != "job" else []
        if len(parts) < 2:
            _w(ctx, "plan", at=path, state="working")
            plan = yield from _plan(inp, n, ctx)
            _w(ctx, "plan", at=path, state="done" if plan.status == "done" else "failed")
            if plan.status != "done":
                return plan
            parts = numbered(plan.text)
        if len(parts) < 2:
            parts = [inp]
        jobs.event(ctx.conductor.job, "parts", f"{len(parts)} parts to {n} branches")
        _w(ctx, "parts", at=path, n=len(parts), branches=min(n, len(parts)))
        groups: list[list[tuple[int, str]]] = [[] for _ in branches]
        for j, part in enumerate(parts):
            groups[j % n].append((j + 1, part))
        inputs, heads, keep = [], [], []
        for b, g in zip(branches, groups):
            if not g:
                continue
            keep.append(b)
            inputs.append(("\n\n".join(f"{j}. {t}" for j, t in g), frm, "part"))
            heads.append(("part " if len(g) == 1 else "parts ")
                         + ", ".join(str(j) for j, _ in g) + f" — {render(b)}")
        branches = keep

    results: list[Out | None] = [None] * len(branches)
    if len(branches) > 1 and _remote_only(branches, ctx.conductor.backend):
        q: queue.Queue = queue.Queue()
        stop = threading.Event()
        threads = []
        for i, b in enumerate(branches):
            gen = _seq(b, *inputs[i], ctx, f"{path}.{i}")
            t = threading.Thread(target=_drive, args=(gen, q, ctx, stop, i),
                                 daemon=True, name=f"flow-{ctx.flow}-{i}")
            threads.append(t)
            t.start()
        end = time.monotonic() + ctx.wait * _MINUTE
        left = set(range(len(branches)))
        try:
            while left:
                try:
                    kind, i, val = q.get(timeout=max(0.05, end - time.monotonic()))
                except queue.Empty:
                    if time.monotonic() >= end:
                        break
                    continue
                if kind == "pieces":
                    yield from val
                else:
                    results[i] = val
                    left.discard(i)
        finally:
            if left:
                stop.set()
        for i in left:
            _w(ctx, "left", at=f"{path}.{i}")
            results[i] = Out("", "stopped", f"left out: still working after {ctx.wait} min")
            jobs.event(ctx.conductor.job, "partial",
                       f"{heads[i]} was still working after {ctx.wait} min")
    else:
        for i, b in enumerate(branches):
            results[i] = yield from _seq(b, *inputs[i], ctx, f"{path}.{i}")

    sections, partial, stopped = [], False, None
    for head, r in zip(heads, results):
        partial = partial or r.partial
        if r.status == "done" and r.text:
            sections.append(f"## {head}\n{r.text}")
        else:
            partial = True
            sections.append(f"## {head}\n({r.why or 'no answer'})")
            # A branch stopped by the money stops the run: the next step
            # would be refused for the same reason.
            if "spending limit" in (r.why or "") and stopped is None:
                stopped = r
    joined = "\n\n".join(sections)
    if all(r.status != "done" for r in results):
        first = results[0]
        return Out(joined, first.status, first.why, label(st))
    if stopped is not None:
        return Out(joined, "stopped", stopped.why, label(st), True)
    return Out(joined, by=label(st), partial=partial)


def _plan(inp: str, n: int, ctx: _Ctx):
    """The job written as numbered parts, by the assistant with no tools."""
    from vibe import crew, jobs, modes
    why = _over(ctx)
    if why:
        return Out("", "stopped", f"stopped before splitting the job: {why}")
    m = {"name": "planner", "role": "splits a job into parts that can be done "
                                    "separately", "mode": modes.ASK}
    task = (f"Split this job into {n} parts that can be done separately, as a "
            f"numbered list: one part to an item, each complete in itself. Write "
            f"only the list.\n\n{inp}")
    jobs.event(ctx.conductor.job, "step", "planner")
    yield _start(f"{ctx.flow} › planner", {"parts": n})
    r = yield from crew.run_member(ctx.conductor, m, task, mode=modes.ASK)
    if r["status"] != "done":
        yield _end(f"Error: the planner {r['status']}: {r['error']}")
        return Out("", r["status"], f"the planner {r['status']}: {r['error']}")
    yield _end(f"planner wrote {len(numbered(r['text']))} parts")
    return Out(r["text"], by="planner")


def conduct(model, name: str, task: str, *, mode: str, job: str = "",
            create: bool = True, budget: float | None = None, turn_job: str = "",
            turn_cap: float | None = None, origin: str = "", chain: tuple = ()):
    """Run a flow. A generator: it yields the steps' records and RETURNS an
    Out. `model` lends the run its backend and the person's gate; `job`, when
    given, is the run's id (`create=False`: already in jobs.db)."""
    from vibe import jobs, modes, spend
    f = load(name)
    if f is None:
        avail = ", ".join(x["name"] for x in all_flows()) or "none"
        return Out("", "failed", f"there is no flow called {name!r} — flows: {avail}")
    gone = missing_members(f["tree"])
    if gone:
        return Out("", "failed", f"{name} needs " + ", ".join(gone)
                   + " on the crew, and nobody there is called that")
    if mode not in (modes.AGENT, modes.PLAN):
        mode = modes.AGENT
    job = job or spend.new_job()
    if create:
        jobs.create(job, task, provider=model.backend, model=model.model_id,
                    mode=mode, parent=turn_job, origin=origin, flow=name)
    cap = budget if budget is not None else f["budget"]
    ctx = _Ctx(flow=name, task=task, conductor=Conductor(model, job, cap, mode),
               wait=f["wait"], turn_job=turn_job, turn_cap=turn_cap,
               watch=getattr(model, "flow_watch", None))
    if ctx.watch is not None:
        from vibe import flow_view
        try:
            lay = flow_view.layout(f["tree"])
        except Exception:                       # noqa: BLE001
            lay = None
        _w(ctx, "start", line=f["steps"], layout=lay, chain=list(chain))
    out = Out("", "failed", "it did not start")
    try:
        why = _over(ctx)
        if why:
            out = Out("", "stopped", why)
        else:
            out = yield from _seq(f["tree"], task, "", "job", ctx, "0")
    except GeneratorExit:
        ctx.stop.set()
        jobs.finish(job, "stopped", error="the turn was stopped")
        _w(ctx, "end", status="stopped", why="the turn was stopped")
        raise
    except Exception as e:                      # noqa: BLE001
        out = Out("", "failed", f"{type(e).__name__}: {e}")
    if out.partial:
        jobs.event(job, "partial", "a branch was left out")
    jobs.finish(job, out.status, result=out.text, error=out.why)
    _w(ctx, "end", status=out.status, why=out.why, partial=out.partial,
       handoff=handoff_of(f["tree"]) if out.status == "done" else "")
    out.by = out.by or name
    if ctx.declined:
        out.why = (out.why + "; " if out.why else "") + \
            f"{len(ctx.declined)} action(s) declined: " + ", ".join(ctx.declined)

    target = handoff_of(f["tree"])
    if target and out.status == "done":
        here = chain + (name,)
        nxt_flow = load(target)
        if nxt_flow is None or missing_members(nxt_flow["tree"]):
            why = ("there is no such flow any more" if nxt_flow is None
                   else "it needs " + ", ".join(missing_members(nxt_flow["tree"]))
                   + " on the crew")
            jobs.event(job, "handoff", f"not handed to {target}: {why}")
            out.why = (out.why + "; " if out.why else "") + f"not handed to {target}: {why}"
        elif target in here:
            jobs.event(job, "handoff", f"not handed to {target}: it is already in this chain")
        elif len(here) >= MAX_HANDOFFS:
            jobs.event(job, "handoff", f"not handed to {target}: a chain is at most "
                                       f"{MAX_HANDOFFS} flows")
        else:
            jobs.event(job, "handoff", target)
            nxt = spend.new_job()
            jobs.create(nxt, out.text, provider=model.backend, model=model.model_id,
                        mode=mode, parent=job, origin="handoff", flow=target)
            return (yield from conduct(model, target, out.text, mode=mode, job=nxt,
                                       create=False, turn_job=turn_job,
                                       turn_cap=turn_cap, chain=here))
    return out


# ── what the assistant is offered ───────────────────────────────────────────

_LISTED_MAX = 20


def schema(flows: list) -> dict | None:
    """The run_flow tool, listing the flows — or None with none."""
    if not flows:
        return None
    listed = flows[:_LISTED_MAX]
    lines = []
    for f in listed:
        d = f["description"] or f["steps"]
        lines.append(f"- {f['name']}: {d}"[:300])
    return {"type": "function", "function": {
        "name": "run_flow",
        "description": (
            "Carry a task through one of the person's workflows: members of the "
            "crew working on it in turn. Use it when the person names a workflow, "
            "or the task is what one is for. Workflows:\n" + "\n".join(lines)),
        "parameters": {
            "type": "object",
            "properties": {
                "flow": {"type": "string", "enum": [f["name"] for f in listed]},
                "task": {"type": "string",
                         "description": "the whole task, written out: the workflow "
                                        "sees nothing of this conversation"}},
            "required": ["flow", "task"]}}}


def tool(parent, args: dict):
    """run_flow, from a turn. A generator, like crew.dispatch: it yields the
    steps' records and RETURNS what the assistant reads."""
    from vibe import modes
    if getattr(parent, "member", None):
        return "Error: a crew member cannot run a workflow — do the task yourself."
    name = str(args.get("flow") or args.get("name") or "").strip().lower()
    task = str(args.get("task") or "").strip()
    if not task:
        return "Error: run_flow needs the task, written out."
    if parent.active_mode not in (modes.AGENT, modes.PLAN):
        return "Error: a workflow runs in Agent or Plan mode."
    out = yield from conduct(parent, name, task, mode=parent.active_mode,
                             job=parent.next_child_job(), turn_job=parent.job,
                             turn_cap=parent.job_cap)
    return result_text(name, out)


def result_text(name: str, out: Out) -> str:
    end = f"\n[end of the {name} workflow's answer]"
    if out.status == "failed" and not out.text:
        return f"Error: the {name} workflow failed: {out.why}"
    head = (f"The {name} workflow answered" if out.status == "done"
            else f"The {name} workflow {out.status} — {out.why}. What it had finished")
    note = ""
    if out.status == "done" and out.why:
        note = f"\n[{out.why}]"
    if out.partial and out.status == "done":
        note += "\n[partial: a branch did not finish in time]"
    return f"{head}:\n{out.text or '(nothing)'}" + note + end


def direct(model, name: str, task: str):
    """`/flow run NAME <task>` in the window or the REPL: the flow as the
    turn, with no model choosing it. Yields records, then the answer."""
    from vibe import modes, spend
    mode = model.mode if model.mode in (modes.AGENT, modes.PLAN) else modes.AGENT
    model.job = spend.new_job()
    out = yield from conduct(model, name, task, mode=mode, job=model.job,
                             origin="window")
    if out.status == "failed" and not out.text:
        yield f"The {name} workflow failed: {out.why}"
        return
    # The conversation carries the run, so "make it shorter" next turn has
    # something to be about.
    model._messages.append({"role": "user", "content":
                            f"(The {name} workflow was run on this:)\n{task}"})
    model._messages.append({"role": "assistant", "content": out.text or "(nothing)"})
    yield out.text or "(nothing)"
    tail = []
    if out.status != "done":
        tail.append(f"{out.status}: {out.why}")
    elif out.why:
        tail.append(out.why)
    if out.partial:
        tail.append("partial: a branch did not finish in time")
    if tail:
        yield "\n\n[" + "; ".join(tail) + "]"


# ── what would happen, without running anything ────────────────────────────

def preview(f: dict, task: str) -> list[str]:
    """The steps a run on `task` would take, as far as can be known before
    any member has answered: routes on the task itself are decided here,
    later ones by what the step before hands on."""
    lines: list[str] = []

    def walk(t, depth, known, path):
        pad = "  " * depth
        k = t["kind"]
        if k == "seq":
            for i, st in enumerate(t["stages"]):
                walk(st, depth, known if i == 0 else None, f"{path}.{i}")
        elif k == "step":
            lines.append(f"{pad}{t['who']}")
        elif k == "handoff":
            lines.append(f"{pad}→ hand the result to the {t['flow']} flow")
        elif k == "route":
            if known is not None:
                i = lane_for(t["lanes"], known)
                ln = t["lanes"][i]
                key = ln.get("lane") or ", ".join(ln["words"])
                lines.append(f"{pad}route: the {key} lane")
                walk(ln["then"], depth + 1, known, f"{path}.{i}")
            else:
                lines.append(f"{pad}route: decided by what the step before hands on")
                for i, ln in enumerate(t["lanes"]):
                    key = ln.get("lane") or ", ".join(ln["words"])
                    lines.append(f"{pad}  {key}: {render(ln['then'])}")
        elif k == "turns":
            i = _peek_turn(f["name"], path, len(t["branches"]))
            lines.append(f"{pad}turns: branch {i + 1} of {len(t['branches'])} is next")
            walk(t["branches"][i], depth + 1, known, f"{path}.{i}")
        elif k in ("each", "parts"):
            lines.append(f"{pad}{'at once, each on the same work' if k == 'each' else 'the work in numbered parts, a part to each'}:")
            for i, b in enumerate(t["branches"]):
                walk(b, depth + 1, known, f"{path}.{i}")
            lines.append(f"{pad}then together")
        elif k == "loop":
            lines.append(f"{pad}up to {t['passes']} passes of:")
            walk(t["body"], depth + 1, known, path)
    walk(f["tree"], 0, task, "0")
    return lines
