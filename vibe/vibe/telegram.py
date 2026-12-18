"""telegram.py — the Telegram Bot API, as much of it as the chat channel uses.

Long polling (getUpdates), never a webhook: the desktop opens no port and
needs no public address, and a laptop that sleeps simply picks its messages up
when it wakes. Plain urllib, JSON in and out; no SDK.

Every message goes out as PLAIN TEXT, never with a parse mode. A tool's
arguments and a model's answer are text nobody escaped, and in Markdown or HTML
mode one stray `<` or `_` makes Telegram refuse the whole message. Tables go
out monospaced through a `pre` entity, which needs no escaping either.

⛔ THE TOKEN IS IN EVERY URL (`/bot<token>/<method>`). Nothing here puts a URL
in an exception or a log line; the errors say what Telegram said, or what the
network did, and nothing else.

VIBE_TELEGRAM_API points it at another server — the tests run a fake one.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from vibe.channel import TransportError
from vibe.chatlink import fetch, multipart, photo, split

# Telegram's limit is 4096 characters a message; a long answer is sent in
# parts of at most this many, split at a line where one is near.
PART = 3900


class TelegramError(TransportError):
    """What Telegram (or the network) said. `code` is Telegram's error_code —
    401 a token it refuses, 409 another poller or a webhook, 429 too many —
    and 0 when Telegram was never reached."""

    def __init__(self, message: str, code: int = 0, retry_after: int = 0):
        super().__init__(message, code, retry_after, fatal=code == 401)
        self.conflict = code == 409


def _api() -> str:
    return (os.environ.get("VIBE_TELEGRAM_API") or "https://api.telegram.org").rstrip("/")


def _utf16_len(text: str) -> int:
    """Telegram counts entity offsets in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def parts(text: str, size: int = PART) -> list[str]:
    """`text` in pieces Telegram will take, split at a line break when one is
    in the last quarter of a piece."""
    return split(text, size)


class Telegram:
    """One bot. `name` is the transport's name in channel.json."""

    name = "telegram"
    title = "Telegram"
    prefix = "/"

    def __init__(self, token: str):
        self._token = token
        self.user_id = ""

    # ── the one call everything goes through ─────────────────────────────
    def call(self, method: str, wait: float = 30, _files=None, **params):
        """`wait` is how long the HTTP request may take; `params` are the
        method's own (getUpdates has a `timeout` of its own). `_files`, when
        given, is [(field, name, bytes, type)] and the request is a form."""
        if _files:
            data, ctype = multipart({k: v if isinstance(v, str) else json.dumps(v)
                                     for k, v in params.items()}, _files)
        else:
            data, ctype = json.dumps(params).encode(), "application/json"
        req = urllib.request.Request(
            f"{_api()}/bot{self._token}/{method}", data=data,
            headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=wait) as r:
                body = json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            # Telegram answers a refusal with a status AND a JSON body saying
            # why; the body is the useful half.
            try:
                body = json.loads(e.read() or b"{}")
            except (ValueError, OSError):
                raise TelegramError(f"Telegram answered HTTP {e.code}", e.code) from None
        except urllib.error.URLError as e:
            raise TelegramError(f"cannot reach Telegram: {e.reason}") from None
        except (OSError, ValueError) as e:
            raise TelegramError(f"cannot reach Telegram: {e}") from None
        if not isinstance(body, dict) or not body.get("ok"):
            body = body if isinstance(body, dict) else {}
            raise TelegramError(
                str(body.get("description") or "Telegram refused the request"),
                int(body.get("error_code") or 0),
                int((body.get("parameters") or {}).get("retry_after") or 0))
        return body.get("result")

    # ── what the channel uses ────────────────────────────────────────────
    def me(self) -> str:
        """The bot's @name — and the check that the token works."""
        r = self.call("getMe", wait=15) or {}
        self.user_id = str(r.get("id") or "")
        return r.get("username") or ""

    def poll(self, offset: int, timeout: int = 50) -> tuple[list[dict], int]:
        """Wait up to `timeout` seconds for messages and button presses.

        Returns them as plain events, and the offset to ask from next —
        asking from it is what tells Telegram these were received."""
        got = self.call("getUpdates", wait=timeout + 15, offset=offset,
                        timeout=timeout,
                        allowed_updates=["message", "callback_query"])
        events, nxt = [], offset
        for u in got or []:
            nxt = max(nxt, int(u.get("update_id", 0)) + 1)
            ev = self._event(u)
            if ev:
                events.append(ev)
        return events, nxt

    @staticmethod
    def _who(user: dict) -> str:
        if user.get("username"):
            return "@" + user["username"]
        return (user.get("first_name") or "") or str(user.get("id", ""))

    def _event(self, u: dict) -> dict | None:
        if "message" in u:
            m = u["message"]
            text = m.get("text")
            if text is None:
                text = m.get("caption") or ""
            chat = m.get("chat") or {}
            user = m.get("from") or {}
            photos = self._photos(m)
            return {"type": "message", "user": int(user.get("id") or 0),
                    "name": self._who(user), "chat": int(chat.get("id") or 0),
                    "private": chat.get("type") == "private",
                    "text": text, "msg": int(m.get("message_id") or 0),
                    "reply_to": int((m.get("reply_to_message") or {})
                                    .get("message_id") or 0),
                    "date": int(m.get("date") or 0), "photos": photos,
                    "group": str(m.get("media_group_id") or ""),
                    "other": not m.get("text") and not m.get("caption") and not photos}
        if "callback_query" in u:
            q = u["callback_query"]
            m = q.get("message") or {}
            user = q.get("from") or {}
            return {"type": "button", "user": int(user.get("id") or 0),
                    "name": self._who(user),
                    "chat": int((m.get("chat") or {}).get("id") or 0),
                    "msg": int(m.get("message_id") or 0),
                    "data": q.get("data") or "", "query": q.get("id") or ""}
        return None

    # A photo comes in several sizes; this is the size a model is given
    # (vibe/pictures.py MODEL_EDGE), so the largest that is no bigger.
    EDGE = 1600

    @classmethod
    def _photos(cls, m: dict) -> list[dict]:
        """The pictures a message carries: a photo, or an image sent as a
        file. Each is {"file": file_id, "name"} for fetch_photo()."""
        out = []
        sizes = [p for p in (m.get("photo") or []) if p.get("file_id")]
        if sizes:
            fit = [p for p in sizes if max(p.get("width", 0), p.get("height", 0)) <= cls.EDGE]
            pick = (max(fit, key=lambda p: p.get("width", 0) * p.get("height", 0)) if fit
                    else min(sizes, key=lambda p: p.get("width", 0) * p.get("height", 0)))
            out.append({"file": pick["file_id"], "name": "photo.jpg"})
        doc = m.get("document") or {}
        if str(doc.get("mime_type") or "").startswith("image/") and doc.get("file_id"):
            out.append({"file": doc["file_id"], "name": doc.get("file_name") or "picture"})
        return out

    def fetch_photo(self, ref: dict) -> bytes:
        """A picture somebody sent, by the reference its message carried."""
        f = self.call("getFile", wait=30, file_id=str(ref.get("file") or "")) or {}
        path = str(f.get("file_path") or "")
        if not path:
            raise TelegramError("Telegram gave no file for the picture")
        return fetch(f"{_api()}/file/bot{self._token}/{path}", title="Telegram")

    def send(self, chat: int, text: str, *, buttons=None, reply_to: int = 0,
             mono: bool = False) -> int:
        """Send `text` (in parts if it is long). Returns the FIRST part's id —
        the one a reply or an edit refers to. `buttons` is [(label, data)],
        one row, put on the last part."""
        first = 0
        pieces = parts(text)
        for i, piece in enumerate(pieces):
            params = {"chat_id": chat, "text": piece or "(empty)",
                      "link_preview_options": {"is_disabled": True}}
            if mono and piece:
                params["entities"] = [{"type": "pre", "offset": 0,
                                       "length": _utf16_len(piece)}]
            if reply_to and i == 0:
                params["reply_parameters"] = {"message_id": reply_to,
                                              "allow_sending_without_reply": True}
            if buttons and i == len(pieces) - 1:
                params["reply_markup"] = {"inline_keyboard": [[
                    {"text": label, "callback_data": data}
                    for label, data in buttons]]}
            r = self.call("sendMessage", **params) or {}
            if not first:
                first = int(r.get("message_id") or 0)
        return first

    def send_photo(self, chat, path: str, caption: str = "", reply_to=0) -> int:
        """Send a picture (a PNG, JPEG, GIF or WebP file). One Telegram will
        not take as a photo — too large, too long and thin — goes as a file."""
        name, data, ctype = photo(path)
        params = {"chat_id": chat}
        if caption:
            params["caption"] = caption[:1024]
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to,
                                          "allow_sending_without_reply": True}
        method, field = ("sendAnimation", "animation") if ctype == "image/gif" else ("sendPhoto", "photo")
        try:
            r = self.call(method, wait=60, _files=[(field, name, data, ctype)], **params)
        except TelegramError as e:
            if e.code != 400:
                raise
            r = self.call("sendDocument", wait=60, _files=[("document", name, data, ctype)],
                          **params)
        return int((r or {}).get("message_id") or 0)

    def edit(self, chat: int, msg: int, text: str) -> None:
        """Replace a message's text, and take its buttons away.

        ⚠ AN EMPTY KEYBOARD, SAID OUTRIGHT. The Bot API does not say what an
        edit without reply_markup does to the buttons already there, and an
        Allow left under an answered question would be pressed again."""
        self.call("editMessageText", chat_id=chat, message_id=msg,
                  text=parts(text)[0] or "(empty)",
                  link_preview_options={"is_disabled": True},
                  reply_markup={"inline_keyboard": []})

    def answer_button(self, query: str, text: str = "", notice: bool = True) -> None:
        """Telegram shows a spinner on a pressed button until this is called.
        `text` is a toast either way; `notice` (it is news to the presser, not
        just "Allowed.") matters to the apps where it would be a message."""
        params = {"callback_query_id": query}
        if text:
            params["text"] = text[:190]
        self.call("answerCallbackQuery", wait=15, **params)

    def typing(self, chat: int) -> None:
        self.call("sendChatAction", wait=15, chat_id=chat, action="typing")

    def set_commands(self, commands: list[tuple]) -> None:
        """The menu Telegram shows beside the message box, private chats only.
        `commands` is [(name, what it does, its argument or "")]."""
        self.call("setMyCommands", wait=15,
                  commands=[{"command": c[0], "description": c[1]} for c in commands],
                  scope={"type": "all_private_chats"})
