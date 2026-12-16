"""allow.py — what a routine (or `vibe run --allow`) may do without asking.

An unattended run asks every tool behind the confirm gate over the chat app,
and with no chat app declines it (vibe/runner.py). A routine that has to write
its summary somewhere, or run one command every morning, would then never do
its job on a machine with no chat app paired. Its ALLOW LIST names exactly
what it may do on its own:

    write_file                 the whole tool, any arguments
    bash:git -C ~/notes pull   this one command, exactly
    bash:ls *                  this command with any arguments after it
    write_file:~/notes         a write inside this folder (or to this file)
    edit_file:~/notes          …an edit there
    move_file:~/Downloads      …a move with BOTH ends there
    desktop_action:screenshot  this one action
    desktop_setting:wallpaper  this one setting
    mcp:github                 every tool of that MCP server
    mcp__github__list_issues   one MCP tool

Everything else still asks — or is declined — exactly as before. An allowed
call is written to the job's log as `allowed`, with the rule that let it.

⛔ A COMMAND RULE NEVER MATCHES A LINE THAT CAN DO TWO THINGS. A command with
; & | ` $ ( ) < > or a line break in it matches no `bash:` rule, whatever the
rule says: `bash:ls *` must not allow `ls; rm -rf ~`. And `bash:CMD *` allows
ANY arguments — `git *` allows `git -c core.sshCommand=…` — so the exact form
is the one to reach for.

⛔ A PATH RULE COMPARES REAL PATHS. Both sides are resolved through every
symlink first, so a link inside the allowed folder that points out of it is
outside it.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os

# What makes one command line into more than one command, a substitution or
# a redirection. A line containing any of them matches no command rule.
_SHELL_CONTROL = set(";&|`$()<>\n\r")

_PATH_TOOLS = {"write_file": ("path",), "edit_file": ("path",),
               "move_file": ("source", "dest")}
_NAMED = {"desktop_action": "action", "desktop_setting": "key"}


class AllowError(ValueError):
    pass


def gated() -> set[str]:
    """The tools that ask first anywhere a run can be: the window's own gated
    tools and the desktop launchers an unattended run adds."""
    from vibe.llm import VibeModel
    from vibe.runner import DESKTOP_LAUNCHERS
    return set(VibeModel._CONFIRM_TOOLS) | set(DESKTOP_LAUNCHERS)


def _norm(cmd: str) -> str:
    return " ".join(cmd.split())


def parse(rules) -> list[str]:
    """Check a list of rules (or one comma-separated string) and return it
    tidied. Raises AllowError naming the first rule that is not one."""
    if rules is None:
        return []
    if isinstance(rules, str):
        rules = [r for r in rules.split(",")]
    out = []
    names = None
    for raw in rules:
        r = str(raw).strip()
        if not r:
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in r) or len(r) > 300:
            raise AllowError(f"an allow rule is one line of at most 300 characters: {r!r}")
        if r.startswith("mcp__"):
            out.append(r)
            continue
        tool, colon, scope = r.partition(":")
        tool = tool.strip()
        scope = scope.strip()
        if tool == "mcp":
            from vibe import mcp_host
            try:
                mcp_host.check_name(scope)
            except mcp_host.MCPConfigError:
                raise AllowError(f"mcp:SERVER names one MCP server: {r!r}") from None
            out.append(f"mcp:{scope}")
            continue
        if names is None:
            names = gated()
        if tool not in names:
            raise AllowError(
                f"{tool!r} is not a tool that asks first, so there is nothing to "
                f"allow — the ones that ask: {', '.join(sorted(names))}, "
                f"mcp:SERVER and MCP tool names")
        if not colon:
            out.append(tool)
            continue
        if not scope:
            raise AllowError(f"{r!r} says what it allows after the colon")
        if tool == "bash":
            body = scope[:-2] if scope.endswith(" *") else scope
            if any(c in _SHELL_CONTROL for c in body) or not body.strip():
                raise AllowError(
                    f"a command rule is one plain command, with none of "
                    f"; & | ` $ ( ) < > in it: {r!r}")
            out.append(f"bash:{_norm(body)}" + (" *" if scope.endswith(" *") else ""))
        elif tool in _PATH_TOOLS:
            if not os.path.isabs(os.path.expanduser(scope)):
                raise AllowError(f"a path rule names a full path (/… or ~/…): {r!r}")
            out.append(f"{tool}:{scope}")
        elif tool in _NAMED:
            out.append(f"{tool}:{scope}")
        else:
            raise AllowError(f"{tool} is allowed whole or not at all — "
                             f"write just {tool!r}")
    return list(dict.fromkeys(out))


def _inside(path, root: str) -> bool:
    if not isinstance(path, str) or not path:
        return False
    p = os.path.realpath(os.path.expanduser(path))
    r = os.path.realpath(os.path.expanduser(root))
    return p == r or p.startswith(r.rstrip("/") + "/")


def _command_ok(rule_body: str, any_args: bool, cmd) -> bool:
    if not isinstance(cmd, str) or any(c in _SHELL_CONTROL for c in cmd):
        return False
    c = _norm(cmd)
    if c == rule_body:
        return True
    return any_args and c.startswith(rule_body + " ")


def _mcp_server(name: str) -> str:
    """The real server behind an exposed MCP tool name — a long or odd name
    is cut and tagged, so its prefix is not always the server's name."""
    if not name.startswith("mcp__"):
        return ""
    from vibe import mcp_host
    try:
        return mcp_host.host().lookup(name)[0]
    except Exception:                               # noqa: BLE001
        return mcp_host.server_of(name)


def permits(rules, name: str, args: dict) -> str:
    """The rule in `rules` that lets `name(args)` run without asking, or ""."""
    if not rules:
        return ""
    args = args if isinstance(args, dict) else {}
    for r in rules:
        if r == name:
            return r
        if r.startswith("mcp:") and _mcp_server(name) == r[4:]:
            return r
        tool, colon, scope = r.partition(":")
        if not colon or tool != name or r.startswith("mcp__"):
            continue
        if tool == "bash":
            any_args = scope.endswith(" *")
            if _command_ok(scope[:-2] if any_args else scope, any_args,
                           args.get("command")):
                return r
        elif tool in _PATH_TOOLS:
            if all(_inside(args.get(k), scope) for k in _PATH_TOOLS[tool]):
                return r
        elif tool in _NAMED:
            if str(args.get(_NAMED[tool], "")).strip() == scope:
                return r
    return ""
