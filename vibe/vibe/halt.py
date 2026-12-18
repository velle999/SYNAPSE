"""E-STOP: stop every run, and start none until resumed.

One file says it is held (data_dir()/estop.json, so it outlasts a reboot).
While it is there:

  - every model loop stops at its next round (llm.py checks before each
    request), so a turn in the window or the REPL, a run, a crew member and a
    workflow step all stop; a run in a process of its own — `vibe run`, a
    routine, a chat task, a webhook's — is also sent SIGTERM, so it stops now
    rather than after the request it is waiting on;
  - no run starts: runner.run records it as not run, and says why. A routine
    turned on again is still held — the hold is checked where a run starts,
    not where it is scheduled;
  - the chat app answers a task with how to resume, a webhook answers 503,
    and the window and the REPL answer a line with the same.

Everyday requests that never reach a model (synsh's answers, opening a
folder) still work: they are the person's own, and instant.

Holding again while held sweeps again: whatever started since is stopped
too. `release()` — `vibe resume`, /resume, the window's Resume — ends it.
"""
from __future__ import annotations

import json
import os
import re
import signal
import time
from pathlib import Path

# What a stopped turn, a run not started and a run stopped say.
WHY = "E-STOP — everything is stopped until it is resumed"
STOPPED = "stopped by E-STOP"

_ESTOP = re.compile(r"^(e[- ]?stop|emergency stop|stop (everything|it all|all( of it)?|"
                    r"every(thing| run| task| job)|all (runs|tasks|jobs|work))|"
                    r"halt( everything)?)$")
_RESUME = re.compile(r"^(resume|resume (everything|work)|start (everything|work) again|"
                     r"carry on|release (the )?e[- ]?stop|end (the )?e[- ]?stop)$")


def path() -> Path:
    from vibe.store import data_dir
    return data_dir() / "estop.json"


def held() -> dict | None:
    """{"at": epoch, "by": who} while held, else None."""
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"at": 0, "by": ""}         # there, but unreadable: still held
    return d if isinstance(d, dict) else {"at": 0, "by": ""}


def why() -> str:
    """WHY while held, else ""."""
    return WHY if held() is not None else ""


def since() -> str:
    """'since Fri 14:02, from the phone', or '' when not held."""
    d = held()
    if d is None:
        return ""
    at = d.get("at") or 0
    when = time.strftime("%a %H:%M", time.localtime(at)) if at else ""
    by = str(d.get("by") or "")
    return ", ".join(x for x in (f"since {when}" if when else "", f"from {by}" if by else "") if x)


def asked(text: str) -> str:
    """"estop" for a line that asks for one ("stop everything", "e-stop"),
    "resume" for one that ends it — only while held, as "resume" alone could
    mean something else — and "" for any other line."""
    line = re.sub(r"[\s.!]+$", "", " ".join((text or "").lower().split()))
    line = line.lstrip("/")
    if _ESTOP.match(line):
        return "estop"
    if _RESUME.match(line) and held() is not None:
        return "resume"
    return ""


def _runner_args(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError, TypeError):
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def is_runner(pid) -> bool:
    """Whether `pid` is a process that exists to carry out one run — `vibe
    run`, `vibe channel job`, `vibe hook job`, `vibe flow run` — and so may
    be stopped whole. ⛔ NEVER the window's engine or a REPL: a turn there
    records its crew's jobs under ITS pid, and is stopped by its own loop."""
    args = _runner_args(pid)
    for i, a in enumerate(args):
        if os.path.basename(a) in ("vibe", "main.py"):
            verb, sub = (args[i + 1:i + 3] + ["", ""])[:2]
            return (verb == "run" or (verb in ("channel", "hook") and sub == "job")
                    or (verb in ("flow", "flows") and sub == "run"))
    return False


def describe(r) -> str:
    """One run, as a line: who, and the start of its task."""
    from vibe import jobs
    who = (f"routine {r['routine']}" if r["routine"]
           else f"@{r['agent']}" if r["agent"]
           else f"workflow {r['flow']}" if r["flow"]
           else "webhook " + r["origin"][5:] if (r["origin"] or "").startswith("hook:")
           else "task")
    task = " ".join((r["task"] or "").split())
    if len(task) > 60:
        task = task[:59] + "…"
    return f"{jobs.short(r['id'])}  {who}: {task}"


def stop_running() -> list[str]:
    """SIGTERM every run going now in a process of its own; each, described."""
    from vibe import jobs
    out = []
    for r in jobs.recent(500):
        if "." in r["id"] or jobs.state(r) != "running":
            continue
        pid = r["pid"]
        if not pid or int(pid) == os.getpid() or not is_runner(pid):
            continue
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            continue
        out.append(describe(r))
    return out


def hold(by: str = "") -> list[str]:
    """E-STOP: held from now, and every run going stopped — again, if it was
    held already. Returns what was stopped."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if held() is None:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": int(time.time()), "by": by}), encoding="utf-8")
        os.replace(tmp, p)
    return stop_running()


def release() -> bool:
    """End it. False when it was not held."""
    try:
        path().unlink()
        return True
    except FileNotFoundError:
        return False


def said_estop(stopped: list[str], how: str) -> str:
    """What an E-STOP says back: what it stopped, and how to resume (`how`:
    "`vibe resume`", "/resume", "Resume")."""
    head = f"E-STOP: everything is stopped, and nothing new starts until you resume — {how}."
    if stopped:
        return head + "\nStopped:\n" + "\n".join(f"  {s}" for s in stopped)
    return head + "\nNo run was going on its own; a turn in progress stops at its next step."


def said_resume(was: bool) -> str:
    return ("Resumed: runs, routines, webhooks and the chat app start work again." if was
            else "Nothing was stopped.")


def said_held(how: str) -> str:
    """The answer to a task while held."""
    s = since()
    return (f"Everything is stopped (E-STOP{', ' + s if s else ''}), so that was not "
            f"started. To start work again: {how}.")


USAGE = """usage: vibe estop     stop every run now, and start none until `vibe resume`
       vibe resume    start work again
       vibe estop status

E-STOP stops routines, webhooks' runs, chat-app tasks, `vibe run`, the crew
and workflows, and a turn in the window at its next step. While it holds, no
run starts — a routine turned on again included. "stop everything" typed in
the window, at the prompt or to the chat app's bot does the same; /resume or
"resume" ends it."""


def verb_estop(argv: list[str]) -> int:
    if argv[:1] == ["status"]:
        print(f"E-STOP: everything is stopped ({since() or 'held'}) — `vibe resume` starts work again"
              if held() is not None else "not stopped — runs start as usual")
        return 0
    if argv:
        print(USAGE)
        return 2
    print(said_estop(hold("the terminal"), "`vibe resume`"))
    return 0


def verb_resume(argv: list[str]) -> int:
    if argv:
        print(USAGE)
        return 2
    print(said_resume(release()))
    return 0
