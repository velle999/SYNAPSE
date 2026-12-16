"""routines.py — a task the assistant carries out on a schedule.

A routine is a name, a schedule, a task, and optionally its own provider,
model, mode and spending budget — or a member of the crew to do it — and an
allow list: what it may do without asking anyone (vibe/allow.py). It is kept as one JSON file per routine in
~/.config/synui/ai/routines/, which is the whole truth about it; the systemd
timer that fires it is GENERATED from that file and can be rebuilt from it at
any time (`vibe routine sync`).

    ~/.config/synui/ai/routines/<name>.json             the routine
    ~/.config/systemd/user/vibe-routine-<name>.timer    generated from it
    /usr/lib/systemd/user/vibe-routine@.service         shipped: vibe run --routine %i

⛔ NOTHING FROM A ROUTINE REACHES A UNIT FILE UNCHECKED. The name is
[a-z0-9_-] and becomes part of a unit name; the schedule is written as
OnCalendar= and must parse with `systemd-analyze calendar` and contain no
control character — a newline in it would be a second directive in the
person's own unit. The task never goes into a unit at all: the service reads
it from the JSON at run time.

⚠ USER TIMERS RUN WHILE THE USER'S SYSTEMD DOES. That is while somebody is
logged in, unless lingering is on — `vibe routine linger on`, which is
`loginctl enable-linger` for the person's own account (polkit's
set-self-linger, allowed without a password). Off unless they turn it on. Persistent=true
runs a routine missed while the machine was off or nobody was logged in once,
at the next chance — so "every morning at 7" still happens on a morning the
machine was switched on at 9.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
FIELDS = ("name", "schedule", "task", "provider", "model", "mode", "budget",
          "enabled", "agent", "flow", "allow")


class RoutineError(ValueError):
    pass


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def routines_dir() -> Path:
    return _config_home() / "synui" / "ai" / "routines"


def units_dir() -> Path:
    """Where systemd --user reads a person's own units."""
    return _config_home() / "systemd" / "user"


def timer_name(name: str) -> str:
    return f"vibe-routine-{name}.timer"


def service_name(name: str) -> str:
    return f"vibe-routine@{name}.service"


def check_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise RoutineError(f"a routine name is 1-40 of a-z 0-9 _ - "
                           f"(starting with a letter or digit): {name!r}")
    return name


def calendar(schedule: str) -> str:
    """The next time `schedule` fires, as systemd prints it — or a
    RoutineError saying why systemd will not take it."""
    if not schedule or len(schedule) > 120 or any(
            ord(c) < 32 or ord(c) == 127 for c in schedule):
        raise RoutineError("a schedule is one line of at most 120 characters")
    exe = shutil.which("systemd-analyze")
    if not exe:
        raise RoutineError("systemd-analyze is not installed, so the schedule "
                           "cannot be checked")
    r = subprocess.run([exe, "calendar", schedule], capture_output=True,
                       text=True, env={**os.environ, "LC_ALL": "C"}, timeout=20)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise RoutineError(f"not a schedule systemd understands: {schedule!r}"
                           + (f" ({msg[-1]})" if msg else "")
                           + " — e.g. daily, hourly, '07:30', "
                             "'Mon..Fri 08:00', '*:0/30', 'Sun 21:00'")
    for line in r.stdout.splitlines():
        k, _, v = line.strip().partition(":")
        if k == "Next elapse":
            return v.strip()
    return ""


def _path(name: str) -> Path:
    return routines_dir() / f"{check_name(name)}.json"


def load(name: str) -> dict:
    p = _path(name)
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RoutineError(f"no routine called {name}") from None
    except (OSError, ValueError) as e:
        raise RoutineError(f"{p}: {e}") from None
    r["name"] = name
    return r


def all_routines() -> list[dict]:
    out = []
    d = routines_dir()
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        if NAME_RE.match(p.stem):
            try:
                out.append(load(p.stem))
            except RoutineError:
                out.append({"name": p.stem, "broken": True})
    return out


def save(r: dict) -> None:
    from vibe import modes, providers
    check_name(r["name"])
    calendar(r["schedule"])
    if not (r.get("task") or "").strip():
        raise RoutineError("a routine needs a task")
    if r.get("provider") and not providers.resolve(r["provider"]):
        raise RoutineError(f"no such provider: {r['provider']}")
    if r.get("provider"):
        r["provider"] = providers.resolve(r["provider"])
    if r.get("model") and not providers.model_ok(r["model"]):
        raise RoutineError(f"not a model id: {r['model']!r}")
    if r.get("agent"):
        from vibe import crew
        if crew.load(r["agent"]) is None:
            raise RoutineError(f"nobody on the crew is called {r['agent']!r} — "
                               f"`vibe crew` lists them")
    if r.get("flow"):
        from vibe import flows
        if r.get("agent"):
            raise RoutineError("a routine goes to a member (--agent) or a flow "
                               "(--flow), not both")
        if flows.load(r["flow"]) is None:
            raise RoutineError(f"there is no flow called {r['flow']!r} — "
                               f"`vibe flow` lists them")
    if "allow" in r:
        from vibe import allow
        try:
            r["allow"] = allow.parse(r["allow"])
        except allow.AllowError as e:
            raise RoutineError(str(e)) from None
        if not r["allow"]:
            del r["allow"]
    if r.get("mode") and r["mode"] not in modes.MODES:
        raise RoutineError(f"mode is one of {', '.join(modes.MODES)}")
    if r.get("budget") is not None:
        b = float(r["budget"])
        if b < 0:
            raise RoutineError("a budget is zero or more dollars")
        r["budget"] = b
    data = {k: r[k] for k in FIELDS if k in r and k != "name"}
    d = routines_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{r['name']}.json.tmp"
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    tmp.replace(_path(r["name"]))


def timer_text(r: dict) -> str:
    calendar(r["schedule"])          # ⛔ checked again at the point of writing
    return (
        "# Generated by `vibe routine` from\n"
        f"# ~/.config/synui/ai/routines/{r['name']}.json — edit the routine,\n"
        "# not this file: `vibe routine sync` rewrites it.\n"
        "[Unit]\n"
        f"Description=vibe routine {r['name']}\n"
        "Documentation=https://github.com/velle999/SYNAPSE/wiki/Vibe\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={r['schedule']}\n"
        "Persistent=true\n"
        f"Unit={service_name(r['name'])}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


# ── systemctl --user ────────────────────────────────────────────────────────

def _systemctl(*args) -> tuple[int, str]:
    exe = shutil.which("systemctl")
    if not exe:
        return 127, "systemctl is not installed"
    try:
        r = subprocess.run([exe, "--user", *args], capture_output=True, text=True,
                           env={**os.environ, "LC_ALL": "C"}, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return r.returncode, (r.stderr or r.stdout).strip()


def install(r: dict) -> str:
    """Write the routine's timer and turn it on or off to match `enabled`.
    Returns "" or what systemd said when it refused."""
    d = units_dir()
    d.mkdir(parents=True, exist_ok=True)
    unit = d / timer_name(r["name"])
    tmp = d / f".{timer_name(r['name'])}.tmp"
    tmp.write_text(timer_text(r), encoding="utf-8")
    tmp.replace(unit)
    rc, msg = _systemctl("daemon-reload")
    if rc != 0:
        return msg
    if r.get("enabled", True):
        rc, msg = _systemctl("enable", "--now", timer_name(r["name"]))
    else:
        rc, msg = _systemctl("disable", "--now", timer_name(r["name"]))
    return "" if rc == 0 else msg


def uninstall(name: str) -> str:
    _systemctl("disable", "--now", timer_name(name))
    try:
        (units_dir() / timer_name(name)).unlink()
    except FileNotFoundError:
        pass
    rc, msg = _systemctl("daemon-reload")
    return "" if rc == 0 else msg


def remove(name: str) -> str:
    load(name)
    why = uninstall(name)
    _path(name).unlink()
    return why


def orphans() -> list[str]:
    """Timers whose routine file is gone — removed by hand, most likely."""
    d = units_dir()
    if not d.is_dir():
        return []
    have = {r["name"] for r in all_routines()}
    out = []
    for p in sorted(d.glob("vibe-routine-*.timer")):
        name = p.name[len("vibe-routine-"):-len(".timer")]
        if name not in have:
            out.append(name)
    return out


def sync() -> list[str]:
    """Rebuild every timer from its routine, and take away the timers of
    routines that are gone. Returns one line per problem."""
    problems = []
    for r in all_routines():
        if r.get("broken"):
            problems.append(f"{r['name']}: its file does not read — fix or remove it")
            continue
        try:
            why = install(r)
        except RoutineError as e:
            why = str(e)
        if why:
            problems.append(f"{r['name']}: {why}")
    for name in orphans():
        uninstall(name)
    return problems


# ── lingering: routines while nobody is logged in ───────────────────────────

LINGER_DIR = Path("/var/lib/systemd/linger")


def linger() -> bool:
    """True when this account's systemd runs without anybody logged in.
    logind keeps one empty file per lingering user in LINGER_DIR."""
    import pwd
    try:
        return (LINGER_DIR / pwd.getpwuid(os.getuid()).pw_name).exists()
    except (KeyError, OSError):
        return False


def set_linger(on: bool) -> str:
    """Turn lingering on or off for this account. Returns "" or why not.

    ⚠ --no-ask-password: polkit lets a user change their OWN lingering
    without a password, and where a site has made it ask, this must fail in a
    sentence rather than wait on a prompt nobody sees."""
    exe = shutil.which("loginctl")
    if not exe:
        return "loginctl is not installed"
    try:
        r = subprocess.run([exe, "--no-ask-password",
                            "enable-linger" if on else "disable-linger"],
                           capture_output=True, text=True, timeout=30,
                           env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)
    if r.returncode != 0:
        return (r.stderr or r.stdout).strip() or f"loginctl exited {r.returncode}"
    return ""
