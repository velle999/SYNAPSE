"""runner.py — one job, with nobody watching: `vibe run`, and every routine.

A job is one task given to the assistant in Agent mode, answered with the same
tools and the same tool loop as the chat window, with three differences:

  1. NOBODY IS AT THE DESK. Every tool behind the confirm gate — anything
     that writes, runs a command, or leaves the machine — is ASKED OVER THE
     CHAT APP when one is paired (vibe/channel.py): the question goes to the
     phone with Allow and Decline, and the run waits for it. With no chat app,
     or no answer in time, it is DECLINED, written to the job's log, and the
     model is told which of those it was. It never approves anything on its
     own — except what the run's ALLOW LIST names (a routine's `allow`,
     `vibe run --allow`; vibe/allow.py), which runs without asking anyone
     and is logged as `allowed`.
  2. THE DESKTOP LAUNCHERS ASK TOO. desktop_open and play_music run without
     asking in the window, where the person pressed Enter a moment ago. Here
     they would be a window or a song at 3 a.m. on a screen nobody is
     watching, so they join the gate.
  3. ONE SPENDING JOB FOR THE WHOLE RUN. Every model round in it counts against
     one per-job limit — a routine's own `budget` if it has one, else
     vibe.env's — and the day limit as always.

A job sent from the chat app carries the conversation before it (`history`)
and sends its own answer back (`vibe channel job`, vibe/channel_cli.py). A
routine's result is sent there too, as `vibe channel set --reports` says.

SIGTERM — `/stop` in the chat app, `systemctl --user stop` — ends a job as
`stopped` with what it had so far, instead of leaving it `running` forever.

A job can be given to a member of the crew (`agent`, vibe/crew.py): it runs
as that member — its brief, and its provider, model, mode and budget wherever
the run does not name its own — with no `dispatch` of its own.

⛔ A GAME STOPS A LOCAL RUN BEFORE IT STARTS. While a game is running synui
stops synapd to give it the GPU, and synapd.socket would start it again on the
first query: a routine at the wrong moment would load the model back into the
game's VRAM. A job on a local backend is SKIPPED while
$XDG_RUNTIME_DIR/synui-game says `state=on`. A cloud job still runs — it
touches no GPU — but sends no toast over the game.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from pathlib import Path

import vibe.config as cfg
from vibe import jobs, modes, providers, spend

# The tools that act on the desktop without asking in the window.
DESKTOP_LAUNCHERS = {"desktop_open", "play_music"}

DECLINED_BY = ("nobody could be asked — this is an unattended run, and "
               "nothing that writes, runs a command or acts on the desktop "
               "happens without a person's yes. Say in your answer what you "
               "would have done, so they can do it")

# Exit codes for `vibe run`. 0 is also `skipped`: a routine that waited out a
# game did what it should, and a failed unit in `systemctl --user` for it would
# be a false alarm every evening somebody plays.
EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 3


def game_running() -> bool:
    """True while synui says a game has the machine."""
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    try:
        text = (Path(rt) / "synui-game").read_text(encoding="utf-8")
    except OSError:
        return False
    return any(ln.strip() == "state=on" for ln in text.splitlines())


class Why:
    """What the model is told after a no — a string that can change.

    llm.py writes "[skipped: {declined_by} to run <tool>]", and a crew member
    is handed its dispatcher's `declined_by` object. Each no says which kind it
    was (declined, no answer, no chat app) by changing this one object."""

    def __init__(self, text: str):
        self.text = text

    def __str__(self) -> str:
        return self.text

    def __format__(self, spec: str) -> str:
        return format(self.text, spec)


class Gate:
    """The confirm gate for a job: every ask is written to the job's log.

    `ask` is a person's yes or no: at the terminal that ran `vibe run`, or
    over the chat app (channel.Asker, which also says why after a no). With
    none — nobody there — the answer is a recorded no."""

    def __init__(self, job: str, ask=None):
        self.job = job
        self.ask = ask
        self.declined: list[str] = []
        self.why = Why(DECLINED_BY)

    def __call__(self, name: str, args: dict) -> bool:
        detail = json.dumps(args, ensure_ascii=False)
        if len(detail) > 400:
            detail = detail[:400] + "…"
        ok = bool(self.ask(name, args)) if self.ask else False
        jobs.event(self.job, "approved" if ok else "declined", f"{name} {detail}")
        if not ok:
            self.declined.append(name)
            self.why.text = getattr(self.ask, "why", "") or DECLINED_BY
        return ok


STOPPED_BY_PERSON = "a person stopped it"


class Stopped(BaseException):
    """SIGTERM, raised in the run. A BaseException because the tool loop
    turns every Exception from a tool into a result and carries on."""


def _on_term(signum, frame):
    raise Stopped()


def _report(routine: str, job: str, status: str, error: str = "",
            kind: str = "Routine") -> None:
    """A routine's ending — or a webhook's (`kind`) — sent to the chat app as
    `vibe channel set --reports` says: every one, failures only (anything but
    done or a game skip), or none. Never raises; a report that could not go
    is logged."""
    if not routine:
        return
    try:
        from vibe import channel
        rep = channel.reports()
        refused = len(jobs.declined(job))
        # A run that was not allowed some of what it set out to do needs the
        # person as much as one that failed: "failures" reports it too.
        failed = status not in ("done", "skipped") or bool(refused)
        if rep == "none" or (rep == "failures" and not failed):
            return
        if not channel.configured():
            return
        head = {"done": "done", "skipped": "not run", "failed": "failed",
                "stopped": "stopped" if error == STOPPED_BY_PERSON
                           else "stopped by E-STOP" if "E-STOP" in error
                           else "stopped by its spending limit"}.get(status, status)
        if refused and status == "done":
            head = f"done, but {jobs.not_allowed(refused)}"
        why = channel.say(f"{kind} {routine} — {head}\n\n" + channel.reply_for(job),
                          buttons=channel.rate_buttons(job))
        if not why:
            why = channel.show(jobs.pictures(job))
    except Exception as e:                          # noqa: BLE001
        why = f"{type(e).__name__}: {e}"
    if why:
        jobs.event(job, "error", f"the result was not sent to the chat app: {why}")


def _pictures(job: str, piece: str) -> None:
    """A chart drawn or an image shown, logged against the run, so the chat
    app can send it with the answer and `vibe jobs show` can list it."""
    if piece.startswith("\x00TOOL_END\x00") and "(picture " in piece:
        from vibe import pictures
        for pid in pictures.ids(piece):
            jobs.event(job, "picture", pid)


def _toast(title: str, body: str):
    from vibe.notify import toast
    try:
        toast(title, body, timeout=10000)
    except Exception:
        pass


def run(task: str, *, routine: str = "", provider: str = "", model: str = "",
        mode: str = "", budget: float | None = None, job: str = "",
        notify: bool = True, confirm=None, out=None, agent: str = "",
        asker=None, history=None, origin: str = "", flow: str = "",
        allow=None, hook: str = "", images=None) -> int:
    """Carry out one job. Prints the answer to `out`; returns an exit code.
    `images` are pictures sent with the task (paths, vibe/pictures.py).

    `confirm`, when given, is the yes/no of a person at the terminal. Without
    it the tools that ask first are asked over the chat app — `asker`, or one
    made here when a chat app is paired — and with neither, declined.

    `history` is [(task, answer)] from earlier in a chat-app conversation.

    `allow` is the run's allow list (vibe/allow.py): the gated calls it makes
    without asking anyone — at the terminal, over the chat app, or not at all.

    `hook` names the webhook that started it (vibe/hooks.py): its ending is
    reported to the chat app as a routine's is.

    ⚠ ITS OWN PROCESS. This sets the backend and model for the process it runs
    in — never call it inside the window's engine."""
    out = out or sys.stdout
    member = None
    fl = None
    # Who a report to the chat app is about: a routine, or a webhook.
    reporter = (routine, "Routine") if routine else (hook, "Webhook")
    if flow:
        from vibe import flows
        fl = flows.load(flow)
        gone = flows.missing_members(fl["tree"]) if fl is not None else []
        if fl is None or gone:
            job = job or spend.new_job()
            why = (f"there is no flow called {flow!r} — `vibe flow` lists them"
                   if fl is None else
                   f"the {flow} flow needs {', '.join(gone)} on the crew, and nobody "
                   f"there is called that")
            jobs.create(job, task, routine=routine, mode=mode or modes.AGENT,
                        flow=flow, origin=origin)
            jobs.event(job, "error", why)
            jobs.finish(job, "failed", error=why)
            print(f"failed: {why}", file=out)
            if confirm is None:
                _report(reporter[0], job, "failed", why, kind=reporter[1])
            return EXIT_FAILED
        if budget is None and fl.get("budget") is not None:
            budget = float(fl["budget"])
    if agent:
        from vibe import crew
        member = crew.load(agent)
        if member is None:
            job = job or spend.new_job()
            why = (f"nobody on the crew is called {agent!r} — `vibe crew` "
                   f"lists them")
            jobs.create(job, task, routine=routine, mode=mode or modes.AGENT,
                        agent=agent)
            jobs.event(job, "error", why)
            jobs.finish(job, "failed", error=why)
            print(f"failed: {why}", file=out)
            if confirm is None:
                _report(reporter[0], job, "failed", why, kind=reporter[1])
            return EXIT_FAILED
        # The run's own settings first, the member's where it names none.
        provider = provider or member.get("provider", "")
        model = model or member.get("model", "")
        mode = mode or member.get("mode", "")
        if budget is None and member.get("budget") is not None:
            budget = float(member["budget"])
    name = providers.resolve(provider) if provider else cfg.BACKEND
    if provider and not name:
        print(f"no such provider: {provider}", file=out)
        return EXIT_FAILED
    # Process-local: a job's provider and model are its own, never written back
    # to vibe.env.
    cfg.BACKEND = name
    if model:
        os.environ[f"VIBE_{name.upper()}_MODEL"] = model
    if mode not in modes.MODES:
        mode = modes.AGENT
    job = job or spend.new_job()
    label = (f"routine {routine}" if routine
             else f"webhook {hook}" if hook
             else f"crew {agent}" if agent
             else f"the {flow} flow" if flow else "job")
    jobs.create(job, task, routine=routine, provider=name,
                model=providers.model(name), mode=mode, agent=agent,
                origin=origin, flow=flow)

    # ⛔ E-STOP IS CHECKED HERE, where a run starts — not where one is
    # scheduled — so a routine turned on again while held is held too.
    # Not run, not failed: nothing is reported for it as a failure.
    from vibe import halt
    if halt.held() is not None:
        why = halt.WHY
        jobs.event(job, "skipped", why)
        jobs.finish(job, "skipped", error=why)
        print(f"not run: {why} — `vibe resume` starts work again", file=out)
        if confirm is None:
            _report(reporter[0], job, "skipped", why, kind=reporter[1])
        return EXIT_STOPPED

    from vibe import allow as allow_mod
    try:
        rules = allow_mod.parse(allow)
    except allow_mod.AllowError as e:
        why = f"its allow list does not read: {e}"
        jobs.event(job, "error", why)
        jobs.finish(job, "failed", error=why)
        print(f"failed: {why}", file=out)
        if confirm is None:
            _report(reporter[0], job, "failed", why, kind=reporter[1])
        return EXIT_FAILED

    if not providers.is_remote(name) and game_running():
        why = ("a game is running, and the local model is stopped for it — "
               "this run would have started it again")
        jobs.event(job, "skipped", why)
        jobs.finish(job, "skipped", error=why)
        print(f"skipped: {why}", file=out)
        if confirm is None:
            _report(reporter[0], job, "skipped", why, kind=reporter[1])
        return EXIT_OK

    if providers.is_remote(name):
        why = spend.over(job, budget)
        if why:
            jobs.event(job, "stopped", why)
            jobs.finish(job, "stopped", error=why)
            print(f"stopped: {why}", file=out)
            if confirm is None:
                _report(reporter[0], job, "stopped", why, kind=reporter[1])
            return EXIT_STOPPED

    # ⛔ STDOUT IS THE ANSWER. chibi's memory and voice modules print status
    # lines from wherever they are imported, and some from threads — so for
    # the whole run stdout IS stderr, and only the answer goes to `out`.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    attended = confirm is not None
    if not attended and asker is None:
        from vibe import channel
        if channel.configured():
            asker = channel.Asker(job, label)
    gate = Gate(job, confirm if attended else asker)
    text, status, error = "", "done", ""
    flow_finished, flow_note = False, ""
    # Only the main thread may set a handler; a run called from anywhere else
    # (a test) simply has none.
    old_term = None
    if threading.current_thread() is threading.main_thread():
        old_term = signal.signal(signal.SIGTERM, _on_term)
    everything, last = [], []
    try:
        from vibe.llm import VibeModel
        m = VibeModel(member=member)
        m.mode = mode
        m.fixed_job = job
        m.job_cap = budget
        m.code_retry = False
        m.confirm_tool = gate
        m.allowed = rules
        if not attended:
            m.extra_confirm = set(DESKTOP_LAUNCHERS)
            m.declined_by = gate.why
        # The conversation so far, as the turns it was.
        for before, answer in history or ():
            m._messages.append({"role": "user", "content": before})
            m._messages.append({"role": "assistant", "content": answer})
        if fl is not None:
            # A workflow: its steps are child jobs with logs of their own, so
            # their records are not logged here a second time, and conduct()
            # finishes this job itself — after a hand-off the answer is the
            # NEXT flow's, which must not be written over this one's.
            from vibe import flows
            # A workflow's steps are handed words: a picture goes as its path.
            from vibe import pictures
            gen = flows.conduct(m, flow, pictures.named(task, images or []),
                                mode=mode if mode in (modes.AGENT, modes.PLAN) else modes.AGENT,
                                job=job, create=False, budget=budget, origin=origin)
            try:
                while True:
                    _pictures(job, next(gen))
            except StopIteration as s_:
                fo = s_.value
            text, status = fo.text, fo.status
            error = fo.why if fo.status != "done" else ""
            if fo.partial:
                flow_note = "partial: a branch did not finish in time"
            flow_finished = True
        # chat() yields each tool record as a piece of its own, \x00-framed;
        # they go to the log, and only plain text is the answer. ⚠ THE ANSWER
        # IS THE LAST ROUND'S TEXT. Every round before a tool call narrates
        # ("I'll look in the folder…"), and the final reply says it again with
        # the result — a toast or a log that kept both reads twice. Everything
        # is kept only when the last round said nothing. A RETRY means the
        # text before it was a stalled attempt that the model then redid.
        for piece in (() if fl is not None else m.chat(task, images=images)):
            if piece.startswith("\x00TOOL_START\x00"):
                parts = piece.split("\x00")
                if len(parts) > 3:
                    jobs.event(job, "tool", f"{parts[2]} {parts[3][:400]}")
                last = []
                continue
            if piece.startswith("\x00RETRY\x00"):
                last = []
                continue
            if piece.startswith("\x00"):
                _pictures(job, piece)
                continue
            everything.append(piece)
            last.append(piece)
        if fl is None:
            text = "".join(last).strip() or "".join(everything).strip()
        if m.stop_reason:
            status, error = "stopped", m.stop_reason
            jobs.event(job, "stopped", m.stop_reason)
    except Stopped:
        from vibe import halt
        status, error = "stopped", (halt.STOPPED if halt.held() is not None
                                    else STOPPED_BY_PERSON)
        text = "".join(last).strip() or "".join(everything).strip()
        jobs.event(job, "stopped", error)
    except Exception as e:                        # noqa: BLE001
        status, error = "failed", f"{type(e).__name__}: {e}"
        jobs.event(job, "error", error)
    finally:
        sys.stdout = real_stdout
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)

    if not flow_finished:
        jobs.finish(job, status, result=text, error=error)
    cost = spend.job_total(job)

    if text:
        print(text, file=out)
    if error and status != "done":
        print(f"\n[{status}: {error}]", file=out)
    if flow_note:
        print(f"\n[{flow_note}]", file=out)
    # ⚠ WHAT IT WAS NOT ALLOWED TO DO, BY NAME. A run that finished with
    # actions declined is not a plain "done": each place that shows its end
    # says which ones, in the words the ask used (StarNet 0.16.0).
    refused = jobs.declined(job) if gate.declined else []
    if refused:
        who = " — nobody to ask" if gate.ask is None else ""
        hint = (f"\n`vibe routine allow {routine} TOOL` lets this routine do "
                f"one without asking." if routine and gate.ask is None
                else f"\n`vibe hook allow {hook} TOOL` lets this webhook do one "
                     f"without asking." if hook and gate.ask is None else "")
        print(f"\n[{jobs.not_allowed(len(refused))}{who}:\n"
              f"{jobs.declined_line(refused, bullet='  • ')}\n"
              f"`vibe jobs show {job[:8]}` lists them.{hint}]", file=out)

    if not attended:
        _report(reporter[0], job, status, error, kind=reporter[1])

    if notify and not game_running():
        head = {"done": "done", "stopped": "stopped by its spending limit",
                "failed": "failed"}[status]
        if error == STOPPED_BY_PERSON:
            head = "stopped"
        if refused and status == "done":
            head = f"done, but {jobs.not_allowed(len(refused))}"
        title = f"vibe {label} {head}" + (f" — ${cost:.2f}" if cost >= 0.005 else "")
        body = (error if status == "failed" else text)[:240]
        if refused:
            body += ("\nNot allowed: " + refused[0]["says"]
                     + (f", and {len(refused) - 1} more" if len(refused) > 1 else ""))
        _toast(title, body)

    return {"done": EXIT_OK, "stopped": EXIT_STOPPED}.get(status, EXIT_FAILED)
