#!/bin/sh
# pointer_lock_toggle.sh — the mouse lock override, through the real socket.
#
# `synctl pointer lock [on|off|toggle]` is the CLI half of the bar's mouse
# button: off, no client's pointer lock or confine is enforced and game mode
# does not hold the mouse on the game's screen, with the game still focused.
# What it does to motion is proven where the code is — pointer_confine_test
# (a client's lock and confine) and game_confine_test (game mode's own) drive
# constraints.c and game.c directly. This proves the wiring a person reaches it
# by: the verb, its answer, the report the bar reads, and that every start is
# on, since a lock left off across a restart would read as games no longer
# holding the mouse at all.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
# https://github.com/velle999/SYNAPSE

set -u

TESTDIR=$(dirname "$0")
export LSAN_OPTIONS="suppressions=$TESTDIR/lsan.supp:print_suppressions=0"
export ASAN_OPTIONS="protect_shadow_gap=0:fast_unwind_on_malloc=0:halt_on_error=1:abort_on_error=1:print_summary=1"

SYNUI=${1:?usage: pointer_lock_toggle.sh synui synctl}
SYNCTL=${2:?usage: pointer_lock_toggle.sh synui synctl}

pass=0; fails=0
ok()    { pass=$((pass + 1)); echo "  ok    $1"; }
bad()   { fails=$((fails + 1)); echo "  FAIL  $1"; }
check() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1: expected [$2] got [$3]"; fi; }

cleanup() {
    [ -n "${SYNUI_PID:-}" ] && kill -9 "$SYNUI_PID" 2>/dev/null
    SYNUI_PID=
    [ -n "${TMP:-}" ] && rm -rf "$TMP"
}
trap cleanup INT TERM

if ! ls /dev/dri/renderD* >/dev/null 2>&1; then
    echo "SKIP: no DRM render node — synui's fx_renderer is GLES2/DMA-BUF only."
    exit 77
fi

unset WAYLAND_DISPLAY WAYLAND_SOCKET DISPLAY SYNUI_SOCKET
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_HEADLESS_OUTPUTS=1

TMP=$(mktemp -d /tmp/synui-ptrlock.XXXXXX) || exit 1
chmod 700 "$TMP"
LOG="$TMP/synui.log"
export XDG_RUNTIME_DIR="$TMP" HOME="$TMP" XDG_CONFIG_HOME="$TMP"
export SYNUI_CONFIG="$TMP/synuirc" SYNUI_WINDOWS="$TMP/windows.conf"
printf 'animation_ms = 0\nwelcome_at_startup = off\n' > "$SYNUI_CONFIG"

start() {
    "$SYNUI" -d >>"$LOG" 2>&1 &
    SYNUI_PID=$!
    SOCK=
    i=0
    while [ $i -lt 100 ]; do
        for c in "$TMP"/wayland-*; do
            case "$c" in *.lock) continue;; esac
            [ -S "$c" ] && SOCK=$(basename "$c") && break
        done
        [ -n "$SOCK" ] && [ -S "$TMP/synui-$SOCK.sock" ] && break
        kill -0 "$SYNUI_PID" 2>/dev/null || { echo "FAIL: synui exited during startup"; tail -30 "$LOG"; cleanup; exit 1; }
        i=$((i + 1)); sleep 0.1
    done
    [ -n "$SOCK" ] || { echo "FAIL: no wayland socket after 10s"; cleanup; exit 1; }
    CTLSOCK="$TMP/synui-$SOCK.sock"
}
stop() {
    kill "$SYNUI_PID" 2>/dev/null
    i=0
    while kill -0 "$SYNUI_PID" 2>/dev/null && [ $i -lt 50 ]; do i=$((i + 1)); sleep 0.1; done
    kill -9 "$SYNUI_PID" 2>/dev/null
    SYNUI_PID=
    rm -f "$TMP"/wayland-* "$TMP"/synui-*.sock
}

synctl()  { SYNUI_SOCKET="$CTLSOCK" "$SYNCTL" "$@" 2>/dev/null; }
reported(){ synctl pointer | sed -n 's/.*"lock":\(true\|false\).*/\1/p'; }

start

echo "a fresh session holds the mouse as it always has"
check "synctl pointer lock"            '{"lock":true}'  "$(synctl pointer lock)"
check "…and the pointer report agrees" "true"           "$(reported)"

echo "off frees it, and the report the bar reads says so"
check "pointer lock off"               '{"lock":false}' "$(synctl pointer lock off)"
check "…the pointer report"            "false"          "$(reported)"
check "…asking again changes nothing"  '{"lock":false}' "$(synctl pointer lock)"
check "…off twice is still off"        '{"lock":false}' "$(synctl pointer lock off)"
check "…and it is in the log"          "1" \
      "$(grep -c 'mouse lock OFF' "$LOG")"

echo "toggle is the bar button"
check "toggle from off"                '{"lock":true}'  "$(synctl pointer lock toggle)"
check "toggle from on"                 '{"lock":false}' "$(synctl pointer lock toggle)"
check "on"                             '{"lock":true}'  "$(synctl pointer lock on)"
check "…the pointer report"            "true"           "$(reported)"

echo "a word it does not know changes nothing"
case "$(synctl pointer lock sideways)" in
    error:*) ok "an unknown argument is an error" ;;
    *)       bad "an unknown argument was accepted" ;;
esac
check "…and the lock is untouched"     "true"           "$(reported)"

echo "every start is on"
synctl pointer lock off >/dev/null
stop
start
check "off before a restart is on after it" "true" "$(reported)"

cleanup
echo "$pass passed, $fails failed"
[ "$fails" -eq 0 ]
