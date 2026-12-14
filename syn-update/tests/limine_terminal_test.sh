#!/usr/bin/env bash
# limine_terminal_test.sh — the TERMINAL line syn-install wrote into
# /etc/limine-snapper-sync.conf is moved to the form limine-snapper-restore can
# use, and nothing else in that file is touched.
#
# limine-terminal-migrate runs as root inside every syn-update install and
# upgrade, against a file the user may have edited. Everything here runs it on
# temporary files instead:
#
#   1. the 2026-08 pair (marker + TERMINAL="syntty -e") becomes the current one,
#      every other byte unchanged, 0644, no temporary file left
#   2. the 2026-07 pair (marker + TERMINAL="kitty -e") becomes the current one
#   3. a second run changes nothing and says nothing
#   4. the current pair is left alone
#   5. edits are the user's: our marker over a TERMINAL they changed, a
#      TERMINAL="syntty -e" without our marker, the marker with a line between
#   6. a missing file is not created; it never fails
#   7. the pair it writes is the pair syn-install writes today
#   8. the value it writes is a bare command, the shape limine-snapper-restore
#      looks up with `command -v "$TERMINAL"` before appending TERMINAL_ARG
#
# ⚠ NOTHING HERE TOUCHES /etc.
set -u

here=$(cd "$(dirname "$0")" && pwd)
M=${1:-$here/../limine-terminal-migrate.sh}
INSTALLER=${2:-$here/../../syn-install/syn-install.sh}
[ -f "$M" ] || { echo "  ABORT no limine-terminal-migrate.sh at $M"; exit 1; }

pass=0; fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

MARK_SYNTTY='# SynapseOS: syntty is the default terminal; upstream probes foot first.'
MARK_KITTY='# SynapseOS: kitty is the default terminal; upstream probes foot first.'

# Upstream's file around the line, as limine-snapper-sync 1.33 ships it: the
# commented example TERMINAL lines must survive untouched.
upstream() {
    printf '%s\n' \
        '### Terminal Application' \
        '#TERMINAL=konsole' \
        '#TERMINAL_ARG="-e"' \
        '' \
        'RESTORE_METHOD=replace' \
        '#QUIET_MODE=no'
}
# What syn-install appended: printf '\n<marker>\n<line>\n'.
conf() {  # conf <marker> <terminal-line>
    upstream
    printf '\n%s\n%s\n' "$1" "$2"
}

migrate() { sh "$M" "$1"; }

echo "syn-update limine-snapper-sync TERMINAL tests"

# ── 1. the 2026-08 pair ─────────────────────────────────────────────────────
conf "$MARK_SYNTTY" 'TERMINAL="syntty -e"' > "$T/c"
conf "$MARK_SYNTTY" 'TERMINAL=syntty'      > "$T/want"
chmod 600 "$T/c"
out=$(migrate "$T/c")
cmp -s "$T/c" "$T/want" && ok "TERMINAL=\"syntty -e\" becomes TERMINAL=syntty, every other byte kept" \
                        || bad "2026-08 pair: got $(tail -2 "$T/c" | tr '\n' '|')"
case $out in
    *">>> syn-update:"*"TERMINAL=syntty"*) ok "...and says so" ;;
    *) bad "unexpected message: $out" ;;
esac
[ "$(stat -c %a "$T/c")" = 644 ] && ok "...and the file is 0644" \
                                 || bad "mode is $(stat -c %a "$T/c")"
leftover=$(find "$T" -name 'c.*' | wc -l)
[ "$leftover" = 0 ] && ok "...and no temporary file is left beside it" \
                    || bad "$leftover temporary file(s) left beside the target"

# ── 2. the 2026-07 pair ─────────────────────────────────────────────────────
conf "$MARK_KITTY" 'TERMINAL="kitty -e"' > "$T/k"
migrate "$T/k" >/dev/null
cmp -s "$T/k" "$T/want" && ok "the kitty-era pair becomes the current syntty pair" \
                        || bad "2026-07 pair: got $(tail -2 "$T/k" | tr '\n' '|')"

# ── 3. idempotent ───────────────────────────────────────────────────────────
cp "$T/c" "$T/before"
out=$(migrate "$T/c")
if cmp -s "$T/c" "$T/before" && [ -z "$out" ]; then
    ok "a second run changes nothing and says nothing"
else
    bad "a second run changed the file or printed: $out"
fi

# ── 4. the current pair ─────────────────────────────────────────────────────
cp "$T/want" "$T/cur"; chmod 600 "$T/cur"
out=$(migrate "$T/cur")
if cmp -s "$T/cur" "$T/want" && [ -z "$out" ] && [ "$(stat -c %a "$T/cur")" = 600 ]; then
    ok "the current pair is left alone, mode and all"
else
    bad "the current pair was touched (out: $out, mode $(stat -c %a "$T/cur"))"
fi

# ── 5. edits are the user's ─────────────────────────────────────────────────
edit_case() {  # edit_case <description> <file-content-producer...>
    local d=$1; shift
    "$@" > "$T/e"; cp "$T/e" "$T/e.orig"
    out=$(migrate "$T/e")
    if cmp -s "$T/e" "$T/e.orig" && [ -z "$out" ]; then ok "$d"; else bad "$d — it was changed"; fi
    rm -f "$T/e" "$T/e.orig"
}
edit_case "our marker over a TERMINAL the user changed is left alone" \
    conf "$MARK_SYNTTY" 'TERMINAL=alacritty'
edit_case "TERMINAL=\"syntty -e\" WITHOUT our marker is the user's" \
    sh -c 'cat "$1"; printf "\nTERMINAL=\"syntty -e\"\n"' _ <(upstream)
between() { upstream; printf '\n%s\n%s\n%s\n' "$MARK_SYNTTY" '# mine' 'TERMINAL="syntty -e"'; }
edit_case "the marker with a line between it and TERMINAL is left alone" between
edit_case "a file with no TERMINAL at all is left alone" upstream

# ── 6. nothing to read ──────────────────────────────────────────────────────
migrate "$T/absent" >/dev/null 2>&1; rc=$?
[ ! -e "$T/absent" ] && [ "$rc" = 0 ] && ok "a missing file is not created, and exit is 0" \
                                      || bad "missing target: rc=$rc"
mkdir "$T/dir"
migrate "$T/dir" >/dev/null 2>&1; rc=$?
[ "$rc" = 0 ] && ok "a target that is not a file: exit 0" || bad "directory target: rc=$rc"

# ── 7. the installer writes the same pair ───────────────────────────────────
if [ -f "$INSTALLER" ]; then
    fmt=$(grep -vE '^[[:space:]]*#' "$INSTALLER" \
          | sed -nE "s/.*printf '(\\\\n# SynapseOS: [^']*TERMINAL=[^']*)'.*/\1/p" | head -1)
    if [ -n "$fmt" ]; then
        # shellcheck disable=SC2059  # the format IS the installer's literal
        printf "$fmt" > "$T/inst"
        [ "$(tail -2 "$T/inst")" = "$(tail -2 "$T/want")" ] \
            && ok "syn-install writes the same marker and TERMINAL line" \
            || bad "syn-install writes: $(tail -2 "$T/inst" | tr '\n' '|')"
    else
        bad "no TERMINAL printf found in $INSTALLER"
    fi
else
    printf '  skip  syn-install.sh not beside this tree (%s)\n' "$INSTALLER"
fi

# ── 8. a bare command ───────────────────────────────────────────────────────
val=$(bash -c 'set -a; . "$1"; printf %s "${TERMINAL-}"' _ "$T/want")
case $val in
    ''|*[[:space:]]*) bad "TERMINAL is \"$val\" — limine-snapper-restore looks it up whole" ;;
    *) ok "TERMINAL sources as \"$val\", a bare command" ;;
esac

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ]
