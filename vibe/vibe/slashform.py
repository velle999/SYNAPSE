"""slashform.py — a command, in the form of the prompt it is shown at.

⛔ A HINT IS A LINE TO TYPE WHERE IT IS SHOWN. The CLI functions behind the
chat window's and the REPL's slash commands were written for a shell, and they
end with the next step as `vibe crew add NAME --preset P`. Typed at either
prompt, that line was a question for the model: nothing was added, and with
synapd off the answer was an unreachable-daemon error (vibe 56, the window;
vibe 57, the REPL). Two halves, and each alone leaves the trap:

- rewrite():  what the prompt prints says `/crew add …`;
- as_slash(): a `vibe crew add …` typed there — copied from a shell, the
  README, an old hint — runs as `/crew add …`.

⚠ WHAT A PROMPT WILL NOT RUN KEEPS `vibe …`, because a shell is where it runs:
`channel`/`hook` serve and job are processes of their own at both prompts, and
the window cannot read an MCP client secret. terminal_only() says which.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

import contextlib
import re
import sys

# `vibe VERB rest` between backticks: a hint inside a sentence.
_HINT = re.compile(r"`vibe ([a-z]+)\b([^`]*)`")
# A usage line: `usage: vibe VERB …` or the indented `vibe VERB …` under it.
_USAGE = re.compile(r"^(usage: | +)vibe ([a-z]+)\b(.*)$", re.M)
# "vibe VERB" -> "/VERB" is this much shorter; the description column after
# the first gap of two or more spaces is pushed back by it.
_SHRINK = len("vibe ") - len("/")


def terminal_only(verb: str, words: list[str], *, secrets_at_prompt: bool) -> bool:
    """True for a command this prompt will not run: it stays `vibe …`.

    secrets_at_prompt: the prompt has a terminal to read a hidden value on —
    the REPL does, the window's engine reads its command pipe and does not."""
    from vibe import channel_cli, hook_cli
    if verb == "mcp":
        return not secrets_at_prompt and "--client-secret" in words
    refuses = {"channel": channel_cli.WINDOW_REFUSES,
               "hook": hook_cli.WINDOW_REFUSES,
               "hooks": hook_cli.WINDOW_REFUSES}.get(verb, ())
    return bool(words) and words[0] in refuses


def rewrite(out: str, verbs, keep=lambda verb, words: False) -> str:
    """CLI output as a prompt shows it: `vibe VERB …` is `/VERB …` for every
    VERB in `verbs`, unless keep(VERB, words) says it stays. Hints between
    backticks and usage lines only; prose that happens to say "vibe" stays."""
    def hint(m):
        verb, rest = m.group(1), m.group(2)
        if verb not in verbs or keep(verb, rest.split()):
            return m.group(0)
        return f"`/{verb}{rest}`"

    def usage(m):
        lead, verb, rest = m.group(1), m.group(2), m.group(3)
        if verb not in verbs or keep(verb, rest.split()):
            return m.group(0)
        gap = re.search(r" {2,}(?=\S)", rest)
        if gap:
            rest = rest[:gap.start()] + " " * _SHRINK + rest[gap.start():]
        return f"{lead}/{verb}{rest}"

    return _USAGE.sub(usage, _HINT.sub(hint, out))


def as_slash(text: str, verbs) -> str:
    """`vibe crew add …` typed at the prompt is `/crew add …`; any other line is
    returned as it came. A `$ ` pasted with it from a shell goes too. Only a
    VERB in `verbs`: `vibe run …` or `vibe provider …` stays a line for the
    model, as it was."""
    line = text.strip()
    if line.startswith("$ "):
        line = line[2:].lstrip()
    words = line.split(None, 2)
    if len(words) >= 2 and words[0] == "vibe" and words[1].lower() in verbs:
        return "/" + line.split(None, 1)[1]
    return text


class LineRewriter:
    """A stdout that passes each line through fix() as it is written.

    ⛔ LINE BY LINE, NOT CAPTURED. The REPL's commands are interactive —
    `/mcp login` prints an address and then waits for the browser, `/channel
    pair` prints a code to send — so output held until the command returned
    would hide exactly the line the user needs. A partial line goes out at
    flush(), as print(flush=True) and input()'s prompt expect.

    Everything else (isatty, fileno, encoding) is the real stream's, so rich
    still sees a terminal and colours as before."""

    def __init__(self, out, fix):
        self._out = out
        self._fix = fix
        self._buf = ""

    def write(self, s: str) -> int:
        self._buf += s
        while "\n" in self._buf:
            line, _, self._buf = self._buf.partition("\n")
            self._out.write(self._fix(line) + "\n")
        return len(s)

    def flush(self) -> None:
        if self._buf:
            self._out.write(self._fix(self._buf))
            self._buf = ""
        self._out.flush()

    def __getattr__(self, name):
        return getattr(self._out, name)


@contextlib.contextmanager
def rewriting(verbs, keep=lambda verb, words: False):
    """sys.stdout through rewrite() for the length of the block."""
    real = sys.stdout
    w = LineRewriter(real, lambda line: rewrite(line, verbs, keep))
    sys.stdout = w
    try:
        yield w
    finally:
        sys.stdout = real
        w.flush()
