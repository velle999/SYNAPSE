"""chatlink.py — what the chat app clients share: cutting text to an app's
limit, and a websocket that keeps itself open (Discord's Gateway, Slack's
Socket Mode).

Telegram is long-polled: each poll() is one HTTPS request, and the listener's
loop is the whole story. Discord and Slack PUSH — messages and button presses
arrive only on a websocket the client holds open, with its own heartbeat,
reconnects and resumes. `Listener` turns that into the same poll() the
listener already calls: a thread owns the socket and queues plain events;
poll() waits for them, up to its timeout, exactly as a long poll would.

⛔ A DROPPED CONNECTION IS NOT THE LISTENER'S PROBLEM. The thread reconnects
on its own (with a backoff that resets once a connection has lived a minute),
and poll() raises only what reconnecting cannot fix — a token the app refuses,
an intent it will not grant — as a `fatal` TransportError, so the service
stops and says why instead of hammering a refusal all night.

⛔ python-websockets IS AN OPTDEPEND, imported here and nowhere else, and only
when a socket is opened. Sending to Discord or Slack is plain HTTPS and needs
nothing; a job's answer goes out without it.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os
import sys
import threading
import time

from vibe.channel import TransportError, websockets_missing

# A connection that lived this long was a good one: the next failure starts
# the backoff over instead of doubling it.
HEALTHY = 60
BACKOFF_MAX = 60


# A picture sent to a phone (vibe/pictures.py png()), by what it is.
PHOTO_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}


def photo(path: str) -> tuple[str, bytes, str]:
    """(file name, bytes, content type) of a picture to upload."""
    name = os.path.basename(path)
    with open(path, "rb") as f:
        data = f.read()
    return name, data, PHOTO_TYPES.get(os.path.splitext(name)[1].lower(), "application/octet-stream")


# A picture sent to vibe is fetched at most this large (vibe/pictures.py
# keeps nothing bigger), in this long.
FETCH_MAX = 20 * 1024 * 1024


def fetch(url: str, headers: dict | None = None, title: str = "the app") -> bytes:
    """The bytes at `url` (http or https only), at most FETCH_MAX."""
    import urllib.error
    import urllib.request
    from vibe.channel import TransportError
    if not url.startswith(("https://", "http://")):
        raise TransportError(f"{title} gave no address for the picture")
    req = urllib.request.Request(url)
    # ⚠ UNREDIRECTED: urllib copies a request's headers onto a redirect, to
    # whatever host it names, and a Slack token must reach Slack alone.
    for k, v in (headers or {}).items():
        req.add_unredirected_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read(FETCH_MAX + 1)
    except urllib.error.HTTPError as e:
        raise TransportError(f"{title} refused the picture: HTTP {e.code}", e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise TransportError(f"cannot fetch the picture from {title}: {e}") from None
    if len(data) > FETCH_MAX:
        raise TransportError(f"the picture is over {FETCH_MAX // (1024 * 1024)} MB")
    return data


def albums(events: list) -> list:
    """Messages that are one album (Telegram sends each of its pictures as a
    message of its own, sharing a `group`) as one message: every picture,
    and the words the first that had any."""
    out = []
    for ev in events:
        g = ev.get("group") if ev.get("type") == "message" else ""
        prev = out[-1] if out else None
        if g and prev is not None and prev.get("group") == g and prev.get("user") == ev.get("user"):
            prev["photos"] = list(prev.get("photos") or []) + list(ev.get("photos") or [])
            if not prev.get("text") and ev.get("text"):
                prev["text"] = ev["text"]
            prev["other"] = False
            continue
        out.append(dict(ev))
    return out


def multipart(fields: dict, files: list) -> tuple[bytes, str]:
    """A multipart/form-data body and its Content-Type: `fields` {name:
    text}, `files` [(field, file name, bytes, content type)]."""
    boundary = "vibe-" + os.urandom(12).hex()
    out = []
    for k, v in fields.items():
        out += [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'.encode(),
                str(v).encode(), b"\r\n"]
    for field, name, data, ctype in files:
        name = "".join(ch for ch in name if ch not in '"\\\r\n') or "picture"
        out += [(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                 f'filename="{name}"\r\nContent-Type: {ctype}\r\n\r\n').encode(), data, b"\r\n"]
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


def split(text: str, size: int) -> list[str]:
    """`text` in pieces of at most `size` characters, split at a line break
    when one is in the last quarter of a piece."""
    text = text or ""
    out = []
    while len(text) > size:
        cut = text.rfind("\n", size * 3 // 4, size)
        if cut <= 0:
            cut = size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    out.append(text)
    return out


def fit_raw(text: str, limit: int, render=lambda s: s) -> list[str]:
    """`text` in pieces whose RENDERED form (escaped, fenced) is at most
    `limit` — escaping can double a piece, so the raw size shrinks until
    every rendered piece fits. Returns the pieces as written."""
    size = limit
    while True:
        raw = split(text, size)
        if all(len(render(p)) <= limit for p in raw) or size <= 64:
            return raw
        size = max(64, size * 3 // 4)


def fit(text: str, limit: int, render=lambda s: s) -> list[str]:
    """fit_raw(), rendered."""
    return [render(p)[:limit] for p in fit_raw(text, limit, render)]


def _log(msg: str) -> None:
    print(f"vibe channel: {msg}", file=sys.stderr, flush=True)


def connect(url: str, title: str, headers: dict | None = None):
    """A websocket to `url`, or TransportError — fatal when python-websockets
    is missing, since no retry will install it."""
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import connect as _connect
    except ImportError:
        raise TransportError(websockets_missing(), fatal=True) from None
    try:
        return _connect(url, open_timeout=20, close_timeout=5,
                        max_size=8 * 1024 * 1024,
                        additional_headers=headers or None,
                        user_agent_header="vibe (SynapseOS)")
    except (OSError, TimeoutError, WebSocketException) as e:
        raise TransportError(f"cannot reach {title}: {e}") from None


def closed_code(e) -> int:
    """The close code the app sent, from websockets' ConnectionClosed."""
    rcvd = getattr(e, "rcvd", None)
    return int(getattr(rcvd, "code", 0) or 0)


class Listener:
    """A thread that holds the app's websocket and queues what arrives.

    A subclass writes session(): one connection, from opening to its end. It
    returns to be reconnected at once (the app asked for that), or raises
    TransportError — fatal to stop, anything else to wait and try again."""

    title = "the chat app"

    def __init__(self):
        self._cond = threading.Condition()
        self._events: list[dict] = []
        self._fatal: TransportError | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._ws = None
        self.up = threading.Event()     # a session is connected now
        self.log = _log

    # ── what channeld calls ─────────────────────────────────────────────
    def poll(self, offset, timeout: float = 50):
        """What arrived, waiting up to `timeout` for the first of it. The
        offset is Telegram's idea; it comes back unchanged."""
        self.start()
        end = time.monotonic() + timeout
        with self._cond:
            while not self._events and self._fatal is None and not self._stopping.is_set():
                left = end - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(left)
            if self._fatal is not None and not self._events:
                raise self._fatal
            got, self._events = self._events, []
        return got, offset

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name=f"vibe-{self.title.lower()}")
            self._thread.start()

    def close(self) -> None:
        self._stopping.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:                       # noqa: BLE001
                pass
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(10)

    # ── for the subclass ────────────────────────────────────────────────
    def emit(self, ev: dict) -> None:
        with self._cond:
            self._events.append(ev)
            self._cond.notify_all()

    def stopping(self) -> bool:
        return self._stopping.is_set()

    def session(self) -> None:
        raise NotImplementedError

    # ── the thread ──────────────────────────────────────────────────────
    def _run(self) -> None:
        delay = 0.0
        while not self._stopping.is_set():
            began = time.monotonic()
            try:
                self.session()
                delay = 0.5
            except TransportError as e:
                if self._stopping.is_set():
                    break
                if e.fatal:
                    with self._cond:
                        self._fatal = e
                        self._cond.notify_all()
                    return
                if time.monotonic() - began > HEALTHY:
                    delay = 0
                delay = e.retry_after or min(BACKOFF_MAX, max(2.0, delay * 2))
                self.log(f"{e} — connecting again in {delay:.0f}s")
            except Exception as e:                  # noqa: BLE001
                if self._stopping.is_set():
                    break
                delay = min(BACKOFF_MAX, max(2.0, delay * 2))
                self.log(f"the {self.title} connection failed: "
                         f"{type(e).__name__}: {e} — connecting again in {delay:.0f}s")
            finally:
                self.up.clear()
                ws, self._ws = self._ws, None
                if ws is not None:
                    try:
                        # ⚠ NOT 1000. Discord ends the session on a 1000 or
                        # 1001 close and the bot shows offline; any other code
                        # keeps it resumable. Slack does not care.
                        ws.close(4000)
                    except Exception:               # noqa: BLE001
                        pass
            self._stopping.wait(delay)
