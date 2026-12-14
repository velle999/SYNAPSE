#!/bin/sh
# limine-terminal-migrate — correct the TERMINAL line an earlier syn-install
# wrote into /etc/limine-snapper-sync.conf. Run by syn-update.install on every
# install and upgrade.
#
#   limine-terminal-migrate [TARGET]
#     TARGET   default /etc/limine-snapper-sync.conf
#
# ⛔ WHY THIS EXISTS. syn-install appends a marker comment and a TERMINAL line
# to that file on limine + snapshots installs, so the snapshot-restore menu item
# opens SynapseOS's terminal instead of upstream's first find, foot. Up to
# syn-install 128 the line carried the exec flag, TERMINAL="syntty -e" (and
# before 2026-08-14 TERMINAL="kitty -e"). limine-snapper-restore runs
# `command -v "$TERMINAL"` on the WHOLE value and appends TERMINAL_ARG (default
# "-e") itself, so no such command was found and every one of those installs
# opened foot. syn-install 129 writes TERMINAL=syntty; this moves machines that
# are already installed. syntty is a dependency of syn-update, so the command
# it names is present wherever this runs.
#
# ⛔ ONLY THE EXACT PAIR AN INSTALLER WROTE: our marker line immediately followed
# by the TERMINAL line written under it. A TERMINAL the user changed, one
# without our marker, or a line between the two is theirs and is left alone, as
# is every other line of the file.
#
# Never fails: it runs inside a package transaction, and a config it could not
# rewrite is no reason to fail an upgrade.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later

target=${1:-/etc/limine-snapper-sync.conf}
[ -f "$target" ] || exit 0

# Beside the target, so the rename is atomic.
tmp=$(mktemp "$target.XXXXXX") || exit 0

# awk exits 0 only when it replaced a pair; 3 means nothing to do, and anything
# else (an unreadable file) is treated the same way.
if awk '
    BEGIN {
        want_mark = "# SynapseOS: syntty is the default terminal; upstream probes foot first."
        want_line = "TERMINAL=syntty"
        old["# SynapseOS: syntty is the default terminal; upstream probes foot first."] = "TERMINAL=\"syntty -e\""
        old["# SynapseOS: kitty is the default terminal; upstream probes foot first."]  = "TERMINAL=\"kitty -e\""
        held = ""; n = 0
    }
    held != "" {
        if ($0 == old[held]) { print want_mark; print want_line; n++; held = ""; next }
        print held; held = ""
    }
    ($0 in old) { held = $0; next }
    { print }
    END { if (held != "") print held; exit (n ? 0 : 3) }
' "$target" > "$tmp" 2>/dev/null \
   && chmod 644 "$tmp" && mv -f "$tmp" "$target"; then
    echo ">>> syn-update: $target now says TERMINAL=syntty; the earlier line named no command, so snapshot restore opened foot."
else
    rm -f "$tmp"
fi
exit 0
