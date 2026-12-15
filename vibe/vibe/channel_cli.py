"""channel_cli.py — `vibe channel`: connect the chat app, pair an account, and
the two verbs the service and its jobs run.

Plain print() throughout, like routine_cli: the window runs `/channel` through
serve.py's slash table with stdout captured. `serve` and `job` are refused
there — each is a process of its own, never the window's engine.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import io
import re
import sys

from vibe import channel
from vibe.routine_cli import _opts
from vibe.routines import RoutineError

SERVICE = "vibe-channel.service"

USAGE = """usage: vibe channel                         the chat app: the bot, who is paired, the listener
       vibe channel add telegram [TOKEN|-]  connect a Telegram bot (prompts for its token)
       vibe channel pair                    a new one-time code that pairs an account
       vibe channel set [--reports all|failures|none] [--wait MINUTES]
       vibe channel test                    send a message to every paired account
       vibe channel unpair                  forget every paired account
       vibe channel rm                      disconnect: forget the bot, its token and owners

Make the bot with @BotFather in Telegram (/newbot); it gives you the token.
--reports: which routine results are sent to the chat (all). --wait: how long
a question waits for Allow or Decline before it is a no (10 minutes)."""

# A Telegram token is <bot id>:<35 characters>.
_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")


def _systemctl(*args) -> tuple[int, str]:
    from vibe import routines
    return routines._systemctl(*args)


def _pair_lines(bot: str, code: str) -> list[str]:
    bot = bot.lstrip("@")
    return [f"to pair your account, send this to @{bot} in Telegram within "
            f"{channel.PAIR_SECONDS // 60} minutes:",
            f"    /pair {code}",
            f"or open https://t.me/{bot}?start={code} on the phone"]


def _status() -> int:
    c = channel.load()
    k = channel.kind(c)
    if not k:
        print("no chat app — `vibe channel add telegram` connects a Telegram bot "
              "(make one with @BotFather)")
        return 0
    from vibe import secrets
    where = secrets.where(k)
    print(f"{k:<10}@{str(c.get('bot', '?')).lstrip('@')}   token: {where}")
    own = channel.owners(c)
    if own:
        for o in own:
            print(f"paired    {o.get('name') or '?'} ({o['id']})")
    else:
        print("paired    nobody — `vibe channel pair` makes a code")
    left = channel.pairing_left(c)
    if left:
        print(f"code      waiting, {max(1, left // 60)} min left")
    live = channel.ping()
    if live is not None:
        extra = []
        if live.get("running"):
            extra.append(f"{live['running']} task(s) running")
        if live.get("waiting"):
            extra.append(f"{live['waiting']} question(s) waiting")
        print("listener  running" + (f" — {', '.join(extra)}" if extra else ""))
    else:
        rc, state = _systemctl("is-active", SERVICE)
        print(f"listener  not running ({state or 'inactive'}) — "
              f"`systemctl --user start {SERVICE}`")
    print(f"questions wait {channel.wait_minutes(c)} min; routine results sent: "
          f"{channel.reports(c)}")
    if where == "not set":
        print("⚠ the token is gone — `vibe channel add telegram` again")
    return 0


def _read_token(arg: str, window: bool) -> str:
    if arg == "-":
        return sys.stdin.readline().strip()
    if arg:
        if not window:
            print("warning: a token on the command line is in your shell history "
                  "and was visible in `ps`. `vibe channel add telegram` prompts "
                  "instead, and `… telegram -` reads stdin.")
        return arg.strip()
    if window or not sys.stdin.isatty():
        return ""
    import getpass
    return getpass.getpass("Telegram bot token from @BotFather (not echoed): ").strip()


def _add(rest: list[str], window: bool) -> int:
    if not rest or rest[0] not in channel.KINDS:
        print(f"which app? {', '.join(channel.KINDS)} — `vibe channel add telegram`")
        return 2
    k = rest[0]
    tok = _read_token(rest[1] if len(rest) > 1 else "", window)
    if not tok:
        print("no token given — make a bot with @BotFather in Telegram (/newbot), "
              "then " + ("`/channel add telegram <token>`" if window
                         else "`vibe channel add telegram`"))
        return 2
    if not _TOKEN_RE.match(tok):
        print("that does not look like a bot token (it is digits, a colon, then "
              "about 35 letters, digits, - and _)")
        return 2
    from vibe.telegram import TelegramError
    t = channel.transport(k, tok)
    try:
        bot = t.me()
    except TelegramError as e:
        print(f"Telegram did not accept it: {e}")
        return 1
    from vibe import secrets
    try:
        where = secrets.put(k, tok)
    except OSError as e:
        print(f"cannot store the token: {e}")
        return 1
    c = channel.load()
    c["kind"], c["bot"] = k, bot
    channel.save(c)
    print(f"connected @{bot} — token stored in the "
          + ("keyring" if where == "keyring" else "file ~/.config/synui/ai/telegram.key (0600)"))
    rc, msg = _systemctl("enable", SERVICE)
    if rc == 0:
        rc, msg = _systemctl("restart", SERVICE)
    if rc != 0:
        print(f"⚠ the listener did not start: {msg}")
    own = channel.owners(c)
    if own:
        print(f"paired already: {', '.join(o.get('name') or str(o['id']) for o in own)}"
              f" — `vibe channel pair` adds another account")
        return 0 if rc == 0 else 1
    for line in _pair_lines(bot, channel.new_code()):
        print(line)
    return 0 if rc == 0 else 1


def _pair() -> int:
    c = channel.load()
    if not channel.kind(c):
        print("no chat app yet — `vibe channel add telegram`")
        return 1
    for line in _pair_lines(str(c.get("bot", "")), channel.new_code()):
        print(line)
    if channel.ping() is None:
        print(f"⚠ the listener is not running, so nothing will hear it — "
              f"`systemctl --user start {SERVICE}`")
    return 0


def _set(opt: dict) -> int:
    c = channel.load()
    if not channel.kind(c):
        print("no chat app yet — `vibe channel add telegram`")
        return 1
    if not opt:
        print(USAGE)
        return 2
    if "reports" in opt:
        if opt["reports"] not in channel.REPORTS:
            raise RoutineError(f"--reports is one of {', '.join(channel.REPORTS)}")
        c["reports"] = opt["reports"]
    if "wait" in opt:
        try:
            w = int(opt["wait"])
        except ValueError:
            raise RoutineError("--wait is whole minutes") from None
        if not 1 <= w <= channel.WAIT_MAX:
            raise RoutineError(f"--wait is 1 to {channel.WAIT_MAX} minutes")
        c["wait"] = w
    channel.save(c)
    print(f"questions wait {channel.wait_minutes(c)} min; routine results sent: "
          f"{channel.reports(c)}")
    return 0


def _test() -> int:
    if not channel.owners():
        print("nobody is paired — `vibe channel pair`")
        return 1
    why = channel.say("vibe here: this desktop can reach you. Send a task, or /help.")
    print(f"not sent: {why}" if why else "sent")
    return 1 if why else 0


def _unpair() -> int:
    c = channel.load()
    n = len(channel.owners(c))
    c["owners"] = []
    c.pop("pairing", None)
    channel.save(c)
    print(f"forgot {n} paired account(s)" if n else "nobody was paired")
    return 0


def _rm() -> int:
    c = channel.load()
    k = channel.kind(c) or "telegram"
    from vibe import secrets
    secrets.clear(k)
    try:
        channel.config_path().unlink()
    except OSError:
        pass
    rc, msg = _systemctl("disable", "--now", SERVICE)
    print("disconnected — the token and the paired accounts are gone"
          + (f" (systemd said: {msg})" if rc != 0 and msg else ""))
    return 0


def run_job(job: str) -> int:
    """`vibe channel job <id>`: one task from the chat, in its own process.
    The daemon wrote the task to the spool and started this; it answers in
    the chat itself."""
    from vibe import jobs, runner
    d = channel.spool_take(job)
    if d is None:
        print(f"vibe channel job: no task waiting for {job}", file=sys.stderr)
        return 1
    chat, msg = int(d.get("chat") or 0), int(d.get("msg") or 0)
    history = []
    for prev in d.get("history") or []:
        j = jobs.get(str(prev))
        if j is not None and j["status"] == "done" and j["result"]:
            history.append((j["task"], j["result"]))
    asker = channel.Asker(job, "this task", chat=chat, reply_to=msg)
    rc = runner.run(str(d.get("task", "")), job=job, agent=str(d.get("agent") or ""),
                    notify=False, asker=asker, history=history, origin="chat",
                    out=io.StringIO())
    why = channel.say(channel.reply_for(job), chat=chat, reply_to=msg)
    if why:
        print(f"vibe channel job: the answer was not sent: {why}", file=sys.stderr)
        jobs.event(job, "error", f"the answer was not sent to the chat app: {why}")
    return rc


def verb_channel(argv: list[str], window: bool = False) -> int:
    try:
        pos, opt = _opts(argv, {"reports", "wait"}, set())
        if not pos or pos[0] in ("status", "show"):
            return _status()
        sub, rest = pos[0], pos[1:]
        if sub in ("serve", "job") and window:
            print(f"`vibe channel {sub}` runs on its own, not in the window")
            return 2
        if sub == "add":
            return _add(rest, window)
        if sub == "pair":
            return _pair()
        if sub == "set":
            return _set(opt)
        if sub == "test":
            return _test()
        if sub == "unpair":
            return _unpair()
        if sub in ("rm", "remove"):
            return _rm()
        if sub == "serve":
            from vibe import channeld
            return channeld.serve()
        if sub == "job" and len(rest) == 1:
            return run_job(rest[0])
        print(USAGE)
        return 2
    except (RoutineError, channel.ChannelError) as e:
        print(f"vibe channel: {e}")
        return 2


def verb_channel_window(argv: list[str]) -> int:
    return verb_channel(argv, window=True)
