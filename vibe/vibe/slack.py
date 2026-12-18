"""slack.py — a Slack app, as much of it as the chat channel uses.

An app that talks to its owner in its own Messages tab (the app's DM), and
nowhere else.

  receiving   Socket Mode: apps.connections.open with the APP-LEVEL token
              (xapp-…, scope connections:write) names a websocket URL; every
              envelope on it is acknowledged first, then handled. The desktop
              opens no port and needs no public address, as with Telegram.
  sending     the Web API with the BOT token (xoxb-…), JSON bodies, urllib.

So Slack takes TWO tokens. `vibe channel manifest slack` prints the app's
manifest, which asks for exactly what this file uses: chat:write, im:history,
im:write and commands; the message.im event; interactivity; Socket Mode.

⛔ COMMANDS ARE `/vibe status`. Slack treats every message that starts with
"/" as a command of its own, so "/status" typed in the DM never reaches the
app (and Slack has a /status of its own besides). The manifest registers ONE
command, /vibe, and its text becomes "/status" here — the listener never knows
the difference.

⛔ EVERY CHAT IS THE OWNER'S USER ID. A message comes from a D… channel, a
command from wherever it was typed, a button press names both. Keyed by the
user (U…) they are all the same conversation, and chat.postMessage with a user
id posts to that user's DM with the app, which Slack's docs promise. An edit
needs the D… channel, so a message id here is "<channel>:<ts>".

⛔ PLAIN TEXT. mrkdwn is off, and &, < and > are escaped — Slack's docs require
it, since <@U…>, <!here> and <url|label> are parsed even with mrkdwn off. A
question's text goes in a plain_text section, which is shown as written.

⛔ THE TOKENS ARE IN EVERY REQUEST'S HEADER. No error and no log line carries
a header or the websocket URL (which holds a ticket).

VIBE_SLACK_API points it at another server — the tests run a fake one.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from vibe.channel import TransportError
from vibe.chatlink import Listener, connect, fetch, fit_raw, photo

LIMIT = 3900            # chat.postMessage: "limit the text field to 4,000"
SECTION = 2900          # a section block's text: 3000
BAD_TOKEN = {"invalid_auth", "not_authed", "token_revoked", "token_expired",
             "account_inactive", "not_allowed_token_type"}
COMMAND = "/vibe"
STYLE = {"Allow": "primary", "Decline": "danger"}


class SlackError(TransportError):
    pass


def _api() -> str:
    return (os.environ.get("VIBE_SLACK_API") or "https://slack.com/api").rstrip("/")


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fence(text: str) -> str:
    return "```\n" + escape(text.replace("```", "``​`")) + "\n```"


_LINK = re.compile(r"<((?:https?|mailto):[^|>]+)(?:\|([^>]*))?>")


def unescape(text: str) -> str:
    """What the person typed: Slack wraps links as <url> or <url|text> and
    escapes &, < and > in what it delivers."""
    text = _LINK.sub(lambda m: m.group(1).removeprefix("mailto:") if not m.group(2)
                     else m.group(2), text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def manifest(name: str = "vibe") -> dict:
    """The app, for Slack's "Create New App → From a manifest"."""
    return {
        "display_information": {
            "name": name,
            "description": "Your SynapseOS desktop's assistant",
        },
        "features": {
            "app_home": {"home_tab_enabled": False, "messages_tab_enabled": True,
                         "messages_tab_read_only_enabled": False},
            "bot_user": {"display_name": name, "always_online": True},
            "slash_commands": [{
                "command": COMMAND,
                "description": "Talk to vibe on your desktop: status, jobs, stop, run, help",
                "usage_hint": "status | jobs | stop | new | routines | run NAME | crew | help",
                "should_escape": False,
            }],
        },
        "oauth_config": {"scopes": {"bot": ["chat:write", "im:history", "im:write",
                                            "commands", "files:read", "files:write"]}},
        "settings": {
            "event_subscriptions": {"bot_events": ["message.im"]},
            "interactivity": {"is_enabled": True},
            "org_deploy_enabled": False,
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


class Slack(Listener):
    """One app. `name` is the transport's name in channel.json."""

    name = "slack"
    title = "Slack"
    prefix = COMMAND + " "

    def __init__(self, bot_token: str, app_token: str = ""):
        super().__init__()
        self._bot = bot_token
        self._app = app_token
        self.user_id = ""
        self.bot = ""
        self._names: dict[str, str] = {}

    # ── the one call every request goes through ─────────────────────────
    def call(self, method: str, wait: float = 30, app: bool = False, form: bool = False,
             **params):
        """`form`: the arguments go form-encoded, which every method takes —
        files.getUploadURLExternal takes nothing else."""
        tok = self._app if app else self._bot
        if not tok:
            raise SlackError("no app-level token — `vibe channel add slack` takes one",
                             fatal=True)
        headers = {"Authorization": f"Bearer {tok}"}
        if form:
            data = urllib.parse.urlencode({k: v if isinstance(v, str) else json.dumps(v)
                                           for k, v in params.items()}).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif params:
            data = json.dumps(params).encode()
            headers["Content-Type"] = "application/json; charset=utf-8"
        else:
            data = b""
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        for attempt in range(3):
            req = urllib.request.Request(f"{_api()}/{method}", data=data, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=wait) as r:
                    body = json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    try:
                        after = float(e.headers.get("Retry-After") or 1)
                    except (TypeError, ValueError):
                        after = 1.0
                    if after <= 5 and attempt < 2:
                        time.sleep(after)
                        continue
                    raise SlackError("Slack: too many requests", 429, after) from None
                raise SlackError(f"Slack answered HTTP {e.code}", e.code) from None
            except urllib.error.URLError as e:
                raise SlackError(f"cannot reach Slack: {e.reason}") from None
            except (OSError, ValueError) as e:
                raise SlackError(f"cannot reach Slack: {e}") from None
            if not isinstance(body, dict) or not body.get("ok"):
                err = str((body or {}).get("error") or "refused") if isinstance(body, dict) \
                    else "refused"
                which = "app-level token" if app else "bot token"
                raise SlackError(f"Slack: {err}" + (f" (the {which})" if err in BAD_TOKEN else ""),
                                 401 if err in BAD_TOKEN else 0, fatal=err in BAD_TOKEN)
            return body
        raise SlackError("Slack: too many requests", 429)

    # ── who the app is ──────────────────────────────────────────────────
    def me(self) -> str:
        """The bot's name — and the check that the bot token works."""
        r = self.call("auth.test", wait=15)
        self.user_id = str(r.get("user_id") or "")
        self.bot = str(r.get("user") or "")
        return self.bot

    def check_app_token(self) -> None:
        """The check that the app-level token works and Socket Mode is on.
        The URL it is given is never opened, and expires on its own."""
        self.call("apps.connections.open", wait=15, app=True)

    # ── sending ─────────────────────────────────────────────────────────
    def send(self, chat, text: str, *, buttons=None, reply_to=0,
             mono: bool = False) -> str:
        """Send `text` (in parts if it is long). Returns the FIRST part's id,
        "<channel>:<ts>". `buttons` is [(label, data)], one row, under the
        last part. `reply_to` is not used: a reply in Slack is a thread, and
        an answer tucked into a thread under the task is one nobody sees."""
        render = fence if mono else escape
        raw = fit_raw(text or "(empty)", SECTION if buttons else LIMIT, render)
        first = ""
        for i, piece in enumerate(raw):
            params = {"channel": str(chat), "unfurl_links": False, "unfurl_media": False,
                      "text": render(piece) or "(empty)", "mrkdwn": mono}
            if buttons and i == len(raw) - 1:
                params["blocks"] = [
                    {"type": "section",
                     "text": {"type": "plain_text", "text": piece or "(empty)", "emoji": False}},
                    {"type": "actions", "elements": [
                        {"type": "button", "action_id": data[:255], "value": data[:2000],
                         "text": {"type": "plain_text", "text": label[:75]},
                         **({"style": STYLE[label]} if label in STYLE else {})}
                        for label, data in buttons]}]
            r = self.call("chat.postMessage", **params)
            if not first:
                first = f"{r.get('channel', '')}:{r.get('ts', '')}"
        return first

    def fetch_photo(self, ref: dict) -> bytes:
        """A picture somebody sent. Slack's file addresses need the bot token
        and the files:read scope — and the token goes to Slack's own host
        and nowhere else."""
        import urllib.parse as up
        url = str(ref.get("url") or "")
        host = (up.urlparse(url).hostname or "").lower()
        ours = (up.urlparse(_api()).hostname or "").lower()
        if host != ours and not (host == "slack.com" or host.endswith(".slack.com")):
            raise SlackError("the picture is not on Slack, so the token was not sent")
        return fetch(url, {"Authorization": f"Bearer {self._bot}"}, title="Slack")

    def send_photo(self, chat, path: str, caption: str = "", reply_to=0) -> str:
        """Upload a picture into the DM: ask for a place to put it, put it
        there, then share it — Slack's three steps since files.upload was
        retired. Needs the files:write scope; an app made from an older
        manifest is refused with missing_scope until the scope is added."""
        name, data, ctype = photo(path)
        r = self.call("files.getUploadURLExternal", form=True, filename=name,
                      length=str(len(data)))
        url, fid = str(r.get("upload_url") or ""), str(r.get("file_id") or "")
        if not url or not fid:
            raise SlackError("Slack: no upload address given")
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/octet-stream"})
        try:
            with urllib.request.urlopen(req, timeout=60) as up:
                up.read()
        except urllib.error.HTTPError as e:
            raise SlackError(f"Slack refused the picture: HTTP {e.code}", e.code) from None
        except (urllib.error.URLError, OSError) as e:
            raise SlackError(f"cannot reach Slack: {e}") from None
        params = {"files": [{"id": fid, "title": caption[:250] or name}],
                  "channel_id": str(chat)}
        if caption:
            params["initial_comment"] = caption[:3000]
        self.call("files.completeUploadExternal", form=True, wait=60, **params)
        return fid

    def edit(self, chat, msg, text: str) -> None:
        """Replace a message's text, and take its buttons away — by naming
        the blocks it keeps, since chat.update keeps old blocks it is not
        told about."""
        channel, _, ts = str(msg).partition(":")
        piece = fit_raw(text or "(empty)", SECTION, escape)[0]
        self.call("chat.update", channel=channel, ts=ts, text=escape(piece),
                  blocks=[{"type": "section",
                           "text": {"type": "plain_text", "text": piece, "emoji": False}}])

    def answer_button(self, query: str, text: str = "", notice: bool = True) -> None:
        """The press was acknowledged when it arrived. Something the presser
        needs to hear is a message in their DM; "Allowed." is not — the
        question's own edit says it. `query` is the presser's user id."""
        if text and notice and query:
            self.call("chat.postMessage", channel=str(query), text=escape(text),
                      mrkdwn=False, wait=15)

    def typing(self, chat) -> None:
        """Slack shows a bot typing only to apps of a kind this is not."""

    def set_commands(self, commands) -> None:
        """Slack's commands come from the manifest; there is nothing to set."""

    # ── Socket Mode ─────────────────────────────────────────────────────
    def session(self) -> None:
        url = str(self.call("apps.connections.open", wait=15, app=True).get("url") or "")
        if not url:
            raise SlackError("Slack did not say where to connect")
        ws = connect(url, self.title)
        self._ws = ws
        from websockets.exceptions import ConnectionClosed
        try:
            while not self.stopping():
                try:
                    raw = ws.recv(timeout=5)
                except TimeoutError:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if kind == "hello":
                    self.up.set()
                    continue
                if kind == "disconnect":
                    if msg.get("reason") == "link_disabled":
                        raise SlackError("Socket Mode is turned off in the Slack app's "
                                         "settings", retry_after=60)
                    return                      # a fresh URL, at once
                eid = msg.get("envelope_id")
                if not eid:
                    continue
                ack = {"envelope_id": eid}
                payload = msg.get("payload") or {}
                if kind == "slash_commands" and not str(payload.get("channel_id", "")).startswith("D"):
                    # Typed in a channel: the answer goes to the app's DM.
                    ack["payload"] = {"text": "vibe answers in its Messages tab."}
                # Acknowledged FIRST: Slack wants it within three seconds,
                # whatever the handling then costs.
                ws.send(json.dumps(ack))
                if kind == "events_api":
                    self._event(payload.get("event") or {})
                elif kind == "interactive":
                    self._interactive(payload)
                elif kind == "slash_commands":
                    self._command(payload)
        except ConnectionClosed:
            if self.stopping():
                return
            raise SlackError("the Slack connection closed") from None

    def _name(self, user: str) -> str:
        return self._names.get(user, user)

    def _event(self, e: dict) -> None:
        # A message with pictures is subtype file_share; every other subtype
        # (edits, joins, a bot's own) is not somebody asking for something.
        if (e.get("type") != "message" or e.get("subtype") not in (None, "", "file_share")
                or e.get("bot_id")):
            return
        user = str(e.get("user") or "")
        if not user or user == self.user_id:
            return
        channel, ts = str(e.get("channel") or ""), str(e.get("ts") or "")
        thread = str(e.get("thread_ts") or "")
        try:
            date = float(ts)
        except ValueError:
            date = 0.0
        text = unescape(e.get("text") or "")
        photos = [{"url": str(f.get("thumb_1024") or f.get("url_private_download")
                              or f.get("url_private") or ""),
                   "name": str(f.get("name") or "picture")}
                  for f in e.get("files") or []
                  if str(f.get("mimetype") or "").startswith("image/")]
        self.emit({"type": "message", "user": user, "name": self._name(user),
                   "chat": user, "private": e.get("channel_type") == "im",
                   "text": text, "msg": f"{channel}:{ts}",
                   "reply_to": f"{channel}:{thread}" if thread and thread != ts else "",
                   "date": date, "photos": photos,
                   "other": not text and not photos and bool(e.get("files"))})

    def _interactive(self, p: dict) -> None:
        if p.get("type") != "block_actions":
            return
        user = p.get("user") or {}
        uid = str(user.get("id") or "")
        if not uid:
            return
        if user.get("username"):
            self._names[uid] = "@" + str(user["username"])
        box = p.get("container") or {}
        channel = str(box.get("channel_id") or (p.get("channel") or {}).get("id") or "")
        ts = str(box.get("message_ts") or (p.get("message") or {}).get("ts") or "")
        for a in p.get("actions") or []:
            self.emit({"type": "button", "user": uid, "name": self._name(uid),
                       "chat": uid, "msg": f"{channel}:{ts}",
                       "data": str(a.get("value") or a.get("action_id") or ""),
                       "query": uid})

    def _command(self, p: dict) -> None:
        uid = str(p.get("user_id") or "")
        if not uid:
            return
        if p.get("user_name"):
            self._names[uid] = "@" + str(p["user_name"])
        words = (p.get("text") or "").strip()
        self.emit({"type": "message", "user": uid, "name": self._name(uid),
                   "chat": uid, "private": True,
                   "text": "/" + (words or "help"), "msg": "", "reply_to": "",
                   "date": time.time()})
