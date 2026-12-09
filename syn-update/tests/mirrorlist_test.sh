#!/usr/bin/env bash
# mirrorlist_test.sh — the Arch mirrorlist: moved forward only when unedited,
# and the same list everywhere SynapseOS writes one.
#
# mirrorlist-migrate runs as root inside every syn-update install and upgrade,
# against a file that belongs to the user. Everything here runs it on temporary
# files instead:
#
#   1. the 2026-03 default is replaced by the current one, atomically, 0644
#   2. a second run changes nothing (and says nothing)
#   3. the current default is left alone
#   4. an EDITED list is left alone: a server added, a comment added, a server
#      removed, the servers reordered
#   5. a missing file is not created
#   6. it never fails, even with nothing to read
#   7. the list is the same in syn-update, the installer, the ISO's build
#      script and the ISO's tracked output (working tree only)
#   8. every server is https and names $repo and $arch
#
# ⚠ NOTHING HERE TOUCHES THE NETWORK OR /etc, for the reason the other suites
# give: a test that reached a real host would pass and fail for reasons that
# are not the code's.
set -u

here=$(cd "$(dirname "$0")" && pwd)
M=${1:-$here/../mirrorlist-migrate.sh}
CUR=${2:-$here/../mirrorlist}
[ -f "$M" ]   || { echo "  ABORT no mirrorlist-migrate.sh at $M"; exit 1; }
[ -f "$CUR" ] || { echo "  ABORT no mirrorlist at $CUR"; exit 1; }

pass=0; fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

# Exactly what syn-install and archiso/build.sh wrote from 2026-03 to 2026-12.
old() {
    printf '%s\n' \
        'Server = https://geo.mirror.pkgbuild.com/$repo/os/$arch' \
        'Server = https://mirror.rackspace.com/archlinux/$repo/os/$arch' \
        'Server = https://mirrors.kernel.org/archlinux/$repo/os/$arch'
}

migrate() { sh "$M" "$1" "$CUR"; }

echo "syn-update mirrorlist tests"

# ── 1. the old default moves ────────────────────────────────────────────────
old > "$T/ml"
chmod 600 "$T/ml"
out=$(migrate "$T/ml")
if cmp -s "$T/ml" "$CUR"; then
    ok "the 2026-03 default is replaced by the current one"
else
    bad "the 2026-03 default was not replaced"
fi
case $out in
    *">>> syn-update:"*"6 Arch mirrors"*) ok "...and says so, with the count" ;;
    *) bad "unexpected message: $out" ;;
esac
[ "$(stat -c %a "$T/ml")" = 644 ] && ok "...and the file is 0644" \
                                  || bad "mode is $(stat -c %a "$T/ml")"
leftover=$(find "$T" -name 'ml.*' | wc -l)
[ "$leftover" = 0 ] && ok "...and no temporary file is left beside it" \
                    || bad "$leftover temporary file(s) left beside the target"

# ── 2. idempotent ───────────────────────────────────────────────────────────
cp "$T/ml" "$T/before"
out=$(migrate "$T/ml")
if cmp -s "$T/ml" "$T/before" && [ -z "$out" ]; then
    ok "a second run changes nothing and says nothing"
else
    bad "a second run changed the file or printed: $out"
fi

# ── 3. the current default ──────────────────────────────────────────────────
cp "$CUR" "$T/cur"
out=$(migrate "$T/cur")
cmp -s "$T/cur" "$CUR" && [ -z "$out" ] && ok "the current default is left alone" \
                                        || bad "the current default was touched"

# ── 4. edits are the user's ─────────────────────────────────────────────────
edited() {
    local name=$1; shift
    "$@" > "$T/e"
    cp "$T/e" "$T/e.orig"
    out=$(migrate "$T/e")
    if cmp -s "$T/e" "$T/e.orig" && [ -z "$out" ]; then
        ok "left alone: $name"
    else
        bad "an edited list was rewritten: $name"
    fi
}
e_added()    { old; echo 'Server = https://mirror.example.org/archlinux/$repo/os/$arch'; }
e_comment()  { echo '# my mirrors'; old; }
e_removed()  { old | sed 2d; }
e_reorder()  { old | tac; }
e_disabled() { old | sed '2s/^/#/'; }
edited "a server added"     e_added
edited "a comment added"    e_comment
edited "a server removed"   e_removed
edited "the servers reordered" e_reorder
edited "a server commented out" e_disabled

# A trailing blank line is not an edit anyone made: the old default with one
# still moves.
{ old; echo; } > "$T/blank"
migrate "$T/blank" >/dev/null
cmp -s "$T/blank" "$CUR" && ok "the old default with a trailing blank line still moves" \
                         || bad "a trailing blank line stopped the move"

# ── 5 and 6. nothing to read ────────────────────────────────────────────────
migrate "$T/absent" >/dev/null; rc=$?
[ ! -e "$T/absent" ] && [ "$rc" = 0 ] && ok "a missing mirrorlist is not created, and exit is 0" \
                                      || bad "missing target: rc=$rc, exists=$([ -e "$T/absent" ] && echo yes || echo no)"
old > "$T/nocur"
sh "$M" "$T/nocur" "$T/no-such-default" >/dev/null; rc=$?
[ "$rc" = 0 ] && [ "$(cat "$T/nocur")" = "$(old)" ] \
    && ok "with no current default to copy, nothing changes and exit is 0" \
    || bad "missing default: rc=$rc"

# ── 7. one list everywhere ──────────────────────────────────────────────────
# The installer's copy is a heredoc; the ISO's is copied by build.sh and also
# tracked. Working tree only: an installed syn-update has neither beside it.
top=$(cd "$here/../.." && pwd)
inst=$top/syn-install/syn-install.sh
if [ -r "$inst" ]; then
    sed -n "/^cat > \/etc\/pacman.d\/mirrorlist << 'MIRROREOF'\$/,/^MIRROREOF\$/p" "$inst" \
        | sed '1d;$d' > "$T/inst"
    if [ -s "$T/inst" ] && cmp -s "$T/inst" "$CUR"; then
        ok "syn-install writes the same list"
    else
        bad "syn-install's mirrorlist heredoc differs from syn-update/mirrorlist"
    fi
else
    ok "syn-install's copy: not checked (needs the working tree)"
fi
iso=$top/archiso/airootfs/etc/pacman.d/mirrorlist
if [ -r "$iso" ]; then
    cmp -s "$iso" "$CUR" && ok "the ISO's tracked mirrorlist is the same list" \
                         || bad "archiso/airootfs/etc/pacman.d/mirrorlist differs from syn-update/mirrorlist"
    if grep -q 'syn-update/mirrorlist' "$top/archiso/build.sh"; then
        ok "archiso/build.sh copies it from syn-update"
    else
        bad "archiso/build.sh no longer takes the list from syn-update/mirrorlist"
    fi
else
    ok "the ISO's copy: not checked (needs the working tree)"
fi

# ── 8. what the servers look like ───────────────────────────────────────────
n=$(grep -c '^Server = ' "$CUR")
nok=$(grep -cE '^Server = https://[^ ]+/\$repo/os/\$arch$' "$CUR")
[ "$n" -ge 4 ] && [ "$n" = "$nok" ] \
    && ok "$n servers, every one https and ending in \$repo/os/\$arch" \
    || bad "$n servers, $nok of them well-formed"

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ]
