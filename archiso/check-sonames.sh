#!/usr/bin/env bash
# check-sonames.sh — every library our packages link is the one the image has.
#
# Usage:
#   ./archiso/check-sonames.sh <iso> [local-repo-dir]
#
# Exit: 0 every library resolves, 1 one or more do not, 2 could not check.
#
# build.sh compiles every component with makepkg on THIS host, against the
# host's libraries, and mkarchiso then fills the image from the CURRENT mirror.
# When the host is behind and Arch has moved a library's soname in between, the
# two disagree, and nothing else in the build notices. The first 1.0.3 build:
# Arch moved libdisplay-info to 0.4.0 (libdisplay-info.so.3 -> .so.4) on
# 2026-12-19, the host had last upgraded on the 17th, synui linked .so.3 and the
# image carried only .so.4. synui did not start, live or installed, so there was
# no desktop and no greeter. Its dependency is the bare name libdisplay-info,
# which 0.4.0 still satisfies, so pacstrap and the pkglist were both content.
#
# It reads the image itself (the squashfs file list through xorriso and
# unsquashfs: no mount, no root), so it can be run on any built ISO:
#
#   * a package INSTALLED on the live image (in arch/pkglist.x86_64.txt at the
#     same version): every soname each of its ELF files needs must be in the
#     image.
#   * a package only in the image's local repo, which syn-install puts on the
#     target with its dependencies from the mirror: a soname the image carries
#     under ANOTHER version is the same break, because the target gets that
#     library from the same mirror. That is syn-update's relink signature (a
#     needed soname missing while a different version is installed). A library
#     the image lacks altogether arrives as a dependency at install time
#     (syn-remote's gtk-vnc, synapse-llama-cuda's CUDA runtime) and passes.
#
# A library one of our own packages ships counts as present for all of them.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later

set -uo pipefail
export LC_ALL=C   # readelf's and unsquashfs's own words are translated

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
iso=${1:-}
repo=${2:-$here/airootfs/local-repo}

cant() { printf 'check-sonames: cannot check: %s\n' "$*" >&2; exit 2; }

[ -n "$iso" ] || { echo "Usage: $0 <iso> [local-repo-dir]" >&2; exit 2; }
[ -f "$iso" ] || cant "no ISO at $iso"
[ -d "$repo" ] || cant "no local repo at $repo"
for t in xorriso unsquashfs bsdtar readelf; do
    command -v "$t" >/dev/null || cant "$t is not installed"
done

T=$(mktemp -d "${TMPDIR:-/tmp}/check-sonames.XXXXXX") || cant "mktemp failed"
trap 'rm -rf "$T"' EXIT

# ── Where the squashfs starts ──────────────────────────────────
# ISO 9660 stores a file over 4 GiB as several extents; xorriso writes them back
# to back. The offset of the first is the squashfs's offset only if they are
# contiguous, so that is checked rather than assumed.
sfs=/arch/x86_64/airootfs.sfs
xorriso -indev "$iso" -find "$sfs" -exec report_lba -- 2>/dev/null |
    awk -F, '/^File data lba:/ { s = $2; n = $3; gsub(/[^0-9]/, "", s);
                                 gsub(/[^0-9]/, "", n); print s, n }' > "$T/extents"
[ -s "$T/extents" ] || cant "$sfs is not in $iso"
off=$(awk 'NR == 1 { first = $1 }
           NR > 1 && $1 != next_start { bad = 1 }
           { next_start = $1 + $2 }
           END { if (bad) print "gap"; else print first * 2048 }' "$T/extents")
[ "$off" != gap ] || cant "$sfs is not stored contiguously in $iso"

unsquashfs -o "$off" -lc -d '' "$iso" > "$T/paths" 2> "$T/unsquashfs.err" ||
    cant "unsquashfs could not list $sfs: $(head -n 3 "$T/unsquashfs.err")"
[ -s "$T/paths" ] || cant "$sfs lists no files"
awk -F/ '{ print $NF }' "$T/paths" | sort -u > "$T/image-names"

# ── The packages are the ones this image was built from ────────
# Checking a local repo that was rebuilt since would answer for other binaries.
sed -n 's#^/local-repo/\([^/]*\.pkg\.tar\.zst\)$#\1#p' "$T/paths" | sort > "$T/iso-repo"
(cd "$repo" && ls -1 -- *.pkg.tar.zst 2>/dev/null) | sort > "$T/our-repo"
[ -s "$T/our-repo" ] || cant "no packages in $repo"
if ! cmp -s "$T/iso-repo" "$T/our-repo"; then
    diff "$T/iso-repo" "$T/our-repo" | sed -n 's/^</  only in the image:/p; s/^>/  only in the repo: /p' | head -n 8 >&2
    cant "$repo is not the local repo $iso was built from"
fi

bsdtar -xOf "$iso" arch/pkglist.x86_64.txt > "$T/pkglist" 2>/dev/null ||
    cant "arch/pkglist.x86_64.txt is not in $iso"

# ── What each of our ELF files needs ───────────────────────────
: > "$T/needs"; : > "$T/repo-names"
pkgs=0 live=0 elves=0
for pkg in "$repo"/*.pkg.tar.zst; do
    info=$(bsdtar -xOf "$pkg" .PKGINFO 2>/dev/null) || cant "cannot read ${pkg##*/}"
    name=$(sed -n 's/^pkgname = //p' <<<"$info")
    ver=$(sed -n 's/^pkgver = //p' <<<"$info")
    [ -n "$name" ] && [ -n "$ver" ] || cant "${pkg##*/} has no pkgname/pkgver"
    x="$T/x"; rm -rf "$x"; mkdir "$x"
    bsdtar -xf "$pkg" -C "$x" --exclude '.*' 2>/dev/null || cant "cannot unpack ${pkg##*/}"
    (cd "$x" && find . \( -type f -o -type l \) -printf '%f\n') >> "$T/repo-names"
    case $name in *-debug) continue ;; esac   # separated symbols, never loaded
    pkgs=$((pkgs + 1))
    where=repo
    if grep -qxF -- "$name $ver" "$T/pkglist"; then where=live; live=$((live + 1)); fi
    while IFS= read -r -d '' f; do
        # The ELF magic, read with a builtin: no process per file.
        IFS= read -r -n4 magic < "$f" 2>/dev/null || continue
        [ "$magic" = $'\x7fELF' ] || continue
        elves=$((elves + 1))
        readelf -d -W -- "$f" 2>/dev/null |
            sed -n 's/.*(NEEDED)[^[]*\[\(.*\)\]$/\1/p' |
            while IFS= read -r so; do
                printf '%s\t%s\t%s\t%s\n' "$where" "$name" "${f#"$x"/}" "${so##*/}"
            done >> "$T/needs"
    done < <(find "$x" -type f -print0)
done
sort -u -o "$T/repo-names" "$T/repo-names"

# ── Every soname: present, or arriving as a dependency ─────────
awk -F'\t' -v names="$T/image-names" -v own="$T/repo-names" -v counts="$T/counts" '
    function family(s) { sub(/\.so(\..*)?$/, "", s); return s }
    BEGIN {
        while ((getline n < names) > 0) {
            have[n] = 1
            if (n ~ /\.so(\.|$)/) sib[family(n)] = sib[family(n)] " " n
        }
        while ((getline n < own) > 0) have[n] = 1
    }
    { checked++ }
    $4 in have { next }
    {
        f = family($4); s = sib[f]
        if ($1 == "live")
            printf "  %s: /%s needs %s; the image has%s\n", $2, $3, $4, (s == "" ? " no " f : s)
        else if (s != "")
            printf "  %s (installer): /%s needs %s; the image, and so the target, has%s\n", $2, $3, $4, s
        else
            deps++
    }
    END { printf "%d %d\n", checked, deps > counts }
' "$T/needs" > "$T/broken" || cant "the soname table could not be read"
read -r checked deps < "$T/counts"
seen="$checked needed libraries of $elves ELF files in $pkgs packages ($live installed on the live image)"

if [ -s "$T/broken" ]; then
    echo "check-sonames: our packages need libraries this image does not carry:"
    cat "$T/broken"
    echo "check-sonames: $(wc -l < "$T/broken") of $seen do not resolve"
    exit 1
fi
echo "check-sonames: ok — $seen all resolve; $deps come from dependencies at install time"
exit 0
