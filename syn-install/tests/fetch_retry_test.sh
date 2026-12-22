#!/usr/bin/env bash
# fetch_retry_test.sh — one failed download does not end an install.
#
# libalpm asks for a package's .sig only from the mirror that served the
# package, so a single failed request ends the whole transaction. pacstrap runs
# through fetch_retry for that reason. Its behaviour is driven here through the
# SYN_INSTALL_SOURCE_ONLY seam with a stand-in command and a stand-in network.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

here=$(cd "$(dirname "$0")" && pwd)
script="$here/../syn-install.sh"
fails=0
check() {  # check <description> <expected> <actual>
    if [ "$2" = "$3" ]; then printf '  ok    %s\n' "$1"
    else printf '  FAIL  %s — expected [%s], got [%s]\n' "$1" "$2" "$3"; fails=$((fails + 1)); fi
}

# shellcheck disable=SC1090
SYN_INSTALL_SOURCE_ONLY=1 . "$script"

calls=0 good_on=1 net_checks=0 net_up_on=1 args=""
step_cmd() { calls=$((calls + 1)); args="$#:$*"; [ "$calls" -ge "$good_on" ]; }
have_net() { net_checks=$((net_checks + 1)); [ "$net_checks" -ge "$net_up_on" ]; }
sleep() { :; }
run() { calls=0 net_checks=0 good_on=$1 net_up_on=$2; fetch_retry step_cmd a "b c" >/dev/null; rc=$?; }

echo "=== fetch_retry ==="
run 1 1; check "a step that works runs once"           "0 1" "$rc $calls"
check "arguments arrive unsplit"                       "2:a b c" "$args"
run 2 1; check "one failure is retried"                "0 2" "$rc $calls"
run 3 1; check "so is a second"                        "0 3" "$rc $calls"
run 9 1; check "it stops after three and says it failed" "1 3" "$rc $calls"
run 2 4; check "it waits for the network to come back" "0 2 4" "$rc $calls $net_checks"
run 2 99; check "and tries anyway if it does not"      "0 2 5" "$rc $calls $net_checks"

echo ""
echo "=== the fatal download steps go through it ==="
check "pacstrap" 1 "$(grep -cE '^fetch_retry pacstrap /mnt' "$script")"
check "no bare pacstrap is left" 0 "$(grep -cE '^[[:space:]]*pacstrap ' "$script")"
check "the NVIDIA driver" 1 \
    "$(grep -A1 'fetch_retry arch-chroot /mnt pacman -S --noconfirm --needed' "$script" | grep -c 'NVIDIA_PKG')"

echo ""
[ "$fails" -eq 0 ] && { echo "all passed"; exit 0; }
echo "$fails failed"; exit 1
