"""discord.py — a Discord bot, as much of it as the chat channel uses.

A bot that talks to its owner in a DIRECT MESSAGE, and nowhere else.

  receiving   the Gateway: a websocket (chatlink.Listener) with a heartbeat,
              asking only for DIRECT_MESSAGES (1 << 12). That is a standard
              intent, and Discord's docs exempt "content in DMs with the app"
              from the privileged MESSAGE_CONTENT one — so no switch in the
              Developer Portal needs turning on. Button presses and commands
              arrive there too, as INTERACTION_CREATE, whatever the intents.
  sending     plain HTTPS to https://discord.com/api/v10, urllib, no SDK.

⛔ THE COMMANDS ARE REGISTERED, NOT TYPED. Discord's docs do not say what its
client does with "/status" typed in a DM when no such command exists, so the
menu (`set_commands`) registers each one as a global command usable in the
bot's DMs. A command arrives as an interaction: it is acknowledged at once
("vibe is thinking…", Discord's 3-second rule) and the listener's reply is
written into that acknowledgement. A "/status" that does arrive as text works
the same way.

⛔ PLAIN TEXT, SAID FAITHFULLY. Discord renders Markdown in every message and
has no switch to turn that off — so a command shown for approval
(`rm *_old_*`) would lose its underscores and arrive as italics. Everything is
escaped (plain()), the way Telegram is sent without a parse mode; links are
left as they are, and tables go in a code block.

⛔ NO PINGS. Every message carries allowed_mentions {"parse": []}: a model's
answer that says @everyone notifies nobody.

⛔ THE TOKEN IS IN EVERY REQUEST'S HEADER, and an interaction's token in its
URL. No error and no log line here carries a URL or a header.

VIBE_DISCORD_API points it at another server — the tests run a fake one, whose
/gateway names a fake Gateway.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from datetime import datetime

from vibe.channel import TransportError
from vibe.chatlink import Listener, closed_code, connect, fetch, fit, multipart, photo

LIMIT = 2000                    # characters a message
INTENTS = 1 << 12               # DIRECT_MESSAGES
SUPPRESS_EMBEDS = 1 << 2        # no link previews, as Telegram is sent
EPHEMERAL = 1 << 6
# Interaction callback types.
DEFERRED_MESSAGE = 5            # "vibe is thinking…", answered later
DEFERRED_UPDATE = 6             # a button: acknowledged, nothing shown
# Gateway close codes after which connecting again cannot help.
FATAL_CLOSE = {4004: "Discord refused the bot token",
               4010: "Discord refused the connection (invalid shard)",
               4011: "Discord refused the connection (sharding required)",
               4012: "Discord refused the connection (invalid API version)",
               4013: "Discord refused the connection (invalid intents)",
               4014: "Discord refused the direct-messages intent for this bot"}
# …and after which the session cannot be resumed, only started again.
FRESH_CLOSE = {4007, 4009}
STYLE = {"Allow": 3, "Decline": 4}   # Success, Danger; anything else Secondary
USER_AGENT = "DiscordBot (https://github.com/velle999/vibe, 1.0)"


class DiscordError(TransportError):
    pass


def _api() -> str:
    return (os.environ.get("VIBE_DISCORD_API") or "https://discord.com/api/v10").rstrip("/")


# ── what a message says ─────────────────────────────────────────────────────

_URL = re.compile(r"https?://[^\s<>]+")
_INLINE = re.compile(r"([\\*_~`|<\[\]])")
_LINE_START = re.compile(r"^([ \t]*)(>|#|-|\+|\d+\.)", re.M)


def _line_start(m: re.Match) -> str:
    mark = m.group(2)
    if mark[-1] == ".":
        # "1." — a backslash before a digit is not an escape; before the dot it is.
        return m.group(1) + mark[:-1] + "\\."
    return m.group(1) + "\\" + mark


def plain(text: str) -> str:
    """`text` exactly as written once Discord has rendered it."""
    out, last = [], 0
    for m in _URL.finditer(text):
        out.append(_INLINE.sub(r"\\\1", text[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_INLINE.sub(r"\\\1", text[last:]))
    return _LINE_START.sub(_line_start, "".join(out))


def fence(text: str) -> str:
    """A monospaced block. Nothing inside one is rendered; only a fence of
    its own would end it early."""
    return "```\n" + text.replace("```", "``​`") + "\n```"


def _epoch(stamp) -> float:
    try:
        return datetime.fromisoformat(str(stamp)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _who(user: dict) -> str:
    return "@" + user["username"] if user.get("username") else str(user.get("id", ""))


class Discord(Listener):
    """One bot. `name` is the transport's name in channel.json."""

    name = "discord"
    title = "Discord"
    prefix = "/"

    def __init__(self, token: str):
        super().__init__()
        self._token = token
        self.user_id = ""
        self.app_id = ""
        self.bot = ""
        self._gateway_url = ""
        self._session = ""
        self._resume_url = ""
        self._seq = None

    # ── the one call every request goes through ─────────────────────────
    def call(self, method: str, path: str, body=None, wait: float = 30,
             auth: bool = True, files=None):
        """`files`, when given, is [(field, name, bytes, type)]: the request
        is a form, `body` going as its payload_json."""
        headers = {"User-Agent": USER_AGENT}
        if auth:
            headers["Authorization"] = f"Bot {self._token}"
        data = None
        if files:
            data, headers["Content-Type"] = multipart(
                {"payload_json": json.dumps(body or {})}, files)
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        for attempt in range(3):
            req = urllib.request.Request(_api() + path, data=data, method=method,
                                         headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=wait) as r:
                    raw = r.read()
                return json.loads(raw) if raw.strip() else None
            except urllib.error.HTTPError as e:
                try:
                    b = json.loads(e.read() or b"{}")
                except (ValueError, OSError):
                    b = {}
                b = b if isinstance(b, dict) else {}
                if e.code == 429:
                    try:
                        after = float(b.get("retry_after")
                                      or e.headers.get("Retry-After") or 1)
                    except (TypeError, ValueError):
                        after = 1.0
                    if after <= 5 and attempt < 2:
                        time.sleep(after)
                        continue
                    raise DiscordError("Discord: too many requests", 429, after) from None
                said = str(b.get("message") or f"HTTP {e.code}")
                raise DiscordError(f"Discord: {said}", e.code, fatal=e.code == 401) from None
            except urllib.error.URLError as e:
                raise DiscordError(f"cannot reach Discord: {e.reason}") from None
            except (OSError, ValueError) as e:
                raise DiscordError(f"cannot reach Discord: {e}") from None
        raise DiscordError("Discord: too many requests", 429)

    # ── who the bot is ──────────────────────────────────────────────────
    def me(self) -> str:
        """The bot's name — and the check that the token works."""
        r = self.call("GET", "/users/@me", wait=15) or {}
        self.user_id = str(r.get("id") or "")
        self.bot = str(r.get("username") or "")
        return self.bot

    def application(self) -> str:
        """The application's id: commands are registered under it, and an
        interaction is answered through it."""
        if not self.app_id:
            r = self.call("GET", "/applications/@me", wait=15) or {}
            self.app_id = str(r.get("id") or "")
        return self.app_id

    def invite_link(self) -> str:
        """Adds the bot to a server you are in — Discord lets you open a DM
        with a bot only when you share a server with it."""
        return (f"https://discord.com/oauth2/authorize?client_id={self.application()}"
                f"&scope=bot+applications.commands&permissions=0")

    # ── sending ─────────────────────────────────────────────────────────
    def send(self, chat, text: str, *, buttons=None, reply_to=0,
             mono: bool = False) -> str:
        """Send `text` (in parts if it is long). Returns the FIRST part's id.
        `buttons` is [(label, data)], one row, on the last part. A reply_to
        of "i:<token>" is a command's interaction: the first part fills in
        its "thinking…"."""
        pieces = fit(text or "(empty)", LIMIT, fence if mono else plain)
        first = ""
        for i, piece in enumerate(pieces):
            body = {"content": piece or "(empty)", "allowed_mentions": {"parse": []},
                    "flags": SUPPRESS_EMBEDS}
            if buttons and i == len(pieces) - 1:
                body["components"] = [{"type": 1, "components": [
                    {"type": 2, "style": STYLE.get(label, 2), "label": label[:80],
                     "custom_id": data[:100]} for label, data in buttons]}]
            r = None
            if i == 0 and str(reply_to).startswith("i:"):
                try:
                    r = self.call("PATCH", f"/webhooks/{self.application()}/"
                                  f"{str(reply_to)[2:]}/messages/@original", body,
                                  auth=False)
                except DiscordError:
                    r = None        # its 15 minutes are up: an ordinary message
            if r is None:
                if i == 0 and reply_to and not str(reply_to).startswith("i:"):
                    body["message_reference"] = {"message_id": str(reply_to),
                                                 "fail_if_not_exists": False}
                r = self.call("POST", f"/channels/{chat}/messages", body)
            if not first:
                first = str((r or {}).get("id") or "")
        return first

    def fetch_photo(self, ref: dict) -> bytes:
        """A picture somebody sent: an attachment's own address needs no
        token, and is given none."""
        return fetch(str(ref.get("url") or ""), {"User-Agent": USER_AGENT}, title="Discord")

    def send_photo(self, chat, path: str, caption: str = "", reply_to=0) -> str:
        """Send a picture as an attachment, with `caption` as its text."""
        name, data, ctype = photo(path)
        body = {"content": plain(caption)[:LIMIT] if caption else "",
                "allowed_mentions": {"parse": []},
                "attachments": [{"id": 0, "filename": name}]}
        if reply_to and not str(reply_to).startswith("i:"):
            body["message_reference"] = {"message_id": str(reply_to),
                                         "fail_if_not_exists": False}
        r = self.call("POST", f"/channels/{chat}/messages", body, wait=60,
                      files=[("files[0]", name, data, ctype)])
        return str((r or {}).get("id") or "")

    def edit(self, chat, msg, text: str) -> None:
        """Replace a message's text, and take its buttons away."""
        self.call("PATCH", f"/channels/{chat}/messages/{msg}",
                  {"content": fit(text or "(empty)", LIMIT, plain)[0],
                   "components": [], "allowed_mentions": {"parse": []}})

    def answer_button(self, query: str, text: str = "", notice: bool = True) -> None:
        """The press was acknowledged when it arrived. Something the presser
        needs to hear ("no longer open") goes back as a message only they see;
        a plain "Allowed." does not — the question's own edit says it."""
        if not (text and notice):
            return
        _, _, tok = str(query).partition(":")
        self.call("POST", f"/webhooks/{self.application()}/{tok}",
                  {"content": plain(text), "flags": EPHEMERAL,
                   "allowed_mentions": {"parse": []}}, wait=15, auth=False)

    def typing(self, chat) -> None:
        self.call("POST", f"/channels/{chat}/typing", wait=15)

    def set_commands(self, commands: list[tuple]) -> None:
        """Register the menu: one global command each, usable in the bot's
        DMs only. `commands` is [(name, what it does, its argument or "")];
        an argument ending in "?" may be left out. /pair is added — it is how
        an account becomes the owner, and in Discord it must be a command."""
        rows = list(commands)
        if not any(c[0] == "pair" for c in rows):
            rows.append(("pair", "pair this account with the code from `vibe channel pair`",
                         "CODE"))
        out = []
        for c in rows:
            name, desc = c[0], c[1][:100]
            arg = c[2] if len(c) > 2 else ""
            d = {"name": name, "type": 1, "description": desc,
                 "contexts": [1],            # BOT_DM
                 "integration_types": [0]}   # GUILD_INSTALL
            if arg:
                d["options"] = [{"type": 3, "name": arg.rstrip("?").lower(),
                                 "description": desc, "required": not arg.endswith("?")}]
            out.append(d)
        self.call("PUT", f"/applications/{self.application()}/commands", out)

    # ── the Gateway ─────────────────────────────────────────────────────
    def _gateway(self) -> str:
        if not self._gateway_url:
            r = self.call("GET", "/gateway", wait=15, auth=False) or {}
            self._gateway_url = str(r.get("url") or "")
            if not self._gateway_url:
                raise DiscordError("Discord did not say where its Gateway is")
        return self._gateway_url

    @staticmethod
    def _url(base: str) -> str:
        return base.rstrip("/") + "/?v=10&encoding=json"

    @staticmethod
    def _send(ws, payload: dict) -> None:
        ws.send(json.dumps(payload))

    def session(self) -> None:
        resuming = bool(self._session and self._resume_url)
        ws = connect(self._url(self._resume_url if resuming else self._gateway()),
                     self.title)
        self._ws = ws
        from websockets.exceptions import ConnectionClosed
        try:
            try:
                hello = json.loads(ws.recv(timeout=30))
                interval = float(hello["d"]["heartbeat_interval"]) / 1000
            except (TimeoutError, ValueError, KeyError, TypeError):
                raise DiscordError("Discord's Gateway did not say hello") from None
            if resuming:
                self._send(ws, {"op": 6, "d": {"token": self._token,
                                               "session_id": self._session,
                                               "seq": self._seq}})
            else:
                self._send(ws, {"op": 2, "d": {
                    "token": self._token, "intents": INTENTS,
                    "properties": {"os": "linux", "browser": "vibe", "device": "vibe"}}})
            beat_at = time.monotonic() + interval * random.random()
            acked = True
            while not self.stopping():
                now = time.monotonic()
                if now >= beat_at:
                    if not acked:
                        raise DiscordError("Discord stopped answering the heartbeat")
                    self._send(ws, {"op": 1, "d": self._seq})
                    acked, beat_at = False, now + interval
                try:
                    raw = ws.recv(timeout=max(0.05, beat_at - time.monotonic()))
                except TimeoutError:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("s") is not None:
                    self._seq = msg["s"]
                op = msg.get("op")
                if op == 0:
                    self._dispatch(str(msg.get("t") or ""), msg.get("d") or {})
                elif op == 1:
                    self._send(ws, {"op": 1, "d": self._seq})
                elif op == 11:
                    acked = True
                elif op == 7:
                    return                      # reconnect, and resume
                elif op == 9:
                    if not msg.get("d"):
                        self._session = ""
                        # The docs' advice before identifying again.
                        self._stopping.wait(1 + random.random() * 4)
                    return
        except ConnectionClosed as e:
            if self.stopping():
                return
            code = closed_code(e)
            if code in FATAL_CLOSE:
                raise DiscordError(FATAL_CLOSE[code], code, fatal=True) from None
            if code in FRESH_CLOSE:
                self._session = ""
            raise DiscordError(f"the Discord Gateway closed the connection ({code or 'no code'})",
                               code) from None

    def _dispatch(self, t: str, d: dict) -> None:
        if t == "READY":
            self._session = str(d.get("session_id") or "")
            self._resume_url = str(d.get("resume_gateway_url") or "")
            u = d.get("user") or {}
            self.user_id = str(u.get("id") or self.user_id)
            self.bot = str(u.get("username") or self.bot)
            self.app_id = str((d.get("application") or {}).get("id") or self.app_id)
            self.up.set()
        elif t == "RESUMED":
            self.up.set()
        elif t == "MESSAGE_CREATE":
            self._message(d)
        elif t == "INTERACTION_CREATE":
            self._interaction(d)

    def _message(self, d: dict) -> None:
        a = d.get("author") or {}
        if not a.get("id") or a.get("bot") or str(a["id"]) == self.user_id:
            return
        if d.get("type", 0) not in (0, 19):     # ordinary, and a reply
            return
        text = d.get("content") or ""
        photos = [{"url": str(x.get("url") or ""), "name": str(x.get("filename") or "picture")}
                  for x in d.get("attachments") or []
                  if str(x.get("content_type") or "").startswith("image/")
                  or str(x.get("filename") or "").lower().endswith((".png", ".jpg", ".jpeg",
                                                                    ".gif", ".webp"))]
        self.emit({"type": "message", "user": str(a["id"]), "name": _who(a),
                   "chat": str(d.get("channel_id") or ""),
                   "private": not d.get("guild_id"),
                   "text": text, "msg": str(d.get("id") or ""),
                   "reply_to": str((d.get("message_reference") or {})
                                   .get("message_id") or ""),
                   "date": _epoch(d.get("timestamp")), "photos": photos,
                   "other": not text and not photos
                            and bool(d.get("attachments") or d.get("sticker_items"))})

    def _callback(self, iid: str, tok: str, kind: int) -> None:
        try:
            self.call("POST", f"/interactions/{iid}/{tok}/callback", {"type": kind},
                      wait=10, auth=False)
        except DiscordError as e:
            self.log(f"could not acknowledge a Discord interaction: {e}")

    def _interaction(self, d: dict) -> None:
        user = d.get("user") or (d.get("member") or {}).get("user") or {}
        iid, tok = str(d.get("id") or ""), str(d.get("token") or "")
        if d.get("application_id"):
            self.app_id = str(d["application_id"])
        if not (iid and tok and user.get("id")):
            return
        chat = str(d.get("channel_id") or "")
        kind = d.get("type")
        if kind == 3:                           # a button
            self._callback(iid, tok, DEFERRED_UPDATE)
            self.emit({"type": "button", "user": str(user["id"]), "name": _who(user),
                       "chat": chat, "msg": str((d.get("message") or {}).get("id") or ""),
                       "data": str((d.get("data") or {}).get("custom_id") or ""),
                       "query": f"{iid}:{tok}"})
        elif kind == 2:                         # a command from the menu
            data = d.get("data") or {}
            arg = " ".join(str(o["value"]) for o in data.get("options") or []
                           if isinstance(o, dict) and "value" in o)
            self._callback(iid, tok, DEFERRED_MESSAGE)
            self.emit({"type": "message", "user": str(user["id"]), "name": _who(user),
                       "chat": chat, "private": not d.get("guild_id"),
                       "text": f"/{data.get('name', '')}" + (f" {arg}" if arg else ""),
                       "msg": f"i:{tok}", "reply_to": "", "date": time.time()})
