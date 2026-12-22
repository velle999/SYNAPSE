#!/usr/bin/env bash
#
# sandbox_test.sh — synapd's unit lets it write the synapse_kmod sysfs files.
#
# ProtectKernelTunables= mounts /sys read-only from systemd 262.3 on, and synapd
# writes /sys/kernel/synapse/{ai_hints,status}. The unit has to name /sys/kernel
# itself: an exception on /sys/kernel/synapse is lost when the module is
# reloaded, because the reload recreates that directory.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

U="$(cd "$(dirname "$0")" && pwd)/../systemd/synapd.service"
[ -r "$U" ] || { echo "  FAIL  no unit at $U" >&2; exit 1; }

key() { awk -v k="$1" '/^\[/{s=$0} s=="[Service]" && index($0,k"=")==1{sub(/^[^=]*=/,""); print}' "$U"; }

case "$(key ProtectKernelTunables)" in
    true|yes|on|1) ;;
    *) echo "  ok    ProtectKernelTunables is off, /sys stays writable"; exit 0 ;;
esac

if key ReadWritePaths | tr ' ' '\n' | grep -qxE -- '/sys(/kernel)?'; then
    echo "  ok    ReadWritePaths covers /sys/kernel"
else
    echo "  FAIL  ProtectKernelTunables is on and ReadWritePaths does not name /sys/kernel" >&2
    exit 1
fi
