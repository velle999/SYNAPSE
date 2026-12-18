"""What an ask says, and how long it waits.

A tool that writes a file, runs a command or acts on the desktop asks first —
the confirmation gate. `wants()` is the ask in words, the way a person would
say it ("Replace notes/todo.md (42 lines)"), shown above the tool's own name
and arguments; WINDOW_SECONDS is how long the chat window waits before the
answer is no. The window counts it down (StarNet 0.16.0: "an ask waiting on
you says what it wants and counts down to when it is denied").
"""
from __future__ import annotations

import os

# ⚠ AND THEN IT IS NO. A window closed mid-question would otherwise leave the
# turn parked for ever, holding the turn lock; nobody there to say yes is a no.
WINDOW_SECONDS = 300


def _one(v, n: int = 80) -> str:
    t = " ".join(str(v or "").split())
    return t if len(t) <= n else t[:n - 1] + "…"


def _home(path: str) -> str:
    p = str(path or "")
    h = os.path.expanduser("~")
    return "~" + p[len(h):] if h != "/" and (p == h or p.startswith(h + "/")) else p


def _lines(text) -> str:
    n = str(text or "").count("\n") + (1 if text and not str(text).endswith("\n") else 0)
    return f"{n} line{'' if n == 1 else 's'}"


def wants(name: str, args: dict | None) -> str:
    """The ask in a sentence: what it does, to what."""
    a = args if isinstance(args, dict) else {}
    if name == "bash":
        return f"Run a command: {_one(a.get('command'), 120)}"
    if name == "write_file":
        path = str(a.get("path") or "")
        try:
            there = bool(path) and os.path.exists(os.path.expanduser(path))
        except (OSError, ValueError):
            there = False
        return (f"{'Replace' if there else 'Create'} {_one(_home(path))}"
                + (f" ({_lines(a.get('content'))})" if "content" in a else ""))
    if name == "edit_file":
        return (f"Edit {_one(_home(a.get('path')))}"
                + (f": change {_lines(a.get('old_string'))} to {_lines(a.get('new_string'))}"
                   if "old_string" in a and "new_string" in a else ""))
    if name == "move_file":
        return f"Move {_one(_home(a.get('source')), 60)} to {_one(_home(a.get('dest')), 60)}"
    if name == "desktop_setting":
        return f"Change a setting: {_one(a.get('key'), 50)} to {_one(a.get('value'), 50)}"
    if name == "desktop_action":
        arg = _one(a.get("arg"), 60)
        return f"On the desktop: {_one(a.get('action'), 40)}" + (f" {arg}" if arg else "")
    if name == "desktop_open":
        return f"Open {_one(a.get('target'))}"
    if name == "play_music":
        return f"Play music: {_one(a.get('query'))}"
    if name == "todo_add":
        return f"Add a to-do: {_one(a.get('content'))}"
    if name == "todo_complete":
        return f"Tick off to-do {_one(a.get('id'), 20)}"
    if name == "habit_check":
        return f"Check off habit {_one(a.get('id'), 20)}"
    if name == "pomodoro_start":
        mins = a.get("minutes")
        return (f"Start a focus timer{f' of {mins} min' if mins else ''}"
                + (f": {_one(a.get('task'), 60)}" if a.get("task") else ""))
    if name == "pomodoro_stop":
        return "Stop the focus timer"
    if name.startswith("mcp__"):
        server, _, tool = name[len("mcp__"):].partition("__")
        return f"Use {_one(tool, 40) or name} from the MCP server {_one(server, 40)}"
    return f"Use {name}" + (f": {_one(' '.join(f'{k}={v}' for k, v in a.items()), 100)}" if a else "")


def clock(seconds: float) -> str:
    """4:32, or 0:07 — how long an ask has left."""
    s = max(0, int(seconds))
    return f"{s // 60}:{s % 60:02d}"
