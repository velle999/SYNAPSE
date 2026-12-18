"""channel.py — the chat app: a phone that gives vibe work and says yes or no.

One chat app per desktop — Telegram, Discord or Slack — paired to its owner's
account. From the phone the owner sends a task and gets the answer back; a
routine's result is sent there when it ends; and an unattended run that wants
a tool behind the confirm gate (a write, a command, a launcher) ASKS THERE and
waits for Allow or Decline, instead of declining at once.

The three differ only in their client (telegram.py, discord.py, slack.py),
which turns what the app sends into the same plain events and sends the same
plain text back. Telegram is long-polled over HTTPS; Discord and Slack deliver
messages and button presses only over a websocket — the Gateway, Socket Mode —
so RECEIVING from them needs python-websockets (an optdepend). Sending needs
nothing but urllib, for all three.

Three processes take part:

  vibe channel serve   (vibe-channel.service) the only one that RECEIVES. It
                       listens to the app, runs the chat commands, starts a
                       job for each task, and holds the questions open on a
                       socket until their answer comes in. channeld.py.
  a job                `vibe channel job <id>` for a task from the chat (a
                       transient user unit, vibe-chat-<id>.service), or a
                       routine. Its gate asks through the socket; its answer
                       it SENDS ITSELF.
  anything that sends  sending needs only the token: say() posts straight to
                       the app from whichever process has something to say.

⛔ ONLY THE OWNER. Nothing a stranger sends is acted on — not a task, not a
button. An account becomes an owner by sending the one-time code `vibe channel
pair` prints (10 minutes, 5 tries, kept here only as a hash). Group chats and
server channels are ignored entirely: the bot works in a private chat with its
owner.

⛔ IDS ARE TEXT. Telegram's are numbers, Discord's are numbers too big to be
anything but strings in JSON, Slack's are letters (U0123ABC). An owner's id
is compared as str() on both sides, and a chat or message id goes back to the
client that made it exactly as it came.

⛔ WHAT CROSSES TO THE APP. The task, the answer, and for each question the
command or the file and the start of its contents. The app's servers carry
all of it; a desktop whose work must not leave it does not pair a chat app.

  ~/.config/synui/ai/channel.json   which app, its owners, the settings (0600)
  the keyring (or <app>.key)        the bot token — secrets.py, like an API key
                                    (Slack has two: slack, and slack-app for
                                    its Socket Mode connection)
  $XDG_RUNTIME_DIR/vibe/            channel.sock, and chat-jobs/ (one task
                                    each, read once by the job it starts)

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets as _random
import socket
import time
from pathlib import Path

KINDS = ("telegram", "discord", "slack")
TITLES = {"telegram": "Telegram", "discord": "Discord", "slack": "Slack"}
# What a command is typed as. Slack takes every message that starts with "/"
# as a command of its own and sends unknown ones nowhere, so its commands are
# words after the one slash command the app registers.
PREFIX = {"slack": "/vibe "}
REPORTS = ("all", "failures", "none")
WAIT_DEFAULT = 10           # minutes a question waits for its answer
WAIT_MAX = 120
PAIR_SECONDS = 600
PAIR_TRIES = 5
# A message older than this when it arrives was sent while vibe was not
# listening (the desktop off, asleep, logged out). It is not run.
STALE_SECONDS = 600


class ChannelError(Exception):
    """Something the person has to fix, said in words they can act on."""


class TransportError(Exception):
    """What the app (or the network) said. Every client raises this or a
    subclass of it, and none of them puts a token in one — Telegram's is in
    every URL, Discord's and Slack's in every header.

    `code` is the app's own number where it has one (HTTP status, Gateway
    close code), 0 when the app was never reached. `fatal` means listening
    again cannot help — a token the app refuses, an intent it will not grant —
    and the listener stops rather than retrying for ever. `conflict` is
    Telegram's 409: something else is reading this bot's messages."""

    fatal = False
    conflict = False

    def __init__(self, message: str, code: int = 0, retry_after: float = 0,
                 fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        if fatal:
            self.fatal = True


# ── where things are ────────────────────────────────────────────────────────

def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def config_path() -> Path:
    return _config_home() / "synui" / "ai" / "channel.json"


def runtime_dir() -> Path:
    rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(rt) / "vibe"


def sock_path() -> Path:
    return runtime_dir() / "channel.sock"


def state_path() -> Path:
    """Where the daemon keeps the update offset across restarts."""
    from vibe.store import data_dir
    return data_dir() / "channel-state.json"


def _private_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def _write_private(path: Path, data) -> None:
    """JSON, 0600 from the moment it exists, put in place by a rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── channel.json ────────────────────────────────────────────────────────────

def load() -> dict:
    """The settings, or {} — a file that does not read is no channel."""
    try:
        c = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return c if isinstance(c, dict) else {}


def save(c: dict) -> None:
    _write_private(config_path(), c)


def kind(c: dict | None = None) -> str:
    c = load() if c is None else c
    k = c.get("kind", "")
    return k if k in KINDS else ""


def owners(c: dict | None = None) -> list[dict]:
    """[{id, chat, name}] — the accounts allowed to give it work."""
    c = load() if c is None else c
    return [o for o in c.get("owners", []) if isinstance(o, dict) and o.get("id")]


def owner_ids(c: dict | None = None) -> set[str]:
    return {str(o["id"]) for o in owners(c)}


def is_owner(user, c: dict | None = None) -> bool:
    return bool(user) and str(user) in owner_ids(c)


def same(a, b) -> bool:
    """Two chat or message ids are the same one. Telegram's are ints, a spool
    file or channel.json may hand one back as either — compare them as text."""
    return bool(a) and bool(b) and str(a) == str(b)


def title(k: str = "") -> str:
    return TITLES.get(k or kind(), "the chat app")


def prefix(k: str = "") -> str:
    """"/" — or "/vibe " in Slack: what goes before `status`."""
    return PREFIX.get(k or kind(), "/")


def reports(c: dict | None = None) -> str:
    c = load() if c is None else c
    r = c.get("reports", "all")
    return r if r in REPORTS else "all"


def wait_minutes(c: dict | None = None) -> int:
    c = load() if c is None else c
    try:
        w = int(c.get("wait", WAIT_DEFAULT))
    except (TypeError, ValueError):
        w = WAIT_DEFAULT
    return max(1, min(WAIT_MAX, w))


def token(k: str = "") -> str:
    from vibe import secrets
    return secrets.get(k or kind() or "telegram")


# Slack's second token: the app-level one (xapp-…) that opens Socket Mode.
SLACK_APP = "slack-app"


def secret_names(k: str) -> list[str]:
    """Every name a kind keeps in secrets.py."""
    return [k, SLACK_APP] if k == "slack" else [k]


def configured(c: dict | None = None) -> bool:
    """A chat app with a token and at least one owner: somebody to ask."""
    c = load() if c is None else c
    k = kind(c)
    return bool(k and owners(c) and all(token(n) for n in secret_names(k)))


def transport(k: str = "", tok: str = "", app_tok: str = ""):
    """The client for the configured app, or None."""
    k = k or kind()
    tok = tok or (token(k) if k else "")
    if not tok:
        return None
    if k == "telegram":
        from vibe.telegram import Telegram
        return Telegram(tok)
    if k == "discord":
        from vibe.discord import Discord
        return Discord(tok)
    if k == "slack":
        from vibe.slack import Slack
        return Slack(tok, app_tok or token(SLACK_APP))
    return None


def websockets_missing() -> str:
    """"" when this desktop can LISTEN to Discord and Slack, else what to do.
    Sending to them needs nothing; hearing from them needs a websocket."""
    try:
        import websockets.sync.client  # noqa: F401
    except ImportError:
        return ("listening to Discord or Slack needs python-websockets — "
                "`sudo pacman -S python-websockets`")
    return ""


# ── pairing ─────────────────────────────────────────────────────────────────

def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().encode()).hexdigest()


def new_code() -> str:
    """A fresh one-time code; the old one, if any, stops working."""
    code = f"{_random.randbelow(10**6):06d}"
    c = load()
    c["pairing"] = {"hash": _hash(code), "expires": int(time.time()) + PAIR_SECONDS,
                    "tries": 0}
    save(c)
    return code


def try_code(code: str, user: int, chat: int, name: str) -> str:
    """Check a code someone sent. Returns what happened, in a word:

      paired     it was right: they are an owner now
      already    they were one before
      wrong      not the code (and after PAIR_TRIES of those, it is gone)
      expired    it was, but too late
      none       no code is waiting — nothing is said back
    """
    c = load()
    p = c.get("pairing") or {}
    if not p:
        return "already" if is_owner(user, c) else "none"
    if time.time() > float(p.get("expires", 0)):
        c.pop("pairing", None)
        save(c)
        return "expired"
    if not _random.compare_digest(_hash(code), str(p.get("hash", ""))):
        p["tries"] = int(p.get("tries", 0)) + 1
        if p["tries"] >= PAIR_TRIES:
            c.pop("pairing", None)
        else:
            c["pairing"] = p
        save(c)
        return "wrong"
    c.pop("pairing", None)
    if is_owner(user, c):
        save(c)
        return "already"
    c.setdefault("owners", []).append({"id": user, "chat": chat, "name": name})
    save(c)
    return "paired"


def pairing_left(c: dict | None = None) -> int:
    """Seconds the waiting code has left, or 0."""
    c = load() if c is None else c
    p = c.get("pairing") or {}
    return max(0, int(float(p.get("expires", 0)) - time.time())) if p else 0


# ── sending ─────────────────────────────────────────────────────────────────

def owner_chats(c: dict | None = None) -> list:
    """Where to reach each owner: the private chat with the bot."""
    return [o.get("chat") or o["id"] for o in owners(c)]


def rate_buttons(job: str):
    """Nailed it / Missed under a job's answer, when the job did work a rating
    would credit someone for (vibe/xp.py); else None."""
    from vibe import xp
    try:
        if not xp.participants(job):
            return None
    except Exception:                               # noqa: BLE001
        return None
    return [("▲ Nailed it", f"r+:{job}"), ("▼ Missed", f"r-:{job}")]


def say(text: str, chat=0, reply_to=0, mono: bool = False, buttons=None) -> str:
    """Send `text` to `chat`, or to every owner. Returns "" or what went wrong.

    Straight to the app, from this process: sending needs only the token, so
    a job or a routine sends its own answer and the daemon need not be up."""
    c = load()
    t = transport(kind(c))
    if t is None:
        return "no chat app is set up"
    chats = [chat] if chat else owner_chats(c)
    if not chats:
        return "nobody is paired"
    why = ""
    for ch in chats:
        try:
            t.send(ch, text, buttons=buttons, reply_to=reply_to if same(ch, chat) else 0,
                   mono=mono)
        except Exception as e:                      # noqa: BLE001
            why = str(e)
    return why


def fetch_photos(refs: list) -> tuple[list[str], str]:
    """The pictures a message carried, fetched from the app and kept
    (vibe/pictures.py receive()): their paths, and "" or what went wrong."""
    if not refs:
        return [], ""
    from vibe import pictures
    t = transport(kind())
    if t is None:
        return [], "no chat app is set up"
    paths, why = [], ""
    for ref in refs:
        try:
            got = pictures.receive(t.fetch_photo(ref), str(ref.get("name") or ""))
        except Exception as e:                      # noqa: BLE001
            why = str(e)
            continue
        if got:
            paths.append(got)
        else:
            why = f"{ref.get('name') or 'a file'} is not a PNG, JPEG, GIF or WebP picture"
    return paths, why


def show(items: list[dict], chat=0, reply_to=0) -> str:
    """Send pictures (vibe/pictures.py records) to `chat`, or to every owner,
    as photos. Returns "" or what went wrong. A chart that cannot be made a
    PNG here, or a photo the app refuses, goes as its text instead, so the
    numbers arrive either way."""
    if not items:
        return ""
    from vibe import pictures
    c = load()
    t = transport(kind(c))
    if t is None:
        return "no chat app is set up"
    chats = [chat] if chat else owner_chats(c)
    if not chats:
        return "nobody is paired"
    why = ""
    for ch in chats:
        for meta in items:
            path = pictures.png(meta)
            caption = meta.get("title", "") if meta.get("kind") == "image" else ""
            r = reply_to if same(ch, chat) else 0
            try:
                if path:
                    t.send_photo(ch, path, caption=caption, reply_to=r)
                    continue
                why = why or ("rsvg-convert (librsvg) is not installed, so the chart "
                              "went as text")
            except Exception as e:                  # noqa: BLE001
                why = f"a picture was sent as text: {e}"
            try:
                t.send(ch, meta.get("text") or meta.get("title") or "", reply_to=r,
                       mono=meta.get("kind") == "chart")
            except Exception as e:                  # noqa: BLE001
                why = str(e)
    return why


# ── asking, through the daemon ──────────────────────────────────────────────

def _request(msg: dict, timeout: float) -> dict:
    """One JSON line to the daemon, one back. Raises OSError when there is
    no daemon, it went away, or it said nothing in time."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path()))
        s.sendall(json.dumps(msg, ensure_ascii=False).encode() + b"\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    if not buf.strip():
        raise OSError("the chat app closed the connection")
    try:
        r = json.loads(buf)
    except ValueError:
        raise OSError("the chat app sent something unreadable") from None
    return r if isinstance(r, dict) else {}


def ping() -> dict | None:
    """{"bot": "@name", ...} from a running daemon, or None."""
    try:
        r = _request({"op": "ping"}, timeout=3)
    except OSError:
        return None
    return r if r.get("ok") else None


# What the model is told, completed by " to run <tool>" / " to write <path>"
# (llm.py builds "[skipped: <this> to run bash]").
WHY_NO = "the person, asked over the chat app, declined"
WHY_TIMEOUT = ("the person was asked over the chat app and did not answer in "
               "time, so nobody agreed")
WHY_DOWN = ("nobody could be asked — the chat app is not running, and nothing "
            "that writes, runs a command or acts on the desktop happens without "
            "a person's yes. Say in your answer what you would have done, so "
            "they can do it")
WHY_GONE = "the question could not be sent over the chat app, so nobody agreed"


class Asker:
    """A run's confirm gate when nobody is at the desktop: the question goes
    to the chat app and the run waits for the answer.

    `why` says, after a no, which kind of no it was — runner.Gate hands it to
    the model, so "they said no" and "nobody answered" are not the same line.
    ⛔ NEVER RAISES, NEVER YES BY DEFAULT: no daemon, a timeout, a dropped
    connection — each is a no with its reason."""

    def __init__(self, job: str, label: str, chat=0, reply_to=0):
        self.job = job
        self.label = label
        self.chat = chat
        self.reply_to = reply_to
        self.why = ""

    def __call__(self, name: str, args: dict) -> bool:
        who = str(args.get("crew", "") or "")
        args = {k: v for k, v in args.items() if k != "crew"}
        wait = wait_minutes() * 60
        try:
            r = _request({"op": "ask", "job": self.job, "label": self.label,
                          "who": who, "tool": name, "args": args,
                          "chat": self.chat, "reply_to": self.reply_to,
                          "wait": wait}, timeout=wait + 60)
        except OSError:
            self.why = WHY_DOWN
            return False
        if r.get("ok"):
            self.why = ""
            return True
        self.why = {"no": WHY_NO, "timeout": WHY_TIMEOUT}.get(r.get("answer", ""),
                                                              WHY_GONE)
        return False


# ── what a question says ────────────────────────────────────────────────────

_SHOW = 1200


def _clip(s: str, n: int = _SHOW) -> str:
    s = str(s)
    return s if len(s) <= n else s[:n] + f"… ({len(s):,} characters)"


def question_text(req: dict) -> str:
    """The message a question is sent as: who asks, which tool, and enough of
    its arguments to decide on — the command, the file and its start."""
    tool = str(req.get("tool", ""))
    args = req.get("args") or {}
    who = str(req.get("who") or "")
    label = str(req.get("label") or "a job")
    head = (f"{who} (crew, working on {label}) wants to run {tool}"
            if who else f"{label} wants to run {tool}")
    if tool == "bash":
        body = _clip(args.get("command", ""))
    elif tool == "write_file":
        body = f"{args.get('path', '')}\n\n{_clip(args.get('content', ''))}"
    elif tool == "edit_file":
        body = (f"{args.get('path', '')}\n\nreplace:\n"
                f"{_clip(args.get('old_string', ''), 500)}\n\nwith:\n"
                f"{_clip(args.get('new_string', ''), 500)}")
    else:
        body = "\n".join(f"{k}: {_clip(v, 300)}" for k, v in args.items()) or "(no arguments)"
    return f"{head}:\n\n{body}"


# ── a task from the chat, handed to the job that runs it ───────────────────

def spool_dir(kind: str = "chat") -> Path:
    """chat-jobs/ for the chat app's tasks, hook-jobs/ for a webhook's."""
    return runtime_dir() / f"{kind}-jobs"


def spool_write(job: str, data: dict, kind: str = "chat") -> None:
    _private_dir(runtime_dir())
    _private_dir(spool_dir(kind))
    _write_private(spool_dir(kind) / f"{job}.json", data)


def spool_take(job: str, kind: str = "chat") -> dict | None:
    """The task for `job`, once: the file goes as it is read."""
    p = spool_dir(kind) / f"{Path(job).name}.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        p.unlink()
    except OSError:
        pass
    return data if isinstance(data, dict) else None


def reply_for(job: str) -> str:
    """What the chat is sent when a job ends: its answer, or why there is
    none, and what it cost."""
    from vibe import jobs, spend
    j = jobs.get(job)
    if j is None:
        return "That task never started."
    status, text, err = j["status"], (j["result"] or "").strip(), j["error"] or ""
    if status == "done":
        out = text or "(no answer)"
    elif status == "stopped":
        out = f"Stopped: {err}" + (f"\n\n{text}" if text else "")
    elif status == "skipped":
        out = f"Not run: {err}"
    else:
        out = f"Failed: {err}" if err else "Failed."
    refused = jobs.declined(j["id"])
    if refused:
        out += "\n\nNot allowed:\n" + jobs.declined_line(refused)
    tail = []
    cost = spend.job_total(j["id"])
    if cost >= 0.005:
        tail.append(f"${cost:.2f}")
    if tail or refused:
        out += "\n\n— " + " · ".join(tail + [f"{prefix()}job {jobs.short(j['id'])}"])
    return out
