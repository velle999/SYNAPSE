"""
notify.py — the two ways the assistant reaches somebody who is not looking at it.

A toast on the desktop, and a short sound. Both exist for the same reason: the
hands-free assistant runs as a user service with no window, and dictation runs
from a keybind whose stdout is /dev/null, so anything either of them printed
would be read by nobody.

⛔ NEITHER MAY WRITE TO STDOUT. `vibe serve`'s stdout is the chat window's
protocol pipe, and a child that inherited it could write into the record
stream. Every child here gets /dev/null for all three descriptors.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

import os
import shutil
import subprocess


def toast(summary: str, body: str = "", replace: str = "",
          timeout: int = 5000) -> str:
    """Put a message on the desktop, and return the id it can be updated through.

    ⛔ THE KEYBIND HAS NOWHERE TO PRINT. Super+Shift+V reaches `voice type`
    through synui's spawn(), which is `/bin/sh -c` with stdout and stderr on
    /dev/null. Every word that verb writes to the terminal — "heard nothing", a
    missing wtype, the transcription itself — is discarded before anybody sees
    it, and on a twelve-second listen with no indicator that is indistinguishable
    from a key that does nothing. Which is exactly how it was reported.

    An empty return is not a failure: a box with no notification daemon still
    works, it just does it quietly. synui answers this itself (src/notif.c),
    so on this desktop there is always one.
    """
    if not shutil.which("notify-send"):
        return ""
    argv = ["notify-send", "-a", "synui", "--print-id", "-t", str(timeout)]
    if replace:
        argv += ["--replace-id", replace]
    argv += ["--", summary, body] if body else ["--", summary]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
        return r.stdout.strip()
    except Exception:
        # An indicator that could raise would take the caller down with it.
        return ""


# The freedesktop theme's short two-note "message" (0.3 s). Named rather than
# a file so a sound theme that ships its own `message` is the one heard.
DEFAULT_CHIME = "message"
_FREEDESKTOP = "/usr/share/sounds/freedesktop/stereo"


def _sound_file(sound: str) -> str:
    """A path for a sound id or a path, for the players that take only files."""
    if os.path.isabs(sound):
        return sound if os.path.isfile(sound) else ""
    for ext in ("oga", "ogg", "wav"):
        p = os.path.join(_FREEDESKTOP, f"{sound}.{ext}")
        if os.path.isfile(p):
            return p
    return ""


def chime(sound: str = DEFAULT_CHIME) -> bool:
    """Play a short sound and return at once. False when nothing could.

    `sound` is an XDG sound id ("message", "bell") or an absolute path.

    ⚠ DETACHED, NEVER WAITED ON. The caller is about to start a turn that may
    load a model; a chime that held it up would delay the answer it announces.
    """
    if not sound:
        return False
    argv = None
    if not os.path.isabs(sound) and shutil.which("canberra-gtk-play"):
        # canberra resolves the id through the XDG sound theme, the same way
        # synui-sound does, so the desktop's own theme is honoured.
        argv = ["canberra-gtk-play", "-i", sound, "-d", "vibe"]
    else:
        path = _sound_file(sound)
        if not path:
            return False
        for player in ("pw-play", "paplay"):
            if shutil.which(player):
                argv = [player, path]
                break
    if argv is None:
        return False
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False
