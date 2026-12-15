"""runner.py — one job, with nobody watching: `vibe run`, and every routine.

A job is one task given to the assistant in Agent mode, answered with the same
tools and the same tool loop as the chat window, with three differences:

  1. NOBODY CAN CONFIRM. Every tool behind the confirm gate — anything that
     writes, runs a command, or leaves the machine — is DECLINED, written to
     the job's log, and the model is told nobody could be asked. Confirmations
     for unattended runs go to the chat app once one is set up (step 4 of the
     StarNet parity plan); until then this is the whole policy. It never
     approves anything on its own.
  2. THE DESKTOP LAUNCHERS ASK TOO. desktop_open and play_music run without
     asking in the window, where the person pressed Enter a moment ago. Here
     they would be a window or a song at 3 a.m. on a screen nobody is
     watching, so they join the gate.
  3. ONE SPENDING JOB FOR THE WHOLE RUN. Every model round in it counts against
     one per-job limit — a routine's own `budget` if it has one, else
     vibe.env's — and the day limit as always.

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
import sys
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


class Gate:
    """The confirm gate for a job: every ask is written to the job's log.

    With no `ask` — nobody there — the answer is a recorded no. With one (a
    person at the terminal that ran `vibe run`) it is theirs.

    ⚠ THE SEAM FOR THE CHAT CHANNEL. When step 4 lands, an unattended run asks
    the person over Telegram/Discord/Slack here and waits for yes or no."""

    def __init__(self, job: str, ask=None):
        self.job = job
        self.ask = ask
        self.declined: list[str] = []

    def __call__(self, name: str, args: dict) -> bool:
        detail = json.dumps(args, ensure_ascii=False)
        if len(detail) > 400:
            detail = detail[:400] + "…"
        ok = bool(self.ask(name, args)) if self.ask else False
        jobs.event(self.job, "approved" if ok else "declined", f"{name} {detail}")
        if not ok:
            self.declined.append(name)
        return ok


def _toast(title: str, body: str):
    from vibe.notify import toast
    try:
        toast(title, body, timeout=10000)
    except Exception:
        pass


def run(task: str, *, routine: str = "", provider: str = "", model: str = "",
        mode: str = "", budget: float | None = None, job: str = "",
        notify: bool = True, confirm=None, out=None, agent: str = "") -> int:
    """Carry out one job. Prints the answer to `out`; returns an exit code.

    `confirm`, when given, is a person's yes/no for the tools that ask first;
    without it nobody is there and every one of them is declined.

    ⚠ ITS OWN PROCESS. This sets the backend and model for the process it runs
    in — never call it inside the window's engine."""
    out = out or sys.stdout
    member = None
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
             else f"crew {agent}" if agent else "job")
    jobs.create(job, task, routine=routine, provider=name,
                model=providers.model(name), mode=mode, agent=agent)

    if not providers.is_remote(name) and game_running():
        why = ("a game is running, and the local model is stopped for it — "
               "this run would have started it again")
        jobs.event(job, "skipped", why)
        jobs.finish(job, "skipped", error=why)
        print(f"skipped: {why}", file=out)
        return EXIT_OK

    if providers.is_remote(name):
        why = spend.over(job, budget)
        if why:
            jobs.event(job, "stopped", why)
            jobs.finish(job, "stopped", error=why)
            print(f"stopped: {why}", file=out)
            return EXIT_STOPPED

    # ⛔ STDOUT IS THE ANSWER. chibi's memory and voice modules print status
    # lines from wherever they are imported, and some from threads — so for
    # the whole run stdout IS stderr, and only the answer goes to `out`.
    real_stdout = sys.stdout
    sys.stdout = sys.stderr
    gate = Gate(job, confirm)
    text, status, error = "", "done", ""
    try:
        from vibe.llm import VibeModel
        m = VibeModel(member=member)
        m.mode = mode
        m.fixed_job = job
        m.job_cap = budget
        m.code_retry = False
        m.confirm_tool = gate
        if confirm is None:
            m.extra_confirm = set(DESKTOP_LAUNCHERS)
            m.declined_by = DECLINED_BY
        # chat() yields each tool record as a piece of its own, \x00-framed;
        # they go to the log, and only plain text is the answer. ⚠ THE ANSWER
        # IS THE LAST ROUND'S TEXT. Every round before a tool call narrates
        # ("I'll look in the folder…"), and the final reply says it again with
        # the result — a toast or a log that kept both reads twice. Everything
        # is kept only when the last round said nothing. A RETRY means the
        # text before it was a stalled attempt that the model then redid.
        everything, last = [], []
        for piece in m.chat(task):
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
                continue
            everything.append(piece)
            last.append(piece)
        text = "".join(last).strip() or "".join(everything).strip()
        if m.stop_reason:
            status, error = "stopped", m.stop_reason
            jobs.event(job, "stopped", m.stop_reason)
    except Exception as e:                        # noqa: BLE001
        status, error = "failed", f"{type(e).__name__}: {e}"
        jobs.event(job, "error", error)
    finally:
        sys.stdout = real_stdout

    jobs.finish(job, status, result=text, error=error)
    cost = spend.job_total(job)

    if text:
        print(text, file=out)
    if error and status != "done":
        print(f"\n[{status}: {error}]", file=out)
    if gate.declined:
        who = " — nobody to ask" if confirm is None else ""
        print(f"\n[{len(gate.declined)} action(s) declined{who}: "
              f"{', '.join(sorted(set(gate.declined)))}. "
              f"`vibe jobs show {job[:8]}` lists them]", file=out)

    if notify and not game_running():
        head = {"done": "done", "stopped": "stopped by its spending limit",
                "failed": "failed"}[status]
        title = f"vibe {label} {head}" + (f" — ${cost:.2f}" if cost >= 0.005 else "")
        body = (error if status == "failed" else text)[:240]
        if gate.declined:
            body += f"\n{len(gate.declined)} action(s) were declined."
        _toast(title, body)

    return {"done": EXIT_OK, "stopped": EXIT_STOPPED}.get(status, EXIT_FAILED)
