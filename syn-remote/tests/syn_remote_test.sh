#!/usr/bin/env bash
# syn_remote_test.sh — the wrapper, without a network and without a desktop.
#
# syn-remote is thin on purpose: wayvnc does the VNC and synui already hands it
# capture and input. What is HERE is the part a wrapper has to get right, and
# every one of these has a silent failure behind it:
#
#   - WHERE IT LISTENS. synnet's default-drop input chain accepts everything
#     from 10/8, 172.16/12 and 192.168/16, so a bind address that quietly moved
#     to 0.0.0.0 would put a desktop on the LAN with nothing saying so.
#   - WHO CAN READ THE PASSWORD. The settings file holds it, and it is written
#     through a temporary on every change — chmod'ing once at creation left it
#     world-readable after the next `listen`.
#   - WHAT COMES OUT OF `password`. It is read as `PW=$(syn-remote password)`,
#     and the first run of that also makes the TLS certificate; a progress line
#     on stdout ends up inside the password.
#   - WAKING THE SCREEN. A blanked output cannot be captured at all, so without
#     the wake-on-connect a viewer gets a black rectangle it cannot click out
#     of. Driven here against stubs, because the real thing needs a compositor.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

here=$(cd "$(dirname "$0")" && pwd)
SR="$here/../syn-remote.sh"
[ -x "$SR" ] || { echo "ABORT no syn-remote.sh beside the suite"; exit 2; }

pass=0 fail=0
ok()  { printf '  ok    %s\n' "$1"; pass=$((pass + 1)); }
bad() { printf '  FAIL  %s\n' "$1" >&2; fail=$((fail + 1)); }
check() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 — expected [$2], got [$3]"; fi; }

T=$(mktemp -d /tmp/synremote.XXXXXX)
trap 'rm -rf "$T"' INT TERM EXIT
export XDG_CONFIG_HOME="$T/config" XDG_RUNTIME_DIR="$T/run"
mkdir -p "$XDG_RUNTIME_DIR"

# ⚠ NO systemctl, NO wayvnc, NO wlopm on PATH unless a case puts one there.
# This suite must not enable a unit or open a port on the machine running it.
stub="$T/bin"; mkdir -p "$stub"
# ⚠ IT ANSWERS PER UNIT, because one of the two servers has to be able to be
# running while the other is not — that is the whole of `route` in the status
# record, and a stub that called everything dead could not tell the two apart.
# SR_TEST_STREAM_ACTIVE is how a case says the streaming unit is up.
cat > "$stub/systemctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SR_TEST_LOG"
case "$*" in
    *is-active*syn-remote-stream*)
        [ "${SR_TEST_STREAM_ACTIVE:-no}" = yes ] && { echo active; exit 0; }
        echo inactive; exit 3 ;;
    *is-active*)  exit 3 ;;
    *is-enabled*) echo disabled; exit 1 ;;
esac
exit 0
EOF
chmod +x "$stub/systemctl"
export SR_TEST_LOG="$T/systemctl.log"
PATH="$stub:$PATH"

echo "syn-remote"

# ── 1. where it listens ───────────────────────────────────
check "the default is this machine only" "127.0.0.1" "$("$SR" status --rec | awk -F'\t' '$1=="address"{print $2}')"
check "...which the record calls local"  "local"     "$("$SR" status --rec | awk -F'\t' '$1=="scope"{print $2}')"

"$SR" listen lan >/dev/null 2>&1
check "listen lan opens it to the network" "0.0.0.0" "$("$SR" status --rec | awk -F'\t' '$1=="address"{print $2}')"
check "...and the record says so"          "lan"     "$("$SR" status --rec | awk -F'\t' '$1=="scope"{print $2}')"
"$SR" listen local >/dev/null 2>&1
check "...and listen local closes it again" "127.0.0.1" "$("$SR" status --rec | awk -F'\t' '$1=="address"{print $2}')"

# ── 2. the password, and who can read it ──────────────────
#
# ⛔ CAPTURED THE WAY A SCRIPT CAPTURES IT, stderr discarded. Anything this
# prints that is not the password lands inside somebody's password.
pw=$("$SR" password 2>/dev/null)
check "password prints the password and nothing else" 20 "${#pw}"
case "$pw" in *[!A-Za-z0-9]*) bad "the generated password has something odd in it: [$pw]" ;;
              *) ok "...twenty characters of it" ;; esac

conf="$XDG_CONFIG_HOME/syn-remote/syn-remote.conf"
check "the file holding it is 0600" "600" "$(stat -c '%a' "$conf" 2>/dev/null)"
# ⛔ AFTER ANOTHER WRITE, which is where this actually broke: the settings file
# is replaced through a temporary, so a chmod at creation does not survive.
"$SR" listen lan >/dev/null 2>&1; "$SR" listen local >/dev/null 2>&1
check "...and still 0600 after a later change" "600" "$(stat -c '%a' "$conf" 2>/dev/null)"

"$SR" password "hunter2" >/dev/null 2>&1
check "a password can be set by hand" "hunter2" "$("$SR" password 2>/dev/null)"
new=$("$SR" password new 2>/dev/null)
[ "$new" != "hunter2" ] && [ ${#new} -eq 20 ] && ok "...and rolled" || bad "password new did not roll it"

# ⛔ ONE LINE PER SETTING. A pasted value carrying a newline would become a
# second setting silently, and the value people paste is the password.
out=$("$SR" password "$(printf 'a\nb')" 2>&1)
grep -q newline <<<"$out" && ok "a value with a newline in it is refused" \
                          || bad "a newline was accepted into the settings file"

# ── 3. the config wayvnc is actually given ────────────────
SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
ensure_credentials >/dev/null 2>&1
write_wayvnc_config
wv="$XDG_CONFIG_HOME/wayvnc/config"
check "wayvnc's config is written 0600" "600" "$(stat -c '%a' "$wv" 2>/dev/null)"
# enable_auth REQUIRES all three (wayvnc(1)); two of them is a server that
# refuses to start, and none of them is a desktop on the LAN with no password.
for k in enable_auth certificate_file private_key_file password address port; do
    grep -q "^$k=" "$wv" && ok "...and carries $k" || bad "the generated config has no $k"
done
check "auth is on" "enable_auth=true" "$(grep '^enable_auth=' "$wv")"
[ -s "$CERT" ] && [ -s "$KEY" ] && ok "the TLS certificate and key exist" \
                                || bad "no certificate was made"
check "the private key is 0600" "600" "$(stat -c '%a' "$KEY" 2>/dev/null)"

# ── 4. PAM instead of a second secret ─────────────────────
set_setting pam on
write_wayvnc_config
grep -q '^enable_pam=true' "$wv" && ok "auth pam asks PAM instead" || bad "enable_pam not written"
grep -q '^password=' "$wv" && bad "the password is still in the config under PAM" \
                           || ok "...and the password is left out of the config"
set_setting pam off
write_wayvnc_config
grep -q '^password=' "$wv" && ok "...and comes back when PAM is off" || bad "password not restored"

# ⛔ AND IT SAYS WHETHER THERE IS A LOCKOUT. wayvnc's PAM service is pam_unix
# alone, and wayvnc runs as the user, where pam_faillock cannot keep a tally.
# Up to 18 this was presented as "the same three-try lockout as any other
# login" when there was none; since 23 the lockout is syn-remote's own
# (syn-remote-pamguard.c), and a machine without it is told so.
printf 'auth required pam_unix.so nodelay deny=3 unlock_time=600\n' > "$T/wayvnc.pam"
out=$(SYN_REMOTE_WAYVNC_PAM="$T/wayvnc.pam" SYN_REMOTE_PAMGUARD="$T/no-such.so" \
      SYN_REMOTE_SOURCE_ONLY=1 bash -c '. "$0"; cmd_auth pam' "$SR" 2>&1)
printf '%s\n' "$out" | grep -q 'has no lockout' \
    && ok "without the guard, auth pam says the sign-in has no lockout" \
    || bad "auth pam does not say there is no lockout: $out"
set_setting pam off

# ── 4b. the lockout in front of PAM ───────────────────────
#
# Built from the shipped source and driven through REAL libpam: pamtry signs
# in once against a private policy (pam_deny = a wrong password, pam_permit =
# the right one), with the guard preloaded exactly as `run` preloads it into
# wayvnc. Numbers shortened: a 3 s lock, a 200 ms delay.
if command -v gcc >/dev/null 2>&1 && [ -r /usr/include/security/pam_appl.h ] &&
   gcc -shared -fPIC -O2 -Wall -Wextra -Werror -o "$T/pamguard.so" \
       "$here/../syn-remote-pamguard.c" -ldl 2>"$T/gcc.log" &&
   gcc -O2 -Wall -Wextra -Werror -o "$T/pamtry" "$here/pamtry.c" -lpam 2>>"$T/gcc.log"; then
    mkdir -p "$T/pam.d"
    echo 'auth required pam_deny.so'   > "$T/pam.d/wrong"
    echo 'auth required pam_permit.so' > "$T/pam.d/right"
    try() {
        LD_PRELOAD="$T/pamguard.so" SYN_REMOTE_PAMGUARD_STATE="$T/pamfails" \
        SYN_REMOTE_PAMGUARD_UNLOCK_S=3 SYN_REMOTE_PAMGUARD_DELAY_MS=200 \
            "$T/pamtry" "$T/pam.d" "$1" 2>>"$T/pamguard.log"
    }
    check "without the guard, wrong is wrong and right is right" "fail ok" \
          "$("$T/pamtry" "$T/pam.d" wrong) $("$T/pamtry" "$T/pam.d" right)"
    t0=$(date +%s%N); first=$(try wrong); t1=$(date +%s%N)
    check "a wrong password is refused" fail "$first"
    check "...and costs the failure delay" yes \
          "$([ $(( (t1 - t0) / 1000000 )) -ge 200 ] && echo yes || echo no)"
    check "two more are refused too" "fail fail" "$(try wrong) $(try wrong)"
    check "⛔ after three, even the RIGHT password is refused" locked "$(try right)"
    check "...and the journal says it is locked" 1 \
          "$(grep -c 'PAM sign-in locked for 3 s' "$T/pamguard.log")"
    check "the count is kept where only this user can write it" 600 \
          "$(stat -c '%a' "$T/pamfails" 2>/dev/null)"
    sleep 3.3
    check "the lock lifts by itself" ok "$(try right)"
    check "a success clears the count" "fail fail ok fail" \
          "$(try wrong) $(try wrong) $(try right) $(try wrong)"
else
    bad "the lockout could not be built here: $(head -3 "$T/gcc.log" 2>/dev/null)"
fi

# `run` preloads it into wayvnc when PAM is on, and only then. The session and
# the watcher are stood in for; the stub wayvnc only prints what it was given.
cat > "$T/wayvnc-env" <<'EOF2'
#!/bin/sh
printf 'preload=%s state=%s\n' "${LD_PRELOAD:-}" "${SYN_REMOTE_PAMGUARD_STATE:-}"
EOF2
chmod +x "$T/wayvnc-env"
runenv() {
    mkdir -p "$T/envbin"; ln -sf "$T/wayvnc-env" "$T/envbin/wayvnc"
    PATH="$T/envbin:$PATH" SYN_REMOTE_PAMGUARD="$1" SYN_REMOTE_SOURCE_ONLY=1 \
        bash -c '. "$0"; wait_for_session() { echo wayland-test; }
                 wait_for_output() { :; }
                 startup_output() { return 1; }; watcher_main() { :; }
                 cmd_run' "$SR" 2>&1
}
: > "$T/guard.so"
set_setting pam on
out=$(runenv "$T/guard.so")
check "with PAM on, run starts wayvnc behind the lockout" \
      "preload=$T/guard.so state=$XDG_RUNTIME_DIR/syn-remote.pam-failures" \
      "$(grep '^preload=' <<<"$out")"
out=$(runenv "$T/no-such.so")
check "...and without it installed, says so and starts anyway" "1 preload= state=" \
      "$(grep -c 'lockout is not installed' <<<"$out") $(grep '^preload=' <<<"$out")"
set_setting pam off
out=$(runenv "$T/guard.so")
check "with PAM off there is nothing to guard" "preload= state=" "$(grep '^preload=' <<<"$out")"

# ── 5. the record ─────────────────────────────────────────
#
# ⚠ NEVER TRANSLATED, and matched on by the window: the first row names the
# columns and the values are identifiers.
rec=$("$SR" status --rec)
check "the record's first row names the columns" "field	value" "$(head -1 <<<"$rec")"
for f in running atlogin connections address port scope auth session wayvnc; do
    grep -q "^$f	" <<<"$rec" || bad "the record has no $f row"
done
ok "...and carries every field the window reads"
# ⛔ PREPENDING TO PATH CANNOT HIDE A BINARY THAT IS REALLY THERE. This
# assertion used to read the ordinary environment and expect "no", which is
# true only on a machine where wayvnc happens not to be installed — so it
# passed in CI and FAILED on any developer box that has the server this package
# depends on. The absent case has to be BUILT: a PATH holding everything the
# script calls with wayvnc removed, which means a directory of links rather
# than a guess at which coreutils it uses. A guess that misses one turns this
# into a check of whether `sed` exists.
farm="$T/nowayvnc"; mkdir -p "$farm"
for f in /usr/bin/*; do ln -s "$f" "$farm/" 2>/dev/null; done
rm -f "$farm/wayvnc"
check "a machine with no wayvnc says so" "no" \
      "$(PATH="$stub:$farm" "$SR" status --rec | awk -F'\t' '$1=="wayvnc"{print $2}')"
# ...and it only means anything if it says yes when wayvnc IS there.
#
# ⛔ THE PRESENT CASE HAS TO BE BUILT TOO. This read the ordinary environment
# and expected "yes", which is true only on a machine that happens to have the
# server installed — so it passed on every developer box and FAILED IN CI,
# where nothing installs wayvnc. Both halves of a two-sided assertion have to
# be constructed, or the suite is testing the machine it is running on.
: > "$farm/wayvnc"; chmod +x "$farm/wayvnc"
check "...and says so the other way round too" "yes" \
      "$(PATH="$stub:$farm" "$SR" status --rec | awk -F'\t' '$1=="wayvnc"{print $2}')"

# ── 6. THE WHOLE POINT: waking a blanked screen ───────────
#
# ⛔ A BLANKED OUTPUT CANNOT BE CAPTURED — measured on synui, where `grim`
# answers "failed to copy output" once the idle blank stage has fired. So a
# connection has to turn the outputs back on and hold an inhibitor, or an
# unattended machine is a black rectangle ten minutes after the last keypress.
#
# Driven against a fake event stream, because the real one needs a compositor,
# a server and somebody connecting to it.
cat > "$stub/wlopm" <<EOF
#!/bin/sh
printf 'wlopm %s\n' "\$*" >> "$T/actions.log"
EOF
# ⛔ THIS STUB CHECKS ITS ARGUMENTS, and that is the whole point of it. The
# first version printed these four events however it was called, so the suite
# passed for every pkgrel while the shipped invocation
# (`event-receive --wait --reconnect`) was rejected by the real wayvncctl with
# `ERROR: Unknown option: "wait"` — the global options belong BEFORE the
# subcommand. A stub that accepts anything tests nothing about the one line
# that has to be right.
cat > "$stub/wayvncctl" <<'EOF'
#!/bin/sh
cmd=
for a in "$@"; do
    if [ -z "$cmd" ]; then
        case "$a" in
            -j|--json|-w|--wait|-r|--reconnect|-v|--verbose) continue ;;
            event-receive) cmd=$a; continue ;;
            # ⚠ REAL SUBCOMMANDS TOO. watch_clients also asks which output is
            # being captured; a stub that only knew event-receive reported the
            # watcher's own arguments as refused.
            output-list|output-set) cmd=$a; continue ;;
        esac
    else
        case "$a" in --show=*|-h|--help) continue ;; esac
    fi
    printf 'ctl-rejected %s\n' "$*" >> "$SR_CTL_LOG"
    printf 'ERROR: Unknown option: "%s"\n' "${a##-}" >&2
    exit 1
done
[ -n "$cmd" ] || { printf 'ctl-rejected %s\n' "$*" >> "$SR_CTL_LOG"; exit 1; }
# An output query in this section has nothing to say: the case under test is
# the wake path, and an empty list makes ensure_output a no-op.
[ "$cmd" = output-list ] && { printf '[]\n'; exit 0; }
[ "$cmd" = output-set ]  && exit 0
printf '%s\n' '{"method":"client-connected","params":{"connection_count":1}}'
printf '%s\n' '{"method":"client-connected","params":{"connection_count":2}}'
printf '%s\n' '{"method":"client-disconnected","params":{"connection_count":1}}'
printf '%s\n' '{"method":"client-disconnected","params":{"connection_count":0}}'
EOF
export SR_CTL_LOG="$T/actions.log"
cat > "$stub/fake-inhibit" <<EOF
#!/bin/sh
while IFS= read -r -n1 c; do printf 'inhibit %s\n' "\$c" >> "$T/actions.log"; done
EOF
chmod +x "$stub/wlopm" "$stub/wayvncctl" "$stub/fake-inhibit"
IDLE_INHIBIT="$stub/fake-inhibit"
STATE="$T/state"
# ⚠ BOUNDED. watch_clients retries its event stream for ever in real use
# (that is the pkgrel-14 fix); a test that calls it must say how many tries
# it wants or the suite never returns.
SYN_REMOTE_WATCH_RETRIES=1 SYN_REMOTE_WATCH_BACKOFF=0
watch_clients
sleep 0.5
acts=$(tr '\n' ' ' < "$T/actions.log" 2>/dev/null)

case "$acts" in *"wlopm --on"*) ok "a connection turns the outputs back on" ;;
                *) bad "nothing woke the screen: [$acts]" ;; esac
case "$acts" in *"inhibit 1"*) ok "...and holds the machine awake" ;;
                *) bad "no idle inhibitor was taken: [$acts]" ;; esac
case "$acts" in *"inhibit 0"*) ok "...and releases it when the last one leaves" ;;
                *) bad "the inhibitor was never released: [$acts]" ;; esac
# ⛔ AND THE INVOCATION IS ONE THE REAL TOOL ACCEPTS. Named separately from the
# three above because it fails the same way as "the compositor was not there"
# and is a different bug: the options have to precede the subcommand, or
# wayvncctl exits 1 and the watcher is gone for the rest of the session.
case "$acts" in *ctl-rejected*) bad "wayvncctl refused the watcher's arguments: [$acts]" ;;
                *) ok "...and asked wayvncctl for events in a form it accepts" ;; esac
# ⚠ ONCE, NOT PER CLIENT. Two viewers is one screen: waking and inhibiting
# again on the second is harmless, but releasing on the FIRST disconnect while
# somebody is still watching is not.
check "the screen is woken once, not per viewer" 1 "$(grep -c 'wlopm --on' "$T/actions.log")"
check "...and released once, when the count reaches zero" 1 "$(grep -c 'inhibit 0' "$T/actions.log")"
check "the state file follows the count" "connections=0" "$(cat "$STATE" 2>/dev/null)"

# ⛔ AND A STALE FILE NEVER CLAIMS A VIEWER. The bar reads this count; a state
# file outliving the server it describes would leave an indicator saying
# somebody is watching this screen over a server that is not there — worse than
# no indicator, and the failure synui's Recording.qml has a paragraph about.
printf 'connections=3\n' > "$XDG_RUNTIME_DIR/syn-remote.state"
check "a stale count reads as nobody while the server is stopped" "0" \
      "$("$SR" status --rec | awk -F'\t' '$1=="connections"{print $2}')"
rm -f "$XDG_RUNTIME_DIR/syn-remote.state"

# ── 7. the unit ───────────────────────────────────────────
unit="$here/../syn-remote.service"
grep -q '^ExecStart=/usr/bin/syn-remote run$' "$unit" &&
    ok "the unit runs the wrapper, not wayvnc directly" ||
    bad "the unit's ExecStart is not 'syn-remote run'"
grep -q '^WantedBy=default.target' "$unit" &&
    ok "...as a user unit" || bad "the unit is not WantedBy=default.target"

# ⛔ THE UNIT IS STARTED BEFORE THE COMPOSITOR EXISTS, so its first seconds are
# a race it is MEANT to lose. With systemd's default start limit — five starts
# in ten seconds — it burned every retry inside that race and gave up for the
# whole login: enabled, and dead, until somebody toggled it off and on. Both
# halves of that fix are load-bearing and neither is visible in the running
# system until a reboot, which is why they are asserted here.
grep -q '^StartLimitIntervalSec=0$' "$unit" &&
    ok "the unit has no start limit, so a lost race is not permanent" ||
    bad "the unit can still exhaust its start limit while synui is coming up"
grep -q '^Restart=always$' "$unit" &&
    ok "...and restarts even on a clean exit, so a new login is picked up" ||
    bad "Restart is not 'always'; a clean exit would strand the unit inactive"

# ⛔ AND IT DOES NOT SPEND NINETY SECONDS STOPPING. wayvnc segfaults one second
# into suspend entry, inside its own teardown; systemd then SIGTERMs the cgroup,
# one `wayvncctl --wait --reconnect` does not go, and the DEFAULT stop timeout
# runs in full before anything is killed. Measured on the reference desktop:
# 03:05:50 crash, 03:07:34 SIGKILL, 03:07:39 back up — 104 seconds with nothing
# listening on 5900, which is every report of "it will not connect after sleep".
grep -q '^TimeoutStopSec=' "$unit" &&
    ok "...and is given a stop timeout, so a crash at suspend costs seconds" ||
    bad "no TimeoutStopSec: a stuck child holds the unit down for systemd's default 90s"

# ⚠ AND THE WRAPPER WAITS RATHER THAN DYING. `run` used to die the instant
# $XDG_RUNTIME_DIR/synui-display was missing. Driven here with no compositor
# and a one-second budget: it must spend that second and then say what it was
# waiting for, not exit at once.
#
# ⛔ WAYLAND_DISPLAY IS UNSET FOR THIS CASE, and wayvnc is stubbed. wayland_socket
# falls back to $WAYLAND_DISPLAY when there is no synui-display file, so a suite
# run from inside a desktop would find the LIVE socket, sail past the wait and
# exec a REAL VNC server on the machine running the tests — a test that opens a
# port on the developer's desktop. The stub is the second lock: even if the
# wait were skipped, nothing that serves anything can start from here.
cat > "$stub/wayvnc" <<'EOF'
#!/bin/sh
echo "STUB WAYVNC SHOULD NOT HAVE RUN" >&2
exit 97
EOF
chmod +x "$stub/wayvnc"
( unset WAYLAND_DISPLAY
  SYN_REMOTE_SESSION_WAIT=1 "$SR" run >"$T/run.out" 2>"$T/run.err" )
check "...and no server was started to find that out" 0 \
      "$(grep -c 'STUB WAYVNC' "$T/run.err")"
check "run refuses without a session, by name" 1 \
      "$(grep -c 'no Wayland session after' "$T/run.err")"
check "...after waiting for one rather than dying at once" 1 \
      "$(grep -c 'waiting up to' "$T/run.err")"

# ── 8. saved connections ──────────────────────────────────
#
# The other half of this package: reaching somebody ELSE's desktop. What is
# checked here is what a connection manager can silently get wrong.

echo "=== the other end ==="

HOSTS_F="$XDG_CONFIG_HOME/syn-remote/hosts"
SECR_F="$XDG_CONFIG_HOME/syn-remote/secrets"

"$SR" add couch 192.168.1.40:5901 velle >/dev/null 2>&1
"$SR" add attic attic.local        >/dev/null 2>&1

check "add records host and port"      "192.168.1.40" "$("$SR" hosts --tsv | awk -F'\t' '$1=="couch"{print $2}')"
check "...and the port it was given"   "5901"         "$("$SR" hosts --tsv | awk -F'\t' '$1=="couch"{print $3}')"
check "...and the user"                "velle"        "$("$SR" hosts --tsv | awk -F'\t' '$1=="couch"{print $4}')"
check "a host with no port gets 5900"  "5900"         "$("$SR" hosts --tsv | awk -F'\t' '$1=="attic"{print $3}')"

# The header row is why an empty list can be told from a broken command.
#
# ⛔ PINNED IN FULL, AND EVERY NEW COLUMN IS ON THE END. The window and the TUI
# index these columns by position, so a column inserted anywhere but the end
# shifts every one after it — a saved password read as a port number, in a build
# where nothing failed. `mac` went on the end when it arrived and `kind` went
# after it when streaming did.
check "the record names its columns" "name	host	port	user	secret	pinned	mac	kind" \
      "$("$SR" hosts --tsv | head -1)"

# ⛔ A NAME IS A KEY IN THREE FILES. A tab would split a record and a newline
# would forge one, so the name is restricted rather than escaped.
"$SR" add "two words" host >/dev/null 2>&1
check "a name with a space is refused" "" "$("$SR" hosts --tsv | awk -F'\t' '$1 ~ / /{print $1}')"
"$SR" add "$(printf 'tab\there')" host >/dev/null 2>&1
check "a name with a tab is refused"   2 "$("$SR" hosts --tsv | tail -n +2 | wc -l)"
"$SR" add nope host:99999 >/dev/null 2>&1
check "a port over 65535 is refused"   2 "$("$SR" hosts --tsv | tail -n +2 | wc -l)"

check "the connection list is 0600" "600" "$(stat -c '%a' "$HOSTS_F" 2>/dev/null)"

# ── 9. ⛔ the secret-tool trap ─────────────────────────────
#
# THE ONE THAT MATTERS. With no keyring daemon running, secret-tool prints
# "The name is not activatable" to stderr and EXITS 0 — measured on this
# desktop, which has secret-tool installed and no daemon started. Anything that
# branches on its exit status therefore reports a password saved when there is
# no password anywhere, which for a credential store is the worst failure
# available. The write has to be read back and compared.

cat > "$stub/secret-tool" <<'EOF'
#!/bin/sh
# The measured failure, exactly: a complaint on stderr, nothing on stdout, 0.
echo "secret-tool: The name is not activatable" >&2
exit 0
EOF
chmod +x "$stub/secret-tool"

printf 'hunter2\n' | "$SR" saved couch set >/dev/null 2>&1
check "a keyring that answers nothing is NOT reported as the store" "file" \
      "$("$SR" saved couch)"
check "...and the password is actually retrievable afterwards" "hunter2" \
      "$( SYN_REMOTE_SOURCE_ONLY=1; . "$SR"; secret_get couch )"
check "the file holding it is 0600" "600" "$(stat -c '%a' "$SECR_F" 2>/dev/null)"
check "...and does not hold the password in the clear" "0" \
      "$(grep -c hunter2 "$SECR_F" 2>/dev/null)"

# A password carrying a tab would split the record it is stored in. base64 is
# what makes that survive — the reason it is there, and not a security claim.
odd=$(printf 'a\tb c')
( SYN_REMOTE_SOURCE_ONLY=1; . "$SR"; secret_file_put couch "$odd" )
check "a password containing a tab round-trips" "$odd" \
      "$( SYN_REMOTE_SOURCE_ONLY=1; . "$SR"; secret_get couch )"

# ── 10. a keyring that DOES work ──────────────────────────
#
# And when one answers, it wins — and the copy on disk is removed rather than
# left as a second, stale answer to the same question, which is the one that
# would be found first if the keyring were ever locked.
cat > "$stub/secret-tool" <<'EOF'
#!/bin/sh
# A keyring that actually stores, backed by files the suite can see.
#
# ⛔ KEYED BY THE `host` ATTRIBUTE, exactly as the real secret-tool is. The
# first version of this stub kept ONE file and ignored the attributes, so every
# lookup answered with the last password stored — which made a connection with
# no password of its own appear to have one, and would have let a genuine
# cross-contamination bug through green. A stub looser than the thing it stands
# in for tests nothing.
op=$1; shift
name=
while [ $# -gt 0 ]; do
  case "$1" in
    host) name=$2; shift ;;
  esac
  shift
done
f="$SR_TEST_KEYRING.$name"
case "$op" in
  store)  cat > "$f" ;;
  lookup) [ -s "$f" ] && cat "$f" ;;
  clear)  rm -f "$f" ;;
esac
exit 0
EOF
chmod +x "$stub/secret-tool"
export SR_TEST_KEYRING="$T/keyring"

printf 'sekrit\n' | "$SR" saved couch set >/dev/null 2>&1
check "a working keyring is used, and named"   "keyring" "$("$SR" saved couch)"
check "...and the copy on disk is taken away"  "0" \
      "$(grep -c '^couch	' "$SECR_F" 2>/dev/null)"
check "...and the password reads back"         "sekrit" \
      "$( SYN_REMOTE_SOURCE_ONLY=1; . "$SR"; secret_get couch )"

# ── 11. forgetting takes the password with it ─────────────
#
# A forgotten connection whose secret stays behind leaves a credential nothing
# can reach — and one that would come back attached to a host it was never
# meant for, if the same name were ever added again.
"$SR" forget couch >/dev/null 2>&1
check "forget drops the connection" "" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="couch"{print $1}')"
check "...and its password with it" "" "$(cat "$SR_TEST_KEYRING.couch" 2>/dev/null)"

# ── 12. ⛔ the password never reaches argv ─────────────────
#
# An argument is world-visible in `ps` for as long as the viewer runs, and the
# environment is readable through /proc/PID/environ for the same window. The
# password goes down a pipe, which is read once and gone.
"$SR" add probe 10.0.0.9 someone >/dev/null 2>&1
printf 'topsecret\n' | "$SR" saved probe set >/dev/null 2>&1

# ⚠ A PIN IS NOW A PRECONDITION OF CONNECTING, so these have to provide one.
# A connection with no trusted certificate is refused before the viewer is ever
# reached — which is the whole point of section 12b — so without this the argv
# checks below would be testing the refusal, not the launch.
mkdir -p "$XDG_CONFIG_HOME/syn-remote/certs"
: > "$XDG_CONFIG_HOME/syn-remote/certs/probe.pem"
printf 'x\n' > "$XDG_CONFIG_HOME/syn-remote/certs/probe.pem"

cat > "$T/fakeviewer" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" > "$SR_TEST_ARGV"
cat > "$SR_TEST_STDIN"
EOF
chmod +x "$T/fakeviewer"
export SR_TEST_ARGV="$T/argv.txt" SR_TEST_STDIN="$T/stdin.txt"
(
    SYN_REMOTE_SOURCE_ONLY=1; . "$SR"
    VIEWER="$T/fakeviewer"
    cmd_connect probe
) >/dev/null 2>&1

check "the password arrives on the viewer's stdin" "topsecret" \
      "$(cat "$SR_TEST_STDIN" 2>/dev/null)"
check "...and NOT anywhere in its arguments" "0" \
      "$(grep -c topsecret "$SR_TEST_ARGV" 2>/dev/null)"
grep -q -- "--host 10.0.0.9" "$SR_TEST_ARGV" &&
    ok "the viewer is told which host" || bad "the viewer was not given --host"
grep -q -- "--user someone" "$SR_TEST_ARGV" &&
    ok "...and which user" || bad "the viewer was not given --user"

# An entry with NO saved password must still open — an empty pipe means
# "nothing stored", and the viewer draws its own prompt.
"$SR" add bare 10.0.0.10 >/dev/null 2>&1
printf 'x\n' > "$XDG_CONFIG_HOME/syn-remote/certs/bare.pem"
( SYN_REMOTE_SOURCE_ONLY=1; . "$SR"; VIEWER="$T/fakeviewer"; cmd_connect bare ) >/dev/null 2>&1
check "a connection with no password still launches the viewer" "" \
      "$(cat "$SR_TEST_STDIN" 2>/dev/null)"
grep -q -- "--host 10.0.0.10" "$SR_TEST_ARGV" &&
    ok "...with the host it was given" || bad "the viewer was not launched for it"

# ── 12b. ⛔ the TLS handshake, which is what actually broke ─
#
# Nothing could connect at all, and every layer looked healthy: the port was
# open, the firewall passed it, wayvnc answered RFB 003.008. Three faults, all
# in the handshake, all producing the SAME symptom and no client-side error —
# "Client handshake timed out" in the SERVER's journal, which reads like a
# network problem. Each one is pinned here.

view="$here/../syn-remote-view.c"

echo "=== the TLS handshake ==="

# ⛔ 1. THE CERTIFICATE HAS TO NAME THE ADDRESS A CLIENT DIALS. gtk-vnc calls
# gnutls_x509_crt_check_hostname, so a certificate with no subjectAltName can
# never validate against an IP. Measured against the old one: 127.0.0.1 and the
# LAN address both failed "IP address mismatch"; only the literal "synapseos"
# passed, and nothing resolves that.
grep -q 'addext "subjectAltName=' "$SR" &&
    ok "the certificate carries subjectAltNames" ||
    bad "the certificate is generated with no SAN — no client can validate it"
grep -q 'IP:127.0.0.1' "$SR" &&
    ok "...including the loopback address" ||
    bad "the SAN list omits 127.0.0.1"
grep -q "ip -4 -o addr show scope global" "$SR" &&
    ok "...and every address this machine actually has" ||
    bad "the SAN list does not include this machine's real addresses"

# ⛔ 2. `hostname` IS NOT INSTALLED ON SynapseOS. `$(hostname || echo ...)`
# therefore ALWAYS took the fallback, so every certificate ever issued named
# the wrong host. uname is coreutils and always answers.
! grep -q 'CN=$(hostname' "$SR" &&
    ok "the CN does not come from the absent \`hostname\` binary" ||
    bad "the CN still uses \`hostname\`, which is not installed here"
grep -q 'CN=$(uname -n' "$SR" &&
    ok "...it comes from uname -n" || bad "the CN does not come from uname -n"

# ⚠ 3. A MOVED ADDRESS INVALIDATES A CERTIFICATE THAT WAS CORRECT. Same
# symptom, and a DHCP lease is enough to cause it.
# ── the names the certificate vouches for ─────────────────
#
# ⛔ EVERY GENERATED SAN IS AN ADDRESS THE MACHINE HOLDS, which is exactly the
# set that is wrong when it is reached through anything else. A port forward
# presents a public IP the box has never seen and a DDNS name resolves to one;
# a viewer validates against what it DIALLED, so neither can ever match. These
# drive the escape hatch against a real certificate.
NT="$T/names"; mkdir -p "$NT"
names() { XDG_CONFIG_HOME="$NT" "$SR" "$@" 2>&1; }
ncert="$NT/syn-remote/cert.pem"
sanline() { openssl x509 -in "$ncert" -noout -ext subjectAltName 2>/dev/null | tail -1; }

names names add myhouse.duckdns.org >/dev/null
names names add 203.0.113.7 >/dev/null
case "$(sanline)" in
    *"DNS:myhouse.duckdns.org"*) ok "an added name reaches the certificate" ;;
    *) bad "the added name is not in the certificate" ;;
esac
# ⛔ CLASSIFIED, NOT GUESSED. An address written as a DNS name never matches:
# gnutls checks IP SANs for an IP and DNS SANs for a name, and the two are
# separate fields.
case "$(sanline)" in
    *"IP Address:203.0.113.7"*) ok "...and an address goes in as an IP, not a name" ;;
    *) bad "the added address was not classified as an IP" ;;
esac
# ⛔ THE ANCHORED LOOKUP. openssl prints the SANs on ONE comma-separated line,
# so an unanchored grep for "DNS:synapse" is satisfied by "DNS:synapse.local".
# Get that wrong and every run decides a present name is missing and re-issues
# the certificate — which silently breaks every client that pinned the last one.
before=$(openssl x509 -in "$ncert" -noout -fingerprint -sha256 2>/dev/null)
names names add 203.0.113.7 >/dev/null
check "adding a name twice does not re-issue the certificate" "$before" \
      "$(openssl x509 -in "$ncert" -noout -fingerprint -sha256 2>/dev/null)"
# And the local addresses survive the extras being added.
case "$(sanline)" in
    *"IP Address:127.0.0.1"*) ok "...and the generated addresses are still there" ;;
    *) bad "adding a name dropped the machine's own addresses" ;;
esac
# ⛔ REMOVING MUST FORCE A RE-ISSUE. The re-issue check asks whether every
# WANTED name is present; a name that is no longer wanted is still present, so
# nothing would notice and the certificate would go on vouching for it.
names names remove 203.0.113.7 >/dev/null
case "$(sanline)" in
    *"203.0.113.7"*) bad "a removed address is still in the certificate" ;;
    *) ok "removing a name re-issues without it" ;;
esac
# ⛔ THE VALUE REACHES openssl INSIDE -addext, so a comma forges a second SAN.
names names add 'evil,DNS:bank.example.com' >/dev/null 2>&1
case "$(sanline)" in
    *bank.example.com*) bad "a comma in a name forged a second SAN" ;;
    *) ok "a name that could forge a SAN is refused" ;;
esac

# ⚠ 3. A MOVED ADDRESS INVALIDATES A CERTIFICATE THAT WAS CORRECT. Same
# symptom, and a DHCP lease is enough to cause it.
grep -q "This machine's address changed" "$SR" &&
    ok "a certificate is re-issued when the address moves" ||
    bad "nothing re-issues the certificate when this machine's address changes"

# ⛔ 4. THE VIEWER'S RETURN CHECK. vnc_display_set_credential returns non-zero
# on FAILURE despite being declared gboolean — gtk-vnc's own gvncviewer writes
# `if (vnc_display_set_credential(...)) { failed }`. Inverted, every success
# became an abort, and because CLIENTNAME is asked for first the viewer bailed
# out before the certificate was ever sent.
! grep -q 'if (!vnc_display_set_credential' "$view" &&
    ok "the viewer does not treat a set_credential success as failure" ||
    bad "the viewer inverts vnc_display_set_credential — non-zero means FAILURE"

# ⛔ 5. AND IT MUST ANSWER CA_CERT_DATA, which is the only way a self-signed
# server can be validated at all.
grep -q 'VNC_DISPLAY_CREDENTIAL_CA_CERT_DATA' "$view" &&
    ok "the viewer answers the CA certificate credential" ||
    bad "the viewer never answers CA_CERT_DATA — the handshake stalls"
grep -q '"cacert"' "$view" &&
    ok "...from a pinned file given on the command line" ||
    bad "the viewer has no way to be given a pinned certificate"

# ── 12c. trust on first use ───────────────────────────────
"$SR" add tls 10.0.0.44 >/dev/null 2>&1
check "a new connection starts unpinned" "no" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="tls"{print $6}')"
# ⛔ NEVER ACCEPT A CERTIFICATE NOBODY HAS SEEN. Without a terminal there is no
# one to compare the fingerprint against, and a pin taken on trust is a record
# of whoever answered the port rather than of the machine somebody meant.
# ⛔ NEVER ACCEPT A CERTIFICATE NOBODY HAS SEEN. Driven through the source seam
# so the REAL fetcher runs — pointing GETCERT at the installed path would test
# whether this machine happens to have syn-remote installed.
out=$(
    SYN_REMOTE_SOURCE_ONLY=1; . "$SR"
    GETCERT="$here/../syn-remote-getcert.py"
    cmd_trust tls 2>&1 </dev/null
)
case "$out" in
    *"not a terminal"*|*"could not fetch"*|*"sent no certificate"*)
        ok "trust refuses to pin without a human, or says it could not reach the host" ;;
    *)  bad "trust produced something unexpected: $out" ;;
esac
# And connect must SAY so rather than hand the viewer a doomed connection.
#
# ⛔ WITH A VIEWER IN PLACE, which is why this calls the function rather than
# the script. `connect` checks that the viewer exists before it asks about the
# certificate, so on a machine where the package is not INSTALLED — CI, every
# time — the refusal under test was replaced by "the viewer is missing" and
# this case failed for a reason that has nothing to do with pinning. The
# override is the same one section 6 uses for the idle inhibitor: a shell
# variable in a subshell, not an environment seam the shipped script would
# have to trust.
touch "$stub/fakeviewer"; chmod +x "$stub/fakeviewer"
out=$(VIEWER="$stub/fakeviewer" cmd_connect tls 2>&1 </dev/null)
case "$out" in
    *"no trusted certificate"*) ok "connect refuses an unpinned server, by name" ;;
    *) bad "connect did not refuse an unpinned server: $out" ;;
esac
grep -q -- '--cacert "$pin"' "$SR" &&
    ok "connect hands the viewer the pinned certificate" ||
    bad "connect does not pass --cacert"

# ⚠ A QUESTION MUST NOT MINT A KEY. `fingerprint` reads this machine's own
# certificate out loud; on a box that only ever connects OUT, generating a
# 2048-bit key and a ten-year certificate as a side effect of asking is wrong.
# ⚠ IN A FRESH CONFIG DIR. Earlier cases in this suite have already made a
# certificate here, and asking whether one EXISTS is meaningless in a directory
# that already has one.
fresh="$T/fresh"; mkdir -p "$fresh"
out=$(XDG_CONFIG_HOME="$fresh" "$SR" fingerprint 2>&1 </dev/null)
case "$out" in
    *"no certificate yet"*) ok "fingerprint does not create a certificate just to answer" ;;
    *) bad "fingerprint said: $out" ;;
esac
[ -e "$fresh/syn-remote/cert.pem" ] &&
    bad "fingerprint created a certificate as a side effect" ||
    ok "...and left none behind"
# ...and it does read a real one out when there is one.
[ -n "$("$SR" fingerprint 2>/dev/null)" ] &&
    ok "...but does read out the certificate this machine has" ||
    bad "fingerprint printed nothing for a machine that has a certificate"

# Forgetting takes the pin with it, like the password.
"$SR" forget tls >/dev/null 2>&1
[ -e "$XDG_CONFIG_HOME/syn-remote/certs/tls.pem" ] &&
    bad "forget left the pinned certificate behind" ||
    ok "forget drops the pinned certificate too"

# ── 13. the window and the launcher ───────────────────────
gui="$here/../syn-remote-gui.sh"
qml="$here/../shell.qml"
desktop="$here/../syn-remote.desktop"

# ⚠ ALL THREE MUST AGREE. synui's dock looks a pinned app up as
# "<app_id>.desktop" and never consults StartupWMClass — so an app_id that does
# not equal this file's basename is a pin that draws correctly and does nothing.
check "the launcher sets QS_APP_ID" 1 \
      "$(grep -c 'QS_APP_ID="${QS_APP_ID:-syn-remote}"' "$gui")"
check "...matching the .desktop basename" "syn-remote" \
      "$(basename "$desktop" .desktop)"
check "...and StartupWMClass" "syn-remote" \
      "$(sed -n 's/^StartupWMClass=//p' "$desktop")"
grep -q '^Exec=syn-remote-gui$' "$desktop" &&
    ok "the entry launches the wrapper, not qs directly" ||
    bad "the .desktop Exec is not syn-remote-gui"

# ⛔ A VIEW THAT SCROLLS SHOWS THAT IT SCROLLS. Also gated by
# tools/preflight.sh, and checked here so the suite fails where the file is.
grep -q 'ScrollBar.vertical: SynScrollBar' "$qml" &&
    ok "the connection list has a scrollbar" ||
    bad "the list in shell.qml scrolls with no scrollbar"

# The window must not own the credential decision — it shells out for every one
# of them, so there is exactly one answer to "where is my password".
check "the window reads the list through the CLI" 1 \
      "$(grep -c '"syn-remote", "hosts", "--tsv"' "$qml")"
grep -q 'TextField' "$qml" && ! grep -q 'echoMode: TextInput.Password' "$qml" &&
    ok "no password field in the window — it cannot reach the store safely" ||
    bad "shell.qml grew a password field; the password would cross argv"

# ⛔ CONNECT CANNOT BE A SILENT NO-OP. `syn-remote connect` asks about an
# unchecked certificate, and asking needs a tty; run straight from the window
# it printed its refusal on stderr and exited, and the window read neither. The
# button did nothing, and the only trace anywhere was "Client handshake timed
# out" in the SERVER's journal — a symptom that reads like a firewall.
grep -q 'function connectHost' "$qml" &&
    ok "the window has a connect path that knows about pinning" ||
    bad "shell.qml connects without checking whether the host is pinned"
grep -q '"syntty", "--hold", "-e", "syn-remote", "connect"' "$qml" &&
    ok "...and an unpinned host is connected through a terminal, so it can ask" ||
    bad "an unpinned Connect never reaches a tty; the button would do nothing"
# The general form of the same bug: any command that refuses must be readable.
awk '/id: actProc/,/^    }/' "$qml" | grep -q 'stderr: StdioCollector' &&
    ok "every button's failure is collected, not discarded" ||
    bad "actProc throws stderr away; a refused command looks like a dead button"

# ── 13b. the certificate fetcher's TLS ────────────────────
#
# ⛔ NOT VERIFYING IS THE POINT; NEGOTIATING ANYTHING IS NOT. This fetch exists
# to obtain the certificate that verification would need, so it cannot verify —
# and that makes the version it negotiates the only protection left. Python's
# default minimum has moved between releases, so it is stated in the file
# rather than inherited from whichever interpreter the machine has.
getcert="$here/../syn-remote-getcert.py"
grep -q 'minimum_version = ssl.TLSVersion.TLSv1_2' "$getcert" &&
    ok "the certificate fetcher will not go below TLS 1.2" ||
    bad "syn-remote-getcert does not state a minimum TLS version"

# ── 14. the viewer's own reasons ──────────────────────────
grep -q 'VNC_DISPLAY_CREDENTIAL_PASSWORD' "$view" &&
    ok "the viewer answers the password credential" ||
    bad "the viewer never answers VNC_DISPLAY_CREDENTIAL_PASSWORD"
# ⚠ A CREDENTIAL LEFT UNSET STALLS THE HANDSHAKE — the server waits for an
# answer that never comes and the window sits on "Connecting" with nothing
# visibly wrong.
grep -q 'VNC_DISPLAY_CREDENTIAL_CLIENTNAME' "$view" &&
    ok "...and the clientname one, which would otherwise stall it" ||
    bad "the viewer ignores CLIENTNAME, which stalls some servers"
# A wrong stored password must not become an infinite ask-answer-refuse loop.
grep -q 'creds_refused' "$view" &&
    ok "a refused password is not offered a second time" ||
    bad "the viewer would re-send a password the server already refused"

# ── 15. waking a machine that is asleep ───────────────────
#
# ⛔ NOT ONE PACKET LEAVES THIS MACHINE. A magic packet is a BROADCAST, so a
# suite that sent a real one would wake whatever is listening on the network of
# whoever is running the tests — including a build machine in somebody else's
# office. Everything below drives the wrapper's own logic against stand-ins,
# and the packet itself is asserted byte for byte against a fake socket.
#
# ⛔ AND NOT ONE LIVE SETTING IS TOUCHED. `wakeable on` writes two places — the
# card's flag and the NetworkManager profile — and both are seamed here. The
# last case in this section asserts the real `nmcli` was never called at all,
# because a suite that quietly reconfigured the developer's network while
# printing "ok" is the worst outcome available.

wolstate="$T/wol.state"; echo yes > "$wolstate"
cat > "$stub/wolhelper" <<'EOF'
#!/bin/sh
case "$1" in
  get) ;;
  set) [ "${WOL_SUPPORTED:-yes}" = no ] && [ "$3" = on ] && exit 2
       printf '%s' "$3" | sed 's/^on$/yes/;s/^off$/no/' > "$WOL_STATE" ;;
  *)   exit 1 ;;
esac
printf 'field\tvalue\ninterface\t%s\nsupported\t%s\nmagic\t%s\n' \
       "$2" "${WOL_SUPPORTED:-yes}" "$(cat "$WOL_STATE")"
EOF
chmod +x "$stub/wolhelper"

cat > "$stub/nmclistub" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$NM_LOG"
case "$*" in
  *"NAME,DEVICE connection show --active"*) echo "Wired connection 1:eth0" ;;
  *"802-3-ethernet.wake-on-lan connection show"*)
      echo "802-3-ethernet.wake-on-lan:$(cat "$NM_SETTING")" ;;
  *"connection modify"*)
      printf '%s' "$*" | sed -n 's/.*wake-on-lan \([a-z]*\).*/\1/p' > "$NM_SETTING" ;;
esac
exit 0
EOF
chmod +x "$stub/nmclistub"

# A fixture of network interfaces, because the real /sys/class/net on the
# machine running this is whatever that machine happens to have — and the thing
# under test is precisely which one gets picked out of a mixed bag.
net="$T/net"; mkdir -p "$net"
mkdir -p "$net/lo"                                        # no device link at all
mkdir -p "$net/docker0"; echo 1 > "$net/docker0/carrier"  # a bridge: DEVTYPE, no device
printf 'DEVTYPE=bridge\n' > "$net/docker0/uevent"
mkdir -p "$net/wlan0/device" "$net/wlan0/phy80211"        # wireless: WoWLAN is not this
echo 1 > "$net/wlan0/carrier"
mkdir -p "$net/eth1/device"; echo 0 > "$net/eth1/carrier" # wired, but no cable
mkdir -p "$net/eth0/device"; echo 1 > "$net/eth0/carrier" # the answer
printf 'INTERFACE=eth0\n' > "$net/eth0/uevent"
echo "aa:bb:cc:dd:ee:ff" > "$net/eth0/address"

export NM_LOG="$T/nmcli.log" NM_SETTING="$T/nm.setting" WOL_STATE="$wolstate"
echo default > "$NM_SETTING"
wk() { SYN_REMOTE_NET_DIR="$net" SYN_REMOTE_WOL_HELPER="$stub/wolhelper" \
       SYN_REMOTE_NMCLI="$stub/nmclistub" "$SR" wakeable "$@"; }

check "the wired interface with a link is the one picked" "eth0" \
      "$(wk --rec | awk -F'\t' '$1=="interface"{print $2}')"
# Each of these was a real candidate for being picked by accident.
check "...and its address is read from it" "aa:bb:cc:dd:ee:ff" \
      "$(wk --rec | awk -F'\t' '$1=="mac"{print $2}')"

# ⛔ THE STATE IS ASKED OF THE CARD, NOT OF THE SETTING. These two disagree in
# exactly the case that matters — armed now, forgotten at the next boot — and a
# switch that reports its own setting back to itself is how a feature says "on"
# for four releases with nothing behind it.
echo no > "$wolstate"; echo magic > "$NM_SETTING"
check "a disarmed card reads as disarmed even when the profile says magic" "no" \
      "$(wk --rec | awk -F'\t' '$1=="armed"{print $2}')"
check "...and the profile is reported separately, not instead" "magic" \
      "$(wk --rec | awk -F'\t' '$1=="remembered"{print $2}')"

# ── on and off write BOTH places ──────────────────────────
echo no > "$wolstate"; echo none > "$NM_SETTING"
wk on >/dev/null 2>&1
check "wakeable on arms the card now" "yes" "$(cat "$wolstate")"
check "...and tells NetworkManager to do it again at every activation" "magic" \
      "$(cat "$NM_SETTING")"
wk off >/dev/null 2>&1
check "wakeable off disarms the card"  "no"   "$(cat "$wolstate")"
check "...and stops NetworkManager re-arming it"  "none" "$(cat "$NM_SETTING")"

# ⛔ THE CARD FIRST, THE PROFILE ONLY IF IT TOOK. A card that cannot do magic
# packets must not leave a NetworkManager profile behind claiming it can — that
# profile outlives the machine's memory of the failure.
echo none > "$NM_SETTING"
out=$(WOL_SUPPORTED=no wk on 2>&1)
grep -q 'cannot be woken' <<<"$out" &&
    ok "a card that cannot do it says so" ||
    bad "wakeable on was silent about a card with no magic-packet support"
check "...and wrote nothing to NetworkManager" "none" "$(cat "$NM_SETTING")"

# ⛔ "COULD NOT ASK" IS NOT "NO". With the helper missing — a half-installed
# package, or a kernel that refused — an answer of "this card cannot be woken"
# would be a hardware verdict reached from a missing file.
out=$(SYN_REMOTE_NET_DIR="$net" SYN_REMOTE_WOL_HELPER="$T/not-installed" \
      SYN_REMOTE_NMCLI="$stub/nmclistub" "$SR" wakeable 2>&1)
grep -q 'not known' <<<"$out" &&
    ok "a card that could not be asked is reported as unknown" ||
    bad "wakeable turned a missing helper into a verdict about the card: $out"
grep -q 'could not be run' <<<"$out" &&
    ok "...and says which helper it could not run" ||
    bad "nothing said why the card could not be asked"
check "...and the record says unknown too" "unknown" \
      "$(SYN_REMOTE_NET_DIR="$net" SYN_REMOTE_WOL_HELPER="$T/not-installed" \
         SYN_REMOTE_NMCLI="$stub/nmclistub" "$SR" wakeable --rec |
         awk -F'\t' '$1=="armed"{print $2}')"

# ── the packet ────────────────────────────────────────────
#
# ⚠ THE REAL FUNCTION, EXTRACTED FROM THE SCRIPT. The python is lifted out of
# syn-remote.sh verbatim and run against a fake socket module, so this cannot
# drift from what actually ships — a copy of the packet-building code here
# would pass forever after the original was changed.
fake="$T/fakesock"; mkdir -p "$fake"
cat > "$fake/socket.py" <<'EOF'
import json, os
AF_INET = 2; SOCK_DGRAM = 2; SOL_SOCKET = 1; SO_BROADCAST = 6
class socket:
    def __init__(self, *a): self.opts = []
    def setsockopt(self, lvl, opt, val): self.opts.append((lvl, opt, val))
    def sendto(self, data, addr):
        with open(os.environ["SENT"], "a") as f:
            f.write(json.dumps({"len": len(data), "hex": data.hex(),
                                "to": addr[0], "port": addr[1],
                                "bcast": (SOL_SOCKET, SO_BROADCAST, 1) in self.opts}) + "\n")
EOF
awk '/^magic_packet\(\)/,/^}/' "$SR" | awk '/<<.PY.$/{p=1;next} /^PY$/{p=0} p' > "$T/packet.py"
[ -s "$T/packet.py" ] && ok "the packet builder was found in the script" \
                      || bad "could not extract magic_packet's python from syn-remote.sh"
export SENT="$T/sent.jsonl"; : > "$SENT"
PYTHONPATH="$fake" python3 "$T/packet.py" "aa:bb:cc:dd:ee:ff" "192.0.2.9" 2>/dev/null
# 6 bytes of 0xFF and the address sixteen times over: 6 + 96 = 102.
check "the packet is a magic packet" "102" \
      "$(awk -F'"len": ' 'NR==1{print $2+0}' "$SENT")"
check "...six 0xFF and the address sixteen times" \
      "ffffffffffff$(for i in $(seq 16); do printf 'aabbccddeeff'; done)" \
      "$(python3 -c 'import json,sys;print(json.loads(open(sys.argv[1]).readline())["hex"])' "$SENT")"
# ⛔ WITHOUT SO_BROADCAST THE KERNEL REFUSES THE SEND, and it refuses it
# silently enough that the wrapper would report a packet it never put on
# the wire.
check "...sent with SO_BROADCAST set" "true" \
      "$(python3 -c 'import json,sys;print(str(json.loads(open(sys.argv[1]).readline())["bcast"]).lower())' "$SENT")"
check "...to the broadcast address and to the host itself" "255.255.255.255 192.0.2.9" \
      "$(python3 -c '
import json,sys
seen=[]
for l in open(sys.argv[1]):
    d=json.loads(l)
    if d["to"] not in seen: seen.append(d["to"])
print(" ".join(seen))' "$SENT")"

# ── what is saved, and what is refused ────────────────────
"$SR" add wakeme 192.0.2.50 --mac AA-BB-CC-DD-EE-01 >/dev/null 2>&1
check "a hardware address is saved with the connection" "AA-BB-CC-DD-EE-01" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="wakeme"{print $7}')"
# ⛔ AND THE EMPTY COLUMN BEFORE IT IS STILL A COLUMN. `wakeme` was saved with
# no user name, and tab is an IFS *whitespace* character — so a run of two tabs
# read as one, the empty user field vanished, and every column after it moved
# one to the left: the hardware address arrived in the user's place. It is read
# on a non-whitespace separator for that reason, and this is the case that
# says so. The same collapse was already giving the TUI the wrong password
# state for any host saved without a user name.
check "...and the empty user column before it is still empty" "" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="wakeme"{print $4}')"
check "...with the columns still in their places" "none" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="wakeme"{print $5}')"
out=$("$SR" add nope 192.0.2.51 --mac "not-a-mac" 2>&1)
grep -q 'six pairs of hex' <<<"$out" && ok "...and nonsense in that column is refused" \
                                     || bad "an invalid hardware address was accepted"
"$SR" hosts --tsv | grep -q '^nope	' && bad "the refused connection was saved anyway" \
                                      || ok "...with nothing saved for it"

# ⚠ A hosts file written by an older syn-remote has four columns. It must read
# back as "no address saved", not as a short record the window drops.
printf 'old\t192.0.2.60\t5900\tvelle\n' >> "$XDG_CONFIG_HOME/syn-remote/hosts"
check "a connection saved before there was a mac column still reads" "192.0.2.60" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="old"{print $2}')"
check "...with an empty address rather than a missing column" "7" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="old"{print NF-1}')"

# ⛔ NOTHING TO SEND TO IS AN ERROR WITH THE FIX IN IT, not a packet into the
# void addressed to nothing.
out=$(SYN_REMOTE_WAKE_WAIT=1 "$SR" wake old 2>&1)
grep -q 'no hardware address' <<<"$out" && ok "waking a machine with no address saved refuses" \
                                        || bad "wake was silent about having no address to send to"
grep -q -- '--mac' <<<"$out" && ok "...and says how to give it one" \
                             || bad "the refusal does not say how to fix it"

# ⛔ A MACHINE THAT IS ANSWERING IS NOT WOKEN. The packet is harmless but the
# broadcast is not free, and "it says it woke something that was never asleep"
# is a report nobody can act on.
python3 -c '
import socket, sys, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
open(sys.argv[1], "w").write(str(s.getsockname()[1]))
time.sleep(60)' "$T/port" &
listener=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s "$T/port" ] && break; sleep 0.2; done
lport=$(cat "$T/port" 2>/dev/null)
if [ -n "$lport" ]; then
    "$SR" add awake "127.0.0.1:$lport" --mac aa:bb:cc:dd:ee:02 >/dev/null 2>&1
    : > "$SENT"
    out=$(SENT="$SENT" PYTHONPATH="$fake" "$SR" wake awake 2>&1)
    grep -q 'already awake' <<<"$out" && ok "a machine that is answering is not sent a packet" \
                                      || bad "wake fired at a machine that was already awake"
else
    bad "could not start a local listener for the already-awake case"
fi
kill "$listener" 2>/dev/null

# ── 16. connect wakes, and then waits for a DESKTOP ───────
#
# ⛔ TWO BUGS, ONE SYMPTOM ("it wants to do one or the other"):
#
#   - connect's wake was gated on the saved record already having a hardware
#     address, while `wake` LEARNED one first. So a connection saved without a
#     MAC could be woken, or opened, but never both — you had to run `wake`,
#     wait, and then `connect`.
#   - and connect handed the viewer over as soon as the PORT answered. A
#     machine coming out of suspend accepts on 5900 before the compositor has
#     its outputs back, so the viewer drew a grey rectangle.
#
# Driven against stubs: a real one needs a sleeping machine at the other end.
CLOG="$T/connect.log"; : > "$CLOG"
cat > "$stub/viewer" <<EOF
#!/bin/sh
printf 'viewer %s\n' "\$*" >> "$CLOG"
EOF
chmod +x "$stub/viewer"

# The record deliberately has NO mac column — that is the case that broke.
"$SR" add sleeper 10.0.0.9:5900 velle >/dev/null 2>&1
check "a connection can be saved with no hardware address" "" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="sleeper"{print $7}')"

(
    SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
    VIEWER="$stub/viewer"
    PINS="$T/pins"; mkdir -p "$PINS"; : > "$PINS/sleeper.pem"; printf 'pin\n' > "$PINS/sleeper.pem"
    # asleep: nothing answers until the packet has been sent
    port_open()    { return 1; }
    mac_of_host()  { printf 'aa:bb:cc:dd:ee:09'; }
    magic_packet() { printf 'magic %s\n' "$1" >> "$CLOG"; return 0; }
    wait_for_port(){ printf 'waited-for-port\n' >> "$CLOG"; return 0; }
    wait_for_rfb() { printf 'waited-for-desktop\n' >> "$CLOG"; return 0; }
    secret_get()   { printf 'hunter2'; }
    cmd_connect sleeper
) >/dev/null 2>&1
acts=$(tr '\n' ' ' < "$CLOG")

case "$acts" in *"magic aa:bb:cc:dd:ee:09"*) ok "connect learns the address and wakes a machine saved without one" ;;
                *) bad "connect did not wake a machine whose record had no MAC: [$acts]" ;; esac
case "$acts" in *waited-for-port*) ok "...waits for it to answer" ;;
                *) bad "connect did not wait for the port: [$acts]" ;; esac
# ⛔ THE ONE THAT WAS MISSING. Answering is not ready.
case "$acts" in *waited-for-desktop*) ok "...and then waits for a desktop before the viewer sees it" ;;
                *) bad "connect handed over on an open port alone — the grey screen: [$acts]" ;; esac
case "$acts" in *"viewer "*) ok "...and only then opens the viewer" ;;
                *) bad "the viewer was never launched: [$acts]" ;; esac
# ...and the learned address is REMEMBERED, so the next wake needs no lookup.
check "the address it learned is saved" "aa:bb:cc:dd:ee:09" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="sleeper"{print $7}')"

# ── 17. the readiness probe is BOUNDED ────────────────────
#
# ⛔ EVERY PROBE IS A REAL RFB SESSION ON THE MACHINE BEING REACHED. The first
# version of this wait polled once a second for 45s: forty-five sessions that
# end without authenticating, in the far machine's log, for one connect. So
# the count is the assertion, not the timing.
PROBE_LOG="$T/probes.log"; : > "$PROBE_LOG"
(
    SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
    rfb_ready() { printf 'probe\n' >> "$PROBE_LOG"; return 1; }
    wait_for_rfb 10.0.0.9 5900 4
    printf 'returned %s\n' "$?" >> "$PROBE_LOG"
) >/dev/null 2>&1
probes=$(grep -c '^probe$' "$PROBE_LOG" 2>/dev/null || :)
[ "$probes" -le 2 ] && ok "a desktop that never greets is probed at most twice (got $probes)" \
                    || bad "the readiness wait probed $probes times — a stream of sessions on the far machine"
[ "$probes" -ge 1 ] && ok "...and at least once" || bad "it never probed at all"
grep -q 'returned 1' "$PROBE_LOG" && ok "...and says it is not ready rather than hanging" \
                                  || bad "wait_for_rfb did not report failure"
# ⚠ A ZERO BUDGET IS THE ESCAPE HATCH, and it must probe NOTHING: it is what a
# person reaches for when this wait is in their way.
: > "$PROBE_LOG"
(
    SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
    rfb_ready() { printf 'probe\n' >> "$PROBE_LOG"; return 1; }
    wait_for_rfb 10.0.0.9 5900 0
) >/dev/null 2>&1
check "SYN_REMOTE_READY_WAIT=0 probes nothing at all" "0" \
      "$(grep -c '^probe$' "$PROBE_LOG" 2>/dev/null || :)"

# ── 18. the screen that is served ─────────────────────────
#
# ⛔ wayvnc MOVES CAPTURE ON ITS OWN when the served output disappears, and it
# never moves back. Measured on the reference desktop: DP-3 dropped its link,
# capture landed on a portrait HDMI panel, and the person watching reported a
# grey screen -- they were looking at an empty second monitor. So the choice has
# to be re-asserted, and the cases that matter are the ones where it must NOT
# act: an unknown name, an absent screen, and the event its own fix raises.
OLOG="$T/outputs.log"; : > "$OLOG"
export SR_CTL_LOG="$OLOG" SR_OUTPUTS="$T/outputs.json"
cat > "$stub/wayvncctl" <<'EOF'
#!/bin/sh
for a in "$@"; do
    case "$a" in
        output-list) cat "$SR_OUTPUTS"; exit 0 ;;
        output-set)  shift; printf 'set %s\n' "$*" >> "$SR_CTL_LOG"; exit 0 ;;
        wayvnc-exit) printf 'exit\n' >> "$SR_CTL_LOG"; exit 0 ;;
    esac
    [ "$a" = output-set ] || continue
done
case "$*" in *output-set*) printf 'set %s\n' "${*##* }" >> "$SR_CTL_LOG" ;; esac
exit 0
EOF
chmod +x "$stub/wayvncctl"
outputs() { printf '%s' "$1" > "$SR_OUTPUTS"; }
# The screen `run` started wayvnc on. wayvnc 0.10.1 can only be switched BACK to
# it, so every case below says which screen that was.
BOUND_F="$XDG_RUNTIME_DIR/syn-remote.bound"
bound() { mkdir -p "$XDG_RUNTIME_DIR"; printf '%s\n' "$1" > "$BOUND_F"; }
bound DP-3

BOTH='[{"name":"DP-3","captured":false},{"name":"HDMI-A-1","captured":true}]'
RIGHT='[{"name":"DP-3","captured":true},{"name":"HDMI-A-1","captured":false}]'
GONE='[{"name":"HDMI-A-1","captured":true}]'

outputs "$BOTH"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output DP-3; ensure_output ) >/dev/null 2>&1
grep -q 'set DP-3' "$OLOG" && ok "capture is put back on the screen that was asked for" \
                           || bad "capture was left on the wrong screen: [$(cat "$OLOG")]"

# ⛔ THE LOOP. Setting the output raises another capture-changed, and acting on
# that one too ping-pongs between two screens for ever.
outputs "$RIGHT"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
[ -s "$OLOG" ] && bad "it moved capture that was already correct — that is the loop" \
               || ok "...and does nothing when it is already there"

# ⚠ The head this serves is exactly the one that goes away on this hardware.
outputs "$GONE"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
[ -s "$OLOG" ] && bad "it tried to serve a screen that is not connected" \
               || ok "a screen that is not there is not chased"

# ...and when it comes back, it is taken again without anybody asking.
outputs "$BOTH"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
grep -q 'set DP-3' "$OLOG" && ok "...and is taken back the moment it returns" \
                           || bad "the screen returned and capture stayed put"

# ⛔ AND NEVER BY output-set TO A SCREEN wayvnc DID NOT START ON. wayvnc 0.10.1
# moves the capture and leaves its VNC display bound to the old source, so the
# viewer gets the old screen's size, its last frame, and then nothing — the grey
# screen of 2026-09-18, with capture reporting DP-3 throughout. Measured on a
# private instance before this was written; upstream 960c7124 fixes it, and no
# release has it. The way there is a fresh wayvnc, started on the screen.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
[ "$1" = outputs ] && printf '%s' '[{"name":"DP-3","primary":true},{"name":"HDMI-A-1","primary":false}]'
EOF
chmod +x "$stub/synctl"
bound HDMI-A-1; outputs "$BOTH"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
grep -q '^exit$' "$OLOG" && ok "a screen wayvnc did not start on is reached by restarting it" \
                         || bad "wayvnc was not restarted: [$(cat "$OLOG")]"
grep -q 'set DP-3' "$OLOG" && bad "...and it was switched there, which is the grey screen" \
                           || ok "...never by output-set, which wayvnc 0.10.1 cannot honour"
bound ""; outputs "$BOTH"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
grep -q '^exit$' "$OLOG" && ok "...including when it started on no screen of our choosing" \
                         || bad "an unrecorded start was switched, not restarted: [$(cat "$OLOG")]"
# ⚠ AND NOT FOR EVER. A restart that cannot land on the screen (nothing to
# confirm it with) would come back on the same wrong one every five seconds.
# ⚠ A synctl that cannot answer, NOT a missing one: removing the stand-in leaves
# the real /usr/bin/synctl on PATH, which asks the LIVE compositor and passes or
# fails depending on the machine running the suite.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
exit 1
EOF
chmod +x "$stub/synctl"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output DP-3 ) >/dev/null 2>&1
bound HDMI-A-1; outputs "$BOTH"; : > "$OLOG"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; ensure_output ) >/dev/null 2>&1
[ -s "$OLOG" ] && bad "it restarted wayvnc with no way to start it on the screen: [$(cat "$OLOG")]" \
               || ok "...and not when the restart could not land on it — no restart loop"
rm -f "$stub/synctl"
bound DP-3

# ── the setting itself ─────────────────────────────────────
outputs "$BOTH"
out=$(SYN_REMOTE_SOURCE_ONLY=1 sh -c '. "$0"; cmd_output NOPE' "$SR" 2>&1)
grep -q "no screen called" <<<"$out" && ok "a screen name this machine does not have is refused" \
                                     || bad "a bogus output name was accepted: [$out]"
check "...and the setting was not written" "DP-3" \
      "$(SYN_REMOTE_SOURCE_ONLY=1 sh -c '. "$0"; setting output auto' "$SR")"

# ⚠ auto means "follow the primary screen", which is synui's answer, not ours.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
[ "$1" = outputs ] && printf '%s' '[{"name":"HDMI-A-1","primary":false},{"name":"DP-2","primary":true}]'
EOF
chmod +x "$stub/synctl"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output auto ) >/dev/null 2>&1
check "auto follows the primary screen synui reports" "DP-2" \
      "$(SYN_REMOTE_SOURCE_ONLY=1 sh -c '. "$0"; preferred_output' "$SR" 2>/dev/null)"
rm -f "$stub/synctl"

# ⛔ AND THE SCREEN IT MOVES TO HAS TO BE AWAKE. A blanked output cannot be
# captured at all: wayvnc pauses, the viewer receives NO frames, and gtk-vnc
# draws a featureless grey rectangle -- which reads as a broken connection
# rather than a sleeping monitor, and is what made this bug so confusing to
# diagnose from the far end.
outputs "$BOTH"; : > "$OLOG"; : > "$T/actions.log"
(
    SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
    set_setting output DP-3
    ensure_output
) >/dev/null 2>&1
grep -q 'wlopm --on DP-3' "$T/actions.log" 2>/dev/null \
    && ok "the screen it serves is woken, not just selected" \
    || bad "capture moved to a screen that may be asleep: [$(cat "$T/actions.log" 2>/dev/null)]"

# ⛔ AND THE WIRING, NOT JUST THE FUNCTION. Everything above calls ensure_output
# by hand; none of it would notice if the watcher stopped listening for the
# event wayvnc raises when it moves capture — which is the whole bug.
cat > "$stub/wayvncctl" <<'EOF'
#!/bin/sh
for a in "$@"; do
    case "$a" in
        output-list) cat "$SR_OUTPUTS"; exit 0 ;;
        output-set)  shift; printf 'set %s\n' "$*" >> "$SR_CTL_LOG"; exit 0 ;;
        event-receive)
            printf '%s\n' '{"method":"capture-changed","params":{"output":"HDMI-A-1"}}'
            exit 0 ;;
    esac
done
exit 0
EOF
chmod +x "$stub/wayvncctl"
outputs "$BOTH"; : > "$OLOG"
(
    SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
    set_setting output DP-3
    STATE="$T/state18"; IDLE_INHIBIT="$stub/fake-inhibit"
    SYN_REMOTE_WATCH_RETRIES=1 SYN_REMOTE_WATCH_BACKOFF=0
    watch_clients
) >/dev/null 2>&1
grep -q 'set DP-3' "$OLOG" \
    && ok "the watcher acts on wayvnc's own capture-changed event" \
    || bad "capture moved and nothing put it back: [$(cat "$OLOG")]"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output auto ) >/dev/null 2>&1

# ⛔ AND THE LIVE MACHINE WAS NEVER TOUCHED. Every case above went through the
# seams; if any of them fell through to the real tools, this is where it shows.
[ -s "$NM_LOG" ] && ok "the nmcli stand-in was the one that was called" \
                 || bad "no call reached the nmcli stand-in — something used the real one"
grep -q 'connection modify' "$NM_LOG" && ok "...including the write" \
                                      || bad "wakeable on never wrote a profile at all"

# ── 19. the watcher outlives its own event stream ─────────
#
# ⛔ THE WATCHER DIED ONE SECOND AFTER EVERY LOGIN AND STAYED DEAD. `--reconnect`
# reconnects across wayvnc restarts but does not save the FIRST attempt: at
# session start the previous session's control socket is still on disk, so
# wayvncctl connects to a dead socket and exits. The pipeline ended, the loop
# saw EOF, watch_clients returned -- and for the rest of that session nothing
# woke a blanked output and nothing corrected a wrongly-captured one. The unit
# reported active the whole time; the only symptom was a grey screen, which is
# why this was "fixed" three times without being fixed.
# Measured on the reference desktop, one second apart in the journal:
#   syn-remote[…]: the wayvncctl event stream ended …
#   syn-remote[…]: Deleting stale control socket path "…/wayvncctl"
ALOG="$T/attempts.log"; : > "$ALOG"
export SR_ATTEMPTS="$ALOG"
cat > "$stub/wayvncctl" <<'EOF'
#!/bin/sh
case "$*" in
    *output-list*)   cat "$SR_OUTPUTS"; exit 0 ;;
    *output-set*)    printf 'set %s\n' "${*##* }" >> "$SR_CTL_LOG"; exit 0 ;;
    # the stale-socket failure: refuse the stream, exactly once per call
    *event-receive*) printf 'attempt\n' >> "$SR_ATTEMPTS"; exit 1 ;;
esac
exit 0
EOF
chmod +x "$stub/wayvncctl"

outputs "$BOTH"; : > "$OLOG"; : > "$ALOG"
# ⚠ BOUNDED BY A KNOB, not by killing it. The real loop never returns, and a
# test that kills one from outside races the backoff -- the first attempt at
# this test left a runaway doubling 1,2,4,8,16,32s behind and hung the suite.
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
  STATE="$T/state19"; IDLE_INHIBIT="$stub/fake-inhibit"
  SYN_REMOTE_WATCH_RETRIES=3 SYN_REMOTE_WATCH_BACKOFF=0
  set_setting output DP-3
  watch_clients ) >/dev/null 2>&1
attempts=$(wc -l < "$ALOG" 2>/dev/null || echo 0)
# ⚠ the COUNT, not the timing: one attempt is the bug, any retry is the fix.
[ "${attempts:-0}" -ge 2 ] \
    && ok "the watcher reopens the event stream after it ends ($attempts tries)" \
    || bad "the watcher gave up after $attempts try — wake-on-connect is dead for the session"

# ⛔ AND IT CORRECTS THE OUTPUT BEFORE ANY EVENT ARRIVES. wayvnc chooses its own
# output at startup and can land on a DARK head -- on the reference desktop it
# took a powered-off HDMI panel while synui reported DP-3 primary -- and no
# further event is ever raised to correct it. Waiting for one is waiting for ever.
grep -q 'set DP-3' "$OLOG" \
    && ok "...and fixes the served screen without waiting for an event" \
    || bad "the watcher waited for an event that never comes: [$(cat "$OLOG")]"

# ── 20. a NAME is not a SESSION ───────────────────────────
#
# ⛔ synui WRITES synui-display AND NEVER TAKES IT BACK. synui_main.c writes the
# socket name into $XDG_RUNTIME_DIR/synui-display at startup and there is no
# matching unlink, so between two sessions the file is still there and still
# says `wayland-0` — and the socket inode is usually still there too, owned by
# nobody. wait_for_session returned the first non-empty string it read, so
# wayvnc was handed a dead socket:
#     ERROR: wayland.c: Failed to connect to WAYLAND_DISPLAY="wayland-0"
#     ERROR: main.c: Failed to initialise wayland
# exited 1, and Restart=always brought the unit back five seconds later to do it
# again. Measured on the reference desktop: 55 of those in ONE boot, a restart
# every five seconds from 03:03 until the next synui came up at 03:04:58, with
# nothing listening on 5900 throughout. The wait never waited.
#
# ⚠ A STALE SOCKET PASSES EVERY TEST THAT LOOKS AT THE FILE — it exists, it is a
# socket, it has the right name. So the stale half is built as a real socket
# inode that nothing is listening on, which is what is actually on disk after a
# session ends, not a missing file.
stalesock="$XDG_RUNTIME_DIR/wayland-stale"
python3 - "$stalesock" <<'STALE'
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1])          # bound, then dropped WITHOUT unlinking:
s.close()                    # the inode stays, connect() gets ECONNREFUSED
STALE
[ -S "$stalesock" ] \
    && ok "the stale case is a real socket on disk, as it is after a logout" \
    || bad "could not build a stale socket — the rest of this section proves nothing"

printf 'wayland-stale\n' > "$XDG_RUNTIME_DIR/synui-display"
( unset WAYLAND_DISPLAY
  SYN_REMOTE_SESSION_WAIT=1 "$SR" run >"$T/run20.out" 2>"$T/run20.err" )
check "a stale display name is not mistaken for a session" 1 \
      "$(grep -c 'no Wayland session after' "$T/run20.err")"
check "...after waiting for a real one rather than exiting at once" 1 \
      "$(grep -c 'waiting up to' "$T/run20.err")"
# ⛔ AND NO SERVER WAS STARTED TO FIND THAT OUT. This is the whole failure: wayvnc
# was exec'd against the dead socket and died, once every five seconds.
check "...and wayvnc was never handed the dead socket" 0 \
      "$(grep -c 'STUB WAYVNC' "$T/run20.err")"

# ...and the other half, which is what stops this being a check that nothing works:
# a socket somebody IS listening on has to be accepted.
livesock="$XDG_RUNTIME_DIR/wayland-live"
python3 - "$livesock" >/dev/null 2>&1 <<'LIVE' &
import socket, sys, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1]); s.listen(4)
time.sleep(30)
LIVE
livepid=$!
tries=0
while [ ! -S "$livesock" ] && [ "$tries" -lt 50 ]; do sleep 0.1; tries=$((tries + 1)); done
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; session_live wayland-live ) \
    && ok "...and a socket with a listener on it is accepted" \
    || bad "session_live refused a LIVE socket — syn-remote would never start"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; session_live wayland-stale ) \
    && bad "session_live accepted the stale socket; this is the 5-second restart loop" \
    || ok "...and the stale one beside it is still refused"
kill "$livepid" 2>/dev/null; wait "$livepid" 2>/dev/null
rm -f "$XDG_RUNTIME_DIR/synui-display" "$stalesock" "$livesock"

# ── 20b. wayvnc is STARTED on the screen, not moved to it ──
#
# ⛔ wayvnc 0.10.1 cannot be moved to a screen it did not start on (see 18), so
# `run` names the screen on its command line and records it for ensure_output.
# Driven with a real listening socket and a wayvnc stand-in that only writes
# down what it was handed — nothing here serves anything.
python3 - "$livesock" >/dev/null 2>&1 <<'LIVE' &
import socket, sys, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1]); s.listen(4)
time.sleep(30)
LIVE
livepid=$!
tries=0
while [ ! -S "$livesock" ] && [ "$tries" -lt 50 ]; do sleep 0.1; tries=$((tries + 1)); done
printf 'wayland-live\n' > "$XDG_RUNTIME_DIR/synui-display"
# ⛔ THE STAND-IN WAITS FOR THE WATCHER, as the real server does by outliving it.
# cmd_run backgrounds watcher_main and then EXECS wayvnc, so the watcher is this
# process's child. A stand-in that exited at once orphaned it, and it went on
# calling wayvncctl after this section had ended. Section 21 rewrites that stub:
# CI caught the rewrite mid-exec ("wayvncctl: Text file busy"), the old stub
# stayed, and 21 failed with "the watcher rig never opened an event stream". A
# later call ran 21's stub instead and leaked its `sleep 120` past the suite.
# ⚠ Python, because sh's `wait` knows only children it started itself, and
# BOUNDED, so a watcher that never ends fails here by name instead of hanging.
cat > "$stub/wayvnc" <<EOF
#!/usr/bin/env python3
import os, sys, time
with open("$T/wayvnc-args", "w") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    try:
        pid, _ = os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        sys.exit(0)
    if pid == 0:
        time.sleep(0.05)
sys.exit("STUB WAYVNC: the watcher was still running 10s after it started")
EOF
chmod +x "$stub/wayvnc"
cat > "$stub/wayvncctl" <<EOF
#!/bin/sh
case "\$*" in *output-list*) printf '[]\n' ;; *event-receive*) echo stream >> "$T/streams20b"; exit 1 ;; esac
exit 0
EOF
chmod +x "$stub/wayvncctl"
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
[ "$1" = outputs ] && printf '%s' '[{"name":"HEADLESS-1","primary":false},{"name":"DP-3","primary":true}]'
EOF
chmod +x "$stub/synctl"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output auto ) >/dev/null 2>&1
rm -f "$T/wayvnc-args" "$BOUND_F" "$T/streams20b"
( unset WAYLAND_DISPLAY
  export SYN_REMOTE_SESSION_WAIT=2 SYN_REMOTE_WATCH_RETRIES=1 SYN_REMOTE_WATCH_BACKOFF=0
  SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
  # ⚠ sourced, so the inhibitor can be the stand-in: `"$SR" run` would start
  # the REAL synui-idle-inhibit, whose path is fixed, against this fake socket.
  IDLE_INHIBIT="$stub/fake-inhibit"
  cmd_run >"$T/run20b.out" 2>"$T/run20b.err" )
grep -q -- '--output=DP-3' "$T/wayvnc-args" 2>/dev/null \
    && ok "run starts wayvnc on the primary screen, not the first one it is told about" \
    || bad "wayvnc was started without --output=DP-3: [$(cat "$T/wayvnc-args" 2>/dev/null)]"
check "...and records it as the screen it can be switched back to" "DP-3" \
      "$(cat "$BOUND_F" 2>/dev/null)"
# ⛔ AND THE WATCHER IT STARTED WAS DONE BEFORE THIS SECTION MOVED ON. One round
# (SYN_REMOTE_WATCH_RETRIES=1) asks for exactly one event stream; a watcher still
# running here is one still exec'ing wayvncctl when section 21 rewrites it.
check "...and the watcher it started had finished when run returned" 1 \
      "$(grep -c stream "$T/streams20b" 2>/dev/null)"
# ...and a screen synui does not have is never named, since wayvnc exits on one.
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output DP-9 ) >/dev/null 2>&1
rm -f "$T/wayvnc-args" "$T/streams20b"
( unset WAYLAND_DISPLAY
  export SYN_REMOTE_SESSION_WAIT=2 SYN_REMOTE_WATCH_RETRIES=1 SYN_REMOTE_WATCH_BACKOFF=0
  SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
  # ⚠ sourced, so the inhibitor can be the stand-in: `"$SR" run` would start
  # the REAL synui-idle-inhibit, whose path is fixed, against this fake socket.
  IDLE_INHIBIT="$stub/fake-inhibit"
  cmd_run >"$T/run20b.out" 2>"$T/run20b.err" )
grep -q -- '--output' "$T/wayvnc-args" 2>/dev/null \
    && bad "run named a screen synui does not have: [$(cat "$T/wayvnc-args")]" \
    || ok "...and names no screen that is not there"
check "...and records that it chose none" "" "$(cat "$BOUND_F" 2>/dev/null)"
check "...and that watcher had finished too" 1 \
      "$(grep -c stream "$T/streams20b" 2>/dev/null)"
( SYN_REMOTE_SOURCE_ONLY=1 . "$SR"; set_setting output auto ) >/dev/null 2>&1
rm -f "$stub/synctl"
kill "$livepid" 2>/dev/null; wait "$livepid" 2>/dev/null
rm -f "$XDG_RUNTIME_DIR/synui-display" "$livesock"

# ── 20c. no screen at all is a wait, not a restart loop ───
#
# ⛔ wayvnc WITH NO OUTPUT EXITS AT ONCE ("No output found"), and Restart=always
# brought it back to exit again five seconds later: 291 times in 26 minutes on
# the reference desktop on 2026-12-12, while its only display was unplugged. So
# with synui reporting no screen, `run` waits, starts wayvnc on the screen when
# one comes, and exits without starting it if the session ends first. synctl
# answers from a file here, so a case can plug a screen in mid-run.
cat > "$stub/synctl" <<EOF
#!/bin/sh
[ "\$1" = outputs ] || exit 0
[ -e "$T/outputs20c" ] || exit 1
cat "$T/outputs20c"
EOF
chmod +x "$stub/synctl"
live20c() {
    python3 - "$livesock" >/dev/null 2>&1 <<'LIVE' &
import socket, sys, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1]); s.listen(4)
time.sleep(30)
LIVE
    livepid=$!
    local tries=0
    while [ ! -S "$livesock" ] && [ "$tries" -lt 50 ]; do sleep 0.1; tries=$((tries + 1)); done
    printf 'wayland-live\n' > "$XDG_RUNTIME_DIR/synui-display"
}
run20c() {
    ( unset WAYLAND_DISPLAY
      export SYN_REMOTE_SESSION_WAIT=2 SYN_REMOTE_WATCH_RETRIES=1 SYN_REMOTE_WATCH_BACKOFF=0
      export SYN_REMOTE_OUTPUT_POLL=0.2
      SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
      IDLE_INHIBIT="$stub/fake-inhibit"
      cmd_run >"$T/run20c.out" 2>"$T/run20c.err" ) &
    runpid=$!
}
# within <tenths> <command...>: true once the command is, false at the deadline.
within() {
    local n=0 lim=$1; shift
    until "$@"; do
        n=$((n + 1)); [ "$n" -ge "$lim" ] && return 1
        sleep 0.1
    done
}
waiting20c() { grep -q 'no screen to share' "$T/run20c.err" 2>/dev/null; }
gone20c()    { ! kill -0 "$runpid" 2>/dev/null; }

live20c
printf '[]' > "$T/outputs20c"
rm -f "$T/wayvnc-args" "$BOUND_F" "$T/streams20b"
run20c
within 30 waiting20c && sleep 0.6
[ -e "$T/wayvnc-args" ] \
    && bad "with no screen, run started wayvnc anyway: [$(cat "$T/wayvnc-args")]" \
    || ok "with no screen at all, run waits rather than starting a wayvnc that exits"
printf '%s' '[{"name":"DP-3","primary":true}]' > "$T/outputs20c"
within 150 gone20c || { bad "run was still going 15s after a screen appeared"; kill "$runpid" 2>/dev/null; }
wait "$runpid" 2>/dev/null
grep -q -- '--output=DP-3' "$T/wayvnc-args" 2>/dev/null \
    && ok "...and starts it on the screen once there is one" \
    || bad "...no wayvnc on DP-3 after the screen appeared: [$(cat "$T/wayvnc-args" 2>/dev/null)]"
check "...saying it is waiting once, not once a poll" 1 \
      "$(grep -c 'no screen to share' "$T/run20c.err" 2>/dev/null)"

printf '[]' > "$T/outputs20c"
rm -f "$T/wayvnc-args"
run20c
within 30 waiting20c
kill "$livepid" 2>/dev/null; wait "$livepid" 2>/dev/null
rm -f "$livesock"
within 50 gone20c || { bad "run went on waiting after the session ended"; kill "$runpid" 2>/dev/null; }
wait "$runpid" 2>/dev/null; rc=$?
check "...and if the session ends first, it exits without starting wayvnc" "1 no" \
      "$rc $([ -e "$T/wayvnc-args" ] && echo yes || echo no)"

# ...and a synctl that cannot answer is no reason to wait: wayvnc picks its own.
live20c
rm -f "$T/outputs20c" "$T/wayvnc-args" "$T/run20c.err"
run20c
within 150 gone20c || { bad "run waited on a synctl that could not answer"; kill "$runpid" 2>/dev/null; }
wait "$runpid" 2>/dev/null
check "...and when synui cannot be asked, it starts wayvnc as before" "yes 0" \
      "$([ -e "$T/wayvnc-args" ] && echo yes || echo no) $(grep -c 'no screen to share' "$T/run20c.err" 2>/dev/null)"
rm -f "$stub/synctl" "$T/outputs20c"
kill "$livepid" 2>/dev/null; wait "$livepid" 2>/dev/null
rm -f "$XDG_RUNTIME_DIR/synui-display" "$livesock"

# ── 21. being told to stop is not a 90-second wait ────────
#
# ⛔ THE WATCHER OUTLIVED THE STOP, AND RESPAWNED INTO IT. Two faults in one
# shape. A trap does not interrupt a FOREGROUND child — bash holds the signal
# until the command in front of it returns — so a TERM arriving while the event
# stream was open did nothing until the stream ended on its own; and when it did
# end, the pkgrel-14 retry loop opened a NEW wayvncctl rather than noticing it
# had been told to stop. systemd was left holding a process it had already
# SIGTERMed and waited out its default ninety seconds:
#     syn-remote.service: State 'stop-sigterm' timed out. Killing.
#     syn-remote.service: Killing process 692022 (wayvncctl) with signal SIGKILL
#
# ⚠ DRIVEN WITH A STREAM THAT NEVER ENDS, because that is the case that hung: a
# stub that exits on its own would be stopped by its own exit, not by the trap.
cat > "$stub/wayvncctl" <<'EOF'
#!/bin/bash
case "$*" in
    *output-list*) printf '[]\n'; exit 0 ;;
    *output-set*)  exit 0 ;;
esac
# The event stream that is still open when the stop arrives.
# ⚠ bash, NOT sh, and `exec -a`: the marker has to be the stream's OWN argv[0]
# so the sweep below cannot match this suite instead.
exec -a "$SR_STREAM_TAG" sleep 120
EOF
chmod +x "$stub/wayvncctl"

# ⛔ A TAG UNIQUE TO THIS RUN, not a fixed word. A constant marker matches any
# stream a PREVIOUS run of this suite leaked, so the sweep below reported "the
# stream outlived the watcher" against a stray from half an hour earlier while
# the code under test was behaving perfectly. The suite's own temporary dir is
# already unique, so it is the tag.
export SR_STREAM_TAG="SRZZ$(basename "$T")"

# ⚠ argv[0], NOT comm. `exec -a` renames the ARGUMENT VECTOR; /proc/pid/comm
# still says `sleep`, because comm follows the executable. Reading comm here
# found nothing and reported the rig as never having started — a green test
# would have meant the same thing.
# ⛔ AND NOT `pkill -f`, which matches this suite's own command line and kills
# the run. The marker is compared as a whole field.
srzz_pids() { LC_ALL=C ps -eo pid=,args= | awk -v t="$SR_STREAM_TAG" '$2==t{print $1}'; }
srzz_alive() { [ -n "$(srzz_pids)" ]; }

cat > "$T/watchrig" <<EOF
#!/usr/bin/env bash
export PATH="$stub:\$PATH"
SYN_REMOTE_SOURCE_ONLY=1 . "$SR"
STATE="$T/state21"; IDLE_INHIBIT=
SYN_REMOTE_WATCH_BACKOFF=0
watcher_main
EOF
chmod +x "$T/watchrig"
"$T/watchrig" >/dev/null 2>&1 &
rig=$!
tries=0
while ! srzz_alive && [ "$tries" -lt 60 ]; do sleep 0.1; tries=$((tries + 1)); done
if ! srzz_alive; then
    bad "the watcher rig never opened an event stream — section 21 proves nothing"
else
    ok "the watcher is holding an event stream open"
    kill -TERM "$rig" 2>/dev/null
    # ⚠ A BUDGET IN THE LOW SECONDS, and the point is that it is nowhere near
    # systemd's ninety. Two seconds is ten times the grace the trap itself takes.
    waited=0
    while kill -0 "$rig" 2>/dev/null && [ "$waited" -lt 20 ]; do sleep 0.1; waited=$((waited + 1)); done
    if kill -0 "$rig" 2>/dev/null; then
        bad "the watcher ignored SIGTERM — this is the 90s stop-sigterm hang"
        kill -KILL "$rig" 2>/dev/null
    else
        ok "...and it stops when it is told to, not when its stream happens to end"
    fi
    wait "$rig" 2>/dev/null
    # ⛔ AND IT TOOK THE STREAM WITH IT. `{ wayvncctl | while read; } &` hands back
    # the pid of the SUBSHELL; killing that alone reaps the wrapper and leaves
    # wayvncctl orphaned — which is the process systemd had to SIGKILL.
    waited=0
    while srzz_alive && [ "$waited" -lt 20 ]; do sleep 0.1; waited=$((waited + 1)); done
    if srzz_alive; then
        bad "the event stream outlived the watcher — systemd is left to SIGKILL it"
        srzz_pids | while read -r z; do kill -KILL "$z" 2>/dev/null; done
    else
        ok "...and the event stream it opened went with it"
    fi
fi

# ⚠ AND THIS SECTION TAKES ITS OWN STREAM WITH IT WHATEVER HAPPENED. A leaked
# `sleep 120` holding the suite's stderr is how the first run of this section
# hung a pipeline for two minutes with no output at all.
srzz_pids | while read -r z; do kill -KILL "$z" 2>/dev/null; done


# ── 22. streaming: the config sunshine is actually given ──
#
# ⛔ THE ONE LINE THAT DECIDES WHETHER ANY OF THIS WORKS IS `capture`. sunshine
# prefers X11 when DISPLAY is set and synui runs XWayland, so left to
# autodetection it picks X11 and says so in its own log — "screencasting will
# only work on XWayland applications". The stream then comes up, connects, and
# shows a desktop with no Wayland window on it, which is every window.
"$SR" stream display virtual >/dev/null 2>&1
write_sunshine_config HEADLESS-1
sun="$XDG_CONFIG_HOME/syn-remote/sunshine.conf"
check "sunshine's config is written 0600" "600" "$(stat -c '%a' "$sun" 2>/dev/null)"
check "capture is pinned to the wlroots grabber" "capture = wlr" \
      "$(grep '^capture' "$sun")"
check "...and it is told which screen" "output_name = HEADLESS-1" \
      "$(grep '^output_name' "$sun")"
# ⛔ UPnP OFF. It asks the router to forward these ports from the internet, and
# a machine that opens a hole in the household firewall because somebody
# switched on a game stream is not a machine anybody asked for.
check "UPnP is off" "upnp = off" "$(grep '^upnp' "$sun")"
grep -q '^global_prep_cmd = .*syn-remote stream prep' "$sun" &&
    ok "the prep hook is installed — it is what resizes the head and holds the machine awake" ||
    bad "no global_prep_cmd; a stream would never resize the display or take an inhibitor"
grep -q '^global_prep_cmd = .*"undo":"[^"]*stream unprep"' "$sun" &&
    ok "...and the undo half, which is what releases it again" ||
    bad "the prep hook has no undo; the inhibitor would be held for ever"

# The latency knobs are a setting, and the setting is honoured both ways.
set_setting stream_latency off
write_sunshine_config HEADLESS-1
grep -q '^nvenc_preset' "$sun" && bad "latency off still wrote the NVENC preset" \
                               || ok "latency off leaves the encoder alone"
set_setting stream_latency on
write_sunshine_config HEADLESS-1
check "latency on asks NVENC for its fastest preset" "nvenc_preset = 1" \
      "$(grep '^nvenc_preset' "$sun")"
check "...and turns two-pass off, which costs a whole frame" "nvenc_twopass = disabled" \
      "$(grep '^nvenc_twopass' "$sun")"

# ── 23. the settings, and what they refuse ────────────────
out=$("$SR" stream mode 1920x1080@60 2>&1)
check "a mode is saved" "1920x1080@60" "$("$SR" stream mode 2>/dev/null)"
out=$("$SR" stream mode nonsense 2>&1)
grep -q 'WIDTHxHEIGHT' <<<"$out" && ok "...and nonsense in it is refused" \
                                 || bad "a bad mode was accepted"
check "...leaving the saved one alone" "1920x1080@60" "$("$SR" stream mode 2>/dev/null)"

out=$("$SR" stream tune encoder banana 2>&1)
grep -q 'auto, nvenc' <<<"$out" && ok "an encoder nothing can use is refused" \
                                || bad "any string was accepted as an encoder"
"$SR" stream tune encoder vaapi >/dev/null 2>&1
check "...and a real one is kept" "vaapi" "$("$SR" stream tune encoder 2>/dev/null)"
"$SR" stream tune encoder auto >/dev/null 2>&1

# ⛔ THE RECORD NAMES ITS ROWS, and syn-settings reads them by name. `serving`
# and `display` are two different questions — what was asked for, and what the
# server actually chose — and they disagree exactly when synui could not make a
# virtual display, which is the case that otherwise looks like nothing happened.
for k in running atlogin connections port display serving vdisplay mode solo encoder latency sunshine; do
    "$SR" stream status --rec | awk -F'\t' -v k="$k" '$1==k{found=1} END{exit !found}' &&
        ok "the stream record carries $k" || bad "the stream record has no $k row"
done

# ── 24. which screen a stream serves ──────────────────────
#
# ⚠ A synctl STAND-IN, because the real one needs a compositor. It answers the
# way synui does and records what it was asked, so the assertions are about the
# call syn-remote makes rather than about the answer it happens to get.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SR_SYNCTL_LOG"
case "$*" in
    "virtual add"*) echo '{"ok":true,"name":"HEADLESS-1","size":[1920,1080],"refresh":60000,"scale":1.00}' ;;
    "virtual mode"*) echo '{"ok":true}' ;;
    "virtual solo"*) echo '{"ok":true,"solo":"HEADLESS-1"}' ;;
    "virtual remove"*) echo '{"ok":true,"removed":1}' ;;
    outputs) echo '[{"name":"DP-3","primary":true,"virtual":false},{"name":"HDMI-A-1","primary":false,"virtual":false}]' ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$stub/synctl"
export SR_SYNCTL_LOG="$T/synctl.log"

: > "$SR_SYNCTL_LOG"
rm -f "$STREAM_STATE"
"$SR" stream display virtual >/dev/null 2>&1
out=$(stream_prepare_display)
check "the head synui made is what the stream serves" "HEADLESS-1" "$out"
check "...and it is remembered, so cleanup can take it away again" "HEADLESS-1" \
      "$(stream_state_get vdisplay)"
grep -q '^virtual add 1920x1080@60' "$SR_SYNCTL_LOG" &&
    ok "...asked for at the saved mode" || bad "the virtual display was not asked for at the saved mode"

# ⛔ AND A synui THAT CANNOT MAKE ONE STILL STREAMS. A nested session, or one
# older than virtual displays, has to fall back to a real screen — loudly,
# because whether the desk grew a phantom monitor is not something to discover
# later.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
case "$*" in
    "virtual add"*) echo '{"error":"this synui cannot make a virtual display"}' ;;
    outputs) echo '[{"name":"DP-3","primary":true,"virtual":false}]' ;;
    *) exit 1 ;;
esac
EOF
rm -f "$STREAM_STATE"
out=$(stream_prepare_display 2>"$T/prep.err")
check "a synui that cannot make one falls back to the primary screen" "DP-3" "$out"
grep -q 'virtual display' "$T/prep.err" &&
    ok "...and says which of the two happened" || bad "the fallback was silent"
[ -z "$(stream_state_get vdisplay)" ] &&
    ok "...and claims no head it did not make" \
    || bad "a head was recorded that synui refused to make"

# A screen named by hand that this machine does not have is caught here rather
# than by sunshine, which answers "Couldn't find monitor" in its own log and
# never starts a stream.
set_setting stream_display NOSUCH-9
out=$(stream_prepare_display 2>"$T/prep.err")
check "a screen this machine does not have falls back too" "DP-3" "$out"
grep -q "NOSUCH-9" "$T/prep.err" && ok "...naming the one that was missing" \
                                 || bad "the missing screen was not named"
set_setting stream_display virtual

# ── 25. what happens when somebody connects ───────────────
#
# ⛔ EVERY PATH THROUGH prep ENDS IN exit 0. sunshine treats a failing `do`
# command as a reason to REFUSE the stream, so a machine with no synctl on it
# would answer a connection with nothing at all rather than with a slightly
# wrong picture. Every improvement prep makes is optional; the stream is not.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SR_SYNCTL_LOG"
case "$*" in
    "virtual add"*) echo '{"ok":true,"name":"HEADLESS-1"}' ;;
    "virtual mode"*|"virtual solo"*|"virtual remove"*) echo '{"ok":true}' ;;
    "input map"*|"input unmap"*) echo '{"ok":true}' ;;
    outputs) echo '[{"name":"DP-3","primary":true,"virtual":false}]' ;;
    *) exit 1 ;;
esac
EOF
cat > "$stub/wlopm" <<'EOF'
#!/bin/sh
printf 'wlopm %s\n' "$*" >> "$SR_SYNCTL_LOG"
EOF
chmod +x "$stub/wlopm"

: > "$SR_SYNCTL_LOG"
rm -f "$STREAM_STATE"
stream_prepare_display >/dev/null
stream_state_set display HEADLESS-1
SUNSHINE_CLIENT_WIDTH=2560 SUNSHINE_CLIENT_HEIGHT=1440 SUNSHINE_CLIENT_FPS=120 \
    cmd_stream_prep >/dev/null 2>&1
check "prep answers 0 so sunshine never refuses a stream over it" "0" "$?"
grep -q '^virtual mode HEADLESS-1 2560x1440@120' "$SR_SYNCTL_LOG" &&
    ok "the head is resized to what the client asked for" ||
    bad "the client's resolution never reached synui: $(cat "$SR_SYNCTL_LOG")"
# ⛔ THE FRAME RATE IS NOT COSMETIC. A headless output's refresh IS the rate its
# frame timer runs at, so a 120Hz client on a 60Hz head is capped by the
# compositor before sunshine ever sees a frame.
grep -q '@120' "$SR_SYNCTL_LOG" && ok "...including its frame rate" \
                                || bad "the client's fps was dropped"
grep -q '^wlopm --on HEADLESS-1' "$SR_SYNCTL_LOG" &&
    ok "the screen it serves is woken — a blanked output cannot be captured at all" ||
    bad "nothing woke the served screen"
check "and somebody is recorded as watching" "1" "$(stream_state_get connections)"
# ⛔ THE CLIENT'S MOUSE IS PINNED TO THE SCREEN IT IS WATCHING. A relative mouse
# moves the one shared cursor from wherever it is, and without this that is on
# the screens in the room, not on the virtual display the stream shows.
grep -qx 'input map HEADLESS-1 Mouse passthrough' "$SR_SYNCTL_LOG" &&
    ok "sunshine's mouse is pinned to the virtual display the stream serves" ||
    bad "the client's mouse was left free to wander the room's screens: $(cat "$SR_SYNCTL_LOG")"
grep -q 'input map .*absolute' "$SR_SYNCTL_LOG" &&
    bad "the absolute device was pinned too, squeezing sunshine's coordinates into one screen" ||
    ok "...and only the relative one"
check "...and the pin is recorded, so only it is undone" "Mouse passthrough" \
      "$(stream_state_get pinned)"

# ⚠ THE PILL ON THE BAR IS DRAWN FROM THE TOTAL, not from either server. A
# stream is every bit as much somebody watching as a VNC viewer is, and the bar
# reads one number.
check "the main record counts a stream as somebody watching" "1" \
      "$(SR_TEST_STREAM_ACTIVE=yes "$SR" status --rec | awk -F'\t' '$1=="connections"{print $2}')"
check "...and says which way in it was" "stream" \
      "$(SR_TEST_STREAM_ACTIVE=yes "$SR" status --rec | awk -F'\t' '$1=="route"{print $2}')"
check "...with the VNC half still zero" "0" \
      "$(SR_TEST_STREAM_ACTIVE=yes "$SR" status --rec | awk -F'\t' '$1=="vnc_connections"{print $2}')"

# ⛔ AND ZERO THE MOMENT THE SERVER IS NOT THERE, whatever the state file still
# says. The bar draws a pill from this number, and a pill claiming somebody is
# watching over a server that is not running is worse than no pill at all — the
# failure synui's Recording.qml has a paragraph about avoiding. The state file
# below still reads connections=1; the unit is dead, so the answer is 0.
check "a count from a server that is not running reads zero" "0" \
      "$("$SR" stream status --rec | awk -F'\t' '$1=="connections"{print $2}')"
check "...and the main record does not inherit it either" "0" \
      "$("$SR" status --rec | awk -F'\t' '$1=="connections"{print $2}')"

: > "$SR_SYNCTL_LOG"
cmd_stream_unprep >/dev/null 2>&1
check "unprep answers 0 as well" "0" "$?"
check "...and nobody is watching afterwards" "0" "$(stream_state_get connections)"
grep -qx 'input unmap Mouse passthrough' "$SR_SYNCTL_LOG" &&
    ok "...and the client's mouse is let go" ||
    bad "the mouse stayed pinned after the stream ended: $(cat "$SR_SYNCTL_LOG")"
: > "$SR_SYNCTL_LOG"
cmd_stream_unprep >/dev/null 2>&1
grep -q '^input' "$SR_SYNCTL_LOG" &&
    bad "a second unprep asked synui to unpin a mouse nobody had pinned" ||
    ok "...once — with no pin recorded, synui is not asked anything"
# ⛔ THE HEAD STAYS BETWEEN CONNECTIONS. Taking it away at the end of every
# stream would re-home its windows onto another screen each time somebody
# disconnects, and hand the next connection a rearranged desk.
check "...but the head it made is still there" "HEADLESS-1" "$(stream_state_get vdisplay)"

: > "$SR_SYNCTL_LOG"
cmd_stream_cleanup >/dev/null 2>&1
grep -q '^virtual remove HEADLESS-1' "$SR_SYNCTL_LOG" &&
    ok "cleanup takes the head away — nothing else can, once sunshine is exec'd" ||
    bad "the virtual display outlived the server that made it"
grep -q '^virtual solo off' "$SR_SYNCTL_LOG" &&
    ok "...and lights this machine's own screens again" ||
    bad "solo was left on after the server stopped"
[ -e "$STREAM_STATE" ] && bad "the state file outlived the server" \
                       || ok "...and the state file is gone with it"

# ⚠ A synui TOO OLD TO PIN STILL STREAMS, and says why the mouse is loose.
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SR_SYNCTL_LOG"
case "$*" in
    "input"*) echo '{"error":"unknown command; try: help"}' ;;
    "virtual mode"*|"virtual solo"*) echo '{"ok":true}' ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$stub/synctl"
: > "$SR_SYNCTL_LOG"
stream_state_set vdisplay HEADLESS-1; stream_state_set display HEADLESS-1
stream_state_set pinned ""
cmd_stream_prep >/dev/null 2>"$T/prep-old.err"
check "prep with a synui that cannot pin still answers 0" "0" "$?"
grep -q 'synui 614' "$T/prep-old.err" && ok "...and says what it needs" \
                                      || bad "the unpinned mouse was silent: $(cat "$T/prep-old.err")"
check "...and records no pin it did not make" "" "$(stream_state_get pinned)"
# ...and a stream of the main screen has nothing to pin the mouse to.
: > "$SR_SYNCTL_LOG"
stream_state_set vdisplay ""; stream_state_set display DP-3
cmd_stream_prep >/dev/null 2>&1
grep -q '^input map' "$SR_SYNCTL_LOG" &&
    bad "a stream of the main screen pinned the mouse to it" ||
    ok "a stream of the main screen leaves the mouse alone"
cmd_stream_unprep >/dev/null 2>&1
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >> "$SR_SYNCTL_LOG"
case "$*" in
    "virtual add"*) echo '{"ok":true,"name":"HEADLESS-1"}' ;;
    "virtual mode"*|"virtual solo"*|"virtual remove"*) echo '{"ok":true}' ;;
    "input map"*|"input unmap"*) echo '{"ok":true}' ;;
    outputs) echo '[{"name":"DP-3","primary":true,"virtual":false}]' ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$stub/synctl"

# ⛔ AND prep SURVIVES HAVING NOTHING TO WORK WITH. This is the machine with no
# synctl, no wlopm and no compositor — the stream still has to happen.
mv "$stub/synctl" "$T/synctl.hidden"; mv "$stub/wlopm" "$T/wlopm.hidden"
rm -f "$STREAM_STATE"
SUNSHINE_CLIENT_WIDTH=1280 SUNSHINE_CLIENT_HEIGHT=720 cmd_stream_prep >/dev/null 2>&1
check "prep with no compositor tooling at all still answers 0" "0" "$?"
cmd_stream_unprep >/dev/null 2>&1; check "...and so does unprep" "0" "$?"
cmd_stream_cleanup >/dev/null 2>&1; check "...and so does cleanup" "0" "$?"
mv "$T/synctl.hidden" "$stub/synctl"; mv "$T/wlopm.hidden" "$stub/wlopm"

# ── 26. a saved host that is a stream ─────────────────────
"$SR" add lounge 192.0.2.80 --stream >/dev/null 2>&1
check "a stream host gets sunshine's port, not VNC's" "47989" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="lounge"{print $3}')"
check "...and is marked as one" "stream" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="lounge"{print $8}')"
# ⚠ EVERYTHING SAVED BEFORE STREAMING EXISTED IS A VNC CONNECTION, and the
# absent column is what says so — not a missing record the window drops.
check "a connection saved before there was a kind column is a VNC one" "vnc" \
      "$("$SR" hosts --tsv | awk -F'\t' '$1=="old"{print $8}')"

# A password is not a thing a streaming host has: Moonlight is paired with it
# once and carries that itself, so saving one would store a secret nothing can
# ever send.
out=$("$SR" saved lounge set 2>&1)
grep -q 'paired' <<<"$out" && ok "a password on a stream host is refused, with the fix in it" \
                           || bad "a password was accepted for a streaming host"

# ⛔ AND connect HANDS IT TO MOONLIGHT. The VNC viewer cannot speak to a
# streaming host at all, and the certificate check in front of it has nothing to
# check — pairing happened at the other end.
cat > "$stub/moonlight" <<'EOF'
#!/bin/sh
printf 'moonlight %s\n' "$*" >> "$SR_SYNCTL_LOG"
EOF
chmod +x "$stub/moonlight"
: > "$SR_SYNCTL_LOG"
SYN_REMOTE_WAKE_WAIT=1 "$SR" connect lounge --no-wake >/dev/null 2>&1
grep -q '^moonlight stream 192.0.2.80 Desktop' "$SR_SYNCTL_LOG" &&
    ok "connect opens a stream host with moonlight" ||
    bad "a streaming host was not handed to moonlight: $(cat "$SR_SYNCTL_LOG")"

# ⛔ AT THE SIZE OF THE SCREEN IT OPENS ON. Moonlight's own default is 1080p
# whatever it is drawn on, which a 1440p monitor stretches into a soft picture.
# synctl reports the LAYOUT size, so a scaled screen has to be multiplied back
# out to the pixels the stream should carry.
cp "$stub/synctl" "$T/synctl.before26"
cat > "$stub/synctl" <<'EOF'
#!/bin/sh
case "$*" in
    outputs) cat "$SR_FOCUS" ;;
    *) exit 1 ;;
esac
EOF
chmod +x "$stub/synctl"
export SR_FOCUS="$T/focus.json"
mlargs() {   # mlargs — what connect handed moonlight, minus the host and app
    : > "$SR_SYNCTL_LOG"
    "$SR" connect lounge --no-wake >/dev/null 2>&1
    sed -n 's/^moonlight stream 192\.0\.2\.80 Desktop *//p' "$SR_SYNCTL_LOG"
}
check "a fresh install opens streams at the screen's size" "screen" "$("$SR" resolution)"
printf '%s' '[{"name":"eDP-1","size":[1920,1080],"scale":1.0,"primary":false,"focused":false},
             {"name":"HDMI-A-1","size":[2560,1440],"scale":1.0,"primary":true,"focused":true}]' > "$SR_FOCUS"
check "a stream opens at the focused screen's size" "--resolution 2560x1440" "$(mlargs)"
printf '%s' '[{"name":"HDMI-A-1","size":[3072,1728],"scale":1.25,"primary":true,"focused":true}]' > "$SR_FOCUS"
check "...in pixels, not the scaled layout size" "--resolution 3840x2160" "$(mlargs)"
printf '%s' '[{"name":"eDP-1","size":[1920,1080],"scale":1.0,"primary":true,"focused":false},
             {"name":"DP-2","size":[2560,1440],"scale":1.0,"primary":false,"focused":false}]' > "$SR_FOCUS"
check "...the primary screen's when none is focused" "--resolution 1920x1080" "$(mlargs)"
printf '%s' '[{"name":"DP-3","primary":true,"virtual":false}]' > "$SR_FOCUS"
check "a synctl with no sizes in its answer leaves the size to moonlight" "" "$(mlargs)"
# ⚠ A FARM WITHOUT ONE, not the stub moved aside: the real synctl is still in
# /usr/bin on any SynapseOS machine running this suite.
nosc="$T/nosynctl"; mkdir -p "$nosc"
for f in /usr/bin/*; do ln -s "$f" "$nosc/" 2>/dev/null; done
rm -f "$nosc/synctl"
mkdir -p "$T/stub26"; cp "$stub/moonlight" "$T/stub26/"
check "...and so does a machine with no synctl at all" "" "$(PATH="$T/stub26:$nosc" mlargs)"

# ⚠ AND MOONLIGHT'S OWN SETTINGS STILL COUNT FOR SOMEBODY WHO WANTS THEM. A
# size on the command line replaces both the resolution and the bitrate saved
# there, so `resolution moonlight` is the way back to them.
printf '%s' '[{"name":"HDMI-A-1","size":[2560,1440],"scale":1.0,"primary":true,"focused":true}]' > "$SR_FOCUS"
"$SR" resolution moonlight >/dev/null 2>&1
check "resolution moonlight is saved" "moonlight" "$("$SR" resolution)"
check "...and hands moonlight no size at all" "" "$(mlargs)"
out=$("$SR" resolution banana 2>&1)
grep -q 'screen|moonlight' <<<"$out" && ok "a resolution that is neither is refused" \
                                     || bad "any word was accepted as a resolution"
check "...leaving the saved one alone" "moonlight" "$("$SR" resolution)"
"$SR" resolution screen >/dev/null 2>&1
check "...and screen brings the size back" "--resolution 2560x1440" "$(mlargs)"
mv "$T/synctl.before26" "$stub/synctl"
: > "$SR_SYNCTL_LOG"
"$SR" trust lounge >/dev/null 2>&1
grep -q '^moonlight pair 192.0.2.80' "$SR_SYNCTL_LOG" &&
    ok "...and trust pairs with it rather than pinning a certificate" ||
    bad "trust tried to fetch a certificate from a streaming host"

# ── 27. the unit, and the head that must not outlive it ───
unit="$here/../syn-remote-stream.service"
grep -q '^ExecStopPost=/usr/bin/syn-remote stream cleanup' "$unit" &&
    ok "the unit takes the virtual display away when it stops" ||
    bad "no ExecStopPost; a phantom screen would outlive the server on every stop"
grep -q '^StartLimitIntervalSec=0' "$unit" &&
    ok "...and has no start limit, because it starts before the compositor exists" ||
    bad "the stream unit can burn its retries in the session race and give up for the login"
check "...and restarts always, not on-failure" "Restart=always" \
      "$(grep '^Restart=' "$unit")"

# ⛔ sunshine's OWN UNIT MUST NOT RUN A SECOND SERVER. The "Sunshine" menu entry
# starts app-dev.lizardbyte.app.Sunshine, which reads ~/.config/sunshine and has
# none of the pairings: with ours stopped it took the ports and every paired
# client was told it was not paired. The drop-in turns that unit into a way of
# starting ours.
dropin="$here/../sunshine-stock-unit.conf"
grep -qx 'Wants=syn-remote-stream.service' "$dropin" &&
    ok "starting sunshine's own unit starts syn-remote-stream" ||
    bad "the stock unit does not pull in syn-remote-stream"
grep -qx 'ExecStart=' "$dropin" && grep -qx 'ExecStartPre=' "$dropin" &&
    ok "...after clearing its ExecStart and its five-second sleep" ||
    bad "the drop-in does not reset the stock unit's ExecStart/ExecStartPre"
grep -E '^ExecStart(Pre)?=.*sunshine' "$dropin" &&
    bad "the drop-in still runs a sunshine of its own" ||
    ok "...so it runs no sunshine of its own"
# ⚠ A Conflicts= would make the menu entry stop the paired server to start the
# unpaired one.
grep -q '^Conflicts=' "$dropin" "$unit" &&
    bad "a Conflicts= between the two units would let the menu entry stop ours" ||
    ok "...and neither unit conflicts with the other"
grep -q 'app-dev.lizardbyte.app.Sunshine.service.d/syn-remote.conf' "$here/../PKGBUILD" &&
    ok "...and the package installs it as that unit's drop-in" ||
    bad "the PKGBUILD does not install the drop-in under the stock unit's .d"

# ── 28. pairing a client ──────────────────────────────────
#
# ⛔ sunshine 2026.10 REFUSED EVERY PIN THIS SENT. POST /api/pin now needs the
# `pairing_id` of one waiting request — without it the answer is 400 "pairing_id
# must contain exactly 32 hexadecimal characters" — and GET on the same path lists
# them. An older sunshine has no GET there and takes the PIN alone. Both are
# driven here against a stand-in that speaks HTTPS on loopback, because that is
# the only way to see what the script actually sends.
fsun="$T/sun"; mkdir -p "$fsun"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
    -keyout "$fsun/key.pem" -out "$fsun/cert.pem" >/dev/null 2>&1
cat > "$T/fakesun.py" <<'EOF'
import base64, http.server, json, os, ssl, sys
d = sys.argv[1]
AUTH = "Basic " + base64.b64encode(b"synapse:pairtest").decode()
def rd(name, default=""):
    try:
        return open(os.path.join(d, name)).read().strip()
    except OSError:
        return default
def log(name, line):
    with open(os.path.join(d, name), "a") as f:
        f.write(line + "\n")
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def reply(self, code, obj=None, raw=None):
        data = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        log("gets.log", self.path)
        if self.headers.get("Authorization") != AUTH:
            return self.reply(401, {"status": False, "error": "unauthorized"})
        if rd("mode") == "old" or self.path != "/api/pin":
            return self.reply(404, raw=b"<html>Not Found</html>")
        self.reply(200, {"pairings": json.loads(rd("pairings", "[]"))})
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        log("posts.log", body)
        if self.headers.get("Authorization") != AUTH:
            return self.reply(401, {"status": False, "error": "unauthorized"})
        req, mode = json.loads(body), rd("mode")
        if mode == "old":
            return self.reply(200, {"status": "true" if req.get("pin") == "1234" else "false"})
        if mode == "reject":
            return self.reply(400, {"status": False, "error": "stand-in refusal"})
        if len(req.get("pairing_id", "")) != 32:
            return self.reply(400, {"status": False, "status_code": 400, "error":
                "pairing_id must contain exactly 32 hexadecimal characters"})
        ids = [p["id"] for p in json.loads(rd("pairings", "[]"))]
        self.reply(200, {"status": req["pairing_id"] in ids and req.get("pin") == "1234"})
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(sys.argv[2], sys.argv[3])
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
with open(os.path.join(d, "port.tmp"), "w") as f:
    f.write(str(srv.server_address[1]))
os.rename(os.path.join(d, "port.tmp"), os.path.join(d, "port"))
srv.serve_forever()
EOF
python3 -I "$T/fakesun.py" "$fsun" "$fsun/cert.pem" "$fsun/key.pem" 2>/dev/null &
sunpid=$!
for _ in $(seq 1 50); do [ -s "$fsun/port" ] && break; sleep 0.1; done

if [ ! -s "$fsun/port" ]; then
    bad "the stand-in sunshine never came up — no pairing case ran"
else
    oldport=$(setting stream_port "")
    set_setting stream_port $(( $(cat "$fsun/port") - 1 ))
    set_setting stream_password pairtest
    ida=0123456789abcdef0123456789abcdef idb=fedcba9876543210fedcba9876543210
    waiting() {   # waiting <address>...  — the requests the stand-in lists
        local a id sep="" out="["
        for a in "$@"; do
            case "$a" in *.30) id=$idb ;; *) id=$ida ;; esac
            out="$out$sep{\"address\":\"$a\",\"id\":\"$id\",\"name\":\"roth\"}"; sep=,
        done
        printf '%s]' "$out" > "$fsun/pairings"
    }
    pair() { : > "$fsun/posts.log"; SR_TEST_STREAM_ACTIVE=yes "$SR" stream pair "$@" 2>&1; }
    posted() { python3 -I -c 'import json,sys
l=[x for x in open(sys.argv[1]).read().splitlines() if x]
print(json.loads(l[-1]).get(sys.argv[2], "<absent>") if l else "<no POST>")' "$fsun/posts.log" "$1"; }

    echo new > "$fsun/mode"
    waiting 192.0.2.29
    out=$(pair 1234); rc=$?
    [ "$rc" -eq 0 ] && grep -qx 'Paired.' <<<"$out" &&
        ok "sunshine 2026.10: one client waiting is paired" ||
        bad "one waiting client was not paired (rc $rc): $out"
    check "...with that request's pairing_id" "$ida" "$(posted pairing_id)"
    check "...and the PIN" "1234" "$(posted pin)"

    waiting
    out=$(pair 1234); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'waiting to pair' <<<"$out" &&
        ok "nobody waiting is refused, saying so" ||
        bad "a PIN with nobody waiting was not refused by name (rc $rc): $out"
    check "...and no PIN is sent to anybody" "<no POST>" "$(posted pin)"

    # ⚠ THE PIN IS THE KEY ONE CLIENT'S PAIRING IS ENCRYPTED WITH; offered to
    # the wrong request it fails that client, so it is never guessed.
    waiting 192.0.2.29 192.0.2.30
    out=$(pair 1234); rc=$?
    [ "$rc" -ne 0 ] && grep -q '192.0.2.29' <<<"$out" && grep -q '192.0.2.30' <<<"$out" &&
        ok "two waiting is refused, listing both addresses" ||
        bad "two waiting clients were not refused with both listed (rc $rc): $out"
    check "...without sending the PIN to either" "<no POST>" "$(posted pin)"
    out=$(pair 1234 192.0.2.30); rc=$?
    [ "$rc" -eq 0 ] && check "...and the address picks one" "$idb" "$(posted pairing_id)" ||
        bad "pairing by address failed (rc $rc): $out"
    out=$(pair 1234 192.0.2.99); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'at 192.0.2.99' <<<"$out" &&
        ok "an address that is not waiting is refused by name" ||
        bad "an address nobody is waiting from was not refused (rc $rc): $out"

    waiting 192.0.2.29
    out=$(pair 9999); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'not accepted' <<<"$out" &&
        ok "a PIN sunshine turns down is reported as turned down" ||
        bad "a refused PIN was not reported (rc $rc): $out"

    echo reject > "$fsun/mode"
    out=$(pair 1234); rc=$?
    [ "$rc" -ne 0 ] && grep -q 'stand-in refusal' <<<"$out" &&
        ok "a 400 carries sunshine's own reason, not just Bad Request" ||
        bad "sunshine's reason was dropped (rc $rc): $out"

    # ⚠ AND AN OLDER sunshine STILL PAIRS: no GET there, so the PIN goes alone.
    echo old > "$fsun/mode"
    out=$(pair 1234); rc=$?
    [ "$rc" -eq 0 ] && grep -qx 'Paired.' <<<"$out" &&
        ok "an older sunshine, with no list to read, is still paired" ||
        bad "pairing against an older sunshine failed (rc $rc): $out"
    check "...without a pairing_id it would not know" "<absent>" "$(posted pairing_id)"

    set_setting stream_port "${oldport:-$DEFAULT_STREAM_PORT}"
fi
kill "$sunpid" 2>/dev/null; wait "$sunpid" 2>/dev/null

echo ""
if [ "$fail" -eq 0 ]; then echo "all $pass syn-remote checks passed"; else echo "$fail of $((pass+fail)) failed"; fi
exit $(( fail > 0 ))
