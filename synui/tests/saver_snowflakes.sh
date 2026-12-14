#!/usr/bin/env bash
# saver_snowflakes.sh — the snowflakes screensaver draws snow, and it falls
#
# A saver mode that comes up and paints nothing is indistinguishable from a
# saver that crashed — matrix shipped exactly that way once, logging "showing
# (matrix)" over a black screen. The log line proves the mode was CHOSEN, not
# that it drew, so this rig takes the frame itself and asks three things of it
# that a black, frozen or half-built mode cannot fake:
#
#   - the SKY: the most common colour is the night gradient (dark, blue over
#     red), not the saver's black backstop. Seen when the buffer never landed.
#   - CRYSTALS: white pixels, which only the near flakes' cores are. The far
#     dots top out well below the threshold, so this fails if the sprites were
#     never built and only the dots or nothing were drawn.
#   - MOTION: two frames apart in time differ. Seen when the tick is not
#     stepping the field (a mode left off saver_needs_paint repaints once and
#     freezes).
#
# The mode is chosen in synuirc, so the parser's name table is on the path too.
#
# Usage: saver_snowflakes.sh /path/to/synui
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
# https://github.com/velle999/SYNAPSE
set -u

SYNUI=${1:?usage: saver_snowflakes.sh /path/to/synui}

for t in wtype grim; do
    command -v "$t" >/dev/null || { echo "SKIP $t not installed"; exit 77; }
done
python3 -c 'import PIL' >/dev/null 2>&1 || { echo "SKIP python3 PIL not installed"; exit 77; }

fails=0
fail() { echo "  FAIL $*"; fails=$((fails + 1)); }
pass() { echo "  ok   $*"; }

# A developer's synui session exports SYNUI_SOCKET, and the session bus would
# let this instance contend for org.freedesktop.ScreenSaver with the real one.
unset SYNUI_SOCKET WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS

# Short private runtime dir: unix socket paths cap at 108 bytes.
TMP=$(mktemp -d /tmp/synui-snow.XXXXXX) || exit 1
chmod 700 "$TMP"
LOG="$TMP/synui.log"
printf 'screensaver = snowflakes\n' > "$TMP/synuirc"
mkdir -p "$TMP/greeterbg"

export XDG_RUNTIME_DIR="$TMP" HOME="$TMP" XDG_CONFIG_HOME="$TMP"
export SYNUI_CONFIG="$TMP/synuirc" SYNUI_GREETER_BG_DIR="$TMP/greeterbg"
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1

cleanup() {
    [ -n "${PID:-}" ] && kill -9 "$PID" 2>/dev/null
    rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

"$SYNUI" >"$LOG" 2>&1 &
PID=$!

SOCK=
i=0
while [ $i -lt 100 ]; do
    SOCK=$(sed -n 's/.*running on WAYLAND_DISPLAY=\(wayland-[0-9]*\).*/\1/p' "$LOG" | head -1)
    [ -n "$SOCK" ] && break
    kill -0 "$PID" 2>/dev/null || { echo "ABORT synui died during startup:"; tail -5 "$LOG"; exit 1; }
    sleep 0.1
    i=$((i + 1))
done
[ -n "$SOCK" ] || { echo "ABORT no Wayland socket within 10s"; exit 1; }
case "$SOCK" in
    wayland-[0-9]*) ;;
    *) echo "ABORT refusing to drive socket '$SOCK'"; exit 1 ;;
esac
export WAYLAND_DISPLAY="$SOCK"

send() { wtype "$@" || { echo "ABORT wtype could not send: $*"; exit 1; }; }

# `grep -c` prints 0 AND exits 1 on no match; assign first (see saver_keys.sh).
count_log() {
    local n
    n=$(grep -c "$1" "$LOG" 2>/dev/null) || n=0
    printf '%s' "${n:-0}"
}
wait_count() {   # wait_count <pattern> <baseline>
    local n=0
    while [ $n -lt 40 ]; do
        [ "$(count_log "$1")" -gt "$2" ] && return 0
        kill -0 "$PID" 2>/dev/null || return 1
        sleep 0.1
        n=$((n + 1))
    done
    return 1
}

echo "== snowflakes =="

base=$(count_log "saver: showing (snowflakes)")
send -M logo -k z -m logo          # Super+Z
sleep 0.5
send -k p                          # preview the configured mode
if wait_count "saver: showing (snowflakes)" "$base"; then
    pass "the mode named in synuirc is the one that comes up"
else
    fail "no 'saver: showing (snowflakes)' — parser or panel lost the mode"
    grep "saver" "$LOG" | tail -3
    exit 1
fi

sleep 1.0
grim -t ppm "$TMP/a.ppm" || { fail "grim could not take frame A"; exit 1; }
sleep 0.7
grim -t ppm "$TMP/b.ppm" || { fail "grim could not take frame B"; exit 1; }

python3 - "$TMP/a.ppm" "$TMP/b.ppm" <<'PYEOF'
import sys
from PIL import Image, ImageChops, ImageStat

a = Image.open(sys.argv[1]).convert('RGB')
b = Image.open(sys.argv[2]).convert('RGB')
bad = 0

def ok(msg):  print(f"  ok   {msg}")
def no(msg):
    global bad
    print(f"  FAIL {msg}")
    bad += 1

# The sky. Its darkest stop is about (2, 3, 9) and its lightest (8, 13, 26);
# the median pixel is sky, the flakes being a small share of the frame.
r, g, bl = ImageStat.Stat(a).median
if bl >= 6 and bl > r:
    ok(f"the night sky is behind the snow (median {r},{g},{bl})")
else:
    no(f"median pixel {r},{g},{bl} is not the night sky — black backstop or no buffer")

# Crystals: all three channels bright. Only a near flake's core gets there.
ch = a.split()
lo = ImageChops.darker(ImageChops.darker(ch[0], ch[1]), ch[2])
white = sum(lo.histogram()[181:])
if white >= 300:
    ok(f"crystals are drawn ({white} white px)")
else:
    no(f"only {white} white px — the crystal sprites did not draw")

# Motion.
d = ImageChops.difference(a.convert('L'), b.convert('L'))
moved = sum(d.histogram()[41:])
if moved >= 500:
    ok(f"the snow is falling ({moved} px changed in 0.7 s)")
else:
    no(f"only {moved} px changed between frames — the field is not stepping")

sys.exit(1 if bad else 0)
PYEOF
[ $? -eq 0 ] || fails=$((fails + 1))

# Any key still takes it down — a mode that wedged the tick would not.
dbase=$(count_log "saver: dismissed (input)")
send -k a
if wait_count "saver: dismissed (input)" "$dbase"; then
    pass "a keypress dismisses it"
else
    fail "the saver did not answer a keypress"
fi

kill -0 "$PID" 2>/dev/null || fail "synui died"

if [ "$fails" -eq 0 ]; then
    echo "PASS"
    exit 0
fi
echo "FAILED ($fails)"
exit 1
