#!/usr/bin/env bash
#
# download_failure_test.sh — a failed download is retried once, then NAMED.
#
# The failure this exists for: an upgrade of 312 packages stopped after the 35
# largest had arrived, because one package's .sig failed once. libalpm fetches
# a package's signature only from the mirror that served the package, so the
# other mirrors were never asked; and synpkg printed "failed to retrieve some
# packages" and "transaction failed: …" and nothing else. Which file, which
# mirror and why were libalpm log lines, and synpkg registered no log callback.
#
#   A. a .sig that no mirror has, the signature required (the case above):
#      the install fails, after one retry, and the file is NAMED — in a
#      terminal, and on the first stderr line, which is what the window shows
#   B. a package that is missing on the first attempt and present by the
#      retry: the retry downloads it. It is not a valid package, so the
#      transaction then stops at validation, before any hook could run.
#
# ⛔ WHY THIS IS NOT IN synpkg_test.sh: that suite is queries only, and this is
# a transaction. It runs one anyway because it cannot touch the machine:
#
#   · `unshare -r` makes synpkg uid 0 inside a user namespace and nowhere else.
#     The real /var/lib/pacman stays root-owned and unwritable.
#   · A pacman-conf stub first on PATH points RootDir, DBPath, CacheDir,
#     LogFile, GPGDir and HookDir into a temporary directory, and the stub is
#     proven in effect before anything runs, so the database lock and the cache
#     are both under $T.
#   · The mirrors are file:// directories under $T. Nothing reaches a network.
#   · Run as REAL root it skips: there the namespace would be real root too.
#
# Exit 77 (meson's SKIP) where user namespaces are unavailable.
#
# SynapseOS Project — GPL-2.0-or-later
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

# The assertions are English; see the note at the top of synpkg_test.sh.
export LC_ALL=C.UTF-8
unset LANGUAGE

SYNPKG=${1:-./build/synpkg}
[ -x "$SYNPKG" ] || { echo "not executable: $SYNPKG" >&2; exit 1; }
SYNPKG=$(cd "$(dirname "$SYNPKG")" && pwd)/$(basename "$SYNPKG")

if [ "$(id -u)" = 0 ]; then
    echo "SKIP: running as root — the namespace would be real root as well"
    exit 77
fi
if ! unshare -r true 2>/dev/null; then
    echo "SKIP: unprivileged user namespaces are unavailable here"
    exit 77
fi
for t in bsdtar pacman-conf; do
    command -v "$t" >/dev/null 2>&1 || { echo "SKIP: $t not installed"; exit 77; }
done

pass=0 fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }
# See has() in synpkg_test.sh: never `| grep -q` under pipefail.
has() { local n; n=$(grep -c "$@") || true; [ "${n:-0}" -gt 0 ]; }
count() { local n; n=$(grep -c "$@") || true; echo "${n:-0}"; }
# named <file> <output> — how many lines report <file>, and only it, as a file
# that could not be downloaded. Anchored at the end, so naming x.sig is not
# also naming x.
named() {
    local re
    re=$(printf '%s' "$1" | sed 's/[.]/[.]/g')
    count -E "could not download ${re}\$" "$2"
}

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

PKG=synpkgdl
FILE=$PKG-1-1-any.pkg.tar.zst
RETRY="retrying the download"

# setup <case> <repo SigLevel> — a root, a database naming one package, two
# empty file:// mirrors, a pacman.conf, and a pacman-conf stub that reads it.
setup() {
    local d=$T/$1
    mkdir -p "$d/root" "$d/db/local" "$d/db/sync" "$d/cache" "$d/hooks" \
             "$d/gnupg" "$d/dbsrc/$PKG-1-1" "$d/mirror-a" "$d/mirror-b" "$d/stub"
    echo 9 > "$d/db/local/ALPM_DB_VERSION"
    cat > "$d/dbsrc/$PKG-1-1/desc" <<EOF
%FILENAME%
$FILE

%NAME%
$PKG

%BASE%
$PKG

%VERSION%
1-1

%DESC%
download-failure fixture

%CSIZE%
1024

%ISIZE%
1024

%ARCH%
any

%BUILDDATE%
1700000000

%PACKAGER%
nobody

EOF
    bsdtar -czf "$d/db/sync/$PKG.db" -C "$d/dbsrc" "$PKG-1-1"
    cat > "$d/pacman.conf" <<EOF
[options]
RootDir = $d/root/
DBPath = $d/db/
CacheDir = $d/cache/
LogFile = $d/pacman.log
GPGDir = $d/gnupg/
HookDir = $d/hooks/
Architecture = auto
SigLevel = Never
ParallelDownloads = 1

[$PKG]
SigLevel = $2
Server = file://$d/mirror-a
Server = file://$d/mirror-b
EOF
    cat > "$d/stub/pacman-conf" <<EOF
#!/bin/sh
exec /usr/bin/pacman-conf --config "$d/pacman.conf" "\$@"
EOF
    chmod +x "$d/stub/pacman-conf"

    # The stub must be the pacman-conf synpkg finds, or this would be a
    # transaction against whatever the machine is configured for.
    local got
    got=$(PATH="$d/stub:$PATH" pacman-conf DBPath)
    if [ "${got%/}" != "$d/db" ]; then
        echo "  ABORT the pacman-conf stub is not in effect (DBPath=$got)" >&2
        exit 1
    fi
}

# install <case> [synpkg options…]
install() {
    local d=$T/$1; shift
    PATH="$d/stub:$PATH" unshare -r "$SYNPKG" "$@" install --no-refresh --no-aur "$PKG"
}

echo "synpkg download-failure tests — $SYNPKG"

# ── A. a .sig that no mirror has ────────────────────────────────────────────
# PackageRequired, as core and extra are on a stock install: the .sig is not
# optional, so failing to get it fails the transaction. The package file itself
# is on both mirrors; its bytes are never read, because the signature fails
# before anything is verified.
setup a "PackageRequired DatabaseNever"
head -c 1024 /dev/zero > "$T/a/mirror-a/$FILE"
cp "$T/a/mirror-a/$FILE" "$T/a/mirror-b/$FILE"

install a -y > "$T/a.out" 2>&1
rc=$?
[ "$rc" != 0 ] && ok "a .sig that no mirror has fails the install" \
               || bad "install exited 0 with the .sig on no mirror"

n=$(count -F "$RETRY" "$T/a.out")
[ "$n" = 1 ] && ok "the download is retried once" \
             || bad "expected one retry, got $n"

n=$(named "$FILE.sig" "$T/a.out")
[ "$n" = 2 ] && ok "the file that could not be downloaded is named, once per attempt" \
             || bad "expected the .sig named twice (two attempts), got $n"

if has -F "error: failed retrieving file '$FILE.sig'" "$T/a.out"; then
    ok "libalpm's own line, with the mirror and the reason, is printed"
else
    bad "libalpm's 'failed retrieving file' line is missing"
fi

if has -F "failed to retrieve some packages" "$T/a.out"; then
    bad "the generic message still prints beside the named file"
else
    ok "the generic message gives way to the name"
fi

[ "$(named "$FILE" "$T/a.out")" = 0 ] \
    && ok "the package file that did arrive is not named" \
    || bad "the package itself, which every mirror had, is named as failed"

[ -e "$T/a/cache/$FILE" ] && ok "the package that did arrive is kept in the cache" \
                          || bad "the package that did arrive is not in the cache"

# What the window sees. It shows the FIRST stderr line of a failed transaction.
install a --tsv -y > "$T/a-tsv.out" 2> "$T/a-tsv.err"
first=$(grep -m1 -v '^[[:space:]]*$' "$T/a-tsv.err" || true)
case $first in
    *"$FILE.sig"*) ok "under --tsv the first stderr line names the file" ;;
    *)             bad "under --tsv the first stderr line is: $first" ;;
esac
[ -s "$T/a-tsv.out" ] && bad "under --tsv something was written to stdout" \
                      || ok "under --tsv stdout stays empty"

# ── B. a file that is missing once ──────────────────────────────────────────
# The package is on no mirror for the first attempt, and is put on one as soon
# as synpkg says it is retrying. SigLevel Never keeps gpg out of it.
setup b "Never"
install b -y > "$T/b.out" 2>&1 &
pid=$!
for _ in $(seq 1 300); do
    has -F "$RETRY" "$T/b.out" && break
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.1
done
head -c 1024 /dev/urandom > "$T/b/mirror-a/$FILE"
wait "$pid"

n=$(count -F "error: failed retrieving file '$FILE'" "$T/b.out")
[ "$n" = 2 ] && ok "a missing package file was tried on both mirrors" \
             || bad "expected 2 'failed retrieving file' lines on the first attempt, got $n"

if has -F "$RETRY" "$T/b.out"; then
    ok "the download is retried"
else
    bad "the download was not retried"
fi

# ⛔ PROOF THAT THE SECOND ATTEMPT DOWNLOADED, not merely that it did not
# fail the same way. An earlier version of this file counted "could not
# download" lines and passed while the retry was failing instantly on
# "transaction not prepared" — one line either way. What only a real download
# can produce is libalpm opening the file IN THE CACHE: the bytes put on the
# mirror are not a package, so the second attempt stops at validation, naming
# the cached path.
if has -F "$T/b/cache/$FILE" "$T/b.out"; then
    ok "the retry downloaded the file the first attempt could not"
else
    bad "the retry never reached the downloaded file"
fi
n=$(named "$FILE" "$T/b.out")
[ "$n" = 1 ] && ok "...and did not report it missing a second time" \
             || bad "'could not download' printed $n times"
if has -F "transaction not prepared" "$T/b.out"; then
    bad "the retry recommitted a transaction libalpm had already spent"
else
    ok "the retry built a new transaction"
fi

[ -z "$(ls -A "$T/b/root")" ] && ok "nothing was installed into the test root" \
                              || bad "files appeared in the test root: $(ls -A "$T/b/root")"

echo
echo "  $pass passed, $fail failed"
if [ "$fail" -ne 0 ]; then
    for f in a.out a-tsv.err b.out; do echo "--- $f ---"; cat "$T/$f"; done
fi
[ "$fail" -eq 0 ]
