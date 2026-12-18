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

USAGE = """usage: vibe channel                          the chat app: the bot, who is paired, the listener
       vibe channel add telegram [TOKEN|-]   connect a Telegram bot (prompts for its token)
       vibe channel add discord [TOKEN|-]    connect a Discord bot (prompts for its token)
       vibe channel add slack [BOT APP|-]    connect a Slack app (prompts for its two tokens)
       vibe channel manifest slack           the Slack app's manifest, to paste into Slack
       vibe channel pair                     a new one-time code that pairs an account
       vibe channel set [--reports all|failures|none] [--wait MINUTES]
       vibe channel test                     send a message to every paired account
       vibe channel unpair                   forget every paired account
       vibe channel rm                       disconnect: forget the bot, its tokens and owners

One chat app at a time: adding another replaces the one before, and its
paired accounts with it. Discord and Slack need python-websockets.
--reports: which routine results are sent to the chat (all). --wait: how long
a question waits for Allow or Decline before it is a no (10 minutes)."""

# Where each app's bot comes from — printed when `add` has no token.
HOW = {
    "telegram": ["make a bot with @BotFather in Telegram (/newbot); it gives you the token"],
    "discord": [
        "make a bot at https://discord.com/developers/applications:",
        "  New Application, then Bot ▸ Reset Token, and copy the token.",
        "  No privileged intents are needed: vibe reads only its own direct messages."],
    "slack": [
        "make the app at https://api.slack.com/apps:",
        "  Create New App ▸ From a manifest, pick the workspace, and paste what",
        "  `vibe channel manifest slack` prints. Then:",
        "  Install App ▸ Install to Workspace, and copy the Bot User OAuth Token (xoxb-…);",
        "  Basic Information ▸ App-Level Tokens ▸ Generate Token and Scopes, add the",
        "  scope connections:write, and copy that token (xapp-…)."],
}

# A Telegram token is <bot id>:<35 characters>; Discord's is three dotted
# base64 runs; Slack's start with what they are.
_TOKEN_RE = {
    "telegram": re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$"),
    "discord": re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{20,}$"),
    "slack": re.compile(r"^xoxb-[A-Za-z0-9-]{20,}$"),
    channel.SLACK_APP: re.compile(r"^xapp-[A-Za-z0-9-]{20,}$"),
}
_SHAPE = {
    "telegram": "digits, a colon, then about 35 letters, digits, - and _",
    "discord": "three runs of letters and digits joined by dots",
    "slack": "xoxb- and then letters, digits and dashes",
    channel.SLACK_APP: "xapp- and then letters, digits and dashes",
}


def _systemctl(*args) -> tuple[int, str]:
    from vibe import routines
    return routines._systemctl(*args)


def _pair_lines(c: dict, code: str) -> list[str]:
    k = channel.kind(c)
    bot = str(c.get("bot", "")).lstrip("@")
    mins = channel.PAIR_SECONDS // 60
    if k == "discord":
        out = []
        if c.get("invite"):
            out += ["Discord opens a direct message with a bot only when you share a",
                    "server with it — add it to one you are in (a server of your own will do):",
                    f"    {c['invite']}"]
        return out + [f"to pair your account, send @{bot} this in a direct message "
                      f"within {mins} minutes:", f"    /pair {code}"]
    if k == "slack":
        return [f"to pair your account, type this in Slack within {mins} minutes "
                f"(in @{bot}'s Messages tab, or any message box):",
                f"    /vibe pair {code}"]
    return [f"to pair your account, send this to @{bot} in Telegram within "
            f"{mins} minutes:",
            f"    /pair {code}",
            f"or open https://t.me/{bot}?start={code} on the phone"]


def _status() -> int:
    c = channel.load()
    k = channel.kind(c)
    if not k:
        print("no chat app — `vibe channel add telegram`, `… discord` or `… slack` "
              "connects one")
        return 0
    from vibe import secrets
    where = secrets.where(k)
    tokens = f"token: {where}"
    if k == "slack":
        app_where = secrets.where(channel.SLACK_APP)
        tokens = f"bot token: {where}, app token: {app_where}"
        if app_where == "not set":
            where = "not set"
    print(f"{k:<10}@{str(c.get('bot', '?')).lstrip('@')}   {tokens}")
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
        print(f"⚠ the token is gone — `vibe channel add {k}` again")
    if k in ("discord", "slack") and channel.websockets_missing():
        print(f"⚠ {channel.websockets_missing()}")
    return 0


_ARGS = {"telegram": "<token>", "discord": "<token>", "slack": "<bot-token> <app-token>"}
_PROMPT = {"telegram": "Telegram bot token from @BotFather",
           "discord": "Discord bot token (Bot ▸ Reset Token)",
           "slack": "Slack Bot User OAuth Token (xoxb-…)",
           channel.SLACK_APP: "Slack app-level token (xapp-…)"}


def _read_tokens(k: str, args: list[str], window: bool) -> list[str]:
    """The tokens `k` takes — one, or Slack's two — from the arguments, from
    stdin after `-` (one a line), or asked for without echo. Slack's two may
    come in either order: each says which it is."""
    want = channel.secret_names(k)
    if args[:1] == ["-"]:
        got = [sys.stdin.readline().strip() for _ in want]
    elif args:
        if not window:
            print(f"warning: a token on the command line is in your shell history "
                  f"and was visible in `ps`. `vibe channel add {k}` prompts "
                  f"instead, and `… {k} -` reads stdin.")
        got = [a.strip() for a in args[:len(want)]]
    elif window or not sys.stdin.isatty():
        return []
    else:
        import getpass
        got = [getpass.getpass(f"{_PROMPT[n]} (not echoed): ").strip() for n in want]
    if k == "slack" and len(got) == 2 and got[0].startswith("xapp-"):
        got.reverse()
    return [g for g in got if g]


def _add(rest: list[str], window: bool) -> int:
    if not rest or rest[0] not in channel.KINDS:
        print(f"which app? {', '.join(channel.KINDS)} — `vibe channel add telegram`")
        return 2
    k = rest[0]
    title = channel.title(k)
    if k in ("discord", "slack") and channel.websockets_missing():
        print(f"{title}: {channel.websockets_missing()}, then run this again")
        return 1
    want = channel.secret_names(k)
    toks = _read_tokens(k, rest[1:], window)
    if len(toks) < len(want):
        print("no token given — " if not toks else "Slack takes two tokens — ", end="")
        print("\n".join(HOW[k]))
        print("then " + (f"`/channel add {k} {_ARGS[k]}`" if window
                         else f"`vibe channel add {k}`"))
        return 2
    for name, tok in zip(want, toks):
        if not _TOKEN_RE[name].match(tok):
            print(f"that does not look like a {_PROMPT[name].split(' (')[0]} "
                  f"(it is {_SHAPE[name]})")
            return 2
    t = channel.transport(k, toks[0], toks[1] if len(toks) > 1 else "")
    try:
        bot = t.me()
        if k == "slack":
            t.check_app_token()
        invite = t.invite_link() if k == "discord" else ""
    except channel.TransportError as e:
        print(f"{title} did not accept it: {e}")
        return 1
    from vibe import secrets
    c = channel.load()
    old = channel.kind(c)
    if old and old != k:
        for name in channel.secret_names(old):
            secrets.clear(name)
        c = {key: v for key, v in c.items() if key in ("reports", "wait")}
        print(f"replacing the {channel.title(old)} bot: its token and paired accounts "
              f"are forgotten")
    elif old == k and channel.owners(c) and (
            (c.get("bot_id") or bot) != (getattr(t, "user_id", "") or bot)):
        # Another bot of the same app. Its owners were paired with the OLD
        # one: a Discord DM channel belongs to one bot, a Slack id to one
        # workspace, and a Telegram bot cannot write to anyone who has not
        # started it.
        c["owners"] = []
        c.pop("pairing", None)
        print(f"a different {channel.title(k)} bot: the accounts paired with "
              f"@{str(c.get('bot', '')).lstrip('@')} are forgotten — pair again")
    where = ""
    try:
        for name, tok in zip(want, toks):
            where = secrets.put(name, tok)
    except OSError as e:
        print(f"cannot store the token: {e}")
        return 1
    c["kind"], c["bot"] = k, bot
    c.pop("bot_id", None)
    if getattr(t, "user_id", ""):
        c["bot_id"] = t.user_id
    c.pop("invite", None)
    if invite:
        c["invite"] = invite
    channel.save(c)
    # ⚠ The update offset belongs to the bot it was kept for. Asking a NEW
    # Telegram bot from an old, higher offset marks its first messages as
    # received, and they are never delivered.
    try:
        channel.state_path().unlink()
    except OSError:
        pass
    # ⚠ SAID FROM THE KIND, NOT FROM `want`. The two name the same files, but
    # `want` comes from secret_names(), and CodeQL rightly reads anything
    # derived from a call of that name as a secret on its way to a log
    # (py/clear-text-logging-sensitive-data). This line says where the tokens
    # went; nothing in it is taken from them.
    files = [k, channel.SLACK_APP] if k == "slack" else [k]
    print(f"connected @{bot} — {'tokens' if k == 'slack' else 'token'} stored in the "
          + ("keyring" if where == "keyring" else
             " and ".join(f"file ~/.config/synui/ai/{n}.key" for n in files) + " (0600)"))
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
    code = channel.new_code()
    for line in _pair_lines(channel.load(), code):
        print(line)
    return 0 if rc == 0 else 1


def _pair() -> int:
    c = channel.load()
    if not channel.kind(c):
        print("no chat app yet — `vibe channel add telegram`, `… discord` or `… slack`")
        return 1
    code = channel.new_code()
    for line in _pair_lines(channel.load(), code):
        print(line)
    if channel.ping() is None:
        print(f"⚠ the listener is not running, so nothing will hear it — "
              f"`systemctl --user start {SERVICE}`")
    return 0


def _set(opt: dict) -> int:
    c = channel.load()
    if not channel.kind(c):
        print("no chat app yet — `vibe channel add telegram`, `… discord` or `… slack`")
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
    why = channel.say(f"vibe here: this desktop can reach you. Send a task, or "
                      f"{channel.prefix()}help.")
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


def _manifest(rest: list[str]) -> int:
    if rest[:1] not in ([], ["slack"]):
        print("only Slack takes a manifest — `vibe channel manifest slack`")
        return 2
    import json
    from vibe import slack
    print(json.dumps(slack.manifest(), indent=2))
    return 0


def _rm() -> int:
    c = channel.load()
    k = channel.kind(c) or "telegram"
    from vibe import secrets
    for name in channel.secret_names(k):
        secrets.clear(name)
    try:
        channel.config_path().unlink()
    except OSError:
        pass
    rc, msg = _systemctl("disable", "--now", SERVICE)
    print("disconnected — the token and the paired accounts are gone"
          + (f" (systemd said: {msg})" if rc != 0 and msg else ""))
    return 0


# The most pictures one message takes to the model, as in the window.
PHOTOS_MAX = 4


def run_job(job: str) -> int:
    """`vibe channel job <id>`: one task from the chat, in its own process.
    The daemon wrote the task to the spool and started this; it answers in
    the chat itself."""
    from vibe import jobs, runner
    d = channel.spool_take(job)
    if d is None:
        print(f"vibe channel job: no task waiting for {job}", file=sys.stderr)
        return 1
    chat, msg = d.get("chat") or 0, d.get("msg") or 0
    history = []
    for prev in d.get("history") or []:
        j = jobs.get(str(prev))
        if j is not None and j["status"] == "done" and j["result"]:
            history.append((j["task"], j["result"]))
    asker = channel.Asker(job, "this task", chat=chat, reply_to=msg)
    task = str(d.get("task", "")).strip()
    refs = list(d.get("photos") or [])
    images, missed = channel.fetch_photos(refs[:PHOTOS_MAX])
    # The model is told what did not come, so the answer can say so, rather
    # than answering as if nothing had been sent.
    if missed:
        task = (task + "\n\n" if task else "") + f"[A picture was sent, but it could not be fetched: {missed}]"
    if len(refs) > PHOTOS_MAX:
        task = (task + "\n\n" if task else "") + (f"[{len(refs)} pictures were sent; only the "
                                                  f"first {PHOTOS_MAX} came with this message.]")
    if not task:
        task = "(a picture, sent with no words)"
    rc = runner.run(task, job=job, agent=str(d.get("agent") or ""),
                    flow=str(d.get("flow") or ""),
                    notify=False, asker=asker, history=history, origin="chat",
                    out=io.StringIO(), images=images)
    # The pictures first, then the words about them with the buttons under
    # them: a chart and what it shows, then the ask.
    shown = channel.show(jobs.pictures(job), chat=chat, reply_to=msg)
    if shown:
        jobs.event(job, "error", f"a picture was not sent to the chat app as one: {shown}")
    why = channel.say(channel.reply_for(job), chat=chat, reply_to=msg,
                      buttons=channel.rate_buttons(job))
    if why:
        print(f"vibe channel job: the answer was not sent: {why}", file=sys.stderr)
        jobs.event(job, "error", f"the answer was not sent to the chat app: {why}")
    if d.get("quest"):
        _ask_quest(job, int(d["quest"]), chat, msg)
    return rc


def _ask_quest(job: str, mid: int, chat, msg) -> None:
    """After a played quest: whether it is done, with Done and Not yet. The
    run never finishes a quest by itself (vibe/quests.py)."""
    from vibe import jobs, quests
    q = quests.get(mid)
    if q is None:
        return
    quests.played(mid, job)
    jobs.event(job, "quest", f"#{mid} {q['title']}")
    if q["completed"]:
        return
    why = channel.say(quests.ask_after(q), chat=chat, reply_to=msg,
                      buttons=[("✓ Done", f"qd:{mid}"), ("Not yet", f"qx:{mid}")])
    if why:
        jobs.event(job, "error", f"the quest's question was not sent to the chat app: {why}")


# Each is a process of its own, never the window's engine. serve.py reads this
# too: a hint naming one of them stays `vibe channel …` in the window.
WINDOW_REFUSES = ("serve", "job")


def verb_channel(argv: list[str], window: bool = False) -> int:
    try:
        pos, opt = _opts(argv, {"reports", "wait"}, set())
        if not pos or pos[0] in ("status", "show"):
            return _status()
        sub, rest = pos[0], pos[1:]
        if sub in WINDOW_REFUSES and window:
            print(f"`vibe channel {sub}` runs on its own, not in the window")
            return 2
        if sub == "add":
            return _add(rest, window)
        if sub == "pair":
            return _pair()
        if sub == "manifest":
            return _manifest(rest)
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
