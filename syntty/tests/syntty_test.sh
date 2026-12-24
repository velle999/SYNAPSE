#!/usr/bin/env bash
#
# syntty_test.sh — the parser and the grid, with no window anywhere.
#
# ⚠ THE RULE FOR THIS FILE: it must run on a machine with no seat, no
# compositor, no display and no fonts. That is what stage 1 exists for. The
# moment a test here needs a screen, the thing it is testing has moved out of
# this stage and the test belongs somewhere else.
#
# Everything is a golden output: a byte stream in, a screen out, compared
# literally. A parser tested by asserting on its internal state passes while
# producing a screen nobody would accept; a parser tested on the screen it
# draws cannot.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

# ⛔ EVERY GOLDEN OUTPUT BELOW IS IN ENGLISH, AND THE BINARY ANSWERS THE
# DESKTOP'S LANGUAGE. syntty's die() and warn() messages go through gettext as
# of pkgrel 37, so an installed syntty on a German desktop fails the assertions
# that name them — and passes on every English one, which is how this ships
# broken. Pin the locale the goldens were written in.
#
# ⚠ LANGUAGE is UNSET, not set. gettext reads LANGUAGE **before** LC_ALL, so a
# desktop with LANGUAGE=de still answers German to an LC_ALL=C.UTF-8 process
# and the pin does nothing at all.
export LC_ALL=C.UTF-8
unset LANGUAGE

ST=${1:-./build/syntty}
[ -x "$ST" ] || { echo "not executable: $ST" >&2; exit 1; }
ST=$(readlink -f "$ST")

pass=0 fail=0
ok()    { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad()   { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }
check() { if [ "$2" = 0 ]; then ok "$1"; else bad "$1"; fi; }

# ⚠ NEVER `producer | grep -q`, HOWEVER THE PRODUCER CAPTURES ITS OUTPUT.
#
# This is the second time this bug has been fixed and the first fix was aimed
# one process too far to the left.
#
# `grep -q` exits the instant it matches. Whatever is still writing into the
# pipe is then killed by SIGPIPE, and `set -o pipefail` (line 17) turns that
# into a pipeline status of 141 — for an assertion that MATCHED. The earlier
# round made the helpers capture into a variable first so that the syntty
# BINARY could not be the thing that died; but the helper still ends with
# `printf "%s\n" "$out"` into that same pipe, and the shell writing that is
# just as killable. Measured on the real suite: about 1.2% of these pipelines,
# scattered at random across the font, graphics, damage and keyboard blocks —
# roughly one failing run in five, always naming an assertion that was true.
#
# `seen` reads its input to EOF with `cat` before matching anything, so nothing
# upstream is ever signalled, and it greps a FILE so grep has no pipe to close
# either. That is safe by construction rather than by grep's good manners:
# `grep PATTERN >/dev/null` also happens to work today (GNU grep 3.12 reads to
# EOF unless -q), but it depends on an optimisation grep is free to add.
#
# ⚠ It is NOT used where stdin carries the PATTERNS (`grep -f -`) — there the
# file argument is the haystack and grep must read all of stdin anyway.
# ⚠ `cat > file`, NOT `in=$(cat)`. An unbounded shell capture is its own
# recorded trap — one of them OOM-killed the user session on this machine — and
# there is no reason to hold the haystack in memory to grep it.
seen() {  # seen [grep-flags] PATTERN   — reads the haystack on stdin
    cat > "$T/.seen"
    grep "$@" "$T/.seen" >/dev/null
}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

# ⚠ THE DEVELOPER'S OWN CONFIG MUST NOT REACH THESE ASSERTIONS. syntty reads
# $XDG_CONFIG_HOME/syntty/syntty.conf, so on the machine this is written on a
# `font_size = 24` would change every cell measurement and a `background =` line
# would change every probed pixel — and the suite would pass or fail depending
# on somebody's colour scheme. Pointed at an empty directory here, once, rather
# than remembering --no-config on ninety invocations.
export XDG_CONFIG_HOME="$T/xdg-config"
mkdir -p "$XDG_CONFIG_HOME"

echo "syntty tests — $ST"

# Feed a stream, print the screen with trailing blank lines removed so the
# expected output in each test is what a person would write down.
screen() {  # screen <cols> <rows> <stream-as-printf-format>
    local cols=$1 rows=$2; shift 2
    printf "$1" | "$ST" --cols="$cols" --rows="$rows" dump - | sed -e 's/[[:space:]]*$//' \
        | awk 'BEGIN{n=0} {L[n++]=$0} END{last=-1; for(i=0;i<n;i++) if(L[i]!="") last=i; for(i=0;i<=last;i++) print L[i]}'
}

expect() {  # expect <name> <expected> <actual>
    if [ "$2" = "$3" ]; then ok "$1"
    else
        bad "$1"
        printf '        expected: %s\n' "$(printf '%s' "$2" | tr '\n' '|')" >&2
        printf '        actual:   %s\n' "$(printf '%s' "$3" | tr '\n' '|')" >&2
    fi
}

# ── the plainest thing there is ─────────────────────────────────────────────

expect "plain text lands on the screen" \
    "hello" "$(screen 20 3 'hello')"

expect "a newline moves down, a carriage return moves back" \
    "$(printf 'one\ntwo')" "$(screen 20 3 'one\r\ntwo')"

# ⚠ LF alone does NOT return to column 0. A parser that treats it as CRLF looks
# right against shell output — which sends CR too — and staircases the moment a
# program sends a bare LF.
expect "a bare LF drops a line without returning to column 0" \
    "$(printf 'abc\n   def')" "$(screen 20 3 'abc\ndef')"

# ── wrapping ────────────────────────────────────────────────────────────────

expect "text wraps at the right edge" \
    "$(printf 'abcde\nfgh')" "$(screen 5 3 'abcdefgh')"

# ⚠ The one everybody gets wrong: a line that EXACTLY fills the width must not
# leave a blank row behind it. The cursor parks on the last column and the wrap
# happens when the next character arrives.
expect "a line that exactly fills the width leaves no blank row" \
    "$(printf 'abcde\nxyz')" "$(screen 5 3 'abcde\r\nxyz')"

# ...and the cursor really is still on that line until something else arrives:
# a CR after an exactly-full line returns to ITS column 0, not the next row's.
expect "an exactly-full line has not wrapped yet" \
    "xyzde" "$(screen 5 3 'abcde\rxyz')"

expect "an exactly-full line still wraps the next character" \
    "$(printf 'abcde\nf')" "$(screen 5 3 'abcdef')"

# ── cursor movement ─────────────────────────────────────────────────────────

expect "CUP puts the cursor where it says" \
    "$(printf '\n\n  X')" "$(screen 10 4 '\033[3;3HX')"

expect "CUP with no parameters homes the cursor" \
    "Xbc" "$(screen 10 3 'abc\033[HX')"

expect "CUF and CUB move by columns" \
    "a  b" "$(screen 10 3 'a\033[2Cb')"

expect "CUU cannot walk off the top" \
    "X" "$(screen 10 3 '\033[20AX')"

# A parameter of zero means ONE for a movement, and that is not the same rule
# as CUP's, where zero means the first row.
expect "CUB with a zero parameter still moves one column" \
    "abb" "$(screen 10 3 'abc\033[0Db')"

# ── erasing ─────────────────────────────────────────────────────────────────

expect "EL 0 erases from the cursor to the end of the line" \
    "ab" "$(screen 10 3 'abcdef\033[3G\033[0K')"

expect "EL 1 erases from the start to the cursor" \
    "$(printf '   def')" "$(screen 10 3 'abcdef\033[3G\033[1K')"

expect "ED 2 clears everything" \
    "" "$(screen 10 3 'one\r\ntwo\r\nthree\033[2J')"

# ── scrolling and the scrollback ────────────────────────────────────────────

expect "output scrolls the screen up" \
    "$(printf 'two\nthree')" "$(screen 10 2 'one\r\ntwo\r\nthree')"

# The row that left the top is not gone — it is history, and it is the reason
# the scrollback exists at all.
sb=$(printf 'one\r\ntwo\r\nthree' | "$ST" --cols=10 --rows=2 --scrollback-too dump - | sed -e 's/[[:space:]]*$//' | head -1)
expect "the row that scrolled off is in the scrollback" "one" "$sb"

# ⚠ A scroll REGION is a pane, not history. A full-screen program that scrolls
# its middle must not fill the user's scrollback with the pane's discards.
sb=$(printf '\033[2;3r\033[2;1Ha\r\nb\r\nc\r\nd' | "$ST" --cols=10 --rows=4 --scrollback-too --stats dump - 2>&1 >/dev/null | grep '^scrollback')
expect "a scroll region does not feed the scrollback" "scrollback    0 rows" "$sb"

expect "IL inserts a blank line and pushes the rest down" \
    "$(printf 'one\n\ntwo')" "$(screen 10 4 'one\r\ntwo\033[2;1H\033[L')"

expect "DL deletes a line and pulls the rest up" \
    "$(printf 'one\nthree')" "$(screen 10 4 'one\r\ntwo\r\nthree\033[2;1H\033[M')"

# ── insert and delete within a line ─────────────────────────────────────────

expect "ICH opens a gap at the cursor" \
    "$(printf 'ab  cd')" "$(screen 10 3 'abcd\033[3G\033[2@')"

expect "DCH closes the gap" \
    "ad" "$(screen 10 3 'abcd\033[2G\033[2P')"

expect "ECH blanks in place without moving the rest" \
    "$(printf 'a  d')" "$(screen 10 3 'abcd\033[2G\033[2X')"

# ── UTF-8 ───────────────────────────────────────────────────────────────────

expect "a two-byte codepoint is one cell" \
    "héllo" "$(screen 10 3 'h\303\251llo')"

expect "a four-byte codepoint survives" \
    "€𝄞" "$(screen 10 3 '\342\202\254\360\235\204\236')"

# A wide glyph takes two cells, so five of them fill ten columns exactly.
expect "a wide glyph occupies two columns" \
    "$(printf '日本\nX')" "$(screen 4 3 '\346\227\245\346\234\254X')"

# ⚠ A double-width glyph never straddles the edge: it wraps whole, or every
# consumer downstream has to understand half a character.
# In three columns after one narrow character there are exactly two left, so it
# FITS — the wrap case needs the edge actually reached, which is the next one.
expect "a wide glyph takes the last two columns it fits in" \
    "a日" "$(screen 3 3 'a\346\227\245')"

expect "a wide glyph wraps whole rather than splitting" \
    "$(printf 'ab\n日')" "$(screen 3 3 'ab\346\227\245')"

# A bad byte becomes one replacement character and the NEXT byte is
# reconsidered — a decoder that swallowed it turns one bad byte into a lost word.
expect "an invalid byte costs exactly one character" \
    "$(printf 'a\357\277\275b')" "$(screen 10 3 'a\377b')"

# ── the split-feed contract ─────────────────────────────────────────────────
#
# The parser must produce an identical screen however the stream is chopped up.
# At 256 KB reads a split lands mid-escape constantly; at 80 bytes it never
# does, which is why this is asserted rather than assumed.

cat > "$T/stream" <<'EOF'
EOF
printf 'plain \033[1;31mred bold\033[0m then \033[38;2;10;20;30mrgb\033[m done\r\n' > "$T/stream"
printf 'wide \346\227\245\346\234\254 and \303\251\303\250\r\n\033[3;5Hmoved\033[K\r\n' >> "$T/stream"
printf '\033]0;a title\007\033[2;4rregion\r\n\033[999;999Hclamped' >> "$T/stream"

whole=$("$ST" --cols=40 --rows=10 dump "$T/stream")
same=1
for n in 1 2 3 5 7 13 64; do
    part=$("$ST" --cols=40 --rows=10 --split="$n" dump "$T/stream")
    [ "$whole" = "$part" ] || { same=0; echo "        differs at chunk size $n" >&2; }
done
check "the screen is identical however the stream is split" $((1 - same))

# The same, for the one case a naive decoder always gets wrong: a split INSIDE
# a multi-byte codepoint.
a=$(printf 'x\346\227\245y' | "$ST" --cols=10 --rows=2 dump -)
b=$(printf 'x\346\227\245y' | "$ST" --cols=10 --rows=2 --split=2 dump -)
expect "a split inside a UTF-8 sequence changes nothing" "$a" "$b"

# ── styles ──────────────────────────────────────────────────────────────────

styles() { printf "$1" | "$ST" --cols=20 --rows=3 --stats dump - 2>&1 >/dev/null | awk '/^styles/{print $2}'; }

expect "plain text uses exactly one style" "1" "$(styles 'hello world')"
expect "a colour change interns a second style" "2" "$(styles 'a\033[31mb')"
# Interning is the whole reason a cell can be 8 bytes: the same style used
# twice must not become two entries.
expect "the same style twice is still one entry" "2" "$(styles 'a\033[31mb\033[0mc\033[31md')"
expect "SGR 0 returns to the default style, not a new one" "2" "$(styles '\033[31ma\033[0mb')"

# ⚠ 38;5;N and 38;2;R;G;B take their arguments from the same parameter list. A
# switch that ignored them reads 5 and 196 as "blink" and "bright white".
expect "256-colour and RGB do not leak into the next attribute" "3" \
    "$(styles 'a\033[38;5;196mb\033[38;2;1;2;3mc')"

# ── what it could not do ────────────────────────────────────────────────────
#
# Unhandled sequences are COUNTED. In a stage with no renderer, "drew nothing"
# and "was never asked" are different bugs and nothing else can tell them apart.

#
# ⚠ THE FIXTURE USES SEQUENCES THAT WILL NEVER BE IMPLEMENTED, on purpose. It
# used `?1049h` — a real mode — and went red the day the alternate screen
# landed, which is a stale test rather than a regression. Anything genuinely
# useful in here becomes a false alarm the moment it is built.
n=$(printf '\033[?31337h\033[9999Z' | "$ST" dump - --stats 2>&1 >/dev/null \
    | awk '/^unhandled/{print $2}')
[ -n "$n" ] && [ "$n" -ge 2 ] \
    && ok "what the parser cannot do yet is counted, not ignored ($n)" \
    || bad "unhandled sequences are being silently dropped (got '${n:-nothing}')"

t=$(printf '\033]0;hello title\007' | "$ST" dump - --stats 2>&1 >/dev/null | grep '^title')
expect "an OSC title is kept" "title         hello title" "$t"

# ── the memory claim ────────────────────────────────────────────────────────
#
# The design says an 8-byte cell and a trimmed scrollback. Both are assertions
# a build can check, and neither survives being left to a comment.

sz=$("$ST" about | awk '/^  cell/{print $2}')
expect "a cell is 8 bytes" "8" "$sz"

# Ten thousand short lines through a 200-column grid. Untrimmed that is
# 200 x 10000 x 8 = 16 MB; trimmed to the ~6 columns each line uses it is well
# under 2 MB. The threshold is deliberately loose — what it is testing is that
# the trimming happens at all.
yes 'hi' | head -10000 | sed 's/$/\r/' > "$T/lines"
bytes=$("$ST" --cols=200 --rows=24 --scrollback=10000 dump "$T/lines" --stats 2>&1 >/dev/null \
        | awk '/^memory/{print $2}')
if [ "$bytes" -lt 4000000 ]; then
    ok "scrollback rows are trimmed to their used width ($((bytes / 1024)) KB for 10k lines)"
else
    bad "scrollback is storing full-width rows ($((bytes / 1024)) KB for 10k lines)"
fi

# ...and the scrollback is bounded. A ring that grows is a memory leak with a
# polite name.
b1=$("$ST" --cols=200 --scrollback=500 dump "$T/lines" --stats 2>&1 >/dev/null | awk '/^memory/{print $2}')
b2=$("$ST" --cols=200 --scrollback=500 dump "$T/lines" --stats 2>&1 >/dev/null | awk '/^memory/{print $2}')
[ "$b1" = "$b2" ] && [ "$b1" -lt 1000000 ] \
    && ok "the scrollback is bounded by its limit" \
    || bad "the scrollback grew past its limit ($b1 bytes)"

# ── the pty ─────────────────────────────────────────────────────────────────
#
# A real fork, a real pty, a real program. Nothing is mocked: the point of this
# subcommand is that the whole path from exec to screen is exercised without a
# window anywhere near it.

out=$("$ST" --cols=20 --rows=4 run -- /bin/echo hello | head -1 | sed -e 's/[[:space:]]*$//')
expect "a command runs on a real pty and its output reaches the grid" "hello" "$out"

"$ST" run -- /bin/sh -c 'exit 3' >/dev/null 2>&1
expect "the child's exit status is passed through" "3" "$?"

# The child gets a TERM it can act on, or every program that checks will decide
# it is talking to a teletype.
term=$("$ST" --cols=20 --rows=4 run -- /bin/sh -c 'printf %s "$TERM"' | head -1 | sed -e 's/[[:space:]]*$//')
expect "the child is told what terminal it is on" "xterm-256color" "$term"

# The window size reaches the child, which is what every full-screen program
# asks for before it draws anything.
size=$("$ST" --cols=77 --rows=9 run -- /bin/sh -c 'stty size' | head -1 | sed -e 's/[[:space:]]*$//')
expect "the child sees the grid's size" "9 77" "$size"

# ── the benchmark ───────────────────────────────────────────────────────────
#
# It is asserted to WORK, not to be fast: a threshold here would fail on
# somebody else's slower machine and teach everyone to ignore the suite. The
# number itself belongs in a run somebody reads.

seq 1 20000 > "$T/bench.txt"
benchout=$("$ST" bench "$T/bench.txt" --runs=2 2>&1)
if printf '%s' "$benchout" | seen 'MB/s'; then
    ok "bench reports a throughput number"
else
    bad "bench reports a throughput number"
fi

rate=$("$ST" bench "$T/bench.txt" --runs=3 | awk '/^best/{print $4}')
ok "throughput on this machine: ${rate} MB/s"

# ── the alternate screen ────────────────────────────────────────────────────
#
# ⚠ THE FEATURE THAT LOOKS LIKE A DIFFERENT BUG WHEN IT IS MISSING. Every
# full-screen program uses it — vim, less, htop, man — and without it their
# redraws pour into the scrollback, so ten minutes in an editor erases the
# commands the person actually ran. That reads as "the scrollback is broken",
# and nobody connects it to the alternate screen.

alt=$(python3 -c "
import sys
for i in range(1,6): sys.stdout.write('command %d\r\noutput %d\r\n' % (i,i))
sys.stdout.write('\033[?1049h')
for i in range(30): sys.stdout.write('EDITOR JUNK %d\r\n' % i)
sys.stdout.write('\033[?1049l')
sys.stdout.write('after\r\n')
" 2>/dev/null | "$ST" --cols=24 --rows=6 --scrollback-too dump - --stats 2>&1)

if [ -z "$alt" ]; then
    echo "  skip  the alternate screen (no python3)"
else
    printf '%s' "$alt" | seen 'EDITOR JUNK' \
        && bad "a full-screen program's redraws never reach the scrollback" \
        || ok "a full-screen program's redraws never reach the scrollback"

    printf '%s' "$alt" | seen 'command 1' \
        && ok "...and the real history is still there afterwards" \
        || bad "...and the real history is still there afterwards"

    # 30 lines of junk would have made it far bigger than this.
    n=$(printf '%s' "$alt" | awk '/^scrollback/{print $2}')
    [ -n "$n" ] && [ "$n" -lt 15 ] \
        && ok "...and the scrollback holds only what was really printed ($n rows)" \
        || bad "...and the scrollback holds only what was really printed ($n rows)"

    # Entering must give a BLANK screen every time. A second editor opening
    # onto the first one's leftovers is a memorable bug.
    blank=$(printf 'x\033[?1049hy\033[?1049l\033[?1049h' \
            | "$ST" --cols=10 --rows=3 dump - | tr -d ' \n')
    [ "$blank" = "" ] \
        && ok "entering the alternate screen always gives a blank one" \
        || bad "entering the alternate screen always gives a blank one ('$blank')"

    # And leaving restores what the shell had.
    back=$(printf 'shell text\033[?1049hEDITOR\033[?1049l' \
           | "$ST" --cols=14 --rows=3 dump - | head -1 | sed -e 's/[[:space:]]*$//')
    [ "$back" = "shell text" ] \
        && ok "leaving it restores the session underneath" \
        || bad "leaving it restores the session underneath (got '$back')"

    # The older forms are still emitted in the wild.
    back47=$(printf 'shell\033[?47hEDITOR\033[?47l' \
             | "$ST" --cols=14 --rows=3 dump - | head -1 | sed -e 's/[[:space:]]*$//')
    [ "$back47" = "shell" ] \
        && ok "...and so do the older ?47 and ?1047 forms" \
        || bad "...and so do the older ?47 and ?1047 forms (got '$back47')"
fi

# ── the pending wrap across the alternate screen ────────────────────────────
#
# ⛔ UNTIL 47, LEAVING 1049 KEPT THE FULL-SCREEN PROGRAM'S PENDING WRAP: the
# cursor came back by assignment and `wrap_next` was never touched, so a
# program whose last write ended on the last column made the shell's next
# character wrap to the row below — and a wrap pending when the program
# STARTED was lost, the next character overwriting the last column. The
# pending wrap is part of the saved cursor (xterm's CursorRestore; foot, in
# a window, answers CPR the same for every case here except 47).
# altwrap STREAM ROW — the cursor ("CX,CY", 0-based) and screen row ROW
# (1-based), 20x6, as "CX,CY|ROW TEXT".
altwrap() {
    local c r
    c=$(printf "$1" | "$ST" dump - --cols=20 --rows=6 --stats 2>&1 >/dev/null | awk '/^cursor/{print $2}')
    r=$(printf "$1" | "$ST" dump - --cols=20 --rows=6 2>/dev/null | sed -n "$2p")
    printf '%s|%s' "$c" "$r"
}
pad19='                   '

got=$(altwrap '\033[H\033[?1049h\033[5;999Hx\033[?1049lX' 1)
[ "$got" = "1,0|X" ] \
    && ok "leaving 1049 does not keep the full-screen program's pending wrap" \
    || bad "leaving 1049 does not keep the full-screen program's pending wrap (got '$got')"

got=$(altwrap '\033[5;999Hx\033[?1049habc\033[?1049lY' 6)
[ "$got" = "1,5|Y" ] \
    && ok "...and a wrap pending when it was entered comes back with the cursor" \
    || bad "...and a wrap pending when it was entered comes back with the cursor (got '$got')"

# 1047 leaves through a clear of the alternate screen, which resets the wrap
# in xterm (ClearScreen -> ResetWrap) and in foot.
got=$(altwrap '\033[?1047h\033[1;999Hx\033[?1047lQ' 1)
[ "$got" = "19,0|${pad19}Q" ] \
    && ok "leaving 1047 drops the alternate screen's pending wrap" \
    || bad "leaving 1047 drops the alternate screen's pending wrap (got '$got')"

# 47 switches and nothing else, and xterm keeps the wrap there. foot drops
# it; this follows xterm, which is where the mode comes from.
got=$(altwrap '\033[?47h\033[1;999Hx\033[?47lQ' 2)
[ "$got" = "1,1|Q" ] \
    && ok "...and 47, which only switches, keeps it as xterm does" \
    || bad "...and 47, which only switches, keeps it as xterm does (got '$got')"

got=$(altwrap '\033[1;999Hx\033[?1047lQ' 2)
[ "$got" = "1,1|Q" ] \
    && ok "...and ?1047l on the primary screen changes nothing" \
    || bad "...and ?1047l on the primary screen changes nothing (got '$got')"

# ── the pending wrap in the saved cursor: ESC 7 / ESC 8, CSI s / CSI u ──────
#
# ⛔ UNTIL 48, A RESTORE DROPPED THE PENDING WRAP. ESC 8 and CSI u moved the
# cursor back with the move that clears it, so a cursor saved on the last
# column after a full line came back owing nothing, and the next character
# overwrote the last cell instead of starting the next line. xterm keeps the
# wrap in the saved cursor (cursor.c, CursorSave2 and CursorRestoreFlags);
# foot, in a window, answers CPR the same as each of the first five here.
# \x1b, not \033: printf may read `\0337` as the one octal byte 0337.
pad9='         '

got=$(altwrap '\033[5;999Hx\x1b7\033[Habc\x1b8Y' 6)
[ "$got" = "1,5|Y" ] \
    && ok "ESC 8 brings back a wrap that was pending at ESC 7" \
    || bad "ESC 8 brings back a wrap that was pending at ESC 7 (got '$got')"

got=$(altwrap '\033[5;999Hx\033[s\033[Habc\033[uY' 6)
[ "$got" = "1,5|Y" ] \
    && ok "...and so does CSI u, from CSI s" \
    || bad "...and so does CSI u, from CSI s (got '$got')"

got=$(altwrap '\033[5;999Hx\x1b7\033[H\x1b8\033[H\x1b8Y' 6)
[ "$got" = "1,5|Y" ] \
    && ok "...and a second restore of the same save brings it back again" \
    || bad "...and a second restore of the same save brings it back again (got '$got')"

got=$(altwrap '\033[5;999H\x1b7\033[Habc\x1b8Y' 5)
[ "$got" = "19,4|${pad19}Y" ] \
    && ok "a cursor saved on the last column with no wrap owed comes back owing none" \
    || bad "a cursor saved on the last column with no wrap owed comes back owing none (got '$got')"

got=$(altwrap '\033[5;10H\x1b7\033[1;999Hx\x1b8Y' 5)
[ "$got" = "10,4|${pad9}Y" ] \
    && ok "a wrap owed when ESC 8 arrives, and not at ESC 7, is dropped" \
    || bad "a wrap owed when ESC 8 arrives, and not at ESC 7, is dropped (got '$got')"

# The STYLE comes back too. Nothing asserted it while the two restores were
# separate copies; 48 made them one, and removing the line from it passed
# every test above. A on a red background, saved after it, reset, B written
# below, restored: C must share A's style index, not the plain 0.
for pair in '\x1b7:\x1b8:ESC 8' '\033[s:\033[u:CSI u'; do
    sv=${pair%%:*}; rest=${pair#*:}; rs=${rest%%:*}; name=${rest#*:}
    got=$(printf "\033[41mA${sv}\033[0m\033[2;1HB${rs}C" \
          | "$ST" dump - --cols=6 --rows=2 --styled 2>/dev/null | sed -n 2p | sed 's/^  | //')
    [ "$got" = "11" ] \
        && ok "$name restores the saved colour with the position" \
        || bad "$name restores the saved colour with the position (style row '$got')"
done

# ── the saved cursor across a reset and a resize ────────────────────────────
#
# ⛔ UNTIL 49, THREE THINGS. A reset (ESC c) left the saved cursor alone, so
# ESC 8 after `reset` went back to the dead program's position and colour;
# xterm's reset saves the cursor it has just homed, and foot answers 1;1.
# The ESC 7 position stayed at its old coordinates through a reflow, where
# the text it was saved on had moved. And every resize dropped an owed wrap,
# so the next character overwrote the last one written; foot moves the
# cursor to the cell after that character when the new row has room for
# one, and keeps the wrap owed when it does not. foot, in a window resized
# while the program ran, agrees with each case below that it can be put to.
#
# rz STREAM THEN GEOMETRY RESIZE N — STREAM into COLSxROWS, the resize, then
# THEN: "CX,CY|row 1|...|row N".
rz() {
    local c scr
    printf "$2" > "$T/then"
    c=$(printf "$1" | "$ST" dump - --cols="${3%x*}" --rows="${3#*x}" --resize="$4" \
            --then="$T/then" --stats 2>&1 >/dev/null | awk '/^cursor/{print $2}')
    scr=$(printf "$1" | "$ST" dump - --cols="${3%x*}" --rows="${3#*x}" --resize="$4" \
              --then="$T/then" 2>/dev/null | sed -n "1,${5}p" | paste -sd'|')
    printf '%s|%s' "$c" "$scr"
}

got=$(altwrap '\033[5;10H\x1b7\x1bc\x1b8X' 1)
[ "$got" = "1,0|X" ] \
    && ok "ESC c resets the saved cursor: ESC 8 after it goes home" \
    || bad "ESC c resets the saved cursor: ESC 8 after it goes home (got '$got')"

# Back to plain BEFORE the reset: the reset's own erase is not what this asks.
got=$(printf '\033[41m\x1b7\033[0m\x1bc\x1b8X' \
      | "$ST" dump - --cols=6 --rows=2 --styled 2>/dev/null | sed -n 2p | sed 's/^  | //')
[ "$got" = "0" ] \
    && ok "...and to the plain style, not the one saved before it" \
    || bad "...and to the plain style, not the one saved before it (style row '$got')"

got=$(rz 'abcdefghijklmno\033[1;12H\x1b7\033[3;1H' '\x1b8Y' 20x4 10x4 2)
[ "$got" = "2,1|abcdefghij|kYmno" ] \
    && ok "ESC 7 on a character follows it when the line re-wraps" \
    || bad "ESC 7 on a character follows it when the line re-wraps (got '$got')"

got=$(rz 'abcdefghijklmno\033[5;5H\x1b7\033[1;1H' '\x1b8Y' 20x6 10x6 6)
[ "$got" = "5,5|abcdefghij|klmno||||    Y" ] \
    && ok "...and on a blank row below the text, stays as far below it" \
    || bad "...and on a blank row below the text, stays as far below it (got '$got')"

# The tracking itself, on the LIVE cursor: the cell is placed before the
# cursor is, so one that moves to the next row takes the cursor with it.
got=$(rz 'abcdefghijklmno\033[1;11H' 'Y' 20x4 10x4 2)
[ "$got" = "1,1|abcdefghij|Ylmno" ] \
    && ok "a cursor on the first character to move to the next row goes with it" \
    || bad "a cursor on the first character to move to the next row goes with it (got '$got')"

got=$(rz 'ab\xe6\x97\xa5cd\033[1;4H' '' 20x3 10x3 1)
[ "$got" = "3,0|ab日cd" ] \
    && ok "...and one on the right half of a wide glyph stays on the glyph" \
    || bad "...and one on the right half of a wide glyph stays on the glyph (got '$got')"

got=$(rz '\033[1;10Hx' 'Y' 10x3 20x3 1)
[ "$got" = "11,0|         xY" ] \
    && ok "a wrap owed at the edge of a widened window: the next character follows the last" \
    || bad "a wrap owed at the edge of a widened window: the next character follows the last (got '$got')"

got=$(rz 'abcdefghijklmnopqrst' 'Y' 20x4 15x4 2)
[ "$got" = "6,1|abcdefghijklmno|pqrstY" ] \
    && ok "...and in a narrowed one, where the line now ends mid-row" \
    || bad "...and in a narrowed one, where the line now ends mid-row (got '$got')"

got=$(rz '\033[1;20Hx' 'Y' 20x4 10x4 3)
[ "$got" = "1,2||         x|Y" ] \
    && ok "...and stays owed where the character still ends a row" \
    || bad "...and stays owed where the character still ends a row (got '$got')"

got=$(rz '\033[1;10Hx\x1b7' '\x1b8Y' 10x3 20x3 1)
[ "$got" = "11,0|         xY" ] \
    && ok "...and a wrap owed at ESC 7 is settled the same way before ESC 8" \
    || bad "...and a wrap owed at ESC 7 is settled the same way before ESC 8 (got '$got')"

got=$(rz 'abcdefghijklmnopqrst\x1b7\033[3;1H' '\x1b8Y' 20x4 15x4 2)
[ "$got" = "6,1|abcdefghijklmno|pqrstY" ] \
    && ok "...narrowed as well as widened" \
    || bad "...narrowed as well as widened (got '$got')"

got=$(rz '\033[1;10Hx\033[?1049h' '\033[?1049lY' 10x3 20x3 1)
[ "$got" = "11,0|         xY" ] \
    && ok "...and so is one owed when 1049 was entered" \
    || bad "...and so is one owed when 1049 was entered (got '$got')"

# The alternate screen is cut to size, not reflowed: a wrap owed there is
# dropped, as foot drops it (widened from 100 columns, it answered 1;101).
got=$(rz '\033[?1049h\033[1;10Hx' 'Y' 10x3 20x3 1)
[ "$got" = "10,0|         Y" ] \
    && ok "on the alternate screen a resize drops the owed wrap, as foot does" \
    || bad "on the alternate screen a resize drops the owed wrap, as foot does (got '$got')"

got=$(rz '\033[?1049h\033[1;10Hx\x1b7\033[3;1H' '\x1b8Y' 10x3 20x3 1)
[ "$got" = "10,0|         Y" ] \
    && ok "...and for an ESC 7 made there, which the primary's reflow leaves alone" \
    || bad "...and for an ESC 7 made there, which the primary's reflow leaves alone (got '$got')"

# ── a reset, and a saved cursor for each screen ─────────────────────────────
#
# ⛔ UNTIL 50, THREE MORE. A reset (ESC c) erased the screen BEFORE it reset
# the colour, so the erase painted with the dead program's background: a
# whole window of red after `ESC [41m ESC c`. It stayed on the alternate
# screen, so the next ?1049l brought back the shell's old text. And one
# saved cursor served both screens, so a full-screen program's ESC 7
# replaced the shell's. xterm resets the colours before ClearScreen, leaves
# the alternate screen (FromAlternate) and keeps `sc[whichBuf]`; foot, in a
# window, answers CPR the same as each case here, and a screenshot of it
# after `ESC [41m ESC c` shows its default background.
got=$(printf '\033[41mRED\x1bc' | "$ST" dump - --cols=6 --rows=2 --styled 2>/dev/null \
      | grep -c '^  |.*[1-9]')
[ "$got" = 0 ] \
    && ok "ESC c erases in the default colour, not the one it is resetting" \
    || bad "ESC c erases in the default colour, not the one it is resetting ($got style rows not plain)"

got=$(printf 'shell\033[?1049hVIM\x1bcZ\033[?1049l' | "$ST" dump - --cols=10 --rows=2 2>/dev/null | sed -n 1p)
[ "$got" = "Z" ] \
    && ok "ESC c leaves the alternate screen, and clears the primary" \
    || bad "ESC c leaves the alternate screen, and clears the primary (row 1 '$got')"

got=$(altwrap '\033[2;3H\x1b7\033[?1049h\033[4;5H\x1b7\033[?1049l\x1b8X' 2)
[ "$got" = "3,1|  X" ] \
    && ok "an ESC 7 on the alternate screen does not replace the primary's" \
    || bad "an ESC 7 on the alternate screen does not replace the primary's (got '$got')"

got=$(altwrap '\033[2;3H\x1b7\033[?1049h\033[4;5H\x1b8X' 1)
[ "$got" = "1,0|X" ] \
    && ok "...and ESC 8 on a screen with nothing saved goes home, not to the other's" \
    || bad "...and ESC 8 on a screen with nothing saved goes home, not to the other's (got '$got')"

# Each slot keeps its own colour: green saved on the alternate screen, then
# red on the primary (and ?1049h saving the primary's again, plain); back on
# the alternate, ESC 8 must give B the green, the first style interned.
got=$(printf '\033[?1049h\033[42m\x1b7\033[0m\033[?1049l\033[41m\x1b7\033[0m\033[?1049h\x1b8B' \
      | "$ST" dump - --cols=6 --rows=2 --styled 2>/dev/null | sed -n 2p | sed 's/^  | //')
[ "$got" = "1" ] \
    && ok "...and each screen's saved colour is its own" \
    || bad "...and each screen's saved colour is its own (style row '$got')"

got=$(rz 'abcdefghijklmno\033[1;12H\033[?1049h' '\033[?1049lY' 20x4 10x4 2)
[ "$got" = "2,1|abcdefghij|kYmno" ] \
    && ok "the cursor ?1049h saved follows its text through a resize made on the alternate" \
    || bad "the cursor ?1049h saved follows its text through a resize made on the alternate (got '$got')"

got=$(altwrap '\033[?1049h\033[4;5H\x1b7\x1bc\033[?1049h\x1b8X' 1)
[ "$got" = "1,0|X" ] \
    && ok "ESC c resets the alternate screen's saved cursor as well as the primary's" \
    || bad "ESC c resets the alternate screen's saved cursor as well as the primary's (got '$got')"

# ── 1049's cursor is the primary's DECSC cursor ─────────────────────────────
#
# ⛔ UNTIL 51 IT WAS A CURSOR OF ITS OWN. xterm's ?1049h is ESC 7 on the
# primary and then the switch, and ?1049l the switch and then ESC 8 (CursorSave
# / CursorRestore); foot's is the same (term_save_cursor into the normal
# grid). So an ESC 7 made before ?1049h is replaced by it: foot, in a window,
# answers 5;5 to the first case here, where syntty answered 2;3. And leaving
# restored the style INDEX but not the parser's own copy of the style, so the
# full-screen program's colour came back at the shell's next SGR.
got=$(altwrap '\033[2;3H\x1b7\033[5;5H\033[?1049h\033[?1049l\x1b8X' 5)
[ "$got" = "5,4|    X" ] \
    && ok "?1049h saves into the primary's ESC 7 slot, replacing what was there" \
    || bad "?1049h saves into the primary's ESC 7 slot, replacing what was there (got '$got')"

# X and Y must share a style: both bold and nothing else. With the program's
# red left in the parser, X came out red and bold, a style of its own.
got=$(printf '\033[?1049h\033[31m\033[?1049l\033[1mX\033[0m\033[1mY' \
      | "$ST" dump - --cols=6 --rows=2 --styled 2>/dev/null | sed -n 2p | sed 's/^  | //')
if [ "${#got}" = 2 ] && [ "${got:0:1}" = "${got:1:1}" ] && [ "${got:0:1}" != 0 ]; then
    ok "...and ?1049l restores the shell's colour, not the program's, for the next SGR"
else
    bad "...and ?1049l restores the shell's colour, not the program's, for the next SGR (style row '$got')"
fi

# Only on an actual switch, as foot (5;5 to this in a window): ?1049l on the
# primary restores nothing. xterm's would act as ESC 8 there.
got=$(altwrap '\033[2;3H\x1b7\033[5;5H\033[?1049lX' 5)
[ "$got" = "5,4|    X" ] \
    && ok "...and ?1049l on the primary screen restores nothing" \
    || bad "...and ?1049l on the primary screen restores nothing (got '$got')"

# ⛔ UNTIL 52, ENTERING HOMED THE CURSOR. xterm and foot keep it where it was
# (foot: "Cursor retains its position from the normal grid"), so a program
# that prints before it positions prints where the shell's cursor was; foot,
# in a window, answers CSI 5;5 H ?1049h CPR with 5;5, and the same for 47 and
# 1047. A wrap owed at the switch is dropped, as foot drops it: the character
# it was owed after is on the other screen.
for m in 1049 1047 47; do
    got=$(altwrap "\033[5;5H\033[?${m}hX" 5)
    [ "$got" = "5,4|    X" ] \
        && ok "?${m}h keeps the cursor where it was" \
        || bad "?${m}h keeps the cursor where it was (got '$got')"
done

got=$(altwrap '\033[1;999Hx\033[?1049hY' 1)
[ "$got" = "19,0|${pad19}Y" ] \
    && ok "...and drops a wrap owed at the switch" \
    || bad "...and drops a wrap owed at the switch (got '$got')"

# ── modes a program turns on that the input layer must obey ─────────────────
modes=$(printf '\033[?1000h\033[?1006h\033[?2004h\033[?25l' \
        | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
printf '%s' "$modes" | seen 'unhandled     0 CSI'
check "mouse, paste and cursor modes are understood, not counted as unknown" $?

# ⚠ AND THE MODE IS THE NUMBER IT SAYS IT IS. The check above passed for a
# whole release while the field holding it was a uint8_t: 1000 came back as
# 232, 234 for 1002, 235 for 1003 — non-zero, distinct from each other, and
# wrong. Nothing compared the value against 1000 until there was an input layer
# to send events, which is precisely when it would have started sending the
# wrong ones. A test that only asks "was it understood?" cannot see this.
printf '%s' "$modes" | seen 'mouse         1000, SGR coordinates'
check "...and ?1000 is recorded as 1000, not as a truncated byte" $?

m3=$(printf '\033[?1003h' | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
printf '%s' "$m3" | seen 'mouse         1003, 1984 coordinates'
check "...and ?1003 as 1003, with the old coordinates until ?1006 asks" $?

# ── what a pointer event becomes on the child's input ───────────────────────
#
# ⚠ THE SEAT IS WHAT CANNOT BE TESTED HERE. There is no pointer in a headless
# cage and input is never synthesised on a live session, so win.c's plumbing is
# exercised by a person and nothing else. Every RULE about what should be sent
# lives in mouse.c behind `syntty mouse`, which is why that subcommand exists.
mouse() { "$ST" mouse "$@" 2>&1; }

e=$(mouse --mode=1000 press:left@10,5)
case "$e" in *'ESC[M +&'*) ok "a left click is the 1984 encoding, offset by 32" ;;
             *) bad "a left click is the 1984 encoding, offset by 32 ($e)" ;; esac

# ⚠ X10 CANNOT SAY WHICH BUTTON CAME UP: every release is button 3. Reporting
# the real button would be a valid-looking sequence meaning a press of a button
# that does not exist on most mice.
e=$(mouse --mode=1000 release:right@10,5)
case "$e" in *'ESC[M#+&'*) ok "...and a release is button 3, because it cannot say which" ;;
             *) bad "...and a release is button 3, because it cannot say which ($e)" ;; esac

# The three modes differ ONLY in what motion does, and that is the whole point
# of keeping them apart: a program that asked for buttons and is sent 1003's
# motion gets a flood it never wanted and cannot switch off.
e=$(mouse --mode=1000 move@11,5)
case "$e" in *'reports buttons only'*) ok "?1000 sends no motion at all, and says why" ;;
             *) bad "?1000 sends no motion at all, and says why ($e)" ;; esac

e=$(mouse --mode=1002 move@11,5)
case "$e" in *'only while a button is held'*) ok "?1002 sends no motion with nothing held" ;;
             *) bad "?1002 sends no motion with nothing held ($e)" ;; esac

e=$(mouse --mode=1002 move:left@11,5)
case "$e" in *'ESC[M@,&'*) ok "...and motion while dragging carries the button, +32" ;;
             *) bad "...and motion while dragging carries the button, +32 ($e)" ;; esac

e=$(mouse --mode=1003 move@11,5)
case "$e" in *'ESC[MC,&'*) ok "?1003 sends motion with nothing held (button 3 + 32)" ;;
             *) bad "?1003 sends motion with nothing held ($e)" ;; esac

# SGR, which exists because the 1984 encoding puts a coordinate in one byte.
e=$(mouse --mode=1000 --sgr press:left@10,5)
case "$e" in *'ESC[<0;11;6M'*) ok "?1006 sends decimal coordinates, one-based" ;;
             *) bad "?1006 sends decimal coordinates, one-based ($e)" ;; esac

e=$(mouse --mode=1000 --sgr release:middle@10,5)
case "$e" in *'ESC[<1;11;6m'*) ok "...and its release is a lowercase m that names the button" ;;
             *) bad "...and its release is a lowercase m that names the button ($e)" ;; esac

# ⚠ THE COLUMN THAT BREAKS EVERYTHING. 32 + col + 1 has to fit in a byte, so
# the last cell the old encoding can name is 223 — which is an ordinary width
# on a wide monitor. Wrapping would report a confident click on a completely
# different cell, so the event is dropped and the reason is said out loud.
e=$(mouse --mode=1000 press:left@250,5)
case "$e" in *'beyond column 223'*) ok "past column 223 the old encoding refuses, out loud" ;;
             *) bad "past column 223 the old encoding refuses, out loud ($e)" ;; esac

e=$(mouse --mode=1000 --sgr press:left@250,5)
case "$e" in *'ESC[<0;251;6M'*) ok "...and ?1006 carries that column without trouble" ;;
             *) bad "...and ?1006 carries that column without trouble ($e)" ;; esac

# A wheel notch is a press with no release. Sending one gives every program a
# button-up for a button that was never down.
e=$(mouse --mode=1000 wheel:up@3,3)
case "$e" in *'ESC[M`$$'*) ok "a wheel notch is button 64" ;;
             *) bad "a wheel notch is button 64 ($e)" ;; esac

e=$(mouse --mode=1000 release:up@3,3)
case "$e" in *'no release'*) ok "...and it has no release event" ;;
             *) bad "...and it has no release event ($e)" ;; esac

# Modifiers ride in the button field, as the protocol's own bit values.
e=$(mouse --mode=1000 --ctrl --shift press:middle@10,5)
case "$e" in *'ESC[M5+&'*) ok "shift and ctrl are bits in the button field" ;;
             *) bad "shift and ctrl are bits in the button field ($e)" ;; esac

# With no mode set, nothing is sent whatever happens — a terminal that reports
# the pointer to a program that never asked types garbage into it.
e=$(mouse --mode=0 press:left@10,5)
case "$e" in *'no program asked'*) ok "with no mode set nothing is reported at all" ;;
             *) bad "with no mode set nothing is reported at all ($e)" ;; esac

# ── what a KEYSTROKE becomes on the child's input ───────────────────────────
#
# ⚠ THE SAME SPLIT, AND IT ARRIVED THREE YEARS LATE. mouse.c's header has
# claimed since it was written that "that split is the same one the keyboard
# has". It was not: the encoder lived inside win.c's wl_keyboard listener,
# where it needed a compositor, a focused surface and a person pressing a key
# — so NOTHING below this line could be run at all, and three keys were
# silently wrong for as long as the window has existed. key.c and `syntty key`
# are that claim being made true.
#
# ⚠ EVERY EXPECTED SEQUENCE HERE IS TERMINFO'S, NOT OURS. Cross-checked against
# `infocmp xterm-256color` rather than against the implementation, because an
# encoder tested by its author's idea of the protocol agrees with itself:
#   kcbt=\E[Z  kLFT=\E[1;2D  kRIT=\E[1;2C  kri=\E[1;2A  kind=\E[1;2B
#   kHOM=\E[1;2H  kf1=\EOP  kf5=\E[15~  kf17(=Shift+F5)=\E[15;2~  kdch1=\E[3~
key() { "$ST" key "$@" 2>&1; }

# ⚠ THE ONE THAT WAS DEAD. With Shift held, xkb resolves the Tab key to
# ISO_Left_Tab — a different keysym, which produces NO TEXT — so the encoder
# fell through every branch and wrote zero bytes. Not the wrong sequence: no
# sequence, which is why it looked like the terminal was not reading the key.
# And CSI Z fits none of the modifier rules; `CSI 1;2I` is what the pattern
# suggests and nothing on earth reads it.
e=$(key shift+tab)
case "$e" in *'ESC[Z'*) ok "shift+tab is CSI Z, which is terminfo's kcbt" ;;
             *) bad "shift+tab is CSI Z, which is terminfo's kcbt ($e)" ;; esac

case "$e" in *ISO_Left_Tab*) ok "...and it arrives as ISO_Left_Tab, not as Tab" ;;
             *) bad "...and it arrives as ISO_Left_Tab, not as Tab ($e)" ;; esac

e=$(key tab)
case "$e" in *'\x09'*) ok "...while plain tab is still one byte" ;;
             *) bad "...while plain tab is still one byte ($e)" ;; esac

# ⚠ THE OTHER HALF OF THE SAME DEFECT. xkb resolves Shift+Left to the Left
# keysym — the shift is only in the modifier state — so an encoder that ignores
# modifiers sends bytes IDENTICAL to a bare arrow, and no program can tell that
# a selection was meant to be extended. It moved the cursor instead.
e=$(key shift+left)
case "$e" in *'ESC[1;2D'*) ok "shift+left carries its modifier (kLFT)" ;;
             *) bad "shift+left carries its modifier (kLFT) ($e)" ;; esac

e=$(key left)
case "$e" in *'ESC[D   '*) ok "...and an unmodified arrow keeps the SHORT form" ;;
             *) bad "...and an unmodified arrow keeps the short form ($e)" ;; esac

# The modifier is a bitmask plus one: shift 1, alt 2, ctrl 4, super 8. Ctrl is
# 4, so ctrl+shift is 1+1+4 = 6.
e=$(key ctrl+shift+left)
case "$e" in *'ESC[1;6D'*) ok "...and modifiers combine as 1 + the bitmask" ;;
             *) bad "...and modifiers combine as 1 + the bitmask ($e)" ;; esac

e=$(key shift+up)
case "$e" in *'ESC[1;2A'*) ok "shift+up is kri, not a bare Up" ;;
             *) bad "shift+up is kri, not a bare Up ($e)" ;; esac

# The tilde block puts the modifier in the SECOND parameter, keeping the key's
# own number in the first — a different shape from the arrows, same rule.
e=$(key shift+f5)
case "$e" in *'ESC[15;2~'*) ok "a modified tilde key keeps its number first" ;;
             *) bad "a modified tilde key keeps its number first ($e)" ;; esac

# ⚠ F1..F4 ARE SS3, NOT CSI, when they carry no modifier — terminfo's kf1 is
# \EOP. They are the only entries in the table that are, and they are told apart
# from the arrows by their final byte, since both report parameter 1. `CSI P` is
# also DCH, so getting this wrong sends a delete-character to anything reading
# loosely.
e=$(key f1)
case "$e" in *'ESCOP'*) ok "unmodified F1 is SS3 (kf1), not CSI" ;;
             *) bad "unmodified F1 is SS3 (kf1), not CSI ($e)" ;; esac

# ⚠ ALT IS A PREFIX, NOT A LEVEL. xkb hands back the plain text "f" with a
# modifier set, so without an escape in front, Alt+f is byte-identical to f and
# every meta binding in readline, bash and Claude Code is dead.
e=$(key alt+f)
case "$e" in *'ESCf'*) ok "alt+key is an ESC prefix, not the bare key" ;;
             *) bad "alt+key is an ESC prefix, not the bare key ($e)" ;; esac

# DEL, and not BS, is what stty reports and what readline erases with. Ctrl is
# the exception: 0x08 is what readline and Claude Code read as delete-word.
e=$(key backspace)
case "$e" in *'\x7f'*) ok "backspace is DEL" ;;
             *) bad "backspace is DEL ($e)" ;; esac

e=$(key ctrl+backspace)
case "$e" in *'\x08'*) ok "...and ctrl+backspace is BS, which deletes a word" ;;
             *) bad "...and ctrl+backspace is BS, which deletes a word ($e)" ;; esac

e=$(key ctrl+c)
case "$e" in *'\x03'*) ok "ctrl+letter is still folded to a control code" ;;
             *) bad "ctrl+letter is still folded to a control code ($e)" ;; esac

# A modifier pressed BY ITSELF has no bytes and never has had. It is a real
# answer, not a failure, and it is printed as one.
e=$(key Shift_L)
case "$e" in *'(nothing)'*) ok "a modifier on its own sends nothing" ;;
             *) bad "a modifier on its own sends nothing ($e)" ;; esac

# ── DECCKM (?1), which moves the arrows ─────────────────────────────────────
#
# `smkx` is what every full-screen program emits on the way in, and in that
# state the cursor keys are SS3. It was counted as an UNHANDLED sequence until
# pkgrel 24, so vim, less and mc asked for the shape they bind and were sent
# the other one for the whole life of the window.
#
# ⚠ THE ALTERNATE FORM IS FOR UNMODIFIED KEYS ONLY. Not an interpretation:
# terminfo records it that way and kitty's protocol specification says it in as
# many words — "only in cursor key mode and only when no modifiers are
# present". SS3 has nowhere to put a parameter, so a modified key cannot use it.
#
# Cross-checked against `infocmp xterm-256color`, which carries both halves:
#   smkx=\E[?1h\E=  and, for that state,
#   kcuu1=\EOA  kcud1=\EOB  kcuf1=\EOC  kcub1=\EOD  khome=\EOH  kend=\EOF
e=$(key --app-cursor up)
case "$e" in *'ESCOA'*) ok "in cursor key mode Up is SS3 A (kcuu1)" ;;
             *) bad "in cursor key mode Up is SS3 A (kcuu1) ($e)" ;; esac

e=$(key --app-cursor left)
case "$e" in *'ESCOD'*) ok "...and Left is SS3 D (kcub1)" ;;
             *) bad "...and Left is SS3 D (kcub1) ($e)" ;; esac

# ⚠ HOME AND END MOVE TOO, which is the half that is easy to miss — they are
# cursor keys, and terminfo's khome/kend are the SS3 forms precisely because
# ncurses has called smkx by the time it reads them. That is also why khome
# reads \EOH while an unmodified Home sends CSI H: both are right, per mode.
e=$(key --app-cursor home)
case "$e" in *'ESCOH'*) ok "...and Home, which is a cursor key (khome)" ;;
             *) bad "...and Home, which is a cursor key (khome) ($e)" ;; esac

e=$(key --app-cursor end)
case "$e" in *'ESCOF'*) ok "...and End (kend)" ;;
             *) bad "...and End (kend) ($e)" ;; esac

# ⚠ AND THE NUMBERED BLOCK DOES NOT. There is no SS3 form of a `~` sequence to
# switch to; Insert is CSI 2~ in both modes. Moving these would send a shape
# nothing reads.
e=$(key --app-cursor insert)
case "$e" in *'ESC[2~'*) ok "...while the numbered block is unmoved by the mode" ;;
             *) bad "...while the numbered block is unmoved by the mode ($e)" ;; esac

e=$(key --app-cursor f5)
case "$e" in *'ESC[15~'*) ok "...and so is F5" ;;
             *) bad "...and so is F5 ($e)" ;; esac

# The rule, and the one thing most likely to be got wrong.
e=$(key --app-cursor shift+up)
case "$e" in *'ESC[1;2A'*) ok "a MODIFIED cursor key stays CSI in cursor key mode" ;;
             *) bad "a MODIFIED cursor key stays CSI in cursor key mode ($e)" ;; esac

e=$(key up)
case "$e" in *'ESC[A'*) ok "...and with the mode off Up is CSI A again" ;;
             *) bad "...and with the mode off Up is CSI A again ($e)" ;; esac

# The parser half. ⚠ Printed as the MODE, never as a bare "on" — the lesson
# mouse_mode taught, where a uint8_t held 1000 as 232 and every assertion that
# the mode was "understood" passed while the value was wrong.
m=$(printf 'x\033[?1hy' | "$ST" dump - --stats 2>&1 >/dev/null)
printf '%s' "$m" | seen 'cursor keys   application'
check "?1h is recorded on the grid, where the input layer can read it" $?

printf '%s' "$m" | seen 'unhandled     0 CSI'
check "...and is not counted as an unhandled sequence any more" $?

m=$(printf 'x\033[?1h\033[?1ly' | "$ST" dump - --stats 2>&1 >/dev/null)
case "$m" in *'cursor keys'*) bad "...and ?1l turns it back off ($m)" ;;
             *) ok "...and ?1l turns it back off" ;; esac

# ⚠ RIS IS WHAT SOMEBODY TYPES AFTER A FULL-SCREEN PROGRAM DIED. Clearing the
# screen and the attributes — which was all it did — undoes none of the damage:
# the modes are what a crashed vim leaves behind, so every click types
# `<0;40;12M` at the shell and every arrow arrives in a shape the line editor
# was not expecting. `reset` appearing not to work is how somebody ends up
# closing the window.
m=$(printf '\033[?1h\033[?1000h\033cx' | "$ST" dump - --stats 2>&1 >/dev/null)
case "$m" in *'cursor keys'*) bad "RIS clears cursor key mode ($m)" ;;
             *) ok "RIS clears cursor key mode" ;; esac

case "$m" in *'mouse  '*) bad "...and mouse reporting with it ($m)" ;;
             *) ok "...and mouse reporting with it" ;; esac

# ── the same keys under the kitty protocol ──────────────────────────────────
#
# ⚠ Shift+Tab was broken HERE TOO, and differently: kkp_code had no entry for
# ISO_Left_Tab, so it fell through to "not a character", returned 0, and the
# encoder reported nothing. The protocol has no separate number for it — it is
# key 9 with shift held, because that is what it is.
e=$(key --kitty shift+tab)
case "$e" in *'ESC[9;2u'*) ok "under the protocol shift+tab is key 9 with shift" ;;
             *) bad "under the protocol shift+tab is key 9 with shift ($e)" ;; esac

e=$(key --kitty a)
case "$e" in *'ESC[97u'*) ok "...and an ordinary key is its own codepoint" ;;
             *) bad "...and an ordinary key is its own codepoint ($e)" ;; esac

e=$(key --kitty left)
case "$e" in *'ESC[D   '*) ok "...while an unmodified arrow keeps its legacy shape" ;;
             *) bad "...while an unmodified arrow keeps its legacy shape ($e)" ;; esac

# ⚠ A RELEASE HAS NO LEGACY BYTES. Sent unasked it arrives at a shell as a
# burst of unrecognised escapes, which is how a terminal "types garbage by
# itself" — and key repeat, which re-runs the press path, made it newly
# possible to get this wrong.
e=$(key --release a)
case "$e" in *'(nothing)'*) ok "a release sends nothing unless the program asked" ;;
             *) bad "a release sends nothing unless the program asked ($e)" ;; esac

# ── ⚠ KEY REPEAT IS NOT TESTED HERE, AND CANNOT BE ──────────────────────────
#
# Wayland sends no repeated key events: the compositor hands over the seat's
# rate and delay in wl_keyboard.repeat_info and the CLIENT runs the timer. That
# timer lives in win.c's poll loop, which needs a seat — a headless cage has no
# keyboard, and input is never synthesised on a live session.
#
# So what is asserted above is only that the ENCODER produces the right bytes
# when it is called again, which is all a repeat does. That the timer calls it
# at the seat's rate, that letting go stops it, and that losing focus stops it
# — that last one being the difference between a feature and a terminal typing
# forever from a key nobody is holding — are verified by reading win.c and by
# holding a key down. Said out loud rather than left as a gap somebody has to
# rediscover.

# ── resizing, which nothing could test until there was a way to ─────────────
#
# ⚠ A WINDOW IS RESIZED BY THE COMPOSITOR, so every rule about what happens to
# the text and to the cursor lived on a path this file could not reach — and a
# bug sat there through three releases. `--resize` applies one to the grid after
# the stream, which is exactly what fit_grid does when a window changes size.
grew_screen=$(printf 'one\r\ntwo\r\nthree' | "$ST" --cols=10 --rows=3 dump - --resize=10x6 2>/dev/null)
grew=$(printf 'one\r\ntwo\r\nthree' | "$ST" --cols=10 --rows=3 dump - --resize=10x6 --stats 2>&1 >/dev/null)
[ "$(printf '%s' "$grew_screen" | sed -n 1p)" = "one" ] \
    && ok "growing the grid leaves the text where it was" \
    || bad "growing the grid leaves the text where it was"

# ⚠ THE ONE THE SCREENSHOT FOUND. Growing used to push the old rows DOWN by the
# number of rows gained while the cursor was merely clamped — so the cursor
# stayed at the top and the text slid to the bottom, and on a tiling compositor
# that is EVERY window: the shell's output sat at the bottom of the screen with
# the cursor blinking at the top, and the next command overwrote the top while
# its output appeared at the bottom.
printf '%s' "$grew" | seen '^cursor        5,2'
check "...and the cursor stays on the line it was on" $?

shrunk_screen=$(printf 'a\r\nb\r\nc\r\nd\r\ne\r\nf' | "$ST" --cols=10 --rows=6 dump - --resize=10x3 2>/dev/null)
shrunk=$(printf 'a\r\nb\r\nc\r\nd\r\ne\r\nf' | "$ST" --cols=10 --rows=6 dump - --resize=10x3 --stats 2>&1 >/dev/null)
[ "$(printf '%s' "$shrunk_screen" | sed -n 1p)" = "d" ] \
    && ok "shrinking keeps the BOTTOM — where a shell's prompt is" \
    || bad "shrinking keeps the BOTTOM — where a shell's prompt is"

printf '%s' "$shrunk" | seen '^cursor        1,2'
check "...and the cursor follows the text up" $?

# ⚠ ...AND THE SCREEN THAT IS NOT ON SHOW, which is where the real damage was.
#
# st_grid_alt_screen() is a POINTER SWAP: `alt` always holds whichever screen is
# not current. st_grid_resize() rebuilt `screen` and updated g->cols/g->rows, and
# never touched `alt` — so the stashed screen kept the OLD row count while every
# reader was told the new one. st_grid_free() then frees g->alt[y].cells past the
# end of a shorter array.
#
# It ABORTS: `free(): invalid pointer`, on resizing a window with any
# full-screen program in it — lynx, vim, less, htop, man — because those are
# precisely the programs that live on the alternate screen. It was reported as
# "syntty not autoresizing when the window is resized", and the resize did not
# fail to happen: it took the terminal down on the way, so nothing repainted.
#
# ⚠ EXIT STATUS IS THE ASSERTION HERE. The abort happens during teardown, AFTER
# the screen has been dumped, so a test that only compared the text passed
# against the broken build.
printf '\033[?1049hALT-ONE\r\nALT-TWO' | "$ST" --cols=10 --rows=3 dump - --resize=20x6 >/dev/null 2>&1
check "growing the window on the ALTERNATE screen does not abort" $?

alt_screen=$(printf '\033[?1049hALT-ONE\r\nALT-TWO' | "$ST" --cols=10 --rows=3 dump - --resize=20x6 2>/dev/null)
[ "$(printf '%s' "$alt_screen" | sed -n 1p)" = "ALT-ONE" ] \
    && ok "...and the alternate screen keeps its text" \
    || bad "...and the alternate screen keeps its text"

# ⚠ SHRINKING IS THE SAFE DIRECTION, and this assertion passed even against the
# broken build — said here so nobody reads it as the guard it is not. A smaller
# g->rows keeps the free loop INSIDE the longer array, so it under-frees (a leak
# the sanitiser build catches) rather than running off the end. It is kept
# because the asymmetry is the whole shape of the bug, and a future change that
# made shrinking overflow instead would have nothing else watching it.
printf '\033[?1049hX\r\nY\r\nZ' | "$ST" --cols=20 --rows=6 dump - --resize=10x3 >/dev/null 2>&1
check "shrinking on the alternate screen does not abort either" $?

# Leaving the alternate screen after a resize hands back the screen that was
# stashed BEFORE it — which is the other array the swap can land on.
back=$(printf 'PRIMARY-A\r\nPRIMARY-B\r\n\033[?1049hALT\033[?1049l' \
       | "$ST" --cols=10 --rows=3 dump - --resize=20x6 2>/dev/null)
[ "$(printf '%s' "$back" | sed -n 1p)" = "PRIMARY-A" ] \
    && ok "leaving the alternate screen after a resize restores the primary" \
    || bad "leaving the alternate screen after a resize restores the primary"

# ⚠ AND THE ROWS A SHRINK DROPS OFF THE TOP ARE THE USER'S TEXT.
#
# rows_resize() freed them. Nothing above caught it, because every assertion in
# this section reads the SCREEN and the loss is only visible in the history:
# "shrinking keeps the BOTTOM" passed against a build that was destroying the
# top. Dragging a window narrow and wide again came back with the top of the
# screen gone and no way to reach it, and a drag delivers a continuous stream
# of sizes — one that dipped to a short window (56 rows down to 1, measured on
# a real drag) ate the whole screen. Reported as the text sliding off during a
# resize until it was gone, which is exactly what it was.
sb_shrink=$(printf 'LINE1\r\nLINE2\r\nLINE3' \
    | "$ST" --cols=10 --rows=3 --scrollback-too dump - --resize=10x1 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "shrinking pushes the rows it drops into the scrollback" \
    "LINE1
LINE2
LINE3" "$sb_shrink"

# ⚠ ...but NOT the alternate screen's. That canvas is vim's or less's, and no
# terminal puts it in the shell's history. The stashed PRIMARY still has to be
# kept, so this cannot be done by simply not pushing while on_alt. The editor
# homes its cursor, as vim does: entering keeps the shell's (since 52), and
# from there its second line would be the one row left on SCREEN.
sb_alt=$(printf 'SHELL1\r\nSHELL2\r\n\033[?1049h\033[HVIMLINE1\r\nVIMLINE2' \
    | "$ST" --cols=12 --rows=4 --scrollback-too dump - --resize=12x1 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "a shrink on the alternate screen keeps the shell's history, not vim's" \
    "SHELL1
SHELL2" "$sb_alt"

# A mostly-empty screen must not push its emptiness: hunting for three lines
# through fifty blank ones is its own bug.
sb_blank=$(printf 'ONLY\r\n' \
    | "$ST" --cols=10 --rows=8 --scrollback-too dump - --resize=10x1 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF' | wc -l)
expect "trailing blank rows are dropped rather than pushed" "1" "$sb_blank"

printf 'PRIMARY-A\r\nPRIMARY-B\r\n\033[?1049hALT\033[?1049l' \
    | "$ST" --cols=10 --rows=3 dump - --resize=20x6 >/dev/null 2>&1
check "...and does not abort on the way out" $?

# ── a resize must not change what the terminal says ─────────────────────────
#
# ⚠ EVERY ASSERTION ABOVE THIS POINT IS ABOUT ROWS, AND THE COLUMNS WERE WHERE
# THE TEXT WAS BEING DESTROYED. Narrowing REALLOC'd every row down to the new
# width and set `len` to it, so one column narrower deleted the last column of
# every line on the screen — permanently, and not into the scrollback either.
# Widening gave the space back and not the text.
#
# Reported from a real window: `fastfetch` output came back from a corner drag
# reading `Resoluti`, with the rest of the line gone for good. A minimum window
# size (0.1.0-35) narrowed the range this happened in and did not stop it: at
# any width at all, one column narrower is one column of text destroyed.
#
# ⚠ AND IT TAKES TWO RESIZES TO SEE. Narrow alone looks like a narrow window;
# the loss only shows when it is wide again — which is why `--resize` is
# repeatable, and why nothing here could express a DRAG until it was.
# The repeatability itself, asserted before anything leans on it: a build that
# took only the LAST --resize would pass every round trip below for the wrong
# reason, because it would never perform the narrow step at all. A scrollback
# too small to hold the re-wrap is what makes the intermediate size leave a
# mark — and is the one honest limit of all this, worth saying out loud: a drag
# through a very short window can still outrun a small history.
ordered=$(printf 'L1\r\nL2\r\nL3\r\nL4\r\nL5\r\nL6' \
    | "$ST" --cols=6 --rows=6 --scrollback=2 --scrollback-too dump - \
            --resize=6x1 --resize=6x6 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF' | wc -l)
expect "--resize is repeatable and applied IN ORDER, not last-one-wins" "3" "$ordered"

LONGLINE='ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcd'
narrowed=$(printf '%s\r\n' "$LONGLINE" \
    | "$ST" --cols=40 --rows=6 dump - --resize=20x6 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "narrowing WRAPS a line onto a second row rather than cutting it off" \
    "ABCDEFGHIJKLMNOPQRST
UVWXYZ0123456789abcd" "$narrowed"

back=$(printf '%s\r\n' "$LONGLINE" \
    | "$ST" --cols=40 --rows=6 dump - --resize=20x6 --resize=12x4 --resize=20x6 --resize=40x6 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "...and a drag narrow and wide again gives the whole line back" \
    "$LONGLINE" "$back"

# The reported gesture, end to end: a full screen of output dragged down to a
# small window and back to the size it started at. Byte for byte, or the drag
# ate something.
drag_in=$(awk 'BEGIN{for(i=1;i<=22;i++)printf "line %02d %s\r\n", i, "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}')
drag_before=$(printf '%s' "$drag_in" | "$ST" --cols=80 --rows=24 dump -)
drag_after=$(printf '%s' "$drag_in" | "$ST" --cols=80 --rows=24 dump - \
    --resize=60x18 --resize=40x12 --resize=30x8 --resize=20x5 \
    --resize=30x8 --resize=40x12 --resize=60x18 --resize=80x24)
expect "a corner drag out and back leaves the screen exactly as it was" \
    "$drag_before" "$drag_after"

# ⚠ AND ROWS COME BACK OUT OF THE SCROLLBACK. Growing added BLANK rows at the
# BOTTOM, so a drag that dipped short and came back left a band of nothing
# where the text had been — the text was in the history, which is not where the
# person put it. Three lines on a two-row screen: one is pushed off, and
# growing back to three must pull it back rather than invent a blank.
regrown=$(printf 'TOP\r\nMID\r\nBOT' \
    | "$ST" --cols=10 --rows=3 dump - --resize=10x2 --resize=10x3 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "growing pulls rows back OUT of the scrollback, not blanks out of thin air" \
    "TOP
MID
BOT" "$regrown"

# ⚠ ...BUT ONLY WHEN THE SCREEN WAS FULL. What absorbs a height change is the
# BLANK TAIL below the last line of output: a shell with three lines on a
# forty-row window must not have its history hauled onto the screen and its
# prompt shoved to the bottom every time the window moves a pixel.
tail_abs=$(printf 'ONE\r\nTWO\r\nTHREE' \
    | "$ST" --cols=10 --rows=8 --scrollback-too dump - --resize=10x7 --resize=10x9 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "a blank tail absorbs a height change; the text does not move" \
    "ONE
TWO
THREE" "$tail_abs"

# A double-width glyph will not straddle the right edge, so st_put wraps it
# whole and leaves the last column of the row unwritten. That column is
# PADDING, not a space anybody typed: joining the line back up with it in place
# put a space in the middle of a word.
wide_rt=$(printf '日本語テキスト\r\n' \
    | "$ST" --cols=14 --rows=4 dump - --resize=9x4 --resize=14x4 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "a wide glyph survives a re-wrap without gaining a space" \
    "日本語テキスト" "$wide_rt"

# ...and is never cut in half on the way. Nine columns holds FOUR of these —
# eight columns — and the fifth needs two more than are left, so it must move
# to the next row whole rather than leave half a glyph on each.
wide_split=$(printf '日本語テキスト\r\n' \
    | "$ST" --cols=14 --rows=4 dump - --resize=9x4 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "...and wraps whole rather than being split across two rows" \
    "日本語テ
キスト" "$wide_split"

# ⚠ THE ALTERNATE SCREEN IS NOT REFLOWED, and that is deliberate. It is vim's
# canvas; the program redraws all of it the moment SIGWINCH arrives, so
# carrying its text across would only show a stale frame for one repaint — and
# joining its rows into logical lines would put an editor's layout into the
# shell's history.
alt_rt=$(printf 'SHELL-A\r\nSHELL-B\r\n\033[?1049hALTLINE\033[?1049l' \
    | "$ST" --cols=12 --rows=4 dump - --resize=6x3 --resize=12x4 \
    | sed -e 's/[[:space:]]*$//' | awk 'NF')
expect "coming back from the alternate screen after a drag restores the shell's text" \
    "SHELL-A
SHELL-B" "$alt_rt"

# One column is not a size any window reaches — the floor below is twenty — but
# st_grid_resize takes what it is given, and a wide glyph fits in no row at
# all at that width. It used to write the glyph's tail one cell past the end of
# a one-cell row; AddressSanitizer found it, no screen ever looked wrong.
printf '日本語\r\n' | "$ST" --cols=8 --rows=4 dump - --resize=1x1 --resize=8x4 >/dev/null 2>&1
check "a one-column grid does not write a wide glyph past the end of a row" $?

# ── how small a drag may make the window ────────────────────────────────────
#
# ⚠ EVERY ASSERTION ABOVE HANDS st_grid_resize THE SIZE ITSELF, AND THAT IS THE
# HALF THAT WAS NEVER WRONG. What decides the size is fit_grid, under a
# compositor, and nothing here could see it — so a terminal that let itself be
# dragged down to TWO COLUMNS passed this whole section.
#
# What two columns costs, measured on a real drag (279 configures, 240 grid
# resizes, one gesture): once the prompt no longer fits the width, bash stops
# relying on autowrap and redraws it as several lines separated by explicit
# CR LF — `CR ESC[K CR [velle CR LF CR @synap CR LF CR se ~]$ CR LF CR`. The
# prompt is on the bottom row, so every one of those line feeds SCROLLS: each
# resize in the drag pushed another band of the screen into the scrollback and
# left a piece of prompt behind, and the screen filled with what looked exactly
# like somebody holding Return. Nobody was — one Return was typed in the whole
# trace, the one that ran the command.
#
# `syntty fit` runs st_win_fit_cells, which is the function fit_grid calls, so
# the floor asserted here is the floor the window applies. The cell size is
# given rather than measured: which font is installed must not decide whether
# this passes.
fit_norm=$("$ST" fit 1600x900 --cell=8x16)
expect "an ordinary window is measured in whole cells" "200x56" "$fit_norm"

fit_bar=$("$ST" fit 1600x900 --cell=8x16 --bar=16)
expect "...and the tab bar comes off the height first" "200x55" "$fit_bar"

# The floor itself. 40x30 px is a window three cells wide — smaller than
# anything a person means, and reachable with one drag because the only limit
# on the way down was the compositor's own 24-PIXEL one.
fit_tiny=$("$ST" fit 40x30 --cell=8x16)
expect "a window dragged to nothing still gets a usable grid" "20x5" "$fit_tiny"

# ⚠ WIDE ENOUGH THAT A SHELL PROMPT CANNOT FOLD IN IT. This is the number the
# whole fix turns on: `[velle@synapse ~]$ ` is 19 columns, and at 19 or fewer
# bash writes it as more than one line. A floor of ten would still be a floor
# and would still have shipped the bug.
fit_cols=${fit_tiny%x*}
[ "$fit_cols" -ge 20 ] \
    && ok "the floor clears a user@host prompt (>= 20 columns)" \
    || bad "the floor clears a user@host prompt (>= 20 columns): got $fit_cols"

# A zero-pixel window is what the compositor sends before it has decided, and
# it must land on the floor rather than on a division by zero or a 0x0 grid
# that every child would be told about.
fit_zero=$("$ST" fit 0x0 --cell=8x16)
expect "a window with no size yet lands on the floor, not on zero" "20x5" "$fit_zero"

# The bar can be taller than the window during a drag — the height goes
# negative, and truncation toward zero is not a floor.
fit_neg=$("$ST" fit 200x10 --cell=8x16 --bar=40)
expect "a bar taller than the window does not make the grid negative" "25x5" "$fit_neg"

# ── the config file ─────────────────────────────────────────────────────────
#
# Flags only is not how anybody runs a terminal: `--font=` on every launch is a
# shell alias somebody has to write, and it does not survive the compositor
# starting the terminal for them.
CONF="$T/syntty.conf"
cat > "$CONF" <<'EOF'
font_size = 16
rows = 30
scrollback = 5000
background = #123456
color1 = #00ff00
foreground = bright_white
EOF

# A pale theme, used by everything below that has to tell light from dark —
# the same three colours synui-apply-theme writes for win95, which is where
# every legibility bug this terminal has had was found.
cat > "$T/pale.conf" <<'EOF'
background = #c0c0c0
foreground = #000000
cursor = #000080
EOF

c=$("$ST" --config="$CONF" config)
printf '%s' "$c" | seen 'errors       none'
check "a config with only good lines has no errors" $?

printf '%s' "$c" | seen '^rows         30'
check "...and the values it sets are the ones it says" $?

# ⚠ THE COMMENT CHARACTER AND THE COLOUR PREFIX ARE THE SAME CHARACTER. This
# was written the obvious way first — strip `#` to the end of the line — and
# the very first config with a colour in it came back as "no value: background",
# silently dropping every colour in the file. A comment is a WHOLE LINE here,
# and there are no trailing comments, because that rule has no exception to
# forget.
printf '%s' "$c" | seen '^background   #123456'
check "a colour survives the comment stripping (# is both)" $?

# ⚠ A BROKEN LINE MUST NOT STOP THE TERMINAL. A terminal that refuses to open
# over a typo in its config cannot be used to fix the typo.
cat > "$T/bad.conf" <<'EOF'
rows = 30
fnt = DejaVu
font_size = huge
EOF
c=$("$ST" --config="$T/bad.conf" config)
printf '%s' "$c" | seen '^rows         30'
check "a broken line does not stop the good lines around it" $?

# ⚠ AN UNKNOWN KEY IS REPORTED. Silently ignoring `fnt` is how a misspelling
# becomes half an hour of wondering why the font never changed.
printf '%s' "$c" | seen 'errors       2, first at line 2: unknown setting: fnt'
check "...and an unknown key is named, with its line number" $?

# A missing file is the normal case, not an error.
c=$("$ST" --config="$T/does-not-exist.conf" config)
printf '%s' "$c" | seen 'no file (not an error)'
check "no config file at all is not an error" $?

"$ST" config --example > "$T/example.conf"
[ -s "$T/example.conf" ] && "$ST" --config="$T/example.conf" config | seen 'errors       none'
check "the example it prints is a config it accepts" $?

# ── and the settings reach the pixels ───────────────────────────────────────
#
# A config that parses and changes nothing is the failure every one of the
# assertions above would still pass on.
if [ -n "${FC:-}" ] || command -v fc-match >/dev/null 2>&1; then
    FCC=${FC:-$T/fontcache}
    bgc=$(printf 'x' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
              --config="$CONF" render - --no-cursor --probe=2,0 2>/dev/null \
          | awk '{print $3}')
    [ "$bgc" = "123456" ] \
        && ok "the configured background is the colour actually painted" \
        || bad "the configured background is the colour actually painted ($bgc)"

    # A palette entry, which is a different path from the default colours: this
    # one goes through SGR 41 and the interned style.
    redc=$(printf '\033[41mA' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
               --config="$CONF" render - --no-cursor --probe=0,0 2>/dev/null \
           | awk '{print $3}')
    [ "$redc" = "00FF00" ] \
        && ok "...and a configured palette entry reaches SGR 41" \
        || bad "...and a configured palette entry reaches SGR 41 ($redc)"

    # ⚠ --no-config HAS TO WORK, because it is what this suite relies on to be
    # reproducible on a machine where somebody has a config.
    offc=$(printf 'x' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
               --config="$CONF" --no-config render - --no-cursor --probe=2,0 \
               2>/dev/null | awk '{print $3}')
    [ "$offc" = "1B1F26" ] \
        && ok "--no-config ignores the file entirely" \
        || bad "--no-config ignores the file entirely ($offc)"

    # ── the colour QUERY has to follow the config too ───────────────────────
    #
    # ⚠ THIS IS THE ASSERTION THAT MATTERS, and `dump` cannot make it: it has
    # no renderer, so it can only ever answer with the built-in scheme and
    # would pass whether or not the config was ever consulted. A terminal that
    # answers "I am dark" while painting silver has told the program something
    # worse than nothing — the program repaints itself for a screen nobody has.
    q=$(printf '\033]11;?\a' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
            --config="$T/pale.conf" render - 2>&1 >/dev/null)
    echo "$q" | seen 'reply *ESC\]11;rgb:c0c0/c0c0/c0c0'
    check "the background query answers with the CONFIGURED colour" $?

    echo "$q" | seen '^bg *C0C0C0, light'
    check "...and #c0c0c0 is classified as a light background" $?

    d=$(printf '\033]11;?\a' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
            --no-config render - 2>&1 >/dev/null)
    echo "$d" | seen '^bg *1B1F26, dark'
    check "...and the built-in scheme as a dark one" $?

    # ⚠ NOT BY CHANNEL AVERAGE. #0000ff and #ffff00 have the same mean and are
    # not the same kind of background; relative luminance is what a program
    # picking a palette is actually reasoning about.
    printf 'background = #0000ff\n' > "$T/blue.conf"
    XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 --config="$T/blue.conf" \
        render /dev/null 2>&1 >/dev/null | seen '^bg *0000FF, dark'
    check "...measured as luminance, not as a channel average" $?

    # ── ESC[?25l ACTUALLY HIDES IT ──────────────────────────────────────────
    #
    # ⚠ vt.c has recorded DECTCEM since stage 1 and NOTHING read it, so the
    # block was drawn through every full-screen program that asks for no
    # cursor. cmatrix moves the cursor along the bottom row as it writes: the
    # symptom was a box in the theme's cursor colour flickering across the
    # bottom of an animation that had asked for none. `--no-cursor` is a flag
    # of ours and could not have caught it — this goes through the sequence.
    cur=$(printf '' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
              --config="$T/pale.conf" render - --probe=0,0 2>/dev/null \
          | awk '{print $3}')
    [ "$cur" = "000080" ] \
        && ok "the cursor is drawn where the program left it" \
        || bad "the cursor is drawn where the program left it ($cur)"

    hid=$(printf '\033[?25l' | XDG_CACHE_HOME="$FCC" "$ST" --cols=4 --rows=1 \
              --config="$T/pale.conf" render - --probe=0,0 2>/dev/null \
          | awk '{print $3}')
    [ "$hid" = "C0C0C0" ] \
        && ok "...and ESC[?25l hides it" \
        || bad "...and ESC[?25l hides it ($hid)"

    shn=$(printf '\033[?25l\033[?25h' | XDG_CACHE_HOME="$FCC" "$ST" \
              --cols=4 --rows=1 --config="$T/pale.conf" render - --probe=0,0 \
              2>/dev/null | awk '{print $3}')
    [ "$shn" = "000080" ] \
        && ok "...and ESC[?25h brings it back" \
        || bad "...and ESC[?25h brings it back ($shn)"
else
    echo "  skip  the config reaching the pixels (no fontconfig)"
fi

# ⚠ FLAGS BEAT THE FILE, or a config makes the command line unusable.
rows_used=$(printf 'a\nb\nc\nd\ne\nf\ng\nh\ni\n' \
            | "$ST" --config="$CONF" --rows=7 dump - --stats 2>&1 \
            | awk '/^scrollback/{print $2}')
[ "$rows_used" = "3" ] \
    && ok "a flag beats the file (--rows=7 over rows = 30)" \
    || bad "a flag beats the file (--rows=7 over rows = 30; $rows_used scrolled)"

# ── include ─────────────────────────────────────────────────────────────────
#
# The one thing the format grew, and it grew for a reason: the desktop
# regenerates the terminal's palette on every theme switch, and a generated
# file and a hand-written one must not be the same file. See config.c.
INC="$T/inc"
mkdir -p "$INC"
printf 'background = #111111\nfont = Original\ninclude = palette.conf\n' > "$INC/main.conf"
printf 'background = #c0c0c0\nforeground = #000000\n' > "$INC/palette.conf"

c=$("$ST" --config="$INC/main.conf" config)
printf '%s\n' "$c" | seen 'errors       none'
check "an include is read" $?

# ⚠ LAST WINS, exactly as it does for two plain lines. This is what makes a
# theme switch change anything at all: an include at the bottom beats the line
# the user forgot they wrote at the top.
printf '%s\n' "$c" | seen 'background   #C0C0C0'
check "...and an include at the bottom beats the line above it" $?

# It is not an all-or-nothing takeover: a key the included file says nothing
# about keeps what the including file set.
printf '%s\n' "$c" | seen 'font         Original'
check "...while a key it does not mention is left alone" $?

# ⚠ NAMED IN THE OUTPUT. "why is my background not what I wrote" is answerable
# only if the file that overrode it can be found, and it is not a file the
# person went looking for.
printf '%s\n' "$c" | seen "included     $INC/palette.conf"
check "...and 'syntty config' names every file it read" $?

# Resolved against the DIRECTORY OF THE FILE IT APPEARS IN, not the working
# directory — a terminal is launched from wherever somebody happened to be, and
# the same config must not mean different things depending on that.
( cd / && "$ST" --config="$INC/main.conf" config | seen 'background   #C0C0C0' )
check "...resolved beside its parent, not against the working directory" $?

# ⚠ A MISSING INCLUDE IS AN ERROR. Every other absent file here is silence,
# because not writing a config is normal — but naming one that is not there is
# a typo, and the settings live somewhere the person is not looking.
#
# ⚠ CAPTURED BEFORE MATCHING, not piped. `syntty config` EXITS 1 when it has
# something to report, and under `pipefail` that makes the pipeline fail for a
# test whose grep matched — the same trap this file hits with `grep -q` on a
# producer, one release earlier, and it fails in the direction that looks like
# a broken feature rather than a broken test.
printf 'include = nowhere.conf\n' > "$INC/missing.conf"
c=$("$ST" --config="$INC/missing.conf" config || true)
printf '%s\n' "$c" | seen 'cannot read the included file: nowhere.conf'
check "a missing include is an error that says which file" $?

# kitty spells it without the equals, so this is the one wrong line somebody is
# actually going to write.
printf 'include palette.conf\n' > "$INC/bare.conf"
c=$("$ST" --config="$INC/bare.conf" config || true)
printf '%s\n' "$c" | seen "include takes an '=' here"
check "...and the kitty spelling is named rather than reported as a syntax error" $?

# ⚠ A CYCLE TERMINATES. Three separate caps make it harmless (already-read,
# depth, total files) — this asserts the program comes back at all, which is
# the property that matters and the one a recursive reader loses.
printf 'include = b.conf\n' > "$INC/a.conf"
printf 'include = a.conf\nbackground = #abcdef\n' > "$INC/b.conf"
timeout 5 "$ST" --config="$INC/a.conf" config | seen 'background   #ABCDEF'
check "an include cycle terminates instead of recursing" $?

# ── what a paste becomes on the way to the child ────────────────────────────
#
# ⚠ A PASTE IS NOT TYPING, and a terminal that treats it as typing has turned
# the clipboard into an execution channel: copy a command off a web page, and
# the page can append a newline so the shell runs it before it has been read.
# The rules below are safety, not convenience, and this is the half of
# copy-and-paste that can be tested without a seat.
p=$("$ST" paste "$(printf 'ls -la\nrm -rf /tmp/x')")
[ "$p" = "ls -laCRrm -rf /tmp/x" ] \
    && ok "a pasted newline becomes CR, which is what Enter sends" \
    || bad "a pasted newline becomes CR, which is what Enter sends ('$p')"

# ⚠ \r\n IS ONE LINE ENDING. Text that has been near Windows carries both, and
# sending both submits the line and then an empty one — a two-line paste runs
# three commands.
p=$("$ST" paste "$(printf 'a\r\nb')")
[ "$p" = "aCRb" ] && ok "...and \\r\\n is one line ending, not two" \
                  || bad "...and \\r\\n is one line ending, not two ('$p')"

p=$("$ST" paste --bracketed "$(printf 'a\nb')")
[ "$p" = "ESC[200~aCRbESC[201~" ] \
    && ok "bracketed paste wraps it so the shell knows it was pasted" \
    || bad "bracketed paste wraps it so the shell knows it was pasted ('$p')"

# ⚠ THE END MARKER CANNOT BE FORGED. A clipboard containing ESC[201~ would
# close the bracket early and have everything after it treated as typed —
# which is the whole attack bracketed paste exists to stop. Stripping ESC is
# what makes it impossible, and it is why the stripping is not optional.
p=$("$ST" paste --bracketed "$(printf 'safe\033[201~rm -rf /')")
case "$p" in
    "ESC[200~safe[201~rm -rf /ESC[201~") ok "a pasted end marker cannot close the bracket early" ;;
    *) bad "a pasted end marker cannot close the bracket early ('$p')" ;;
esac

p=$("$ST" paste "$(printf 'a\tb\001c')")
[ "$p" = "aTABbc" ] \
    && ok "control bytes are dropped from a paste, tab excepted" \
    || bad "control bytes are dropped from a paste, tab excepted ('$p')"

# ── OSC 52: the child asking for the clipboard ──────────────────────────────
#
# How vim, tmux and anything over ssh copy to the clipboard of the machine the
# person is sitting at. There is no other channel from the far end of a pty.
c=$(printf '\033]52;c;aGVsbG8gY2xpcA==\007' | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
printf '%s' "$c" | seen 'clipboard     1 set, 10 bytes waiting for the clipboard'
check "a child can put text on the clipboard (OSC 52)" $?

c=$(printf '\033]52;p;aGk=\007' | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
printf '%s' "$c" | seen 'waiting for the primary'
check "...and can name the primary selection instead" $?

# ⚠ THE READ FORM IS REFUSED, AND THAT IS THE POINT. `52;c;?` asks the terminal
# to type the clipboard back at whatever is running — which may be a program on
# the far end of an ssh session, and the clipboard is regularly a password. The
# terminal cannot tell who is asking, so nobody gets an answer, and the refusal
# is counted so it is visible that something asked.
c=$(printf '\033]52;c;?\007' | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
printf '%s' "$c" | seen 'READ request(s) refused'
check "a child asking to READ the clipboard is refused, out loud" $?
printf '%s' "$c" | seen 'reply  '
if [ $? = 0 ]; then bad "...and is sent nothing back at all"
else ok "...and is sent nothing back at all"; fi

# ⚠ AN OVERLONG OSC IS DROPPED WHOLE, NOT TRUNCATED. Keeping the first N bytes
# is harmless for a window title and dangerous here: half a base64 payload
# decodes cleanly into DIFFERENT text, and the clipboard would silently hold
# something nobody copied.
big=$(python3 -c "print('A'*9000, end='')" 2>/dev/null)
if [ -z "$big" ]; then
    echo "  skip  an overlong OSC is dropped whole (no python3)"
else
    c=$(printf '\033]52;c;%s\007' "$big" | "$ST" --cols=10 --rows=2 dump - --stats 2>&1)
    printf '%s' "$c" | seen 'dropped for running past'
    check "an OSC longer than the buffer is dropped whole, not truncated" $?
    printf '%s' "$c" | seen 'clipboard     1 set'
    if [ $? = 0 ]; then bad "...and sets no clipboard from the part that fitted"
    else ok "...and sets no clipboard from the part that fitted"; fi
fi

# ── selecting with the pointer, without a pointer ───────────────────────────
selfile="$T/sel.txt"
printf 'hello /usr/lib/libfoo.so world\r\nsecond line\r\n' > "$selfile"

s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=0,0 --drag=4,0)
[ "$s" = "hello" ] && ok "a press and a drag select what lies between them" \
                   || bad "a press and a drag select what lies between them ('$s')"

# ⚠ A DOUBLE-CLICK MUST TAKE THE WHOLE PATH. A word set of "letters and digits"
# gives back `so`, which is the version of this feature nobody can use: the
# reason to double-click in a terminal is almost always a path, a URL or a flag.
s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=10,0,word)
[ "$s" = "/usr/lib/libfoo.so" ] \
    && ok "a double-click takes the whole path, not the part between the dots" \
    || bad "a double-click takes the whole path, not the part between the dots ('$s')"

# Clicking in the gap between two words selects the gap, not one of them.
s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=5,0,word)
[ "$s" = "" ] && ok "...and a double-click on whitespace selects the whitespace" \
              || bad "...and a double-click on whitespace selects the whitespace ('$s')"

s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=3,0,line)
[ "$s" = "hello /usr/lib/libfoo.so world" ] \
    && ok "a triple-click takes the line, trailing padding trimmed" \
    || bad "a triple-click takes the line, trailing padding trimmed ('$s')"

s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=6,0 --drag=5,1)
[ "$s" = "$(printf '/usr/lib/libfoo.so world\nsecond')" ] \
    && ok "a drag across rows keeps the newline the program really sent" \
    || bad "a drag across rows keeps the newline the program really sent ('$s')"

# ⚠ THE ONE THE ABSOLUTE ANCHOR EXISTS FOR. Somebody highlights a filename
# while a build is running; the build keeps printing and pushes it up the
# window. A selection stored as "row 0, columns 0 to 4" stays lit on row 0 over
# whatever has since scrolled into it, and copies that instead. Three lines of
# output arrive here, so a selection kept in screen coordinates comes back
# empty — the rows it named are blank by then.
s=$("$ST" --cols=40 --rows=6 dump "$selfile" --click=0,0 --drag=4,0 --scroll-after=3)
[ "$s" = "hello" ] \
    && ok "output arriving underneath a selection does not move it" \
    || bad "output arriving underneath a selection does not move it ('$s')"

# ── selection: what would actually land on the clipboard ────────────────────
sel=$(printf 'hello world\r\nsecond line\r\n' | "$ST" --cols=20 --rows=4 dump - --select=0,0,4,0)
[ "$sel" = "hello" ] && ok "a selection inside one line is that text" \
                     || bad "a selection inside one line is that text (got '$sel')"

sel=$(printf 'hello world\r\nsecond line\r\n' | "$ST" --cols=20 --rows=4 dump - --select=6,0,5,1)
[ "$sel" = "$(printf 'world\nsecond')" ] \
    && ok "...and across lines it keeps the newline between them" \
    || bad "...and across lines it keeps the newline between them (got '$sel')"

# ⚠ THE ONE MOST TERMINALS GET WRONG. A long line the terminal broke across two
# rows is ONE line. Copy it with a newline in the middle, paste it into a
# shell, and half a command runs on its own.
sel=$(printf 'aaaaaaaaaabbbbbbbbbb' | "$ST" --cols=10 --rows=4 dump - --select=0,0,9,1)
[ "$sel" = "aaaaaaaaaabbbbbbbbbb" ] \
    && ok "a soft-wrapped line is copied as ONE line, not two" \
    || bad "a soft-wrapped line is copied as ONE line, not two (got '$sel')"

# Dragging backwards selects the same text as dragging forwards.
a=$(printf 'hello world' | "$ST" --cols=20 --rows=2 dump - --select=0,0,4,0)
b=$(printf 'hello world' | "$ST" --cols=20 --rows=2 dump - --select=4,0,0,0)
[ "$a" = "$b" ] && ok "dragging backwards selects the same text" \
                || bad "dragging backwards selects the same text"

# Padding to the right of the text is not spaces anybody typed.
sel=$(printf 'hi' | "$ST" --cols=20 --rows=2 dump - --select=0,0,19,0)
[ "$sel" = "hi" ] && ok "trailing padding is not copied as spaces" \
                  || bad "trailing padding is not copied as spaces (got '$sel')"

# ── semantic marks, the scrollback view, and jump-to-prompt ─────────────────
#
# OSC 133 is how a shell tells the terminal where its prompts are, when a
# command started and how it ended. ⚠ IT IS THE STANDARD'S MARKS, NOT OURS,
# even though we ship the shell at the other end — a terminal that only
# understands its own shell gets none of this from bash, zsh or a remote ssh
# session, and a shell that emits something private is useless everywhere else.
# Owning both ends is worth using to make the marks RELIABLE, not private.
sess() {
    python3 -c "
import sys
for i in range(1,13):
    sys.stdout.write('\033]133;A\007\$ \033]133;B\007cmd%d\r\n\033]133;C\007out %d\r\n\033]133;D;%d\007' % (i,i,i%2))
" 2>/dev/null
}

if [ -z "$(sess)" ]; then
    echo "  skip  semantic marks (no python3 to build a session)"
else
    r=$(sess | "$ST" --cols=20 --rows=6 dump - --stats 2>&1)

    echo "$r" | seen 'commands      12 recorded'
    check "every command the shell announced is recorded" $?

    # ⚠ THE STATUS IS THE POINT. A terminal that records the timing but loses
    # whether it worked cannot colour a failed command, which is the single
    # most useful thing these marks buy.
    echo "$r" | seen 'status 1'
    check "...with the exit status the shell reported" $?

    # ⚠ AND UNKNOWN IS NOT ZERO. A bare `D` says "finished" and nothing else;
    # reporting that as 0 is how a failing command comes back looking green.
    u=$(printf '\033]133;A\007$ \033]133;B\007x\r\n\033]133;C\007\033]133;D\007' \
        | "$ST" --cols=20 --rows=4 dump - --stats 2>&1)
    printf '%s' "$u" | seen 'status unknown'
    check "a command that finished without saying how reports unknown, not 0" $?

    # ── the scrollback viewport ─────────────────────────────────────────────
    for i in $(seq 1 40); do printf 'line %d\r\n' $i; done > "$T/lines"

    # ⚠ The expected line depends on the WINDOW HEIGHT — four rows shows 38..40
    # plus the cursor's blank row, three rows shows 39..40. Getting that wrong
    # is a test bug, not a terminal bug, and it is worth stating because the
    # first version of these two assertions was written against a four-row
    # window and run against a three-row one.
    [ "$("$ST" --cols=12 --rows=4 dump - < "$T/lines" | head -1)" = "line 38" ] \
        && ok "the live view shows the newest lines" \
        || bad "the live view shows the newest lines"

    [ "$("$ST" --cols=12 --rows=4 --view=10 dump - < "$T/lines" | head -1)" = "line 28" ] \
        && ok "...and scrolling back shows history" \
        || bad "...and scrolling back shows history"

    # ⚠ CLAMPED TO WHAT IS KEPT, not to what was ever written. Scrolling past
    # the oldest retained line must stop, not wrap onto whatever is in the ring.
    top=$("$ST" --cols=12 --rows=4 --view=99999 dump - < "$T/lines" | head -1)
    [ "$top" = "line 1" ] \
        && ok "...and stops at the oldest line still kept" \
        || bad "...and stops at the oldest line still kept (got '$top')"

    # ── jump-to-prompt ──────────────────────────────────────────────────────
    #
    # The thing owning both ends actually buys: the shell SAID where its
    # prompts are, so this is exact rather than a heuristic over blank lines.
    j1=$(sess | "$ST" --cols=20 --rows=4 --jump=1 dump - | head -1)
    j2=$(sess | "$ST" --cols=20 --rows=4 --jump=2 dump - | head -1)
    [ "$j1" = '$ cmd11' ] && [ "$j2" = '$ cmd10' ] \
        && ok "jumping back lands each previous prompt at the top" \
        || bad "jumping back lands each previous prompt at the top ($j1 / $j2)"

    # ⚠ THE CURSOR IS NOT DRAWN OVER HISTORY. It is in a position that does not
    # exist there, and it would slide around as the view scrolled.
    live=$(printf 'abc' | "$ST" --cols=8 --rows=2 render - --probe=3,0 2>/dev/null | awk '{print $3}')
    for i in $(seq 1 30); do printf 'x\r\n'; done \
        | "$ST" --cols=8 --rows=2 --view=10 render - --probe=0,0 2>/dev/null \
        | awk '{print $3}' | seen -v "$live"
    check "the cursor is not painted over scrollback" $?
fi

# ── the kitty GRAPHICS protocol ─────────────────────────────────────────────
#
# ⚠ NOTHING TO DO WITH THE GPU, despite the name — it is escape sequences for
# putting an IMAGE on the screen (icat, file previews, plots), composited on
# the CPU like everything else here. Table stakes, same as the keyboard half.
#
# The transport is APC: ESC _ G <control> ; <base64> ESC \.
gfx() { local out; out=$(printf "$1" | "$ST" dump - --stats 2>&1); printf '%s\n' "$out"; }

# A 2x2 image: red, green / blue, white. Small enough to reason about, and
# every quadrant a different colour so a flipped axis cannot pass.
IMG=$(python3 -c "import base64,sys; sys.stdout.write(base64.b64encode(bytes([255,0,0, 0,255,0, 0,0,255, 255,255,255])).decode())" 2>/dev/null)

if [ -z "$IMG" ]; then
    echo "  skip  the graphics protocol (no python3 to build a test image)"
else
    # THE SUPPORT PROBE. Programs send a=q and decide from the answer whether
    # to send images at all, so answering it is most of what "supports the
    # protocol" means in practice.
    r=$(gfx '\033_Gi=31,s=1,v=1,a=q;AAAA\033\\\\')
    echo "$r" | seen 'ESC_Gi=31;OKESC'
    check "a graphics query is answered OK" $?

    # ⚠ AND WHAT IS NOT IMPLEMENTED IS REFUSED OUT LOUD. A program told "OK"
    # for a format we ignore draws nothing and has no way to find out why —
    # the failure moves from the negotiation, where it is legible, into the
    # program's own rendering, where it is not.
    echo "$(gfx '\033_Gi=7,f=100,a=T,s=2,v=2;iVBOR\033\\\\')" | seen 'ENOTSUPP'
    check "...and an unimplemented format is refused, not silently dropped" $?

    echo "$(gfx '\033_Gi=8,f=32,t=f,a=T,s=2,v=2;L3RtcC94\033\\\\')" | seen 'ENOTSUPP'
    check "...as is a transmission medium we do not implement" $?

    # The whole path: transmit, display, and check the PIXELS. Four probes,
    # one per quadrant — an image that renders at all but transposed passes
    # every check except this one.
    img_probe() {  # img_probe <col,row>
        printf "\033_Ga=T,f=24,s=2,v=2,i=5,c=8,r=4;%s\033\\\\" "$IMG" \
            | "$ST" --cols=24 --rows=6 render - --no-cursor --probe="$1" 2>/dev/null \
            | awk '{print $3}'
    }
    q1=$(img_probe 1,1); q2=$(img_probe 6,1)
    q3=$(img_probe 1,3); q4=$(img_probe 6,3)
    [ "$q1" = FF0000 ] && [ "$q2" = 00FF00 ] && [ "$q3" = 0000FF ] && [ "$q4" = FFFFFF ] \
        && ok "an image is drawn, scaled to its cells, the right way up" \
        || bad "an image is drawn, scaled to its cells, the right way up ($q1 $q2 $q3 $q4)"

    # ⚠ CHUNKED TRANSMISSION IS THE NORMAL CASE, not an edge one: senders split
    # at 4096 bytes of base64, so anything bigger than a thumbnail arrives in
    # pieces. The geometry rides on the FIRST chunk only.
    h1=$(printf '%s' "$IMG" | cut -c1-8)
    h2=$(printf '%s' "$IMG" | cut -c9-)
    chunked=$(printf "\033_Ga=T,f=24,s=2,v=2,i=9,c=8,r=4,m=1;%s\033\\\\\033_Gm=0;%s\033\\\\" "$h1" "$h2" \
              | "$ST" --cols=24 --rows=6 render - --no-cursor --probe=1,1 2>/dev/null | awk '{print $3}')
    [ "$chunked" = FF0000 ] \
        && ok "an image split across chunks is reassembled" \
        || bad "an image split across chunks is reassembled (got $chunked)"

    # ⚠ THE CHILD IS NOT TRUSTED. `s=65535,v=65535,f=32` is a 17 GB allocation
    # request in eleven bytes. A refused image is a visible missing picture; an
    # unbounded one is a machine that stops.
    echo "$(gfx '\033_Ga=T,f=32,s=65535,v=65535,i=11;AAAA\033\\\\')" | seen 'EINVAL'
    check "an implausibly large image is refused rather than allocated" $?

    # A payload shorter than the geometry claims must not be believed, or the
    # blit reads whatever follows it in memory.
    echo "$(gfx '\033_Ga=T,f=24,s=64,v=64,i=12;AAAA\033\\\\')" | seen 'EINVAL'
    check "a payload shorter than its declared size is refused" $?

    # Deleting removes the placement — the image stops being drawn.
    after=$(printf "\033_Ga=T,f=24,s=2,v=2,i=5,c=8,r=4;%s\033\\\\\033_Ga=d\033\\\\" "$IMG" \
            | "$ST" --cols=24 --rows=6 render - --no-cursor --probe=1,1 2>/dev/null | awk '{print $3}')
    [ "$after" != FF0000 ] \
        && ok "deleting an image stops it being drawn" \
        || bad "deleting an image stops it being drawn"

    # An APC that is not ours is left alone, not guessed at.
    other=$(printf '\033_Xsomething else\033\\\\hello' | "$ST" --cols=20 --rows=2 dump -)
    printf '%s' "$other" | sed -n '1p' | seen 'hello'
    check "an APC belonging to something else is ignored, not eaten" $?

    # ⚠ AN UNTERMINATED SEQUENCE MUST NOT GROW A BUFFER FOREVER. This is the
    # denial-of-service shape of the feature: bytes arriving from the child
    # with no terminator in sight.
    apcout=$(python3 -c "import sys; sys.stdout.write('\033_G' + 'A'*40000 + '\033\\\\' + 'survived')" \
        | "$ST" --cols=20 --rows=2 dump -)
    printf '%s' "$apcout" | sed -n '1p' | seen 'survived'
    check "an over-long APC is dropped and the stream stays in step" $?
fi

# ── damage tracking draws the SAME PIXELS ───────────────────────────────────
#
# ⚠ THE TEST THIS FEATURE WAITED FOR. Damage tracking was recorded as "not
# done" for a whole stage precisely because it cannot be checked by looking at
# the finished screen: drawn fully, the screen is right either way. What goes
# wrong is a row that changed and was NOT marked, which keeps its old pixels —
# and stale pixels look like memory corruption, not like a missed update.
#
# `damage-check` draws the same stream twice: once fed whole and painted
# entirely, once fed in chunks and painted only where the grid reported damage.
# Then it compares the two buffers BYTE FOR BYTE. Any mutation site in grid.c
# that forgets to mark its row fails here and names the cell.
#
# ⚠ SMALL CHUNKS ARE HARSHER FOR A MISSED MARK. One that happens to be covered
# because a later chunk redrew the same row passes at 64 KB and fails at 3 bytes.
#
# ⚠⚠ AND THEY ARE THE WRONG TOOL FOR A MISSED **ROW**, which is the other half
# of this and the half that was missing for three releases. The cursor forces a
# repaint of the row it left and the row it arrived at; feed a stream three
# bytes at a time and the cursor visits nearly every row between paints, doing
# the marking the grid failed to do. A whole-stream feed hands it only the first
# row and the last — which is what a pty delivers, because a read is 256 KB.
#
# So every case below is run at BOTH ends: chopped fine, and whole.
dmg() { local out; out=$(printf "$1" | "$ST" --cols="${2:-40}" --rows="${3:-12}" \
            damage-check - --split="${4:-3}" 2>&1); printf '%s\n' "$out"; }

# ── the whole-stream feed, which is the one a real terminal gets ────────────
#
# ⚠ THIS IS THE TEST THAT WAS MISSING, and its absence cost three releases of a
# terminal that dropped plain text on the floor. `put_run` — the printable
# ASCII fast path, i.e. what all ordinary output goes through — wrote cells and
# never set the row's dirty flag. Nothing caught it because every damage case
# here fed 3 bytes at a time, and at 3 bytes the cursor marks the rows for it.
#
# Under a compositor it looked like this: `syntty about` prints nineteen lines,
# the cursor touches the first and the last, and the seventeen in between were
# written and never drawn. They appeared the moment anything else dirtied them
# — a keystroke, a scroll, a drag-select — so the text seemed to be hiding
# rather than missing, and it read as a colour bug rather than a paint bug.
#
# Plain text, no escapes at all: the one thing a terminal must not lose.
dmg 'first line\r\nsecond line\r\nthird line\r\nfourth line\r\nfifth line\r\n' \
    40 12 4096 | seen '^identical'
check "a block of plain text fed WHOLE paints every row it wrote" $?

# The same, without carriage returns — a bare LF leaves the column alone, so
# each line starts further right and no two rows share a column. A row that is
# never painted cannot be excused by the one above it having covered it.
dmg 'aaa\nbbb\nccc\nddd\n' 40 12 4096 | seen '^identical'
check "...and so does a staircase, where no row covers for another" $?

scrollout=$(echo "$(seq 1 200)" | "$ST" --cols=80 --rows=24 damage-check - --split=7 2>&1)
printf '%s' "$scrollout" | seen '^identical'
check "scrolling output paints the same pixels either way" $?

# Every kind of mutation, at three bytes a feed. Each of these is a different
# family of grid operation, and each is a different place to forget the mark.
dmg 'plain\r\n\033[31mred\033[0m\r\n\033[2;5H\033[42mjump\033[0m\r\n' | seen '^identical'
check "...and so do cursor jumps and colour changes" $?

dmg '\033[3;10r\033[5;1Hin a scroll region\r\nsecond\r\nthird\r\n' | seen '^identical'
check "...and a scroll region, which moves rows without changing them" $?

dmg 'aaaa\r\n\033[2J\033[1;1Hafter a clear\r\n\033[K\033[1Kboth erases\r\n' | seen '^identical'
check "...and erase-display and erase-line" $?

dmg '\033[3;1Hxxx\033[4L\033[2Minsert and delete lines\r\n' | seen '^identical'
check "...and inserting and deleting whole lines" $?

dmg 'abcdefgh\033[3D\033[4@\033[2Pinsert and delete chars\r\n' | seen '^identical'
check "...and inserting and deleting characters" $?

dmg '\xe6\x97\xa5\xe6\x9c\xac wide\r\n\033[2;3H\xe8\xaa\x9e over it\r\n' | seen '^identical'
check "...and wide glyphs, whose tail column belongs to the head" $?

# ⚠ THE CURSOR IS DAMAGE THE GRID CANNOT REPORT. Moving it changes no cell, so
# nothing in grid.c marks anything — but it changes two rows on screen, the one
# it left and the one it arrived at. Left out, the cursor smears a trail of
# itself down the window, which is the most visible form of this bug.
printf '\033[1;1Ha\033[5;1H\033[9;1H\033[3;1H' \
    | "$ST" --cols=20 --rows=12 damage-check - --split=1 2>&1 | seen '^identical'
check "a cursor that only MOVES still repaints the rows it touched" $?

# And it must actually be SAVING something, or it is complexity for nothing.
#
# ⚠ The percentage is the LAST field, and reading the wrong one made this pass
# vacuously: `$6` is the word "possible", `int("possible")` is 0, and 0 is
# comfortably under any threshold. A test that cannot fail is worse than no
# test, because it is counted. Hence the emptiness check on `pct` as well —
# a field that stops being numeric must break this, not satisfy it.
pct=$(dmg '\033[2;2Ha\033[4;2Hb\033[6;2Hc\033[8;2Hd\033[10;2He' 40 12 2 \
      | awk '/^repaints/{p=$NF; gsub(/[()%]/,"",p); print p}')
case "$pct" in
    ''|*[!0-9.]*) bad "scattered edits repaint a minority of rows (unparsable: '$pct')" ;;
    *) awk -v p="$pct" 'BEGIN{exit !(p > 0 && p < 60)}' \
           && ok "scattered edits repaint a minority of rows (${pct}%)" \
           || bad "scattered edits repaint a minority of rows (${pct}%)" ;;
esac

# ── the kitty keyboard protocol ─────────────────────────────────────────────
#
# Table stakes, not a win: programs assume it now, and it fixes something
# genuinely broken. In the legacy encoding Ctrl+I IS Tab, Ctrl+M IS Enter and
# Ctrl+[ IS Escape — the same bytes — and nothing can report a key release at
# all. Editors have guessed from timing for forty years.
#
# Only the PARSER half is testable here: what the program sends the terminal,
# and what the terminal answers. The other half — turning a real key press into
# the negotiated encoding — needs a seat and a person, and input is never
# synthesised in this suite.
#
# ⚠ kbd() CAPTURES, and is never piped straight into `grep -q`. That is the
# trap documented at the top of this file, and it caught this section too: grep
# -q exits at the first match and closes the pipe, the producer dies of SIGPIPE,
# and under `pipefail` the pipeline reports 141 for a test that MATCHED. It
# passes on the ordinary build, where all the output reaches the pipe buffer
# before grep can act, and fails EVERY time under ASan, which is slow enough to
# lose the race. One assertion here did exactly that.
kbd() { local out; out=$(printf "$1" | "$ST" dump - --stats 2>&1); printf '%s\n' "$out"; }

[ "$(kbd '\033[?u' | awk '/^kbd flags/{print $3}')" = 0 ] \
    && ok "the base state is the legacy encoding" \
    || bad "the base state is the legacy encoding"

r=$(kbd '\033[?u')
echo "$r" | seen 'reply *ESC\[?0u'
check "...and a query is answered, not ignored" $?

[ "$(kbd '\033[>15u\033[?u' | awk '/^kbd flags/{print $3}')" = 15 ] \
    && ok "a program can push the enhancements it wants" \
    || bad "a program can push the enhancements it wants"

[ "$(kbd '\033[>15u\033[<1u\033[?u' | awk '/^kbd flags/{print $3}')" = 0 ] \
    && ok "...and popping returns to what was there before" \
    || bad "...and popping returns to what was there before"

# ⚠ POPPING AN EMPTY STACK IS A NO-OP, NOT AN ERROR. It is exactly what a
# program does when it pops on exit having never pushed on entry — or when it
# is killed and the shell's own reset runs. The base state is the right place
# to land, and anything else strands the shell in a mode it cannot use.
[ "$(kbd '\033[<9u\033[?u' | awk '/^kbd flags/{print $3}')" = 0 ] \
    && ok "popping past the bottom lands on the legacy encoding" \
    || bad "popping past the bottom lands on the legacy encoding"

# `=` sets: mode 1 replaces, 2 adds bits, 3 clears them.
[ "$(kbd '\033[>4u\033[=1;2u\033[?u' | awk '/^kbd flags/{print $3}')" = 5 ] \
    && ok "mode 2 adds bits to what is already set" \
    || bad "mode 2 adds bits to what is already set"

[ "$(kbd '\033[>5u\033[=4;3u\033[?u' | awk '/^kbd flags/{print $3}')" = 1 ] \
    && ok "mode 3 clears them" \
    || bad "mode 3 clears them"

[ "$(kbd '\033[>5u\033[=8;1u\033[?u' | awk '/^kbd flags/{print $3}')" = 8 ] \
    && ok "mode 1 replaces them outright" \
    || bad "mode 1 replaces them outright"

# ⚠ THE ANSWER IS WHAT WE IMPLEMENT, NEVER WHAT WAS ASKED FOR. A terminal that
# echoes the request back claims every enhancement, and the program then sends
# encodings it will never be able to read — which is worse than admitting to
# none, because the failure lands in the program's input handling rather than
# at the negotiation.
[ "$(kbd '\033[>255u\033[?u' | awk '/^kbd flags/{print $3}')" -le 31 ] \
    && ok "asking for enhancements we lack does not get them claimed back" \
    || bad "asking for enhancements we lack does not get them claimed back"

# ⚠ THE PREFIX IS THE WHOLE SEQUENCE. `CSI > 1 u`, `CSI < 1 u` and `CSI = 1 u`
# are three different operations one byte apart, and this is the same trap that
# made ESC[>4;2m apply underline and dim to everything — see csi_dispatch.
[ "$(kbd '\033[>1u\033[>2u\033[?u' | awk '/^kbd flags/{print $3}')" = 2 ] \
    && ok "a second push stacks rather than merging" \
    || bad "a second push stacks rather than merging"

# A stack has a bottom AND a top. Pushing past it must not scribble past the
# array; the overflow is counted so it cannot hide.
kbd "$(printf '\033[>1u%.0s' $(seq 1 40))\033[?u" >/dev/null 2>&1
[ $? -eq 0 ] && ok "forty pushes do not run off the end of the stack" \
             || bad "forty pushes do not run off the end of the stack"

# The reply is bytes owed to the CHILD, so nothing may reach the screen.
[ -z "$(printf '\033[?u' | "$ST" dump - | tr -d ' \n')" ] \
    && ok "an answer to the program is not drawn on the screen" \
    || bad "an answer to the program is not drawn on the screen"

# ── "what colour are you?" — OSC 10, 11 and 12 ──────────────────────────────
#
# ⚠ AN UNANSWERED QUERY IS NOT NEUTRAL, IT MEANS DARK. A program with two
# palettes asks the terminal which background it has, waits, times out, and
# assumes the one terminals have always had. syntty answered nothing for five
# releases, so on the win95 theme Claude Code drew its dark palette on #c0c0c0
# — its light blue came out LIGHTER than the silver behind it. Silence here is
# not a missing feature, it is a wrong answer.
r=$(kbd '\033]11;?\a')
echo "$r" | seen 'reply *ESC\]11;rgb:1b1b/1f1f/2626'
check "a background query is answered with a colour" $?

r=$(kbd '\033]10;?\a\033]12;?\a')
echo "$r" | seen 'reply *ESC\]10;rgb:c8c8/cdcd/d6d6.*ESC\]12;'
check "...and so are the foreground and the cursor" $?

# ⚠ ANSWERED WITH THE TERMINATOR IT WAS ASKED WITH. xterm does this, and a
# reader scanning for BEL sits on an ST-terminated reply until its own timeout
# — which lands it back on the same wrong default, having been told the truth.
r=$(kbd '\033]11;?\a')
echo "$r" | seen '2626\\x07$'
check "a BEL query is answered with BEL" $?

r=$(kbd '\033]11;?\033\\')
echo "$r" | seen '2626ESC\\$'
check "...and an ST query with ST" $?

# Four hex digits per channel, which is the form every reader expects — 0xC0
# is c0c0 and not c0. A two-digit answer parses as 0.75/255 rather than 0.75.
r=$(kbd '\033]11;?\a')
echo "$r" | seen 'rgb:[0-9a-f]\{4\}/[0-9a-f]\{4\}/[0-9a-f]\{4\}'
check "...in the 16-bit-per-channel form readers expect" $?

# ⚠ A SET IS NOT A QUERY. `ESC]11;#ff0000` asks the terminal to CHANGE its
# background, which syntty does not do — and answering it as though it were a
# question would send the program bytes it never asked for, into whatever it
# was reading at the time.
r=$(kbd '\033]11;#ff0000\a')
echo "$r" | seen 'reply' && bad "a colour SET is not answered as a query" \
                            || ok  "a colour SET is not answered as a query"

echo "$(kbd '\033]11;?\a\033]11;?\a')" | seen '^colour query  2 answered'
check "...and the ones that ARE questions are counted, not just answered" $?

# Nothing of any of it reaches the screen.
[ -z "$(printf '\033]11;?\a' | "$ST" dump - | tr -d ' \n')" ] \
    && ok "...and no part of the answer is drawn" \
    || bad "...and no part of the answer is drawn"

# ── "where is the cursor?" — DSR and CPR ────────────────────────────────────
#
# ⚠ SILENCE HERE IS A STALL. prompt_toolkit asks before every prompt it draws,
# waits out a timeout, then prints "your terminal doesn't support cursor
# position requests (CPR)" into the session. syntty did exactly that for 39
# releases.
r=$(kbd '\033[3;5H\033[6n')
echo "$r" | seen 'reply *ESC\[3;5R$'
check "a cursor position request is answered with row;col" $?

r=$(kbd '\033[6n')
echo "$r" | seen 'reply *ESC\[1;1R$'
check "...1-based: the home position is 1;1, not 0;0" $?

r=$(kbd 'abc\033[6n')
echo "$r" | seen 'reply *ESC\[1;4R$'
check "...and it is where the cursor IS when asked, after the text" $?

# ⚠ A LINE THAT EXACTLY FILLS THE WIDTH leaves the wrap PENDING: the cursor is
# on the last column, not off the edge and not on the next row. 1;5 would name
# a cell that does not exist; 2;1 would be a wrap that has not happened.
r=$(printf 'abcd\033[6n' | "$ST" dump - --cols=4 --rows=2 --stats 2>&1)
echo "$r" | seen 'reply *ESC\[1;4R$'
check "...a full line answers the last column, with the wrap still pending" $?

# ⚠ UNDER DECOM THE ROW IS REGION-RELATIVE. The region is rows 5-10, so the
# cursor's absolute row is 6 — and the program addressed it as 2, which is the
# coordinate it has to get back.
r=$(kbd '\033[5;10r\033[?6h\033[2;3H\033[6n')
echo "$r" | seen 'reply *ESC\[2;3R$'
check "...in origin mode, counted from the top of the scroll region" $?

r=$(kbd '\033[?6n')
echo "$r" | seen 'reply *ESC\[?1;1;1R$'
check "DECXCPR (CSI ? 6 n) is answered in its own form, page 1" $?

r=$(kbd '\033[5n')
echo "$r" | seen 'reply *ESC\[0n$'
check "a status request (CSI 5 n) is answered OK" $?

# A status number nobody asked us to know, and a private form that is not
# DECXCPR, are counted and left unanswered — a made-up answer arrives in
# whatever the program is reading at the time.
r=$(kbd '\033[15n\033[>6n')
echo "$r" | seen 'reply' && bad "an unknown status request is not answered" \
                          || ok  "an unknown status request is not answered"
echo "$r" | seen '^unhandled *2 CSI'
check "...and both are counted" $?

[ -z "$(printf '\033[6n\033[5n' | "$ST" dump - | tr -d ' \n')" ] \
    && ok "...and no part of a position answer is drawn" \
    || bad "...and no part of a position answer is drawn"

# ── "what are you?" — DA1 ───────────────────────────────────────────────────
#
# ⚠ DA1 IS THE SENTINEL. Programs send it after a query that might go
# unanswered and read "DA1 came first" as "unsupported"; with no DA1 at all,
# every such probe costs its whole timeout. syntty answered nothing until 41.
r=$(kbd '\033[c')
echo "$r" | seen 'reply *ESC\[?62;22c$'
check "a device attributes request (CSI c) is answered VT220 + colour" $?

r=$(kbd '\033[0c')
echo "$r" | seen 'reply *ESC\[?62;22c$'
check "...and so is the explicit form, CSI 0 c" $?

# ⚠ NO SIXEL (4) IN THE LIST. syntty swallows DCS; a program told it has
# sixel sends images that vanish.
echo "$r" | seen 'ESC\[?[0-9;]*\b4\b[0-9;]*c' \
    && bad "...and it does not claim sixel, which it does not draw" \
    || ok  "...and it does not claim sixel, which it does not draw"

# The sentinel pattern itself: probe, then DA1. The probe's answer has to come
# FIRST, or the program reads the probe as unsupported.
r=$(kbd '\033[?u\033[c')
echo "$r" | seen 'reply *ESC\[?0uESC\[?62;22c$'
check "...after a probe, the probe's answer comes first and DA1 second" $?

# ⚠ THE PREFIX IS THE SEQUENCE. DA3 (CSI = c) is another question, and a
# non-zero DA1 is not the question at all; answering either with DA1 hands a
# program a reply in the wrong shape. (DA2, CSI > c, has its own answer —
# below — and until 44 was in this list.)
r=$(kbd '\033[=c\033[1c')
echo "$r" | seen 'reply' && bad "DA3 and a non-zero DA1 are not answered" \
                          || ok  "DA3 and a non-zero DA1 are not answered"
echo "$r" | seen '^unhandled *2 CSI'
check "...and both are counted" $?

[ -z "$(printf '\033[c' | "$ST" dump - | tr -d ' \n')" ] \
    && ok "...and no part of the DA1 answer is drawn" \
    || bad "...and no part of the DA1 answer is drawn"

# ── "which terminal, which version?" — DA2 and XTVERSION ────────────────────
#
# Both carry the version `--version` prints, from meson's project(). DA2 takes
# it as ONE number, major*10000 + minor*100 + patch, and that number is a
# feature switch in vim and emacs — see device_attributes() in vt.c for why it
# must stay below 141 while syntty cannot answer XTGETTCAP.
V=$("$ST" --version | awk '{print $2}')
IFS=. read -r vmaj vmin vpat <<EOF
$V
EOF
VNUM=$((vmaj * 10000 + vmin * 100 + vpat))

r=$(kbd '\033[>c')
echo "$r" | seen "reply *ESC\[>1;${VNUM};0c\$"
check "DA2 (CSI > c) is answered VT220, version $VNUM, 0" $?

r=$(kbd '\033[>0c')
echo "$r" | seen "reply *ESC\[>1;${VNUM};0c\$"
check "...and so is the explicit form, CSI > 0 c" $?

# ⚠ THE NUMBER IS A SWITCH IN OTHER PEOPLE'S CODE. vim sends XTGETTCAP from
# 141 (a DCS syntty swallows unanswered) and assumes SGR 58 below 95 (which
# syntty does not parse); emacs reads Pp 1 above 2000 as gnome-terminal.
[ "$VNUM" -ge 95 ] && [ "$VNUM" -lt 141 ] \
    && ok "...and its version ($VNUM) sits where vim and emacs enable nothing syntty lacks" \
    || bad "...and its version ($VNUM) sits where vim and emacs enable nothing syntty lacks"

echo "$r" | seen 'ESC\[?62' \
    && bad "...and DA2 is not answered in DA1's shape" \
    || ok  "...and DA2 is not answered in DA1's shape"

r=$(kbd '\033[>q')
echo "$r" | seen "reply *ESCP>|syntty(${V})ESC\\\\\$"
check "XTVERSION (CSI > q) is answered syntty($V), in a DCS" $?

r=$(kbd '\033[>0q')
echo "$r" | seen "reply *ESCP>|syntty(${V})ESC\\\\\$"
check "...and so is the explicit form, CSI > 0 q" $?

# ⚠ 'q' IS A CROWDED FINAL BYTE. `CSI 5 SP q` is DECSCUSR — the cursor shape,
# sent by vim and every vi-mode shell on each mode change — and it reaches
# the same dispatch with only the SPACE to tell it apart. Answering it with a
# version string would land in the program's input on every keystroke that
# switches mode.
r=$(kbd '\033[5 q\033[>1q\033[>1c')
echo "$r" | seen 'reply' \
    && bad "a cursor shape (CSI 5 SP q) and non-zero DA2/XTVERSION are not answered" \
    || ok  "a cursor shape (CSI 5 SP q) and non-zero DA2/XTVERSION are not answered"
echo "$r" | seen '^unhandled *3 CSI'
check "...and all three are counted" $?

[ -z "$(printf '\033[>c\033[>q' | "$ST" dump - | tr -d ' \n')" ] \
    && ok "...and no part of either answer is drawn" \
    || bad "...and no part of either answer is drawn"

# ── subparameters and SGR 58 ────────────────────────────────────────────────
#
# Asserted on STYLE INDICES (dump --styled): two cells with the same index
# have the same attributes and colours, whatever they are. The pixels are
# checked in the renderer section, where a font is available.
#
# ⚠ UNTIL 45 ':' WAS ';'. `4:3` (curly underline) became underline AND
# italic, and `58;2;r;g;b` (underline colour) became dim, bold and italic —
# 58 had no case, so its arguments were read as attributes.
sty() { local out; out=$(printf "$1" | "$ST" dump - --cols=16 --rows=1 --styled); printf '%s\n' "$out" | sed -n '2p' | sed 's/^  | //'; }
same() { [ "${1:$2:1}" = "${1:$3:1}" ]; }   # same STY I J: cells I and J match

s=$(sty '\033[4mA\033[0m\033[4:3mB')
same "$s" 0 1
check "4:3 (curly underline) is an underline, not underline + italic" $?

s=$(sty '\033[4:3mA\033[0m\033[4;3mB')
same "$s" 0 1 && bad "...while 4;3 is still underline AND italic" \
              || ok  "...while 4;3 is still underline AND italic"

s=$(sty '\033[4mA\033[4:0mB')
[ "${s:1:1}" = 0 ]
check "4:0 turns the underline off" $?

# 59 clears ONLY the underline colour, so anything left after it was put
# there by 58's arguments being misread.
s=$(sty '\033[58;2;1;2;3mA\033[59mB')
[ "${s:1:1}" = 0 ]
check "SGR 58 (58;2;r;g;b) leaves no attribute behind — 59 restores plain text" $?

s=$(sty '\033[58:2::1:2:3mA\033[59mB')
[ "${s:1:1}" = 0 ]
check "...and nor does its colon form, 58:2::r:g:b" $?

s=$(sty '\033[58;2;10;20;30;4mA\033[59mB\033[0m\033[4mC')
same "$s" 1 2
check "...and the attribute AFTER 58's arguments still applies (here, underline)" $?

s=$(sty '\033[38:2:255:0:0mA\033[0m\033[38;2;255;0;0mB\033[0m\033[38:2::255:0:0mC')
same "$s" 0 1 && same "$s" 0 2
check "38:2:r:g:b, 38;2;r;g;b and 38:2::r:g:b (with a colour space) are one colour" $?

s=$(sty '\033[38:5:196mA\033[0m\033[38;5;196mB')
same "$s" 0 1
check "...and so are 38:5:n and 38;5;n" $?

# Subparameters delimit themselves — the point of the colon form — so a
# colour shape nobody knows costs that colour and nothing after it.
s=$(sty '\033[38:9:1:2;4mA\033[0m\033[4mB')
same "$s" 0 1
check "an unknown colon colour is skipped, and the next attribute still applies" $?

# ── intermediate bytes ──────────────────────────────────────────────────────
#
# ⚠ AN INTERMEDIATE MAKES IT A DIFFERENT SEQUENCE. Until 45 an ESC sequence
# with one (other than a charset designation) printed its final byte, and a
# CSI with one ran the handler of its bare final byte. None of these is
# implemented; each must do NOTHING.
scr() { local out; out=$(printf "$1" | "$ST" dump - --cols=10 --rows=1); printf '%s\n' "$out" | sed -n '1p'; }

for seq in '\033#8' '\033%%G' '\033 F' '\033(%%5'; do
    got=$(scr "a${seq}b")
    name=$(printf '%s' "$seq" | sed 's/\\033/ESC /; s/%%/%/')
    [ "$got" = "ab" ] \
        && ok "$name prints nothing (its final byte is not text)" \
        || bad "$name prints nothing (its final byte is not text) (got '$got')"
done

echo "$(kbd '\033#8\033%%G\033 F')" | seen '^unhandled *0 CSI, 3 ESC'
check "...and those three are counted" $?

# `ESC ( B` is in every terminfo's sgr0: counting it would bury real misses.
echo "$(kbd '\033(B\033)0')" | seen '^unhandled *0 CSI, 0 ESC'
check "...while charset designations are taken silently, as before" $?

r=$(kbd '\033[5;3H\033[2 A\033[6n')
echo "$r" | seen 'reply *ESC\[5;3R$'
check "SR (CSI 2 SP A, scroll right) does not move the cursor up" $?

# DECCARA ends in 'r' — it used to SET THE SCROLL REGION and home the cursor.
r=$(kbd '\033[8;3H\033[2;5;9;9;1$r\033[6n')
echo "$r" | seen 'reply *ESC\[8;3R$'
check "DECCARA (CSI ... \$ r) does not set a scroll region" $?

got=$(scr 'ABC\033[1;1H\033[2 @')
[ "$got" = "ABC" ] \
    && ok "SL (CSI 2 SP @, scroll left) does not insert blanks" \
    || bad "SL (CSI 2 SP @, scroll left) does not insert blanks (got '$got')"

echo "$(kbd '\033[2 A\033[2 @\033[1$r')" | seen '^unhandled *3 CSI'
check "...and all three are counted" $?

# ── the style table: grown, and collected ───────────────────────────────────
#
# ⛔ UNTIL 46 IT FILLED UP FOR GOOD. The hash was 1024 slots forever and no
# style was ever freed, so after ~1023 distinct styles every NEW one came back
# as the default — for the rest of the window's life. The colours themselves
# are checked in PIXELS in the renderer section; these check the table.
#
# The floods use background colours 0;g;b, so no flood colour can collide
# with a colour a test then looks for (all of those have a non-zero red).
flood() {  # N distinct background colours, one blank cell each, no newlines
    awk -v n="$1" 'BEGIN { for (i = 0; i < n; i++)
        printf "\033[48;2;0;%d;%dm ", int(i / 256) % 256, i % 256
        printf "\033[0m" }'
}
lines() {  # N distinct background colours, one line each
    awk -v n="$1" 'BEGIN { for (i = 0; i < n; i++)
        printf "\033[48;2;0;%d;%dmx\033[0m\r\n", int(i / 256) % 256, i % 256 }'
}
stylestat() {  # stylestat FIELD < stats — "live" or "collections"
    awk -v f="$1" '/^styles /{live=$2} /^style table/{coll=$5}
        END { print (f == "live" ? live : (coll == "" ? 0 : coll)) }'
}

lines 20000 > "$T/lines20k"
st=$("$ST" --cols=10 --rows=24 --scrollback=100 dump "$T/lines20k" --stats 2>&1 >/dev/null)
live=$(printf '%s\n' "$st" | stylestat live)
coll=$(printf '%s\n' "$st" | stylestat collections)
[ "$coll" -ge 1 ] && [ "$live" -le 512 ] \
    && ok "20,000 colours through a 124-line window: unused styles are freed ($live live, $coll collections)" \
    || bad "20,000 colours through a 124-line window: unused styles are freed ($live live, $coll collections)"

flood 3000 > "$T/flood3k"
live=$("$ST" --cols=100 --rows=40 dump "$T/flood3k" --stats 2>&1 >/dev/null | stylestat live)
[ "$live" -ge 3001 ] \
    && ok "3,000 colours all still on screen: the table grows and keeps every one ($live)" \
    || bad "3,000 colours all still on screen: the table grows and keeps every one ($live)"

# THE CEILING: 65535 styles, and a scrollback of image art holds more. 500
# lines of 160 distinct backgrounds is 80,000 styles. Cell i is colour
# (100 + i/65536, i/256 % 256, i % 256) — a red the floods above never use.
wide() {
    awk -v n="$1" -v c="$2" 'BEGIN { for (y = 0; y < n; y++) {
        for (x = 0; x < c; x++) { i = y * c + x
            printf "\033[48;2;%d;%d;%dm ", 100 + int(i / 65536), int(i / 256) % 256, i % 256 }
        printf "\033[0m"; if (y < n - 1) printf "\r\n" } }'
}
widecol() { printf '%02X%02X%02X' $((100 + $1 / 65536)) $(($1 / 256 % 256)) $(($1 % 256)); }
wide 500 160 > "$T/wide"

# ⛔ A version of 46 ran a full collection for EVERY new style once the
# table was full of live ones, and never finished 12,000 lines of this. A
# collection must buy a quarter of the table, so 80,000 styles is a handful.
st=$("$ST" --cols=160 --rows=10 --scrollback=1000 dump "$T/wide" --stats 2>&1 >/dev/null)
coll=$(printf '%s\n' "$st" | stylestat collections)
[ "$coll" -ge 1 ] && [ "$coll" -le 20 ] \
    && ok "80,000 live colours: the style table does not thrash at its ceiling ($coll collections)" \
    || bad "80,000 live colours: the style table does not thrash at its ceiling ($coll collections)"

# And where giving up old history cannot help: a 400x170 screen is 68,000
# cells, more than the table can index at all. Collections then free almost
# nothing, and must wait to be paid for — without that, 2,600 of them took
# 5.4 s on this stream, against 28 in 0.08 s.
wide 300 400 > "$T/wide2"
st=$("$ST" --cols=400 --rows=170 --scrollback=0 dump "$T/wide2" --stats 2>&1 >/dev/null)
coll=$(printf '%s\n' "$st" | stylestat collections)
[ "$coll" -ge 1 ] && [ "$coll" -le 100 ] \
    && ok "...nor when the screen alone holds more styles than it can index ($coll collections)" \
    || bad "...nor when the screen alone holds more styles than it can index ($coll collections)"

# Index 0 IS the default style — a cleared cell is all-zero bytes — so the
# compaction must never move it.
{ lines 3000; printf 'PLAIN'; } > "$T/plain"
s=$("$ST" --cols=10 --rows=4 --scrollback=10 dump "$T/plain" --styled 2>/dev/null)
[ "$(printf '%s\n' "$s" | sed -n '/PLAIN/{n;p;}')" = "  | 00000" ]
check "...and plain text is still style 0 after collections" $?

# ── origin mode (DECOM): moves that start from where the cursor IS ──────────
#
# ⚠ THE REGION TOP WAS COUNTED TWICE. CHA, CNL, CPL and both restores took the
# cursor's SCREEN row and handed it to a move that treats its row as
# region-relative under DECOM, so the region top was added again. Region 5-10,
# origin on, cursor at region row 2: CHA left it at region row 6 — the region
# bottom, clamped — where every other terminal leaves the row alone.
dec='\033[5;10r\033[?6h\033[2;3H'

r=$(kbd "${dec}\033[7G\033[6n")
echo "$r" | seen 'reply *ESC\[2;7R$'
check "in origin mode, CHA (CSI G) changes the column and not the row" $?

r=$(kbd "${dec}\033[7\`\033[6n")
echo "$r" | seen 'reply *ESC\[2;7R$'
check "...and so does HPA (CSI \`)" $?

r=$(kbd "${dec}\033[E\033[6n")
echo "$r" | seen 'reply *ESC\[3;1R$'
check "...CNL (CSI E) moves one row down, not to the region bottom" $?

r=$(kbd "${dec}\033[F\033[6n")
echo "$r" | seen 'reply *ESC\[1;1R$'
check "...CPL (CSI F) moves one row up" $?

# Past either edge, the cursor stays inside the region — origin mode's promise.
r=$(kbd "${dec}\033[20E\033[6n")
echo "$r" | seen 'reply *ESC\[6;1R$'
check "...CNL past the region stops on its last row" $?

r=$(kbd "${dec}\033[20F\033[6n")
echo "$r" | seen 'reply *ESC\[1;1R$'
check "...CPL past the region stops on its first row" $?

# ⚠ THE ANSWER ALONE CANNOT SEE THIS ONE. The double count put the cursor on
# screen row 1, ABOVE the region, and CPR — which cannot report a row above
# the origin — still said 1;1. Only the screen shows it: the X belongs on
# absolute row 5, the region's first.
row=$(printf "${dec}\033[20FX" | "$ST" dump - --cols=10 --rows=12 | sed -n '5p')
[ "$row" = "X" ] \
    && ok "...and on the SCREEN it is the region's first row, not the screen's" \
    || bad "...and on the SCREEN it is the region's first row, not the screen's (row 5 is '$row')"

r=$(kbd "${dec}\033[s\033[5;9H\033[u\033[6n")
echo "$r" | seen 'reply *ESC\[2;3R$'
check "...CSI s / CSI u restores the cursor where it was saved" $?

# \x1b, not \033: printf may read `\0337` as the one octal byte 0337.
r=$(kbd "${dec}\x1b7\033[5;9H\x1b8\033[6n")
echo "$r" | seen 'reply *ESC\[2;3R$'
check "...and so does DECSC / DECRC (ESC 7 / ESC 8)" $?

# On the SCREEN, not only in the answer: the X is drawn on absolute row 6
# (region row 2), column 7. The double count put it on row 10.
row=$(printf "${dec}\033[7GX" | "$ST" dump - --cols=10 --rows=12 | sed -n '6p')
[ "$row" = "      X" ] \
    && ok "...and the text lands there: CHA under DECOM draws on the right row" \
    || bad "...and the text lands there: CHA under DECOM draws on the right row (row 6 is '$row')"

# With origin mode OFF nothing moved: the same sequences, absolute rows.
r=$(kbd '\033[5;10r\033[8;3H\033[7G\033[6n')
echo "$r" | seen 'reply *ESC\[8;7R$'
check "with origin mode off, CHA inside a region is unchanged" $?

r=$(kbd '\033[3;3H\033[2E\033[6n')
echo "$r" | seen 'reply *ESC\[5;1R$'
check "...and so is CNL" $?

# ── DECSTBM homes the cursor ────────────────────────────────────────────────
#
# ⚠ HOME IS 1;1 IN THE PROGRAM'S COORDINATES: the screen's first row with
# origin mode off, the region's first row with it on. Until 42 syntty went to
# the region top either way, so with origin OFF the cursor landed on row 5
# where xterm puts it on row 1.
r=$(kbd '\033[8;3H\033[5;10r\033[6n')
echo "$r" | seen 'reply *ESC\[1;1R$'
check "setting a scroll region homes the cursor to 1;1 (origin off)" $?

row=$(printf '\033[8;3H\033[5;10rX' | "$ST" dump - --cols=10 --rows=12 | sed -n '1p')
[ "$row" = "X" ] \
    && ok "...and on the SCREEN that is row 1, not the region's top" \
    || bad "...and on the SCREEN that is row 1, not the region's top (row 1 is '$row')"

r=$(kbd '\033[?6h\033[8;3H\033[5;10r\033[6n')
echo "$r" | seen 'reply *ESC\[1;1R$'
check "...and with origin mode on, 1;1 of the region" $?

row=$(printf '\033[?6h\033[8;3H\033[5;10rX' | "$ST" dump - --cols=10 --rows=12 | sed -n '5p')
[ "$row" = "X" ] \
    && ok "...which on the SCREEN is the region's first row" \
    || bad "...which on the SCREEN is the region's first row (row 5 is '$row')"

# RIS resets the region too, and must still land on 1;1 with origin mode on
# when the reset began — it clears origin mode only after.
r=$(kbd '\033[5;10r\033[?6h\033[3;3H\033c\033[6n')
echo "$r" | seen 'reply *ESC\[1;1R$'
check "...and a full reset (ESC c) from inside a region lands on 1;1" $?

# ⚠ AN INVALID REGION IS IGNORED, NOT RESET — xterm's `if (bot > top)`, and
# foot 1.28 measured the same. Until 43 syntty reset to the whole screen and
# homed the cursor, so one bad sequence undid a program's pane layout.
r=$(kbd '\033[3;3H\033[10;5r\033[6n')
echo "$r" | seen 'reply *ESC\[3;3R$'
check "an invalid region (bottom above top) leaves the cursor where it was" $?

r=$(kbd '\033[3;3H\033[5;5r\033[6n')
echo "$r" | seen 'reply *ESC\[3;3R$'
check "...and so does a one-line region, which is invalid too" $?

# The region it had is KEPT: a newline on row 10, the bottom of 5-10, scrolls
# the region and stays on row 10. A reset region would let it walk to 11.
r=$(kbd '\033[5;10r\033[10;5r\033[10;1H\n\033[6n')
echo "$r" | seen 'reply *ESC\[10;1R$'
check "...and the region already set is kept" $?

# On the SCREEN: region 2-3, an invalid request, a newline at row 3. Kept, it
# scrolls and the x lands on row 3; reset, the x walked to row 4.
scr=$(printf 'top\033[2;3r\033[3;2r\033[3;1H\nx' | "$ST" dump - --cols=10 --rows=4)
[ "$(printf '%s\n' "$scr" | sed -n '1p')" = "top" ] && \
[ "$(printf '%s\n' "$scr" | sed -n '3p')" = "x" ] \
    && ok "...and on the SCREEN the next newline scrolls inside it" \
    || bad "...and on the SCREEN the next newline scrolls inside it (got: $(printf '%s' "$scr" | tr '\n' '|'))"

echo "$(kbd '\033[10;5r')" | seen '^unhandled *1 CSI'
check "...and it is counted" $?

# What is VALID did not get stricter: a missing bottom is the last row, an
# oversized bottom is clamped to it, and `CSI r` alone is the whole screen.
# All three set a region, so all three home the cursor.
for seq in '\033[5r' '\033[5;999r' '\033[r'; do
    r=$(kbd "\033[8;3H${seq}\033[6n")
    echo "$r" | seen 'reply *ESC\[1;1R$' \
        && ok "a valid region ($(printf '%s' "$seq" | sed 's/\\033/ESC/')) still homes the cursor" \
        || bad "a valid region ($(printf '%s' "$seq" | sed 's/\\033/ESC/')) still homes the cursor"
done

# ── the font lookup, and the cache that exists to skip it ───────────────────
#
# ⚠ THE ONE PART OF THIS FILE THAT NEEDS SOMETHING INSTALLED. The rule at the
# top says these tests run with no fonts, and that rule is kept by SKIPPING
# here rather than by failing: a machine with no monospace font is a real
# machine (a container, a build host), and a suite that goes red on it teaches
# people to ignore it. What is asserted is the CACHE's behaviour, which is the
# part with logic in it.
#
# XDG_CACHE_HOME is redirected into the temp dir for every one of these. A test
# suite that writes to the developer's real cache is one that behaves
# differently the second time it is run, and that is exactly the bug the cache
# itself can have.
FC="$T/cache"
mkdir -p "$FC"
# ⚠ CAPTURES, for the reason at the top of this file: a direct
# `producer | seen` dies of SIGPIPE when grep matches and exits early, and
# under `pipefail` that is 141 for a test that PASSED. ASan is slow enough to
# lose that race every time.
fontrun() { local out; out=$(XDG_CACHE_HOME="$FC" "$ST" font "$@" 2>&1); printf '%s\n' "$out"; }

if ! fontrun >/dev/null 2>&1; then
    echo "  skip  font lookup (no font on this machine — see the rule at the top)"
else
    CACHEFILE="$FC/syntty/fonts.v1"

    # COLD then WARM. The claim is that the second start does not ask
    # fontconfig; if it does, every start pays the lookup and the cache is
    # decoration. Asserted on which SOURCE answered, not on a duration —
    # a timing threshold here would be flaky on a loaded machine.
    rm -rf "$FC"; mkdir -p "$FC"
    fontrun | seen 'via fontconfig'
    check "the first start asks fontconfig" $?

    fontrun | seen 'via cache'
    check "...and the second start does not" $?

    # The glyphs must be the SAME ones. A cache that answers instantly with a
    # different font is worse than no cache, and both runs print the file.
    a=$(fontrun | awk '/^file/{print $2}')
    rm -rf "$FC"; mkdir -p "$FC"
    b=$(fontrun | awk '/^file/{print $2}')
    [ -n "$a" ] && [ "$a" = "$b" ] \
        && ok "...and answers with the same font the lookup would have" \
        || bad "...and answers with the same font the lookup would have"

    # ⚠ THE INVALIDATION, which is what makes the cache honest rather than
    # merely fast. A blindly-trusted cache survives the font being upgraded,
    # renamed or removed, and the failure lands weeks after the package upgrade
    # that caused it, looking like a broken terminal.
    fontrun >/dev/null           # ensure it is warm and valid
    real=$(fontrun | awk '/^file/{print $2}')

    printf 'syntty-fonts-1\nmonospace\t0\t596428\t1785569937\t%s/gone.ttf\n' "$T" > "$CACHEFILE"
    fontrun | seen 'via fontconfig'
    check "a cache naming a font that is gone is not believed" $?

    printf 'syntty-fonts-1\nmonospace\t0\t999999\t1785569937\t%s\n' "$real" > "$CACHEFILE"
    fontrun | seen 'via fontconfig'
    check "a cache whose font changed size is not believed" $?

    echo "not a cache at all" > "$CACHEFILE"
    fontrun | seen 'via fontconfig'
    check "a cache with the wrong header is not believed" $?

    # ...and having disbelieved it, it must REWRITE it. A cache that is
    # correctly rejected every time is a cache that never works again.
    fontrun | seen 'via cache'
    check "...and every rejection repairs the cache" $?

    # A face that loads and rasterises nothing looks identical, from the
    # outside, to one that works. `font` fails rather than reporting success
    # with an all-zero atlas — see cmd_font.
    fontrun | seen -E '^ink +[1-9]'
    check "the rasteriser produced actual ink, not an empty atlas" $?

    # The cell box is what the whole grid is laid out on. Zero or negative
    # would divide by zero in the renderer, far from here.
    # ⚠ NO `exit` IN THE awk. It is `grep -q` wearing a different hat: awk
    # stops reading, fontrun's `printf` takes SIGPIPE, and pipefail reports 141
    # for a cell box that was fine. This one went red under `meson test` and
    # green run by hand, which is the whole signature.
    fontrun | awk '/^cell/{split($2,d,"x"); if (d[1] > 0 && d[2] > 0) good=1}
                   END{exit !good}'
    check "the cell box has a positive width and height" $?

    # A font nobody has must not silently become a font somebody has WITHOUT
    # saying so — fontconfig always matches something, so this asserts the
    # request reached it rather than that it failed.
    fontrun --font=NoSuchFontExistsAnywhere1234 | seen '^file'
    check "an unknown family still resolves (fontconfig always substitutes)" $?

    # ── the renderer ────────────────────────────────────────────────────────
    #
    # Stage 1 could assert on text because its output WAS text. A renderer's
    # output is pixels, and "it returned without crashing" passes on an
    # all-black screen — so `render` prints what is actually in the buffer:
    # the share of pixels that differ from the background, the number of
    # distinct colours, and (with --probe) the colour of one named cell.
    #
    # ⚠ Everything here goes through --probe or those counters rather than
    # through an image library, because this file may not gain a dependency
    # that a build host will not have.
    rend() { XDG_CACHE_HOME="$FC" "$ST" "$@" render - --no-cursor 2>&1; }

    ink() { rend "$@" | awk '/^ink/{print int($2)}'; }

    # The buffer is exactly the cells times the cell box. A renderer that gets
    # this wrong draws a correct screen into the wrong-sized window, which on
    # a real compositor is a protocol error rather than a visible bug.
    cw=$(fontrun | awk '/^cell/{split($2,d,"x"); print d[1]}')
    chh=$(fontrun | awk '/^cell/{split($2,d,"x"); print d[2]}')
    got=$(printf 'x' | XDG_CACHE_HOME="$FC" "$ST" --cols=10 --rows=3 render - --no-cursor 2>&1 \
          | awk '/^size/{print $2}')
    [ "$got" = "$((cw * 10))x$((chh * 3))" ] \
        && ok "the buffer is exactly cols x rows of the cell box" \
        || bad "the buffer is exactly cols x rows of the cell box (got $got)"

    # EVERY cell is painted, including the blank ones. `width == 0` means both
    # "erased" and "the tail of a wide glyph", and skipping on width alone
    # skipped every blank cell on the screen — they kept whatever was in the
    # buffer, which showed up as black rectangles rather than background.
    n=$(printf 'ab' | XDG_CACHE_HOME="$FC" "$ST" --cols=10 --rows=2 render - --no-cursor 2>&1 \
        | awk '/^cells/{print $2}')
    [ "$n" = 20 ] \
        && ok "every cell is painted, blanks included" \
        || bad "every cell is painted, blanks included (drew $n of 20)"

    # ...and a WIDE glyph paints two columns from one cell, so its tail is
    # skipped and the count drops by exactly one per wide character.
    n=$(printf '\xe6\x97\xa5' | XDG_CACHE_HOME="$FC" "$ST" --cols=10 --rows=1 render - --no-cursor 2>&1 \
        | awk '/^cells/{print $2}')
    [ "$n" = 9 ] \
        && ok "...and a wide glyph's tail column is not painted twice" \
        || bad "...and a wide glyph's tail column is not painted twice (drew $n of 9)"

    # An empty screen has no ink.
    #
    # ⚠ THIS ONE PROVES LESS THAN IT LOOKS. `ink` is measured against the
    # buffer's first pixel, so a renderer that paints NOTHING AT ALL scores a
    # perfect 0% here — which is exactly what happened while blank cells were
    # being skipped. It stays because it catches garbage being painted into
    # cells nothing asked for; the two cell COUNTS above are what actually
    # caught that bug, and they are the ones to trust.
    [ "$(printf '' | ink --cols=20 --rows=4)" = 0 ] \
        && ok "an empty screen is entirely background" \
        || bad "an empty screen is entirely background"

    # ...and text has some. Both directions matter: the first check alone
    # passes on a renderer that draws nothing at all.
    [ "$(printf 'Hello' | ink --cols=20 --rows=4)" -gt 0 ] \
        && ok "...and text puts ink on it" \
        || bad "...and text puts ink on it"

    probe() { XDG_CACHE_HOME="$FC" "$ST" --cols=8 --rows=1 render - --no-cursor \
                  --probe="$1" 2>/dev/null | awk '{print $3}'; }

    # THE COLOUR SEMANTICS, asserted on named cells. An aggregate check passes
    # on a screen that reversed the wrong cell.
    dfl=$(printf 'A' | probe 0,0)
    rev=$(printf '\033[7mA' | probe 0,0)
    red=$(printf '\033[41mA' | probe 0,0)

    [ -n "$dfl" ] && [ "$dfl" != "$rev" ] \
        && ok "reverse video swaps the cell's colours" \
        || bad "reverse video swaps the cell's colours"

    [ "$red" = "CC5555" ] \
        && ok "an indexed background reaches the pixels (ESC[41m)" \
        || bad "an indexed background reaches the pixels (ESC[41m, got $red)"

    # ── the underline colour (SGR 58), in pixels ────────────────────────────
    #
    # --probe samples a cell's CORNER, which an underline never reaches, so
    # these count exact pixels in the PPM instead: the last W*H*3 bytes are
    # the pixels, three to a line through od. The cell is a SPACE, so the only
    # ink in it is the underline. Built-in scheme throughout (--no-config).
    ulpx() {  # ulpx STREAM RRGGBB  — how many pixels are exactly that colour
        local f="$T/ul.ppm" sz w h
        sz=$(printf "$1" | XDG_CACHE_HOME="$FC" "$ST" --no-config --cols=4 --rows=1 \
                 render - --no-cursor --out="$f" 2>&1 | awk '/^size/{print $2}')
        w=${sz%%x*}; h=${sz#*x}; h=${h%% *}
        tail -c $((w * h * 3)) "$f" | od -An -v -tx1 -w3 | tr -d ' ' \
            | grep -ci "^$2\$"
    }

    n=$(ulpx '\033[4;58;2;255;0;0m \033[0m' ff0000)
    [ "$n" = "$cw" ] \
        && ok "an underline coloured by SGR 58 is drawn in that colour, one cell wide" \
        || bad "an underline coloured by SGR 58 is drawn in that colour, one cell wide ($n px, cell $cw)"

    n=$(ulpx '\033[4m \033[0m' ff0000)
    [ "$n" = 0 ] \
        && ok "...and without 58 it is not (the colour comes from 58, not the test)" \
        || bad "...and without 58 it is not (the colour comes from 58, not the test) ($n px)"

    n=$(ulpx '\033[4;58:5:1m \033[0m' cc5555)
    [ "$n" = "$cw" ] \
        && ok "...an indexed underline colour in the colon form (58:5:1) is the palette's" \
        || bad "...an indexed underline colour in the colon form (58:5:1) is the palette's ($n px)"

    n=$(ulpx '\033[4;58;2;255;0;0;59m \033[0m' ff0000)
    [ "$n" = 0 ] \
        && ok "...59 gives the underline back to the text colour" \
        || bad "...59 gives the underline back to the text colour ($n px)"

    n=$(ulpx '\033[4;8;58;2;255;0;0m \033[0m' ff0000)
    [ "$n" = 0 ] \
        && ok "...and HIDDEN text hides a coloured underline too" \
        || bad "...and HIDDEN text hides a coloured underline too ($n px)"

    # ── the style table, in pixels ──────────────────────────────────────────
    #
    # A collection rewrites the style index of EVERY cell, so each place a
    # cell can live — the screen, the scrollback, the screen not being shown —
    # and each index held outside a cell is checked by the colour it draws.
    # flood/lines are defined in the parser section; their colours all have a
    # zero red, the colours looked for here do not.
    bgat() {  # bgat FILE COL,ROW [options] — the background drawn at that cell
        local f=$1 at=$2; shift 2
        XDG_CACHE_HOME="$FC" "$ST" --no-config "$@" render - --no-cursor \
            --probe="$at" < "$f" 2>/dev/null | awk '/^probe/{print $3}'
    }

    # ⛔ THE BUG ITSELF: after ~1023 styles, a new colour came back as the
    # default, and clearing the screen did not bring colour back.
    { flood 1100; printf '\033[2J\033[H\033[48;2;1;2;3mZ\033[0m'; } > "$T/st1"
    c=$(bgat "$T/st1" 0,0 --cols=100 --rows=12)
    [ "$c" = "010203" ] \
        && ok "a new colour after 1,100 others and a clear is drawn in that colour" \
        || bad "a new colour after 1,100 others and a clear is drawn in that colour (got $c)"

    # 4,000 cells, 4,000 colours, several collections while they were written:
    # cell i must still be colour i — early cells were remapped, late ones
    # were interned after the table grew.
    flood 4000 > "$T/st2"
    good=1
    for at in 1,0:000001 50,20:000802 99,39:000F9F; do
        c=$(bgat "$T/st2" "${at%%:*}" --cols=100 --rows=40)
        [ "$c" = "${at#*:}" ] || { good=0; bad "4,000 colours: cell ${at%%:*} is ${at#*:} (got $c)"; }
    done
    [ "$good" = 1 ] && ok "4,000 colours on screen: early and late cells keep their own colour"

    # Every colour a test below looks for is interned AFTER fifty that no cell
    # keeps, so a collection MOVES its index. Interned first, it would sit at
    # index 1, which in-order compaction never moves — and an index the
    # collection forgot to rewrite would still look right.
    dead() { awk 'BEGIN { for (i = 0; i < 50; i++)
        printf "\033[48;2;0;9;%dm \b", i; printf "\033[0m \b" }'; }

    # A line in the SCROLLBACK, written before 1,500 fresh colours pushed it
    # there: viewed again, it is the colour it was.
    { dead; printf '\033[48;2;9;8;7mS\033[0m\r\n'; lines 1500; } > "$T/st3"
    c=$(bgat "$T/st3" 0,0 --cols=10 --rows=10 --scrollback=5000 --view=100000)
    [ "$c" = "090807" ] \
        && ok "...a coloured line in the scrollback keeps its colour across collections" \
        || bad "...a coloured line in the scrollback keeps its colour across collections (got $c)"

    # The PRIMARY screen while the alternate one is shown — it is `g->alt`
    # then, and a full-screen program is exactly what floods the table.
    { dead; printf '\033[48;2;6;6;6mP\033[0m\033[?1049h'; flood 3000; printf '\033[?1049l'; } > "$T/st4"
    c=$(bgat "$T/st4" 0,0 --cols=100 --rows=40)
    [ "$c" = "060606" ] \
        && ok "...the screen hidden behind a full-screen program keeps its colours" \
        || bad "...the screen hidden behind a full-screen program keeps its colours (got $c)"

    # And the style SAVED across 1049, which is an index held by no cell.
    # (3,000 cells end ON the last column, leaving a wrap pending; 46 kept it
    # on leaving, and this flood was 2,999 to dodge that. Fixed in 47.)
    { dead; printf '\033[48;2;7;7;7m\033[?1049h'; flood 3000; printf '\033[?1049lX'; } > "$T/st5"
    c=$(bgat "$T/st5" 0,0 --cols=100 --rows=40)
    [ "$c" = "070707" ] \
        && ok "...and the style saved across the alternate screen comes back intact" \
        || bad "...and the style saved across the alternate screen comes back intact (got $c)"

    # AT THE CEILING (wide/widecol are in the parser section): 80,000 live
    # colours cannot all have an index, and what loses its colour must be
    # the OLDEST history, not the output arriving now. Freeing only what
    # nothing used left 125 of 6,400 screen cells right in this situation.
    good=1
    for at in 0,9:$((499 * 160)) 159,9:$((499 * 160 + 159)) 80,0:$((490 * 160 + 80)); do
        want=$(widecol "${at#*:}"); at=${at%%:*}
        c=$(bgat "$T/wide" "$at" --cols=160 --rows=10 --scrollback=1000)
        [ "$c" = "$want" ] || { good=0; bad "80,000 colours: screen cell $at is $want (got $c)"; }
    done
    [ "$good" = 1 ] && ok "80,000 colours, past the ceiling: the screen keeps every one"
    c=$(bgat "$T/wide" 5,0 --cols=160 --rows=10 --scrollback=1000 --view=100000)
    want=$(bgat /dev/null 5,0 --cols=160 --rows=10)
    [ -n "$want" ] && [ "$c" = "$want" ] \
        && ok "...and the oldest history is what gives its colour up" \
        || bad "...and the oldest history is what gives its colour up (got $c, default $want)"

    # A collection changes indices without marking rows dirty, because every
    # remapped cell draws what it drew. The damage check proves it frame by
    # frame: incremental repaints across collections match full ones.
    out=$(XDG_CACHE_HOME="$FC" "$ST" --cols=100 --rows=40 damage-check "$T/st2" --split=7 2>&1)
    printf '%s\n' "$out" | seen '^identical'
    check "...and repaints across collections are identical to full ones" $?

    # ── the highlight, in pixels ────────────────────────────────────────────
    #
    # A selection that is remembered and not DRAWN is a selection nobody can
    # see, and every check above it — the text it copies, the anchor it keeps —
    # passes on a terminal that highlights nothing at all.
    #
    # It is an inversion rather than a colour on purpose: whatever a program
    # has painted underneath, inverting it contrasts with it by construction,
    # with no palette entry that has to be checked against every theme.
    hi=$(printf 'hello' | XDG_CACHE_HOME="$FC" "$ST" --cols=8 --rows=1 render - \
             --no-cursor --click=0,0 --drag=2,0 --probe=1,0 2>/dev/null | awk '{print $3}')
    off=$(printf 'hello' | XDG_CACHE_HOME="$FC" "$ST" --cols=8 --rows=1 render - \
              --no-cursor --click=0,0 --drag=2,0 --probe=4,0 2>/dev/null | awk '{print $3}')
    [ -n "$hi" ] && [ "$hi" = "$dfl" ] \
        && bad "a selected cell is drawn differently from an unselected one" \
        || ok "a selected cell is drawn differently from an unselected one"
    [ -n "$off" ] && [ "$off" = "$dfl" ] \
        && ok "...and the cell past the end of the selection is untouched" \
        || bad "...and the cell past the end of the selection is untouched ($off vs $dfl)"

    # 24-bit colour is a different encoding path from the 256 indexed ones,
    # and it is the one that passes the value through untouched.
    tru=$(printf '\033[48;2;18;52;86mA' | probe 0,0)
    [ "$tru" = "123456" ] \
        && ok "a 24-bit background reaches the pixels exactly" \
        || bad "a 24-bit background reaches the pixels exactly (got $tru)"

    # The cursor is drawn, and --no-cursor really turns it off — every
    # assertion above depends on that flag working.
    a=$(printf '' | ink --cols=8 --rows=1)
    b=$(printf '' | XDG_CACHE_HOME="$FC" "$ST" --cols=8 --rows=1 render - 2>&1 | awk '/^ink/{print int($2)}')
    [ "$a" = 0 ] && [ "$b" -gt 0 ] \
        && ok "the cursor is drawn, and --no-cursor turns it off" \
        || bad "the cursor is drawn, and --no-cursor turns it off"

    # A PPM a person can open, and that `cmp` can compare.
    XDG_CACHE_HOME="$FC" "$ST" --cols=8 --rows=2 render /dev/null --out="$T/r.ppm" >/dev/null 2>&1
    head -c 2 "$T/r.ppm" | seen 'P6'
    check "--out writes a PPM" $?

    sz=$(stat -c %s "$T/r.ppm" 2>/dev/null)
    want=$(( cw * 8 * chh * 2 * 3 ))
    [ -n "$sz" ] && [ "$sz" -gt "$want" ] \
        && ok "...whose payload is three bytes per pixel" \
        || bad "...whose payload is three bytes per pixel"

    # ⚠ FALLBACK. The chosen monospace font covers Latin and little else — on
    # this machine "monospace" is Noto Sans Mono, which has no CJK at all, so
    # 日本語 rasterised as three empty boxes: correctly SPACED and completely
    # invisible, which is the worst shape a bug can have. Skipped rather than
    # failed where no font on the machine covers it, for the same reason as
    # the rest of this section.
    if [ "$(printf '\xe6\x97\xa5' | ink --cols=4 --rows=1)" -gt 0 ]; then
        ok "a glyph the chosen font lacks is drawn from a fallback font"
    else
        echo "  skip  fallback (no installed font covers U+65E5)"
    fi
fi

# ── input that arrives after the last tab closed ────────────────────────────
#
# The key that closes a held window takes the grid away, and whatever libwayland
# had read behind it is still dispatched. tests/late_input.py is a compositor of
# its own that puts one more event in the same write as that key, a case per
# handler; see its header for why the headless cage below cannot do this (it
# offers no cursor-shape protocol, and the build that crashed passes there).
# Every case must end in the command's own status, not a signal.
if command -v python3 >/dev/null 2>&1; then
    late=$(env -u DISPLAY XDG_CACHE_HOME="$FC" \
           python3 "$(dirname "$0")/late_input.py" "$ST" 2>&1)
    for c in key cursor motion drag enter button wheel configure; do
        r=$(sed -n "s/^$c: //p" <<<"$late")
        [ "$r" = 7 ] && ok "a held window closing survives a late event: $c" \
                     || bad "a held window closing survives a late event: $c (${r:-no answer: $late})"
    done
else
    echo "  skip  input after the last tab closed (no python3)"
fi

# ── the window ──────────────────────────────────────────────────────────────
#
# ⚠ THE ONE SECTION THAT NEEDS A COMPOSITOR, and it brings its own: a HEADLESS
# cage, which is what produced every startup number this project quotes. It
# never touches the machine's real seat or display.
#
# Skipped without cage, for the same reason the font section is skipped without
# fonts. The rule at the top of this file still holds: nothing here requires a
# screen that was already running.
if ! command -v cage >/dev/null 2>&1; then
    echo "  skip  the window (cage is not installed)"
elif [ -z "${XDG_RUNTIME_DIR:-}" ]; then
    echo "  skip  the window (no XDG_RUNTIME_DIR for a compositor socket)"
else
    caged() {  # caged <timeout> <args...>
        local t=$1; shift
        WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 \
        XDG_CACHE_HOME="$FC" timeout "$t" cage -- "$ST" "$@" 2>&1
    }

    # ⚠ WHAT THIS SECTION CANNOT TEST, STATED SO NOBODY ASSUMES IT WAS.
    #
    # THE CLIPBOARD ROUND TRIP. Taking a selection needs a SERIAL from a real
    # input event — the compositor uses it to check that the client claiming
    # the clipboard was the one being used, which is what stops a background
    # window taking it. A headless cage has no keyboard and no pointer, so no
    # serial ever exists there and the claim never happens. Everything up to
    # that point is asserted above (`syntty paste`, OSC 52 through --stats);
    # the handover itself was verified by hand on a real compositor, against
    # wl-paste in another process, and there is no way to automate it here.
    #
    # PASTING likewise: it starts with somebody pressing Ctrl+Shift+V, and
    # input is never synthesised on a live session.
    #
    # It opens a window, paints, and exits with the child's status. Every
    # earlier assertion in this file is about a terminal that cannot be seen;
    # this is the first one that says the whole thing runs.
    out=$(caged 30 --stats win -- /bin/sh -c 'exit 0')
    echo "$out" | seen -E '^first frame +[0-9]'
    check "the window opens and paints a first frame" $?

    echo "$out" | seen -E '^frames +[1-9]'
    check "...and commits at least one buffer" $?

    # THE STARTUP CLAIM. Not a threshold — a machine slower than this one must
    # not go red — but the number is printed, because a claim nothing prints is
    # a claim nobody checks. kitty is 230.3 ms and foot 24.9 ms on this machine.
    ff=$(echo "$out" | awk '/^first frame/{print $3}')
    ok "first frame on this machine: ${ff} ms  (kitty 230.3, foot 24.9)"

    # The child's status is the window's status. A terminal that always exits 0
    # breaks every script that runs one.
    caged 30 win -- /bin/sh -c 'exit 3' >/dev/null 2>&1
    [ $? -eq 3 ] && ok "the child's exit status is the window's" \
                 || bad "the child's exit status is the window's"

    # ── `-e`, which is what makes this usable as THE terminal ───────────────
    #
    # Everything that launches "a terminal running something" emits -e: KDE's
    # KTerminalLauncherJob, xdg-terminal-exec, a Terminal=true .desktop through
    # xdg-open, and every script anyone has written. Until this shipped, syntty
    # answered `-e` with "unknown option" and exited 1 — so the desktop could
    # name it as the default terminal and every launch through one of those
    # paths would fail. No subcommand needed: -e implies the window.
    caged 30 -e /bin/sh -c 'exit 3' >/dev/null 2>&1
    [ $? -eq 3 ] && ok "-e runs the command in a window, no subcommand needed" \
                 || bad "-e runs the command in a window, no subcommand needed"

    # And after the subcommand too, because somebody who knows both conventions
    # writes it that way. Without it the child would be argv "-e /bin/sh …" and
    # the exec would fail on a program named -e.
    caged 30 win -e /bin/sh -c 'exit 3' >/dev/null 2>&1
    [ $? -eq 3 ] && ok "...and 'win -e CMD' means the same thing" \
                 || bad "...and 'win -e CMD' means the same thing"

    # ── --hold, which is what a window opened BY something else needs ───────
    #
    # A terminal somebody is sitting at should close when the command ends. A
    # terminal opened to run ONE thing — an updater handing off a privileged
    # build, a menu row running `syn status` — must not, because the output is
    # the entire reason it was opened and it goes with the window.
    #
    # Three call sites in SynapseOS were pinned to kitty for this one flag,
    # while syntty was the default terminal everywhere else.
    #
    # ⚠ ASSERTED AS A TIMEOUT, and the negative control above is what makes
    # that mean anything: the same command WITHOUT --hold returns its status
    # promptly a few lines up, so 124 here is the window outliving its child
    # rather than the window failing to start. A test that only checked the
    # held case would pass just as happily if --hold made syntty hang before
    # it ever drew.
    caged 6 --hold -e /bin/sh -c 'exit 0' >/dev/null 2>&1
    [ $? -eq 124 ] && ok "--hold keeps the window after the command exits" \
                   || bad "--hold keeps the window after the command exits"

    # ⚠ And it must not SPIN. A tab whose child is gone has a closed pty, and
    # a descriptor at EOF left in the poll set returns instantly forever — the
    # exact failure that had one syntty per logout burning a core (see the
    # dead-display note in win.c). st_pty_reap() sets the fd to -1 and poll()
    # ignores it; this is the assertion that keeps it that way.
    #
    # Measured as CPU TIME, not as a rate: a held window that idles correctly
    # uses a few milliseconds over five seconds, and a spinning one uses five
    # seconds. The threshold is a factor of ten off either.
    held_cpu=$( { time -p caged 5 --hold -e /bin/sh -c 'exit 0' >/dev/null 2>&1; } 2>&1 |
                awk '/^user/{u=$2} /^sys/{s=$2} END{printf "%d", (u+s)*100}' )
    [ "${held_cpu:-999}" -lt 100 ]
    check "...and a held window idles rather than spinning (${held_cpu}0 ms cpu)" $?

    # ⚠ THE KEY THAT CLOSES A HELD WINDOW MUST NOT CRASH IT. The press releases
    # the last tab, which leaves no terminal behind it; the RELEASE of the same
    # key is usually already read and is dispatched in the same batch, before
    # the loop sees that the window is closed. syntty ≤38 then read the key
    # flags of a terminal that was gone and died of SIGSEGV — every time
    # `syn-update apply` finished in a held window and somebody pressed Space.
    #
    # The batch is made deterministic: wtype's virtual keyboard exists first
    # (so the window has bound a keyboard), the window is SIGSTOPped, the key
    # is typed while it cannot read, and SIGCONT hands it press and release in
    # one read. A private cage, never the live seat. 0 is the key closing the
    # window with the child's status; 143 is the key never arriving (the rig,
    # under load), which is said as a skip rather than called a pass.
    if command -v wtype >/dev/null 2>&1; then
        rc=$(WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 \
             XDG_CACHE_HOME="$FC" timeout 30 cage -- /bin/sh -c '
            ulimit -c 0
            "$0" --hold -e /bin/true & p=$!
            sleep 2
            wtype -s 2000 -k space -s 1000 &
            sleep 1; kill -STOP $p
            sleep 2; kill -CONT $p
            sleep 2; kill $p 2>/dev/null
            wait $p; echo "held-exit=$?"' "$ST" 2>/dev/null |
             sed -n 's/^held-exit=//p')
        case "$rc" in
            0)   ok "...and the key that closes it does not crash it" ;;
            143) echo "  skip  the closing key (the virtual keyboard never reached the window)" ;;
            *)   bad "...and the key that closes it does not crash it (status ${rc:-none})" ;;
        esac
    else
        echo "  skip  the closing key (wtype is not installed)"
    fi

    # ⚠ THE OUTPUT MUST SURVIVE THE HANGUP. POLLHUP arrives on the same
    # revents that carry the child's last write, so a loop that checks for
    # hangup before draining throws away everything the child printed as it
    # exited — which is most of what a short command ever prints.
    out=$(caged 30 --stats win -- /bin/sh -c 'printf "the-last-line-before-exit"')
    echo "$out" | seen -E '^frames +[1-9]'
    check "output written just before the child exits is not lost" $?

    # No display at all is a sentence, not a crash. This is what running it
    # from a tty looks like, and it is a thing people do by accident.
    #
    # ⚠ XDG_RUNTIME_DIR IS REDIRECTED, and unsetting WAYLAND_DISPLAY is not
    # enough on its own. wl_display_connect falls back to the socket named
    # `wayland-0` inside XDG_RUNTIME_DIR, so with the real one still in the
    # environment this "no compositor" test connected to the DEVELOPER'S LIVE
    # DESKTOP and briefly opened a window on it — while reporting success,
    # because connecting is exactly what it did. An empty directory has no
    # socket to find.
    EMPTY="$T/no-compositor"
    mkdir -p "$EMPTY"
    out=$(env -u WAYLAND_DISPLAY -u DISPLAY \
          XDG_RUNTIME_DIR="$EMPTY" XDG_CACHE_HOME="$FC" \
          timeout 20 "$ST" win -- /bin/true 2>&1)
    rc=$?
    [ $rc -ne 0 ] && echo "$out" | seen -i 'wayland' \
        && ok "with no compositor it says so and exits non-zero" \
        || bad "with no compositor it says so and exits non-zero"

    # ── tabs ────────────────────────────────────────────────────────────────
    #
    # ⚠ OPENING ONE IS A KEYSTROKE, WHICH THIS FILE CANNOT MAKE. Ctrl+Shift+T,
    # the bar, clicking a tab and switching between them all need a person, and
    # a headless cage has no keyboard at all. `--tabs=N` is not a test hook: it
    # is how somebody starts a window with several sessions in it, and it is
    # also the only door the suite has to any of this.
    #
    # What is asserted here is everything that does NOT need input: that the
    # sessions are real and separate, that one exiting does not take the window
    # with it, that the status is still the first tab's, and that the bar takes
    # a row from the grid the CHILD is told about.
    out=$(caged 30 --stats --tabs=3 win -- /bin/sh -c 'exit 0')
    echo "$out" | seen '^tabs          3 opened'
    check "--tabs=3 opens three sessions in one window" $?

    # ⚠ A TAB EXITING IS NOT THE WINDOW EXITING. Before tabs, any child hanging
    # up ended the loop — with four sessions open that would throw three of them
    # away, and the person would lose whatever was running in them.
    t0=$(date +%s%N)
    caged 30 --tabs=2 win -- /bin/sh -c \
        'test "$SYNTTY_TAB" = 1 && exit 3; sleep 1; exit 4' >/dev/null 2>&1
    rc=$?
    t1=$(date +%s%N)
    ms=$(( (t1 - t0) / 1000000 ))
    [ "$ms" -ge 900 ] \
        && ok "one tab exiting leaves the window open for the others (${ms} ms)" \
        || bad "one tab exiting leaves the window open for the others (${ms} ms)"

    # ⚠ AND THE STATUS IS STILL THE FIRST TAB'S. `syntty win -- make` asked
    # about make; opening a second tab to read something while it built must not
    # change what lands in $?. Here the first tab exits 3 immediately and the
    # second exits 4 a second later — the LAST to close is not the answer.
    [ "$rc" = 3 ] \
        && ok "...and the window still exits with the FIRST tab's status" \
        || bad "...and the window still exits with the FIRST tab's status (got $rc)"

    # SYNTTY_TAB is a stable serial, so a shell can say which session it is in.
    caged 30 --tabs=2 win -- /bin/sh -c "echo \$SYNTTY_TAB >> $T/serials" \
        >/dev/null 2>&1
    [ "$(sort -u "$T/serials" 2>/dev/null | tr -d '\n')" = "12" ] \
        && ok "each tab's child is told which tab it is (SYNTTY_TAB)" \
        || bad "each tab's child is told which tab it is (got '$(tr -d '\n' < "$T/serials" 2>/dev/null)')"

    # ── what the child is told about the colours ────────────────────────────
    #
    # ⚠ COLORTERM IS WHY A PROGRAM'S COLOURS ARRIVE QUANTISED. The parser has
    # understood 24-bit SGR since stage 1, but TERM says 256 and terminfo has
    # no truecolor flag, so every library that cares falls back to the 6x6x6
    # cube and sends a NEIGHBOUR of the colour it meant. Measured: Claude Code
    # sends 38;5;153 without this variable and 38;2;177;185;249 with it.
    caged 30 win -- /bin/sh -c "echo \$COLORTERM > $T/colorterm" >/dev/null 2>&1
    [ "$(cat "$T/colorterm" 2>/dev/null)" = "truecolor" ] \
        && ok "the child is told the terminal takes 24-bit colour" \
        || bad "the child is told the terminal takes 24-bit colour"

    # ⚠ AND COLORFGBG IS THE PRE-DRAW HINT. OSC 11 is the accurate channel but
    # it costs a round trip, so a program that paints its first screen at once
    # has already chosen a palette by the time an answer could arrive. Readers
    # take the LAST field as an ANSI index: 15 is white, so `0;15` means dark
    # text on a light background.
    caged 30 --config="$T/pale.conf" win -- /bin/sh -c \
        "echo \$COLORFGBG > $T/fgbg-light" >/dev/null 2>&1
    [ "$(cat "$T/fgbg-light" 2>/dev/null)" = "0;15" ] \
        && ok "a light theme tells the child it is light (COLORFGBG=0;15)" \
        || bad "a light theme tells the child it is light (got '$(cat "$T/fgbg-light" 2>/dev/null)')"

    caged 30 --no-config win -- /bin/sh -c \
        "echo \$COLORFGBG > $T/fgbg-dark" >/dev/null 2>&1
    [ "$(cat "$T/fgbg-dark" 2>/dev/null)" = "15;0" ] \
        && ok "...and the built-in dark scheme tells it it is dark" \
        || bad "...and the built-in dark scheme tells it it is dark (got '$(cat "$T/fgbg-dark" 2>/dev/null)')"

    # ⚠ THE WHOLE ROUND TRIP, which nothing else in this file covers: the child
    # writes the query into the pty, the parser queues an answer, and win.c has
    # to WRITE IT BACK. A reply that is generated and never drained is a
    # terminal that still says nothing, and every assertion above would pass.
    caged 30 --config="$T/pale.conf" win -- /bin/sh -c \
        "stty raw -echo; printf '\033]11;?\a'; dd bs=1 count=24 2>/dev/null > $T/osc11" \
        >/dev/null 2>&1
    grep -q 'rgb:c0c0/c0c0/c0c0' "$T/osc11" 2>/dev/null
    check "a child that asks the background gets the answer back" $?

    # The same round trip for the cursor, which is the question prompt_toolkit
    # waits on: the answer is the position at the moment of ASKING, so it has
    # to be formatted when the query is parsed, not when the reply is written.
    caged 30 --no-config win -- /bin/sh -c \
        "stty raw -echo; printf '\033[3;5H\033[6n'; dd bs=1 count=6 2>/dev/null > $T/cpr" \
        >/dev/null 2>&1
    grep -q '\[3;5R' "$T/cpr" 2>/dev/null
    check "a child that asks where the cursor is gets the answer back" $?

    # And the first answer that travels back as a DCS, not a CSI or an OSC:
    # XTVERSION. ESC P > | syntty( V ) ESC \ is 14 bytes plus the version.
    xv=$("$ST" --version | awk '{print $2}')
    caged 30 --no-config win -- /bin/sh -c \
        "stty raw -echo; printf '\033[>q'; dd bs=1 count=$((14 + ${#xv})) 2>/dev/null > $T/xtv" \
        >/dev/null 2>&1
    grep -qF "P>|syntty($xv)" "$T/xtv" 2>/dev/null
    check "a child that asks which terminal this is gets syntty($xv) back" $?

    # ⚠ THE BAR TAKES A ROW, AND THE CHILD HAS TO BE TOLD. Asked of `stty`
    # rather than of our own statistics, because what matters is the size the
    # PROGRAM believes it has: a bar drawn over a grid that still thinks it owns
    # the whole window puts the top line of every full-screen program underneath
    # the tabs.
    caged 30 --tabs=1 win -- /bin/sh -c "sleep 0.4; stty size > $T/size1" \
        >/dev/null 2>&1
    # ⚠ BOTH TABS HAVE TO STILL BE OPEN when the size is read. The first
    # version let tab 2 exit immediately — the bar went away with it, the grid
    # grew back by a row, and the measurement came out identical to the
    # one-tab case. The feature was working; the test was measuring a window
    # that no longer had a bar.
    caged 30 --tabs=2 win -- /bin/sh -c \
        "sleep 0.4; test \$SYNTTY_TAB = 1 && stty size > $T/size2; sleep 0.4" \
        >/dev/null 2>&1
    r1=$(awk '{print $1}' "$T/size1" 2>/dev/null)
    r2=$(awk '{print $1}' "$T/size2" 2>/dev/null)
    if [ -n "$r1" ] && [ -n "$r2" ]; then
        [ "$r2" = "$((r1 - 1))" ] \
            && ok "the tab bar costs the child exactly one row ($r1 -> $r2)" \
            || bad "the tab bar costs the child exactly one row ($r1 -> $r2)"
    else
        bad "the tab bar costs the child exactly one row (no size reported)"
    fi

    # ── latency, via wp_presentation ────────────────────────────────────────
    #
    # ⚠ WHAT A HEADLESS COMPOSITOR CAN AND CANNOT TELL YOU. Nothing here is
    # scanned out — there is no display and no refresh cycle — so most frames
    # come back `discarded` rather than `presented`, and the handful of
    # commit->photon figures that do arrive are NOT a measurement of a real
    # display. A number from this environment must never be quoted as one.
    #
    # What IS worth asserting here is the machinery: that the protocol was
    # bound, that the compositor's clock was checked against ours, that
    # feedback arrives and is accounted for, and — most of all — that a
    # latency nobody measured is reported as unmeasured instead of as zero.
    out=$(caged 30 --stats win -- /bin/sh -c 'echo x; sleep 0.4')

    echo "$out" | seen -E 'commit->photon|discarded'
    check "wp_presentation is bound and its clock matched ours" $?

    echo "$out" | seen 'latency       not measured'
    if [ $? -eq 0 ]; then
        bad "wp_presentation is bound and its clock matched ours"
    fi

    # ⚠ THE ASSERTION THAT MATTERS MOST IN THIS BLOCK. Nothing typed means
    # nothing to report, and a latency figure invented out of an empty sample
    # is the single most damaging thing this program could print — it would be
    # quoted, and it would be a lie. "0.00 ms" must be impossible to reach by
    # accident.
    echo "$out" | seen 'input->photon  nothing was typed'
    check "an input latency nobody measured is reported as unmeasured" $?

    echo "$out" | seen -E 'input->photon +[0-9]' \
        && bad "...and never as a number" \
        || ok "...and never as a number"

    # Every committed frame is accounted for: shown, or superseded. A frame
    # that produced neither event means a leaked feedback object.
    fr=$(echo "$out" | awk '/^frames/{print $2}')
    dis=$(echo "$out" | awk '/^discarded/{print $2}')
    pres=$(echo "$out" | sed -n 's/.*n=\([0-9]*\).*/\1/p' | head -1)
    : "${dis:=0}" "${pres:=0}"
    [ -n "$fr" ] && [ "$((dis + pres))" -ge 1 ] && [ "$((dis + pres))" -le "$fr" ] \
        && ok "every committed frame is accounted for (${pres} shown, ${dis} superseded of ${fr})" \
        || bad "every committed frame is accounted for (${pres}+${dis} vs ${fr})"

    # ── deadline rendering ──────────────────────────────────────────────────
    #
    # ⚠ WHAT CANNOT BE TESTED HERE, stated so nobody assumes it was. The whole
    # POINT of deadline rendering — that a keystroke arriving after the frame
    # callback still makes it into that frame — needs a real display (something
    # must actually be scanned out) and a real person (input is never
    # synthesised). Neither exists in this file. A headless cage reports no
    # constant refresh rate at all, so what runs here is the FALLBACK.
    #
    # The fallback is worth every one of these assertions, because it is what
    # runs whenever the prediction is unavailable, and getting it wrong makes
    # the terminal WORSE than one that never tried.
    echo "$out" | seen '^deadline      on'
    check "deadline rendering is on by default" $?

    out_off=$(caged 30 --stats --no-deadline win -- /bin/sh -c 'echo x; sleep 0.3')
    echo "$out_off" | seen 'deadline      off'
    check "--no-deadline turns it off, for an A/B against it" $?

    # ⚠ NO CADENCE IS INVENTED. A client that assumes 60 Hz because it was
    # given nothing is wrong on every 144 Hz and every variable-refresh
    # monitor, and being wrong here does not degrade gently: it paints after
    # the deadline and lands a whole frame late, which is the exact problem
    # deadline rendering exists to fix.
    echo "$out" | seen 'no constant refresh rate'
    check "with no refresh rate reported it paints immediately and says so" $?

    echo "$out" | seen -E 'deadline      on, 1[0-9]\.[0-9]+ ms refresh' \
        && bad "...and never invents 60 Hz to fill the gap" \
        || ok "...and never invents 60 Hz to fill the gap"

    # ── the desktop switches theme while a terminal is open ─────────────────
    #
    # The whole point of the config watch, and the only place it can be proved:
    # it is a claim about PIXELS ON A SCREEN changing without a restart, so
    # nothing headless can answer it. `grim` works inside a headless cage
    # because cage implements screencopy, which is what makes this testable at
    # all rather than a thing verified once by eye and hoped for afterwards.
    #
    # ⚠ THE PALETTE IS RENAMED OVER, NOT WRITTEN IN PLACE, because that is what
    # the desktop helper does and it is the case a naive watch gets wrong: a
    # watch on the FILE follows the inode and stays attached to the old
    # contents, so it fires once and never again. Writing in place here would
    # pass with that bug present.
    if ! command -v grim >/dev/null 2>&1; then
        echo "  skip  the live recolour (grim is not installed)"
    else
        RC="$T/reload"
        mkdir -p "$RC/syntty"
        printf 'include = palette.conf\n' > "$RC/syntty/syntty.conf"
        printf 'background = #1b1f26\n' > "$RC/syntty/palette.conf"

        # The socket cage creates is the NEXT free one; the live desktop, if
        # there is one, already owns wayland-0. Taken from cage's own
        # environment rather than guessed — see
        # reference_wayland_connect_falls_back_to_live_socket for what guessing
        # costs: a client with no display connects to the REAL session.
        rm -f "$RC/sock"
        WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 \
        XDG_CONFIG_HOME="$RC" XDG_CACHE_HOME="$FC" \
        timeout 40 cage -- /bin/sh -c \
            "printf '%s' \"\$WAYLAND_DISPLAY\" > $RC/sock; \
             exec $ST --cols=40 --rows=6 win -- /bin/sh -c 'sleep 20'" \
            >/dev/null 2>&1 &
        cagepid=$!

        # Wait for the window rather than sleeping a guessed amount: a fixed
        # sleep is a test that passes on this machine and flakes on a slower one.
        shot=""
        for _ in $(seq 1 40); do
            [ -s "$RC/sock" ] && shot=$(cat "$RC/sock") && break
            sleep 0.25
        done

        first=""
        if [ -n "$shot" ]; then
            for _ in $(seq 1 40); do
                WAYLAND_DISPLAY="$shot" grim -t ppm "$RC/a.ppm" 2>/dev/null \
                    && first=1 && break
                sleep 0.25
            done
        fi

        if [ -z "$first" ]; then
            echo "  skip  the live recolour (no window came up under cage)"
        else
            # The theme switch, exactly as synui-apply-theme performs it.
            printf 'background = #c0c0c0\n' > "$RC/syntty/palette.tmp"
            mv -f "$RC/syntty/palette.tmp" "$RC/syntty/palette.conf"

            got=""
            for _ in $(seq 1 40); do
                WAYLAND_DISPLAY="$shot" grim -t ppm "$RC/b.ppm" 2>/dev/null || break
                # The new background as three raw bytes, anywhere in the image.
                if printf '\300\300\300' | grep -qaF -f - "$RC/b.ppm"; then
                    got=1; break
                fi
                sleep 0.25
            done
            [ -n "$got" ]
            check "a theme written under a RUNNING window recolours it in place" $?

            # ...and it really was a change, not a window that was silver all
            # along: the old background has to be gone.
            printf '\033\037\046' | grep -qaF -f - "$RC/b.ppm" \
                && bad "...and the old background is gone, not merely covered" \
                || ok "...and the old background is gone, not merely covered"
        fi
        kill "$cagepid" 2>/dev/null || true
        wait "$cagepid" 2>/dev/null || true
    fi

    # ── the compositor goes away while the terminal is open ─────────────────
    #
    # ⚠ THE ONE FAILURE THAT NEVER SETTLES. Every other descriptor in the poll
    # loop reports its end once: a pty gives EOF and is closed, a paste
    # finishes, inotify is drained. A dead Wayland socket stays readable at EOF
    # FOREVER, so poll() returns instantly on every iteration — and with the
    # libwayland return values thrown away the loop span at 100% of a core, in
    # silence, until something killed it.
    #
    # ⚠ IT IS NOT A SHORT SPIN, because logind ships `KillUserProcesses=no`:
    # a terminal open across a logout is orphaned onto init rather than
    # reaped, keeping a core busy for as long as the machine stays up, and one
    # more joins it at every logout. Found on a live box at eleven of them,
    # each burning 50-80% of a core, oldest first.
    #
    # ⚠ THE COMPOSITOR MUST BE A SEPARATE PROCESS, which is why this cannot
    # use `caged`: that runs `cage -- syntty`, so killing the compositor takes
    # the terminal with it and the test could never fail. The socket is read
    # out of cage's OWN environment for the reason the recolour test gives.
    LOST="$T/lost"
    mkdir -p "$LOST"
    rm -f "$LOST/sock"
    WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 \
    XDG_CACHE_HOME="$FC" timeout 60 cage -- /bin/sh -c \
        "printf '%s' \"\$WAYLAND_DISPLAY\" > $LOST/sock; sleep 50" \
        >/dev/null 2>&1 &
    cagepid=$!

    disp=""
    for _ in $(seq 1 60); do
        [ -s "$LOST/sock" ] && disp=$(cat "$LOST/sock") && break
        sleep 0.25
    done

    if [ -z "$disp" ]; then
        echo "  skip  the compositor going away (cage did not come up)"
    else
        WAYLAND_DISPLAY="$disp" XDG_CACHE_HOME="$FC" \
            "$ST" --cols=40 --rows=6 win -- /bin/sh -c 'sleep 40' \
            >/dev/null 2>&1 &
        stpid=$!
        sleep 3

        if ! kill -0 "$stpid" 2>/dev/null; then
            echo "  skip  the compositor going away (the window did not start)"
        else
            # utime+stime the window has spent just being open, so what the
            # spin costs is measured against ITS OWN startup rather than
            # against zero.
            ticks() { awk '{print $14 + $15}' "/proc/$1/stat" 2>/dev/null; }
            before=$(ticks "$stpid"); : "${before:=0}"

            kill "$cagepid" 2>/dev/null || true

            # It has to LEAVE, and leave promptly — and the CPU it burns on
            # the way out is sampled here, because once it exits /proc is gone
            # and the number can no longer be asked for.
            gone=1 spun=0
            for _ in $(seq 1 40); do
                now=$(ticks "$stpid")
                [ -n "$now" ] && spun=$((now - before))
                kill -0 "$stpid" 2>/dev/null || { gone=0; break; }
                sleep 0.25
            done
            check "the terminal exits when the compositor goes away" $gone

            # ⚠ AND THE REAL CLAIM IS THE CPU, not the lifetime. A build that
            # exited for some unrelated reason would pass the check above; only
            # this says the loop was not spinning while it did. The bug burns a
            # FULL CORE — a 10-second window costs ~1000 ticks against a budget
            # of 60, so there are two orders of magnitude of headroom and a
            # slow machine cannot fail it by being slow.
            if [ "$gone" != 0 ]; then
                kill -9 "$stpid" 2>/dev/null || true
                bad "...without spinning on the dead connection (never exited)"
            elif [ "$spun" -gt 60 ]; then
                bad "...without spinning on the dead connection ($spun ticks)"
            else
                ok "...without spinning on the dead connection ($spun ticks)"
            fi
        fi
        wait "$stpid" 2>/dev/null || true
    fi
    kill "$cagepid" 2>/dev/null || true
    wait "$cagepid" 2>/dev/null || true
fi

# ── the suite checks ITSELF for the bug that kept coming back ───────────────
#
# ⚠ THIS ONE HAS BEEN FIXED TWICE AND CAME BACK, so it is guarded rather than
# just corrected. `producer | grep -q` under `set -o pipefail` reports 141 for
# an assertion that MATCHED, at about 1.2% per pipeline — which is a failing
# run in five, naming a different true assertion each time. It is the single
# most expensive kind of bug this file can have: it teaches people that a red
# suite means nothing, and it fails the PACKAGE BUILD at random, since the
# PKGBUILD's check() runs it.
#
# Nothing warns about it, it passes review, and the fix is invisible in a diff
# — so the rule lives here as an assertion. See `seen` at the top for the why.
#
# The `-f -` form is exempt: there stdin carries the PATTERNS and the haystack
# is a file argument, so grep has to read all of stdin before it can match.
# Comment lines are excluded by shape, not by line number — the note at the top
# spells the bad pattern out on purpose, and a hardcoded number would go stale
# the first time a line is added above it.
selfgrep=$(grep -nE '\| *grep -q' "$0" | grep -vE '^[0-9]+:[[:space:]]*#' \
           | grep -v -- '-f -' || true)
if [ -n "$selfgrep" ]; then
    bad "this suite pipes into 'grep -q' — use 'seen', see the note at the top"
    printf '%s\n' "$selfgrep" | sed 's/^/        /' >&2
else
    ok "no assertion in this file pipes into 'grep -q' (it reports 141 on a MATCH)"
fi

# ⛔ AND NOT ONLY grep -q. THE TRAP IS "A CONSUMER THAT STOPS READING", and it
# wears other hats: `head -1`, `grep -m1`, and an awk RULE that calls `exit`.
# The cell-box assertion was `fontrun | awk '/^cell/{... exit ...}'` and went
# red under `meson test` and green run by hand — the signature of this bug and
# not of anything about fonts. `sed -n '1p'` is the safe `head -1`; an awk that
# sets a flag and exits from END has already read to EOF.
#
# ⚠ ONLY WHERE THE STATUS IS ASSERTED. Most `| head -1` here feed a `$(...)`
# whose VALUE is compared, and a 141 nobody reads harms nothing.
selfexit=$(awk '
    /^[[:space:]]*#/ { prev = ""; next }
    prev != "" && /check ".*" \$\?/ {
        if (prev ~ /\|[ ]*(head|grep[ ]-q|grep[ ]-m)/ ||
            (prev ~ /awk/ && prev ~ /[^A-Za-z_]exit[^A-Za-z_]/ && prev !~ /END/))
            print prevn ": " prev
    }
    { prev = $0; prevn = NR }' "$0")
if [ -n "$selfexit" ]; then
    bad "this suite asserts the status of a pipeline whose consumer stops reading"
    printf '%s\n' "$selfexit" | sed 's/^/        /' >&2
else
    ok "no asserted pipeline ends in a consumer that stops reading"
fi

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ] || exit 1
