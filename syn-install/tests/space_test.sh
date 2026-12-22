#!/usr/bin/env bash
# space_test.sh — the installer says when a selection does not fit, and does not
# leave its own downloads on the new disk.
#
# On 2026-12-22 the Full preset filled a 20 GB disk. 4.4 GB of it was the package
# cache, nothing had warned, and the new account could not write to its own home.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

here=$(cd "$(dirname "$0")" && pwd)
script="$here/../syn-install.sh"
gui="$here/../syn-install-gui.qml"
fails=0
check() {  # check <description> <expected> <actual>
    if [ "$2" = "$3" ]; then printf '  ok    %s\n' "$1"
    else printf '  FAIL  %s — expected [%s], got [%s]\n' "$1" "$2" "$3"; fails=$((fails + 1)); fi
}

# shellcheck disable=SC1090
SYN_INSTALL_SOURCE_ONLY=1 . "$script"

# Stand-ins for the machine: a disk of $DISK_GIB, free space of $FREE_MIB, and
# whichever graphics card $GPU names.
DISK_GIB=20 FREE_MIB=0 GPU=""
disk_size_bytes()     { [ -n "$DISK_GIB" ] && echo $((DISK_GIB * 1024 * 1024 * 1024)); }
largest_free_region() { echo "1 2 $FREE_MIB"; }
space_gpu_keys()      { echo "$GPU"; }
short() { space_query disk=/dev/x "$@" | cut -f3; }
need()  { space_query disk=/dev/x "$@" | cut -f1; }

echo "=== does it fit ==="
check "Full with the 7B model does not fit on 20 GB"  1 "$(short preset=full)"
DISK_GIB=32
check "it does on 32"                                 0 "$(short preset=full)"
DISK_GIB=20
check "Standard with the 7B model fits on 20"         0 "$(short preset=standard)"
GPU="gpu_nvidia gpu_cuda"
check "but not with the CUDA runtime on top"          1 "$(short preset=standard)"
GPU=""
DISK_GIB=12
check "Minimal fits on 12"                            0 "$(short preset=minimal)"
DISK_GIB=20 FREE_MIB=9000
check "alongside is measured against the free space"  1 "$(short preset=standard install_mode=alongside)"
check "and reports it"                                8 "$(space_query disk=/dev/x install_mode=alongside | cut -f2)"
DISK_GIB=""
check "an unreadable disk says nothing"               "" "$(space_query disk=/dev/x preset=full)"
DISK_GIB=100

echo ""
echo "=== each answer counts ==="
more() { [ "$(need "${@:2}")" -gt "$1" ] && echo yes || echo no; }
less() { [ "$(need "${@:2}")" -lt "$1" ] && echo yes || echo no; }
std=$(need preset=standard)
check "no model is smaller"      yes "$(less "$std" preset=standard ai_model=none)"
check "a small model is smaller" yes "$(less "$std" preset=standard ai_model=tiny)"
check "KDE is larger"            yes "$(more "$std" preset=standard desktop=kde)"
check "Minimal ignores ai_model, which it never asks" \
    "$(need preset=minimal ai_model=none)" "$(need preset=minimal ai_model=mistral-7b)"
check "custom counts a ticked row"  yes "$(more "$std" preset=custom sw_blender=yes)"
check "and drops an unticked one"   yes "$(less "$std" preset=custom comp_voice=no comp_chibi=no want_wine=no)"

echo ""
echo "=== the table names real answers ==="
known=" $(for l in "${SEL_ALL_LISTS[@]}"; do declare -n r="$l"; printf '%s\n' "${r[@]%%|*}"; done | tr '\n' ' ')"
bad=""
for k in "${!SPACE_MIB[@]}"; do
    case "$k" in
        comp_*|sw_*) case "$known" in *" $k "*) ;; *) bad="$bad $k" ;; esac ;;
        want_*)      grep -q "ask_opt ${k^^} " "$script" || bad="$bad $k" ;;
        model_*)     grep -q "MODEL_CHOICE=${k#model_};" "$script" || bad="$bad $k" ;;
    esac
done
check "no row is misspelled or gone" "" "$bad"
flat=""
for l in "${SEL_ALL_LISTS[@]}"; do
    declare -n r="$l"
    for row in "${r[@]}"; do
        IFS='|' read -r k _ _ g _ <<<"$row"
        [ "$g" = flat ] && [ -z "${SPACE_MIB[$k]:-}" ] && flat="$flat $k"
    done
done
check "every Flatpak has a size (each brings a runtime)" "" "$flat"

echo ""
echo "=== the presets here are the ones Step 4 sets ==="
arm() {  # the WANT_ assignments of one preset arm, in Step 4
    sed -n "/case \"\$INSTALL_PRESET\" in/,/^    esac/p" "$script" \
        | sed -n "/^        $1)/,/;;/p" | grep -oE 'WANT_[A-Z]+=[01]' | grep -v BLACKARCH | sort -u | tr '\n' ' '
}
mine() {
    space_query disk=/dev/x "preset=$1" >/dev/null
    for w in BLUETOOTH MODEL NIX PHONE PRINTING STEAM WINE; do
        local v="WANT_$w"; printf 'WANT_%s=%s ' "$w" "${!v}"
    done
}
check "Full"    "$(arm 1)" "$(mine full)"
check "Minimal" "$(arm 3)" "$(mine minimal)"

echo ""
echo "=== the downloads do not stay ==="
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "$tmp"' EXIT
PKG_CACHE="$tmp/pkg"
check "a missing cache is not an error" 0 "$(drop_pkg_cache; echo $?)"
mkdir -p "$PKG_CACHE/download-ab12" "$tmp/other"
touch "$PKG_CACHE"/{a-1-1-any.pkg.tar.zst,a-1-1-any.pkg.tar.zst.sig,b-1-1-x86_64.pkg.tar.xz,notes.txt} \
      "$PKG_CACHE/download-ab12/c.pkg.tar.zst.part" "$tmp/other/d-1-1-any.pkg.tar.zst"
drop_pkg_cache
check "packages, signatures and half-downloads go" "notes.txt" "$(ls "$PKG_CACHE")"
check "nothing outside the cache does" "d-1-1-any.pkg.tar.zst" "$(ls "$tmp/other")"
check "it only ever points at the target" 1 "$(grep -c '^PKG_CACHE=/mnt/var/cache/pacman/pkg$' "$script")"
# The last call has to come after the last thing that downloads.
last_drop=$(grep -n '^drop_pkg_cache' "$script" | tail -1 | cut -d: -f1)
last_dl=$(grep -nE '^[^#]*(pacstrap /mnt|arch-chroot /mnt pacman -S)' "$script" | tail -1 | cut -d: -f1)
check "the last clean-up follows the last download" yes "$([ "$last_drop" -gt "$last_dl" ] && echo yes || echo no)"

echo ""
echo "=== both installers say it ==="
check "the text installer warns before the selection is confirmed" yes "$(
    w=$(grep -n 'This selection may not fit on this disk' "$script" | head -1 | cut -d: -f1)
    c=$(grep -n 'Install this selection?' "$script" | head -1 | cut -d: -f1)
    [ -n "$w" ] && [ "$w" -lt "$c" ] && echo yes || echo no)"
check "the window asks the script" 1 "$(grep -c '"--space-needed"' "$gui")"

echo ""
[ "$fails" -eq 0 ] && { echo "all passed"; exit 0; }
echo "$fails failed"; exit 1
