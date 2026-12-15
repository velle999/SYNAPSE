#!/usr/bin/env bash
# syn-settings — smoke tests.
#
# These check the CONTRACT, not the values: a machine with no NVIDIA, no
# localectl or no compositor must still produce a well-formed table, because
# the whole design rests on "a missing tool is a value, not a failure". A test
# that asserted "keymap is us" would pass here and fail on the ISO.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail

BIN=${1:?usage: syn_settings_test.sh /path/to/syn-settings}
fails=0

ok()   { printf '  ok   %s\n' "$1"; }
bad()  { printf '  FAIL %s\n' "$1"; fails=$((fails + 1)); }

# Assert that a command REFUSES, with the status it should refuse with.
#
# ⚠ `|| rc=$?` IS THE WHOLE POINT. This suite runs under `set -euo pipefail`,
# and a refusal is a non-zero exit — the very thing being asserted. Written as a
# bare call it kills the run at the first check, silently: the script stops
# mid-file, prints no failure, and a `| tail` hands back tail's own status so it
# still looks green.
#
# ⚠ AND IT LIVES HERE, beside ok/bad, not beside its first caller. Defined
# further down it is simply "command not found" for everything above it — which
# under `set -e` is the same silent early exit wearing a different hat.
refuses() {   # <description> <expected-status> <args...>
    local desc=$1 want=$2 rc=0
    shift 2
    "$BIN" "$@" >/dev/null 2>&1 || rc=$?
    if [ "$rc" -eq "$want" ]; then ok "$desc"; else
        bad "$desc (exit $rc, wanted $want)"
    fi
}
# Named, not silent: a check that does not apply on this machine has to say so,
# or a suite that quietly stopped covering something still prints all green.
skip() { printf '  --   %s\n' "$1"; }

# `((n++))` evaluates to the OLD value, so it returns 1 the first time and
# kills the script under `set -e`. Hence fails=$((fails + 1)) above.

check_table() {
    local pane=$1 out ncols nrows line
    out=$("$BIN" --rec "$pane") || { bad "$pane: exited non-zero"; return; }

    [ -n "$out" ] || { bad "$pane: printed nothing"; return; }

    ncols=$(head -1 <<<"$out" | awk -F'\t' '{print NF}')
    [ "$ncols" -ge 2 ] || { bad "$pane: header has $ncols columns"; return; }
    ok "$pane: header has $ncols columns"

    # Every row must have exactly as many fields as the header. This is the
    # test that catches an unescaped tab in a value, which would silently
    # shift every column to its right rather than fail.
    nrows=0
    while IFS= read -r line; do
        nrows=$((nrows + 1))
        local n
        n=$(awk -F'\t' '{print NF}' <<<"$line")
        if [ "$n" -ne "$ncols" ]; then
            bad "$pane: row $nrows has $n fields, header has $ncols"
            return
        fi
    done < <(tail -n +2 <<<"$out")
    ok "$pane: $nrows rows, all $ncols fields wide"
}

echo "syn-settings smoke tests"

for pane in display region network bluetooth power kernel system apps time ai remote scan; do
    check_table "$pane"
done

# The `action` column is the contract between the C reader and the GUI: the
# window decides what is editable purely from it. A verb the QML does not know
# renders a dead button, and a malformed one renders a button that builds a
# command nobody validated — so the shape is checked here rather than
# discovered by clicking.
check_actions() {
    local pane=$1 out col line a
    out=$("$BIN" --rec "$pane") || { bad "$pane: exited non-zero"; return; }
    col=$(head -1 <<<"$out" | awk -F'\t' '{for(i=1;i<=NF;i++) if($i=="action") print i}')
    [ -n "$col" ] || { ok "$pane: no action column (read-only pane)"; return; }

    # An action cell is a SPACE-SEPARATED LIST — a row offering two things
    # genuinely offers both, and the GUI draws one button per token. Validating
    # the whole cell as one token would pass anything once a second appeared.
    local t
    while IFS= read -r line; do
        a=$(awk -F'\t' -v c="$col" '{print $c}' <<<"$line")
        [ "$a" = "-" ] && continue
        for t in $a; do
            case "$t" in
                set:*|toggle:*|unit:*|userunit:*|probe:*|bench:*|mode:*|device:*|boot:*|install:*|remove:*|default:*|app:*|choice:*|enroll:*|forget:*|secret:*|unavailable:*|address:*|drop:*|password:*|promote:*|demote:*|fforget:*|deluser:*|adduser:*) ;;
                *) bad "$pane: unknown action verb '$t'"; return ;;
            esac
            # A verb with an empty argument is the one that looks fine in a
            # table and builds `syn-settings set  <value>` when clicked.
            case "$t" in
                *:) bad "$pane: action '$t' has no argument"; return ;;
            esac
        done
    done < <(tail -n +2 <<<"$out")
    ok "$pane: every action is a known verb with an argument"
}

for pane in display region network bluetooth power kernel apps time ai speech fprint assistant remote scan startup users; do
    check_actions "$pane"
done

# ── The llama.cpp API port ──────────────────────────────────────────────────
#
# ⛔ A SWITCH THAT ENABLES AND STARTS IN ONE GO. The generic `unit` verb can do
# it in two, and a port that is enabled but not listening — or listening now and
# gone after a reboot — is neither answer anybody asked for.

refuses "set llama-api refuses anything but on or off" 2 set llama-api maybe
refuses "…and refuses an empty value" 2 set llama-api

if "$BIN" --dry-run set llama-api on 2>&1 | grep -q -- "--now"; then
    ok "turning it on enables AND starts it"; else bad "turning it on enables AND starts it"; fi

if "$BIN" --dry-run set llama-api on 2>&1 | grep -q "synapd-http-proxy.socket"; then
    ok "…the socket, not the service that follows it"
else bad "…the socket, not the service that follows it"; fi

if "$BIN" --dry-run set llama-api off 2>&1 | grep -q "disable"; then
    ok "turning it off disables it"; else bad "turning it off disables it"; fi

# ⛔ A UNIT THAT IS NOT ON THE MACHINE MUST NOT BE OFFERED A BUTTON. systemd
# prints "not-found" for is-enabled on a missing unit, and this pane's sentinel
# used to look for an empty string — so every absent unit got Enable/Start,
# which does nothing and says it worked.
bogus=0
"$BIN" --rec ai | awk -F"\t" '$3 == "not-found" && $6 != "-" { exit 1 }' || bogus=$?
if [ "$bogus" -eq 0 ]; then ok "a unit that is not installed is offered no action"
else bad "a unit that is not installed is offered no action"; fi

# ── Default applications ────────────────────────────────────────────────────
#
# Every write here goes into a SANDBOX $HOME. The rest of this suite is safe
# because --dry-run is honoured; this part exercises the real writer, so it is
# safe only because $XDG_CONFIG_HOME points somewhere disposable. A test that
# ran this against the real one would rewrite the mimeapps.list of whoever ran
# `meson test`.
SBOX=$(mktemp -d)
trap 'rm -rf "$SBOX"' EXIT
mkdir -p "$SBOX/.config" "$SBOX/bin"

# A stand-in pkill, first on PATH: setting the terminal signals synui to
# reparse its config, and a test suite must not send signals to the running
# desktop of the person who typed `meson test`.
printf '#!/bin/sh\nexit 0\n' > "$SBOX/bin/pkill"
chmod +x "$SBOX/bin/pkill"

sbox() { env HOME="$SBOX" XDG_CONFIG_HOME="$SBOX/.config" \
             PATH="$SBOX/bin:$PATH" "$BIN" "$@"; }

# Every role the pane lists must be a role `apps` and `set app` accept. A row
# offering app:<role> that the writer then rejects is a button that fails only
# when clicked.
roles=$("$BIN" --rec apps | tail -n +2 | awk -F'\t' '{print $NF}' | sed 's/^app://')
bad_role=""
for r in $roles; do
    "$BIN" apps "$r" >/dev/null 2>&1 || bad_role="$r"
done
[ -z "$bad_role" ] && ok "every role the pane offers is one that apps accepts" \
                   || bad "role '$bad_role' is listed but not accepted"

# The candidate list is the same three-column shape `modes` uses.
if "$BIN" apps browser | awk -F'\t' 'NF != 3 { exit 1 }'; then
    ok "apps <role> lists three fields per candidate"
else
    bad "apps <role> produced a row that is not three fields"
fi

"$BIN" apps nonesuch >/dev/null 2>&1 \
    && bad "apps accepted an unknown role" \
    || ok "apps refuses an unknown role"

# The application must EXIST. A default naming something uninstalled reads like
# a setting and behaves like none: the spec skips such entries, so the old
# default keeps winning and the pane keeps showing it.
sbox set app browser definitely-not-installed.desktop >/dev/null 2>&1 \
    && bad "set app accepted an application that is not installed" \
    || ok "set app refuses an application that is not installed"

# A NAME, never a path — the same rule that stops synfiles running any Exec=
# on the system.
sbox set app browser ../../../etc/passwd >/dev/null 2>&1 \
    && bad "set app accepted a path" \
    || ok "set app refuses a path"

sbox set app potato firefox.desktop >/dev/null 2>&1 \
    && bad "set app accepted an unknown role" \
    || ok "set app refuses an unknown role"

# The round trip, against whatever this machine actually has: pick the first
# candidate the binary itself offers, write it, and read it back as CHOSEN
# from the sandbox file. Skipped rather than failed on a machine with no
# browser, because "nothing is installed" is a legitimate state here.
first=$("$BIN" apps browser | head -1 | cut -f1)
if [ -n "$first" ]; then
    sbox set app browser "$first" >/dev/null
    state=$(sbox --rec apps | awk -F'\t' '$NF == "app:browser" { print $3 }')
    src=$(sbox --rec apps | awk -F'\t' '$NF == "app:browser" { print $5 }')
    [ "$state" = chosen ] && ok "a written default reads back as chosen" \
                          || bad "after writing, the browser role reads '$state'"
    case "$src" in
        "$SBOX"/*) ok "and names the file it was written to" ;;
        *) bad "the source reads '$src', not the file just written" ;;
    esac

    # EVERY type in the role, not just the one reported. A viewer that took
    # PNG and left JPEG behind is not a setting anybody meant to make.
    n=$(grep -c "=$first\$" "$SBOX/.config/mimeapps.list" || true)
    [ "$n" -ge 3 ] && ok "one choice writes every mime type in the role" \
                   || bad "the role wrote only $n type(s)"

    # Somebody else's data survives. This file has other editors.
    printf '\n[Added Associations]\nx-scheme-handler/zoom=zoom.desktop;\n' \
        >> "$SBOX/.config/mimeapps.list"
    sbox set app browser "$first" >/dev/null
    grep -q 'x-scheme-handler/zoom=zoom.desktop;' "$SBOX/.config/mimeapps.list" \
        && ok "an unrelated group survives a write" \
        || bad "a write dropped another group from the file"

    # Once, ever — or the second run overwrites the pre-syn-settings state
    # with a post-syn-settings one and the backup is worthless.
    [ -f "$SBOX/.config/mimeapps.list.pre-syn-settings" ] \
        && ok "the first write leaves a backup" \
        || bad "no backup was taken before the first write"
else
    skip "no browser installed — round trip not exercised"
fi

# The terminal is the one role no mimeapps.list decides: synui reads it from
# synuirc, so writing an x-scheme-handler would be a control that changes a
# file nothing on this desktop reads.
if "$BIN" apps terminal | grep -q .; then
    t=$("$BIN" apps terminal | head -1 | cut -f1)
    sbox set app terminal "$t" >/dev/null
    grep -q "^terminal = $t\$" "$SBOX/.config/synui/synuirc" \
        && ok "the terminal is written to synuirc, not to mimeapps.list" \
        || bad "synuirc has no terminal line after set app terminal"
    grep -q "terminal" "$SBOX/.config/mimeapps.list" \
        && bad "the terminal leaked into mimeapps.list" \
        || ok "and nowhere else"

    sbox set app terminal not-a-terminal >/dev/null 2>&1 \
        && bad "set app terminal accepted something unknown" \
        || ok "set app terminal refuses something it does not know"
else
    skip "no terminal emulator installed — terminal role not exercised"
fi

# An unknown pane must be refused, not silently empty.
if "$BIN" --rec nonesuch >/dev/null 2>&1; then
    bad "unknown pane was accepted"
else
    ok "unknown pane refused"
fi

# --help must work and must not need a display.
#
# ⚠ Matched against the captured text, never `"$BIN" --help | grep -q`. Under
# pipefail that races: grep -q exits at the first line, and the rest of 6.6 KB
# of usage meets a closed pipe. SIGPIPE makes the pipeline 141 and this check a
# FAIL for a correct --help, every time in the ASan build and under load in the
# plain one.
if grep -q 'syn-settings' <<<"$("$BIN" --help)"; then
    ok "--help prints usage"
else
    bad "--help printed nothing useful"
fi

# Writes must never run during a test. --dry-run is the guarantee, so it is
# itself tested: if this ever stopped being honoured the suite would start
# changing the machine it runs on.
if "$BIN" --dry-run set timezone UTC | grep -q '^would run: timedatectl set-timezone UTC$'; then
    ok "--dry-run shows the command and runs nothing"
else
    bad "--dry-run did not report the expected command"
fi

# Argument validation: a value that could be read as a flag must be refused
# before it reaches a tool that would honour it.
for bad_val in "--adjust" "a;b" 'x$(id)' "back\`tick\`"; do
    if "$BIN" --dry-run set timezone "$bad_val" >/dev/null 2>&1; then
        bad "accepted hostile value: $bad_val"
    else
        ok "refused: $bad_val"
    fi
done

# pkg is restricted to the kernels this pane manages. It must never become a
# general "install anything by name" endpoint reachable from a GUI row.
for evil in "firefox" "base" "sudo" "linux-lts-evil"; do
    if "$BIN" --dry-run pkg install "$evil" >/dev/null 2>&1; then
        bad "pkg accepted a package outside the kernel list: $evil"
    else
        ok "pkg refused: $evil"
    fi
done
if "$BIN" --dry-run pkg install linux-lts | grep -q 'synpkg .*install linux-lts linux-lts-headers'; then
    ok "pkg install pulls the matching headers"
else
    bad "pkg install did not include headers"
fi

# ⚠ --noconfirm is LOAD-BEARING, not cosmetic. synpkg's confirm() refuses when
# stdin is not a terminal, and this binary has no terminal — so without the
# flag every install authenticated through polkit and then declined itself,
# exiting 0 with nothing installed. That was the Kernel pane's install button
# for its whole life, and nothing failed loudly enough to catch it.
if "$BIN" --dry-run pkg install linux-zen | grep -q -- '--noconfirm'; then
    ok "pkg install passes --noconfirm"
else
    bad "pkg install dropped --noconfirm — it will silently install nothing"
fi

# --verbose is what makes the DOWNLOAD visible. synpkg names each file only
# once it has arrived and only when asked; a kernel is a couple of hundred
# megabytes, so without this the longest stretch of the operation reports
# nothing and the window looks hung — which is how this was reported.
if "$BIN" --dry-run pkg install linux-zen | grep -q -- '--verbose'; then
    ok "pkg install asks synpkg to say what it is doing"
else
    bad "pkg install dropped --verbose — the download will be silent"
fi

# A CachyOS kernel is not in any Arch repository, so the repo has to be added
# BEFORE the install, or pacman reports "not found" after the password prompt.
#
# ⚠ BOTH branches are pinned. A machine is only ever in one of them, and the
# interesting one — repo absent — stops being reachable the moment the repo is
# enabled, which is the state every machine ends up in. Read from the live
# answer this check would have quietly rotted into a no-op.
out=$(SYN_SETTINGS_CACHYOS_ENABLED=0 "$BIN" --dry-run pkg install linux-cachyos)
if printf '%s' "$out" | grep -q 'synpkg cachyos enable-repo'; then
    ok "repo absent: installing a Cachy kernel enables it first"
else
    bad "repo absent: installing a Cachy kernel did not enable the CachyOS repo"
fi
if printf '%s' "$out" | grep -q 'install linux-cachyos linux-cachyos-headers'; then
    ok "the Cachy kernel still pulls its headers"
else
    bad "the Cachy kernel did not pull its headers"
fi

# Already enabled: enable-repo needs root, so running it anyway would be a
# second password prompt before every install, to be told "already enabled".
out=$(SYN_SETTINGS_CACHYOS_ENABLED=1 "$BIN" --dry-run pkg install linux-cachyos)
if printf '%s' "$out" | grep -q 'enable-repo'; then
    bad "repo present: installing prompted for a redundant enable-repo"
else
    ok "repo present: installing does not re-enable the repo"
fi
if printf '%s' "$out" | grep -q 'install linux-cachyos linux-cachyos-headers'; then
    ok "repo present: the install still runs"
else
    bad "repo present: the install did not run"
fi

# ── Progress records ────────────────────────────────────────────────────────
#
# Installing a kernel takes minutes. It used to run with its output on
# /dev/null, so the window showed a dimmed button and a status line frozen at
# the moment of the click — reported, twice in one sitting, as a hung app.
#
# The fix is that everything the child says is re-emitted as "progress<TAB>…"
# on our stdout, flushed per line. This drives the whole path with a STUB
# synpkg first on PATH, so the contract is checked without installing a kernel
# on the machine running the tests.
#
# What is checked is the part that is easy to get wrong and impossible to see:
# that a '\r' redraw — which is how pacman-shaped progress arrives, with no
# newline from beginning to end — becomes one record per update rather than
# one enormous record at the end.
stubdir=$(mktemp -d)
# ⚠ An EXIT trap REPLACES the one before it. Each of these carries $SBOX too,
# or the apps sandbox from the top of the file was left in /tmp on every run.
trap 'rm -rf "$stubdir" "$SBOX"' EXIT
cat > "$stubdir/synpkg" <<'STUB'
#!/bin/sh
printf ':: synchronising package databases\n' >&2
printf '\r(1/2) linux-lts   7%%' >&2
printf '\r(1/2) linux-lts 100%%' >&2
printf '\n' >&2
exit 0
STUB
chmod +x "$stubdir/synpkg"

stream=$(PATH="$stubdir:$PATH" "$BIN" pkg install linux-lts 2>/dev/null)
n=$(printf '%s\n' "$stream" | grep -c '^progress	' || true)
if [ "$n" -eq 3 ]; then
    ok "a write streams one progress record per line, carriage returns included"
else
    bad "expected 3 progress records from the stub, got $n"
fi
if printf '%s\n' "$stream" | grep -q '^progress	(1/2) linux-lts 100%$'; then
    ok "the record carries the percentage the GUI parses"
else
    bad "the percentage line did not survive as its own record"
fi
# An escape sequence reaching the status bar would print as literal "[0m".
printf '#!/bin/sh\nprintf "\\033[2m::\\033[0m coloured\\n" >&2\n' > "$stubdir/synpkg"
if PATH="$stubdir:$PATH" "$BIN" pkg install linux-lts 2>/dev/null \
     | grep -q '^progress	:: coloured$'; then
    ok "colour is stripped out of a progress record"
else
    bad "an ANSI escape survived into a progress record"
fi
rm -rf "$stubdir"
trap 'rm -rf "$SBOX"' EXIT

# An Arch kernel must NOT drag the CachyOS repo onto the machine.
if "$BIN" --dry-run pkg install linux-zen | grep -q 'cachyos'; then
    bad "installing an Arch kernel touched the CachyOS repo"
else
    ok "an Arch kernel does not enable the CachyOS repo"
fi

# Neither must REMOVE, in either direction. A button labelled Remove that
# configures a new repository would be a genuinely surprising thing.
if "$BIN" --dry-run pkg remove linux-cachyos | grep -q 'enable-repo'; then
    bad "removing a Cachy kernel enabled a repository"
else
    ok "remove never enables a repository"
fi

# A mode string reaches a command line; anything that is not WxH[@R] is refused
# here with a readable message rather than by wlr-randr with a usage dump.
#
# Checked by EXIT CODE, not merely non-zero. On a machine without wlr-randr
# every one of these fails whatever the argument is, so "it failed" would be a
# test that passes for the wrong reason and would keep passing if the
# validation were deleted. 2 is "refused the argument", 1 is "tool missing".
for m in "--output" "1920" "abcxdef" "1920x1080; reboot" ""; do
    # `|| rc=$?` and not a bare call: under `set -e` a non-zero exit that is
    # not part of a conditional kills the script, and every one of these is
    # SUPPOSED to be non-zero. The first version of this loop ended the suite
    # silently at the first case it was testing for.
    rc=0
    "$BIN" --dry-run mode DP-1 "$m" >/dev/null 2>&1 || rc=$?
    if [ "$rc" -eq 2 ]; then
        ok "mode refused (exit 2): ${m:-<empty>}"
    else
        bad "mode did not refuse '${m:-<empty>}' as a bad argument (exit $rc)"
    fi
done

# And the converse: a WELL-FORMED mode must get PAST validation. Without this
# the four checks above would still pass if sane_mode() rejected everything.
rc=0
"$BIN" --dry-run mode DP-1 1920x1080@60 >/dev/null 2>&1 || rc=$?
case "$rc" in
    0) ok "a valid mode passes validation (wlr-randr present)" ;;
    1) ok "a valid mode passes validation (stops at missing wlr-randr)" ;;
    *) bad "a valid mode was refused as a bad argument (exit $rc)" ;;
esac

# Loopback must be refused before nmcli ever sees it: taking lo down breaks
# every daemon on the machine that talks to itself over a UNIX socket.
if "$BIN" --dry-run device disconnect lo >/dev/null 2>&1; then
    bad "device accepted loopback"
else
    ok "device refused loopback"
fi
if "$BIN" --dry-run device disconnect enp0s1 | grep -q 'nmcli device disconnect enp0s1'; then
    ok "device builds the nmcli command"
else
    bad "device did not build the expected command"
fi
for bad_act in "up" "delete" "--help"; do
    if "$BIN" --dry-run device "$bad_act" eth0 >/dev/null 2>&1; then
        bad "device accepted action: $bad_act"
    else
        ok "device refused action: $bad_act"
    fi
done

if "$BIN" --dry-run unit enable not-a-unit >/dev/null 2>&1; then
    bad "accepted a name with no unit suffix"
else
    ok "refused a name with no unit suffix"
fi

# probe resolves a connector against the ones that ACTUALLY EXIST rather than
# building a path from the argument, so a traversal attempt cannot become a
# path at all. Checked with --dry-run so nothing is written even when this
# suite runs as root.
for bogus in "nope" "../../etc/passwd" "card1-DP-3/../../.."; do
    if "$BIN" --dry-run probe "$bogus" >/dev/null 2>&1; then
        bad "probe accepted a non-connector: $bogus"
    else
        ok "probe refused: $bogus"
    fi
done

# A real connector must resolve, whatever this machine happens to have. Skipped
# rather than failed on a box with no DRM at all (a VM, a container, the CI
# runner) — the test is that resolution WORKS, not that hardware is present.
real=$(ls /sys/class/drm 2>/dev/null | grep -m1 -- '-' || true)
if [ -n "$real" ]; then
    short=${real#*-}
    if "$BIN" --dry-run probe "$short" | grep -q "would write: detect"; then
        ok "probe resolves $short without writing"
    else
        bad "probe did not resolve the real connector $short"
    fi
else
    ok "no DRM connectors here; probe resolution not exercised"
fi

# ── The AI pane's speed row ─────────────────────────────────────────────────
#
# ⛔ THE SOURCE IS FAKED, ON PURPOSE. This row's value comes from
# `synapd-bench --last`, which needs a running daemon with a model loaded —
# so a test that ran the real one would be measuring THIS machine and would
# pass or fail on whether a 7B happens to be resident. The same trap the
# fingerprint labels fell into: a gate that runs the program reads the box it
# runs on. A stub first on PATH makes the row's three outcomes reachable
# anywhere.
benchdir=$(mktemp -d)
trap 'rm -rf "$benchdir" "$stubdir" "$SBOX"' EXIT

fake_bench() {   # fake_bench <what it prints on stdout>
    printf '#!/bin/sh\nprintf "%%s\\n" %s\n' "$(printf '%q' "$1")" \
        > "$benchdir/synapd-bench"
    chmod +x "$benchdir/synapd-bench"
}

fake_bench 'decode_tps=45.70 prefill_tps=1084.2 gen_tok=96 prefill_tok=412 model_file="synapse.gguf"'
row=$(PATH="$benchdir:$PATH" "$BIN" --rec ai 2>/dev/null | awk -F'\t' '$1=="bench"')
case "$row" in
    *"45.7 tok/s"*) ok "the speed row shows the last answer's rate" ;;
    *) bad "the speed row did not show the rate [$row]" ;;
esac
case "$row" in
    *"1084 tok/s"*) ok "...and what the prompt was read at" ;;
    *) bad "the speed row dropped the prefill rate [$row]" ;;
esac

# ⛔ THE KEY IS MATCHED AS A WHOLE KEY. model_file= is free text out of the
# GGUF's metadata, so a model whose NAME contains one of these keys must not be
# read as that key — the row would print a number that came from a string and
# look exactly like a measurement. synapd-bench's own parser is pinned by
# synapd/tests/bench_test.c; this pins the copy in ai.c.
fake_bench 'decode_tps=45.70 prefill_tps=1084.2 gen_tok=96 prefill_tok=412 model_file="decode_tps=9999 hostile.gguf"'
row=$(PATH="$benchdir:$PATH" "$BIN" --rec ai 2>/dev/null | awk -F'\t' '$1=="bench"')
case "$row" in
    *9999*) bad "a key inside a model NAME was read as the rate [$row]" ;;
    *"45.7 tok/s"*) ok "a key inside a model name is not the rate" ;;
    *) bad "the speed row broke on a hostile model name [$row]" ;;
esac

# Nothing answered yet: a loaded model that has never been asked anything
# reports zero tokens, and zero tokens is not a speed of zero.
fake_bench 'decode_tps=0.00 prefill_tps=0.0 gen_tok=0 prefill_tok=0 model_file="synapse.gguf"'
row=$(PATH="$benchdir:$PATH" "$BIN" --rec ai 2>/dev/null | awk -F'\t' '$1=="bench"')
case "$row" in
    *"0.0 tok/s"*) bad "an unused model was reported as 0 tok/s [$row]" ;;
    *"not measured"*) ok "an unused model says not measured, not 0 tok/s" ;;
    *) bad "the speed row said something else entirely [$row]" ;;
esac

# And the button must not exist where the tool does not. A row whose action
# cannot run is a dead button in the app whose whole job is showing true state.
onlybin=$(mktemp -d)
for t in awk sed grep cat systemctl stat; do
    src=$(command -v "$t" 2>/dev/null) && ln -sf "$src" "$onlybin/$t"
done
if PATH="$onlybin" "$BIN" --rec ai 2>/dev/null | awk -F'\t' '$1=="bench"' | grep -q .; then
    bad "the speed row is offered with no synapd-bench installed"
else
    ok "no synapd-bench, no speed row"
fi
rm -rf "$onlybin"

# ── Bootloaders ─────────────────────────────────────────────────────────────
#
# The reason these are fixture-driven rather than run against the real /boot:
# SynapseOS installs three bootloaders and every machine this project is
# developed on boots exactly one of them. The systemd-boot path shipped broken
# — the loop that was supposed to read loader/entries stopped one index short,
# and the "checked below" case was never written — and no amount of running it
# here would have caught that, because there is no systemd-boot here to run it
# against. SYN_SETTINGS_BOOT_ROOT exists so the suite can pose all three.
bootfx=$(mktemp -d)
trap 'rm -rf "$bootfx" "$SBOX"' EXIT

mkdir -p "$bootfx/limine/boot" \
         "$bootfx/limbls/boot" \
         "$bootfx/limsnap/boot" \
         "$bootfx/grub/boot/grub" \
         "$bootfx/sdb/boot/loader/entries" \
         "$bootfx/bls/boot/loader/entries" \
         "$bootfx/multi/boot/grub" \
         "$bootfx/none/boot"

printf 'timeout: 5\n/+SynapseOS\n //SynapseOS\n kernel_path: boot():/vmlinuz-linux\n' \
    > "$bootfx/limine/boot/limine.conf"
printf 'menuentry "SynapseOS" {\n linux /vmlinuz-linux root=UUID=x\n}\n' \
    > "$bootfx/grub/boot/grub/grub.cfg"
printf 'title SynapseOS\nlinux /vmlinuz-linux\ninitrd /initramfs-linux.img\n' \
    > "$bootfx/sdb/boot/loader/entries/synapseos.conf"
printf 'timeout: 5\n' > "$bootfx/multi/boot/limine.conf"
printf 'menuentry x {}\n' > "$bootfx/multi/boot/grub/grub.cfg"

# The pure kernel-install layout. This entry names neither "vmlinuz" nor the
# package — only the kernel RELEASE — so matching on the image filename cannot
# find it at all. It is why the release is carried alongside.
# ⛔ THIS ASSIGNMENT USED TO KILL THE SUITE, SILENTLY, ON HALF THE MACHINES IT
# RAN ON. The loop's last command was `[ "$(cat pkgbase)" = linux ]`, so its
# exit status is the status of the LAST directory examined — and under
# `pipefail` a failing left-hand side fails the whole pipeline, which fails the
# command substitution, which under `set -e` ends the script on an assignment.
#
# It depends entirely on what /usr/lib/modules happens to be sorted like: with
# only `linux` installed the last iteration passes and nothing is wrong. Install
# linux-cachyos beside it — 7.1.8-1-cachyos sorts after 7.1.11-arch1-1 — and the
# last iteration is the one that does not match, the run stops HERE, and the
# ~120 checks below it simply never happen. No failure, no message: the suite
# prints everything above this line and exits 0 through a `| tail`.
#
# `continue` rather than `&&` so no iteration ends on a false test, and a
# trailing `|| true` because the answer being empty is a legitimate state.
run_rel=$(for d in /usr/lib/modules/*/; do
              [ -f "$d/pkgbase" ] || continue
              [ "$(cat "$d/pkgbase")" = linux ] || continue
              basename "$d"
          done | head -1) || true
if [ -n "${run_rel:-}" ]; then
    printf 'title SynapseOS\nlinux /b153/%s/linux\ninitrd /b153/%s/initrd\n' \
        "$run_rel" "$run_rel" > "$bootfx/bls/boot/loader/entries/b153-$run_rel.conf"
fi

# ⚠ The running release is PINNED to something no package can own.
#
# "running" takes precedence over the bootable check in the state ladder, so
# on a machine booted into plain `linux` — every box here — the bootable
# answer for `linux` is unobservable, and these assertions had to accept
# "running" as a pass. That made them vacuous exactly where they mattered: the
# prefix trap below could only ever be checked on a machine booted into
# something else, and on this one it FAILED and took the package build with
# it. Pinned, every assertion below means the same thing everywhere.
boot_state() {
    SYN_SETTINGS_BOOT_ROOT="$1" \
    SYN_SETTINGS_RUNNING_RELEASE="0.0.0-synsettings-test" \
        "$BIN" --rec kernel | awk -F'\t' '$1=="linux" {print $3}'
}

# All of it rests on the `linux` package being installed; where it is not,
# every state below is "not installed" and proves nothing. Skipped rather than
# failed, the same way the BLS fixture is.
if [ "$(boot_state "$bootfx/none")" = "not installed" ]; then
    linux_here=0
    ok "boot: no linux package here; bootloader matching not exercised"
else
    linux_here=1
    # The pin must actually have taken, or everything below silently reverts
    # to the coincidence it replaced.
    if [ "$(boot_state "$bootfx/none")" = "running" ]; then
        bad "boot: SYN_SETTINGS_RUNNING_RELEASE was ignored — the checks below are vacuous"
        linux_here=0
    fi
fi

# "Bootable" is now two states: an entry exists, and it is or is not the one
# the loader will pick. Both mean the entry was found, which is what these
# assert — the default itself is tested on its own below.
is_bootable() {
    case "$1" in
        "installed, bootable"|"installed, boots by default") return 0 ;;
        *) return 1 ;;
    esac
}

if [ "$linux_here" = 1 ]; then
    for fx in limine grub sdb; do
        if is_bootable "$(boot_state "$bootfx/$fx")"; then
            ok "boot: $fx entry naming vmlinuz-linux reads as bootable"
        else
            bad "boot: $fx did not see its own entry (got '$(boot_state "$bootfx/$fx")')"
        fi
    done
fi

# systemd-boot with ONLY a Boot Loader Spec entry. Skipped rather than failed
# where the linux package owns no module tree, since the fixture cannot then be
# written — the test is that release matching works, not that a kernel is here.
if [ -n "${run_rel:-}" ] && [ "$linux_here" = 1 ]; then
    if is_bootable "$(boot_state "$bootfx/bls")"; then
        ok "boot: a BLS entry naming only the release reads as bootable"
    else
        bad "boot: BLS entry missed (got '$(boot_state "$bootfx/bls")')"
    fi
else
    ok "boot: no linux module tree here; BLS release matching not exercised"
fi

# ── limine, as the GENERATOR actually writes it ─────────────────────────────
#
# The fixture above poses only the entry syn-install writes by hand. The entry
# limine-mkinitcpio-hook writes — the thing "Make bootable" installs — looks
# nothing like it: Boot Loader Spec paths, no "vmlinuz-" prefix, no release.
# So on 2026-08-12 the button installed the hook, the hook wrote the entry, and
# the pane still said NO BOOT ENTRY and offered to fix it again. Posing only
# the shape we already handled is the same hole the systemd-boot case had.
printf 'timeout: 5\n/+SynapseOS\ncomment: machine-id=b153\n  //linux\n  comment: Kernel version: %s\n  comment: kernel-id=linux \n  protocol: linux\n  module_path: boot():/b153/linux/initramfs#aaaa\n  path: boot():/b153/linux/vmlinuz#bbbb\n' \
    "${run_rel:-0-test}" > "$bootfx/limbls/boot/limine.conf"
if [ "$linux_here" = 1 ]; then
    if is_bootable "$(boot_state "$bootfx/limbls")"; then
        ok "boot: a limine entry written by limine-mkinitcpio-hook reads as bootable"
    else
        bad "boot: generated limine entry missed (got '$(boot_state "$bootfx/limbls")')"
    fi
fi

# THE SNAPSHOT COMMENT. With limine-snapper-sync installed, limine.conf also
# carries a snapshot list, and each snapshot's comment is the pacman command
# line that made it — "install linux linux-headers". That names the package
# while booting a DIFFERENT kernel, so any whole-file search for the package
# name calls the wrong thing bootable. Only an image line counts.
printf 'timeout: 5\n/+SynapseOS\n  //linux-lts\n  comment: kernel-id=linux-lts \n  path: boot():/b153/linux-lts/vmlinuz#cccc\n     //Snapshots\n     ///620 | 2026-08-12 18:04:06\n     comment: /usr/bin/synpkg --noconfirm install linux linux-headers\n     ////SynapseOS\n     kernel_path: boot():/b153/limine_history/vmlinuz-linux-lts_sha256_dddd\n' \
    > "$bootfx/limsnap/boot/limine.conf"
if [ "$linux_here" != 1 ]; then
    ok "boot: no linux package here; the snapshot-comment trap is not exercised"
elif [ "$(boot_state "$bootfx/limsnap")" = "installed, NO BOOT ENTRY" ]; then
    ok "boot: a snapper comment naming the package is not a boot entry"
else
    bad "boot: snapshot comment read as an entry (got '$(boot_state "$bootfx/limsnap")')"
fi

# THE PREFIX TRAP. "vmlinuz-linux" is a prefix of "vmlinuz-linux-lts", so an
# unanchored search reports the stock kernel bootable on the strength of an LTS
# entry — the pane would say "bootable" about the one kernel that is not.
printf 'menuentry "SynapseOS" {\n linux /vmlinuz-linux-lts root=UUID=x\n}\n' \
    > "$bootfx/grub/boot/grub/grub.cfg"
if [ "$linux_here" != 1 ]; then
    ok "boot: no linux package here; the prefix trap is not exercised"
elif [ "$(boot_state "$bootfx/grub")" = "installed, NO BOOT ENTRY" ]; then
    ok "boot: an LTS-only entry does not make plain linux look bootable"
else
    bad "boot: prefix match leaked (got '$(boot_state "$bootfx/grub")')"
fi

# Nothing configured is an ANSWER, not a crash.
rc=0; SYN_SETTINGS_BOOT_ROOT="$bootfx/none" "$BIN" --rec kernel >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 0 ]; then
    ok "boot: a machine with no bootloader config still renders the pane"
else
    bad "boot: no-bootloader machine failed the pane (exit $rc)"
fi

# ── Which kernel boots by DEFAULT ───────────────────────────────────────────
#
# Bootable was only half of it: this box had linux-cachyos installed, with an
# entry, and limine still picking the stock kernel every time. Each loader
# keeps the answer somewhere different, and for two of the three the place it
# is READ from is not the place their own tool WRITES it — so all three are
# posed from fixtures, including the systemd-boot EFI variable, which no
# machine here can produce.
mkdir -p "$bootfx/limdef/boot" "$bootfx/limidx/boot" \
         "$bootfx/sdbdef/boot/loader/entries" \
         "$bootfx/sdbvar/boot/loader/entries" \
         "$bootfx/sdbvar/sys/firmware/efi/efivars" \
         "$bootfx/grubdef/boot/grub" "$bootfx/grubdef/etc/default"

# limine: default_entry names an entry by PATH. Two entries, and the one the
# path names is NOT the first — an index-based reading would answer the other.
lim_two() {
    printf 'timeout: 5\n%s/+SynapseOS\n  //linux-lts\n  path: boot():/b1/linux-lts/vmlinuz#a\n  //linux\n  path: boot():/b1/linux/vmlinuz#b\n' "$1"
}
lim_two "default_entry: SynapseOS/linux
" > "$bootfx/limdef/boot/limine.conf"
lim_two "" > "$bootfx/limidx/boot/limine.conf"

if [ "$linux_here" = 1 ]; then
    if [ "$(boot_state "$bootfx/limdef")" = "installed, boots by default" ]; then
        ok "default: limine default_entry by path picks the named entry"
    else
        bad "default: limine path default missed (got '$(boot_state "$bootfx/limdef")')"
    fi

    # No default_entry at all is limine's documented "entry 1", and entry 1
    # here is linux-lts. Reading the file and finding nothing must mean THAT,
    # not "the kernel you asked about".
    if [ "$(boot_state "$bootfx/limidx")" = "installed, bootable" ]; then
        ok "default: no default_entry means entry 1, which is the other kernel"
    else
        bad "default: absent default_entry mis-read (got '$(boot_state "$bootfx/limidx")')"
    fi

    # ROUND TRIP. The write is the half that cannot be checked by reading, and
    # a default written in a form the reader does not accept is exactly the
    # bug this pane shipped in pkgrel 16.
    if SYN_SETTINGS_BOOT_ROOT="$bootfx/limidx" "$BIN" default linux --as-root >/dev/null 2>&1 &&
       [ "$(boot_state "$bootfx/limidx")" = "installed, boots by default" ]; then
        ok "default: limine write is read back as the default it set"
    else
        bad "default: limine round trip failed (got '$(boot_state "$bootfx/limidx")')"
    fi

    # ...and it stays ONE line, however many times it is set.
    lines=$(grep -c '^default_entry:' "$bootfx/limidx/boot/limine.conf")
    SYN_SETTINGS_BOOT_ROOT="$bootfx/limidx" "$BIN" default linux --as-root >/dev/null 2>&1
    lines2=$(grep -c '^default_entry:' "$bootfx/limidx/boot/limine.conf")
    if [ "$lines" = 1 ] && [ "$lines2" = 1 ]; then
        ok "default: setting it twice leaves exactly one default_entry"
    else
        bad "default: default_entry accumulated ($lines then $lines2)"
    fi

    # The mode survives, for the same reason it must in /etc/default/grub: the
    # file is REPLACED by a rename, so the temp file's mode becomes the boot
    # menu's, and a temp file's mode is the umask's. Run under umask 077, which
    # is the case that shows it.
    chmod 0644 "$bootfx/limidx/boot/limine.conf"
    ( umask 077
      SYN_SETTINGS_BOOT_ROOT="$bootfx/limidx" "$BIN" default linux-lts --as-root >/dev/null 2>&1 )
    mode=$(stat -c %a "$bootfx/limidx/boot/limine.conf")
    if [ "$mode" = 644 ]; then
        ok "default: limine.conf keeps its mode through the rewrite"
    else
        bad "default: limine.conf came back as $mode, not 644"
    fi
fi

# systemd-boot: loader.conf's `default`, and the EFI variable that OVERRIDES
# it. bootctl set-default writes the variable, so a pane that read only
# loader.conf would never see its own write.
printf 'title SynapseOS\nlinux /vmlinuz-linux\n' \
    > "$bootfx/sdbdef/boot/loader/entries/arch-linux.conf"
printf 'title LTS\nlinux /vmlinuz-linux-lts\n' \
    > "$bootfx/sdbdef/boot/loader/entries/arch-lts.conf"
printf 'timeout 4\ndefault arch-linux\n' > "$bootfx/sdbdef/boot/loader/loader.conf"

cp -r "$bootfx/sdbdef/boot/loader/entries/." "$bootfx/sdbvar/boot/loader/entries/"
mkdir -p "$bootfx/sdbvar/boot/loader"
printf 'timeout 4\ndefault arch-linux\n' > "$bootfx/sdbvar/boot/loader/loader.conf"
# 4 bytes of attributes then UTF-16LE, which is the on-disk shape of an EFI
# variable — written here rather than described, because "we assumed the
# encoding" is how a reader confidently reports the wrong entry.
printf '\007\000\000\000' > "$bootfx/sdbvar/sys/firmware/efi/efivars/LoaderEntryDefault-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
printf 'arch-lts.conf' | sed 's/./&\x00/g' \
    >> "$bootfx/sdbvar/sys/firmware/efi/efivars/LoaderEntryDefault-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"

if [ "$linux_here" = 1 ]; then
    if [ "$(boot_state "$bootfx/sdbdef")" = "installed, boots by default" ]; then
        ok "default: systemd-boot reads loader.conf's default"
    else
        bad "default: loader.conf default missed (got '$(boot_state "$bootfx/sdbdef")')"
    fi
    # The variable says LTS, loader.conf says linux. The variable wins.
    if [ "$(boot_state "$bootfx/sdbvar")" = "installed, bootable" ]; then
        ok "default: LoaderEntryDefault overrides loader.conf"
    else
        bad "default: the EFI variable was ignored (got '$(boot_state "$bootfx/sdbvar")')"
    fi
fi

# grub: saved_entry in grubenv, which counts only when GRUB_DEFAULT=saved.
printf "menuentry 'SynapseOS' --class arch \$menuentry_id_option 'gnulinux-simple-x' {\n linux /vmlinuz-linux root=UUID=x\n}\nmenuentry 'LTS' \$menuentry_id_option 'gnulinux-lts-x' {\n linux /vmlinuz-linux-lts root=UUID=x\n}\n" \
    > "$bootfx/grubdef/boot/grub/grub.cfg"
printf 'saved_entry=gnulinux-simple-x\n' > "$bootfx/grubdef/boot/grub/grubenv"
printf 'GRUB_DEFAULT=saved\nGRUB_TIMEOUT=5\n' > "$bootfx/grubdef/etc/default/grub"

if [ "$linux_here" = 1 ]; then
    if [ "$(boot_state "$bootfx/grubdef")" = "installed, boots by default" ]; then
        ok "default: grub reads saved_entry when GRUB_DEFAULT=saved"
    else
        bad "default: grub saved_entry missed (got '$(boot_state "$bootfx/grubdef")')"
    fi

    # GRUB_DEFAULT=0 means grubenv is not consulted at all, so saved_entry
    # naming this kernel must NOT make it the default — that is a write that
    # would report success and change nothing that boots.
    printf 'GRUB_DEFAULT=1\n' > "$bootfx/grubdef/etc/default/grub"
    if [ "$(boot_state "$bootfx/grubdef")" = "installed, bootable" ]; then
        ok "default: grub ignores saved_entry unless GRUB_DEFAULT=saved"
    else
        bad "default: grub read grubenv it should not have (got '$(boot_state "$bootfx/grubdef")')"
    fi

fi

# ── grub, written the whole way through ─────────────────────────────────────
#
# Three privileged acts in an order that MATTERS, so they run in one child and
# are tested as one: GRUB_DEFAULT is read by grub-mkconfig at generation time,
# not by grub at boot, and the entry id has to come out of the grub.cfg that
# mkconfig has just written. Getting the order wrong produces a write that
# succeeds, reports success and changes nothing that boots.
#
# grub-mkconfig and grub-set-default are STUBS on PATH: no machine here boots
# GRUB, the real ones need root and probe every disk, and what is being tested
# is what this app does — the arguments it passes and the file it edits.
mkdir -p "$bootfx/grubw/boot/grub" "$bootfx/grubw/etc/default" "$bootfx/grubw/bin"
printf "menuentry 'SynapseOS' \$menuentry_id_option 'gnulinux-simple-x' {\n linux /vmlinuz-linux root=UUID=x\n}\nmenuentry 'Other' \$menuentry_id_option 'gnulinux-lts-x' {\n linux /vmlinuz-linux-lts root=UUID=x\n}\n" \
    > "$bootfx/grubw/boot/grub/grub.cfg"
printf '# hand-written, and it stays that way\nGRUB_DEFAULT=0\nGRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n' \
    > "$bootfx/grubw/etc/default/grub"
for stub in grub-mkconfig grub-set-default; do
    printf '#!/bin/sh\necho "%s $*" >> "$STUBLOG"\n' "$stub" > "$bootfx/grubw/bin/$stub"
    chmod +x "$bootfx/grubw/bin/$stub"
done

if [ "$linux_here" = 1 ]; then
    export STUBLOG="$bootfx/grubw/stub.log"
    : > "$STUBLOG"
    if SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
       "$BIN" default linux --as-root >/dev/null 2>&1; then
        ok "default: the grub write ran to completion"
    else
        bad "default: the grub write failed"
    fi

    if grep -q '^GRUB_DEFAULT=saved$' "$bootfx/grubw/etc/default/grub"; then
        ok "default: GRUB_DEFAULT=saved is written into /etc/default/grub"
    else
        bad "default: GRUB_DEFAULT was not set to saved"
    fi

    # The rest of that file is somebody's, and this app is a guest in it.
    if grep -q '^GRUB_TIMEOUT=5$' "$bootfx/grubw/etc/default/grub" &&
       grep -q 'quiet splash' "$bootfx/grubw/etc/default/grub" &&
       grep -q '^# hand-written' "$bootfx/grubw/etc/default/grub" &&
       [ "$(grep -c '^GRUB_DEFAULT=' "$bootfx/grubw/etc/default/grub")" = 1 ]; then
        ok "default: every other line of /etc/default/grub survives, exactly once"
    else
        bad "default: /etc/default/grub was mangled"
    fi

    # ORDER. mkconfig before set-default, or the saved entry is written into a
    # grub.cfg that has not been told to read it.
    if [ "$(sed -n 1p "$STUBLOG")" = "grub-mkconfig -o $bootfx/grubw/boot/grub/grub.cfg" ]; then
        ok "default: grub.cfg is regenerated FIRST, to the config that was found"
    else
        bad "default: wrong first step ($(sed -n 1p "$STUBLOG"))"
    fi
    if [ "$(sed -n 2p "$STUBLOG")" = "grub-set-default gnulinux-simple-x" ]; then
        ok "default: grub-set-default gets the id of the entry naming that kernel"
    else
        bad "default: wrong saved entry ($(sed -n 2p "$STUBLOG"))"
    fi

    # Idempotent: a second run must not append a second GRUB_DEFAULT.
    SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
        "$BIN" default linux --as-root >/dev/null 2>&1
    if [ "$(grep -c '^GRUB_DEFAULT=' "$bootfx/grubw/etc/default/grub")" = 1 ]; then
        ok "default: setting it twice leaves one GRUB_DEFAULT"
    else
        bad "default: GRUB_DEFAULT accumulated"
    fi

    # ── the file's MODE survives ────────────────────────────────────────────
    #
    # /etc/default/grub is replaced by a rename, so the TEMP file's mode
    # becomes the config's — and a temp file's mode comes from the umask of
    # whoever is running this, not from the file being replaced. Under a
    # restrictive umask that silently hands the config back at 0600.
    #
    # Run under `umask 077` on purpose: that is the case where getting it wrong
    # is visible, and a test at the developer's own 022 would pass either way.
    # The mode is copied fstat→fchmod, from the descriptor that was actually
    # read to the one about to be renamed over it — never stat(path) then
    # chmod(tmp), which is a time-of-check/time-of-use race (CWE-367): between
    # the two calls the name can come to mean a different file.
    printf 'GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\n' > "$bootfx/grubw/etc/default/grub"
    chmod 0640 "$bootfx/grubw/etc/default/grub"
    ( umask 077
      SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
          "$BIN" default linux --as-root >/dev/null 2>&1 )
    mode=$(stat -c %a "$bootfx/grubw/etc/default/grub")
    if [ "$mode" = 640 ]; then
        ok "default: /etc/default/grub keeps its mode through the rewrite"
    else
        bad "default: /etc/default/grub came back as $mode, not 640"
    fi

    # A COMMENTED example is not a setting, and turning one into a live line is
    # a change nobody made.
    printf '#GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\n' > "$bootfx/grubw/etc/default/grub"
    SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
        "$BIN" default linux --as-root >/dev/null 2>&1
    if grep -q '^#GRUB_DEFAULT=0$' "$bootfx/grubw/etc/default/grub" &&
       grep -q '^GRUB_DEFAULT=saved$' "$bootfx/grubw/etc/default/grub"; then
        ok "default: a commented GRUB_DEFAULT is left alone and a real one added"
    else
        bad "default: the commented example was rewritten"
    fi

    # The dialogue must SHOW those three acts. "pkexec syn-settings --as-root"
    # is a true description of what runs and says nothing about what it does.
    plan=$(SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
           "$BIN" -n default linux 2>/dev/null)
    if printf '%s' "$plan" | grep -q '^step1.*GRUB_DEFAULT=saved' &&
       printf '%s' "$plan" | grep -q '^step2.*grub-mkconfig' &&
       printf '%s' "$plan" | grep -q '^step3.*grub-set-default'; then
        ok "default: the confirmation lists all three privileged steps"
    else
        bad "default: the confirmation hid what the child would do"
    fi

    # ...and asking what it would do must not DO it.
    printf 'GRUB_DEFAULT=0\n' > "$bootfx/grubw/etc/default/grub"
    SYN_SETTINGS_BOOT_ROOT="$bootfx/grubw" PATH="$bootfx/grubw/bin:$PATH" \
        "$BIN" -n default linux >/dev/null 2>&1
    if grep -q '^GRUB_DEFAULT=0$' "$bootfx/grubw/etc/default/grub"; then
        ok "default: --dry-run changes nothing"
    else
        bad "default: --dry-run edited /etc/default/grub"
    fi
    unset STUBLOG
fi

# ── Bluetooth on a machine that has none ────────────────────────────────────
#
# THE HANG THAT STOPPED A BUILD. `bluetoothctl show` talks to BlueZ over D-Bus,
# and on a machine with no adapter — every VM, and plenty of desktops — the
# service is inactive and that call NEVER RETURNS. It wedged the Bluetooth
# pane, and through the pane this suite, and through the suite a package build:
# 934 seconds and rising, zero I/O, stuck on one read.
#
# Every box this project is developed on has Bluetooth, which is exactly why
# the fixture root exists: the case that breaks is the one the hardware here
# cannot show.
btfx=$(mktemp -d)
mkdir -p "$btfx/sys/class"          # no bluetooth subsystem at all
out=$(SYN_SETTINGS_SYS_ROOT="$btfx" "$BIN" --rec bluetooth 2>/dev/null)
if printf '%s' "$out" | grep -q 'no adapter'; then
    ok "bluetooth: no adapter is reported, not asked about"
else
    bad "bluetooth: a machine with no adapter did not say so"
fi

mkdir -p "$btfx/sys/class/bluetooth"   # subsystem present, still no hardware
out=$(SYN_SETTINGS_SYS_ROOT="$btfx" "$BIN" --rec bluetooth 2>/dev/null)
printf '%s' "$out" | grep -q 'no adapter' \
    && ok "bluetooth: an empty subsystem is no adapter either" \
    || bad "bluetooth: an empty /sys/class/bluetooth was treated as an adapter"

# And the belt to that pair of braces: a command that never answers must be
# GIVEN UP ON rather than waited for. Posed with an adapter present and a
# bluetoothctl that sleeps, at a budget short enough to test.
mkdir -p "$btfx/sys/class/bluetooth/hci0" "$btfx/bin"
printf '#!/bin/sh\nsleep 3600\n' > "$btfx/bin/bluetoothctl"
chmod +x "$btfx/bin/bluetoothctl"
start=$SECONDS
err=$(SYN_SETTINGS_SYS_ROOT="$btfx" SYN_SETTINGS_CMD_TIMEOUT_MS=400 \
      PATH="$btfx/bin:$PATH" "$BIN" --rec bluetooth 2>&1 >/dev/null)
took=$((SECONDS - start))
if printf '%s' "$err" | grep -q "did not answer" && [ "$took" -lt 10 ]; then
    ok "a command that never answers is given up on, and says so"
else
    bad "a hanging command was waited for (${took}s, stderr: ${err:-none})"
fi
rm -rf "$btfx"

# ── A config this pane may not READ ─────────────────────────────────────────
#
# THE BUG THESE EXIST FOR. grub-mkconfig writes grub.cfg inside an
# unconditional `umask 077`, and syn-install creates it fresh in the chroot, so
# /boot/grub/grub.cfg is 0600 root:root on every GRUB install — while the pane
# reads it as the user. fopen returned NULL, the scanners called that "no", and
# the pane reported NO BOOT ENTRY about the kernel the machine was RUNNING,
# offered Make bootable for ever, and never once offered Make default, which is
# gated on a definite yes.
#
# Every fixture in this file is mode 0644, which is exactly why the suite could
# not see it: a permission the tests never pose cannot fail.
mkdir -p "$bootfx/grubperm/boot/grub" "$bootfx/grubperm/etc/default" \
         "$bootfx/grubperm/bin"
printf "menuentry 'SynapseOS' \$menuentry_id_option 'gnulinux-simple-x' {\n linux /boot/vmlinuz-linux root=UUID=x\n}\n" \
    > "$bootfx/grubperm/boot/grub/grub.cfg"
printf 'GRUB_DEFAULT=0\n' > "$bootfx/grubperm/etc/default/grub"
for stub in grub-mkconfig grub-set-default; do
    printf '#!/bin/sh\nexit 0\n' > "$bootfx/grubperm/bin/$stub"
    chmod +x "$bootfx/grubperm/bin/$stub"
done

# Mode 000 is how an unprivileged reader experiences a root-only file. It is
# not how ROOT experiences one — root ignores the bits entirely — so the
# privileged half is posed separately, at 0600, further down.
if [ "$linux_here" = 1 ] && [ "$(id -u)" != 0 ]; then
    chmod 000 "$bootfx/grubperm/boot/grub/grub.cfg"
    st=$(boot_state "$bootfx/grubperm")
    if [ "$st" = "installed, ENTRY UNKNOWN" ]; then
        ok "boot: a config it may not read is not a config that says no"
    else
        bad "boot: unreadable config reported as '$st'"
    fi

    # And the row must still offer BOTH actions: on this very machine the
    # action is what makes the config readable, so withholding it until the
    # config can be read is a lock whose key is inside it.
    act=$(SYN_SETTINGS_BOOT_ROOT="$bootfx/grubperm" \
          SYN_SETTINGS_RUNNING_RELEASE="0.0.0-synsettings-test" \
          "$BIN" --rec kernel | awk -F'\t' '$1=="linux" {print $5}')
    if printf '%s' "$act" | grep -q 'boot:linux' &&
       printf '%s' "$act" | grep -q 'default:linux'; then
        ok "boot: a blind row still offers the actions that would fix it"
    else
        bad "boot: blind row offered '$act'"
    fi

    # The dialogue must NAME the mode change. It is a privileged act, and the
    # dry-run that fills the dialogue runs unprivileged against the one file it
    # cannot read — so the step is stated with its condition rather than
    # dropped from the list.
    if SYN_SETTINGS_BOOT_ROOT="$bootfx/grubperm" PATH="$bootfx/grubperm/bin:$PATH" \
       "$BIN" -n boot linux 2>/dev/null | grep -q '^step2	would write: mode 0644'; then
        ok "boot: the confirmation names the mode change too"
    else
        bad "boot: the mode change was hidden from the confirmation"
    fi
else
    ok "boot: skipped the unreadable-config checks (root, or no linux package)"
fi

# The repair, from the privileged half. 0600 is the faithful pose here: root
# can read such a file, and the question is whether it puts the mode right.
if [ "$linux_here" = 1 ]; then
    chmod 600 "$bootfx/grubperm/boot/grub/grub.cfg"
    SYN_SETTINGS_BOOT_ROOT="$bootfx/grubperm" PATH="$bootfx/grubperm/bin:$PATH" \
        "$BIN" boot linux --as-root >/dev/null 2>&1
    mode=$(stat -c %a "$bootfx/grubperm/boot/grub/grub.cfg")
    if [ "$mode" = 644 ]; then
        ok "boot: the privileged half makes grub.cfg readable"
    else
        bad "boot: grub.cfg left at $mode — the pane stays blind"
    fi

    # Once, and it STAYS: grub-mkconfig's last act truncates the existing file
    # in place, which keeps the mode it already has. Only a file it has to
    # CREATE comes back at 0600.
    printf "menuentry 'SynapseOS' \$menuentry_id_option 'gnulinux-simple-x' {\n linux /boot/vmlinuz-linux root=UUID=x\n}\n" \
        > "$bootfx/grubperm/boot/grub/grub.cfg.new"
    ( umask 077
      cat "$bootfx/grubperm/boot/grub/grub.cfg.new" \
        > "$bootfx/grubperm/boot/grub/grub.cfg" )
    rm -f "$bootfx/grubperm/boot/grub/grub.cfg.new"
    if [ "$(stat -c %a "$bootfx/grubperm/boot/grub/grub.cfg")" = 644 ]; then
        ok "boot: the widened mode survives a regeneration"
    else
        bad "boot: a regeneration took the mode back"
    fi

    # NOT DONE BLIND. A configured GRUB password lives in grub.cfg as a
    # password_pbkdf2 hash; publishing that to every local account is a real
    # loss for a pane's convenience.
    printf "menuentry 'x' \$menuentry_id_option 'y' {\n linux /boot/vmlinuz-linux\n}\npassword_pbkdf2 root grub.pbkdf2.sha512.10000.DEADBEEF\n" \
        > "$bootfx/grubperm/boot/grub/grub.cfg"
    chmod 600 "$bootfx/grubperm/boot/grub/grub.cfg"
    out=$(SYN_SETTINGS_BOOT_ROOT="$bootfx/grubperm" PATH="$bootfx/grubperm/bin:$PATH" \
          "$BIN" boot linux --as-root 2>&1)
    if [ "$(stat -c %a "$bootfx/grubperm/boot/grub/grub.cfg")" = 600 ] &&
       printf '%s' "$out" | grep -q 'GRUB password'; then
        ok "boot: a configured GRUB password keeps grub.cfg root-only, and says so"
    else
        bad "boot: published a grub.cfg carrying a password hash"
    fi
fi

# Each loader gets ITS OWN mechanism, and none of them is the other's.
for pair in "limdef limine default_entry" "sdbdef systemd-boot bootctl" ; do
    set -- $pair
    if SYN_SETTINGS_BOOT_ROOT="$bootfx/$1" "$BIN" -n default linux 2>/dev/null | grep -q "$3"; then
        ok "default: $2 is set through $3"
    else
        bad "default: $2 did not name $3"
    fi
done

# The confirmation gate is the C binary's, not the dialogue's.
rc=0; SYN_SETTINGS_BOOT_ROOT="$bootfx/limdef" "$BIN" default linux >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "default: refuses to change the default without --confirm"
else
    bad "default: changed the default without --confirm (exit $rc)"
fi

# ── The actions a kernel row offers MATCH ITS STATE ─────────────────────────
#
# The pane emitted one token, `pkg:<name>`, for every row that was not asking
# to be made bootable, and the GUI answered it by drawing an Install button AND
# a Remove button — so a kernel that was not installed offered to remove
# itself, and an installed one offered to install itself again. Reported
# 2026-08-12: "the install and remove button disregard actual state".
#
# Read straight off the real pane: every row's state and its actions have to
# agree, whatever this machine happens to have installed.
kact_fail=""
while IFS=$'\t' read -r kname _ kstate _ kaction; do
    case "$kname" in -|kernel) continue ;; esac
    case "$kstate" in
        "not installed")
            case " $kaction " in
                *" remove:"*) kact_fail="$kname is not installed and offers remove" ;;
            esac
            case " $kaction " in
                *" install:$kname "*) ;;
                *) kact_fail="$kname is not installed and does not offer install" ;;
            esac ;;
        running)
            case " $kaction " in
                *" remove:"*) kact_fail="$kname is RUNNING and offers remove" ;;
            esac ;;
        installed*)
            case " $kaction " in
                *" install:"*) kact_fail="$kname is installed and offers install" ;;
            esac
            case " $kaction " in
                *" remove:$kname "*) ;;
                *) kact_fail="$kname is installed, not running, and does not offer remove" ;;
            esac ;;
    esac
done < <("$BIN" --rec kernel | awk -F'\t' 'NR>1 {print $1"\t"$2"\t"$3"\t"$4"\t "$5" "}')
if [ -z "$kact_fail" ]; then
    ok "kernel: every row's actions match its state"
else
    bad "kernel: $kact_fail"
fi

# ── The confirmation gate ───────────────────────────────────────────────────
#
# The GUI shows a dialogue, but the binary is the boundary. A confirmation that
# only exists in QML is one that anything else can skip, so it is enforced here
# and tested here. Without --confirm nothing may run, and the exit must be 2
# (refused) rather than 0 with a silent no-op.
rc=0
SYN_SETTINGS_BOOT_ROOT="$bootfx/grub" "$BIN" boot linux >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "boot: refuses to change anything without --confirm"
else
    bad "boot: ran without --confirm (exit $rc)"
fi

# And the refusal must SAY what it would have done, or the GUI has nothing to
# put in the dialogue and the user has nothing to approve.
#
# Captured into a variable rather than piped into grep: this command exits 2 on
# purpose, `set -o pipefail` is on, and a pipeline reports the FIRST non-zero
# status — so `"$BIN" boot linux | grep -q x` returns 2 even when grep matched,
# and the check fails for a reason that has nothing to do with the output.
refusal=$(SYN_SETTINGS_BOOT_ROOT="$bootfx/grub" "$BIN" boot linux 2>&1 || true)
if grep -qF 'grub-mkconfig' <<<"$refusal"; then
    ok "boot: the refusal names the command it would run"
else
    bad "boot: the refusal did not name the command"
fi

# Each bootloader gets ITS OWN mechanism. Getting this wrong means running
# grub-mkconfig on a limine machine, which succeeds and changes nothing.
#
# grub goes through this binary under pkexec rather than calling grub-mkconfig
# directly, because generating the config is only half of the act — see the
# mode work below — so what the dialogue must show is the STEP, not the
# command. The step is produced by the code that performs it.
if SYN_SETTINGS_BOOT_ROOT="$bootfx/grub" "$BIN" -n boot linux \
     | grep -q '^step1	would run: grub-mkconfig -o '; then
    ok "boot: grub gets grub-mkconfig"
else
    bad "boot: wrong mechanism for grub"
fi
if [ -n "${run_rel:-}" ]; then
    if SYN_SETTINGS_BOOT_ROOT="$bootfx/sdb" "$BIN" -n boot linux \
         | grep -q '^command	pkexec kernel-install add '; then
        ok "boot: systemd-boot gets kernel-install"
    else
        bad "boot: wrong mechanism for systemd-boot"
    fi
fi
if SYN_SETTINGS_BOOT_ROOT="$bootfx/limine" "$BIN" -n boot linux \
     | grep -qE '^command	(pkexec limine-update|synpkg( --[a-z]+)* install limine-mkinitcpio-hook)'; then
    ok "boot: limine gets limine-update or the hook that provides it"
else
    bad "boot: wrong mechanism for limine"
fi

# ⚠ --noconfirm is LOAD-BEARING here for the same reason it is on `pkg install`
# — and this is the check that was missing when it was. The pattern above
# tolerates any flags, so it passed happily while "Make bootable" authenticated
# through polkit three times on 2026-08-12 and installed nothing: synpkg's
# confirm() refuses with no terminal to ask in, and a declined transaction was
# a zero exit. Only assert it on the branch that actually invokes synpkg — a
# machine with limine-update already installed builds a pkexec command instead.
bootcmd=$(SYN_SETTINGS_BOOT_ROOT="$bootfx/limine" "$BIN" -n boot linux | grep '^command	')
case "$bootcmd" in
*synpkg*)
    case "$bootcmd" in
    *"--noconfirm"*) ok "boot: the synpkg install passes --noconfirm" ;;
    *) bad "boot: synpkg install dropped --noconfirm — it will install nothing" ;;
    esac
    # Globals must precede the verb; synpkg stops parsing them at the first
    # non-option argument, so "install --noconfirm" is a flag it never sees.
    case "$bootcmd" in
    *"--noconfirm"*install*) ok "boot: --noconfirm comes before the verb" ;;
    *) bad "boot: --noconfirm lands after 'install', where synpkg ignores it" ;;
    esac
    ;;
*)
    skip "boot: limine-update is installed, so no synpkg install to check"
    ;;
esac

# With several bootloaders configured, picking one for the user means picking
# which config file to rewrite. Being wrong there is the failure this pane
# exists to prevent, so it must refuse rather than guess.
rc=0
SYN_SETTINGS_BOOT_ROOT="$bootfx/multi" "$BIN" boot linux --confirm >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 2 ]; then
    ok "boot: refuses to guess between two configured bootloaders"
else
    bad "boot: picked a bootloader on its own (exit $rc)"
fi
if SYN_SETTINGS_BOOT_ROOT="$bootfx/multi" "$BIN" -n boot linux --loader grub \
     | grep -q '^loader	grub'; then
    ok "boot: --loader resolves the ambiguity"
else
    bad "boot: --loader did not select the named bootloader"
fi

# boot is restricted to the kernels this pane manages, exactly as pkg is. A GUI
# row must never become a way to run a boot-config generator against an
# arbitrary name.
for evil in "firefox" "base" "../../etc/passwd" "linux-lts-evil"; do
    rc=0
    SYN_SETTINGS_BOOT_ROOT="$bootfx/grub" "$BIN" boot "$evil" --confirm >/dev/null 2>&1 || rc=$?
    if [ "$rc" -eq 2 ]; then
        ok "boot refused: $evil"
    else
        bad "boot accepted a name outside the kernel list: $evil (exit $rc)"
    fi
done

# ── settings this session cannot use ────────────────────────────────────────
#
# A handful of settings here are synui's alone — the clock format, the terminal
# synui launches — because they are written into synui's own configuration. On
# a SynapseOS box running KDE or GNOME the write succeeds and NOTHING changes:
# no part of that session reads the file. That is the worst failure a settings
# app has, and it is invisible, so it is tested rather than trusted.
#
# The environment is forced both ways. Testing only the current session would
# pass on any developer box and cover nothing: this machine is synui, so the
# blocked branch would never run.
#
# XDG_RUNTIME_DIR goes too. Without it the socket probe would still find a live
# synui through $XDG_RUNTIME_DIR/synui-0.sock and report "synui" no matter what
# XDG_CURRENT_DESKTOP says — the check would pass while testing nothing.
as_desktop() {
    env -u SYNUI_SOCKET -u WAYLAND_DISPLAY -u XDG_RUNTIME_DIR \
        XDG_CURRENT_DESKTOP="$1" "$BIN" "${@:2}"
}
cell() { awk -F'\t' -v k="$2" -v c="$3" '$1 == k { print $c }' <<<"$1"; }

for de in GNOME KDE; do
    t=$(as_desktop "$de" --rec time)
    n=0
    for key in time-format time-seconds date-format; do
        [ "$(cell "$t" "$key" 4)" = "unavailable:$de" ] && n=$((n + 1))
    done
    [ "$n" = 3 ] && ok "$de: all three clock knobs are marked unavailable" \
                 || bad "$de: only $n/3 clock knobs are marked unavailable"

    # The reason has to NAME the desktop. "synui only" alone leaves somebody
    # looking for a synui they are already running.
    case "$(cell "$t" time-format 3)" in
        *"$de"*) ok "$de: the reason names the desktop in the way" ;;
        *)       bad "$de: the detail column does not name $de" ;;
    esac

    a=$(as_desktop "$de" --rec apps)
    [ "$(cell "$a" Terminal 6)" = "unavailable:$de" ] \
        && ok "$de: the terminal role is marked unavailable" \
        || bad "$de: the terminal role still offers a write"

    # And ONLY that one. Every other role is decided by mimeapps.list, which
    # every desktop reads — greying those would be a regression that took a
    # working setting away from KDE and GNOME users.
    blocked=$(tail -n +2 <<<"$a" | awk -F'\t' '$6 ~ /^unavailable:/ { print $1 }' | tr '\n' ' ')
    [ "$blocked" = "Terminal " ] \
        && ok "$de: no other application role was greyed with it" \
        || bad "$de: greyed roles are '$blocked', expected only Terminal"

    # "not driven" claims the head is dark. Under another compositor that is
    # false — it is scanning out perfectly well, this just cannot see it — and
    # the protocol already has a value for "cannot be answered here": "-".
    d=$(as_desktop "$de" --rec display)
    if grep -q 'not driven' <<<"$d"; then
        bad "$de: the display pane still says 'not driven' for another compositor"
    else
        ok "$de: the compositor columns read '-' rather than claiming a dark head"
    fi
done

# Both names synui logs in under. greetd exports "synui"; a display manager
# reading the session file exports "SynapseOS". Matching one of them would grey
# every synui-only row on half of the login paths — and the half that broke
# would be whichever one the developer does not use.
for name in synui SynapseOS synui:wlroots ubuntu:SynapseOS; do
    v=$(cell "$(as_desktop "$name" --rec time)" time-format 4)
    [ "$v" = "choice:time-format" ] \
        && ok "XDG_CURRENT_DESKTOP=$name is recognised as synui" \
        || bad "XDG_CURRENT_DESKTOP=$name greyed a synui row ($v)"
done

# The distributions that prepend to the list prepend their OWN brand, so the
# desktop is the LAST component. Reading the first names "ubuntu" as the thing
# in the way, which is not a desktop anybody can go and change.
v=$(cell "$(as_desktop ubuntu:GNOME --rec time)" time-format 4)
[ "$v" = "unavailable:GNOME" ] \
    && ok "ubuntu:GNOME is named as GNOME, not as ubuntu" \
    || bad "ubuntu:GNOME resolved to '$v'"

# No graphical session at all is deliberately NOT a refusal: over SSH or on a
# TTY the write still lands in synui's config and applies at the next synui
# login, which is a reasonable thing to do. Greying it there would take the CLI
# away from the case a settings tool is most often needed in.
v=$(env -u SYNUI_SOCKET -u WAYLAND_DISPLAY -u XDG_RUNTIME_DIR \
        -u XDG_CURRENT_DESKTOP "$BIN" --rec time | awk -F'\t' '$1=="time-format"{print $4}')
[ "$v" = "choice:time-format" ] \
    && ok "a TTY with no desktop is not a refusal" \
    || bad "no desktop greyed a synui row ($v)"

# The CLI has no grey. It must SAY that the write it just made is not the one
# that changes the screen, or it reports success and does nothing visible.
out=$(as_desktop GNOME --dry-run set time-format 24 2>&1 || true)
case "$out" in
    *would\ write*) ok "--dry-run still changes nothing under another desktop" ;;
    *)              bad "dry-run set time-format printed: $out" ;;
esac

# ── the window follows the desktop font ─────────────────────────────────────
# This pane is where the font gets PICKED, so it is the one window that must
# never drift from font.state. The file carries the desktop's family AND its
# text scale; it is deliberately not a key in theme.json, because the font
# outlives a theme switch.
#
# Qt resolves an application's default font ONCE at startup, so both have to be
# BINDINGS on every Text. A bare `font.pixelSize: 13` or a literal family is the
# regression, and it fails silently — the window just stops moving with the
# desktop, which is how syn-arsenal and synpkg behaved until 2026-08-11.
# ── the assistant's backend and its API key ─────────────────────────────────
#
# `vibe provider` and `vibe key` have worked from a terminal for a while; this
# is the half that makes them reachable. velle, 2026-08-28: "add gui setup for
# cloud backends".
QMLA="$(dirname "$0")/../data/syn-settings.qml"
if [ -f "$QMLA" ]; then
    grep -q 'actionHas(root.selAction, "secret")' "$QMLA" \
        || bad "the QML has no button for the secret verb — the key row would
       highlight and nothing would happen"

    # ⛔ THE KEY MUST NOT REACH argv. /proc/<pid>/cmdline is world-readable;
    # /proc/<pid>/environ is 0400. A `set`-style write would put a live API key
    # where every account on the machine can read it.
    grep -q 'SYN_SETTINGS_SECRET' "$QMLA" \
        || bad "the key is not passed in the environment — if it went through
       runWrite() it would be an argv element, and world-readable while it ran"
    grep -q 'runSecretWrite(\["assistant-key"' "$QMLA" \
        || bad "the key button does not use runSecretWrite()"

    # ⛔ AND IT MUST NOT BE ON SCREEN, in a window people screenshot to ask for
    # help with it.
    grep -q 'TextInput.Password' "$QMLA" \
        || bad "the key field is not masked"

    # ⛔ NOR PREFILLED. A key row's `value` is where the key LIVES — "keyring",
    # "file" — never the key. Seeded into the box, the next Save stores that
    # word AS the key.
    grep -q 'actionHas(a, "secret") ? "" : root.selValue' "$QMLA" \
        || bad "the secret field is prefilled from the row's value — which is
       the word 'keyring', and Save would store it as the key"

    grep -qE '"enroll", *"forget", *"secret"' "$QMLA" \
        || bad "secret is not in applyBtn's exclusion list — the row would draw
       a meaningless second Apply beside Save key"
    ok "the key field is masked, empty, and never passed in argv"
fi

# The provider list is vibe's, and a name it does not know is a dead button.
refuses "assistant-backend refuses a provider vibe does not know" 2 \
        set assistant-backend not-a-provider
refuses "assistant-key refuses a provider that takes no key" 2 \
        assistant-key synapd
refuses "assistant-key with no provider is refused" 2 assistant-key

# ── the fingerprint pane ────────────────────────────────────────────────────
#
# ⛔ THIS BOX HAS NO READER AND NO fprintd, which is exactly why these are here.
# The generic "every verb the reader emits appears in the QML" check can only
# see what this machine's pane actually printed — one `unavailable:` row — so it
# proves nothing about `enroll:` and `forget:`, the two verbs that only appear
# in front of hardware. A dead button would ship unnoticed on the developer's
# desktop and be found by the one person with a ThinkPad.
QML="$(dirname "$0")/../data/syn-settings.qml"
if [ -f "$QML" ]; then
    grep -q 'actionHas(root.selAction, "enroll")' "$QML" \
        || bad "the QML has no button for the enroll verb — the row would
       highlight, the strip would open, and nothing would happen"
    grep -q 'actionHas(root.selAction, "forget")' "$QML" \
        || bad "the QML has no button for the forget verb"
    # ⚠ THE SECOND EDIT PEOPLE FORGET. A verb missing from this list draws
    # "Apply" as well as its own button, and Apply builds a command for a verb
    # it does not understand.
    grep -qE '"enroll", *"forget"' "$QML" \
        || bad "enroll/forget are not in applyBtn's exclusion list — the row
       would draw a second, meaningless Apply button beside the real one"
    ok "the fingerprint verbs have buttons and are excluded from Apply"
fi

# The argument is an allowlist, not a passthrough: it becomes an argv element.
#
refuses "enroll refuses a finger fprintd does not know" 2 enroll not-a-finger
refuses "enroll with no finger is refused"              2 enroll ""

# ⛔ `forget <finger>` MUST NOT LOOK LIKE IT WORKS. fprintd removes a user's
# prints together, so a per-finger spelling would be a command that silently
# destroys nine more than it names.
refuses "forget refuses a single finger, which it cannot do" 2 \
        forget right-index-finger

# ── Startup ─────────────────────────────────────────────────────────────────
#
# The writer edits a hand-written synuirc, so every write runs against a copy
# in a temp config home: other keys, comments and blank lines must come back
# byte for byte. XDG_CONFIG_DIRS and the system synuirc are pointed into the
# same sandbox. User units are only ever driven with --dry-run — a real
# `systemctl --user enable` here would switch the tester's own services.
stc=$(mktemp -d)
mkdir -p "$stc/cfg/synui" "$stc/cfg/autostart" "$stc/xdg/autostart"
cat > "$stc/cfg/synui/synuirc" <<'RC'
# a comment that mentions autostart = not-a-line
terminal = syntty

autostart = synui-bar
border_color_focus = #ff296d
autostart = /usr/bin/true --flag   # synui cuts here
RC
cp "$stc/cfg/synui/synuirc" "$stc/orig"
S() { XDG_CONFIG_HOME="$stc/cfg" XDG_CONFIG_DIRS="$stc/xdg" XDG_CURRENT_DESKTOP=SynapseOS \
      SYN_SETTINGS_SYSTEM_SYNUIRC="$stc/no-such-file" "$BIN" "$@"; }
tok() { S --rec startup | awk -F'\t' -v k="$1" '$2 == k { print $6 }' \
        | tr ' ' '\n' | sed -n 's/^toggle://p'; }

rows=$(S --rec startup | awk -F'\t' '$1 == "autostart" { print $2 "=" $3 }' | tr '\n' ' ')
[ "$rows" = "synui-bar=on /usr/bin/true --flag=on " ] \
    && ok "startup: reads synui's list the way synui does (comments skipped, ' #' cuts)" \
    || bad "startup: autostart rows were '$rows'"

S set autostart-add "foo --bar" >/dev/null 2>&1
# ⚠ diff exits 1 when the files differ — the case being asserted — and under
# pipefail that fails any pipeline it starts. Captured first for that reason.
dd=$(diff "$stc/orig" "$stc/cfg/synui/synuirc" || true)
grep -qx '> autostart = foo --bar' <<<"$dd" \
    && [ "$(grep -c '^[<>]' <<<"$dd")" = 1 ] \
    && ok "startup: add appends one line and touches nothing else" \
    || bad "startup: add changed more than one line"
t=$(tok "foo --bar")
[ "$t" = "autostart/foo%20--bar" ] && ok "startup: the command travels percent-encoded" \
    || bad "startup: the token was '$t'"
S set "$t" off >/dev/null 2>&1
grep -qx '#off: autostart = foo --bar' "$stc/cfg/synui/synuirc" \
    && [ "$(S --rec startup | awk -F'\t' '$2 == "foo --bar" { print $3 }')" = off ] \
    && ok "startup: off comments the line out and reads back as off" \
    || bad "startup: off did not leave a #off: line"
S set "$t" on >/dev/null 2>&1
grep -qx 'autostart = foo --bar' "$stc/cfg/synui/synuirc" \
    && ok "startup: on puts the same line back" || bad "startup: on did not restore it"
S set "$t" remove >/dev/null 2>&1
cmp -s "$stc/orig" "$stc/cfg/synui/synuirc" \
    && ok "startup: remove gives back the original file byte for byte" \
    || bad "startup: remove left the file different"

refuses_s() { local d=$1 rc=0; shift; S "$@" >/dev/null 2>&1 || rc=$?
              [ "$rc" = 2 ] && ok "$d" || bad "$d (exit $rc)"; }
refuses_s "startup: a ' #' in a command is refused — synui would cut it"  set autostart-add "prog #x"
refuses_s "startup: a command past 127 bytes is refused"                 set autostart-add "$(printf 'x%.0s' $(seq 128))"
refuses_s "startup: a command with a leading space is refused"           set autostart-add " prog"
refuses_s "startup: an empty command is refused"                         set autostart-add ""
refuses_s "startup: switching off a command that is not there is refused" set autostart/nope off
cmp -s "$stc/orig" "$stc/cfg/synui/synuirc" && ok "startup: ...and no refusal wrote anything" \
    || bad "startup: a refused write changed the file"

# The cap is synui's: 32 running lines, and the 33rd would never start.
{ for i in $(seq 32); do echo "autostart = prog$i"; done; } > "$stc/cfg/synui/synuirc"
refuses_s "startup: a 33rd running program is refused" set autostart-add prog33
S --rec startup | awk -F'\t' '$1 == "add" { print $6 }' | grep -qx -- '-' \
    && ok "startup: ...and the add row says the list is full instead of offering a box" \
    || bad "startup: the add row still offers a box with 32 running"
S set autostart/prog1 off >/dev/null 2>&1; S set autostart-add prog33 >/dev/null 2>&1
grep -qx 'autostart = prog33' "$stc/cfg/synui/synuirc" \
    && ok "startup: switching one off makes room" || bad "startup: room was not made"

# No synuirc at all: synui runs `autostart = syntty`, and a first write keeps it.
rm -f "$stc/cfg/synui/synuirc"
S --rec startup | awk -F'\t' '$1 == "autostart" { print $2 $6 }' | grep -qx 'syntty-' \
    && ok "startup: with no synuirc the built-in default is shown, and not switchable" \
    || bad "startup: the built-in default row is missing or switchable"
S set autostart-add foo >/dev/null 2>&1
[ "$(grep -c '^autostart = ' "$stc/cfg/synui/synuirc")" = 2 ] \
    && grep -qx 'autostart = syntty' "$stc/cfg/synui/synuirc" \
    && ok "startup: a first write keeps the default synui was already running" \
    || bad "startup: a first write dropped syntty"

# No user file, but a system one: that is what synui reads, and where a first
# write starts from.
rm -f "$stc/cfg/synui/synuirc"
printf 'autostart = sysbar\ntheme = prism\n' > "$stc/sys"
SYS() { XDG_CONFIG_HOME="$stc/cfg" XDG_CONFIG_DIRS="$stc/xdg" SYN_SETTINGS_SYSTEM_SYNUIRC="$stc/sys" "$BIN" "$@"; }
SYS set autostart-add foo >/dev/null 2>&1
grep -qx 'autostart = sysbar' "$stc/cfg/synui/synuirc" && grep -qx 'theme = prism' "$stc/cfg/synui/synuirc" \
    && grep -qx 'autostart = foo' "$stc/cfg/synui/synuirc" && [ "$(cat "$stc/sys")" = "$(printf 'autostart = sysbar\ntheme = prism')" ] \
    && ok "startup: a first write starts from /etc/synui/synuirc and leaves it untouched" \
    || bad "startup: the system synuirc was not the starting point, or was changed"

# XDG autostart: the spec's own rules decide what a session would start.
cp "$stc/orig" "$stc/cfg/synui/synuirc"
mk() { printf '[Desktop Entry]\nType=Application\nName=%s\nExec=%s\n%s\n' "$2" "$3" "${4:-}" > "$1"; }
mk "$stc/cfg/autostart/mine.desktop"        Mine   "/usr/bin/env %U"
mk "$stc/xdg/autostart/kdeonly.desktop"     KdeOnly "/usr/bin/env" "OnlyShowIn=KDE;"
mk "$stc/xdg/autostart/hidden.desktop"      Hidden "/usr/bin/env" "Hidden=true"
mk "$stc/xdg/autostart/gone.desktop"        Gone   "/nonexistent/prog --x"
mk "$stc/xdg/autostart/xdg-user-dirs.desktop" Dirs "/usr/bin/env"
mk "$stc/xdg/autostart/sys.desktop"         Sys    "/usr/bin/env"
mk "$stc/cfg/autostart/sys.desktop"         Sys    "/usr/bin/env" "Hidden=true"
x=$(S --rec startup | awk -F'\t' '$1 == "xdg" { print $2 }' | tr '\n' ' ')
[ "$x" = "Mine " ] \
    && ok "startup: XDG entries filtered by Hidden, OnlyShowIn, a missing program, plumbing and a user override" \
    || bad "startup: XDG rows were '$x'"
S set "$(tok Mine)" on >/dev/null 2>&1
grep -qx 'autostart = /usr/bin/env' "$stc/cfg/synui/synuirc" \
    && ok "startup: switching an XDG entry on copies its command, field codes stripped" \
    || bad "startup: the XDG entry's command did not reach synuirc"
[ -z "$(S --rec startup | awk -F'\t' '$1 == "xdg"')" ] \
    && ok "startup: ...and it is then a synui row, not an XDG one" \
    || bad "startup: an adopted XDG entry is still listed as never running"

# User units: dry-run only.
out=$("$BIN" --dry-run set user-unit/syncthing.service on 2>&1)
[ "$out" = "would run: systemctl --user enable --now syncthing.service" ] \
    && ok "startup: a service is enabled and started together" \
    || bad "startup: user-unit on would run '$out'"
out=$("$BIN" --dry-run set user-unit/syncthing.service off 2>&1)
[ "$out" = "would run: systemctl --user disable --now syncthing.service" ] \
    && ok "startup: ...and disabled and stopped together" \
    || bad "startup: user-unit off would run '$out'"
refuses "startup: session plumbing is not switchable" 2 --dry-run set user-unit/pipewire.service off
refuses "startup: a template unit is refused"         2 --dry-run set user-unit/foo@.service on
refuses "startup: a unit name with a slash is refused" 2 --dry-run set user-unit/../x.service on
refuses "startup: a service takes only on or off"     2 --dry-run set user-unit/syncthing.service maybe
rm -rf "$stc"

# ── Users ───────────────────────────────────────────────────────────────────
#
# The asking half is checked here directly; the ROOT half is run for real — the
# actual useradd, chpasswd (through PAM), gpasswd and userdel — inside a user
# namespace, against copies. /etc is an overlay whose upper layer holds copies
# of the account files (and a fake shadow), /home is a temp directory, and
# nothing reaches the machine running this. Where there is no user namespace
# with subordinate ids (a build chroot), that half says so and is skipped.
# ⛔ IN A CONFIG HOME OF ITS OWN. `user add` carries the asker's keyboard layout
# (xkb_layout in THEIR synuirc) to the new account, so run against the tester's
# real config this asserted whatever layout the tester happens to have: it
# passed on a box with no xkb_layout and failed velle's ThinkPad build, which
# has `us`. Both cases are posed here instead.
ucfg=$(mktemp -d)
out=$(echo pw | XDG_CONFIG_HOME="$ucfg" "$BIN" --dry-run user add alex 2>&1)
case "$out" in
    "would run: pkexec "*" user add alex --as-root"*"(the password on its stdin)")
        ok "users: add asks pkexec, with the password on stdin" ;;
    *) bad "users: add would run '$out'" ;;
esac
mkdir -p "$ucfg/synui"; printf 'xkb_layout = de\n' > "$ucfg/synui/synuirc"
out=$(echo pw | XDG_CONFIG_HOME="$ucfg" "$BIN" --dry-run user add alex 2>&1)
case "$out" in
    *" user add alex --xkb de --as-root"*) ok "users: ...and hands the asker's keyboard layout to the new account" ;;
    *) bad "users: the layout was not carried: '$out'" ;;
esac
rm -rf "$ucfg"
case "$out" in *pw*) bad "users: the password reached the command line" ;;
                 *) ok "users: ...and the password is nowhere in argv" ;; esac
refuses "users: an upper-case name is refused"       2 --dry-run user add Alex
refuses "users: root is never touched"               2 --dry-run user add root
refuses "users: a name with a slash is refused"      2 --dry-run user add ../x
refuses "users: add without a password is refused"   2 --dry-run user add alex </dev/null
refuses "users: an unknown finger is refused"        2 --dry-run user enroll "$(id -un)" pinky
refuses "users: an unknown operation is refused"     2 --dry-run user frobnicate "$(id -un)"
refuses "users: removing yourself is refused"        2 --dry-run user remove "$(id -un)"
refuses "users: demoting yourself is refused"        2 --dry-run user demote "$(id -un)"

if unshare --map-root-user --map-auto --mount --fork true 2>/dev/null \
   && command -v useradd >/dev/null && command -v chpasswd >/dev/null; then
    ns=$(mktemp -d)
    mkdir -p "$ns/up/skel/.config/synui" "$ns/work" "$ns/home"
    cp /etc/passwd /etc/subuid /etc/subgid "$ns/up/"
    # wheel emptied: the suite decides who administers, not the tester's box.
    sed 's/^\(wheel:[^:]*:[^:]*:\).*/\1/' /etc/group > "$ns/up/group"
    getent passwd | awk -F: '{print $1":*:20000:0:99999:7:::"}' > "$ns/up/shadow"
    getent group  | awk -F: '{print $1":!::"}' > "$ns/up/gshadow"
    chmod 600 "$ns/up/shadow" "$ns/up/gshadow"
    # The root-owned lock and backups on the real /etc cannot be written
    # through the overlay from here, so the upper layer has its own.
    : > "$ns/up/.pwd.lock"; chmod 600 "$ns/up/.pwd.lock"
    for f in passwd group shadow gshadow subuid subgid; do cp -p "$ns/up/$f" "$ns/up/$f-"; done
    skel="$(dirname "$0")/../../synui/config/skel/synuirc"
    if [ -r "$skel" ]; then cp "$skel" "$ns/up/skel/.config/synui/synuirc"
    else printf 'terminal = syntty\nautostart = synui-bar\n' > "$ns/up/skel/.config/synui/synuirc"; fi
    cp "$BIN" "$ns/bin"
    cat > "$ns/inner.sh" <<'NS'
set -u
ns=$1; B=$ns/bin
mount -t overlay overlay -o lowerdir=/etc,upperdir=$ns/up,workdir=$ns/work /etc || { echo "  FAIL users: overlay"; exit 0; }
mount --bind "$ns/home" /home || { echo "  FAIL users: home"; exit 0; }
t() { if eval "$2"; then echo "  ok   users(root): $1"; else echo "  FAIL users(root): $1"; fi; }
pane() { "$B" --rec users | awk -F'\t' -v k="$1" -v u="$2" '$1 == k && $2 == u { print $3 "|" $6 }'; }

printf 'pw one\n' | "$B" user add ann --admin --xkb de --as-root >/dev/null 2>&1
t "add makes the account, in wheel, with the house synuirc and the layout" \
  'id -nG ann | tr " " "\n" | grep -qx wheel && [ -s /home/ann/.config/synui/synuirc ] && tail -1 /home/ann/.config/synui/synuirc | grep -qx "xkb_layout = de"'
t "...its home belongs to it" '[ "$(stat -c %U /home/ann/.config/synui/synuirc)" = ann ]'
t "...and the password is a real hash in shadow" 'awk -F: "\$1==\"ann\"{exit !(\$2 ~ /^\\\$/)}" /etc/shadow'
printf 'pw two\n' | "$B" user add ben --as-root >/dev/null 2>&1
t "a standard account is not in wheel" 'id ben >/dev/null 2>&1 && ! id -nG ben | tr " " "\n" | grep -qx wheel'
printf 'x\n' | "$B" user add ben --as-root >/dev/null 2>&1; t "a second ben is refused" '[ "$(grep -c "^ben:" /etc/passwd)" = 1 ]'
printf '\n' | "$B" user add cat --as-root >/dev/null 2>&1; t "no password, no account" '! id cat >/dev/null 2>&1'

t "the only administrator offers no demote"   '[ "$(pane account ann)" = "administrator|-" ]'
t "...and cannot be removed from the pane"   '[ "$(pane remove ann)" = "-|-" ]'
"$B" user demote ann --as-root >/dev/null 2>&1; t "...nor demoted by hand"  'id -nG ann | tr " " "\n" | grep -qx wheel'
"$B" user remove ann --as-root >/dev/null 2>&1; t "...nor removed by hand"  'id ann >/dev/null 2>&1'
t "a standard account offers promote and remove" '[ "$(pane account ben)" = "standard|promote:ben" ] && [ "$(pane remove ben)" = "-|deluser:ben" ]'

"$B" user promote ben --as-root >/dev/null 2>&1
t "promote puts it in wheel" 'id -nG ben | tr " " "\n" | grep -qx wheel'
t "...and with two administrators, either can be demoted" '[ "$(pane account ann)" = "administrator|demote:ann" ]'
PKEXEC_UID=$(id -u ben) "$B" user demote ben --as-root >/dev/null 2>&1
t "the account that asked cannot demote itself" 'id -nG ben | tr " " "\n" | grep -qx wheel'
"$B" user demote ben --as-root >/dev/null 2>&1; t "demote takes it out of wheel" '! id -nG ben | tr " " "\n" | grep -qx wheel'

h1=$(awk -F: '$1=="ben"{print $2}' /etc/shadow); printf 'pw three\n' | "$B" user password ben --as-root >/dev/null 2>&1
h2=$(awk -F: '$1=="ben"{print $2}' /etc/shadow); t "password changes the hash" '[ -n "$h2" ] && [ "$h1" != "$h2" ]'

PKEXEC_UID=$(id -u ben) "$B" user remove ben --as-root >/dev/null 2>&1
t "the account that asked cannot remove itself" 'id ben >/dev/null 2>&1'
"$B" user remove ben --as-root >/dev/null 2>&1; t "remove keeps the files by default" '! id ben >/dev/null 2>&1 && [ -d /home/ben ]'
printf 'pw\n' | "$B" user add dee --as-root >/dev/null 2>&1; "$B" user remove dee --files --as-root >/dev/null 2>&1
t "remove --files takes the home with it" '! id dee >/dev/null 2>&1 && [ ! -e /home/dee ]'
# ⚠ HERE, NOT OUTSIDE: the homes belong to the namespace's uids, which are
# subordinate ids outside it — the tester cannot delete them, and `rm -rf` on
# the temp directory failed and killed the suite under set -e.
rm -rf /home/* 2>/dev/null || true
NS
    nsout=$(unshare --map-root-user --map-auto --mount --fork -- bash "$ns/inner.sh" "$ns" 2>&1)
    printf '%s\n' "$nsout" | grep -E '^  (ok|FAIL) '
    n=$(printf '%s\n' "$nsout" | grep -c '^  FAIL ' || true)
    fails=$((fails + n))
    [ "$(printf '%s\n' "$nsout" | grep -c '^  ok ' || true)" -ge 18 ] \
        || bad "users: the namespace run did not complete ($nsout)"
    unshare --map-root-user --map-auto --fork -- rm -rf "$ns" 2>/dev/null || rm -rf "$ns" 2>/dev/null || true
else
    skip "users: no user namespace with subordinate ids here — the root half is not exercised"
fi

# ── fingerprint for sudo ────────────────────────────────────────────────────
#
# data/sudo-fprint.sh edits sudo's PAM stack as root on every machine that
# installs this package, so every path is driven here against a COPY of the
# stock Arch stack in a temp directory. SYN_FPRINT_MODULE is pointed at a file
# this suite creates or does not — never at /usr/lib/security, which would make
# the no-module case pass here and fail on every machine that has fprintd.
SF="$(dirname "$0")/../data/sudo-fprint.sh"
if [ -f "$SF" ]; then
    sft=$(mktemp -d)
    stock() {
        printf '%s\n' '#%PAM-1.0' \
            'auth		include		system-auth' \
            'account		include		system-auth' \
            'session		include		system-auth' \
            'session		optional	pam_systemd.so class=none' > "$sft/sudo"
    }
    : > "$sft/pam_fprintd.so"
    # ⛔ polkit's paths too, or the script reaches for the REAL
    # /etc/pam.d/polkit-1 and /usr/lib/pam.d/polkit-1.
    sf() { SYN_SUDO_PAM="$sft/sudo" SYN_SUDO_FPRINT_OFF="$sft/etc/off" \
           SYN_POLKIT_PAM="$sft/polkit-1" SYN_POLKIT_VENDOR="$sft/vendor-polkit-1" \
           SYN_FPRINT_MODULE="${SFMOD:-$sft/pam_fprintd.so}" SYN_SUDO_FPRINT_QUIET=1 \
           sh "$SF" "$@"; }
    LINE='auth       sufficient   pam_fprintd.so timeout=10'

    stock; cp "$sft/sudo" "$sft/orig"
    [ "$(sf status)" = pending ] && ok "sudo-fprint: an untouched stack reads as pending" \
        || bad "sudo-fprint: status of an untouched stack was '$(sf status)'"
    sf apply
    [ "$(grep -cF "$LINE" "$sft/sudo")" = 1 ] \
        && ok "sudo-fprint: on by default — the line goes in, once" \
        || bad "sudo-fprint: apply did not add exactly one line"
    # ABOVE the include: PAM runs auth lines in order, and one after the
    # password prompt would only be reached once the password had failed.
    awk -v l="$LINE" '$0 == l { f = NR } /^auth[[:space:]]+include/ && !i { i = NR }
        END { exit !(f && i && f < i) }' "$sft/sudo" \
        && ok "sudo-fprint: the finger is asked before the password" \
        || bad "sudo-fprint: the line is not above auth include system-auth"
    cp "$sft/sudo" "$sft/once"; sf apply
    cmp -s "$sft/sudo" "$sft/once" && ok "sudo-fprint: apply twice changes nothing" \
        || bad "sudo-fprint: a second apply rewrote the stack"
    [ "$(stat -c %a "$sft/sudo")" = 644 ] && ok "sudo-fprint: the stack stays 0644" \
        || bad "sudo-fprint: the stack is $(stat -c %a "$sft/sudo") after a write"
    [ "$(sf status)" = on ] && ok "sudo-fprint: status says on" \
        || bad "sudo-fprint: status after apply was '$(sf status)'"

    sf off
    [ -e "$sft/etc/off" ] && cmp -s "$sft/sudo" "$sft/orig" \
        && ok "sudo-fprint: off writes the flag and restores the stack byte for byte" \
        || bad "sudo-fprint: off did not give back the original stack"
    [ "$(sf status)" = off ] && ok "sudo-fprint: status says off" \
        || bad "sudo-fprint: status after off was '$(sf status)'"
    sf apply
    cmp -s "$sft/sudo" "$sft/orig" && ok "sudo-fprint: a boot with the flag set leaves it off" \
        || bad "sudo-fprint: apply with the off flag put the line back"
    sf on
    [ ! -e "$sft/etc/off" ] && grep -qF "$LINE" "$sft/sudo" \
        && ok "sudo-fprint: on removes the flag and puts the line back" \
        || bad "sudo-fprint: on did not turn it back on"

    # An older line of ours, with another timeout, is brought up to date.
    stock; sed -i "2i auth sufficient pam_fprintd.so timeout=30" "$sft/sudo"; sf apply
    grep -qF "$LINE" "$sft/sudo" && ! grep -q 'timeout=30' "$sft/sudo" \
        && ok "sudo-fprint: an older line of ours is rewritten, not duplicated" \
        || bad "sudo-fprint: an older line of ours was not updated"

    # ⛔ Somebody else's line is theirs — neither on nor off may touch it.
    stock; sed -i "2i auth sufficient pam_fprintd.so max-tries=2" "$sft/sudo"
    cp "$sft/sudo" "$sft/theirs"
    sf apply; sf off; rm -f "$sft/etc/off"
    cmp -s "$sft/sudo" "$sft/theirs" \
        && ok "sudo-fprint: a hand-written pam_fprintd line survives apply and off" \
        || bad "sudo-fprint: a hand-written line was changed"
    [ "$(sf status)" = stuck:foreign-line ] && ok "sudo-fprint: ...and status names it" \
        || bad "sudo-fprint: status for a foreign line was '$(sf status)'"

    # A stack that is not the expected shape is left alone.
    printf '%s\n' '#%PAM-1.0' 'auth required pam_unix.so' > "$sft/sudo"
    cp "$sft/sudo" "$sft/odd"; sf apply
    cmp -s "$sft/sudo" "$sft/odd" && [ "$(sf status)" = stuck:unexpected-stack ] \
        && ok "sudo-fprint: an unexpected stack is left alone and reported" \
        || bad "sudo-fprint: an unexpected stack was touched or misreported"

    # No module: no line — a line PAM cannot load complains on every sudo.
    stock; SFMOD="$sft/nope" sf apply
    cmp -s "$sft/sudo" "$sft/orig" && [ "$(SFMOD="$sft/nope" sf status)" = stuck:no-module ] \
        && ok "sudo-fprint: without pam_fprintd nothing is added, and status says why" \
        || bad "sudo-fprint: a line was added with no module, or status missed it"

    # purge ignores the flag — it is what package removal runs.
    stock; sf apply; sf purge
    cmp -s "$sft/sudo" "$sft/orig" && ok "sudo-fprint: purge takes ours out with the switch on" \
        || bad "sudo-fprint: purge left our line in"

    rm -f "$sft/sudo"; sf apply
    [ ! -e "$sft/sudo" ] && ok "sudo-fprint: no sudo stack, nothing created" \
        || bad "sudo-fprint: created a sudo stack where there was none"

    # ── polkit: the box synpkg and the settings window open ─────────────────
    # polkit ships its stack in /usr/lib/pam.d only, so ours is GENERATED into
    # /etc/pam.d, which PAM prefers — and deleted again to switch off.
    vendor() { printf '%s\n' '#%PAM-1.0' '' 'auth       include      system-auth' \
        'account    include      system-auth' 'password   include      system-auth' \
        'session    include      system-auth' > "$sft/vendor-polkit-1"; }
    stock; vendor; rm -f "$sft/polkit-1" "$sft/etc/off"
    [ "$(sf status)" = pending ] && ok "polkit: sudo alone is not on — status waits for both" \
        || bad "polkit: status before apply was '$(sf status)'"
    sf apply
    [ "$(sed -n 2p "$sft/polkit-1")" = "# syn-settings: generated from /usr/lib/pam.d/polkit-1 with a fingerprint line" ] \
        && ok "polkit: /etc/pam.d/polkit-1 is generated, and says so on its second line" \
        || bad "polkit: no generated polkit-1, or no marker"
    awk -v l="$LINE" '$0 == l { f = NR } /^auth[[:space:]]+include/ && !i { i = NR }
        END { exit !(f && i && f < i) }' "$sft/polkit-1" \
        && ok "polkit: …the finger is asked before the password" \
        || bad "polkit: the line is not above the auth include"
    miss=0; while IFS= read -r l; do case "$l" in ''|'#'*) continue ;; esac
        grep -qxF "$l" "$sft/polkit-1" || miss=1; done < "$sft/vendor-polkit-1"
    [ "$miss" = 0 ] && ok "polkit: …every line of polkit's own file is in it" \
        || bad "polkit: the generated file lost a line of polkit's"
    [ "$(stat -c %a "$sft/polkit-1")" = 644 ] && [ "$(sf status)" = on ] \
        && ok "polkit: …0644, and status is on with both" || bad "polkit: mode or status wrong after apply"
    cp "$sft/polkit-1" "$sft/pk-once"; sf apply
    cmp -s "$sft/polkit-1" "$sft/pk-once" && ok "polkit: apply twice changes nothing" \
        || bad "polkit: a second apply rewrote it"
    printf 'session    optional     pam_keyinit.so revoke\n' >> "$sft/vendor-polkit-1"; sf apply
    grep -qx 'session    optional     pam_keyinit.so revoke' "$sft/polkit-1" \
        && ok "polkit: a polkit upgrade that changes its file comes through" \
        || bad "polkit: a vendor change was not regenerated in"
    sf off
    [ ! -e "$sft/polkit-1" ] && ! grep -q pam_fprintd "$sft/sudo" \
        && ok "polkit: off deletes the generated file — PAM falls back to polkit's own" \
        || bad "polkit: off left the generated file or the sudo line"
    sf on; rm -f "$sft/vendor-polkit-1"; sf apply
    [ ! -e "$sft/polkit-1" ] && ok "polkit: polkit gone, the generated file goes with it" \
        || bad "polkit: a generated file outlived polkit's own"
    # An /etc/pam.d/polkit-1 somebody wrote is theirs: edited like sudo's.
    vendor; printf '%s\n' '#%PAM-1.0' '# mine' 'auth       include      system-auth' \
        'account    include      system-auth' > "$sft/polkit-1"
    cp "$sft/polkit-1" "$sft/pk-mine"; sf apply
    grep -qx '# mine' "$sft/polkit-1" && grep -qF "$LINE" "$sft/polkit-1" \
        && ok "polkit: an admin's own polkit-1 gets the line in place, not replaced" \
        || bad "polkit: an admin's own polkit-1 was replaced or not edited"
    sf off
    cmp -s "$sft/polkit-1" "$sft/pk-mine" && ok "polkit: …and off gives it back byte for byte" \
        || bad "polkit: off did not restore an admin's own polkit-1"
    sf on; sf apply; SFMOD="$sft/nope" sf apply
    ! grep -q pam_fprintd "$sft/sudo" && ! grep -qF "$LINE" "$sft/polkit-1" \
        && ok "fprintd uninstalled: both lines come out rather than name a missing module" \
        || bad "a line naming a missing pam_fprintd was left in"
    rm -rf "$sft"

    grep -q 'sudo-fingerprint' src/set.c 2>/dev/null \
        || grep -q 'sudo-fingerprint' "$(dirname "$0")/../src/set.c" \
        && ok "set sudo-fingerprint is wired" \
        || bad "set.c does not answer sudo-fingerprint — the switch is a dead button"
fi
refuses "set sudo-fingerprint refuses anything but on/off" 2 set sudo-fingerprint maybe

QML="$(dirname "$0")/../data/syn-settings.qml"
if [ -f "$QML" ]; then
    grep -q 'config/synui/font.state' "$QML" \
        && ok "the desktop font file is watched" \
        || bad "syn-settings.qml does not read font.state"
    grep -q 'root.textScale = s' "$QML" \
        && ok "the scale is read from the same file" \
        || bad "syn-settings.qml reads the family but not the scale"

    # awk rather than `grep -c ... | grep -vc ...`: grep exits 1 on no matches,
    # and under pipefail a correct zero would be read as a failed check.
    n=$(awk '/pixelSize: *[0-9]/ { n++ } END { print n + 0 }' "$QML")
    [ "$n" = 0 ] && ok "no pixel size bypasses ui()" \
                 || bad "$n pixel size(s) bypass ui()"

    n=$(awk '/family: *"/ && !/family: *"monospace"/ { n++ } END { print n + 0 }' "$QML")
    [ "$n" = 0 ] && ok "every literal family is the deliberate monospace" \
                 || bad "$n literal font family/families are not monospace"

    # Qt.application.font.family is the STARTUP font: as a fallback it freezes
    # the very thing this is fixing.
    # The comment at the top of check_actions says a verb the QML does not know
    # renders a dead button. This makes that a test rather than a warning: the
    # reader and the window are two files, and adding a verb to one of them is
    # exactly the kind of half-change that looks finished and clicks dead.
    verbs=$(
        for pane in display region network bluetooth power kernel apps time ai scan startup users remote speech; do
            pout=$("$BIN" --rec "$pane") || continue
            pcol=$(head -1 <<<"$pout" | awk -F'\t' '{for(i=1;i<=NF;i++) if($i=="action") print i}')
            [ -n "$pcol" ] || continue
            tail -n +2 <<<"$pout" | awk -F'\t' -v c="$pcol" '{print $c}'
        done | tr ' ' '\n' | grep -E '^[a-z]+:' | cut -d: -f1 | sort -u)
    missing=""
    for v in $verbs; do
        grep -q "\"$v\"" "$QML" || missing="$missing $v"
    done
    [ -z "$missing" ] && ok "every action verb the reader emits appears in the QML" \
                      || bad "verb(s) the QML never mentions:$missing"

    # ── The firewall rows ───────────────────────────────────────────────────
    #
    # These replaced a row that said "ruleset: not read". That was honest —
    # `nft list ruleset` needs root — and useless: the box HAS a firewall,
    # synnet applies a default-drop input chain at every start, and the pane
    # could not say so. The rows read what synnet publishes instead.
    #
    # Every state is driven through the two file paths, because none of them
    # can be produced on demand on the machine running this: a failed apply, a
    # firewall rebuilt nine times, a daemon that has not published yet.
    fwdir=$(mktemp -d)
    fwstate="$fwdir/state"; fwpref="$fwdir/pref"
    fwrow() { SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
              "$BIN" --rec network | grep "^firewall	input filtering"; }

    # ⚠ ABSENT MEANS ON. A pane that read a missing preference file as "off"
    # would report an unfiltered machine that is in fact filtered — the same
    # class of wrong answer these rows exist to remove. No preference file is
    # the normal state of every box that has never touched the setting.
    rm -f "$fwpref"
    printf 'state=active\nreasserts=0\n' > "$fwstate"
    case "$(fwrow | cut -f3)" in
        on) ok "an asserted firewall with no preference file reads as ON" ;;
        *)  bad "a firewall with no preference file read as '$(fwrow | cut -f3)'" ;;
    esac

    printf 'off\n' > "$fwpref"
    case "$(fwrow | cut -f3)" in
        off) ok "a preference of off reads as OFF even while the state says active" ;;
        *)   bad "the preference did not override the published state" ;;
    esac
    rm -f "$fwpref"

    printf 'state=failed\n' > "$fwstate"
    case "$(fwrow | cut -f3)" in
        failed) ok "a firewall that could not be applied reads as FAILED" ;;
        *)      bad "a failed apply read as '$(fwrow | cut -f3)'" ;;
    esac
    # ⚠ It must not read as "on" — that is the one wrong answer that matters,
    # and the difference between the two is a machine that is filtered and one
    # that only believes it is.
    case "$(fwrow | cut -f3)" in
        on) bad "a FAILED firewall reported itself as on" ;;
        *)  ok "…and never as on" ;;
    esac

    rm -f "$fwstate"
    case "$(fwrow | cut -f3)" in
        unknown) ok "no published state reads as unknown, not as on or off" ;;
        *)       bad "an unpublished state read as '$(fwrow | cut -f3)'" ;;
    esac

    # The rebuild counter is a row only when it has happened. A zero would be a
    # row about nothing.
    printf 'state=active\nreasserts=0\n' > "$fwstate"
    SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
        "$BIN" --rec network | grep -q "^firewall	rebuilt" \
        && bad "a zero rebuild count still drew a row" \
        || ok "no rebuild row when the firewall has not been rebuilt"

    printf 'state=active\nreasserts=9\n' > "$fwstate"
    SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
        "$BIN" --rec network | grep -q "^firewall	rebuilt	9" \
        && ok "a firewall that keeps vanishing gets a row with the count" \
        || bad "the rebuild count was not reported"

    # ── One row per network, each a trust choice ────────────────────────────
    #
    # A café hands out the same private addresses a home router does, so synnet
    # lets the local network in only on a network somebody trusted. These rows
    # are where that answer changes; their names are the connections' own.
    fwnets="$fwdir/networks"
    printf '# note line\n%s\t%s\t%s\t%s\n%s\t%s\t%s\t%s\n' \
        51e4f81d-8de6-4752-a3fb-e36406a569ed untrusted wlp6s0 'Cafe Wi-Fi' \
        11111111-2222-3333-4444-555555555555 trusted enp7s0 Home > "$fwnets"
    printf 'state=active\nreasserts=0\n' > "$fwstate"
    netrows=$(SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
              SYNNET_NETWORKS_STATE_FILE="$fwnets" "$BIN" --rec network)
    grep -q "^firewall	Cafe Wi-Fi	not trusted	-	.*	choice:network/51e4f81d-8de6-4752-a3fb-e36406a569ed$" <<<"$netrows" \
        && ok "an untrusted network is a row, with a trust choice keyed by its uuid" \
        || bad "no row for the untrusted network: $(grep 'Cafe' <<<"$netrows")"
    grep -q "^firewall	Home	trusted	" <<<"$netrows" \
        && ok "a trusted network reads as trusted" || bad "no trusted row for Home"
    grep -q "note line" <<<"$netrows" && bad "a # note line became a row" \
        || ok "note lines are not rows"
    ch=$(SYNNET_NETWORKS_STATE_FILE="$fwnets" "$BIN" choices \
         network/51e4f81d-8de6-4752-a3fb-e36406a569ed)
    grep -q "^untrusted	.*	current$" <<<"$ch" && grep -q "^trusted	.*	-$" <<<"$ch" \
        && ok "the choices are trusted/untrusted, with the current one marked" \
        || bad "network choices wrong: $ch"
    "$BIN" set "network/x;rm -rf ~" trusted >/dev/null 2>&1 \
        && bad "a network key that is not a uuid was accepted" \
        || ok "a network key that is not a uuid is refused"
    "$BIN" set network/51e4f81d-8de6-4752-a3fb-e36406a569ed maybe >/dev/null 2>&1 \
        && bad "a trust value other than trusted/untrusted was accepted" \
        || ok "a trust value other than trusted/untrusted is refused"
    printf 'off\n' > "$fwpref"
    SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
        SYNNET_NETWORKS_STATE_FILE="$fwnets" "$BIN" --rec network \
        | grep -q "choice:network/" \
        && bad "network rows drawn while the firewall is off" \
        || ok "with the firewall off there are no network rows — nothing is filtered"
    rm -f "$fwpref"

    # The row has to be actionable, or it is a status display wearing a
    # settings pane's clothes. `choice:` is the generic verb the QML already
    # knows, so no dead button — the verb sweep above covers that.
    printf 'state=active\nreasserts=0\n' > "$fwstate"
    case "$(fwrow | cut -f6)" in
        *choice:firewall*) ok "the firewall row offers the on/off choice" ;;
        *) bad "the firewall row carries no action: $(fwrow | cut -f6)" ;;
    esac

    # …and the choice has to have both options with exactly one current.
    cout=$(SYNNET_FW_PREF_FILE="$fwpref" "$BIN" choices firewall)
    n=$(grep -c 'current' <<<"$cout")
    [ "$n" = 1 ] && ok "exactly one firewall choice is marked current" \
                 || bad "$n firewall choices are marked current"
    grep -q '^on	' <<<"$cout" && grep -q '^off	' <<<"$cout" \
        && ok "both on and off are offered" \
        || bad "the firewall choice is missing an option"

    # ⚠ The labels say what HAPPENS. "Off" alone does not tell somebody their
    # laptop will start answering strangers; this is the one setting in the app
    # that makes the machine less safe than it shipped.
    grep '^off	' <<<"$cout" | grep -qi 'answer anything' \
        && ok "the off label says what turning it off does" \
        || bad "the off label does not describe the consequence"

    # ── The container / VM links row ────────────────────────────────────────
    #
    # THE BUG (2026-08-22): a Waydroid guest came up with no network. Its bridge
    # is 192.168.240.0/24, which the LAN-trust rule accepts — but the DHCP
    # request that gets it that address is sent from 0.0.0.0, matches nothing,
    # and the drop policy eats it. Nothing in any log mentions the firewall, so
    # this row is where somebody with a dead container network can see whether
    # the bridge has been named in /etc/synnet/trusted-ifaces.
    fwifaces="$fwdir/ifaces"
    fwlinks() { SYNNET_FW_STATE_FILE="$fwstate" SYNNET_FW_PREF_FILE="$fwpref" \
                SYNNET_FW_IFACES_FILE="$fwifaces" \
                "$BIN" --rec network | grep "^firewall	container links"; }

    printf 'state=active\nlinks=2\nreasserts=0\n' > "$fwstate"
    printf '# comment\nwaydroid0\n\n  virbr0  # trailing\n' > "$fwifaces"
    case "$(fwlinks | cut -f3)" in
        *waydroid0*virbr0*) ok "the links row lists the trusted bridges" ;;
        *) bad "the links row read '$(fwlinks | cut -f3)'" ;;
    esac
    # Comments and blanks are entries in the file, not interfaces.
    case "$(fwlinks | cut -f3)" in
        *comment*|*trailing*) bad "a comment was read as an interface name" ;;
        *) ok "…and reads the entries, not the comments around them" ;;
    esac

    rm -f "$fwifaces"
    case "$(fwlinks | cut -f3)" in
        none) ok "no file reads as none — the normal state of a box with no containers" ;;
        *)    bad "an absent list read as '$(fwlinks | cut -f3)'" ;;
    esac

    # ⚠ THE STALE CASE IS THE POINT OF THE WARN STATE. The daemon only rebuilds
    # a chain that has GONE; one that is merely out of date looks healthy to it,
    # so a bridge added by hand to the file is not in the kernel and the
    # container's DHCP is still being dropped. The row has to say so.
    printf 'waydroid0\nvirbr0\n' > "$fwifaces"
    printf 'state=active\nlinks=0\nreasserts=0\n' > "$fwstate"
    [ "$(fwlinks | cut -f4)" = warn ] \
        && ok "a list the firewall has not loaded yet is flagged" \
        || bad "a stale link list did not warn"

    printf 'state=active\nlinks=2\nreasserts=0\n' > "$fwstate"
    [ "$(fwlinks | cut -f4)" = warn ] \
        && bad "an up-to-date link list warned anyway" \
        || ok "…and an up-to-date one does not"

    # ⚠ A mismatch on a firewall that is OFF is not news, it is the definition
    # of off. Warning there sends somebody chasing a fault they created on
    # purpose.
    printf 'off\n' > "$fwpref"
    printf 'state=active\nlinks=0\nreasserts=0\n' > "$fwstate"
    [ "$(fwlinks | cut -f4)" = warn ] \
        && bad "a switched-off firewall warned about its link list" \
        || ok "…and a switched-off firewall does not warn about the list at all"
    rm -f "$fwpref"

    rm -rf "$fwdir"

    # `unavailable` is the one verb the loop above cannot catch on its own: it
    # is only emitted when the session is NOT synui, and the machine running
    # this suite is. So it is checked directly — and checked for the part that
    # actually greys the row, not merely for the word appearing somewhere.
    #
    # The trap this guards is specific. `actionable` is what draws the accent
    # edge, the pointing cursor and the editor strip, and it was
    # `rowAction(...) !== "-"`. An `unavailable:GNOME` cell is not "-", so
    # without the second half of that condition every blocked row would render
    # as a live control whose Apply button builds `syn-settings unavailable
    # GNOME` — a dead button, which is exactly what this column exists to
    # prevent.
    grep -q 'function rowBlocked' "$QML" \
        && ok "the window knows what a blocked row is" \
        || bad "syn-settings.qml has no rowBlocked()"
    grep -q '!== "-" && !dataRow.blocked' "$QML" \
        && ok "a blocked row is not actionable" \
        || bad "actionable does not exclude blocked rows — they render as live controls"

    # ⛔ AND `address` IS NOT A SETTING EITHER. It says a row's VALUE can be
    # hidden, and the editor has no button for it — so a row carrying only that
    # must not draw as a live control, which is the same trap `unavailable`
    # sprang one column over. It also has to be stripped before the editor
    # reads the action, or a Bluetooth row arriving as "toggle:bluetooth
    # address:hidden" toggles a thing called "bluetooth address:hidden".
    grep -q 'function rowSetAction' "$QML" \
        && ok "the window separates the verbs that SET from the ones that do not" \
        || bad "syn-settings.qml has no rowSetAction()"
    grep -q 'v === "address" || v === "unavailable"' "$QML" \
        && ok "…and address is one of the ones that do not" \
        || bad "rowSetAction does not exclude the address token"

    # The button is a re-read, not a second copy of the value held in the
    # window: what is on screen is always what the binary just printed.
    grep -q '"--reveal"' "$QML" \
        && ok "revealing an address re-reads it from the binary" \
        || bad "the window never passes --reveal"

    n=$(grep -c 'Qt.application.font' "$QML" || true)
    [ "$n" = 0 ] && ok "no fallback pins the startup font" \
                 || bad "$n use(s) of Qt.application.font"
else
    bad "syn-settings.qml not found beside the tests: $QML"
fi

# ── The address rows ───────────────────────────────────────────────────────
#
# The device rows say which interfaces exist and whether they are up. They
# never said what any of them IS, and the question that made that a gap is
# `syn-remote wakeable`: a magic packet is addressed to a hardware address, so
# waking this machine from another one means reading a MAC off it, and the
# only place that existed was a terminal.
#
# ⚠ DRIVEN THROUGH A STAND-IN nmcli, because every one of these depends on
# hardware this machine happens to have. The developer box has no disconnected
# wired card, no interface without an address, and exactly one gateway — so
# asserting against the real thing here tests one arrangement of one machine
# and passes on every rearrangement it would have caught. have_cmd() walks
# PATH in order, so prepending a directory shadows the real binary.
netdir=$(mktemp -d)
cat > "$netdir/nmcli" <<'NMEOF'
#!/bin/sh
case "$*" in
*"device show"*)
    cat <<'OUT'
GENERAL.DEVICE:eth9
GENERAL.TYPE:ethernet
GENERAL.HWADDR:AA:BB:CC:DD:EE:FF
IP4.ADDRESS[1]:10.9.9.9/24
IP4.GATEWAY:10.9.9.1
IP4.DNS[1]:10.9.9.1
IP6.ADDRESS[1]:fe80::1/64
IP6.ADDRESS[2]:fd00::9/64

GENERAL.DEVICE:br-9
GENERAL.TYPE:bridge
GENERAL.HWADDR:12:34:56:78:9A:BC
IP4.ADDRESS[1]:172.30.0.1/16
IP4.GATEWAY:

GENERAL.DEVICE:wl9
GENERAL.TYPE:wifi
GENERAL.HWADDR:11:22:33:44:55:66
IP4.GATEWAY:

GENERAL.DEVICE:tun9
GENERAL.TYPE:tun
GENERAL.HWADDR:
IP4.ADDRESS[1]:10.7.7.7/24

GENERAL.DEVICE:lo
GENERAL.TYPE:loopback
GENERAL.HWADDR:00:00:00:00:00:00
IP4.ADDRESS[1]:127.0.0.1/8

GENERAL.DEVICE:p2p-dev-wl9
GENERAL.TYPE:wifi-p2p
GENERAL.HWADDR:
OUT
    ;;
*) exit 0 ;;
esac
NMEOF
chmod +x "$netdir/nmcli"
# ⚠ REVEALED, BECAUSE THESE CHECK THE PARSE. Every address in the record is
# masked until asked for (the block after this one), and a row of bullets says
# nothing about whether the six colons in a hardware address survived being
# read — which is what the checks below are about.
netrec()  { PATH="$netdir:$PATH" "$BIN" --rec network --reveal; }
netmask() { PATH="$netdir:$PATH" "$BIN" --rec network; }

# ⛔ THE COLONS SURVIVE, WHICH IS THE WHOLE PARSE. `device show` prints
# `FIELD:value` and a hardware address is six more colons — a reader that
# splits on every one of them reports `AA` as the MAC of this machine and
# looks entirely plausible doing it.
case "$(netrec | awk -F'\t' '$1=="mac" && $2=="eth9" {print $3}')" in
    AA:BB:CC:DD:EE:FF) ok "a hardware address survives the field split whole" ;;
    *) bad "the wired MAC read as '$(netrec | awk -F'\t' '$1=="mac" && $2=="eth9" {print $3}')'" ;;
esac

# ⚠ AND SO DOES AN IPv6 ONE, which is the same trap with more colons in it.
netrec | awk -F'\t' '$1=="ip" && $2=="eth9" {print $3}' | grep -q 'fd00::9/64' \
    && ok "an IPv6 address is not cut at its first colon" \
    || bad "the IPv6 address did not survive: $(netrec | awk -F'\t' '$1=="ip" && $2=="eth9" {print $3}')"

# ⛔ AND NOT THE LINK-LOCAL ONE. Every interface has an fe80:: address at all
# times and it reaches nothing without an interface named beside it, so it is
# the same width as a real address and says nothing.
netrec | awk -F'\t' '$1=="ip" {print $3}' | grep -q 'fe80:' \
    && bad "a link-local fe80:: address is listed as an address" \
    || ok "the link-local address is left out"

# A pane that answers on THIS machine only is the failure this whole file is
# written against: a card with no address is what every laptop's wired port
# looks like, and it must still have a hardware address to wake it by.
[ "$(netrec | awk -F'\t' '$1=="mac" && $2=="wl9" {print $3}')" = 11:22:33:44:55:66 ] \
    && ok "a card with no address still reports its MAC" \
    || bad "the disconnected card lost its MAC row"
[ -z "$(netrec | awk -F'\t' '$1=="ip" && $2=="wl9" {print $3}')" ] \
    && ok "…and gets no address row to be empty in" \
    || bad "the disconnected card emitted an address row"

# ⛔ ONE GATEWAY ROW, NOT ONE PER INTERFACE. Every device carries an
# IP4.GATEWAY field and it is empty on all but the one holding the default
# route, so a row per interface is a column of blanks around the answer.
n=$(netrec | awk -F'\t' '$1=="ip" && $2=="gateway"' | grep -c '' || true)
[ "$n" = 1 ] && ok "the gateway is one row, not one per interface" \
             || bad "$n gateway rows"
[ "$(netrec | awk -F'\t' '$1=="ip" && $2=="gateway" {print $3}')" = 10.9.9.1 ] \
    && ok "…and it is the one interface that has one" \
    || bad "the gateway row does not carry the default route"
[ "$(netrec | awk -F'\t' '$1=="ip" && $2=="nameservers" {print $3}')" = 10.9.9.1 ] \
    && ok "the nameservers are reported" \
    || bad "no nameserver row"

# Loopback's MAC is all zeroes and the p2p pseudo-device has none at all —
# neither is a thing anybody reads off a machine, and the device list already
# skips the second for the same reason.
netrec | awk -F'\t' '$1=="mac" || $1=="ip"' | grep -qE '	(lo|p2p-dev-wl9)	' \
    && bad "loopback or the p2p pseudo-device got an address row" \
    || ok "loopback and the p2p pseudo-device are left out"

# ⛔ THE SENTENCE UNDER THE ROW IS CHOSEN BY WHAT THE INTERFACE IS. Told that a
# wifi card can be woken by a magic packet, somebody arms it, walks away and
# finds a machine that never answers — the card does not stay associated
# through a suspend, and nothing else on the desktop would say so.
netrec | awk -F'\t' '$1=="mac" && $2=="wl9" {print $5}' | grep -q 'Wi-Fi cannot be woken' \
    && ok "the wifi row says it cannot be woken by a magic packet" \
    || bad "the wifi MAC row does not say Wi-Fi cannot be woken"
netrec | awk -F'\t' '$1=="mac" && $2=="eth9" {print $5}' | grep -q 'syn-remote wakeable on' \
    && ok "…and the wired row names the command that arms it" \
    || bad "the wired MAC row does not name syn-remote wakeable"
netrec | awk -F'\t' '$1=="mac" && $2=="br-9" {print $5}' | grep -q 'containers or virtual machines' \
    && ok "…and a bridge is named as a bridge, not a card" \
    || bad "the bridge MAC row reads as a physical card"

# ⚠ NOTHING HERE IS SETTABLE, and that is deliberate rather than unfinished:
# an address is read, not set — NetworkManager owns setting it — and a row
# carrying a verb the window has no editor for highlights and clicks dead. The
# `address:` token is not such a verb: it says the value can be HIDDEN, and the
# window is required to leave it out of what makes a row a live control.
netmask | awk -F'\t' '($1=="mac" || $1=="ip") {
             a = $6; sub(/address:(hidden|shown)/, "", a); gsub(/ /, "", a)
             if (a != "" && a != "-") print }' | grep -q '' \
    && bad "an address row offers an action" \
    || ok "no address row claims to be editable"

# ── And none of it is on screen until it is asked for ───────────────────────
#
# A MAC and an IP identify this machine rather than describe it, and this pane
# is what gets screenshotted into a question and left open behind a stream. So
# the reader masks them and `--reveal` — the window's button, or the flag — is
# what prints them.
hidden=$(netmask | awk -F'\t' '$1=="mac" && $2=="eth9" {print $3}')
case "$hidden" in
    *AA:BB*) bad "the wired MAC is printed in full with nothing asking for it" ;;
    *)       ok "a hardware address is masked until it is asked for" ;;
esac
[ "$hidden" = "••:••:••:••:••:••" ] \
    && ok "…and the mask keeps the shape of a MAC" \
    || bad "the masked MAC reads '$hidden'"

# ⛔ AND NOT ONE DIGIT OF ANY OF THEM. Keeping the real widths would hand back
# the difference between 10.0.0.5 and 192.168.1.100 to whoever is reading over
# your shoulder — a mask that leaks the length is a mask of the wrong thing.
netmask | awk -F'\t' '($1=="mac" || $1=="ip") && $3 ~ /•/ {print $3}' | grep -qE '[0-9a-fA-F]' \
    && bad "a masked address still carries characters of the real one" \
    || ok "no character of any address survives the mask"

# ⚠ AND IT MASKS AN ADDRESS, NOT A CELL. A tun device has no hardware address
# at all and the row says so — bullets in place of "none" would be a machine
# hiding something it does not have.
[ "$(netmask | awk -F'\t' '$1=="mac" && $2=="tun9" {print $3}')" = none ] \
    && ok "an interface with no hardware address still says none" \
    || bad "'none' was masked into looking like an address"

# The reveal is the SAME READ, unmasked — not a second path that could report
# something the masked one does not.
[ "$(netrec | awk -F'\t' '$1=="mac" && $2=="eth9" {print $3}')" = AA:BB:CC:DD:EE:FF ] \
    && ok "--reveal prints the address in full" \
    || bad "--reveal did not produce the hardware address"
[ "$(netrec | awk -F'\t' '$1=="ip" && $2=="gateway" {print $3}')" = 10.9.9.1 ] \
    && ok "…and the gateway with it" \
    || bad "--reveal did not produce the gateway"

# ⛔ EVERY SUCH ROW SAYS WHICH IT IS, and that is what the window's button
# reads: it is drawn on a pane whose ROWS carry an address, and it says
# "Reveal" or "Hide" by what came back — never by what it last asked for. A row
# that forgot the token is an address nothing offers to unhide.
n=$(netmask | awk -F'\t' '($1=="mac" || $1=="ip") && $6 !~ /address:hidden/' | grep -c '' || true)
[ "$n" = 0 ] && ok "every masked address row carries address:hidden" \
             || bad "$n masked address row(s) do not say they are hidden"
n=$(netrec | awk -F'\t' '($1=="mac" || $1=="ip") && $6 !~ /address:shown/' | grep -c '' || true)
[ "$n" = 0 ] && ok "…and a revealed one carries address:shown" \
             || bad "$n revealed address row(s) do not say they are shown"

rm -rf "$netdir"

# ── The Bluetooth addresses are addresses too ───────────────────────────────
#
# The adapter's own address is a hardware address like any other, and the
# paired list is a list of everything this machine keeps company with. They are
# drawn in the same window, in front of the same camera.
#
# ⚠ FIXTURED, for the reason the block above is: what this asserts is the shape
# of rows produced by hardware — an adapter, and something paired to it — that
# a VM and plenty of desktops do not have.
btm=$(mktemp -d)
mkdir -p "$btm/sys/class/bluetooth/hci0" "$btm/bin"
cat > "$btm/bin/bluetoothctl" <<'BTEOF'
#!/bin/sh
case "$1" in
show)    printf 'Controller AA:11:BB:22:CC:33 (public)
	Name: fixture
	Powered: yes
	Discoverable: no
	Pairable: yes
' ;;
devices) printf 'Device 44:55:66:77:88:99 Headphones
' ;;
info)    printf '	Connected: yes
' ;;
esac
BTEOF
chmod +x "$btm/bin/bluetoothctl"
btrec() { SYN_SETTINGS_SYS_ROOT="$btm" PATH="$btm/bin:$PATH" "$BIN" --rec bluetooth "$@"; }

btrec | grep -q 'AA:11:BB:22' \
    && bad "the adapter's address is printed in full with nothing asking for it" \
    || ok "the adapter's address is masked too"
btrec | grep -q '44:55:66:77' \
    && bad "a paired device's address is printed in full" \
    || ok "…and so is every paired device's"
btrec --reveal | grep -q 'AA:11:BB:22' \
    && ok "--reveal prints the adapter's address" \
    || bad "--reveal did not produce the adapter's address"

# ⛔ THE ROW IS A TOGGLE **AND** AN ADDRESS. The action column has always been a
# space-separated list precisely so a row can offer two things; the window
# splits it, and a reader that overwrote the toggle with the address token
# would take the adapter's on/off switch away.
a=$(btrec | awk -F'\t' '$1=="controller" && $3=="yes" {print $6}')
case "$a" in
    *toggle:bluetooth*address:hidden*) ok "the adapter row keeps its toggle beside the address token" ;;
    *) bad "the adapter row's action reads '$a'" ;;
esac
rm -rf "$btm"

# ── the wallpaper's accent reaches this window ──────────────────────────────
#
# 387 gave the BAR the colour synui measures off the wallpaper, and only the
# bar: every app window beside it kept the preset's accent, so a desktop with
# the switch on wore two colours at once — the picture's on the bar, the
# theme's on Files, Software, Disks and the rest. These windows read
# ~/.config/synui/palette.state now, and this is the check that they do.
#
# ⚠ IT LOADS THE FILE IN A REAL ENGINE rather than grepping for the property.
# A duplicate property name is the trap this feature has sprung before: the
# file PARSES, qmllint is happy, and the type then refuses to LOAD, naming a
# line that is not the one at fault. Only running it can tell.
#
# Three cases, because two of them are the ones already got wrong once:
#   use=yes  the MEASURED colour;
#   use=no   the theme's own, because `use` is the SETTING and synui writes
#            the file whichever way it is set — reading the colour without
#            checking it is how the bar came to wear a wallpaper on themes
#            that never asked for one (386);
#   ok=no    the theme's own, the picture having no usable hue to give.
if [ -f "$QML" ] && command -v quickshell >/dev/null 2>&1; then
    WPT=$(mktemp -d)
    mkdir -p "$WPT/home/.config/synui" "$WPT/run"
    # A preset accent that is nothing like the measured one, so "it took the
    # wallpaper's" and "it kept the theme's" cannot be confused for each other.
    cat > "$WPT/home/.config/synui/theme.json" <<'WPJSON'
{ "scheme": "dark", "accent": [0,214,229], "glyph": [0,214,229],
  "bar": [25,28,35], "popup": [17,21,28], "fg": "#c8e3ee" }
WPJSON
    # A COPY with a probe timer appended INSIDE the root object — outside its
    # final brace the file is a syntax error and this would "fail" on a QML
    # that is perfectly good.
    awk 'BEGIN{RS="\0"} {
            n = match($0, /}[ \t\r\n]*$/)
            printf "%s\n    Timer { running: true; interval: 1200; repeat: false;\n             onTriggered: { console.log(\"WPACCENT=\" + root.cAccent); Qt.quit() } }\n%s", substr($0,1,n-1), substr($0,n)
         }' "$QML" > "$WPT/probe.qml"
    # ⚠ QT_ASSUME_STDERR_HAS_CONSOLE=1, or console.log() prints NOTHING at all
    # and every case below reads as an empty accent — a green suite that tested
    # the engine's silence. GSETTINGS_BACKEND=memory because the fake HOME has
    # no dconf for Qt's platform theme to find.
    wp_accent() {  # wp_accent <use> <ok> -> the colour the window resolves
        printf 'use=%s\nok=%s\naccent=#6479FF\naccent_dim=#37438C\nsecondary=#C68F14\n' \
               "$1" "$2" > "$WPT/home/.config/synui/palette.state"
        HOME="$WPT/home" XDG_RUNTIME_DIR="$WPT/run" QT_QPA_PLATFORM=offscreen \
        GSETTINGS_BACKEND=memory QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 30 quickshell -p "$WPT/probe.qml" 2>&1 |
            sed -n 's/.*WPACCENT=\(#[0-9a-fA-F]*\).*/\1/p' | head -1
    }
    [ "$(wp_accent yes yes)" = "#6479ff" ] \
        && ok "the measured wallpaper accent reaches the window" \
        || bad "the window ignores palette.state and stays on the preset accent"
    [ "$(wp_accent no yes)" = "#00d6e5" ] \
        && ok "wallpaper_accent off leaves the theme's accent alone" \
        || bad "the window wears the wallpaper with use=no in palette.state"
    [ "$(wp_accent yes no)" = "#00d6e5" ] \
        && ok "a wallpaper with no usable hue falls back to the theme" \
        || bad "the window took a colour out of a palette.state saying ok=no"
    rm -rf "$WPT"
else
    echo "  skip  quickshell not installed, cannot check the wallpaper accent"
fi

# ── The machine's name ──────────────────────────────────────────────────────
#
# ⚠ Every SynapseOS install ships as `synapse`, so two on one network means
# Avahi renames one of them and the .local address stops being stable. The
# System pane offers the rename; hostnamectl does the polkit check.
#
# ⛔ DRY RUN ONLY. A test that renamed the machine running it would be a test
# nobody runs twice, and the interesting half is the VALIDATION anyway.
out=$("$BIN" --rec system)
if grep -q 'set:hostname' <<<"$out"; then
    ok "the System pane offers the hostname"
else
    bad "the System pane has no settable hostname"
fi

out=$("$BIN" -n set hostname studio-01 2>&1)
case $out in
    *"hostnamectl set-hostname studio-01"*) ok "a good name reaches hostnamectl" ;;
    *) bad "setting the hostname ran [$out]" ;;
esac

# ⚠ Narrower than the general value filter: a hostname is not a filename, and
# `a/b` passes that filter. Rejected HERE rather than by systemd, because
# "hostnamectl exited 1" does not tell anybody what was wrong with what they
# typed.
for bad_name in 'a/b' 'ends-' '.starts' 'has_underscore'; do
    if "$BIN" -n set hostname "$bad_name" >/dev/null 2>&1; then
        bad "'$bad_name' was accepted as a hostname"
    else
        ok "'$bad_name' is refused"
    fi
done
long=$(printf 'a%.0s' $(seq 1 70))
if "$BIN" -n set hostname "$long" >/dev/null 2>&1; then
    bad "a 70-character hostname was accepted"
else
    ok "a name past 63 characters is refused"
fi

# ── The lights ──────────────────────────────────────────────────────────────
#
# One switch, two doors: this row and the control panel's both run `syn-rgb`,
# which owns the state and the hardware. The row is drawn whether openrgb is
# installed or not — a control that vanishes is a feature nobody finds out
# about — so what is asserted is that it is THERE and that it is a toggle.
if "$BIN" --rec system | grep -q 'toggle:rgb'; then
    ok "the System pane offers the RGB lights"
else
    bad "no RGB row on the System pane"
fi
out=$("$BIN" -n set rgb on 2>&1)
case $out in
    *"syn-rgb on"*) ok "switching them on runs syn-rgb" ;;
    *) bad "the RGB row ran [$out]" ;;
esac
if "$BIN" -n set rgb maybe >/dev/null 2>&1; then
    bad "'maybe' was accepted for a switch"
else
    ok "anything but on or off is refused"
fi

# ── Speech ──────────────────────────────────────────────────────────────────
#
# ⛔ EVERY ACTION THIS PANE EMITS MUST HAVE A VERB, and the check above only
# proves the verb NAME is one the GUI knows. It cannot tell whether `set
# <that key>` actually works — and the first version of this pane failed
# exactly there in a way no vocabulary check could see: `wake-words` is the one
# value in this app that legally contains commas, and set()'s generic
# sane_value() gate rejects a comma before any key is looked at. The row
# offered a comma-separated list and refused every comma. So each key is
# exercised with the value its own help text suggests.
out=$("$BIN" --rec speech)
case $out in
    *"Screen reader"*) ok "the Speech pane offers the screen reader" ;;
    *) bad "no screen reader row" ;;
esac
case $out in
    *"Answer to its name"*) ok "…and the wake word" ;;
    *) bad "no wake word row" ;;
esac
# ⚠ The disclosure is part of the row, not a nicety: this is the one switch in
# the app whose "on" leaves a device open.
case $out in
    *"MICROPHONE OPEN"*) ok "…and says that it holds the microphone open" ;;
    *) bad "the wake row does not disclose the microphone" ;;
esac

# ⛔ A SWITCH AND THE THING IT SWITCHES ARE TWO SEPARATE FACTS, and this pane is
# where the second one is visible. syn-speak.service was missing from the synui
# package for four releases: `syn-speak on` enabled it, the enable failed, the
# failure was swallowed on purpose, and every surface offering the reader — the
# switch two rows above included — reported On while nothing was announced. A
# unit row reading "not installed" beside a switch reading "on" is the sentence
# that would have said so, and both units are listed for that reason.
for u in syn-speak.service vibe-wake.service; do
    case $out in
        *"$u"*) ok "the Speech pane names $u" ;;
        *) bad "no unit row for $u. The pane shows two switches; a switch whose
       unit is not on screen cannot be told apart from one whose unit is not on
       the machine." ;;
    esac
done

# ...and the row says which switch owns it, or it is a status line with no
# instruction in it.
case $out in
    *"the announcer"*) ok "…and says which of them is the announcer" ;;
    *) bad "the syn-speak.service row does not say what it is" ;;
esac

# ⛔ AND IT MUST NOT REPORT A MISSING UNIT AS ENABLED. systemd prints
# "not-found" for is-enabled on a unit it does not have — it does not print
# nothing, which is what the empty-output sentinel here was written for — so a
# reader checking for empty never sees the case that actually happens. The word
# is translated; "not-found" reaching the GUI would be a state its vocabulary
# has no row style for.
case $out in
    *"not-found"*) bad "a unit row leaked systemd's raw \"not-found\". It has to
       be translated to \"not installed\" — see user_unit_state() and the same
       trap in ai.c's unit_absent()." ;;
    *) ok "no raw systemd sentinel reaches the rows" ;;
esac

for pair in "screen-reader:maybe" "wake-word:maybe" "speech-rate:9999" \
            "speech-rate:abc" "speech-volume:200" "wake-words:,,,"; do
    k=${pair%%:*}; v=${pair#*:}
    if "$BIN" -n set "$k" "$v" >/dev/null 2>&1; then
        bad "set $k $v was accepted"
    else
        ok "set $k $v is refused"
    fi
done

# …and the values the rows themselves suggest are ACCEPTED. This is the half
# that catches a gate refusing its own advertised input.
tmpcfg=$(mktemp -d)
for pair in "speech-rate:175" "speech-volume:100" "wake-words:synapse,computer"; do
    k=${pair%%:*}; v=${pair#*:}
    if XDG_CONFIG_HOME="$tmpcfg" "$BIN" -n set "$k" "$v" >/dev/null 2>&1; then
        ok "set $k $v is accepted"
    else
        bad "set $k $v was REFUSED — the row advertises a value its verb rejects"
    fi
done
rm -rf "$tmpcfg"

# ── Malware scanning ────────────────────────────────────────────────────────
#
# ⛔ THE SWEEP AND YOUR OWN SCANS ARE TWO RECORDS IN TWO PLACES. syn-scan
# resolves its state directory at runtime — /var/lib/syn-scan when it runs as
# root, $XDG_DATA_HOME/syn-scan otherwise — so the weekly timer and a scan
# somebody types write to different files. A pane that read only the one it can
# reach as the user reports "never scanned" on a machine that has swept every
# week since it was installed, which is the exact class of false state this
# whole app exists to stop.
#
# ⚠ AND IT IS TESTED THROUGH A STUB, NOT AGAINST THIS BOX. Which rows this pane
# emits depends on which engines are installed and whether root has ever swept —
# the fingerprint labels taught that lesson twice. The stub below answers
# syn-scan's three records and honours $SYNSCAN_HOME exactly as syn-scan does,
# so every branch is reachable on any machine.
SCANDIR=$(mktemp -d)
mkdir -p "$SCANDIR/bin" "$SCANDIR/sys" "$SCANDIR/empty" "$SCANDIR/locked"
cat > "$SCANDIR/bin/syn-scan" <<'STUB'
#!/bin/sh
# ⛔ The quarantine call must NOT arrive with SYNSCAN_HOME still set: the pane
# borrows it for one call to read root's record, and left set it would point
# the count at a directory this account cannot read. Exiting non-zero here is
# what turns that mistake into a failed assertion instead of a plausible 0.
case "$1" in
status)
    printf '#status\tstate\tfinished\tfindings\n'
    if [ -n "$SYNSCAN_HOME" ]; then
        [ -f "$SYNSCAN_HOME/last-scan" ] || { printf 'status\tnever\n'; exit 0; }
        printf 'status\tran\t1700000000\t%s\n' "$(cat "$SYNSCAN_HOME/count" 2>/dev/null || echo 3)"
        # The list syn-scan keeps beside the record, when this directory has one.
        printf '#finding\tengine\tverdict\tpath\tdetail\twhen\n'
        if [ -f "$SYNSCAN_HOME/rows" ]; then cat "$SYNSCAN_HOME/rows"; fi
    else
        printf 'status\tran\t1600000000\t0\n'
    fi ;;
engines)
    printf '#engine\tid\tname\tpresent\trunnable\tpath\n'
    printf 'engine\tclamav\tClamAV\t1\t1\t/usr/bin/clamscan\n'
    printf 'engine\trkhunter\tRootkit Hunter\t1\t0\t/usr/bin/rkhunter\n'
    printf 'engine\tchkrootkit\tchkrootkit\t0\t0\t\n' ;;
quarantine)
    [ -n "$SYNSCAN_HOME" ] && exit 9
    printf '#quarantine\tid\torigin\tengine\tdetail\twhen\n'
    printf 'quarantine\ta1\t/home/u/one.exe\tclamav\tEicar-Test-Signature\t1700000000\n'
    printf 'quarantine\ta2\t/home/u/two.exe\tclamav\tEicar-Test-Signature\t1700000000\n' ;;
esac
STUB
chmod +x "$SCANDIR/bin/syn-scan"
: > "$SCANDIR/sys/last-scan"
# What that sweep found, in syn-scan's own escaping: a path carrying an escaped
# TAB, a rootkit warning that names the engine where a path would be, a clean
# row (not a finding), an engine that did not finish, and an EMPTY path field —
# which strtok would have folded away, shifting the detail into its place.
{
    printf 'finding\tclamav\tinfected\t/home/u/odd\\tname.exe\tWin.Test.EICAR_HDB-1\t1700000000\n'
    printf 'finding\trkhunter\tsuspect\tRootkit Hunter\tThe file properties have changed: /usr/bin/ls\t1700000000\n'
    printf 'finding\tclamav\tclean\t/home/u/fine.txt\t\t1700000000\n'
    printf 'finding\trkhunter\tincomplete\tRootkit Hunter\tUnable to write to log file\t1700000000\n'
    printf 'finding\tchkrootkit\tsuspect\t\tpacket sniffer on eth0\t1700000000\n'
} > "$SCANDIR/sys/rows"

scanrec() { PATH="$SCANDIR/bin:$PATH" SYN_SETTINGS_SCAN_HOME="$1" "$BIN" --rec scan; }
# ⚠ A FINDING CAN SHARE ITS NAME WITH AN ENGINE ROW — a rootkit warning is named
# for the engine that raised it — so the two are asked for separately.
scanfield() { awk -F'\t' -v k="$2" -v c="$3" '$1 != "finding" && $2 == k { print $c }' <<<"$1"; }
findfield() { awk -F'\t' -v k="$2" -v c="$3" '$1 == "finding" && $2 == k { print $c }' <<<"$1"; }

srec=$(scanrec "$SCANDIR/sys")

# The switch is the timer, and it is the first thing on the pane.
case $srec in
    *"Scheduled scan"*) ok "the Malware Scanning pane offers the scheduled sweep" ;;
    *) bad "no scheduled-scan row" ;;
esac

# ⛔ TWO SEPARATE RECORDS, AND THE PANE READS BOTH. Same stub, two answers,
# because the pane asks it twice — once pointed at root's directory and once
# not. A pane that asked once would show one of these dates under both labels.
sweep=$(scanfield "$srec" "Last sweep" 3)
mine=$(scanfield "$srec" "Your last scan" 3)
case $sweep in
    2023-11-*) ok "the sweep row reads root's own record" ;;
    *) bad "the sweep row read [$sweep], not the scheduled sweep's state" ;;
esac
case $mine in
    2020-09-*) ok "…and this account's scans are a separate row" ;;
    *) bad "the account row read [$mine]" ;;
esac
[ "$sweep" != "$mine" ] && ok "…and the two are not the same answer twice" \
                        || bad "both rows show the same scan"

# What the sweep left outstanding is root's count, not this account's.
case $(scanfield "$srec" "Outstanding findings" 3) in
    3) ok "the outstanding count comes from the sweep's record" ;;
    *) bad "outstanding findings read [$(scanfield "$srec" "Outstanding findings" 3)]" ;;
esac

# ⛔ AND WHAT THEY ARE, ONE ROW EACH. The pane said "1 · needs a look" and
# nothing else; the only way to learn what the one was ran as root in a
# terminal. Each finding in the sweep's list is a row, named for the file — or
# for the engine, when it checked the system rather than a file.
nfind=$(awk -F'\t' '$1 == "finding"' <<<"$srec" | wc -l)
[ "$nfind" = 4 ] && ok "the sweep's four findings are four rows (the clean one is not a finding)" \
                 || bad "the pane drew $nfind finding rows, not 4"
case $(findfield "$srec" "/home/u/odd name.exe" 3) in
    infected) ok "…a file is named by its path, escaped TAB and all, with its verdict" ;;
    *) bad "the infected file's row read [$(findfield "$srec" "/home/u/odd name.exe" 3)]" ;;
esac
case $(findfield "$srec" "/home/u/odd name.exe" 5) in
    "Signature scanner · Win.Test.EICAR_HDB-1 · 2023-11-"*) ok "…and says which engine said what, and when" ;;
    *) bad "the infected file's detail read [$(findfield "$srec" "/home/u/odd name.exe" 5)]" ;;
esac
if awk -F'\t' '$1 == "finding" && $2 == "Rootkit checks" && $3 == "suspicious" &&
                $5 ~ /The file properties have changed: \/usr\/bin\/ls/ { f = 1 } END { exit !f }' <<<"$srec"; then
    ok "…a warning about the system is named for the engine, in the pane's words"
else
    bad "the rkhunter warning is not a row of its own"
fi
if awk -F'\t' '$1 == "finding" && $3 == "did not finish" && $4 == "-" { f = 1 } END { exit !f }' <<<"$srec"; then
    ok "…an engine that did not finish is shown, and is not a thing that needs a look"
else
    bad "the incomplete engine's row is missing or marked as a finding"
fi
if awk -F'\t' '$1 == "finding" && $2 == "Second rootkit opinion" && $5 ~ /packet sniffer on eth0/ { f = 1 } END { exit !f }' <<<"$srec"; then
    ok "…and an empty path field does not shift the detail into its place"
else
    bad "the chkrootkit row with an empty path came out wrong"
fi
case $srec in
    *"/home/u/fine.txt"*) bad "a clean row was drawn as a finding" ;;
    *) ok "…and a clean row is not drawn" ;;
esac
case $(scanfield "$srec" "Outstanding findings" 5) in
    *"listed below"*) ok "the count's own sentence points at the rows under it" ;;
    *) bad "the outstanding row still says [$(scanfield "$srec" "Outstanding findings" 5)]" ;;
esac

# ⚠ A RECORD FROM BEFORE THE LIST WAS KEPT can only be counted, and says so
# rather than pointing at rows that are not there.
mkdir -p "$SCANDIR/old"; : > "$SCANDIR/old/last-scan"; echo 1 > "$SCANDIR/old/count"
oldrec=$(scanrec "$SCANDIR/old")
case $(scanfield "$oldrec" "Outstanding findings" 5) in
    *"before syn-scan kept a list"*) ok "an old record's count says it cannot say what" ;;
    *) bad "an old record's count read [$(scanfield "$oldrec" "Outstanding findings" 5)]" ;;
esac

# ⚠ A FILE THE ENGINE COULD NOT READ IS LISTED, NOT COUNTED — syn-scan's count
# leaves it out since 0.1.0-6, so the row must not say "needs a look" under a
# count that says "clear", and the count's sentence says why there are rows.
mkdir -p "$SCANDIR/unread"; : > "$SCANDIR/unread/last-scan"; echo 0 > "$SCANDIR/unread/count"
printf 'finding\tclamav\terror\t/home/u/.cargo/registry/bad-1-lzma2-1.xz\tCan'"'"'t allocate memory\t1700000000\n' \
    > "$SCANDIR/unread/rows"
unrec=$(scanrec "$SCANDIR/unread")
if awk -F'\t' '$1 == "finding" && $2 ~ /bad-1-lzma2-1\.xz$/ && $3 == "unreadable" && $4 == "-" { f = 1 } END { exit !f }' <<<"$unrec"; then
    ok "a file that could not be scanned is a row of its own, and not a thing that needs a look"
else
    bad "the unreadable row is missing or marked as a finding"
fi
case "$(scanfield "$unrec" "Outstanding findings" 3) $(scanfield "$unrec" "Outstanding findings" 5)" in
    "0 nothing was flagged, but some files could not be scanned"*) ok "…and the count says nothing was flagged, and points at it" ;;
    *) bad "the unread-only count read [$(scanfield "$unrec" "Outstanding findings" 3) $(scanfield "$unrec" "Outstanding findings" 5)]" ;;
esac

# ⚠ AND A LONG LIST IS CAPPED, with the rest counted in one row that names the
# command — and the buffer holds all of it: 45 rows is well past the 512 bytes
# the record used to be read into.
mkdir -p "$SCANDIR/many"; : > "$SCANDIR/many/last-scan"; echo 45 > "$SCANDIR/many/count"
for i in $(seq 1 45); do
    printf 'finding\tclamav\tinfected\t/home/u/.steam/prefix/drive_c/payload-%02d.exe\tWin.Trojan.Agent-%d\t1700000000\n' "$i" "$i"
done > "$SCANDIR/many/rows"
manyrec=$(scanrec "$SCANDIR/many")
nmany=$(awk -F'\t' '$1 == "finding" && $3 == "infected"' <<<"$manyrec" | wc -l)
[ "$nmany" = 40 ] && ok "a list of 45 draws 40 rows" || bad "a list of 45 drew $nmany rows"
case $(findfield "$manyrec" "More findings" 3) in
    5) ok "…and counts the other 5 in one row" ;;
    *) bad "the overflow row read [$(findfield "$manyrec" "More findings" 3)]" ;;
esac

# ⛔ AND $SYNSCAN_HOME IS PUT BACK. The stub refuses to list a quarantine while
# it is still set, so a count of 2 is proof the pane stopped pointing at root's
# directory the moment it had the sweep's status.
case $(scanfield "$srec" "Your quarantine" 3) in
    2) ok "the quarantine count is this account's own" ;;
    *) bad "the quarantine row read [$(scanfield "$srec" "Your quarantine" 3)] — is SYNSCAN_HOME still set when it runs?" ;;
esac

# ⛔ PRESENT AND RUNNABLE ARE TWO FACTS. Arch ships rkhunter 0700 root:root, so
# a normal user cannot execute an engine that is installed and working — and the
# sweep, which runs as root, uses it perfectly well. Reporting that as "not
# installed" sends somebody to reinstall a package they already have.
case $(scanfield "$srec" "Rootkit checks" 3) in
    "needs root") ok "an engine installed 0700 root reads as needing root" ;;
    *) bad "the rkhunter row read [$(scanfield "$srec" "Rootkit checks" 3)]" ;;
esac
case $(scanfield "$srec" "Signature scanner" 3) in
    ready) ok "…a runnable engine reads as ready" ;;
    *) bad "the clamav row read [$(scanfield "$srec" "Signature scanner" 3)]" ;;
esac
case $(scanfield "$srec" "Second rootkit opinion" 3) in
    "not installed") ok "…and an absent one says so" ;;
    *) bad "the chkrootkit row read [$(scanfield "$srec" "Second rootkit opinion" 3)]" ;;
esac

# A sweep that has never run is not the same answer as one that cannot be read.
case $(scanfield "$(scanrec "$SCANDIR/empty")" "Last sweep" 3) in
    never) ok "no sweep yet reads as never" ;;
    *) bad "an empty state directory did not read as never" ;;
esac

# ⛔ AND UNREADABLE IS ITS OWN ANSWER. syn-scan prints "never" for both, because
# from inside it they look alike — there is no file it can open. "Never scanned"
# on a machine that scans weekly is the failure this pane exists to prevent.
: > "$SCANDIR/locked/last-scan"
chmod 000 "$SCANDIR/locked/last-scan"
if [ "$(id -u)" = 0 ]; then
    printf '  skip  running as root, which can read a 000 file\n'
else
    case $(scanfield "$(scanrec "$SCANDIR/locked")" "Last sweep" 3) in
        unknown) ok "a sweep record this account cannot read is not reported as never" ;;
        *) bad "an unreadable sweep record was reported as [$(scanfield "$(scanrec "$SCANDIR/locked")" "Last sweep" 3)]" ;;
    esac
fi
chmod 644 "$SCANDIR/locked/last-scan"

# ⛔ THE MASKED UNIT IS SHOWN AND NOT OFFERED. clamav-clamonacc is masked by
# syn-scan's scriptlet on purpose — on-access scanning is a second owner of the
# open() path synguard's BPF-LSM already holds — so the row states the fact, and
# a button that unmasked it from here would undo a decision no button can
# explain.
if awk -F'\t' '$2 == "clamav-clamonacc.service" && $6 != "-" { exit 1 }' <<<"$srec"; then
    ok "the masked on-access unit carries no action"
else
    bad "the pane offers to enable clamav-clamonacc.service"
fi

# A unit that is not on the machine gets no button either, and systemd's own
# "not-found" never reaches the table: it is a value with no colour, no
# translation and no row style in the window's vocabulary.
if awk -F'\t' '$1 == "unit" && $3 == "not installed" && $6 != "-" { exit 1 }' <<<"$srec"; then
    ok "a unit that is not installed is offered no action"
else
    bad "an absent unit was offered a button"
fi
case $srec in
    *"not-found"*) bad "the scan pane leaked systemd's raw \"not-found\"" ;;
    *) ok "no raw systemd sentinel reaches the scan rows" ;;
esac

# ── and the three switches ──────────────────────────────────────────────────
#
# ⛔ ENABLE AND START IN ONE GO, for the reason the llama.cpp port needs it: a
# timer that is enabled and not running scans nothing until the next reboot, and
# one started without being enabled scans nothing after it.
for pair in "malware-scan:syn-scan.timer" \
            "signature-updates:clamav-freshclam.service" \
            "scan-daemon:clamav-daemon.service"; do
    k=${pair%%:*}; u=${pair#*:}
    out=$(PATH="$SCANDIR/bin:$PATH" "$BIN" --dry-run set "$k" on 2>&1)
    case $out in
        *"$u"*) ok "set $k names $u" ;;
        *) bad "set $k ran [$out]" ;;
    esac
    case $out in
        *"--now"*) ok "…and enables AND starts it" ;;
        *) bad "set $k on does not pass --now" ;;
    esac
    case $(PATH="$SCANDIR/bin:$PATH" "$BIN" --dry-run set "$k" off 2>&1) in
        *disable*) ok "…and off disables it" ;;
        *) bad "set $k off does not disable" ;;
    esac
    if PATH="$SCANDIR/bin:$PATH" "$BIN" --dry-run set "$k" maybe >/dev/null 2>&1; then
        bad "set $k maybe was accepted"
    else
        ok "…and anything but on or off is refused"
    fi
done

# ⛔ AND A MACHINE WITHOUT THE SCANNER SAYS SO IN ONE ROW, rather than drawing a
# pane of switches for a package that is not there. PATH with nothing on it: the
# pane must not need syn-scan, systemctl or anything else to answer.
norec=$(PATH="$SCANDIR/empty" "$BIN" --rec scan)
case $norec in
    *unavailable*) ok "no syn-scan is one unavailable row" ;;
    *) bad "the pane without syn-scan printed [$norec]" ;;
esac
if awk -F'\t' 'NR > 1 && $6 != "-" { exit 1 }' <<<"$norec"; then
    ok "…and it offers no control for a scanner that is not installed"
else
    bad "the pane offered a control with no syn-scan on the machine"
fi
rm -rf "$SCANDIR"

# ── every pane the binary answers is a pane the window offers ────────────────
#
# ⛔ THE ONE THAT WAS ALREADY WRONG. pane_speech() existed, `usage()` named it,
# `set` had a handler for every row on it — and data/syn-settings.qml's `panes`
# list did not mention it, so the screen reader and the wake word were
# reachable from a terminal and from nowhere else. Nothing failed: the binary
# answered, the window simply never asked.
#
# Read out of the SOURCES rather than from a list here, because a third copy of
# the list is the thing this is trying to prevent.
qml="$(dirname "$0")/../data/syn-settings.qml"
main="$(dirname "$0")/../src/main.c"
if [ -r "$qml" ] && [ -r "$main" ]; then
    missing=
    for pane in $(sed -n 's/.*if (!strcmp(pane, "\([a-z]*\)")).*/\1/p' "$main"); do
        grep -q "id: \"$pane\"" "$qml" || missing="$missing $pane"
    done
    [ -z "$missing" ] && ok "every --rec pane is in the window's list" \
                      || bad "panes the binary answers and the window never offers:$missing"

    # …and the other way, which fails differently: a sidebar entry for a pane
    # the binary refuses draws an empty page with an error nobody sees.
    orphan=
    for pane in $(sed -n 's/.*{ id: "\([a-z]*\)".*/\1/p' "$qml"); do
        grep -q "strcmp(pane, \"$pane\")" "$main" || orphan="$orphan $pane"
    done
    [ -z "$orphan" ] && ok "...and every pane in the window's list is answered" \
                     || bad "the window offers panes the binary does not answer:$orphan"
fi

# ── pairing a Moonlight client ─────────────────────────────────────────────
#
# The PIN is typed into this window and handed to another program, so what
# matters is what reaches that program: the digits, as `stream pair <PIN>`, and
# nothing that is not digits. A stand-in syn-remote writes down its arguments.
echo "== Remote Desktop: pairing"
pairbin=$(mktemp -d); pairlog="$pairbin/args"
cat > "$pairbin/syn-remote" <<EOF
#!/bin/sh
printf '%s\n' "\$*" >> "$pairlog"
[ "\$3" = 0000 ] && { echo "syn-remote: that PIN was not accepted" >&2; exit 1; }
echo Paired.
EOF
chmod +x "$pairbin/syn-remote"
for badpin in 12ab 123 '1234;id' ''; do
    PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair "$badpin" >/dev/null 2>&1 \
        && bad "a PIN of [$badpin] was accepted"
done
[ -s "$pairlog" ] && bad "a malformed PIN reached syn-remote: [$(cat "$pairlog")]" \
                  || ok "a malformed PIN is refused before anything else runs"
PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair 4368 >/dev/null 2>&1 \
    && grep -qx 'stream pair 4368' "$pairlog" \
    && ok "the digits reach syn-remote as \`stream pair <PIN>\`" \
    || bad "pairing did not run syn-remote stream pair: [$(cat "$pairlog" 2>/dev/null)]"
PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair 0000 >/dev/null 2>&1 \
    && bad "a PIN syn-remote refused was reported as paired" \
    || ok "...and a PIN it refuses is a failure, not a success"
# With two clients waiting syn-remote asks which, by address, and the window
# had nowhere to say it. The address goes on as `stream pair <PIN> <address>`,
# and only an address literal does.
: > "$pairlog"
PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair 4368 192.0.2.7 >/dev/null 2>&1
PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair 4368 2001:db8::7 >/dev/null 2>&1
got=$(paste -sd'|' "$pairlog")
[ "$got" = "stream pair 4368 192.0.2.7|stream pair 4368 2001:db8::7" ] \
    && ok "an address after the PIN reaches syn-remote, v4 and v6" \
    || bad "an address after the PIN did not reach syn-remote as given: [$got]"
: > "$pairlog"
for badaddr in '192.0.2.7;id' '-h' 'host.example' '192.0.2.300' '192.0.2.7 x'; do
    PATH="$pairbin:$PATH" "$BIN" set remote-stream-pair 4368 "$badaddr" >/dev/null 2>&1 \
        && bad "an address of [$badaddr] was accepted"
done
[ -s "$pairlog" ] && bad "a malformed address reached syn-remote: [$(cat "$pairlog")]" \
                  || ok "...and anything that is not an address is refused before it runs"
rm -rf "$pairbin"
# The window and the binary name the same key: the row's action in remote.c,
# and the key the window turns into a Pair button and a hint.
qml="$(dirname "$0")/../data/syn-settings.qml"
if [ -r "$qml" ]; then
    grep -q 'set:remote-stream-pair' "$(dirname "$0")/../src/remote.c" \
        && [ "$(grep -c '"remote-stream-pair"' "$qml")" -ge 3 ] \
        && ok "the pairing row and the window's Pair button name the same key" \
        || bad "remote.c's pairing action and the window's Pair button disagree"
    # The Pair button sends the address box when it holds something, and the
    # box is shown on the pairing row only.
    npa=$(grep -c "pairAddrField" "$qml" || :)
    grep -qF '.concat(from ? [from] : [])' "$qml" && [ "$npa" -ge 4 ] \
        && ok "the window's Pair button sends the client address when one is typed" \
        || bad "the window has no address to send with the PIN (pairAddrField x$npa)"
fi

# ── a stopped streaming server, and the session services under a switch ────
#
# The Pair row said "turn streaming on first" and did nothing when clicked,
# beside a switch already reading On: the switch is "at every login", the server
# had stopped under it, and nothing on the page could start it again. The unit
# rows below it were facts with no action either. A stand-in syn-remote answers
# the two status records and writes down anything else it is asked to do.
echo "== Remote Desktop: a stopped server, and its unit rows"
stbin=$(mktemp -d); stlog="$stbin/args"
cat > "$stbin/syn-remote" <<STUB
#!/bin/sh
case "\$*" in
    "status --rec")        printf 'streaming\t%s\n' "\${ST_RUN:-no}" ;;
    "stream status --rec") printf 'atlogin\t%s\nsunshine\tyes\n' "\${ST_LOGIN:-yes}" ;;
    *)                     printf '%s\n' "\$*" >> "$stlog" ;;
esac
STUB
chmod +x "$stbin/syn-remote"
pair_action() {
    PATH="$stbin:$PATH" "$BIN" --rec remote \
        | awk -F'\t' '$2 == "Pair a Moonlight client" { print $6 }'
}
[ "$(ST_RUN=yes pair_action)" = "set:remote-stream-pair" ] \
    && ok "with the server running, the Pair row takes a PIN" \
    || bad "running server: Pair row action is [$(ST_RUN=yes pair_action)]"
[ "$(ST_RUN=no ST_LOGIN=yes pair_action)" = "toggle:remote-stream" ] \
    && ok "with the switch On and the server stopped, the Pair row starts it" \
    || bad "stopped under an On switch: Pair row action is [$(ST_RUN=no ST_LOGIN=yes pair_action)]"
[ "$(ST_RUN=no ST_LOGIN=no pair_action)" = "toggle:remote-stream" ] \
    && ok "with streaming off, the Pair row turns it on" \
    || bad "streaming off: Pair row action is [$(ST_RUN=no ST_LOGIN=no pair_action)]"

refuses "unit --user will not enable — the switch does" 2 --dry-run unit --user enable syn-remote-stream.service
refuses "unit --user will not disable either"             2 --dry-run unit --user disable vibe-wake.service
refuses "unit --user refuses what is not a unit name"     2 --dry-run unit --user start 'x;id'
# ⛔ --dry-run on every one of these. Without it a stand-in PATH missed would
# be the real systemctl, stopping the live server of whoever runs the suite.
out=$(PATH="$stbin:$PATH" "$BIN" --dry-run unit --user stop syn-remote.service 2>&1)
out2=$(PATH="$stbin:$PATH" "$BIN" --dry-run unit --user start syn-remote-stream.service 2>&1)
[ "$out" = "would run: syn-remote stop" ] && [ "$out2" = "would run: syn-remote stream start" ] \
    && ok "syn-remote's servers start and stop through syn-remote, which also clears its count" \
    || bad "syn-remote's unit rows bypassed it: [$out] [$out2]"
out=$("$BIN" --dry-run unit --user restart syn-remote.service 2>&1)
[ "$out" = "would run: systemctl --user restart syn-remote.service" ] \
    && ok "restart goes to the USER manager" \
    || bad "unit --user restart ran: [$out]"
out=$("$BIN" --dry-run unit --user start vibe-wake.service 2>&1)
[ "$out" = "would run: systemctl --user start vibe-wake.service" ] \
    && ok "any other session service goes to the user manager" \
    || bad "unit --user start vibe-wake ran: [$out]"
rm -rf "$stbin"
if [ -r "$qml" ]; then
    grep -q '"unit", "--user", modelData' "$qml" \
        && grep -qE '"unit", *"userunit"' "$qml" \
        && ok "the window has the session-service buttons and keeps them out of Apply" \
        || bad "the QML's userunit buttons or its Apply exclusion is missing"
fi

# ── Security: the kernel-enforcement switch ─────────────────────────────────
#
# synguard arms its BPF-LSM gate by default (0.1.0-44), and
# /etc/synguard/bpf-enforce saying "off" declines it. This pane reads that file
# and writes it through pkexec. The file and /proc/cmdline are seams, and a
# stub synguard on PATH stands in for the daemon, so every answer below is the
# same on a build box, velle's desktop and a runner with no synguard at all.
SECDIR=$(mktemp -d)
mkdir -p "$SECDIR/bin" "$SECDIR/empty"
printf '#!/bin/sh\nexit 0\n' > "$SECDIR/bin/synguard"; chmod +x "$SECDIR/bin/synguard"
printf 'root=/dev/sda1 rw\n' > "$SECDIR/cmdline"
printf 'root=/dev/sda1 rw synapse.bpf_enforce=0\n' > "$SECDIR/cmdline-hatch"

secrec() {  # $1 override file, $2 cmdline file, [$3 the unit's ExecStart]
    PATH="$SECDIR/bin:$PATH" SYN_SETTINGS_GUARD_OVERRIDE="$1" \
        SYN_SETTINGS_CMDLINE="$2" \
        SYN_SETTINGS_GUARD_EXECSTART="${3:-/usr/bin/synguard --foreground --bpf-enforce}" \
        "$BIN" --rec security
}
# The Kernel enforcement row only — the pane has a second switch now.
secswitch() { awk -F'\t' '$1 == "switch" && $2 == "Kernel enforcement" { print $3 "|" $6 }' <<<"$1"; }

r=$(secrec "$SECDIR/none" "$SECDIR/cmdline")
[ "$(secswitch "$r")" = "on|toggle:kernel-enforce" ] \
    && ok "no override file: kernel enforcement reads on, and offers the switch" \
    || bad "no override file gave [$(secswitch "$r")]"

# ⛔ ONLY A CLEAR "off" TURNS IT OFF — the same cases synguard's own
# bpf_override_test pins, because two readers of one file that disagree would
# be a pane saying off over a gate that is armed.
for case in "off" "  off" "# note
off" "off  # why"; do
    printf '%s\n' "$case" > "$SECDIR/ov"
    [ "$(secswitch "$(secrec "$SECDIR/ov" "$SECDIR/cmdline")")" = "off|toggle:kernel-enforce" ] \
        && ok "override [$(printf '%s' "$case" | tr '\n' '/')] reads off" \
        || bad "override [$case] did not read off"
done
for case in "" "on" "of" "offline" "OFF" "0" "# off"; do
    printf '%s\n' "$case" > "$SECDIR/ov"
    [ "$(secswitch "$(secrec "$SECDIR/ov" "$SECDIR/cmdline")")" = "on|toggle:kernel-enforce" ] \
        && ok "override [$case] leaves it on" \
        || bad "override [$case] was read as off"
done
printf 'off\n' > "$SECDIR/target"; ln -s "$SECDIR/target" "$SECDIR/link"
[ "$(secswitch "$(secrec "$SECDIR/link" "$SECDIR/cmdline")")" = "on|toggle:kernel-enforce" ] \
    && ok "a symlink saying off is not a setting" \
    || bad "a symlinked override was followed"

# The boot escape changes what the row SAYS, not what the switch is.
r=$(secrec "$SECDIR/none" "$SECDIR/cmdline-hatch")
case $r in
    *"synapse.bpf_enforce=0"*) ok "a boot with synapse.bpf_enforce=0 is named on the row" ;;
    *) bad "the escape-hatch boot was not mentioned: [$r]" ;;
esac

# ⛔ A UNIT THAT DOES NOT ASK FOR THE GATE IS NOT "on". synguard before 44, or
# an admin's drop-in over ExecStart: the file changes nothing, so the switch
# must say off and offer nothing.
r=$(secrec "$SECDIR/none" "$SECDIR/cmdline" "/usr/bin/synguard --foreground --mode enforce")
[ "$(secswitch "$r")" = "off|-" ] \
    && ok "a unit without --bpf-enforce reads off, with no switch to flip" \
    || bad "a unit without --bpf-enforce gave [$(secswitch "$r")]"

norec=$(PATH="$SECDIR/empty" "$BIN" --rec security)
case $norec in
    *unavailable*) ok "no synguard is one unavailable row" ;;
    *) bad "the pane without synguard printed [$norec]" ;;
esac

# The write: the asking half goes through pkexec, the root half writes the file
# and restarts synguard — both only printed under --dry-run.
out=$(PATH="$SECDIR/bin:$PATH" "$BIN" --dry-run set kernel-enforce off 2>&1)
case $out in
    "would run: pkexec "*" security kernel-enforce off --as-root") ok "set kernel-enforce off asks pkexec" ;;
    *) bad "set kernel-enforce off ran: [$out]" ;;
esac
out=$(SYN_SETTINGS_GUARD_OVERRIDE="$SECDIR/ov" "$BIN" --dry-run security kernel-enforce off --as-root 2>&1)
[ "$out" = "would write $SECDIR/ov: off
would run: systemctl restart synguard.service" ] \
    && ok "the root half writes the override and restarts synguard" \
    || bad "the root half for off printed [$out]"
out=$(SYN_SETTINGS_GUARD_OVERRIDE="$SECDIR/ov" "$BIN" --dry-run security kernel-enforce on --as-root 2>&1)
[ "$out" = "would remove $SECDIR/ov
would run: systemctl restart synguard.service" ] \
    && ok "on REMOVES the file rather than writing on" \
    || bad "the root half for on printed [$out]"
rc=0; PATH="$SECDIR/bin:$PATH" "$BIN" --dry-run set kernel-enforce maybe >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 2 ] && ok "kernel-enforce refuses anything but on or off" \
                || bad "kernel-enforce accepted 'maybe' (rc=$rc)"
rc=0; "$BIN" --dry-run security kernel-enforce off >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 2 ] && ok "the root verb refuses to run without --as-root" \
                || bad "security kernel-enforce ran without --as-root (rc=$rc)"
rm -rf "$SECDIR"

# ── Security: the AppArmor switch ───────────────────────────────────────────
#
# On is lsm= with apparmor in it on the kernel command line, written where the
# bootloader's generator reads it, then the entries regenerated. Every input is
# a seam: the running LSM list, /sys/module/apparmor, /proc/cmdline, and a
# fixture root (SYN_SETTINGS_BOOT_ROOT) holding the ESP and /etc. Nothing below
# writes — the root half is only ever run with --dry-run, which prints each
# line it would write.
AADIR=$(mktemp -d)
mkdir -p "$AADIR/bin" "$AADIR/nolimupd" "$AADIR/empty" "$AADIR/mod"
for t in apparmor_parser limine-update grub-mkconfig; do
    printf '#!/bin/sh\nexit 0\n' > "$AADIR/bin/$t"; chmod +x "$AADIR/bin/$t"
done
cp "$AADIR/bin/apparmor_parser" "$AADIR/nolimupd/"
printf 'capability,landlock,lockdown,yama,bpf' > "$AADIR/lsm-off"
printf 'capability,landlock,lockdown,yama,apparmor,bpf' > "$AADIR/lsm-on"
printf 'capability,selinux,bpf' > "$AADIR/lsm-selinux"
printf 'root=/dev/sda1 rw\n' > "$AADIR/proc-plain"
printf 'root=/dev/sda1 rw lsm=landlock,apparmor,bpf\n' > "$AADIR/proc-lsm"

aafx() {  # a fresh fixture root: $1 its name, $2 limine|grub|sdb|both
    local r="$AADIR/$1"
    rm -rf "$r"; mkdir -p "$r/boot" "$r/etc/default" "$r/etc/kernel"
    case $2 in
        limine) : > "$r/boot/limine.conf" ;;
        grub)   mkdir -p "$r/boot/grub"; : > "$r/boot/grub/grub.cfg" ;;
        sdb)    mkdir -p "$r/boot/loader/entries" ;;
        both)   : > "$r/boot/limine.conf"; mkdir -p "$r/boot/grub"; : > "$r/boot/grub/grub.cfg" ;;
    esac
    echo "$r"
}
aarun() {  # $1 root, $2 running LSM list; the rest is syn-settings' argv
    local root=$1 lsm=$2; shift 2
    PATH="${AAPATH:-$AADIR/bin:$PATH}" SYN_SETTINGS_BOOT_ROOT="$root" \
        SYN_SETTINGS_LSM="$lsm" SYN_SETTINGS_APPARMOR_MODULE="${AAMOD:-$AADIR/mod}" \
        SYN_SETTINGS_CMDLINE="${AAPROC:-$AADIR/proc-plain}" "$BIN" "$@" 2>&1
}
aaswitch() { awk -F'\t' '$1 == "switch" && $2 == "AppArmor" { print $3 "|" $6 }' <<<"$1"; }
aadetail() { awk -F'\t' '$1 == "switch" && $2 == "AppArmor" { print $5 }' <<<"$1"; }

# limine reading /etc/kernel/cmdline — this desktop's shape.
r=$(aafx kc limine)
printf 'root=/dev/sda1 rw quiet\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-off" --rec security)
[ "$(aaswitch "$out")" = "off|toggle:apparmor" ] \
    && ok "no lsm= on the command line: AppArmor reads off, and offers the switch" \
    || bad "the plain limine fixture gave [$(aaswitch "$out")]"
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
# ⛔ bpf IS KEPT, and the list is the running one — synguard's gate is bpf.
grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 rw quiet lsm=landlock,lockdown,yama,apparmor,bpf" <<<"$out" \
    && ok "on appends the RUNNING list with apparmor before bpf, capability left out" \
    || bad "on, /etc/kernel/cmdline: [$out]"
grep -qxF "would run: limine-update" <<<"$out" \
    && ok "on regenerates limine's entries" || bad "limine-update was not run: [$out]"
grep -qxF "would run: systemctl enable apparmor.service" <<<"$out" \
    && ok "on enables apparmor.service" || bad "apparmor.service was not enabled: [$out]"
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor off --as-root)
grep -q '^would write' <<<"$out" \
    && bad "off rewrote a command line that has no apparmor: [$out]" \
    || ok "off with nothing to remove writes nothing"
grep -qxF "would run: systemctl disable apparmor.service" <<<"$out" \
    && ok "off disables apparmor.service" || bad "off did not disable the unit: [$out]"

# An lsm= already there is edited in place — never a second one.
printf 'root=/dev/sda1 lsm=landlock,yama,bpf acpi_osi="Windows 2015" rw\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 lsm=landlock,yama,apparmor,bpf acpi_osi=\"Windows 2015\" rw" <<<"$out" \
    && ok "an existing lsm= gets apparmor in place, and a quoted parameter with a blank survives" \
    || bad "in-place edit: [$out]"
printf 'root=/dev/sda1 lsm=landlock,yama,apparmor,bpf rw\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-on" --rec security)
[ "$(aaswitch "$out")" = "on|toggle:apparmor" ] \
    && ok "apparmor in lsm= and running: on" || bad "configured and running gave [$(aaswitch "$out")]"
case $(aadetail "$(aarun "$r" "$AADIR/lsm-off" --rec security)") in
    "on from the next restart"*) ok "configured but not running says it starts at the next restart" ;;
    *) bad "configured, not running: [$(aadetail "$(aarun "$r" "$AADIR/lsm-off" --rec security)")]" ;;
esac
out=$(aarun "$r" "$AADIR/lsm-on" --dry-run security apparmor off --as-root)
grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 lsm=landlock,yama,bpf rw" <<<"$out" \
    && ok "off takes apparmor out of the list and leaves the rest" \
    || bad "off, in place: [$out]"
printf 'root=/dev/sda1 lsm=apparmor rw\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-on" --dry-run security apparmor off --as-root)
grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 rw" <<<"$out" \
    && ok "an lsm= left empty goes, with its blank" || bad "emptied lsm=: [$out]"

# The kernel's own default already has apparmor (no lsm= this boot): on is
# already so, and off has to write a list without it.
printf 'root=/dev/sda1 rw\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-on" --rec security)
[ "$(aaswitch "$out")" = "on|toggle:apparmor" ] \
    && ok "a kernel whose default list has apparmor reads on with no lsm=" \
    || bad "default-on kernel gave [$(aaswitch "$out")]"
out=$(aarun "$r" "$AADIR/lsm-on" --dry-run security apparmor off --as-root)
grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 rw lsm=landlock,lockdown,yama,bpf" <<<"$out" \
    && ok "off on such a kernel writes the running list without apparmor" \
    || bad "off on a default-on kernel: [$out]"
AAPROC="$AADIR/proc-lsm" out=$(AAPROC="$AADIR/proc-lsm" aarun "$r" "$AADIR/lsm-on" --rec security)
[ "$(aaswitch "$out")" = "off|toggle:apparmor" ] \
    && ok "running only because THIS boot's lsm= said so: the files say off" \
    || bad "running via this boot's lsm=: [$(aaswitch "$out")]"

# /etc/default/limine, the way syn-install writes it, wins over
# /etc/kernel/cmdline; an empty key is not a command line.
r=$(aafx dl limine)
printf 'root=/dev/sda1 rw\n' > "$r/etc/kernel/cmdline"
cat > "$r/etc/default/limine" <<'LIM'
# Written by syn-install.
KERNEL_CMDLINE[default]="root=/dev/sda1 rw nvidia_drm.modeset=1"
KERNEL_CMDLINE[fallback]=
ESP_PATH="/boot"
LIM
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
grep -qxF "would write $r/etc/default/limine: KERNEL_CMDLINE[default]=\"root=/dev/sda1 rw nvidia_drm.modeset=1 lsm=landlock,lockdown,yama,apparmor,bpf\"" <<<"$out" \
    && ok "/etc/default/limine: the list goes inside the quotes" \
    || bad "/etc/default/limine: [$out]"
grep -q "etc/kernel/cmdline\|KERNEL_CMDLINE\[fallback\]" <<<"$out" \
    && bad "on touched /etc/kernel/cmdline or the empty fallback key: [$out]" \
    || ok "/etc/kernel/cmdline and an empty key are left alone when /etc/default/limine has the command line"
cat > "$r/etc/default/limine" <<'LIM'
KERNEL_CMDLINE[default]+=root=/dev/sda1 rw
KERNEL_CMDLINE[default]+=quiet
LIM
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
[ "$(grep -c '^would write' <<<"$out")" = 1 ] \
    && grep -qxF "would write $r/etc/default/limine: KERNEL_CMDLINE[default]+=quiet lsm=landlock,lockdown,yama,apparmor,bpf" <<<"$out" \
    && ok "+= lines: one lsm=, on the last line of the key" \
    || bad "+= lines: [$out]"
cat > "$r/etc/default/limine" <<'LIM'
KERNEL_CMDLINE[default]="root=/dev/sda1 rw lsm=landlock,apparmor,bpf"
KERNEL_CMDLINE[linux-lts]="root=/dev/sda1 rw"
LIM
out=$(aarun "$r" "$AADIR/lsm-on" --rec security)
[ "$(aaswitch "$out")" = "off|toggle:apparmor" ] \
    && case $(aadetail "$out") in "on for some boot entries"*) true ;; *) false ;; esac \
    && ok "apparmor on one kernel's command line and not another's reads as partly on" \
    || bad "partial: [$(aaswitch "$out") $(aadetail "$out")]"

# limine with no generator: refused BEFORE anything is written.
r=$(aafx nogen limine)
printf 'root=/dev/sda1 rw\n' > "$r/etc/kernel/cmdline"
rc=0; out=$(AAPATH="$AADIR/nolimupd" aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root) || rc=$?
[ "$rc" = 2 ] && ! grep -q '^would write' <<<"$out" \
    && ok "no limine-update: refused, and nothing would be written" \
    || bad "no limine-update (rc=$rc): [$out]"
# …and with no file to edit at all, the switch is not offered.
rm "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-off" --rec security)
[ "$(aaswitch "$out")" = "off|-" ] \
    && ok "limine reading /proc/cmdline: no switch to flip" \
    || bad "no command line file gave [$(aaswitch "$out")]"
rc=0; aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root >/dev/null || rc=$?
[ "$rc" = 2 ] && ok "…and the root half refuses" || bad "no command line file: rc=$rc"

# GRUB: _DEFAULT gets it, _LINUX is left, grub-mkconfig regenerates.
r=$(aafx grub grub)
cat > "$r/etc/default/grub" <<'GRB'
GRUB_DEFAULT=0
GRUB_CMDLINE_LINUX_DEFAULT="loglevel=3 quiet"
GRUB_CMDLINE_LINUX="cryptdevice=UUID=x:root"
GRB
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
grep -qxF "would write $r/etc/default/grub: GRUB_CMDLINE_LINUX_DEFAULT=\"loglevel=3 quiet lsm=landlock,lockdown,yama,apparmor,bpf\"" <<<"$out" \
    && [ "$(grep -c '^would write' <<<"$out")" = 1 ] \
    && grep -qxF "would run: grub-mkconfig -o $r/boot/grub/grub.cfg" <<<"$out" \
    && ok "GRUB: _DEFAULT gets the list, _LINUX does not, grub-mkconfig regenerates" \
    || bad "GRUB: [$out]"
printf 'GRUB_CMDLINE_LINUX_DEFAULT=quiet\n' > "$r/etc/default/grub"
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
grep -qxF "would write $r/etc/default/grub: GRUB_CMDLINE_LINUX_DEFAULT=\"quiet lsm=landlock,lockdown,yama,apparmor,bpf\"" <<<"$out" \
    && ok "an unquoted GRUB value is quoted once it has a blank in it" \
    || bad "unquoted GRUB: [$out]"

# systemd-boot: every entry's options line, and /etc/kernel/cmdline.
r=$(aafx sdb sdb)
printf 'title SynapseOS\nlinux /vmlinuz-linux\noptions root=/dev/sda1 rw\n' > "$r/boot/loader/entries/synapseos.conf"
printf 'title Fallback\nlinux /vmlinuz-linux\noptions  root=/dev/sda1 rw\n' > "$r/boot/loader/entries/synapseos-fallback.conf"
printf 'root=/dev/sda1 rw\n' > "$r/etc/kernel/cmdline"
out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root)
grep -qxF "would write $r/boot/loader/entries/synapseos.conf: options root=/dev/sda1 rw lsm=landlock,lockdown,yama,apparmor,bpf" <<<"$out" \
    && grep -qxF "would write $r/boot/loader/entries/synapseos-fallback.conf: options  root=/dev/sda1 rw lsm=landlock,lockdown,yama,apparmor,bpf" <<<"$out" \
    && grep -qxF "would write $r/etc/kernel/cmdline: root=/dev/sda1 rw lsm=landlock,lockdown,yama,apparmor,bpf" <<<"$out" \
    && ! grep -q 'would run: limine-update\|grub-mkconfig' <<<"$out" \
    && ok "systemd-boot: every entry and /etc/kernel/cmdline, nothing to regenerate" \
    || bad "systemd-boot: [$out]"

# The refusals.
r=$(aafx two both)
printf 'GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n' > "$r/etc/default/grub"
rc=0; out=$(aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root) || rc=$?
[ "$rc" = 2 ] && ! grep -q '^would' <<<"$out" \
    && ok "two bootloaders configured: refused, nothing done" || bad "two bootloaders (rc=$rc): [$out]"
r=$(aafx se limine)
printf 'root=/dev/sda1 rw\n' > "$r/etc/kernel/cmdline"
rc=0; aarun "$r" "$AADIR/lsm-selinux" --dry-run security apparmor on --as-root >/dev/null || rc=$?
[ "$rc" = 2 ] && ok "SELinux running: on is refused" || bad "SELinux running: rc=$rc"
out=$(AAPATH="$AADIR/empty" aarun "$r" "$AADIR/lsm-off" --rec security)
case $(aaswitch "$out") in
    "unavailable|-") ok "no apparmor package: one unavailable row" ;;
    *) bad "no apparmor_parser: [$(aaswitch "$out")]" ;;
esac
rc=0; AAPATH="$AADIR/empty" aarun "$r" "$AADIR/lsm-off" --dry-run security apparmor on --as-root >/dev/null || rc=$?
[ "$rc" = 2 ] && ok "…and on is refused without it" || bad "on without apparmor_parser: rc=$rc"
out=$(AAMOD="$AADIR/no-such-module" aarun "$r" "$AADIR/lsm-off" --rec security)
case $(aadetail "$out") in
    "this kernel was built without AppArmor") ok "a kernel without AppArmor says so" ;;
    *) bad "no /sys/module/apparmor: [$(aadetail "$out")]" ;;
esac

out=$(PATH="$AADIR/bin:$PATH" "$BIN" --dry-run set apparmor on 2>&1)
case $out in
    "would run: pkexec "*" security apparmor on --as-root") ok "set apparmor on asks pkexec" ;;
    *) bad "set apparmor on ran: [$out]" ;;
esac
rc=0; "$BIN" --dry-run set apparmor maybe >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 2 ] && ok "apparmor refuses anything but on or off" || bad "apparmor accepted 'maybe' (rc=$rc)"
rc=0; "$BIN" --dry-run security apparmor on >/dev/null 2>&1 || rc=$?
[ "$rc" -eq 2 ] && ok "the AppArmor root verb refuses to run without --as-root" \
                || bad "security apparmor ran without --as-root (rc=$rc)"
rm -rf "$AADIR"

if [ "$fails" -gt 0 ]; then
    printf '\n%d test(s) failed\n' "$fails"
    exit 1
fi
printf '\nall tests passed\n'
