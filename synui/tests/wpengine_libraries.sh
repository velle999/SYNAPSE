#!/usr/bin/env bash
# wpengine_libraries.sh — Wallpaper Engine is found in any Steam library folder.
#
# THE BUG THIS EXISTS FOR (synui 0.1.0-659): synui-wpengine looked for the
# Workshop tree and for Wallpaper Engine's assets in ~/.local/share/Steam and
# nowhere else. Steam's "Move install folder" takes both to another library
# folder and leaves nothing behind, so moving Wallpaper Engine to another drive
# emptied the list, and the saved wallpaper did not come back at login. The
# picker's half of the same bug is wppick_libraries_test.c.
#
# ⚠ THE ENGINE MUST GET A PATH, NOT THE ID. Its own id lookup searches the main
# library only, so finding the wallpaper and then handing over the bare id is
# the same blank screen one step later.
#
# ⚠ NOTHING HERE MAY DISPATCH A VERB that asks for outputs (see
# wpengine_assets_dir.sh): the script is SOURCED and its functions called
# directly, so no IPC happens at all.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

SCRIPT="${SYNUI_WPENGINE_SCRIPT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/systemd/synui-wpengine.sh}"
[ -r "$SCRIPT" ] || { echo "no script at $SCRIPT"; exit 1; }

T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

pass=0 fail=0
ok()   { printf '  ok    %s\n' "$1"; pass=$((pass+1)); }
bad()  { printf '  FAIL  %s\n' "$1"; fail=$((fail+1)); }
check(){ if [ "$1" = 0 ]; then ok "$2"; else bad "$2"; fi; }

WE=steamapps/workshop/content/431960
MAIN="$T/home/.local/share/Steam"
# A space, a quote and a backslash: the last two are escaped in Steam's list.
MOVED="$T/fast drive/a\"b\\c"
mkdir -p "$MAIN/steamapps" "$T/run" "$T/bin" "$T/sysroot"

wallpaper() {   # <root> <id> <json>
    mkdir -p "$1/$2"
    printf '%s\n' "$3" > "$1/$2/project.json"
}
wallpaper "$MOVED/$WE" 800000001 '{"type":"scene","title":"moved scene"}'
wallpaper "$MOVED/$WE" 800000002 '{"title":"moved preset","dependency":"800000001","preset":{"a":"1"}}'
mkdir -p "$MOVED/steamapps/common/wallpaper_engine/assets"

library_list() {   # <file>
    local esc="${MOVED//\\/\\\\}"
    esc="${esc//\"/\\\"}"
    mkdir -p "$(dirname "$1")"
    cat > "$1" <<VDF
"libraryfolders"
{
	"0"
	{
		"path"		"$MAIN"
		"label"		""
		"apps"
		{
			"228980"		"369877462"
		}
	}
	"1"
	{
		"path"		"$T/not mounted"
		"label"		"path"
	}
	"2"
	{
		"path"		"$esc"
		"label"		""
		"apps"
		{
			"431960"		"1231658591"
		}
	}
}
VDF
}

cat > "$T/bin/engine" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$ARGV_OUT"
STUB
chmod +x "$T/bin/engine"

# Source the script with nothing of the real home in reach, then run "$@" in it.
in_script() {
    ( set +u
      unset STEAM_ROOT
      export HOME="$T/home" XDG_RUNTIME_DIR="$T/run" \
             SYNUI_WPENGINE_SYSROOT="$T/sysroot" \
             SYNUI_WPENGINE_BIN="$T/bin/engine" \
             SYNUI_WPENGINE_SOURCE_ONLY=1 ARGV_OUT="$T/argv"
      # shellcheck disable=SC1090
      . "$SCRIPT"
      "$@" )
}
arg_after() { grep -A1 -x -e "$1" "$T/argv" 2>/dev/null | tail -n +2 | head -1; }

echo "synui-wpengine Steam library folders"
echo "  script: $SCRIPT"

# ── 1. Moved to another library ──────────────────────────────────────────
library_list "$MAIN/steamapps/libraryfolders.vdf"

list="$(in_script cmd_list 2>&1)"
grep -q '^800000001 .*moved scene' <<< "$list"
check $? "a wallpaper in another library folder is listed"

grep -q '^800000002 .*preset of moved scene' <<< "$list"
check $? "a preset there finds its base wallpaper"

[ "$(in_script wp_dir 800000001)" = "$MOVED/$WE/800000001" ]
check $? "its id resolves to that folder"

: > "$T/argv"
in_script start_output DP-1 800000001
check $? "a scene wallpaper there starts"

[ "$(arg_after --bg)" = "$MOVED/$WE/800000001" ]
check $? "the engine is given its path ($(arg_after --bg))"

[ "$(arg_after --assets-dir)" = "$MOVED/steamapps/common/wallpaper_engine/assets" ]
check $? "and the assets of the library Wallpaper Engine is in"

# ── 2. Only config/ has the list ─────────────────────────────────────────
rm "$MAIN/steamapps/libraryfolders.vdf"
library_list "$MAIN/config/libraryfolders.vdf"
[ "$(in_script wp_dir 800000001)" = "$MOVED/$WE/800000001" ]
check $? "Steam's copy of the list in config/ does as well"

# ── 3. The main library still comes first ────────────────────────────────
wallpaper "$MAIN/$WE" 800000001 '{"type":"scene","title":"main scene"}'
[ "$(in_script wp_dir 800000001)" = "$MAIN/$WE/800000001" ]
check $? "an id in both is the main library's"

[ "$(in_script cmd_list 2>/dev/null | grep -c '^800000001 ')" = 1 ]
check $? "...and is listed once"

# ── 4. No list at all: a Steam that was never started, or none ───────────
rm -r "$MAIN/config"
[ "$(in_script wp_dir 800000001)" = "$MAIN/$WE/800000001" ]
check $? "without a list the main library is still searched"

echo
printf '%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
