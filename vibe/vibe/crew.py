"""crew.py — named specialists the assistant can hand work to.

A crew member is a name, a one-line ROLE (what the assistant reads when it
decides who should do something), a brief of its own, and optionally its own
provider, model, mode, tool list and spending budget. One JSON file each:

    ~/.config/synui/ai/crew/<name>.json

The assistant reaches the crew through one tool, `dispatch(agent, task)`. The
member runs the task in a model of its own — its own backend, its own brief,
the same tool loop — and its answer comes back to the assistant as the tool's
result. `vibe run --agent NAME` and a routine with an `agent` give a task to a
member directly.

⛔ THE GATE IS THE SAME PERSON'S. A member's tools pass through exactly the
confirm gate the assistant's would: the window's dialog, the terminal's y/n,
or — in an unattended run — a recorded no. The question names the member
("crew": "<name>"), so a yes is given knowing who asked. A member cannot
approve anything the assistant could not.

⛔ A MEMBER CANNOT BE MORE THAN ITS DISPATCHER. The member runs in the LOWER
of its own mode and the turn's: a coder dispatched from a PLAN turn plans, it
does not write. And a member has no `dispatch` of its own — one level, so a
crew cannot hand work around in a circle on somebody's money.

⛔ ITS MONEY IS THE TURN'S MONEY. A dispatch is its own job, `<parent>.<n>`,
and spend.job_total() of the parent counts every child — so the per-job limit
that bounds a turn or a routine also bounds everything its crew spends. A
member's own `budget` is a second, smaller limit on its share.

⛔ A GAME: a member on the LOCAL model is refused while a game runs, for the
reason runner.py skips a local routine — synapd.socket would load the model
back into the game's VRAM. A cloud member still runs. Game mode is untouched.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import re
import os
from pathlib import Path

NAME_RE_TEXT = "1-40 of a-z 0-9 _ - (starting with a letter or digit)"
FIELDS = ("role", "instructions", "provider", "model", "mode", "tools", "budget")

# How far a mode lets a model reach. A member runs in the lower of its own and
# the turn's.
_RANK = {"ask": 0, "plan": 1, "agent": 2}

# The longest role the dispatch tool's description carries per member, and the
# most members it lists. ⚠ A LOCAL 7B READS THIS ON EVERY TURN — the schema
# rides in the prompt there — so it stays short.
_ROLE_MAX = 120
_LISTED_MAX = 12

# Starting points for `vibe crew add NAME --preset P`. Every field can be
# overridden on the same command line, and the file it writes is the member —
# nothing reads the preset again.
PRESETS = {
    "researcher": {
        "role": "looks things up on this machine — files, folders, settings, "
                "logs — and reports what it found, with the paths",
        "mode": "plan",
        "tools": ["read_file", "glob", "grep", "list_dir", "system_info"],
        "instructions": (
            "You find things out and report them. Look before you answer: "
            "read the files, list the folders, check the settings. Report what "
            "you found with the exact paths and lines, say plainly what you "
            "could not find, and change nothing."),
    },
    "coder": {
        "role": "writes, fixes and tests code",
        "mode": "agent",
        "tools": ["read_file", "write_file", "edit_file", "bash", "glob",
                  "grep", "list_dir"],
        "instructions": (
            "You write and fix code. Read the code before you change it, make "
            "the change, run the tests when there are any, and report what you "
            "changed, file by file, and whether the tests pass."),
    },
    "reviewer": {
        "role": "reads code or a document and reports its problems, the most "
                "serious first",
        "mode": "plan",
        "tools": ["read_file", "glob", "grep", "list_dir"],
        "instructions": (
            "You review. Read what you are pointed at and report the problems "
            "you find, the most serious first, each with where it is and why "
            "it is wrong. If you find none, say so. You change nothing."),
    },
    "writer": {
        "role": "drafts and edits writing — emails, notes, docs, posts",
        "mode": "ask",
        "instructions": (
            "You write. Draft what you are asked for in plain words, ready to "
            "use; asked to edit, return the edited text. No preamble."),
    },
}


class CrewError(ValueError):
    pass


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def crew_dir() -> Path:
    return _config_home() / "synui" / "ai" / "crew"


def _path(name: str) -> Path:
    return crew_dir() / f"{name}.json"


def check_name(name: str) -> str:
    from vibe.routines import NAME_RE
    if not NAME_RE.match(name or ""):
        raise CrewError(f"a crew member's name is {NAME_RE_TEXT}: {name!r}")
    return name


def tool_names() -> set:
    """Every tool a member may be given. `dispatch` is not one of them;
    `use_skill`, `mcp` and `mcp:<server>` are (see tools_for)."""
    from vibe.tools import TOOL_MAP
    from vibe import mcp_host
    return (set(TOOL_MAP) | {"use_skill", "mcp"}
            | {f"mcp:{n}" for n in mcp_host.servers()})


def load(name: str) -> dict | None:
    """The member, with its name, or None if there is no such member or its
    file does not read."""
    try:
        check_name(name)
    except CrewError:
        return None
    try:
        data = json.loads(_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not str(data.get("role") or "").strip():
        return None
    data["name"] = name
    return data


def members() -> list:
    """Every member whose file reads, by name. A broken file is left out —
    `vibe crew` lists it as broken; the assistant is never offered it."""
    d = crew_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        m = load(p.stem)
        if m:
            out.append(m)
    return out


def broken() -> list:
    d = crew_dir()
    if not d.is_dir():
        return []
    return [p.stem for p in sorted(d.glob("*.json")) if load(p.stem) is None]


def save(m: dict) -> dict:
    """Check a member and write it. Returns what was written."""
    from vibe import modes, providers
    name = check_name(m.get("name", ""))
    role = " ".join(str(m.get("role") or "").split())
    if not role:
        raise CrewError("a crew member needs a role — one line saying what it "
                        "does, which is what the assistant reads to choose it")
    data = {"role": role}
    instr = str(m.get("instructions") or "").strip()
    if instr:
        data["instructions"] = instr
    if m.get("provider"):
        p = providers.resolve(m["provider"])
        if not p:
            raise CrewError(f"no such provider: {m['provider']}")
        data["provider"] = p
    if m.get("model"):
        if not providers.model_ok(m["model"]):
            raise CrewError(f"not a model id: {m['model']!r}")
        data["model"] = m["model"]
    mode = m.get("mode") or modes.AGENT
    if mode not in _RANK:
        raise CrewError("a member's mode is agent, plan or ask")
    data["mode"] = mode
    if m.get("tools"):
        tools = m["tools"]
        if isinstance(tools, str):
            tools = [t for t in tools.replace(",", " ").split() if t]
        unknown = sorted(set(tools) - tool_names())
        if unknown:
            raise CrewError(f"no such tool: {', '.join(unknown)} — "
                            f"`vibe crew tools` lists them")
        data["tools"] = sorted(set(tools))
    if m.get("budget") is not None:
        try:
            b = float(str(m["budget"]).lstrip("$"))
        except ValueError:
            raise CrewError(f"a budget is dollars, e.g. 0.50: {m['budget']!r}") from None
        if b < 0:
            raise CrewError("a budget is zero or more dollars")
        data["budget"] = b
    d = crew_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{name}.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    tmp.replace(_path(name))
    return {"name": name, **data}


def remove(name: str) -> bool:
    check_name(name)
    try:
        _path(name).unlink()
        return True
    except FileNotFoundError:
        return False


# ── What the models are told ────────────────────────────────────────────────

def ceiling(turn_mode: str, member_mode: str) -> str:
    """The lower of the two — what a member may do from this turn."""
    a = _RANK.get(turn_mode, 0)
    b = _RANK.get(member_mode or "agent", 2)
    return member_mode if b <= a else turn_mode


def schema(crew: list) -> dict | None:
    """The dispatch tool, listing this crew — or None when there is none, so a
    desktop without a crew sends exactly the tools it always did."""
    if not crew:
        return None
    listed = crew[:_LISTED_MAX]
    lines = []
    for m in listed:
        role = m["role"]
        if len(role) > _ROLE_MAX:
            role = role[:_ROLE_MAX - 1] + "…"
        lines.append(f"{m['name']} — {role}")
    return {
        "type": "function",
        "function": {
            "name": "dispatch",
            "description": (
                "Hand a task to a member of your crew and get their answer "
                "back. They see ONLY the task you write — not this "
                "conversation, not what you have read — so write out "
                "everything they need. Use it when the work fits a member's "
                "role; do quick things yourself. The crew: "
                + "; ".join(lines) + "."),
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string",
                              "enum": [m["name"] for m in listed],
                              "description": "Who does it"},
                    "task": {"type": "string",
                             "description": "The whole task, self-contained"},
                },
                "required": ["agent", "task"],
            },
        },
    }


def tools_for(member: dict, mode: str, all_schemas: list,
              extra: list = ()) -> list | None:
    """A member's tools: its mode's, narrowed to its own list if it has one.

    `extra` is the person's own — use_skill and the MCP servers' tools, already
    cut to the mode (VibeModel._added_tools). A member with no list gets them
    all; a list names them as `use_skill`, `mcp` (every server) or
    `mcp:<server>`, so a preset's short list gains no server's tools."""
    from vibe import modes
    base = modes.tools_for(mode, all_schemas)
    if not base:
        return None
    base = list(base) + list(extra or ())
    allow = member.get("tools")
    if not allow:
        return base
    allowed = set(allow)

    def ok(name: str) -> bool:
        if name in allowed:
            return True
        if name.startswith("mcp__"):
            from vibe import mcp_host
            return "mcp" in allowed or f"mcp:{mcp_host.server_of(name)}" in allowed
        return False
    return [s for s in base if ok(s.get("function", {}).get("name", ""))] or None


# What a member whose OWN mode is plan is told on its task, in place of PLAN's
# "write it as numbered steps": a researcher was made read-only to look and
# report, and a plan appended to its findings is a plan nobody asked for — the
# assistant reading it back took it for something still to be done.
_LOOK = ("\n\n## This task\n"
         "You may read files and look around; you may NOT change anything, and "
         "the tools that could are not available to you. Answer with what you "
         "found.")


def turn_prompt(member: dict, mode: str) -> str:
    """The mode's line on a member's task. A member held to PLAN by the turn
    that sent it gets PLAN's own — the assistant is planning, and what the
    member would do IS the answer."""
    from vibe import modes
    if mode == modes.PLAN and (member.get("mode") or modes.AGENT) == modes.PLAN:
        return _LOOK
    return modes.PROMPT.get(mode, "")


def role_section(member: dict) -> str:
    """The system block's last section for a member. ⚠ IN PLACE OF THE
    PERSONA AND chibi's MEMORY OF THE PERSON: a member reports to the
    assistant, not to the person, and a voice or a record of somebody's life
    is noise in a task about a config file."""
    instr = (member.get("instructions") or "").strip()
    return (
        "\n\n## On the crew\n"
        f"On this task you work as {member['name']}, one of this desktop's "
        f"crew: {member['role']}. You are given one task. Do it, then answer "
        "with what you found or did — complete, specific, short. Nobody will "
        "answer a question back, so do not ask one: if something is missing, "
        "say what, and do what you can without it."
        + (f"\n\n{instr}" if instr else "")
    )


# ── A dispatch ──────────────────────────────────────────────────────────────

def _forward_start(member: str, piece: str) -> tuple[str, str, str]:
    """A member's TOOL_START, renamed `<member> › <tool>` for every window
    that draws it. Returns (piece, tool, args)."""
    parts = piece.split("\x00")
    tool = parts[2] if len(parts) > 2 else "?"
    args = parts[3] if len(parts) > 3 else "{}"
    return f"\x00TOOL_START\x00{member} › {tool}\x00{args}\x00", tool, args


def _asker(confirm, member: str, job: str, declined: list):
    """The person's gate, with the member named in what they are asked."""
    from vibe import jobs

    def ask(name: str, args: dict) -> bool:
        try:
            ok = bool(confirm(name, {"crew": member, **args}))
        except Exception:
            ok = False
        detail = json.dumps(args, ensure_ascii=False)
        if len(detail) > 400:
            detail = detail[:400] + "…"
        jobs.event(job, "approved" if ok else "declined", f"{name} {detail}")
        if not ok:
            declined.append(name)
        return ok
    return ask


def dispatch(parent, args: dict):
    """Run one dispatch for `parent` (a VibeModel). A generator: it yields the
    member's tool records, renamed, so the window shows the work as it
    happens, and RETURNS the tool result the assistant reads."""
    if getattr(parent, "member", None):
        return "Error: a crew member cannot dispatch — do the task yourself."
    name = str(args.get("agent") or args.get("name") or "").strip().lower()
    task = str(args.get("task") or "").strip()
    m = load(name)
    if m is None:
        crew = ", ".join(x["name"] for x in members()) or "nobody"
        return f"Error: nobody on the crew is called {name!r}. The crew: {crew}."
    if not task:
        return ("Error: dispatch needs a task — everything the member needs to "
                "know, written out.")
    r = yield from run_member(parent, m, task)
    if r["refused"]:
        return f"Error: {r['error']}"
    text, error, declined = r["text"], r["error"], r["declined"]
    note = ""
    if declined:
        note = (f"\n[{len(declined)} of {name}'s actions were declined: "
                f"{', '.join(sorted(set(declined)))}]")
    # ⚠ THE ANSWER IS CLOSED. On the text-protocol backends the one-line tool
    # reminder rides on the latest turn — here, this result — and Claude Code
    # read it as the end of the member's reply ("the researcher's reply also
    # ended with a line telling me to emit a tool call").
    end = f"\n[end of {name}'s answer]"
    if r["status"] == "failed":
        return f"Error: {name} failed: {error}"
    if r["status"] == "stopped":
        return (f"{name} was stopped: {error}"
                + (f"\nWhat {name} had so far:\n{text}" if text else "") + note + end)
    return f"{name} answered:\n{text or '(nothing)'}" + note + end


# ── A line addressed to a member by name ────────────────────────────────────
#
# ⛔ THE MODEL WAS THE FAILING PART, as it was for the desktop's own verbs
# (intents.py). On the local model "Hand this to the researcher: what files are
# in my Documents folder?" never reached the researcher in three tries: the
# assistant listed the folder itself and the rating credited "assistant". A
# person who names who should do it has already made the choice `dispatch`
# exists for, so the window makes it — the same call, the same gate, the same
# child job, with no model deciding whether to.
#
# ⚠ ONLY A NAME ON THE CREW, AND ONLY IN A HAND-OFF FORM. "ask the writer of
# Dune who …" is not addressed to anybody unless somebody on the crew is called
# writer, and then not by `of`; "the researcher's notes" is not a hand-off.
_LEAD = r"(?:the\s+|my\s+|our\s+)?"
_AFTER = r"(?:\s*[,:—–-]\s*|\s+)(?!of\b)"
_FORMS = (
    r"^@(?P<m>{n})" + _AFTER + r"(?P<task>.+)$",
    r"^(?:hand|give|pass|send)\s+(?:this|it)\s+(?:over\s+)?to\s+" + _LEAD
    + r"(?P<m>{n})" + _AFTER + r"(?P<task>.+)$",
    r"^(?:ask|have|get)\s+" + _LEAD + r"(?P<m>{n})" + _AFTER
    + r"(?:to\s+)?(?P<task>.+)$",
    r"^(?P<m>{n})\s*:\s*(?P<task>.+)$",
)


def addressed(text: str) -> tuple[str, str] | None:
    """(member, task) when the line hands its task to someone on the crew by
    name — "ask the researcher to …", "hand this to the writer: …",
    "@coder …", "reviewer: …" — else None."""
    raw = (text or "").strip()
    # synsh's prefixes: `!` is a command and `?` is a question for the model.
    if not raw or raw[0] in "!?/":
        return None
    names = [m["name"] for m in members()]
    if not names:
        return None
    from vibe import intents
    line = intents.normalise(raw)
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    for form in _FORMS:
        hit = re.match(form.replace("{n}", alt), line, re.I | re.S)
        if hit and hit.group("task").strip():
            return hit.group("m").lower(), hit.group("task").strip()
    return None


def direct(parent, name: str, task: str):
    """A line addressed to `name` (see addressed): the hand-off as the turn,
    with no model choosing it. A generator: the dispatch record, the member's
    own records, then the member's answer as the reply. `parent` is the
    conversation's VibeModel; it does no work of its own, so the rating
    credits the member alone."""
    from vibe import modes, spend
    parent.active_mode = (parent.mode if parent.mode in (modes.AGENT, modes.PLAN)
                          else modes.AGENT)
    parent.job = spend.new_job()
    parent.stop_reason = ""
    parent.worked = False
    parent.ran = []
    args = {"agent": name, "task": task}
    yield f"\x00TOOL_START\x00dispatch\x00{json.dumps(args)}\x00"
    m = load(name)
    if m is None:
        yield f"\x00TOOL_END\x00Error: nobody on the crew is called {name!r}.\x00"
        return
    r = yield from run_member(parent, m, task)
    text, error = r["text"], r["error"]
    if r["refused"] or r["status"] == "failed":
        yield f"\x00TOOL_END\x00Error: {error}\x00"
        return
    head = f"{name} answered" if r["status"] == "done" else f"{name} was stopped: {error}"
    if r["declined"]:
        head += (f" ({len(r['declined'])} of {name}'s actions were declined: "
                 f"{', '.join(sorted(set(r['declined'])))})")
    yield f"\x00TOOL_END\x00{head}\x00"
    # The conversation carries it, so "make it shorter" next turn has
    # something to be about.
    parent._messages.append({"role": "user", "content": f"(Handed to {name}:)\n{task}"})
    parent._messages.append({"role": "assistant", "content": text or "(nothing)"})
    yield text or "(nothing)"


def run_member(parent, m: dict, task: str, *, mode: str = ""):
    """One member's work on one task, as a child job of `parent`'s — a
    VibeModel, or anything with the same attributes (flows.Conductor). A
    generator: it yields the member's tool records, renamed; it RETURNS
    {status, text, error, declined, job, refused}. `refused` means it never
    started (no provider, a game running, llama_cpp it cannot borrow), and
    `error` says why. `mode`, when given, is the turn's mode in place of
    parent.active_mode."""
    from vibe import jobs, providers, runner
    from vibe.llm import VibeModel

    name = m["name"]

    def refused(why):
        return {"status": "failed", "text": "", "error": why, "declined": [],
                "job": "", "refused": True}

    backend = providers.resolve(m["provider"]) if m.get("provider") else parent.backend
    if not backend:
        return refused(f"{name}'s provider {m.get('provider')!r} is not one vibe knows.")
    if not providers.is_remote(backend) and runner.game_running():
        return refused(f"{name} works on the local model, and a game is "
                       f"running — the model is stopped for it, and this would start "
                       f"it again. Do it yourself, or ask again after the game.")
    borrowed = None
    if backend == "llama_cpp":
        if parent.backend != "llama_cpp":
            return refused(f"{name} is set to llama_cpp, which only the main "
                           f"conversation can load. Give {name} a provider with "
                           f"`vibe crew set {name} --provider …`.")
        borrowed = parent._llm

    mode = ceiling(mode or parent.active_mode, m.get("mode") or "agent")
    job = parent.next_child_job()
    model_id = m.get("model") or (parent.model_id if backend == parent.backend
                                  else providers.model(backend))
    jobs.create(job, task, provider=backend, model=model_id, mode=mode,
                agent=name, parent=parent.job)

    declined: list = []
    try:
        child = VibeModel(backend=backend, model=m.get("model", ""),
                          member=m, llm=borrowed)
    except Exception as e:                        # noqa: BLE001
        why = f"{type(e).__name__}: {e}"
        jobs.event(job, "error", why)
        jobs.finish(job, "failed", error=why)
        return {"status": "failed", "text": "", "error": f"{name} could not start: {e}",
                "declined": [], "job": job, "refused": True}
    child.mode = mode
    child.fixed_job = job
    child.job_cap = m.get("budget")
    child.parent_job = parent.job
    child.parent_cap = parent.job_cap
    # The overseer reads the answer, not a person: a short one is a whole
    # answer, never a stall to be retried as a program.
    child.code_retry = False
    child.extra_confirm = set(getattr(parent, "extra_confirm", ()) or ())
    child.declined_by = parent.declined_by
    child.allowed = getattr(parent, "allowed", ()) or ()
    if parent.confirm_tool is not None:
        child.confirm_tool = _asker(parent.confirm_tool, name, job, declined)

    everything, last = [], []
    status, error = "done", ""
    try:
        for piece in child.chat(task):
            if piece.startswith("\x00TOOL_START\x00"):
                fwd, tool, targs = _forward_start(name, piece)
                jobs.event(job, "tool", f"{tool} {targs[:400]}")
                last = []
                yield fwd
                continue
            if piece.startswith("\x00TOOL_END\x00"):
                yield piece
                continue
            if piece.startswith("\x00RETRY\x00"):
                last = []
                continue
            if piece.startswith("\x00"):
                continue
            everything.append(piece)
            last.append(piece)
        if child.stop_reason:
            status, error = "stopped", child.stop_reason
            jobs.event(job, "stopped", error)
    except GeneratorExit:
        # The person stopped the turn while the member worked.
        try:
            jobs.finish(job, "stopped", result="".join(everything).strip(),
                        error="the turn was stopped")
        except Exception:
            pass
        raise
    except Exception as e:                        # noqa: BLE001
        status, error = "failed", f"{type(e).__name__}: {e}"
        jobs.event(job, "error", error)

    text = "".join(last).strip() or "".join(everything).strip()
    jobs.finish(job, status, result=text, error=error)
    return {"status": status, "text": text, "error": error, "declined": declined,
            "job": job, "refused": False}
