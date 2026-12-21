"""
serve.py — vibe as a long-lived process the chat window talks to.

── Why the window is not its own assistant ──────────────────────────────────

The obvious way to build a chat window on quickshell is to let QML hold the
conversation and call the model itself. That would have been a second
assistant: a second system prompt, a second tool loop, a second idea of when to
ask before writing a file — and none of the tools, because they are Python.

So the window owns no conversation. It sends lines and draws what comes back.
The synsh keyword path, the tool loop, the confirmation gate and every backend
work in the window because they are not implemented in the window.

── The protocol ─────────────────────────────────────────────────────────────

Commands arrive one per line on stdin. Every reply line is a TSV record whose
FIRST field is a one-letter tag, and every field after the tag is
percent-encoded — the same rule syn-edit's engine uses, and load-bearing for
the same reason twice over: an answer can contain tabs, and a file the model
quotes can contain bytes that are not valid UTF-8.

  S  key value           one fact about the engine's state
  M  mode                 the mode this turn actually ran in
  V  key value            what the voice can do, and what it heard
  U  text                the line being answered, echoed
  K  text                synsh answered this one; no model was involved
  T  text                a chunk of the assistant's reply
  C  id name args secs words
                         a tool is waiting to be allowed to run: `secs` until
                         the answer is no, `words` what it wants, in a sentence
  C  id "" timeout       nobody answered it in time, so it was declined
  X  name result         a tool ran, and what it said
  G  json                a picture under the answer — a chart the model drew
                         or an image it showed (vibe/pictures.py wire()), in
                         place of that tool's X result
  P  list json            the companion's own records: todos, habits, goals
  A  text                something went wrong, in a sentence
  R  job agents          this turn did real work: the window offers ▲ / ▼ for it
  R  "" text [ask]       what a rating did, in a sentence; `ask` when it asks
                         what the work should have been (the next line answers)
  D  json                the usage calendar (vibe/usage.py calendar()), for
                         ☰ ▸ Usage…: a day a square, the last 20 weeks
  L  json                what the person's feedback taught, as vibe/learn.py
                         says it: {"kind": "learned", receipt} when a rating or
                         a correction was kept, {"kind": "briefed", "rules"}
                         when a turn was told different lessons from the last,
                         {"kind": "list", "on", "lessons"} for the window's
                         list, {"kind": "undone"|"forgot", "id", "text"}
  E  serial              end of turn — the window re-enables its input on this

Commands:

  ask TEXT               answer this (with the pictures attached, if any)
  quest [play|done [ID]|next|later]   the active quest: S quest says it, as
                         {"id","title","goal","task","done_when","looks_done",
                         "suggested","open","done","streak"} or ""; after a
                         played one, S questask {"id","title","ask"} asks
                         whether it is done; S questdone "<line>" says a
                         pressed Done
  estop                  E-STOP: stop every run, start none until resume
  resume                 start work again; S halted says which, as {"since"} or ""
  attach PATH            a picture to send with the next line; S attached says
                         which are waiting, as [{"path","name","w","h"}]
  detach [PATH]          take one off, or every one
  mode auto|ask|agent|plan   how it should behave
  speak on|off           read the answers aloud
  listen                 take one spoken line and answer it
  wake on|off            answer to its name, hands-free
  hush                   stop talking, now
  confirm ID yes|no      allow or refuse the tool waiting under ID
  rate JOB up|down       nailed it or missed, for the turn an R record named
  usage [WEEKS]          send the D record
  lessons                re-emit the L list record
  learn TEXT             keep a rule in the person's own words
  unlearn ID             take back the last change to a lesson
  forget ID              remove a lesson
  learning on|off        learn and use lessons, or neither
  reset                  forget the conversation
  provider NAME          switch backend, for this process
  host NAME [PORT]       which synapd answers — another box, or `local`
  state                  re-emit the S records
  companion              re-emit the P records
  check todo|habit ID    tick a row off in the panel
  quit

⚠ THE TURN RUNS ON ITS OWN THREAD. `confirm` arrives while the model is
waiting for it, so the reader cannot be the thing that is blocked — the first
version of this deadlocked on its own confirmation, which looks exactly like a
model that has stopped answering.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

import itertools
import json
import contextlib
import fcntl
import io
import os
import re
import shlex
import sys
import threading
import time
from pathlib import Path

import vibe.config as cfg
from vibe import intents, keywords, modes, tools, voice as voicemod, wake as wakemod
from vibe import companion_cli, notify, personas
from vibe import channel_cli, crew_cli, hook_cli, provider_cli, providers, routine_cli, spend
from vibe import asking, flow_cli, learn, learn_cli, mcp_cli, skill_cli, slashform, station, usage
from vibe import crew, halt, pictures, quests, xp, xp_cli
from vibe import productivity as P


# ── the wire ────────────────────────────────────────────────────────────────

_SAFE = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    " ._-+:/@,()[]{}!?'\"=<>*#$&;|~^`\\"
)


def enc(v) -> str:
    """Percent-encode a field. Everything a tab, a newline or a % could break."""
    out = []
    for ch in str(v):
        if ch in _SAFE:
            out.append(ch)
        else:
            out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
    return "".join(out) or "%00"


def dec(v: str) -> str:
    # ⛔ `%00` IS enc()'s EMPTY FIELD, NOT A NUL CHARACTER. Decoded as one, an
    # empty field arrives on the far side as "\u0000" — which is not `""`.
    # That is what broke the window's tool records a second time: the engine
    # sends a tool CALL as ("X", name, "…") and its RESULT as ("X", "",
    # result), and the QML tells them apart by asking whether the name is
    # empty. It never was, so every result took the call's branch and rendered
    # as a bare "…" — errors included, again.
    #
    # ⚠ enc AND dec ARE INVERSES OR THEY ARE NOTHING. The sentinel stays — a
    # field that encoded to "" would be at the mercy of anything that trims a
    # line — so the round trip is closed here, and in the QML's dec() to match.
    if v == "%00":
        return ""
    if "%" not in v:
        return v
    out = bytearray()
    i = 0
    while i < len(v):
        if v[i] == "%" and i + 2 < len(v) + 1:
            try:
                out.append(int(v[i + 1:i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        out.extend(v[i].encode("utf-8"))
        i += 1
    return out.decode("utf-8", "replace")



def _hide_mcp_values(rest: str) -> str:
    """`add NAME --header "Authorization: Bearer x" --env KEY=y -- cmd`, with
    the values after `:` and `=` hidden. Words, not a pattern: a value may be
    quoted, and may hold spaces."""
    try:
        words = shlex.split(rest)
    except ValueError:
        return "add " + (rest.split()[1:2] or [""])[0] + " ••••••"
    out, hide = [], False
    for w in words:
        if w == "--":
            out += words[len(out):]
            break
        key, eq, val = w.partition("=") if w.startswith("--") else ("", "", "")
        if hide or (key in ("--header", "--env") and eq):
            v = val if eq and not hide else w
            sep = ":" if (key == "--header" or (hide == "--header")) else "="
            name = v.partition(sep)[0].strip()
            masked = f"{name}{sep} ••••••" if sep == ":" else f"{name}=••••••"
            out.append((f"{key}=" if eq and not hide else "") + masked)
            hide = False
            continue
        out.append(w)
        if w in ("--header", "--env"):
            hide = w
    return " ".join(shlex.quote(w) if (" " in w and "•" not in w) else
                    (f'"{w}"' if " " in w else w) for w in out)


# ── the window's own form of a command (vibe/slashform.py) ──────────────────
#
# What the window prints says `/crew add …`, and a `vibe crew add …` typed here
# runs as `/crew add …` — the reasons are in slashform.py, which the REPL uses
# too. ⚠ The window has no terminal to read an MCP client secret on, so
# `mcp add … --client-secret` stays `vibe …` here, where the REPL runs it.


def _terminal_only(verb: str, words: list[str]) -> bool:
    """True for a command the window will not run: it stays `vibe …`."""
    return slashform.terminal_only(verb, words, secrets_at_prompt=False)


def window_form(out: str, verbs) -> str:
    """CLI output as the window shows it."""
    return slashform.rewrite(out, verbs, _terminal_only)


as_slash = slashform.as_slash


class Wire:
    """Records out, one line each, flushed.

    ⚠ FLUSHED EVERY TIME, and locked. Python buffers a pipe by default, so an
    unflushed stream is a window that shows nothing until the turn ends — which
    is the whole difference between a chat that streams and one that appears to
    have hung."""

    def __init__(self, out=None):
        self._out = out or sys.stdout
        self._lock = threading.Lock()

    def rec(self, tag: str, *fields):
        line = "\t".join([tag] + [enc(f) for f in fields])
        with self._lock:
            self._out.write(line + "\n")
            self._out.flush()


def _brief(v, n: int = 160) -> str:
    """A one-line, bounded version of a tool's arguments or an answer."""
    if isinstance(v, dict):
        # A bash call's command is the part a person recognises.
        v = v.get("command") or v.get("path") or json.dumps(v, ensure_ascii=False)
    t = " ".join(str(v).split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _vibe_alive(pid: int) -> bool:
    """Is `pid` a running vibe? A recycled pid is not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return b"vibe" in f.read()
    except OSError:
        return True


# ── the engine ──────────────────────────────────────────────────────────────

class Server:
    def __init__(self, wire: Wire | None = None):
        self.wire = wire or Wire()
        self.model = None
        # Pictures to send with the next line (attach / detach, or dropped on
        # the window): paths, at most ATTACH_MAX.
        self._attach: list[str] = []
        self._halted_seen = False
        # The quest the next turn plays (quest play), or 0.
        self._quest_next_play = 0
        self._serial = itertools.count(1)
        self._turn: threading.Thread | None = None
        self._pending: dict[str, dict] = {}
        self._ids = itertools.count(1)
        self._stop = threading.Event()
        self.mode = modes.AUTO
        self.speaking = False           # read answers aloud
        self._voice = None
        self._said = ""                 # what has already been spoken this turn
        self._wake = None
        self._facts = {}
        # ⚠ NO WINDOW AND NO STDIN: `vibe wake run`, the hands-free service.
        # Nothing can answer a confirmation, and nobody is reading the wire,
        # so a spoken turn reports itself on the desktop instead.
        self.headless = False
        self._turn_error = ""           # the A record a turn ended on, if any
        self._last_said = ""            # what the last turn said, for its toast
        self._rateable = None           # {job, agents, task, tools}: the last turn here that did work
        # What feedback taught (vibe/learn.py): the last piece of work and the
        # last rating, so the next line can correct one or add words to the
        # other; and the lessons the window was last shown a turn using.
        self.follow = learn.Followup()
        self._briefed_shown = None
        self._turn_corrected = False
        self._turn_text = ""

    # ── state ───────────────────────────────────────────────────────────
    def emit_state(self):
        self.wire.rec("S", "backend", cfg.BACKEND)
        # ⚠ THE NAMES COME FROM providers.py, as the personas come from
        # personas.py — the window's Backend menu draws this record rather than
        # a list of its own, which is the copy that went stale the day a
        # provider was added.
        self.wire.rec("S", "providers", " ".join(providers.NAMES))
        self.wire.rec("S", "model", self.model_label())
        self.wire.rec("S", "cloud", "yes" if providers.is_remote(cfg.BACKEND) else "no")
        self.emit_spend()
        self.emit_linger()
        self.wire.rec("S", "keywords", "yes" if keywords.available() else "no")
        self.wire.rec("S", "mode", self.mode)
        self.wire.rec("S", "persona", personas.current())
        self.wire.rec("S", "personas", " ".join(personas.names()))
        # ⚠ ASKED WITHOUT LOADING THE ENGINES. status() reports what is
        # installed; building piper to answer "is piper there" would cost a
        # second of model loading every time the window opens.
        for k, v in voicemod.shared().status().items():
            self.wire.rec("V", k, v)
        self.wire.rec("V", "reading", "yes" if self.speaking else "no")
        self.wire.rec("V", "wake", "on" if (self._wake and self._wake.running) else "off")
        self.wire.rec("S", "learning", "on" if learn.enabled() else "off")
        self.emit_halted()
        self.emit_quest()
        self.wire.rec("S", "ready", "yes" if self.model else "no")

    # ── the companion, as facts rather than as printed lines ────────────
    #
    # ⛔ THE PANEL NEEDS FIELDS, NOT THE CLI's TEXT. `companion_cli` renders a
    # task as `[ ] !! #3 buy milk due 2026-09-01`, which is exactly right in a
    # terminal and useless to a window that has to draw a checkbox and know
    # which id it belongs to. Sending the rendered line would have given a
    # panel that can show a list and cannot tick anything off it.
    #
    # ⚠ ONE RECORD PER LIST, not one per row: a hundred records to redraw a
    # list is a hundred parses and a hundred model resets in QML.
    def emit_companion(self):
        try:
            todos = [{"id": t["id"], "text": t["content"], "status": t["status"],
                      "prio": t["priority"], "due": t["due_date"] or "",
                      "project": t["project"] or ""}
                     for t in P.todo_all()][:120]
            habits = [{"id": h["id"], "name": h["name"], "icon": h["icon"],
                       "streak": h["streak"], "today": bool(h["done_today"]),
                       "week": "".join("#" if d["done"] else "." for d in h["week"])}
                      for h in P.habit_dashboard()][:60]
            goals = [{"id": g["id"], "title": g["title"],
                      "progress": g["progress"]}
                     for g in P.goal_all()][:60]
            stats = P.todo_stats()
        except Exception as e:                      # noqa: BLE001
            # A companion database that cannot be read is worth one sentence,
            # not a dead window: the chat half does not depend on any of this.
            self.wire.rec("A", f"companion: {e}")
            return
        self.wire.rec("P", "todos", json.dumps(todos))
        self.wire.rec("P", "habits", json.dumps(habits))
        self.wire.rec("P", "goals", json.dumps(goals))
        self.wire.rec("P", "stats", json.dumps(stats))

    def check(self, what: str, ident: str):
        """Tick a row off from the panel.

        ⛔ THROUGH THE SAME FUNCTIONS THE CLI CALLS. A panel writing its own
        UPDATE would be a second idea of what "done" means — the streak
        arithmetic and the goal recalculation a completion triggers live in
        productivity.py, and a checkbox that skipped them would leave the
        window and `vibe todo` disagreeing about the same row.

        ⚠ A TICK IS A TOGGLE, both ways. A checkbox that only goes one way
        turns a misclick into something that has to be undone from a terminal.
        """
        try:
            rid = int(ident.strip())
        except ValueError:
            self.wire.rec("A", f"check: not a number: {ident}")
            return
        if what == "todo":
            t = P.todo_get(rid)
            if not t:
                self.wire.rec("A", f"no task #{rid}")
                return
            (P.todo_reopen if t["status"] == "done" else P.todo_complete)(rid)
        elif what == "habit":
            hit = next((h for h in P.habit_dashboard() if h["id"] == rid), None)
            if not hit:
                self.wire.rec("A", f"no habit #{rid}")
                return
            (P.habit_uncheck if hit["done_today"] else P.habit_check)(rid)
        else:
            self.wire.rec("A", f"check: nothing called {what!r}")
            return
        self.emit_companion()

    def set_persona(self, name: str):
        """Switch the assistant's voice, live.

        ⛔ THE SYSTEM BLOCK IS REBUILT, NOT PATCHED. The persona is appended to
        the system prompt at reset time, so a switch that only wrote the state
        file would take effect at the NEXT window — the voice would change
        somewhere the user was not looking. reset() rebuilds it, which does
        clear the conversation, and that is said out loud rather than done
        quietly: a persona that kept the old turns would spend the rest of the
        session with the previous character's words in its own mouth.

        ⚠ The greeting is the acknowledgement. A tone change with no output
        leaves you typing a question purely to find out whether it worked.
        """
        if not name:
            self.wire.rec("S", "persona", personas.current())
            return
        if not personas.select(name):
            self.wire.rec("A", f"no such persona: {name}")
            return
        if self.model:
            self.model.reset()
        self.wire.rec("S", "persona", name)
        greet = personas.greeting(name)
        if greet:
            self.wire.rec("T", "", greet)
            self.wire.rec("E", "", "")

    def emit_spend(self):
        """Today's spend against the daily limit, as one line for the window.

        Sent for every backend: a local turn costs nothing, but the figure is
        the DAY's, and switching to synapd after an hour on Claude does not
        make what that hour cost disappear."""
        self.wire.rec("S", "spend", spend.summary_line())
        self.wire.rec("S", "spendtoday", f"${spend.day_total()[0]:.2f}")

    def emit_linger(self):
        """Whether routines run while nobody is logged in — the checkmark on
        ☰ ▸ Routines ▸ Run while logged out."""
        from vibe import routines
        self.wire.rec("S", "linger", "on" if routines.linger() else "off")

    def model_label(self) -> str:
        if cfg.BACKEND == "ollama":
            return cfg.OLLAMA_MODEL
        if cfg.BACKEND == "synapd":
            # ⚠ IT SAYS WHICH MACHINE. "synapd" alone read as "the daemon on
            # this box" on a laptop that was answering from the desktop's — the
            # same words for two very different places, one of which is off on
            # the network and can stop being there.
            return f"synapd ({cfg.SYNAPD_HOST})" if cfg.SYNAPD_HOST else "synapd (local)"
        if providers.is_remote(cfg.BACKEND):
            return providers.model(cfg.BACKEND) or f"{cfg.BACKEND} (its default)"
        return "llama.cpp (local)"

    def ensure_model(self) -> bool:
        """Build the model on first use.

        ⚠ NOT IN __init__. A backend that cannot start — no key, synapd down —
        must not stop the window from opening: a chat box that never appears
        cannot tell you why, and this one has an A record to say it in."""
        if self.model is not None:
            return True
        try:
            from vibe.llm import VibeModel
            self.model = VibeModel(verbose=False)
            self.model.confirm_tool = self._confirm
            # A workflow run tells the window where it is, step by step, for
            # the diagram in the chat (vibe/flows.py, "watching a run").
            self.model.flow_watch = self._flow_watch
            # The lessons each turn is briefed with, for the window to show.
            self.model.on_brief = self._on_brief
            self.model.mode = self.mode
            if self.headless:
                self.model.declined_by = ("this was a spoken request, and "
                                          "there is no window to ask the user")
        except Exception as e:
            self._turn_error = str(e)
            self.wire.rec("A", str(e))
            return False
        self.emit_state()
        return True

    # ── the confirmation gate ───────────────────────────────────────────
    def _confirm(self, name: str, args: dict) -> bool:
        """Ask the window, and wait. Called on the turn's thread."""
        if self.headless:
            # ⛔ NOBODY CAN SAY YES, SO IT IS NO, AT ONCE. The service has no
            # window and reads no stdin, so the wait below could only ever end
            # in its five-minute timeout — and the listener is the thread that
            # waits, so the assistant was deaf for those five minutes. A
            # sentence that merely contained "computer" was enough to start it.
            # The refusal is said on the desktop because the model's answer is
            # not the place to learn that something was not done.
            notify.toast("Not done: it needs your OK",
                         f"{name}: {_brief(args)}\nAsk in the assistant window "
                         f"to allow it.", timeout=15000)
            return False
        cid = f"c{next(self._ids)}"
        ev = threading.Event()
        slot = {"event": ev, "allow": False}
        self._pending[cid] = slot
        try:
            pretty = json.dumps(args, ensure_ascii=False)
        except Exception:
            pretty = str(args)
        wait = asking.WINDOW_SECONDS
        self.wire.rec("C", cid, name, pretty, str(wait), asking.wants(name, args))
        # ⚠ A TIMEOUT, and it REFUSES. A window that was closed mid-question
        # would otherwise leave this thread parked forever holding the turn
        # lock; and the safe answer to "nobody is there to say yes" is no.
        # The window counts it down, and is told when it ran out.
        if not ev.wait(timeout=wait):
            self._pending.pop(cid, None)
            self.wire.rec("C", cid, "", "timeout")
            return False
        self._pending.pop(cid, None)
        return bool(slot["allow"])

    def answer_confirm(self, cid: str, allow: bool):
        slot = self._pending.get(cid)
        if not slot:
            return
        slot["allow"] = allow
        slot["event"].set()

    # ── quests (vibe/quests.py) ─────────────────────────────────────────
    def emit_quest(self) -> None:
        """S quest: the active quest and the score, or "" when there is none
        — what an empty conversation opens on."""
        try:
            q = quests.wire(quests.active())
        except Exception as e:                      # noqa: BLE001
            self.wire.rec("A", f"quests: {e}")
            return
        self.wire.rec("S", "quest", "" if q is None else
                      json.dumps(q, ensure_ascii=False, separators=(",", ":")))

    def quest_play(self, ident: str = "") -> None:
        """Play: the quest's task as the next turn, then whether it is done."""
        try:
            q = quests.get(int(ident)) if ident.strip() else quests.active()
        except ValueError:
            q = None
        if q is None or q["completed"]:
            self.wire.rec("A", "That quest is not open any more.")
            self.emit_quest()
            return
        if self._turn and self._turn.is_alive():
            self.wire.rec("A", "still answering the last one")
            return
        self._quest_next_play = q["id"]
        self.ask(quests.task_text(q))

    def quest_done(self, ident: str = "", slash: bool = False) -> None:
        """Done. Typed (`/quest done`), the answer is a line of the
        conversation; pressed, it is S questdone, which the window shows on
        the quest card while the conversation is empty, and as a line once it
        is not."""
        try:
            q, nxt = quests.done(int(ident) if ident.strip() else None)
        except (quests.QuestError, ValueError) as e:
            self.wire.rec("A", str(e))
            return
        line = (f"Quest done: {q['title']}. {quests.score_line()}."
                + (f" Next: {nxt['title']}." if nxt else " No open quest left."))
        self.wire.rec("S", "questask", "")
        self.wire.rec(*(("K", line) if slash else ("S", "questdone", line)))
        self.emit_quest()
        self.emit_companion()

    def quest_next(self) -> None:
        quests.next_quest()
        self.emit_quest()

    def _quest_slash(self, rest: str) -> None:
        """/quest in the window. play is a turn (see _run_turn), so not here."""
        try:
            argv = shlex.split(rest)
        except ValueError:
            argv = rest.split()
        sub = argv[0] if argv else ""
        if sub == "play":
            # An open one was played as a turn already; here there is none.
            self.wire.rec("A", "No open quest like that — /quest lists them.")
            return
        if sub == "done":
            self.quest_done(argv[1] if len(argv) > 1 else "", slash=True)
            return
        if sub == "next":
            argv = []
            quests.next_quest()
        # As the other companion verbs: a tool record, in the window's form.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            quests.verb_quest(argv)
        self.wire.rec("X", "", window_form(buf.getvalue().rstrip(), self._WINDOW_VERBS)
                      or "(nothing)")
        self.emit_quest()
        self.emit_companion()

    def _ask_quest(self, mid: int, ran: bool) -> None:
        """After a played quest: whether it is done (S questask). A turn that
        did not run (E-STOP, an error) asks nothing and changes nothing."""
        if not ran:
            return
        quests.played(mid)
        q = quests.get(mid)
        if q is None or q["completed"]:
            return
        self.wire.rec("S", "questask", json.dumps(
            {"id": q["id"], "title": q["title"], "ask": quests.ask_after(q)},
            ensure_ascii=False, separators=(",", ":")))

    def _quest_turn(self, text: str):
        """`/quest play [ID]` typed: (the quest, its task) to play as this turn."""
        m = re.match(r"^/quests?\s+play(?:\s+#?(\d+))?\s*$", text.strip())
        if not m:
            return None
        q = quests.get(int(m.group(1))) if m.group(1) else quests.active()
        if q is None or q["completed"]:
            return None
        return q["id"], quests.task_text(q)

    # ── E-STOP (vibe/halt.py) ───────────────────────────────────────────
    def emit_halted(self) -> None:
        """S halted: {"since"} while everything is stopped, "" when not."""
        h = halt.held()
        self._halted_seen = h is not None
        self.wire.rec("S", "halted", "" if h is None else
                      json.dumps({"since": halt.since()}, ensure_ascii=False))

    def _watch_halt(self) -> None:
        """An E-STOP from the phone or a terminal reaches the window too: the
        file is looked at every two seconds, and a change is said."""
        while not self._stop.wait(2.0):
            if (halt.held() is not None) != self._halted_seen:
                self.emit_halted()

    def estop(self) -> None:
        self.wire.rec("K", halt.said_estop(halt.hold("the chat window"), "Resume, above"))
        self.emit_halted()

    def resume(self) -> None:
        self.wire.rec("K", halt.said_resume(halt.release()))
        self.emit_halted()

    # ── pictures to send with the next line ─────────────────────────────
    ATTACH_MAX = 4

    def attach(self, path: str) -> None:
        full, why = pictures.attachable(path)
        if why:
            self.wire.rec("A", f"Not attached: {why}.")
        elif full not in self._attach:
            if len(self._attach) >= self.ATTACH_MAX:
                self.wire.rec("A", f"At most {self.ATTACH_MAX} pictures go with one message.")
            else:
                self._attach.append(full)
        self.emit_attached()

    def detach(self, path: str = "") -> None:
        """Take one picture off the next line, or every one."""
        path = path.strip()
        self._attach = [p for p in self._attach if path and p != path
                        and p != os.path.realpath(os.path.expanduser(path))]
        self.emit_attached()

    def emit_attached(self) -> None:
        rows = []
        for p in self._attach:
            w, h = pictures.dims(p)
            rows.append({"path": p, "name": os.path.basename(p), "w": w, "h": h})
        self.wire.rec("S", "attached", json.dumps(rows, ensure_ascii=False, separators=(",", ":")))

    # ── a turn ──────────────────────────────────────────────────────────
    def ask(self, text: str):
        if self._turn and self._turn.is_alive():
            self.wire.rec("A", "still answering the last one")
            return
        self._turn = threading.Thread(target=self._run_turn, args=(text,), daemon=True)
        self._turn.start()

    # The companion's slash commands, and the one place they are listed.
    _SLASH = {"todo": companion_cli.verb_todo,
              "habit": companion_cli.verb_habit,
              "goal": companion_cli.verb_goal,
              "pom": companion_cli.verb_pom,
              "quant": companion_cli.verb_quant,
              "spend": provider_cli.verb_spend,
              "models": provider_cli.verb_models,
              "routine": routine_cli.verb_routine_window,
              "routines": routine_cli.verb_routine_window,
              "jobs": routine_cli.verb_jobs,
              "crew": crew_cli.verb_crew,
              "flow": flow_cli.verb_flow,
              "flows": flow_cli.verb_flow,
              "xp": xp_cli.verb_xp,
              "learn": None,        # learn_cli, then the window's own records
              "station": station.verb_station,
              "usage": usage.verb_usage,
              "rate": None,         # the last turn here; see _rate_slash
              "mcp": mcp_cli.verb_mcp,
              "skill": skill_cli.verb_skill,
              "skills": skill_cli.verb_skill,
              "channel": channel_cli.verb_channel_window,
              "hook": hook_cli.verb_hook_window,
              "hooks": hook_cli.verb_hook_window,
              "persona": None}      # persona goes through set_persona, below
    # ⚠ QUOTES MEAN SOMETHING ONLY HERE. `/routine add NAME "Mon 08:00" "…"`
    # needs its quoted words kept together; `/todo add Bob's party` must keep
    # its apostrophe — so only these split like a shell.
    _SHELL_SPLIT = {"routine", "routines", "crew", "channel", "mcp", "skill", "skills",
                    "flow", "flows", "hook", "hooks", "learn"}
    # Every VERB a `/VERB` line here runs — the table, and the two live
    # settings handled ahead of it. window_form() and as_slash() read this, so
    # a verb added to the table is rewritten and accepted with no second list.
    _WINDOW_VERBS = frozenset(_SLASH) | {"host", "model", "quest", "quests"}

    def _slash(self, text: str) -> bool:
        """Carry out `/todo add …` and friends. True if this line was one.

        ⛔ BEFORE THE MODEL, AND BEFORE synsh. These are the user typing a
        command at their own records — there is nothing to interpret, and a
        line that reached the model would come back as a sentence ABOUT adding
        a task rather than a task. Same shape as the desktop intents: the
        cheapest correct answer is the one that loads nothing.

        ⛔ STDOUT IS CAPTURED, NOT PRINTED. serve.main() hands the real stdout
        to the wire and points sys.stdout at stderr precisely because a stray
        print is a malformed record — so these CLI functions, which print, are
        run with stdout rebound to a buffer and the buffer is sent as a tool
        record. Nothing they write can reach the pipe.
        """
        if not text.startswith("/"):
            return False
        verb, _, rest = text[1:].partition(" ")
        verb = verb.strip().lower()
        if verb == "persona":
            self.wire.rec("U", text)
            self.set_persona(dec(rest).strip() if rest.strip() else "")
            return True
        # Like persona: a live setting, so it goes to the handler that changes
        # the process, not through _SLASH to a CLI function whose printed output
        # would be all that happened.
        if verb == "host":
            self.wire.rec("U", text)
            self.set_host(dec(rest).strip() if rest.strip() else "")
            return True
        if verb in ("quest", "quests"):
            self.wire.rec("U", text)
            self._quest_slash(rest)
            self.wire.rec("E", "", "")
            return True
        if verb in ("estop", "resume"):
            self.wire.rec("U", text)
            self.estop() if verb == "estop" else self.resume()
            self.wire.rec("E", "", "")
            return True
        # A picture for the next line: `/attach PATH`, `/attach` lists them,
        # `/detach` takes them all off.
        if verb in ("attach", "detach"):
            self.wire.rec("U", text)
            if verb == "attach" and rest.strip():
                self.attach(rest.strip())
            elif verb == "detach":
                self.detach(rest.strip())
            else:
                self.emit_attached()
            if verb == "attach" and self._attach:
                self.wire.rec("K", "Attached: " + ", ".join(os.path.basename(p) for p in self._attach)
                              + ". They go with your next message.")
            self.wire.rec("E", "", "")
            return True
        if verb == "model":
            self.wire.rec("U", text)
            self.set_model(dec(rest).strip() if rest.strip() else "")
            return True
        fn = self._SLASH.get(verb)
        if verb == "rate":
            fn = self._rate_slash
        if verb == "learn":
            fn = learn_cli.verb_learn
        if fn is None:
            return False
        # ⚠ A BOT TOKEN IS NOT ECHOED. `/channel add telegram <token>` is how
        # the window takes one; the transcript shows the line without it.
        shown = text
        if verb == "channel" and rest.split()[:1] == ["add"] and len(rest.split()) > 2:
            shown = "/channel add " + rest.split()[1] + " ••••••"
        # Nor a server's key: `/mcp add NAME --header "Authorization: Bearer …"`
        # or `--env API_KEY=…` shows the name and hides the value.
        if verb == "mcp" and rest.split()[:1] == ["add"]:
            shown = "/mcp " + _hide_mcp_values(rest)
        self.wire.rec("U", shown)
        if verb == "mcp" and _terminal_only(verb, rest.split()):
            # It would read the secret from this process's stdin — the
            # window's own command pipe.
            self.wire.rec("A", "/mcp: a client secret is typed in a terminal — "
                               "`vibe mcp add NAME --url URL --client-secret` there")
            return True
        say = None
        if verb == "mcp" and rest.split()[:1] == ["login"]:
            # The address goes out at once, as a note: the browser may not
            # open, and the sign-in waits for it to come back.
            def say(t):
                self.wire.rec("N", t)
        buf = io.StringIO()
        try:
            argv = rest.split()
            if verb in self._SHELL_SPLIT:
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    pass
            with contextlib.redirect_stdout(buf):
                if say is not None and len(argv) == 2:
                    mcp_cli._login(argv[1], say=say)
                else:
                    fn(argv)
        except Exception as e:                      # noqa: BLE001
            self.wire.rec("A", window_form(f"/{verb}: {e}", self._WINDOW_VERBS))
            return True
        # A tool record, not assistant text: this is the desktop answering, and
        # a task list drawn in the model's voice would read as something a model
        # said rather than as what is actually written down.
        self.wire.rec("X", "", window_form(buf.getvalue().rstrip(), self._WINDOW_VERBS)
                      or "(nothing)")
        if verb == "spend":
            self.emit_spend()
        if verb in ("routine", "routines"):
            self.emit_linger()
        if verb == "learn":
            # The list view and the ☰ mark are looking at what this changed.
            self._briefed_shown = None
            self.emit_lessons()
        # The panel is looking at the same rows this just changed. Re-emitted
        # here rather than polled: a timer in QML would show a task appearing a
        # second or two after the line that added it, which reads as a window
        # that did not notice.
        self.emit_companion()
        self.wire.rec("E", "", "")
        return True

    def _rate_slash(self, argv: list[str]) -> None:
        """`/rate up|down [--say WORDS]` rates the last turn here that did
        real work; with a job, or with no such turn, it is `vibe rate`."""
        words = ""
        if len(argv) >= 3 and argv[1] in ("--say", "-m"):
            words = " ".join(argv[2:])
        if self._rateable and argv and argv[0].lower() in xp.VERDICTS \
                and (len(argv) == 1 or words):
            r = self._rateable
            try:
                out = xp.rate(r["job"], argv[0], agents=r["agents"], words=words,
                              task=r["task"], tools=r["tools"])
                print(xp.say(out))
                # The lesson is a card of its own (an L record), not a line here.
                self._after_rating(out)
            except xp.XPError as e:
                print(f"vibe rate: {e}")
            return
        xp_cli.verb_rate(argv)

    def _did_work(self) -> None:
        """The turn that just ended is what the next line may correct."""
        m = self.model
        if m is None or not m.job or not self._last_said.strip():
            return
        agents = self._rateable["agents"] if self._rateable and \
            self._rateable["job"] == m.job else ["assistant"]
        self.follow.did(m.job, self._turn_text, agents, list(getattr(m, "ran", ()) or ()),
                        corrected=self._turn_corrected)

    def _offer_rating(self) -> None:
        """After a turn that did real work, an R record: the window offers
        nailed it / missed for it. A turn of talk is not rated (vibe/xp.py)."""
        m = self.model
        if m is None or not m.job:
            return
        try:
            agents = xp.participants(m.job, assistant=bool(getattr(m, "worked", False)))
        except Exception:                           # noqa: BLE001
            agents = []
        if agents:
            self._rateable = {"job": m.job, "agents": agents, "task": self._turn_text,
                              "tools": list(getattr(m, "ran", ()) or ())}
            self.wire.rec("R", m.job, " ".join(agents))

    def rate(self, job: str, verdict: str) -> None:
        r = self._rateable if self._rateable and self._rateable["job"] == job else None
        try:
            out = xp.rate(job, verdict, agents=r["agents"] if r else None,
                          task=r["task"] if r else "", tools=r["tools"] if r else None)
            note = xp.say(out)
            # ⚠ ASKED ONCE, IN THE NOTE. The next line typed is the answer
            # when it reads like one (learn.Followup.hear); a new task is
            # answered as a new task. "ask" makes the input box say so.
            if out["verdict"] == xp.DOWN and not out["same"] and learn.enabled():
                self.wire.rec("R", "", note + " Say what it should have done.", "ask")
            else:
                self.wire.rec("R", "", note)
            self._after_rating(out)
        except xp.XPError as e:
            self.wire.rec("R", "", str(e))
        except Exception as e:                      # noqa: BLE001
            self.wire.rec("R", "", f"The rating was not kept: {e}")

    def _after_rating(self, out: dict) -> None:
        r = self._rateable if self._rateable and self._rateable["job"] == out["job"] else {}
        self.follow.rated_it(out["job"], out["verdict"], task=r.get("task", ""),
                             agents=out["agents"], tools=r.get("tools"))
        if out.get("lesson"):
            self.emit_learned(out["lesson"])

    # ── what feedback taught (vibe/learn.py) ────────────────────────────
    def _l(self, payload: dict) -> None:
        self.wire.rec("L", json.dumps(payload, ensure_ascii=False))

    def emit_learned(self, rc: dict | None) -> None:
        if rc and rc.get("changed", True):
            self._l({"kind": "learned", **rc})
            # The next turn's lessons differ from the ones last shown, so it
            # says so — that is how a person sees a correction being used.
            self.emit_lessons()

    def _on_brief(self, shown: list) -> None:
        """A turn's lessons, chosen. Shown when they are not the ones the last
        shown turn used: every turn of a conversation is briefed, and a card
        on each would bury the answers under the same three lines."""
        ids = tuple(x["id"] for x in shown)
        if ids == self._briefed_shown:
            return
        self._briefed_shown = ids
        self._l({"kind": "briefed", "rules": shown})

    def emit_lessons(self) -> None:
        try:
            rows = learn.lessons()[:200]
        except Exception as e:                      # noqa: BLE001
            self._l({"kind": "list", "on": learn.enabled(), "lessons": [],
                     "error": str(e)})
            return
        self._l({"kind": "list", "on": learn.enabled(), "lessons": [
            {"id": x["id"], "verdict": x["verdict"], "task": x["task"],
             "agents": x["agents"], "at": str(x["updated"] or "")[:16],
             "used": x["used"], **learn.show(x)} for x in rows]})
        self.wire.rec("S", "learning", "on" if learn.enabled() else "off")

    def emit_usage(self, weeks: str = "") -> None:
        """The calendar for ☰ ▸ Usage…, as one D record. Read only: a ledger
        that is not there is a calendar of nothing."""
        try:
            n = int(weeks) if weeks else usage.WEEKS
            cal = usage.calendar(n)
        except Exception as e:                      # noqa: BLE001
            self.wire.rec("A", f"the usage calendar could not be read: {e}")
            return
        for x in cal["days"]:
            x["say"] = usage.day_line(x)
        cal["say"] = {m: usage.summary(cal, m, limits=False) for m in usage.METRICS}
        self.wire.rec("D", json.dumps(cal, separators=(",", ":")))

    def lesson_command(self, verb: str, arg: str) -> None:
        """unlearn / forget / learn / learning, from the window's buttons."""
        if verb == "unlearn":
            what, ls = learn.undo(arg)
            if what:
                self._l({"kind": "undone", "id": ls["id"], "what": what,
                         "text": learn.show(ls)["text"]})
                self._briefed_shown = None
        elif verb == "forget":
            had = learn.forget(arg)
            if had:
                self._l({"kind": "forgot", "id": had["id"], "text": learn.show(had)["text"]})
                self._briefed_shown = None
        elif verb == "learn":
            try:
                self.emit_learned(learn.add_rule(arg))
                self._briefed_shown = None
                return
            except ValueError as e:
                self.wire.rec("A", str(e))
        elif verb == "learning":
            why = learn.set_enabled(arg == "on")
            if why:
                self.wire.rec("A", why)
            self._briefed_shown = None
        self.emit_lessons()

    def _run_turn(self, text: str):
        serial = next(self._serial)
        self._turn_error = ""
        self._last_said = ""
        self._turn_text = text
        self._turn_corrected = False
        model_turn = False
        text = as_slash(text, self._WINDOW_VERBS)
        # A quest played (Play, or `/quest play`): its task is this turn, and
        # when the turn ends the person is asked whether it is done.
        quest_mid, self._quest_next_play = self._quest_next_play, 0
        qt = self._quest_turn(text)
        if qt is not None:
            quest_mid, text = qt
        # "stop everything" is an E-STOP, and while held "resume" ends it —
        # both said back without a model.
        halt_ask = halt.asked(text)
        if halt_ask:
            self.wire.rec("U", text)
            self.estop() if halt_ask == "estop" else self.resume()
            self.wire.rec("E", "", "")
            return
        if self._flow_run(text) is None and self._slash(text):
            return
        # The pictures attached go with this line, and are shown with it.
        images, self._attach = list(self._attach), []
        if images:
            self.emit_attached()
        shown = text or "🖼 " + ", ".join(os.path.basename(p) for p in images)
        self.wire.rec("U", shown)
        for p in images:
            w, h = pictures.dims(p)
            self.wire.rec("G", json.dumps({"id": "", "kind": "image", "title": os.path.basename(p),
                                           "caption": "", "src": p, "light": p, "w": w, "h": h,
                                           "text": p, "mine": True},
                                          ensure_ascii=False, separators=(",", ":")))
        if images and not text.strip():
            text = "(a picture, sent with no words)"
        # A line with pictures, and a played quest, are for the model whatever
        # their words: not synsh, a desktop shortcut or the shell.
        for_model = bool(images) or bool(quest_mid)
        try:
            # `/flow run NAME <task>`: the workflow is the turn. Its steps show
            # as they happen and ask in this window, which the slash table's
            # captured output could not do.
            run = self._flow_run(text)
            if run is not None and halt.held() is not None:
                self.wire.rec("A", halt.said_held("Resume, above"))
                return
            if run is not None:
                if not self.ensure_model():
                    return
                self.wire.rec("M", modes.AGENT if self.mode not in (modes.AGENT, modes.PLAN)
                              else self.mode)
                from vibe import flows
                model_turn = True
                self.model.worked = False
                # A workflow's steps are handed words: a picture goes as its path.
                self._stream(flows.direct(self.model, run[0], pictures.named(run[1], images)))
                return
            # A line that names who on the crew should do it ("ask the
            # researcher to …"): that member is the turn, as a workflow is —
            # the local model was never seen to choose `dispatch` itself.
            # Before synsh and the shortcuts: the person chose who does it.
            to = crew.addressed(text)
            if to is not None and halt.held() is not None:
                self.wire.rec("A", halt.said_held("Resume, above"))
                return
            if to is not None:
                if not self.ensure_model():
                    return
                self.wire.rec("M", modes.AGENT if self.mode not in (modes.AGENT, modes.PLAN)
                              else self.mode)
                model_turn = True
                self._stream(crew.direct(self.model, to[0], pictures.named(to[1], images)))
                return
            # ⚠ A LINE WITH PICTURES IS FOR THE MODEL, whatever its words:
            # synsh, the desktop shortcuts and the shell cannot see them.
            # synsh first, and only for a line it claims whole. See keywords.py.
            answered = None if for_model else keywords.answer(text)
            if answered is not None:
                self.wire.rec("K", answered)
                self._said += answered
                return

            # ── Is it a desktop request? Then DO it ─────────────────────────
            #
            # ⛔ BEFORE `ensure_model()`, WHICH IS THE POINT. "open downloads"
            # now costs a resolved path and a spawn: no model is loaded, no
            # tokens are generated, and on a box whose GPU the compositor is
            # sharing, the seconds of loading and the stutter that came with
            # them do not happen at all for the requests people make most.
            # See intents.py for the measurement that made this necessary.
            if modes.direct_allowed(self.mode) and not for_model:
                hit = intents.match(text)
                if hit is not None:
                    self.wire.rec("M", modes.DIRECT)
                    self._run_direct(hit)
                    return

            # ── Is it a command? Then run it, rather than describe it ───────
            #
            # Asked of synsh, whose classifier knows this shell's builtins and
            # operators. An older synsh answers "" and nothing below fires,
            # which is the behaviour before this existed.
            shell_class = "" if for_model else keywords.classify(text)
            active = modes.resolve(self.mode, text, shell_class)
            if for_model and active == modes.SHELL:
                active = modes.resolve(modes.AUTO, text.lstrip("!"), "")
            if active == modes.SHELL:
                self.wire.rec("M", modes.SHELL)
                self._run_shell(text)
                return

            # While everything is stopped, no line reaches a model.
            if halt.held() is not None:
                self.wire.rec("A", halt.said_held("Resume, above"))
                return

            if not self.ensure_model():
                return

            self.model.mode = self.mode
            # ⚠ ANNOUNCED BEFORE THE ANSWER, not after. On AUTO the mode is a
            # decision the user did not make, and a window that showed it only
            # once the reply had finished would be explaining a choice whose
            # consequences had already scrolled past.
            self.wire.rec("M", active)

            # ⚠ HEARD BEFORE IT IS ANSWERED, AND STILL ANSWERED. A line that
            # corrects the last piece of work is kept as a lesson now, so the
            # redo it usually asks for is already briefed with it.
            rc = self.follow.hear(text)
            if rc is not None:
                self._turn_corrected = True
                self.emit_learned(rc)

            model_turn = True
            self._stream(self.model.chat(text, images=images or None))
        except Exception as e:
            self._turn_error = f"{type(e).__name__}: {e}"
            self.wire.rec("A", self._turn_error)
        finally:
            # ⚠ SPOKEN AT THE END, NOT PER TOKEN. The reply arrives in
            # twenty-character chunks and a sentence handed to piper in
            # twenty-character pieces is twenty overlapping utterances. The
            # whole answer, once, when there is one.
            #
            # ⚠ AND A FAILURE IS AN ANSWER. A turn that ended on an A record
            # (no model, a backend that is down) used to say nothing at all, and
            # to somebody talking to the room that is the same as not hearing.
            spoken = self._said.strip() or self._turn_error
            if self.speaking and spoken:
                try:
                    voicemod.shared().speak(spoken)
                except Exception:
                    pass
            self._last_said = self._said
            self._said = ""
            # ⚠ ONCE A TURN, NOT PER TOOL CALL. The model has its own companion
            # tools, so any turn may have added a task or ticked a habit — and
            # the panel has no other way to hear about it. Four short queries
            # against a database this window already holds open is cheaper than
            # a poll that runs whether or not anything happened.
            self.emit_companion()
            # What the turn cost, before its end record: the window draws the
            # line where it can be seen without opening anything.
            self.emit_spend()
            if model_turn and not self._turn_error:
                self._offer_rating()
                self._did_work()
            if quest_mid:
                self._ask_quest(quest_mid, model_turn and not self._turn_error)
            self.emit_quest()
            self.wire.rec("E", serial)

    def _stream(self, pieces) -> None:
        """A turn's pieces to the wire. Returns early when the window stops it."""
        for piece in pieces:
            if self._stop.is_set():
                return
            # llm.py marks tool boundaries inside the token stream with
            # \x00-delimited records. They are structure, not text, and a
            # window that printed them would show the machinery.
            if piece.startswith("\x00TOOL_START\x00"):
                parts = piece.split("\x00")
                self.wire.rec("X", parts[2] if len(parts) > 2 else "?", "…")
                continue
            if piece.startswith("\x00TOOL_END\x00"):
                parts = piece.split("\x00")
                result = parts[2] if len(parts) > 2 else ""
                # A chart drawn or an image shown is drawn in the window, in
                # place of the words the model was told (vibe/pictures.py).
                pic = pictures.found(result) if "(picture " in result else None
                if pic is not None:
                    self.wire.rec("G", json.dumps(pictures.wire(pic), ensure_ascii=False,
                                                  separators=(",", ":")))
                else:
                    self.wire.rec("X", "", result)
                continue
            if piece:
                self.wire.rec("T", piece)
                self._said += piece

    @staticmethod
    def _flow_run(text: str):
        """(name, task) for `/flow run NAME <task>`, else None."""
        if not text.startswith(("/flow run ", "/flows run ")):
            return None
        try:
            words = shlex.split(text)
        except ValueError:
            words = text.split()
        if len(words) < 4:
            return None
        return words[2].lower(), " ".join(words[3:])

    # ── commands ────────────────────────────────────────────────────────
    def command(self, line: str) -> bool:
        """False to stop serving."""
        line = line.rstrip("\n")
        if not line:
            return True
        verb, _, rest = line.partition(" ")
        if verb == "quit":
            self._stop.set()
            return False
        if verb == "ask":
            self.ask(dec(rest))
            return True
        if verb == "attach":
            self.attach(dec(rest))
            return True
        if verb == "quest":
            sub, _, arg = rest.strip().partition(" ")
            if sub == "play":
                self.quest_play(dec(arg))
            elif sub == "done":
                self.quest_done(dec(arg))
            elif sub == "next":
                self.quest_next()
            elif sub == "later":
                self.wire.rec("S", "questask", "")
            else:
                self.emit_quest()
            return True
        if verb == "estop":
            self.estop()
            return True
        if verb == "resume":
            self.resume()
            return True
        if verb == "detach":
            self.detach(dec(rest))
            return True
        if verb == "confirm":
            cid, _, ans = rest.partition(" ")
            self.answer_confirm(cid.strip(), ans.strip() == "yes")
            return True
        if verb == "rate":
            job, _, ans = rest.partition(" ")
            self.rate(job.strip(), ans.strip())
            return True
        if verb == "lessons":
            self.emit_lessons()
            return True
        if verb == "usage":
            self.emit_usage(rest.strip())
            return True
        if verb in ("unlearn", "forget", "learning"):
            self.lesson_command(verb, rest.strip())
            return True
        if verb == "learn":
            self.lesson_command(verb, dec(rest))
            return True
        if verb == "reset":
            self.follow.forget()
            self._briefed_shown = None
            if self.model:
                self.model.reset()
            self.wire.rec("S", "reset", "yes")
            # A new conversation opens on the active quest.
            self.wire.rec("S", "questask", "")
            self.emit_quest()
            return True
        if verb == "speak":
            self.speaking = rest.strip() == "on"
            if not self.speaking:
                voicemod.shared().stop()
            self.wire.rec("V", "reading", "yes" if self.speaking else "no")
            return True
        if verb == "hush":
            voicemod.shared().stop()
            return True
        if verb == "wake":
            self.set_wake(rest.strip() == "on")
            return True
        if verb == "listen":
            # On its own thread: capture runs for seconds and the reader must
            # stay live, exactly as it must for a confirmation.
            threading.Thread(target=self._listen_turn, daemon=True).start()
            return True
        if verb == "mode":
            self.set_mode(dec(rest).strip())
            return True
        if verb == "provider":
            self.set_provider(dec(rest).strip())
            return True
        if verb == "host":
            self.set_host(dec(rest).strip())
            return True
        if verb == "persona":
            self.set_persona(dec(rest).strip())
            return True
        if verb == "state":
            self.emit_state()
            return True
        if verb == "companion":
            self.emit_companion()
            return True
        if verb == "check":
            what, _, ident = rest.strip().partition(" ")
            self.check(what.strip(), ident)
            return True
        if verb == "flow":
            self.flow_edit(dec(rest))
            return True
        self.wire.rec("A", f"unknown command: {verb}")
        return True

    # ── workflows, drawn ────────────────────────────────────────────────────
    def _flow_watch(self, ev: dict) -> None:
        """A workflow run's progress, as a W record. Called from branch
        threads too — Wire.rec holds the lock."""
        self.wire.rec("W", json.dumps(ev, ensure_ascii=False))

    def flow_edit(self, text: str) -> None:
        """The workflow editor's requests: one JSON object in, one F record
        out. The editor holds the line; every change comes here, is made by
        vibe/flow_view.py and checked as `vibe flow add` would check it, and
        goes back as the new line and its picture.

          {"op": "list"}                          the flows, the crew, presets
          {"op": "open", "name"}                  one flow, to edit
          {"op": "new", "preset"?}                a new one
          {"op": "save", "name", "line", "description", "budget", "wait"}
          {"op": add|set|wrap|unwrap|branch|lane|passes|move|remove|handoff|line,
           "line", …}                             one change (flow_view.edit)
        """
        from vibe import flow_view, flows
        try:
            req = json.loads(text)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            self.wire.rec("F", json.dumps({"for": "?", "error": "not a request"}))
            return
        op = str(req.get("op") or "")
        members = flow_view._members()
        out: dict = {"for": op}

        def lists():
            out["members"] = [{"name": n, **v} for n, v in sorted(members.items())]
            out["flows"] = [{"name": f["name"], "steps": f["steps"],
                             "description": f["description"]} for f in flows.all_flows()]
            out["presets"] = [{"name": n, **v} for n, v in flows.PRESETS.items()]

        def view(name, line, f=None):
            tree = flows.parse(line)
            out.update({"name": name, "line": flows.render(tree),
                        "layout": flow_view.layout(tree, members), "error": "",
                        "description": (f or {}).get("description", ""),
                        "budget": "" if not f or f.get("budget") is None else str(f["budget"]),
                        "wait": str((f or {}).get("wait") or flows.WAIT_DEFAULT)})
        try:
            if op == "list":
                lists()
            elif op == "open":
                f = flows.load(str(req.get("name") or ""))
                if f is None:
                    raise flows.FlowError(f"there is no flow called {req.get('name')!r}")
                lists()
                view(f["name"], f["steps"], f)
            elif op == "new":
                pre = flows.PRESETS.get(str(req.get("preset") or ""))
                lists()
                view("", pre["steps"] if pre else flows.ASSISTANT,
                     {"description": pre["description"]} if pre else None)
            elif op == "save":
                f = flows.save({"name": req.get("name"), "steps": req.get("line"),
                                "description": req.get("description"),
                                "budget": req.get("budget"), "wait": req.get("wait")})
                lists()
                view(f["name"], f["steps"], f)
                out["saved"] = f["name"]
            else:
                out.update(flow_view.edit(str(req.get("line") or ""), req, members))
        except flows.FlowError as e:
            out["error"] = str(e)
        self.wire.rec("F", json.dumps(out, ensure_ascii=False))

    def _run_direct(self, hit):
        """Carry out a desktop request the words plainly named. No model.

        ⚠ THE CONFIRMATION POLICY IS UNCHANGED AND IS NOT RELAXED HERE. The
        line has always been DOES IT WRITE, not "was a model involved" — so
        opening a folder still goes through without asking and changing a
        setting still asks, through the same gate the model's own calls use.
        Certainty about what was meant is not permission to do more.

        ⚠ THE ANSWER IS SENT AS A TOOL RECORD, not as assistant text. Nothing
        composed it, so nothing should render as though something had — and it
        is what makes an `Error:` show as an error in the window rather than as
        a sentence claiming success.
        """
        if hit.answer:
            self.wire.rec("K", hit.answer)
            self._said += hit.answer
            return
        self.wire.rec("X", hit.tool, "…")
        if hit.confirm and not self._confirm(hit.tool, hit.args):
            self.wire.rec("X", "", "not done")
            return
        try:
            result = tools.execute_tool(hit.tool, dict(hit.args))
        except Exception as e:
            result = f"Error: {type(e).__name__}: {e}"
        self.wire.rec("X", "", result)
        self._said += result

    def _run_shell(self, line: str):
        """Run a line the shell recognised, once the user allows it.

        ⛔ IT ALWAYS ASKS, and that is what makes the route safe enough to be
        automatic. synsh answers "make me a sandwich" with `shell`, because
        `make` is a real program — the same trap that makes "play music"
        hijack `play music.wav`. No classifier gets that right from the words
        alone, so the answer is not a better classifier: it is showing the
        command and waiting. A refusal costs one keypress; a wrong guess run
        silently costs whatever the command did.
        """
        # Strip synsh's own force-shell prefix before running it — `!` is an
        # instruction to this router, not part of the command.
        cmd = line.lstrip()
        if cmd[:1] == "!":
            cmd = cmd[1:].lstrip()
        if not cmd:
            return
        if not self._confirm("run", {"command": cmd}):
            self.wire.rec("X", "", "not run")
            return
        out, rc = keywords.run_shell(cmd)
        # The output is the answer. Sent as a tool record rather than as
        # assistant text, so the window renders it monospaced and nobody reads
        # a directory listing as something a model said.
        self.wire.rec("X", "", out if rc == 0 else f"{out}\n(exit {rc})")
        self._said += out if rc == 0 else f"exit status {rc}"

    # ⛔ THE DESKTOP HAS TO SAY SO, NOT JUST THE WINDOW. The chat window can be
    # closed, minimised, or on another workspace while the microphone stays
    # open — so the state goes in a file the BAR watches, and the bar's
    # assistant button changes while it is listening. A window nobody is
    # looking at is not a disclosure.
    _STATE = (Path(os.environ.get("XDG_CONFIG_HOME") or
                   (Path.home() / ".config")) / "synui" / "assistant.state")

    # ⛔ ONE FILE, MORE THAN ONE WRITER. The hands-free service (`vibe wake
    # run`) and every open chat window (`vibe serve`) are separate processes,
    # and each used to write the whole file. A window that opened or closed
    # wrote `wake = off` over the service's `wake = on`: the bar dropped its
    # microphone and the control panel said Off (so pressing it ran `vibe wake
    # on`, and the service could not be turned off from there) while the
    # service went on listening.
    #
    # So each process keeps its own lines, `wake.<pid>` and `phase.<pid>`, and
    # the bare `wake` and `phase` the readers take are worked out from all of
    # them: `wake` is on while ANY listener is. A writer drops the lines of a
    # process that has gone, which is what clears a window that crashed.
    #
    # ⚠ The per-process keys cannot be mistaken for the bare ones by any of the
    # three readers — Assistant.qml's regex, ctlpanel.c's sscanf and
    # syn-settings' state_get() each want `=` straight after the name, and find
    # a `.`.
    _OWNED = re.compile(r"^\s*(wake|phase)\.(\d+)\s*=\s*(\S*)\s*$")
    # The bar shows the busiest: an answer being spoken over one being worked on.
    _PHASES = ("idle", "working", "speaking")

    def _publish(self, **facts):
        self._facts.update(facts)
        self._write_state(retire=False)

    def _retire_state(self):
        """Take this process's lines out. Called on the way out."""
        self._write_state(retire=True)

    def _write_state(self, retire: bool):
        try:
            self._STATE.parent.mkdir(parents=True, exist_ok=True)
            lock = self._STATE.parent / ".assistant.state.lock"
            with open(lock, "a") as lf:
                # Two writers doing read-modify-write would each drop the
                # other's line now and then; the lock makes it never.
                fcntl.flock(lf, fcntl.LOCK_EX)
                owners = {}
                try:
                    for line in self._STATE.read_text(encoding="utf-8").splitlines():
                        m = self._OWNED.match(line)
                        if m:
                            owners.setdefault(int(m.group(2)), {})[m.group(1)] = m.group(3)
                except OSError:
                    pass
                me = os.getpid()
                owners = {pid: f for pid, f in owners.items()
                          if pid != me and _vibe_alive(pid)}
                if not retire:
                    owners[me] = {k: str(v) for k, v in self._facts.items()
                                  if k in ("wake", "phase")}
                wake = "on" if any(f.get("wake") == "on"
                                   for f in owners.values()) else "off"
                rank = max((self._PHASES.index(f.get("phase", "idle"))
                            if f.get("phase", "idle") in self._PHASES else 0
                            for f in owners.values()), default=0)
                body = ["# Written by vibe. The bar and the control panel read "
                        "`wake` and `phase`;",
                        "# the numbered lines are each running vibe's own.",
                        f"wake = {wake}",
                        f"phase = {self._PHASES[rank]}"]
                for pid in sorted(owners):
                    for k in sorted(owners[pid]):
                        body.append(f"{k}.{pid} = {owners[pid][k]}")
                tmp = self._STATE.with_suffix(".tmp")
                tmp.write_text("\n".join(body) + "\n", encoding="utf-8")
                os.replace(tmp, self._STATE)
        except OSError:
            # A desktop whose config dir is unwritable still gets an assistant;
            # it just gets no bar indicator, and that is not worth failing over.
            pass

    def set_wake(self, on: bool):
        """Arm or disarm the hands-free listener.

        ⛔ THE LOUDEST THING THIS PROGRAM DOES, and it announces itself both
        ways. A microphone that is open without the desktop saying so is not a
        feature; the V record is what puts the indicator on the bar and in the
        window, and it is emitted before the loop starts and after it stops.
        """
        if self._wake is None:
            self._wake = wakemod.Listener(
                voicemod.shared(),
                on_line=self._wake_line,
                on_state=self._wake_state)
        if on:
            # ⚠ A CLOUD BACKEND MEANS THE ROOM GOES TO SOMEBODY ELSE'S
            # COMPUTER. The transcription is local either way, but a line that
            # WAKES it becomes a request, and on a paid backend that request
            # leaves the machine. Saying so once is the least this can do.
            if providers.is_remote(cfg.BACKEND):
                self.wire.rec("A", f"wake is on, and the backend is {cfg.BACKEND} — "
                                   f"anything it hears you say to it goes to them. "
                                   f"`provider synapd` keeps it on this machine.")
            err = self._wake.start()
            if err:
                self.wire.rec("A", err)
                self.wire.rec("V", "wake", "off")
        else:
            self._wake.stop()

    def _wake_state(self, key: str, value: str):
        self.wire.rec("V", key, value)
        if key == "wake":
            self._publish(wake=value)

    def _wake_line(self, text: str):
        """A line that named the assistant. Answer it, out loud.

        Returns once the answer has been SAID, not once it has been composed:
        the listener does not listen again until this returns, so the
        microphone is closed while the assistant talks and never hears itself.
        """
        # ⛔ SAY IT WAS HEARD, AT ONCE. The answer can be twenty seconds away —
        # a model loading, a song being looked up — and with nothing in between
        # there is no telling "working on it" from "did not hear me". So: a
        # chime, the bar's button changes, and with no window open, a toast
        # showing what was heard, which is also how a mishearing gets noticed.
        self._publish(phase="working")
        sound = wakemod.chime_sound()
        if sound:
            notify.chime(sound)
        nid = ""
        if self.headless:
            nid = notify.toast("Heard you, working on it", text, timeout=120000)
        # ⚠ SPEAKING IS TURNED ON FOR A SPOKEN TURN, whatever the button says.
        # Somebody talking to the room is not looking at the window, and an
        # answer that only appears in text is no answer at all.
        was = self.speaking
        self.speaking = True
        try:
            self._run_turn(text)
        finally:
            self.speaking = was
            if self.headless:
                said = self._last_said.strip()
                if said:
                    notify.toast("Assistant", _brief(said, 300), replace=nid,
                                 timeout=8000)
                else:
                    notify.toast("Assistant could not answer",
                                 self._turn_error or "it had nothing to say",
                                 replace=nid, timeout=8000)
            self._wait_until_said()
            self._publish(phase="idle")

    def _wait_until_said(self, timeout: float = 120.0):
        """Hold the turn open until the voice has finished, for the bar and the mic."""
        v = voicemod.shared()
        deadline = time.monotonic() + timeout
        quiet = 0
        shown = False
        while time.monotonic() < deadline and not self._stop.is_set():
            if v.busy():
                quiet = 0
                if not shown:
                    self._publish(phase="speaking")
                    shown = True
            else:
                # ⚠ THREE QUIET LOOKS, NOT ONE. The engine takes an utterance off
                # its queue a moment before it marks itself speaking, and a
                # single look can land in between.
                quiet += 1
                if quiet >= 3:
                    return
            time.sleep(0.1)

    def _listen_turn(self):
        """Hear one line, show it, and answer it."""
        self.wire.rec("V", "listening", "yes")
        try:
            text, err = voicemod.shared().listen()
        finally:
            self.wire.rec("V", "listening", "no")
        if err:
            self.wire.rec("A", err)
            return
        # ⚠ ECHOED AS A HEARD LINE BEFORE IT IS ANSWERED. Speech recognition
        # gets words wrong, and an assistant that answers a misheard question
        # without showing what it heard is impossible to argue with.
        self.wire.rec("V", "heard", text)
        self._run_turn(text)

    def set_mode(self, name: str):
        if name not in modes.MODES:
            self.wire.rec("A", f"no such mode: {name} (try {', '.join(modes.MODES)})")
            return
        self.mode = name
        if self.model:
            self.model.mode = name
        # ⚠ THE CONVERSATION IS KEPT. A mode is how the assistant behaves on
        # the next turn, not who it is — switching to Plan to think about what
        # was just discussed is the whole point, and dropping the history would
        # make that impossible.
        self.wire.rec("S", "mode", name)

    def set_provider(self, name: str):
        canon = providers.resolve(name)
        if not canon:
            self.wire.rec("A", f"no such backend: {name} "
                               f"(try {', '.join(providers.NAMES)})")
            return
        name = canon
        cfg.BACKEND = name
        # ⚠ DROPPED, NOT RELOADED IN PLACE. The conversation so far was held by
        # the old backend's model object, and a provider switch that carried it
        # over would hand one model's tool-call transcript to another whose
        # wire shape for those is different. A new provider is a new thread.
        self.model = None
        self.wire.rec("S", "reset", "yes")
        self.emit_state()
        note = providers.get(name).note
        if note:
            self.wire.rec("N", note)

    def set_model(self, arg: str):
        """`/model [provider] [id]` — the window's door to `vibe model`.

        ⚠ A LIVE SETTING, like /host: the model object was built against the
        old choice, so it is dropped and the next turn starts a new thread on
        the new model. Printed output goes into a tool record, as the
        companion's commands do."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = provider_cli.verb_model(arg.split())
        self.wire.rec("X", "", window_form(buf.getvalue().rstrip(), self._WINDOW_VERBS)
                      or "(nothing)")
        if rc == 0 and arg.split():
            self.model = None
            self.wire.rec("S", "reset", "yes")
            self.emit_state()
        self.wire.rec("E", "", "")

    def set_host(self, target: str):
        """Point synapd queries at another box's bridge, or back at this one.

        ⚠ TWO THINGS HAVE TO HAPPEN, and each alone is a bug somebody reports
        differently. The running process holds a model object built against the
        old target, so without dropping it the window keeps answering from
        where it was and the menu entry looks inert. And the choice has to
        reach vibe.env, or it is forgotten the next time the window opens —
        which reads as a setting that will not stick.

        ⛔ NOT A BACKEND SWITCH. It changes WHERE synapd is, and says so when
        the backend is something else entirely, rather than storing a host that
        will not be consulted until somebody also runs `provider synapd`.
        """
        name, _, port = target.partition(" ")
        name = name.strip()
        port = port.strip()
        if not name:
            self.wire.rec("A", f"synapd: {cfg.synapd_target()}")
            return

        if name in ("local", "localhost", "-"):
            err = cfg.env_set("VIBE_SYNAPD_HOST", "") or cfg.env_set("VIBE_SYNAPD_PORT", "")
            if err:
                self.wire.rec("A", err)
                return
            cfg.SYNAPD_HOST = ""
            said = f"synapd is this machine again ({cfg.SYNAPD_SOCKET})"
        else:
            if not cfg.host_ok(name):
                self.wire.rec("A", f"not a hostname vibe can store: {name}")
                return
            if port and not (port.isdigit() and 1 <= int(port) <= 65535):
                self.wire.rec("A", f"not a port: {port}")
                return
            err = cfg.env_set("VIBE_SYNAPD_HOST", name) or cfg.env_set("VIBE_SYNAPD_PORT", port)
            if err:
                self.wire.rec("A", err)
                return
            cfg.SYNAPD_HOST = name
            if port:
                cfg.SYNAPD_PORT = int(port)
            said = f"synapd is {name}:{cfg.SYNAPD_PORT}"

        # Dropped for the same reason a provider switch drops it: the transcript
        # belongs to the model object, and this one is being replaced.
        self.model = None
        self.wire.rec("S", "reset", "yes")
        if cfg.BACKEND != "synapd":
            said += f" — but the backend is {cfg.BACKEND}, so nothing asks it yet"
        self.wire.rec("A", said)
        self.emit_state()

    def serve(self, stream=None):
        self._publish(wake="off")
        self.emit_state()
        threading.Thread(target=self._watch_halt, daemon=True).start()
        stream = stream or sys.stdin
        try:
            for line in stream:
                if not self.command(line):
                    break
        finally:
            # ⛔ CLEARED ON THE WAY OUT, whatever the way out was. A bar left
            # saying "listening" by an engine that has exited is worse than no
            # indicator: it is a false one, and the next person to see it has
            # no way to turn it off. Only this process's lines go: the
            # hands-free service may still be listening.
            if self._wake is not None:
                self._wake.stop()
            self._retire_state()


def main() -> int:
    """Serve, with the protocol pipe held privately.

    ⛔ THE WIRE TAKES THE REAL STDOUT AND EVERYTHING ELSE GETS STDERR, and this
    is the only version of this guard that actually holds. The first one wrapped
    each call into chibi's voice stack in a redirect_stdout block — which works
    for a call that prints while it runs, and does nothing at all for chibi's
    capture loop, which prints "[Voice] Capturing audio via arecord …" from a
    BACKGROUND THREAD seconds later. redirect_stdout is a process-wide
    swap for the duration of a block; a thread that outlives the block prints
    into the real stream, and the real stream is the window's protocol.

    It leaked exactly once, in testing, the first time the wake word armed a
    capture. Doing it here instead means no library on any thread can reach the
    pipe: the only writer is Wire, which was handed the descriptor before it
    stopped being reachable by anybody else.
    """
    real = sys.stdout
    sys.stdout = sys.stderr
    Server(Wire(real)).serve()
    return 0
