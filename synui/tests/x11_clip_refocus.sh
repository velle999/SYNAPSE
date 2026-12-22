#!/bin/sh
# x11_clip_refocus.sh — copy in a Wayland window, switch to a Windows app, paste.
#
# wlroots refuses every X11 clipboard read while no X11 window is focused, and
# Wine only ever reads at the moment the clipboard changes. Copying in a Wayland
# window is by definition a moment when Wine is not focused, so its one read was
# refused and Ctrl+V in any Windows app did nothing. Found with Wine's Notepad
# on a 1.0.3 test install.
#
# The refusal itself is not the bug and is asserted below: an X11 client in the
# background must NOT be able to read what was copied. What has to happen is a
# second announcement once an X11 window takes the focus.
#
# Usage: x11_clip_refocus.sh /path/to/synui /path/to/x11_clip_listener \
#            /path/to/stubborn_client /path/to/synctl
# Skips (77) without a DRM render node, Xwayland or wl-copy.

set -u

TESTDIR=$(dirname "$0")
export LSAN_OPTIONS="suppressions=$TESTDIR/lsan.supp:print_suppressions=0"
export ASAN_OPTIONS="protect_shadow_gap=0:fast_unwind_on_malloc=0:halt_on_error=1:abort_on_error=1:print_summary=1"

USAGE="usage: x11_clip_refocus.sh synui x11_clip_listener stubborn_client synctl"
SYNUI=${1:?$USAGE}
LISTENER=${2:?$USAGE}
WLWIN=${3:?$USAGE}
SYNCTL=${4:?$USAGE}

cleanup() {
    for p in "${COPY_PID:-}" "${WL_PID:-}" "${X_PID:-}" "${SYNUI_PID:-}"; do
        [ -n "$p" ] && kill -9 "$p" 2>/dev/null
    done
    [ -n "${TMP:-}" ] && rm -rf "$TMP"
}
fail() {
    echo "FAIL: $*" >&2
    [ -n "${TMP:-}" ] && { echo "--- listener:"; cat "$TMP/x.out"; echo "--- synui:"; tail -30 "$LOG"; } >&2 2>/dev/null
    cleanup; exit 1
}
trap 'cleanup; exit 1' INT TERM

ls /dev/dri/renderD* >/dev/null 2>&1 || {
    echo "SKIP: no DRM render node — synui's fx_renderer is GLES2/DMA-BUF only."; exit 77; }
command -v Xwayland >/dev/null 2>&1 || { echo "SKIP: Xwayland not installed"; exit 77; }
command -v wl-copy  >/dev/null 2>&1 || { echo "SKIP: wl-clipboard not installed"; exit 77; }

TMP=$(mktemp -d /tmp/synui-clipfocus.XXXXXX) || exit 1
chmod 700 "$TMP"
LOG="$TMP/synui.log"
: > "$TMP/x.out"

export XDG_RUNTIME_DIR="$TMP" HOME="$TMP" XDG_CONFIG_HOME="$TMP"
export SYNUI_CONFIG="$TMP/synuirc" SYNUI_WINDOWS="$TMP/windows.conf"
export SYNUI_GREETER_BG_DIR="$TMP/greeter"
printf 'welcome_at_startup = off\n' > "$SYNUI_CONFIG"
: > "$SYNUI_WINDOWS"

export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_HEADLESS_OUTPUTS=1
unset WAYLAND_DISPLAY WAYLAND_SOCKET DISPLAY SYNUI_SOCKET

# until SECONDS*10 COMMAND... — poll, a tenth of a second at a time.
until_ok() {
    n=$1; shift
    while [ "$n" -gt 0 ]; do
        "$@" && return 0
        n=$((n - 1)); sleep 0.1
    done
    return 1
}

"$SYNUI" -d >"$LOG" 2>&1 &
SYNUI_PID=$!

find_sock() {
    for c in "$TMP"/wayland-*; do
        case "$c" in *.lock) continue;; esac
        [ -S "$c" ] && SOCK=$(basename "$c") && return 0
    done
    return 1
}
until_ok 100 find_sock || fail "no wayland socket after 10s"
export WAYLAND_DISPLAY="$SOCK"
synctl() { SYNUI_SOCKET="$TMP/synui-$SOCK.sock" "$SYNCTL" "$@" 2>/dev/null; }

find_display() {
    D=$(command grep -ao 'DISPLAY=:[0-9]*' "$LOG" | head -1 | cut -d= -f2)
    [ -n "$D" ]
}
until_ok 100 find_display || fail "Xwayland never announced a DISPLAY"
export DISPLAY="$D"

focused_x11() {   # focused_x11 true|false — is the focused window an X11 one?
    synctl clients | tr '{' '\n' | grep '"focused":true' | grep -q "\"xwayland\":$1"
}
heard() { grep -qx "$1" "$TMP/x.out"; }

"$LISTENER" >"$TMP/x.out" 2>&1 &
X_PID=$!
until_ok 100 focused_x11 true || fail "the X11 window never took the focus"

"$WLWIN" 1 60 >/dev/null 2>&1 &
WL_PID=$!
until_ok 50 focused_x11 false || fail "the Wayland window never took the focus"

wl-copy --foreground copied-in-wayland &
COPY_PID=$!
until_ok 50 heard refused || fail "the background read was not refused.
      Either an unfocused X11 client can read the clipboard, or this rig no
      longer reproduces the moment the bug lives in."
heard "text copied-in-wayland" && fail "an unfocused X11 client read the clipboard"

synctl dispatch focus_next >/dev/null
until_ok 50 focused_x11 true || fail "focus_next did not return to the X11 window"
until_ok 50 heard "text copied-in-wayland" || fail \
    "the X11 window has the focus and was never offered the clipboard again:
      Ctrl+V in a Wine app pastes nothing after a copy in a Wayland window"

kill -0 "$SYNUI_PID" 2>/dev/null || fail "synui died"
echo "PASS: a copy made in a Wayland window reaches an X11 client that only listens"
cleanup
exit 0
