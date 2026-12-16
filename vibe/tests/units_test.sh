#!/bin/bash
# units_test.sh — vibe's systemd units say what they mean.
#
# ⛔ WHAT THIS EXISTS TO CATCH. vibe-wake.service carried StartLimitBurst and
# StartLimitIntervalSec under [Service]. systemd rejects the second there with
# "Unknown key … ignoring" on every daemon-reload and falls back to its 10s
# default; with RestartSec=10 three starts can never land inside ten seconds,
# so a unit whose comment said "restarted, but not forever" retried forever.
# Nothing failed. The only sign was a warning in the journal.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

HERE=$(cd "$(dirname "$0")/.." && pwd)
fails=0
ok()  { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; fails=$((fails + 1)); }

echo "vibe units"
for unit in "$HERE"/systemd/*.service "$HERE"/systemd/*.socket; do
    name=$(basename "$unit")
    # The start-limit keys belong to [Unit]; anywhere else they are ignored.
    misplaced=$(awk '/^\[/{sec=$0} /^StartLimit[A-Za-z]*=/{ if (sec != "[Unit]") print sec" "$0 }' "$unit")
    [ -z "$misplaced" ] && ok "$name: start limits are [Unit] keys" \
                        || bad "$name: start limit outside [Unit]: $misplaced"
    if command -v systemd-analyze >/dev/null 2>&1; then
        unknown=$(systemd-analyze verify --user "$unit" 2>&1 | grep -i "unknown key\|unknown section")
        [ -z "$unknown" ] && ok "$name: systemd knows every key" \
                          || bad "$name: $unknown"
    else
        echo "  --    $name: systemd-analyze not installed, key check skipped"
    fi
done

# ── the upgrade hook: a RUNNING listener gets the new code, a stopped one stays off
#
# ⛔ WHAT THIS EXISTS TO CATCH. The listener started under vibe 37 kept running
# 37's code after 38 installed, wrote the old assistant.state shape, and the
# control panel's row read Off and could not be turned on. The hook must fire on
# an upgrade of either package the listener imports, and the script must only
# ever try-restart: it holds a microphone, and an update never starts one.
echo "vibe upgrade hook"
hook="$HERE/packaging/74-vibe-wake-restart.hook"
script="$HERE/packaging/vibe-wake-restart.sh"
ops=$(sed -n 's/^Operation *= *//p' "$hook" | tr '\n' ' ')
[ "$ops" = "Upgrade " ] && ok "hook: upgrade only" || bad "hook: Operation is '$ops'"
for t in vibe synapse-voice; do
    grep -qx "Target = $t" "$hook" && ok "hook: fires on $t" || bad "hook: no Target = $t"
done
exec_path=$(sed -n 's/^Exec *= *//p' "$hook")
grep -q "\"\$pkgdir$exec_path\"" "$HERE/PKGBUILD" \
    && ok "hook: Exec is where PKGBUILD installs the script" \
    || bad "hook: Exec $exec_path is not installed by PKGBUILD"
[ -x "$script" ] && ok "script is executable" || bad "script is not executable"

stub=$(mktemp -d); trap 'rm -rf "$stub"' EXIT
mkdir -p "$stub/bin" "$stub/run"
cat > "$stub/bin/systemctl" <<'STUB'
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$*" in
    list-units*) printf 'user@1000.service loaded active running User Manager for UID 1000\nuser@1001.service loaded active running User Manager for UID 1001\n' ;;
    *try-restart*) [ "$STUB_FAIL" = 1 ] && exit 1 ;;
esac
exit 0
STUB
cat > "$stub/bin/id" <<'STUB'
#!/bin/sh
[ "$1" = -nu ] && { [ "$2" = 1000 ] && echo alice || echo bob; }
STUB
chmod +x "$stub/bin/systemctl" "$stub/bin/id"

STUB_LOG="$stub/log" PATH="$stub/bin:$PATH" VIBE_SYSTEMD_RUN="$stub/run" sh "$script"
rc=$?
calls=$(grep -v '^list-units' "$stub/log")
[ $rc -eq 0 ] && ok "script exits 0" || bad "script exited $rc"
[ "$calls" = "--user -M alice@ try-restart vibe-wake.service
--user -M alice@ try-restart vibe-channel.service
--user -M alice@ try-restart vibe-hooks.service
--user -M bob@ try-restart vibe-wake.service
--user -M bob@ try-restart vibe-channel.service
--user -M bob@ try-restart vibe-hooks.service" ] \
    && ok "try-restarts every listener in every running user manager" \
    || bad "calls were: $calls"
echo "$calls" | grep -Eq '(^| )(start|restart|enable|reload-or-restart) ' \
    && bad "script can START the listener: $calls" \
    || ok "never starts, restarts or enables it"

: > "$stub/log"
STUB_LOG="$stub/log" STUB_FAIL=1 PATH="$stub/bin:$PATH" VIBE_SYSTEMD_RUN="$stub/run" sh "$script"
[ $? -eq 0 ] && ok "a failed try-restart does not fail the upgrade" \
             || bad "a failed try-restart fails the hook"

: > "$stub/log"
STUB_LOG="$stub/log" PATH="$stub/bin:$PATH" VIBE_SYSTEMD_RUN="$stub/none" sh "$script"
[ $? -eq 0 ] && [ ! -s "$stub/log" ] && ok "no running systemd (chroot): touches nothing" \
                                     || bad "chroot run called: $(cat "$stub/log")"
if command -v shellcheck >/dev/null 2>&1; then
    sc=$(shellcheck -s sh "$script" 2>&1)
    [ -z "$sc" ] && ok "script passes shellcheck" || bad "shellcheck: $sc"
fi

# ── the chat app's listener: shipped, packaged, and started by nothing else
#
# ⛔ A unit file the tarball leaves out builds a package that is missing it,
# cleanly — the .desktop/icon lesson. And only `vibe channel add` may enable it.
echo "vibe chat-app listener"
unit="$HERE/systemd/vibe-channel.service"
grep -q 'systemd/vibe-channel.service' "$HERE/mktarball.sh" \
    && [ "$(grep -c 'vibe-channel.service' "$HERE/mktarball.sh")" -ge 2 ] \
    && ok "mktarball lists and copies vibe-channel.service" \
    || bad "mktarball does not ship vibe-channel.service"
grep -q '"\$pkgdir/usr/lib/systemd/user/vibe-channel.service"' "$HERE/PKGBUILD" \
    && ok "PKGBUILD installs vibe-channel.service" \
    || bad "PKGBUILD does not install vibe-channel.service"
grep -qx 'ExecStart=/usr/bin/vibe channel serve' "$unit" \
    && ok "the unit runs vibe channel serve" || bad "ExecStart is not vibe channel serve"
grep -qx 'WantedBy=default.target' "$unit" \
    && ok "wanted by default.target, not the graphical session" \
    || bad "the unit is not WantedBy=default.target"
# An ACTION, not a word: the changelog says what `vibe channel add` enables.
grep -rnE 'systemctl[^#]*enable[^#]*vibe-channel|\.wants/vibe-channel' \
        "$HERE/PKGBUILD" "$HERE/packaging" >/dev/null 2>&1 \
    && bad "the package enables vibe-channel.service" \
    || ok "nothing in the package enables it"

# ── the webhook listener: a socket that starts it, never the package ────────
echo "vibe webhook listener"
for u in vibe-hooks.socket vibe-hooks.service; do
    [ "$(grep -c "systemd/$u\|$u" "$HERE/mktarball.sh")" -ge 2 ] \
        && ok "mktarball lists and copies $u" || bad "mktarball does not ship $u"
    grep -q "\"\$pkgdir/usr/lib/systemd/user/$u\"" "$HERE/PKGBUILD" \
        && ok "PKGBUILD installs $u" || bad "PKGBUILD does not install $u"
done
grep -qx 'ListenStream=127.0.0.1:8737' "$HERE/systemd/vibe-hooks.socket" \
    && ok "the socket listens on the loopback only" \
    || bad "the socket does not listen on 127.0.0.1:8737 alone"
[ "$(grep -c '^ListenStream=' "$HERE/systemd/vibe-hooks.socket")" -eq 1 ] \
    && ok "…and on nothing else" || bad "the socket has more than one ListenStream"
grep -qx 'ExecStart=/usr/bin/vibe hook serve' "$HERE/systemd/vibe-hooks.service" \
    && ok "the service runs vibe hook serve" || bad "ExecStart is not vibe hook serve"
grep -q '^\[Install\]' "$HERE/systemd/vibe-hooks.service" \
    && bad "the service has an [Install] — only the socket starts it" \
    || ok "only the socket starts the service"
grep -rnE 'systemctl[^#]*enable[^#]*vibe-hooks|\.wants/vibe-hooks' \
        "$HERE/PKGBUILD" "$HERE/packaging" >/dev/null 2>&1 \
    && bad "the package enables vibe-hooks" \
    || ok "nothing in the package enables it"

[ "$fails" -eq 0 ] && { echo "all unit checks passed"; exit 0; }
echo "$fails unit check(s) failed"; exit 1
