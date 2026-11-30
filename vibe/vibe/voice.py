"""
voice.py — the assistant speaks and listens, using the engine already on the box.

⛔ THIS IMPLEMENTS NEITHER HALF. synapse-voice ships the speech engine — chibi's
recorder and voice (piper for speech, faster-whisper for hearing), vendored with
their models — and it carries a year of things only learned by using it: that
libportaudio hard-links libjack and merely initialising it can segfault the
process, that whisper hallucinates "thanks for watching" at room noise, how to
find a capture device on a box whose card 0 cannot record, a laptop mic that
sits at a DC offset. A second implementation here would be a second set of
those lessons, learned again.

So this imports synapse-voice's engine and wraps it. One engine on the machine,
used by dictation, the screen reader, the assistant and chibi. It used to be
chibi's app directory, which made three accessibility features depend on the
companion app. Where the engine is not installed, speech falls back to espeak-ng
and hearing says what is missing rather than pretending.

⚠ THE ENGINE'S MODULES PRINT TO STDOUT — "[TTS] Found piper Python module" and
friends — and vibe's stdout IS the chat window's protocol pipe. A stray line
there is not a cosmetic problem: the window parses every line as a TSV record,
so one banner is a malformed record and the tag it starts with decides what the
window does with it. Every call into the engine below is made with stdout
redirected to stderr for that reason.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

import contextlib
import os
import shutil
import subprocess
import sys
import threading
import time

_VOICE = "/usr/lib/synapse-voice"
_ENGINE = _VOICE + "/engine"
_ENGINE_DEPS = _VOICE + "/pydeps"
_STT_MODEL = "/usr/share/faster-whisper/small"


@contextlib.contextmanager
def _quiet():
    """The engine's modules talk. Send it to stderr, where it belongs."""
    with contextlib.redirect_stdout(sys.stderr):
        yield


def _engine_python() -> str:
    """The python minor version synapse-voice was built for, or ""."""
    try:
        with open(_VOICE + "/python-version") as f:
            return f.read().strip()
    except OSError:
        return ""


def _python_matches() -> bool:
    """Its vendored wheels load only under the python they were built for.

    After a python upgrade they fail on import, deep inside, as something that
    reads like a broken package. Asked first so why_deaf() can say which.
    """
    return _engine_python() == "%d.%d" % sys.version_info[:2]


def engine_available() -> bool:
    return (os.path.isdir(_ENGINE) and os.path.isdir(_ENGINE_DEPS)
            and _python_matches())


def _add_engine_path():
    for p in (_ENGINE_DEPS, _ENGINE):
        if p not in sys.path:
            sys.path.insert(0, p)


# How long one dictation listens for. Named because the indicator has to say
# it — a countdown that disagreed with the recorder would be worse than none —
# and a number spelled twice is a number that drifts.
LISTEN_SECONDS = 12.0


class Voice:
    """Speech out and speech in, whichever engines this box actually has.

    ⚠ EVERYTHING IS LAZY. onnxruntime and ctranslate2 are tens of megabytes of
    shared objects between them, and a desktop that never turns voice on must
    not pay for loading them — which on a cold cache is seconds, in the middle
    of the first answer.
    """

    def __init__(self):
        self._out = None            # the engine's VoiceOutput, or None
        self._in = None             # the engine's VoiceInput, or None
        self._out_tried = False
        self._in_tried = False
        self._espeak_pid = None
        self._espeak = None         # its Popen, so busy() can ask after it
        self._lock = threading.Lock()

    # ── speaking ────────────────────────────────────────────────────────
    def _tts(self):
        if self._out_tried:
            return self._out
        self._out_tried = True
        if engine_available():
            try:
                _add_engine_path()
                with _quiet():
                    from voice_output import VoiceOutput
                    self._out = VoiceOutput()
            except Exception:
                self._out = None
        return self._out

    def speak(self, text: str) -> str:
        """Say it. Returns which engine did, or "" if none could."""
        text = (text or "").strip()
        if not text:
            return ""
        tts = self._tts()
        if tts is not None:
            try:
                with _quiet():
                    tts.speak_now(text)
                return "piper"
            except Exception:
                pass
        if shutil.which("espeak-ng"):
            self.stop()
            # Detached with the pipes on /dev/null: the caller may be the serve
            # loop, whose stdout is the protocol, and a child that inherits it
            # can write into the record stream.
            p = subprocess.Popen(["espeak-ng", "--", text],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 stdin=subprocess.DEVNULL,
                                 start_new_session=True)
            self._espeak_pid = p.pid
            self._espeak = p
            return "espeak-ng"
        return ""

    def stop(self):
        """Silence whatever is being said."""
        if self._out is not None:
            try:
                with _quiet():
                    self._out.stop()
            except Exception:
                pass
        if self._espeak_pid:
            try:
                os.kill(self._espeak_pid, 15)
            except OSError:
                pass
            self._espeak_pid = None
            self._espeak = None

    def busy(self) -> bool:
        """Is something still being said, by either engine?

        The hands-free listener asks before it listens again. A microphone
        opened while the answer is still coming out of the speakers hears the
        answer, and inside the follow-up window that is a line it would take as
        the next request.
        """
        out = self._out
        try:
            if out is not None and out.busy:
                return True
        except Exception:
            pass
        p = self._espeak
        return p is not None and p.poll() is None

    def wait(self, timeout: float = 120.0) -> None:
        """Block until what was queued has actually been said.

        ⛔ speak() IS NON-BLOCKING AND THE WORKER IS A DAEMON THREAD. The
        engine's VoiceOutput takes an utterance onto a queue and synthesises it on a
        background thread — right for a window that runs for hours, fatal for a
        one-shot CLI, because the interpreter kills a daemon thread on the way
        out. `vibe voice say` enqueued, returned "piper" and exited in
        milliseconds, so the utterance died mid-queue and NOTHING WAS EVER
        HEARD: every syn-speak surface (the Super+U selection key, the "Speech
        is on" confirmation, and the whole syn-speak.service announcer) called
        this and reported success in silence. Exit 0, no error, no sound.

        Only the piper path needs it. The espeak-ng fallback is started with
        start_new_session=True precisely so it outlives us, and waiting on that
        would undo the thing that makes it work.

        Bounded rather than open-ended: a synthesiser that wedges must cost a
        delay, not a `vibe` that never returns. The ceiling matches the 120s
        voice_output already puts on its own subprocess calls.
        """
        out = self._out
        if out is None:
            return
        deadline = time.monotonic() + timeout
        try:
            while out.busy and time.monotonic() < deadline:
                time.sleep(0.05)
        except Exception:
            # `busy` reaches into the engine's object; a speech tool that raised on
            # the way out would be worse than one that stops waiting.
            pass

    # ── listening ───────────────────────────────────────────────────────
    def _stt(self):
        if self._in_tried:
            return self._in
        self._in_tried = True
        if not engine_available():
            return None
        try:
            _add_engine_path()
            with _quiet():
                import voice_input as _vi
                # The engine picks the microphone itself (ALSA's `pipewire`
                # PCM, which follows the desktop's default source). vibe used to
                # set CHIBI_MIC_DEVICE for chibi copies older than that fix;
                # synapse-voice is built from a commit after it, so there is no
                # older copy left to correct, and a second owner of "which
                # microphone" would only outrank the engine the day they
                # disagreed.
                VoiceInput = _vi.VoiceInput
                # ⚠ THE MODEL DIRECTORY, NOT THE MODEL NAME. A bare name sends
                # faster-whisper to HuggingFace on first use — ~461MB for the
                # `small` this now points at — so a box with no network comes
                # up deaf, and the failure is a stall rather than a message.
                # synapse-voice packages the converted model at that path.
                self._in = VoiceInput(model_dir=_STT_MODEL if
                                      os.path.isdir(_STT_MODEL) else "")
        except Exception:
            self._in = None
        return self._in

    def prepare(self) -> bool:
        """Load the speech engine up front. True when this box can listen.

        listen() does this on its way in, which is right for a library and
        wrong for an indicator: faster-whisper takes seconds to load on a cold
        cache and THE MICROPHONE IS NOT OPEN FOR ANY OF IT. "Speak now" shown
        before this returns is an invitation to talk into nothing, and the
        words are simply gone. Idempotent — listen() finds the same cached
        engine, so calling both costs one load.
        """
        return self._stt() is not None

    def why_deaf(self) -> str:
        """One sentence naming what is missing, for a box that cannot listen."""
        if not (os.path.isdir(_ENGINE) and os.path.isdir(_ENGINE_DEPS)):
            return ("dictation needs the speech engine — "
                    "synpkg install synapse-voice")
        if not _python_matches():
            return ("the speech engine was built for python %s — "
                    "rebuild synapse-voice" % (_engine_python() or "unknown"))
        if not os.path.isdir(_STT_MODEL):
            return (f"the speech model is missing ({_STT_MODEL}) — "
                    "reinstall synapse-voice")
        return "the speech engine would not start (see the log)"

    def listen(self, seconds: float = LISTEN_SECONDS) -> tuple[str, str]:
        """Capture one utterance and transcribe it.

        Returns (text, error). Exactly one of them is set.

        ⚠ BOUNDED. The engine's recorder ends a capture on silence, but a room with
        a fan in it can hold the threshold open — and a dictation that never
        returns is indistinguishable from one that failed.
        """
        stt = self._stt()
        if stt is None:
            return "", self.why_deaf()
        with self._lock:
            try:
                with _quiet():
                    stt.start_listening()
                deadline = time.time() + seconds
                while time.time() < deadline:
                    with _quiet():
                        text = stt.get_transcription()
                    if text:
                        return text.strip(), ""
                    time.sleep(0.1)
                return "", "heard nothing"
            except Exception as e:
                return "", f"the microphone could not be opened: {e}"
            finally:
                try:
                    with _quiet():
                        stt.stop_listening()
                except Exception:
                    pass

    def meter(self, seconds: float, report) -> str:
        """Measure the microphone the way listen() hears it, for `vibe voice level`.

        Calls report(peak, speech) for every chunk the recorder delivers (64 ms
        at the engine's rate): `peak` is the chunk's loudest sample as a
        fraction of full scale, and `speech` is whether the engine's own test —
        mean |amplitude| over its silence threshold — counts the chunk as
        somebody talking. Returns "" or a sentence saying why it could not.

        ⚠ THE ENGINE'S CAPTURE PATH, NOT A SECOND ONE. Same recorder command,
        same device (ALSA's `pipewire` PCM), same DC correction, same threshold
        — so "the assistant would hear this" is the engine's answer and not an
        estimate of it. A meter that read the device some other way would pass
        a ThinkPad mic whose DC offset the engine sees as constant speech.

        ⚠ NO MODEL IS LOADED. Only the capture half of the engine is imported;
        whisper is not needed to measure a level, and loading it costs seconds.
        """
        if not engine_available():
            return self.why_deaf()
        try:
            _add_engine_path()
            with _quiet():
                import numpy as np
                import voice_input as vi
                cmd, _name = vi._build_capture_cmd()
                read = vi.VoiceInput._read_chunk     # touches only the recorder
                threshold = float(vi.SILENCE_THRESHOLD)
                per_second = vi.RATE / vi.CHUNK
                recorder = vi._Recorder
        except Exception as e:
            return f"the speech engine has no capture path to measure ({e})"
        if cmd is None:
            return ("no audio recorder found — install alsa-utils (arecord) "
                    "or pipewire (pw-record)")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, bufsize=0)
        except OSError as e:
            return f"the microphone could not be opened: {e}"
        rec = recorder(proc)
        # ⚠ THE FIRST 200 ms ARE THROWN AWAY. Some microphones open with a click
        # to full scale (the ThinkPad's DMIC: 0.7 ms at -32768), and a level
        # check that kept it would report every one of them as clipping.
        skip = max(1, round(0.2 * per_second))
        try:
            for i in range(skip + max(1, round(seconds * per_second))):
                with _quiet():
                    a = read(None, rec)
                if a is None:
                    return "the microphone stopped sending audio"
                if i < skip:
                    continue
                mag = np.abs(a.astype(np.int32))
                report(float(mag.max()) / 32768.0, float(mag.mean()) > threshold)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
        return ""

    # ── what this box can do ────────────────────────────────────────────
    def status(self) -> dict:
        return {
            "speak": ("piper" if (engine_available() and self._tts_possible())
                      else ("espeak-ng" if shutil.which("espeak-ng") else "no")),
            "listen": "faster-whisper" if (engine_available()
                                           and os.path.isdir(_STT_MODEL)) else "no",
            "engine": "yes" if engine_available() else "no",
        }

    def _tts_possible(self) -> bool:
        # Asked without LOADING it: status is called to draw a button, and
        # loading piper to answer whether piper is there would cost the second
        # this is trying to report on.
        return os.path.exists(os.path.join(_ENGINE, "voice_output.py"))


def dbfs(peak: float) -> float:
    """A fraction of full scale, in dB; -inf is floored at -96."""
    import math
    return 20.0 * math.log10(peak) if peak > 0.0000158 else -96.0


# What `vibe voice level` calls clipping: a sample within 0.2 dB of full scale.
CLIP = 0.977


def level_verdict(loudest: float, speech: int, total: int, clipped: int) -> tuple[bool, str]:
    """Judge a level check. (fine, one sentence saying what to do).

    `loudest` is the highest peak seen (fraction of full scale), `speech` how
    many of `total` chunks the engine counted as somebody talking, `clipped`
    how many reached CLIP.

    ⚠ THE ORDER IS THE DIAGNOSIS. Clipping first, because a mic that clips also
    passes every other test. Then a room that never goes quiet, because that
    one also "passes": every chunk reads as speech, so the engine never hears
    the end of a sentence and dictation times out — the failure a DC offset
    caused on the ThinkPad. Only then too quiet.
    """
    if total <= 0:
        return False, "no audio arrived from the microphone"
    if clipped:
        return False, ("too loud: it clipped %d time%s. Turn the microphone "
                       "down until the loudest word stays under -3 dB"
                       % (clipped, "" if clipped == 1 else "s"))
    if speech >= 0.9 * total and total >= 16:
        return False, ("the room never reads as quiet: %d%% of it counted as "
                       "speech, so the assistant cannot tell when you stop. "
                       "Turn the microphone down, or move it away from the noise"
                       % round(100.0 * speech / total))
    if speech == 0:
        if dbfs(loudest) < -60:
            return False, ("silent: nothing reached the microphone. Check it is "
                           "not muted and is the default input (the mixer's Input)")
        return False, ("too quiet: your voice never reached the level the "
                       "assistant listens for. Turn the microphone up")
    return True, "good: the assistant hears you as speech"


_shared = None


def shared() -> Voice:
    """One Voice for the process. Two would be two piper models in memory."""
    global _shared
    if _shared is None:
        _shared = Voice()
    return _shared
