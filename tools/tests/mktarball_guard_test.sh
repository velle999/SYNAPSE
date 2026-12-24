#!/usr/bin/env bash
# mktarball_guard_test.sh — a component's mktarball.sh refuses a tarball that
# carries its own extraction dir, or build artifacts.
#
# The failure this exists for: the guard was
#
#     if tar tzf "$tmp" | grep -qE "^$top/src/$top/…"; then refuse
#
# under `set -o pipefail`. grep -q exits on its first match, tar is still
# writing the rest of the list, takes SIGPIPE, and the pipeline's status is
# tar's 141 — so finding the entry made the condition FALSE and the tarball was
# written. Measured on a tarball that did carry it: missed 100 times in 100 for
# synui and synguard, 98 for synapse_kmod. The one input it exists for was the
# one it let through.
#
# Each real script is run in a scratch copy of its component, with a `tar` first
# on PATH that puts the bad entry in after the real one has built the archive:
# the --exclude list would otherwise keep it out, and the guard is what is left
# when that list is wrong.
#
#   mktarball_guard_test.sh [TREE]     TREE: another checkout or export
set -u

here=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "${1:-$here/../..}" && pwd) || exit 1
for t in git tar gzip; do
    command -v "$t" >/dev/null || { echo "  SKIP  $t is not installed"; exit 77; }
done
REAL_TAR=$(command -v tar)
export REAL_TAR

pass=0; fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/bin"
cat > "$T/bin/tar" <<'STUB'
#!/usr/bin/env bash
"$REAL_TAR" "$@" || exit
[ "${1:-}" = czf ] && [ -n "${POISON:-}" ] || exit 0
d=$(mktemp -d)
"$REAL_TAR" xzf "$2" -C "$d"
top=$(ls "$d")
mkdir -p "$d/$top/$(dirname "$POISON")"
echo stale > "$d/$top/$POISON"
"$REAL_TAR" czf "$2" --sort=name -C "$d" "$top"
rm -rf "$d"
STUB
chmod +x "$T/bin/tar"

# Tracked files as they are on disk, so an edit is tested before it is committed.
copy() {
    mkdir -p "$T/w"
    if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
        (cd "$ROOT" && git ls-files -z -- "$1" | "$REAL_TAR" cf - --null -T -) |
            "$REAL_TAR" xf - -C "$T/w"
    else
        cp -R "$ROOT/$1" "$T/w/"
    fi
}

run() {   # run <component> <poison>: OUT, RC, and whether a tarball was written
    rm -f "$T/w/$1/$1"-*.tar.gz
    OUT=$(cd "$T/w/$1" && PATH="$T/bin:$PATH" POISON=$2 ./mktarball.sh 2>&1); RC=$?
    WROTE=$(ls "$T/w/$1/$1"-*.tar.gz 2>/dev/null)
}

comps=()
for f in "$ROOT"/*/mktarball.sh; do
    grep -q 'refusing to write' "$f" && comps+=("$(basename "$(dirname "$f")")")
done
[ "${#comps[@]}" -ge 3 ] && ok "guarded scripts found: ${comps[*]}" \
                         || bad "expected at least 3 guarded scripts, found: ${comps[*]:-none}"

git init -q "$T/w"
for c in "${comps[@]}"; do
    copy "$c"
    git -C "$T/w" add -A >/dev/null 2>&1

    run "$c" ""
    [ "$RC" -eq 0 ] && [ -n "$WROTE" ] && ok "$c: a clean tree is written" \
                                       || bad "$c: a clean tree is written (rc $RC: $OUT)"
    top=$(basename "${WROTE:-$c-0.1.0.tar.gz}" .tar.gz)

    poisons=("src/$top/PKGBUILD")
    grep -q 'build artifacts' "$ROOT/$c/mktarball.sh" && poisons+=("src/aaa.o")
    for p in "${poisons[@]}"; do
        missed=0
        for _ in 1 2 3 4 5; do
            run "$c" "$p"
            { [ "$RC" -ne 0 ] && [ -z "$WROTE" ] && [[ $OUT == *"refusing to write"* ]]; } ||
                missed=$((missed + 1))
        done
        [ "$missed" -eq 0 ] && ok "$c: one carrying $p is refused, and not written" \
                            || bad "$c: one carrying $p is refused, and not written (let through $missed of 5)"
    done
done

echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ]
