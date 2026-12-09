#!/bin/sh
# mirrorlist-migrate — replace an UNEDITED earlier SynapseOS mirrorlist with
# the current default. Run by syn-update.install on every install and upgrade.
#
#   mirrorlist-migrate [TARGET] [CURRENT]
#     TARGET   default /etc/pacman.d/mirrorlist
#     CURRENT  default /usr/share/syn-update/mirrorlist
#
# ⛔ WHY THIS EXISTS. /etc/pacman.d/mirrorlist is written once, by syn-install
# (and by the ISO for its live session), and nothing ever rewrote it. The list
# shipped from 2026-03 to 2026-12 had three servers, and by 2026-12 only the
# first was useful: mirror.rackspace.com resolves by region, and from some
# regions it reached a node that stopped syncing on 2026-10-25, so it answered
# 404 for everything newer; mirrors.kernel.org redirected to a host that was
# slow enough to time out. A machine in those regions had one working mirror,
# and changing the installer fixes none that are already installed.
#
# ⛔ ONLY A FILE THAT IS EXACTLY AN EARLIER DEFAULT. The file belongs to
# pacman-mirrorlist and is the user's to edit; one that differs from every
# default below by so much as a comment is theirs and is left alone. Every box
# checked before this shipped (two installs and the ISO) held the 2026-03 list
# byte for byte.
#
# When the default changes again, add the list being replaced as another
# old_* below, so machines still on it are moved too.
#
# Never fails: it runs inside a package transaction, and a mirrorlist it could
# not rewrite is no reason to fail an upgrade.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later

target=${1:-/etc/pacman.d/mirrorlist}
current=${2:-/usr/share/syn-update/mirrorlist}

# The default written by syn-install and archiso/build.sh from 2026-03 to
# 2026-12. Single quotes: $repo and $arch are pacman's, not the shell's.
old_2026_03='Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch
Server = https://mirror.rackspace.com/archlinux/$repo/os/$arch
Server = https://mirrors.kernel.org/archlinux/$repo/os/$arch'

[ -f "$target" ] || exit 0
[ -f "$current" ] || exit 0

# $(cat) drops trailing newlines on both sides of the comparison; anything
# else, a comment, a blank line between servers, a server added, is an edit.
have=$(cat "$target") || exit 0
[ "$have" = "$(cat "$current")" ] && exit 0
[ "$have" = "$old_2026_03" ] || exit 0

# Beside the target, so the rename is atomic: a reader sees the old list or the
# new one, never half of either.
tmp=$(mktemp "$target.XXXXXX") || exit 0
if cat "$current" > "$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$target"; then
    n=$(grep -c '^[[:space:]]*Server[[:space:]]*=' "$target")
    echo ">>> syn-update: $target now lists $n Arch mirrors, replacing the earlier SynapseOS default, two of whose three had stopped serving current packages."
else
    rm -f "$tmp"
fi
exit 0
