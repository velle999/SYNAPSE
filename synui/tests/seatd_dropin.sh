#!/usr/bin/env bash
#
# seatd_dropin.sh — seatd may write its socket into /run.
#
# Arch's seatd.service sets ProtectSystem=strict and binds /run/seatd.sock.
# systemd 262.3 mounts /run read-only under strict, so without our drop-in seatd
# never starts, and synui has neither a greeter nor a desktop. What is checked
# is what has to be true for the drop-in to work: the setting is in [Service],
# it names /run, and the package installs it where systemd reads it for seatd.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
D="$HERE/../systemd/seatd.service.d/synui-run.conf"
P="$HERE/../PKGBUILD"
fail=0
ok()  { printf '  ok    %s\n' "$1"; }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=1; }

[ -r "$D" ] || { bad "the drop-in is missing: $D"; exit 1; }

got=$(awk '/^\[/{s=$0} s=="[Service]" && /^ReadWritePaths=/{sub(/^[^=]*=/,""); print}' "$D")
[ "$got" = /run ] && ok "[Service] ReadWritePaths=/run" ||
    bad "[Service] ReadWritePaths is '$got', expected /run"

# The PKGBUILD is not in the source tarball, so a package build has none to read.
if [ -r "$P" ]; then
    grep -qF '"$pkgdir/usr/lib/systemd/system/seatd.service.d/synui-run.conf"' "$P" &&
        ok "the package installs it for seatd.service" ||
        bad "PKGBUILD does not install the drop-in"
else
    echo "  --    no PKGBUILD here, the install line was not checked"
fi
exit "$fail"
