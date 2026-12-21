#!/usr/bin/env bash
# check_sonames_test.sh — the ISO's soname check fails a library that moved, and
# only that.
#
# The failure this exists for: the first 1.0.3 image. synui was built on a host
# that still had libdisplay-info 0.3.0 (libdisplay-info.so.3), mkarchiso filled
# the image from a mirror that had moved to 0.4.0 (.so.4), and synui could not
# start, live or installed. Nothing in the build said so.
#
# Each case builds a small real ISO the way mkarchiso lays one out: a squashfs at
# arch/x86_64/airootfs.sfs holding /usr/lib and /local-repo, and
# arch/pkglist.x86_64.txt beside it. Real ELF files, linked to stand-in
# libraries with real sonames.
#
#   1. a live package's library is in the image → ok
#   2. the image has only ANOTHER version of it → fails, names both
#   3. an installer-only package needs a library the image lacks altogether
#      → ok (it arrives as a dependency)
#   4. an installer-only package needs a library the image has under another
#      version → fails
#   5. a library one of our own packages ships → ok
#   6. a live package whose library is missing altogether → fails
#   7. a local repo that is not the image's → cannot check (2), not "ok"
#   8. build.sh runs it after mkarchiso, before the checksums and the signature
set -u

here=$(cd "$(dirname "$0")" && pwd)
C=${1:-$here/../../archiso/check-sonames.sh}
B=$here/../../archiso/build.sh
[ -x "$C" ] || { echo "  ABORT no executable check-sonames.sh at $C"; exit 1; }
for t in gcc mksquashfs xorriso bsdtar readelf; do
    command -v "$t" >/dev/null || { echo "  SKIP  $t is not installed"; exit 77; }
done

pass=0; fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

# ── Stand-in libraries and the programs linked to them ─────────
mkdir -p "$T/lib" "$T/bin"
echo 'int foo(void) { return 1; }' > "$T/foo.c"
echo 'int foo(void); int main(void) { return foo() - 1; }' > "$T/app.c"
for so in libfoo.so.1 libfoo.so.2 libbar.so.1 libown.so.1; do
    gcc -shared -fPIC -Wl,-soname,"$so" -o "$T/lib/$so" "$T/foo.c" ||
        { echo "  ABORT gcc could not build $so"; exit 1; }
done
for so in libfoo.so.1 libbar.so.1 libown.so.1; do
    gcc -o "$T/bin/needs-${so%%.so*}" "$T/app.c" "$T/lib/$so" ||
        { echo "  ABORT gcc could not link against $so"; exit 1; }
done
readelf -d "$T/bin/needs-libfoo" | grep -q 'NEEDED.*\[libfoo\.so\.1\]' ||
    { echo "  ABORT the stand-in program does not record libfoo.so.1"; exit 1; }

# mkpkg <repo> <name> <ver> <file-under-T>... — a package with those files in
# usr/bin (programs) or usr/lib (libraries).
mkpkg() {
    local repo=$1 name=$2 ver=$3 d; shift 3
    d=$(mktemp -d "$T/pkg.XXXX")
    mkdir -p "$d/usr/bin" "$d/usr/lib"
    printf 'pkgname = %s\npkgver = %s\narch = x86_64\n' "$name" "$ver" > "$d/.PKGINFO"
    local f
    for f in "$@"; do
        case $f in lib/*) cp "$T/$f" "$d/usr/lib/" ;; *) cp "$T/$f" "$d/usr/bin/" ;; esac
    done
    mkdir -p "$repo"
    bsdtar --zstd -cf "$repo/$name-$ver-x86_64.pkg.tar.zst" -C "$d" .PKGINFO usr
    rm -rf "$d"
}

# mkiso <iso> <repo> <pkglist-line;...> <image lib>... — the ISO mkarchiso
# would write: the image's /usr/lib holds the libraries named, /local-repo the
# repo's packages.
mkiso() {
    local iso=$1 repo=$2 pkglist=$3 r; shift 3
    r=$(mktemp -d "$T/root.XXXX")
    mkdir -p "$r/sfs/usr/lib" "$r/sfs/local-repo" "$r/iso/arch/x86_64"
    # Every program here also needs libc.so.6, which every real image carries.
    # The check reads names only, so an empty file stands in for it.
    : > "$r/sfs/usr/lib/libc.so.6"
    local l
    for l in "$@"; do cp "$T/lib/$l" "$r/sfs/usr/lib/"; done
    cp "$repo"/*.pkg.tar.zst "$r/sfs/local-repo/"
    tr ';' '\n' <<<"$pkglist" > "$r/iso/arch/pkglist.x86_64.txt"
    mksquashfs "$r/sfs" "$r/iso/arch/x86_64/airootfs.sfs" -noappend -quiet >/dev/null ||
        { echo "  ABORT mksquashfs failed"; exit 1; }
    xorriso -as mkisofs -quiet -R -o "$iso" "$r/iso" 2>/dev/null ||
        { echo "  ABORT xorriso failed"; exit 1; }
    rm -rf "$r"
}

# run <iso> <repo> → $out, $rc
run() { out=$("$C" "$1" "$2" 2>&1); rc=$?; }

# 1. live package, library present
mkpkg "$T/r1" app 1.0-1 bin/needs-libfoo
mkiso "$T/1.iso" "$T/r1" "app 1.0-1" libfoo.so.1
run "$T/1.iso" "$T/r1"
if [ "$rc" = 0 ] && grep -q '^check-sonames: ok' <<<"$out"; then
    ok "1 a live package whose library is in the image passes"
else bad "1 expected ok, got rc=$rc: $out"; fi

# 2. live package, only another version in the image
mkiso "$T/2.iso" "$T/r1" "app 1.0-1" libfoo.so.2
run "$T/2.iso" "$T/r1"
if [ "$rc" = 1 ] && grep -q 'app: /usr/bin/needs-libfoo needs libfoo.so.1; the image has libfoo.so.2' <<<"$out"; then
    ok "2 a live package linked to a soname the image moved past fails, naming both"
else bad "2 expected the libfoo.so.1/.so.2 break, got rc=$rc: $out"; fi

# 3. installer-only package, library absent altogether
mkpkg "$T/r3" app 1.0-1 bin/needs-libfoo
mkpkg "$T/r3" remote 2.0-1 bin/needs-libbar
mkiso "$T/3.iso" "$T/r3" "app 1.0-1" libfoo.so.1
run "$T/3.iso" "$T/r3"
if [ "$rc" = 0 ] && grep -q '1 come from dependencies at install time' <<<"$out"; then
    ok "3 an installer-only package's absent library is left to its dependencies"
else bad "3 expected ok with 1 dependency, got rc=$rc: $out"; fi

# 4. installer-only package, another version in the image
mkpkg "$T/r4" app 1.0-1 bin/needs-libbar
mkpkg "$T/r4" remote 2.0-1 bin/needs-libfoo
mkiso "$T/4.iso" "$T/r4" "app 1.0-1" libbar.so.1 libfoo.so.2
run "$T/4.iso" "$T/r4"
if [ "$rc" = 1 ] && grep -q 'remote (installer): /usr/bin/needs-libfoo needs libfoo.so.1' <<<"$out"; then
    ok "4 an installer-only package linked to a moved soname fails"
else bad "4 expected the installer break, got rc=$rc: $out"; fi

# 5. a library our own package ships, not in the image's /usr/lib
mkpkg "$T/r5" app 1.0-1 bin/needs-libown
mkpkg "$T/r5" ownlib 1.0-1 lib/libown.so.1
mkiso "$T/5.iso" "$T/r5" "app 1.0-1"
run "$T/5.iso" "$T/r5"
if [ "$rc" = 0 ]; then
    ok "5 a library one of our packages ships counts as present"
else bad "5 expected ok, got rc=$rc: $out"; fi

# 6. live package, library missing altogether
mkiso "$T/6.iso" "$T/r1" "app 1.0-1"
run "$T/6.iso" "$T/r1"
if [ "$rc" = 1 ] && grep -q 'needs libfoo.so.1; the image has no libfoo' <<<"$out"; then
    ok "6 a live package whose library is not in the image at all fails"
else bad "6 expected a missing-library failure, got rc=$rc: $out"; fi

# 7. the local repo is not the one the image was built from
mkpkg "$T/r7" app 1.0-2 bin/needs-libfoo
run "$T/1.iso" "$T/r7"
if [ "$rc" = 2 ] && grep -q 'is not the local repo' <<<"$out"; then
    ok "7 a different local repo is 'cannot check', never 'ok'"
else bad "7 expected rc=2, got rc=$rc: $out"; fi

# 8. build.sh: after mkarchiso, before the checksums and the signature
lm=$(grep -n '^mkarchiso \\$' "$B" | head -n1 | cut -d: -f1)
lc=$(grep -n 'check-sonames\.sh' "$B" | grep -v '^[0-9]*:\s*#' | head -n1 | cut -d: -f1)
ls=$(grep -n '^sha256sum ' "$B" | head -n1 | cut -d: -f1)
lg=$(grep -n 'sign-iso\.sh" "\${ISO_FILE}"' "$B" | head -n1 | cut -d: -f1)
if [ -n "$lm" ] && [ -n "$lc" ] && [ -n "$ls" ] && [ -n "$lg" ] &&
   [ "$lm" -lt "$lc" ] && [ "$lc" -lt "$ls" ] && [ "$lc" -lt "$lg" ]; then
    ok "8 build.sh checks the image after mkarchiso, before its checksums and signature"
else bad "8 build.sh order: mkarchiso=$lm check=$lc sha256=$ls sign=$lg"; fi

echo "check_sonames: $pass passed, $fail failed"
[ "$fail" = 0 ]
