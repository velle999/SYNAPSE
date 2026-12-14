#!/bin/sh
# secfeed_idle_drain.sh — synui takes synguard's verdicts while it draws nothing.
#
# secfeed.c's thread hands each verdict to the main thread over a pipe. Until
# 655 the main thread read that pipe only in the frame handler, so a compositor
# drawing no frames (every output off, or simply idle) read nothing: 409 records
# filled the pipe, the thread blocked in write(), the socket backed up behind
# it, and synguard dropped synui as a subscriber (synguard/src/secfeed.c). The
# verdicts of that whole stretch were lost, and the feed came back only on
# reconnect. Now the read end is an event-loop fd source, as synapd_mon.c's is.
#
# A stand-in synguard (SYNUI_SECFEED_SOCKET) waits until this synui is idle and
# sends 4000 records, about 600 KB: far more than the pipe (64 KB) and the
# socket buffer hold together, so it gets them all out only if synui is reading.
# pid 1 is no window's, so no border changes.
#
# Usage: secfeed_idle_drain.sh /path/to/synui

set -u

SYNUI=${1:?usage: secfeed_idle_drain.sh /path/to/synui}

if ! ls /dev/dri/renderD* >/dev/null 2>&1; then
    echo "SKIP: no DRM render node (/dev/dri/renderD*); see smoke.sh."
    exit 77
fi

TMP=$(mktemp -d /tmp/synui-secidle.XXXXXX) || exit 1
chmod 700 "$TMP"
LOG=$TMP/synui.log
SYNUI_PID=
FAKE_PID=

cleanup() {
    [ -n "$SYNUI_PID" ] && kill -9 "$SYNUI_PID" 2>/dev/null
    [ -n "$FAKE_PID" ] && kill -9 "$FAKE_PID" 2>/dev/null
    rm -rf "$TMP"
}
fail() { echo "FAIL: $*" >&2; tail -20 "$LOG" >&2; cleanup; exit 1; }
trap 'cleanup; exit 1' INT TERM

printf 'welcome_at_startup = off\n' > "$TMP/synuirc"
export XDG_RUNTIME_DIR="$TMP" HOME="$TMP" XDG_CONFIG_HOME="$TMP"
export SYNUI_CONFIG="$TMP/synuirc"
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1
export SYNUI_SECFEED_SOCKET="$TMP/synguard.sock"
# Not the session's bus: with XDG_RUNTIME_DIR private, there is none to find.
unset DBUS_SESSION_BUS_ADDRESS

COUNT=4000
python3 - "$SYNUI_SECFEED_SOCKET" "$TMP/go" "$TMP/sent" "$COUNT" <<'PY' &
import os, socket, struct, sys, time
sock, go, sent_file, count = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
srv = socket.socket(socket.AF_UNIX)
srv.bind(sock)
srv.listen(1)
c, _ = srv.accept()
while not os.path.exists(go):
    time.sleep(0.05)
rec = struct.pack("<IIIIii16s112s", 0x53474656, 1, 1, 0, 2, 1,
                  b"fake", b"secfeed_idle_drain.sh")
sent = 0
c.settimeout(5)     # a reader that keeps up never makes one send wait 5 s
try:
    for _ in range(count):
        c.sendall(rec)
        sent += 1
except OSError:
    pass            # synui stopped reading: the buffers are full
with open(sent_file + ".tmp", "w") as f:
    f.write("%d\n" % sent)
os.rename(sent_file + ".tmp", sent_file)
c.settimeout(None)
try:
    c.recv(1)       # hold the connection until synui closes it
except OSError:
    pass
PY
FAKE_PID=$!

"$SYNUI" >"$LOG" 2>&1 &
SYNUI_PID=$!

i=0
while ! grep -q "subscribed to synguard verdict feed" "$LOG"; do
    [ $i -ge 150 ] && fail "synui never subscribed to the stand-in feed"
    kill -0 "$SYNUI_PID" 2>/dev/null || fail "synui died during startup"
    sleep 0.1
    i=$((i + 1))
done

# Idle first: the burst has to arrive when no frames are being drawn.
sleep 2
: > "$TMP/go"

i=0
while [ ! -f "$TMP/sent" ]; do
    [ $i -ge 300 ] && fail "the stand-in never finished sending"
    sleep 0.1
    i=$((i + 1))
done
sent=$(cat "$TMP/sent")
kill -0 "$SYNUI_PID" 2>/dev/null || fail "synui died taking the burst"
[ "$sent" = "$COUNT" ] \
    || fail "an idle synui took $sent of $COUNT verdicts, then stopped reading (the feed is drained only on frames)"
echo "ok 1 - an idle synui takes all $COUNT verdicts"

# And nothing is left waiting: the feed thread is not parked on the pipe.
sleep 0.5
if grep -qs pipe_write /proc/"$SYNUI_PID"/task/*/wchan; then
    fail "a synui thread is blocked writing the hand-off pipe"
fi
echo "ok 2 - no synui thread is blocked on the hand-off pipe"

kill -TERM "$SYNUI_PID"
i=0
while kill -0 "$SYNUI_PID" 2>/dev/null; do
    [ $i -ge 100 ] && fail "synui did not exit within 10s of SIGTERM"
    sleep 0.1
    i=$((i + 1))
done
wait "$SYNUI_PID"
rc=$?
SYNUI_PID=
[ "$rc" -eq 0 ] || fail "synui exited $rc (expected 0)"
if grep -qE "(ERROR|SUMMARY): (Address|Leak)Sanitizer" "$LOG"; then
    fail "sanitizer error"
fi
echo "ok 3 - SIGTERM ends it, exit 0"

cleanup
exit 0
