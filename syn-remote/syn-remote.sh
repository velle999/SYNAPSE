#!/usr/bin/env bash
# syn-remote — the desktop, from somewhere else.
#
# A thin wrapper over wayvnc, which is the wlroots-native VNC server: it
# captures through zwlr_screencopy_manager_v1 and drives the seat through
# zwp_virtual_pointer_manager_v1 and zwp_virtual_keyboard_manager_v1. synui
# implements all three and hands them to any native client, so nothing here
# goes through a portal and nothing prompts.
#
# ⛔ WHICH IS WHY THE USUAL "WAYLAND CANNOT DO REMOTE DESKTOP" DOES NOT APPLY,
# and it is worth writing down because it is the first thing anybody says. The
# three real reasons that is said elsewhere are all about other stacks:
#
#   - GNOME and KDE gate capture behind a portal that asks a human, per
#     session. That is a policy, not a protocol, and it makes unattended access
#     impossible by design.
#   - xdg-desktop-portal-wlr implements ScreenCast but NOT RemoteDesktop, so
#     portal-based tools (RustDesk and friends) can watch a wlroots desktop and
#     cannot touch it. Going native sidesteps the portal entirely.
#   - Nothing exists to connect to before somebody logs in. That one is true
#     here too — see `syn-remote status`, which says so rather than pretending.
#
# ── WHAT THIS ADDS THAT wayvnc ALONE DOES NOT ────────────────────────────────
#
# ⛔ A BLANKED OUTPUT CANNOT BE CAPTURED. Measured, not assumed: with synui's
# idle blank stage fired, `grim` returns "failed to copy output" and a viewer
# sees nothing at all. power_blank_timeout defaults to 600, so an unattended
# machine goes dark to a viewer ten minutes after the last keypress and stays
# dark — the single thing that makes unattended VNC on this desktop look
# broken. So on connect this turns every output back on (wlopm) and holds a
# real idle inhibitor (synui-idle-inhibit) for as long as somebody is
# connected, releasing it when the last one leaves.
#
# ⛔ AND IT BINDS TO LOOPBACK. synnet's base firewall accepts everything from
# 10/8, 172.16/12 and 192.168/16 — read monitor.c — so "default-drop input" does
# NOT mean a port bound to 0.0.0.0 is private. It means the whole LAN can reach
# it. Loopback plus an SSH tunnel is the default; `syn-remote listen lan` is the
# deliberate way to change that, and it says what it is doing.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -uo pipefail

PROG=syn-remote
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/syn-remote"
WAYVNC_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/wayvnc"
WAYVNC_CONF="$WAYVNC_DIR/config"
CERT="$CONF_DIR/cert.pem"
KEY="$CONF_DIR/key.pem"
SETTINGS="$CONF_DIR/syn-remote.conf"
UNIT=syn-remote.service
# wayvnc's PAM service. Overridable so the suite can run without wayvnc.
WAYVNC_PAM="${SYN_REMOTE_WAYVNC_PAM:-/etc/pam.d/wayvnc}"
# The lockout preloaded into wayvnc when PAM sign-in is on (see cmd_auth), and
# where it keeps its count: the runtime dir, so restarting wayvnc does not
# reset it. Overridable so the suite can build its own.
PAMGUARD="${SYN_REMOTE_PAMGUARD:-/usr/lib/syn-remote/libsyn-remote-pamguard.so}"
PAMGUARD_STATE="${XDG_RUNTIME_DIR:-/tmp}/syn-remote.pam-failures"
IDLE_INHIBIT=/usr/lib/synui/synui-idle-inhibit
# The one file anything else reads to know somebody is watching. In the runtime
# dir because it describes THIS session and must not outlive it.
STATE="${XDG_RUNTIME_DIR:-/tmp}/syn-remote.state"
# The screen wayvnc was STARTED on, written by `run` each time it starts one —
# the only screen wayvnc 0.10.1 can be switched BACK to. See ensure_output().
BOUND="${XDG_RUNTIME_DIR:-/tmp}/syn-remote.bound"

DEFAULT_PORT=5900
# How long `wake` and `connect` wait for a machine to start answering. A desktop
# with a spinning disk and a NVIDIA card takes its time coming out of S3, and a
# wait that gives up first turns a wake that WORKED into an error message.
WAKE_WAIT=${SYN_REMOTE_WAKE_WAIT:-60}
# ⛔ A SECOND, DIFFERENT WAIT. WAKE_WAIT is how long a machine has to start
# ANSWERING; this is how long it then has to offer a DESKTOP. They are not the
# same moment: a laptop resuming accepts on 5900 as soon as wayvnc is up, while
# the compositor is still bringing outputs back — connect during that window
# gets a grey rectangle rather than a screen.
READY_WAIT=${SYN_REMOTE_READY_WAIT:-45}

err()  { printf '%s: %s\n' "$PROG" "$*" >&2; }
die()  { err "$*"; exit 1; }
# ⚠ TO STDERR. `PW=$(syn-remote password)` has to get the password and nothing
# else — the first run of that also makes the TLS certificate, and its progress
# line on stdout would end up inside the password.
note() { printf '  %s\n' "$*" >&2; }

have() { command -v "$1" >/dev/null 2>&1; }

# ── Settings ──────────────────────────────────────────────
#
# Ours, not wayvnc's: which address to bind and which port. wayvnc's own config
# is GENERATED from these plus the credentials, and is never hand-edited —
# saying so here rather than leaving somebody to discover that their edit was
# overwritten at the next start.
setting() {   # setting <key> <default>
    local v
    v=$(sed -n "s/^$1=//p" "$SETTINGS" 2>/dev/null | tail -1)
    printf '%s' "${v:-$2}"
}

set_setting() {   # set_setting <key> <value>
    mkdir -p "$CONF_DIR" || return 1
    # ⛔ ONE LINE PER SETTING, so a value carrying a newline would silently
    # become a second setting — and the value that can carry one is the
    # password, which somebody may paste.
    case "$2" in *$'\n'*) err "a value cannot contain a newline"; return 1 ;; esac
    local tmp="$SETTINGS.new"
    { grep -v "^$1=" "$SETTINGS" 2>/dev/null || true; printf '%s=%s\n' "$1" "$2"; } > "$tmp" || return 1
    # ⛔ BEFORE THE RENAME, AND ON EVERY WRITE. This file holds the password;
    # chmod'ing it once at creation is undone by the next write through a new
    # temporary, which is how it ended up world-readable after `listen lan`.
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$SETTINGS"
}

bind_address() { setting address 127.0.0.1; }
bind_port()    { setting port "$DEFAULT_PORT"; }

# ── The names the certificate vouches for ─────────────────
#
# ⛔ A CERTIFICATE IS CHECKED AGAINST THE ADDRESS THAT WAS DIALLED, so the only
# addresses worth putting in it are the ones somebody will type. The generated
# set is every address this machine HOLDS, which covers the LAN and covers
# nothing else — see the block in cert_sans. These are the extras, kept as one
# comma-separated setting.

# ⛔ STRICT, BECAUSE THIS VALUE REACHES openssl AS PART OF -addext. A comma
# would forge a second SAN, and anything outside this set has no business in a
# hostname or an address anyway. A leading dash would be read as an option by
# whatever the value is eventually passed to — the same rule valid_name follows.
valid_san() {
    case "${1:-}" in
        ""|-*)                     return 1 ;;
        *[!A-Za-z0-9.:_-]*)        return 1 ;;
    esac
    return 0
}

# IP or DNS, as openssl's -addext spells it.
san_kind() {
    case "$1" in
        *:*)                          printf 'IP'  ;;   # IPv6
        *[!0-9.]*)                    printf 'DNS' ;;
        [0-9]*.[0-9]*.[0-9]*.[0-9]*)  printf 'IP'  ;;
        *)                            printf 'DNS' ;;
    esac
}

# ⚠ THE SAME ANSWER, SPELLED THE OTHER WAY. openssl WRITES `IP:1.2.3.4` and
# READS IT BACK as `IP Address:1.2.3.4`; using one spelling for both is how a
# name that is present reads as missing and re-issues the certificate on every
# single run.
san_read_label() {
    [ "$(san_kind "$1")" = IP ] && printf 'IP Address' || printf 'DNS'
}

# ⛔ ANCHORED, WHOLE-FIELD. openssl prints one line — "DNS:synapse,
# DNS:synapse.local, IP Address:127.0.0.1" — so a plain grep for "DNS:synapse"
# is also satisfied by "DNS:synapse.local", and a name that is genuinely absent
# reads as present. Split on the comma and match the whole field instead.
cert_has_san() {   # cert_has_san <label> <value>
    openssl x509 -in "$CERT" -noout -ext subjectAltName 2>/dev/null |
        tr ',' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' |
        grep -qxF "$1:$2"
}

# The configured extras, one per line.
extra_sans() {
    setting names "" | tr ',' '\n' | sed '/^[[:space:]]*$/d'
}

# ── Credentials ───────────────────────────────────────────
#
# ⚠ enable_auth REQUIRES ALL THREE — certificate, private key and password
# (wayvnc(1)). There is no "password without TLS" and that is the right way
# round: VNC's own authentication is DES with an eight-character key, and a
# remote desktop is exactly the traffic nobody should be able to read.
ensure_credentials() {
    mkdir -p "$CONF_DIR" || die "cannot create $CONF_DIR"
    chmod 700 "$CONF_DIR" 2>/dev/null

    # ⛔ EVERY NAME AND ADDRESS A CLIENT MIGHT DIAL, AS A subjectAltName.
    #
    # A TLS client checks the certificate against the address it CONNECTED to
    # — gtk-vnc calls gnutls_x509_crt_check_hostname — so a certificate that
    # does not carry that address cannot be validated no matter how correct
    # everything else is. The first version of this had no SAN at all and a CN
    # of `hostname`, which is worth two separate warnings:
    #
    #   ⛔ `hostname` IS NOT INSTALLED ON SynapseOS. The fallback in
    #     `$(hostname || echo synapseos)` therefore always fired, so every
    #     certificate this ever produced was issued to the literal name
    #     "synapseos" — a name nothing on any network resolves to. `uname -n`
    #     is coreutils and always answers.
    #
    #   ⛔ AND NOBODY DIALS A HOSTNAME ANYWAY. `syn-remote address` tells
    #     people to point a viewer at an IP, so the IP is the name that has to
    #     be in the certificate. A CN alone would not have been enough even
    #     with the right hostname in it.
    #
    # Measured: with the old certificate, validating as 127.0.0.1 or as
    # 192.168.1.50 both failed with "IP address mismatch"; only the literal
    # "synapseos" passed. The server was fine, the firewall was fine, and every
    # correct client hung at the handshake.
    cert_sans() {
        local host sans
        host=$(uname -n 2>/dev/null || echo synapse)
        sans="DNS:$host,DNS:$host.local,DNS:localhost,IP:127.0.0.1"
        local ip
        for ip in $(ip -4 -o addr show scope global 2>/dev/null |
                    awk '{print $4}' | cut -d/ -f1); do
            sans="$sans,IP:$ip"
        done
        # ⛔ AND THE NAMES THIS MACHINE CANNOT WORK OUT FOR ITSELF. Everything
        # above is an address the box actually holds, which is exactly the set
        # that is WRONG the moment it is reached through anything else: a port
        # forward presents a public IP the box has never seen, and a dynamic-DNS
        # name resolves to one. A viewer validates against the address it
        # DIALLED, so neither can ever match a certificate built only from local
        # addresses — measured: dialling 203.0.113.7 or a DDNS name against this
        # server fails "IP address mismatch" / "Hostname mismatch" while the LAN
        # address passes. `syn-remote names add` is how that gap is closed.
        local extra
        for extra in $(extra_sans); do
            sans="$sans,$(san_kind "$extra"):$extra"
        done
        printf '%s' "$sans"
    }

    # ⚠ AND IT HAS TO BE RE-ISSUED WHEN THE ADDRESS MOVES. A DHCP lease change
    # silently invalidates a certificate that was correct when it was made, and
    # the symptom is identical to the bug above: every client hangs. Cheap to
    # check, and openssl is already a dependency.
    local want need_new=0
    [ -s "$CERT" ] && [ -s "$KEY" ] || need_new=1
    if [ "$need_new" -eq 0 ]; then
        for want in $(ip -4 -o addr show scope global 2>/dev/null |
                      awk '{print $4}' | cut -d/ -f1); do
            cert_has_san "IP Address" "$want" || need_new=1
        done
        # ⚠ THE CONFIGURED NAMES ARE PART OF THE SAME QUESTION. Adding one has
        # to re-issue, or the setting would be saved, reported, and carried by
        # no certificate — the shape of failure this package already has a
        # paragraph about.
        for want in $(extra_sans); do
            cert_has_san "$(san_read_label "$want")" "$want" || need_new=1
        done
    fi

    if [ "$need_new" -eq 1 ]; then
        have openssl || die "openssl is needed to make the TLS certificate"
        [ -s "$CERT" ] && note "This machine's address changed — re-issuing the TLS certificate."
        note "Making a TLS certificate for this machine..."
        # Self-signed and long-lived: there is no authority to ask, the client
        # pins it on first connection, and a certificate that expires in a year
        # is a remote desktop that stops working while nobody is at the machine.
        openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
            -subj "/CN=$(uname -n 2>/dev/null || echo synapse)" \
            -addext "subjectAltName=$(cert_sans)" \
            -keyout "$KEY" -out "$CERT" >/dev/null 2>&1 ||
            die "could not create the certificate"
        chmod 600 "$KEY" "$CERT"
        # ⚠ A RE-ISSUED CERTIFICATE IS A NEW ONE, and every client that pinned
        # the old one will refuse it — correctly, since that is what pinning is
        # for. Said here so the reason is in the journal when it happens.
        note "Clients that already trust this machine must accept the new certificate:"
        note "  syn-remote trust <name> --renew"
    fi

    if [ -z "$(setting password "")" ]; then
        local pw
        # ⚠ From the kernel, not from $RANDOM, which is a 15-bit LCG seeded
        # from the pid and the clock — guessable by anybody who knows roughly
        # when the machine was set up.
        pw=$(tr -dc 'A-Za-z0-9' < /dev/urandom 2>/dev/null | head -c 20)
        [ ${#pw} -eq 20 ] || die "could not generate a password"
        set_setting password "$pw" || die "could not save the password"
    fi
    chmod 600 "$SETTINGS" 2>/dev/null
}

# wayvnc's config is generated, every time, from ours.
write_wayvnc_config() {
    mkdir -p "$WAYVNC_DIR" || die "cannot create $WAYVNC_DIR"
    local tmp="$WAYVNC_CONF.new"
    {
        echo "# Generated by syn-remote — edits here are overwritten."
        echo "# Change these with \`syn-remote listen\` and \`syn-remote password\`."
        printf 'address=%s\n' "$(bind_address)"
        printf 'port=%s\n'    "$(bind_port)"
        echo   'enable_auth=true'
        printf 'certificate_file=%s\n' "$CERT"
        printf 'private_key_file=%s\n' "$KEY"
        if [ "$(setting pam off)" = on ]; then
            # PAM overrides username/password and authenticates against this
            # machine's own accounts — one fewer secret to keep. Its lockout
            # is syn-remote's own, preloaded by `run`: see cmd_auth.
            echo 'enable_pam=true'
        else
            printf 'username=%s\n' "$(setting username "${USER:-$(id -un)}")"
            printf 'password=%s\n' "$(setting password "")"
        fi
    } > "$tmp" && chmod 600 "$tmp" && mv -f "$tmp" "$WAYVNC_CONF"
}

# ── The session this needs to exist ───────────────────────
#
# There is no compositor before somebody logs in, on any Wayland desktop, so
# there is nothing for wayvnc to capture. Said plainly rather than failing with
# "failed to connect to Wayland display", which reads as a bug.
wayland_socket() {
    local f="${XDG_RUNTIME_DIR:-}/synui-display"
    [ -n "${XDG_RUNTIME_DIR:-}" ] || f=/tmp/synui-display
    if [ -r "$f" ]; then
        tr -d '[:space:]' < "$f"
    else
        printf '%s' "${WAYLAND_DISPLAY:-}"
    fi
}

# ⛔ A NAME IS NOT A SESSION, AND synui NEVER TAKES THE NAME BACK. synui writes
# $XDG_RUNTIME_DIR/synui-display once at startup and does not unlink it on exit
# (synui_main.c — the file is written, there is no matching remove), so between
# two sessions the name is still on disk and still says `wayland-0`. The socket
# is usually still there too, owned by nobody. wait_for_session used to return
# the first non-empty string it read, so wayvnc was handed a dead socket, said
#     ERROR: wayland.c: Failed to connect to WAYLAND_DISPLAY="wayland-0"
#     ERROR: main.c: Failed to initialise wayland
# and exited 1 — at which point Restart=always brought the whole unit back five
# seconds later to do it again. Measured on the reference desktop: 55 of those
# in one boot, a restart every five seconds from 03:03 until the next synui
# actually came up at 03:04:58, and nothing listening on 5900 for any of it.
# That is the shape of "it will not connect": not a refusal, a unit flapping.
#
# ⚠ THE SAME STALE-SOCKET LESSON AS THE WATCHER, ONE LAYER DOWN. pkgrel 14 wrote
# three paragraphs about wayvncctl connecting to the previous session's control
# socket and applied the fix there only. This is that bug again, on the Wayland
# socket, and it is why the wait above never did any waiting.
#
# ⚠ A CONNECT, NOT A STAT. A stale socket passes every test that looks at the
# file: it exists, it is a socket, it is the right name. Only connect() can tell
# a listening compositor from an abandoned inode, and it is the same question
# wayvnc is about to ask. The connection is closed at once without a handshake;
# a Wayland compositor accepts and drops clients like that all day.
#
# ⚠ AND IT ACCEPTS THE NAME WHEN IT CANNOT CHECK. With no python3 there is no
# way to ask, and refusing on "I do not know" would turn a missing interpreter
# into a remote desktop that never starts — strictly worse than the bug.
session_live() {   # session_live <socket-name-or-path>
    local sock=$1 path
    [ -n "$sock" ] || return 1
    case "$sock" in
        /*) path=$sock ;;
        *)  path="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/$sock" ;;
    esac
    [ -S "$path" ] || return 1
    have python3 || return 0
    python3 - "$path" <<'LIVE'
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(2)
try:
    s.connect(sys.argv[1])
except OSError:
    sys.exit(1)
finally:
    s.close()
sys.exit(0)
LIVE
}

# ⛔ WAIT FOR THE COMPOSITOR, DO NOT DIE ON IT. The user manager reaches
# default.target BEFORE synui exists. Measured on an installed system: velle's
# `systemd --user` reached Main User Target at 19:40:50 and had not yet been
# handed a session, so $XDG_RUNTIME_DIR/synui-display was not there to read.
# `run` used to die at that instant, and with Restart=on-failure/RestartSec=3
# against systemd's DEFAULT start limit — five starts in ten seconds — the unit
# burned every retry inside the race and then gave up PERMANENTLY. Enabled, and
# dead for the rest of the login.
#
# That is the whole of "it says it is on but it is not running until I switch
# it off and on again": `syn-remote on` does `enable --now`, which starts the
# unit at a moment when the compositor is already up, so the toggle appears to
# be the fix when it is only better timing.
#
# ⚠ AND THE USER MANAGER OUTLIVES THE SESSION. It is still the same process
# across a logout and a fresh login, so default.target is never reached a
# second time and a later login cannot re-trigger the unit either. Waiting here
# is what makes the unit FOLLOW the session instead of racing it once: when a
# session ends wayvnc exits, systemd restarts the unit, and this loop parks
# until somebody logs in again.
#
# ⚠ BOUNDED, NOT INFINITE. A unit sitting `active` for ever with no server
# behind it would make `syn-remote status` — and the bar, which reads it —
# report a running remote desktop that is not there, which is the one lie this
# package has a paragraph about not telling. On a timeout it exits instead, and
# systemd restarts it, so the waiting is visible in the journal rather than
# hidden inside one long-lived process.
SESSION_WAIT=${SYN_REMOTE_SESSION_WAIT:-90}

# ⚠ THE SOCKET ON STDOUT, EVERYTHING ELSE ON STDERR — `sock=$(wait_for_session)`
# has to capture the socket and nothing else, the same rule `note` follows.
wait_for_session() {
    local sock waited=0
    sock=$(wayland_socket)
    session_live "$sock" && { printf '%s' "$sock"; return 0; }

    err "no desktop session yet — waiting up to ${SESSION_WAIT}s for one"
    while [ "$waited" -lt "$SESSION_WAIT" ]; do
        sleep 1
        waited=$((waited + 1))
        sock=$(wayland_socket)
        session_live "$sock" && {
            err "session appeared after ${waited}s"
            printf '%s' "$sock"
            return 0
        }
    done
    return 1
}

# ── Running ───────────────────────────────────────────────

# The watcher. Everything this wrapper exists for happens here.
#
# ⚠ --reconnect, SO IT SURVIVES wayvnc RESTARTING under it. Without it a single
# wayvnc crash leaves the session with a running unit and no wake-on-connect
# for the rest of the login — the exact shape of failure that is invisible
# until somebody is locked out of a machine they are not standing next to.
# ── which screen is served ──────────────────────────────────────────────────
#
# ⛔ wayvnc CHANGES OUTPUTS BY ITSELF AND NEVER CHANGES BACK. When the captured
# output disappears -- which on this hardware happens every time DP-3 drops its
# link across a blank or a resume -- on_output_removed() calls
# switch_to_prev_output() and carries on with whatever is left. Measured live
# 2026-09-11: capture moved from the 2560x1440 DP-3 to a portrait HDMI panel and
# stayed there, so a viewer was watching an empty screen and reported it as
# "grey". The output coming back changes nothing by itself.
#
# ⚠ THE PREFERENCE IS A SETTING, not an accident of which head enumerated first.
# `auto` asks synui which output is primary, so an unconfigured machine still
# serves the screen the person actually uses.
preferred_output() {
    local v
    v=$(setting output auto)
    if [ -n "$v" ] && [ "$v" != auto ]; then printf '%s' "$v"; return 0; fi
    have synctl || return 1
    synctl outputs 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
print(next((o["name"] for o in d if o.get("primary")), ""), end="")
' 2>/dev/null | grep . || return 1
}

# The preferred screen, but only if synui has it right now — the name handed to
# `wayvnc --output`, where one that does not exist is not ignored: wayvnc exits,
# and Restart=always would bring it back to exit again every five seconds.
startup_output() {
    local want
    want=$(preferred_output) || return 1
    have synctl || return 1
    synctl outputs 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
sys.exit(0 if any(o.get("name") == sys.argv[1] for o in d) else 1)
' "$want" 2>/dev/null || return 1
    printf '%s' "$want"
}

# ⛔ NOT WITH NO SCREEN AT ALL. With every display unplugged or switched off at
# the wall, synui has no output, and a wayvnc started then exits at once:
#     ERROR: ../wayvnc/src/main.c: 2373: No output found
# Restart=always brought it back to exit again five seconds later — 291 times in
# 26 minutes on the reference desktop on 2026-12-12, while its only display was
# disconnected. So `run` waits for synui to have a screen, for as long as the
# session lasts, saying so once. A display that is only BLANKED is still an
# output and needs no wait; wake_output() lights it on connect.
#
# ⚠ ONLY ON A DEFINITE EMPTY LIST. A synctl that cannot answer says nothing
# about screens, and waiting on it would turn a broken IPC into a remote desktop
# that never starts; wayvnc is started as before and finds its own.
OUTPUT_POLL=${SYN_REMOTE_OUTPUT_POLL:-3}

synui_screen_count() {   # prints how many outputs synui has; fails if it cannot tell
    have synctl || return 1
    synctl outputs 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
if not isinstance(d, list): sys.exit(1)
print(len(d))
' 2>/dev/null
}

wait_for_output() {   # wait_for_output <socket> — fails only if the session ended
    local sock=$1 n
    n=$(synui_screen_count) || return 0
    [ "$n" -gt 0 ] && return 0
    err "no screen to share — every display is unplugged or off; waiting for one"
    while :; do
        sleep "$OUTPUT_POLL"
        session_live "$sock" || return 1
        n=$(synui_screen_count) || return 0
        if [ "$n" -gt 0 ]; then
            err "a screen appeared — starting"
            return 0
        fi
    done
}

# ⚠ python3 rather than sed: output-list is ONE line of JSON objects, and a
# greedy expression across it happily pairs one output's name with another
# output's "captured": true.
wayvnc_outputs() {   # wayvnc_outputs -> "<name> <captured>" per line
    wayvncctl --json output-list 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
for o in d: print(o.get("name",""), "yes" if o.get("captured") else "no")
' 2>/dev/null
}

# ⛔ ONLY WHEN IT DIFFERS, because setting the output raises another
# capture-changed event -- and acting on that one too is an endless loop
# between two screens.
#
# ⛔ AND wayvnc 0.10.1 CANNOT BE MOVED TO A SCREEN IT DID NOT START ON. Its VNC
# display stays bound to the image source it was started with, and
# switch_to_output() moves the CAPTURE without moving the display — so after
# `output-set` to any other screen the server keeps reporting the old size,
# resends the old screen's last frame, and delivers nothing from the new one.
# gtk-vnc draws that as the grey rectangle. Upstream fixed it on 2026-09-17
# (wayvnc 960c7124, "Point VNC display to correct image source on switch");
# no release carries it yet. Measured against a private loopback instance:
#     started on DP-3 → output-set DP-2 → stale 2560x1440 frame, then nothing
#     started on DP-3 → DP-2 → back to DP-3 → live frames again
# This is what the grey screen on 2026-09-18 was: since synui 610 a virtual
# display exists at login, wayvnc started on it, and the correction below moved
# capture to DP-3 — which it could not really do. Every connection after that
# was grey, with capture reporting DP-3 the whole time.
#
# So `run` starts wayvnc ON the preferred screen, and a switch is only ever
# asked for back to that screen (which is what a head flapping away and back
# needs). Any other screen means a fresh wayvnc: exit, and the unit's
# Restart=always starts one on it.
ensure_output() {
    local want cur outs bound
    want=$(preferred_output) || return 0
    outs=$(wayvnc_outputs) || return 0
    [ -n "$outs" ] || return 0
    printf '%s\n' "$outs" | awk -v w="$want" '$1==w {found=1} END {exit !found}' || return 0
    cur=$(printf '%s\n' "$outs" | awk '$2=="yes" {print $1; exit}')
    [ "$cur" = "$want" ] && return 0
    bound=$(cat "$BOUND" 2>/dev/null)
    if [ -n "$bound" ] && [ "$bound" = "$want" ]; then
        if wayvncctl output-set "$want" >/dev/null 2>&1; then
            err "capture was on ${cur:-nothing} — moved it back to $want"
            wake_output "$want"
        else
            err "could not move capture to $want"
        fi
        return 0
    fi
    # ⚠ ONLY IF THE RESTART WOULD LAND ON IT. A wayvnc that cannot be started
    # on $want (no synctl to confirm the screen) would come back on the same
    # wrong screen, and this would restart it every five seconds for ever.
    if [ "$(startup_output 2>/dev/null)" != "$want" ]; then
        err "capture is on ${cur:-nothing}, not $want, and wayvnc cannot be restarted on $want"
        return 0
    fi
    err "capture is on ${cur:-nothing}, not $want — restarting wayvnc on $want"
    wayvncctl wayvnc-exit >/dev/null 2>&1 || err "could not restart wayvnc"
}

# ⛔ AND THE SERVED SCREEN HAS TO BE AWAKE, which is not the same as being the
# right one. A blanked output cannot be captured: wayvnc logs "Output is now
# off. Pausing frame capture" and the viewer receives NOTHING -- not a dark
# desktop, not a wallpaper, no frames at all, which gtk-vnc draws as a
# featureless grey rectangle. That is far more confusing than a black screen,
# because it looks like a broken connection rather than a sleeping monitor:
# velle hit exactly this and reasonably read it as "not my desktop".
#
# ⚠ Per output, not `--on '*'`. Waking every screen in the house because
# somebody connected to one of them is a thing people notice at 2am.
wake_output() {   # wake_output <name>
    have wlopm || return 0
    wlopm --on "$1" >/dev/null 2>&1 || wlopm --on '*' >/dev/null 2>&1 || true
}

watch_clients() {
    local count=0
    # Written before the first event, so a reader never has to tell "nobody is
    # connected" apart from "the file is not there yet".
    printf 'connections=0\n' > "$STATE" 2>/dev/null

    # The inhibitor is a coprocess fed '1'/'0' bytes — synui's own helper,
    # rather than a second implementation of an idle inhibitor here.
    local inhibit_fd=
    if [ -x "$IDLE_INHIBIT" ]; then
        exec {inhibit_fd}> >("$IDLE_INHIBIT" 2>/dev/null)
    fi

    # ⛔ THE OPTIONS GO BEFORE THE SUBCOMMAND. `-w/--wait` and `-r/--reconnect`
    # are wayvncctl's GLOBAL options; `event-receive` itself takes only
    # `--show=` and `-h`. Written the other way round, real wayvncctl answers
    # `ERROR: Unknown option: "wait"` and exits 1 — so this pipeline ended at
    # once, the loop below saw EOF, and the watcher was gone seconds after
    # every start. It had been that way since the first commit: nothing woke
    # the screen and no inhibitor was ever held, so a viewer connecting to a
    # blanked desktop got a grey rectangle, and only a fresh login (screen
    # still on) looked like it worked.
    # ⛔ AND IT HAS TO SURVIVE ITS OWN STREAM DYING. `--reconnect` reconnects
    # across wayvnc RESTARTS, but it does not save the very first attempt: at
    # session start the previous session's control socket is still on disk, so
    # wayvncctl connects to a dead socket, fails, and exits — one second after
    # the unit goes green, before wayvnc has deleted the stale path. The
    # journal showed exactly that pair, one second apart:
    #     syn-remote[…]: the wayvncctl event stream ended …
    #     syn-remote[…]: Deleting stale control socket path "…/wayvncctl"
    # The watcher then stayed dead for the whole session, so nothing woke the
    # output and nothing corrected the captured one — and a viewer connecting
    # later got the grey rectangle again, on a unit reporting active.
    #
    # ⚠ Retry FOREVER, deliberately, the same reasoning as StartLimitIntervalSec=0
    # in the unit: a remote desktop that gives up is one nobody can use to reach
    # a machine they are not standing next to.
    # ⚠ Retrying here is safe — wayvncctl speaks the UNIX control socket, which
    # does no authentication. Never write a loop that SIGNS IN on port 5900:
    # with PAM sign-in on, three failures lock it for ten minutes (cmd_auth).
    # ⚠ Unbounded in real use, boundable for tests. A suite cannot assert
    # anything about a loop that never returns, and killing one from outside
    # races the backoff -- so the COUNT is a knob, defaulting to no limit.
    local backoff=${SYN_REMOTE_WATCH_BACKOFF:-1}
    local tries=0 limit=${SYN_REMOTE_WATCH_RETRIES:-0}
    WATCH_STOPPING=${WATCH_STOPPING:-no}
    while :; do
        # ⛔ ASKED EVERY TIME ROUND, because the retry above is what turns a
        # stop into a hang: told to stop while the stream is up, this loop used
        # to open a NEW wayvncctl and wait on it again.
        [ "$WATCH_STOPPING" = yes ] && return 0
        tries=$((tries + 1))
        # ⚠ BEFORE waiting for events, not only in response to one. wayvnc picks
        # its own output at startup and can land on a DARK head (here it chose an
        # HDMI output that was powered off, while synui reported DP-3 primary), and
        # no further event ever arrives to correct it.
        ensure_output

        # ⛔ BACKGROUNDED AND waited FOR, NOT RUN IN THE FOREGROUND. A trap does
        # not interrupt a foreground child: bash holds the signal until the
        # command in front of it returns, so a TERM arriving while the event
        # stream is open was not acted on until the stream itself ended. `wait`
        # is interruptible, which is what makes watch_stop take effect at once.
        { wayvncctl --json --wait --reconnect event-receive 2>/dev/null |
          while IFS= read -r line; do
            case "$line" in
                # ⚠ EVERY EVENT THAT CAN LEAVE THE WRONG SCREEN ON DISPLAY. A head
                # coming back does not restore capture by itself; wayvnc restarting
                # picks a first output of its own; and capture-changed is wayvnc
                # having already moved somewhere we did not ask for.
                *'"output-added"'*|*'"capture-changed"'*|*'"wayvnc-startup"'*)
                    ensure_output; continue ;;
                *'"client-connected"'*|*'"client-disconnected"'*) ;;
                *) continue ;;
            esac
            # ⚠ connection_count, NOT a tally kept here. wayvnc reports the number
            # it actually has, so a missed event or a reconnect cannot leave this
            # holding an inhibitor for a client that left — which would keep the
            # screen awake until the next logout.
            local n
            n=$(printf '%s' "$line" | sed -n 's/.*"connection_count":\([0-9]*\).*/\1/p')
            [ -n "$n" ] || continue
            printf 'connections=%s\n' "$n" > "$STATE" 2>/dev/null

            if [ "$n" -gt 0 ] && [ "$count" -eq 0 ]; then
                # ⛔ THE OUTPUT FIRST. A blanked output cannot be captured at all,
                # so without this the first thing a person sees after connecting to
                # an idle machine is nothing — and there is no way to click their
                # way out of it, because there is no frame to click on.
                have wlopm && wlopm --on '*' >/dev/null 2>&1
                # ⚠ AND THE RIGHT SCREEN, not merely a lit one: a viewer arriving
                # after a head has flapped would otherwise open on whichever output
                # wayvnc fell back to while nobody was watching.
                ensure_output
                [ -n "$inhibit_fd" ] && printf '1' >&"$inhibit_fd" 2>/dev/null
            elif [ "$n" -eq 0 ] && [ "$count" -gt 0 ]; then
                # Released, so the machine goes back to sleeping normally. A remote
                # desktop that leaves the screen on for ever after one connection
                # is a power setting nobody agreed to.
                [ -n "$inhibit_fd" ] && printf '0' >&"$inhibit_fd" 2>/dev/null
            fi
            count=$n
          done
        } &
        WATCH_CHILD_PID=$!
        wait "$WATCH_CHILD_PID" 2>/dev/null
        WATCH_CHILD_PID=

        [ "$WATCH_STOPPING" = yes ] && return 0

        # ⚠ SAY SO EVERY TIME IT ENDS. The unit stays green and the server keeps
        # serving whatever happens here, so this line is the only evidence that
        # wake-on-connect dropped out — and the retry below means seeing it once is
        # normal (the stale-socket race at login), while seeing it repeatedly is a
        # real fault worth reading the rest of the journal for.
        if [ "$limit" -gt 0 ] && [ "$tries" -ge "$limit" ]; then
            err "the wayvncctl event stream ended — giving up after $tries tries"
            return 0
        fi
        err "the wayvncctl event stream ended — retrying in ${backoff}s"
        # ⚠ THE BACKOFF IS waited FOR TOO, for the same reason. A plain `sleep 30`
        # here is thirty seconds a stop cannot interrupt.
        if [ "${backoff:-0}" -gt 0 ]; then
            sleep "$backoff" &
            WATCH_CHILD_PID=$!
            wait "$WATCH_CHILD_PID" 2>/dev/null
            WATCH_CHILD_PID=
        fi
        [ "$backoff" -lt 30 ] && backoff=$((backoff * 2))
    done
}

# ⛔ THE WATCHER HAS TO DIE WHEN THE UNIT IS STOPPED, AND IT DID NOT. Measured on
# the reference desktop 2026-09-12: wayvnc segfaulted one second into suspend
# entry (inside its OWN teardown — nvnc_del, upstream neatvnc, see below), so
# systemd went to restart the unit, sent SIGTERM to the cgroup, and then sat in
# `stop-sigterm` for the full ninety-second default before killing what was left:
#     syn-remote.service: Main process exited, code=dumped, status=11/SEGV
#     syn-remote.service: State 'stop-sigterm' timed out. Killing.
#     syn-remote.service: Killing process 692022 (wayvncctl) with signal SIGKILL
# One hundred and four seconds from the crash to the restart, every one of them
# with nothing listening on 5900 — which is the whole of "it will not connect
# after sleep". The server itself comes back in about a second once it is let to.
#
# ⚠ TERM THEN KILL, not TERM and hope. `wayvncctl --wait --reconnect` is the
# process systemd had to SIGKILL, so it cannot be assumed to go on a TERM: once
# the stream is told to end the loop is over either way, and a control-socket
# client has nothing to flush. (A bare `wayvncctl` against a dead socket DOES
# exit on TERM — what survived here was one already attached to a wayvnc that
# then died under it, which is the reconnect path.)
#
# ⚠ THE TRAP LIVES HERE AND NOT IN watch_clients, because watch_clients is
# called directly by the suite in the shell that owns the suite's own
# `trap … INT TERM EXIT` cleanup — installing one inside it would silently
# replace that and leak a temporary directory on every interrupted run.
WATCH_CHILD_PID=
WATCH_STOPPING=no

# ⛔ THE SUBSHELL IS NOT THE PIPELINE. `{ wayvncctl | while read; } &` gives back
# the pid of the SUBSHELL, and wayvncctl is a child of that — so killing `$!`
# alone reaps the wrapper and leaves wayvncctl running with no parent watching
# it, which is precisely the process systemd was left holding. The descendants
# have to be walked.
#
# ⚠ NOT A PROCESS GROUP. A backgrounded job in a non-interactive shell shares
# its parent's process group, and this shell's group is the UNIT's — so
# `kill -- -$$` here would take wayvnc and the server down with the watcher.
kill_tree() {   # kill_tree <pid> <signal>
    local p=$1 sig=$2 kid
    for kid in $(pgrep -P "$p" 2>/dev/null); do kill_tree "$kid" "$sig"; done
    kill "-$sig" "$p" 2>/dev/null
    return 0
}

watch_stop() {
    WATCH_STOPPING=yes
    [ -n "$WATCH_CHILD_PID" ] || return 0
    kill_tree "$WATCH_CHILD_PID" TERM
    # ⚠ ONE SHORT GRACE, THEN KILL. wayvncctl in its reconnect loop is what
    # systemd had to SIGKILL after ninety seconds; a stop that waits politely
    # for it is the bug, and there is nothing on a control socket to flush.
    sleep 0.2
    kill_tree "$WATCH_CHILD_PID" KILL
    # ⚠ AND OFF THE JOB TABLE, or the shell announces it on the way out. A shell
    # exiting through this trap with a job still listed prints the whole pipeline
    # back as a "Done …" block — eight lines of the watcher's own source in the
    # journal, once per stop, saying nothing.
    disown -a 2>/dev/null || true
    return 0
}

watcher_main() {
    trap watch_stop TERM INT HUP
    watch_clients
}

cmd_run() {
    have wayvnc || die "wayvnc is not installed"
    local sock
    sock=$(wait_for_session) ||
        die "no Wayland session after ${SESSION_WAIT}s — nothing to share yet"
    export WAYLAND_DISPLAY="$sock"
    wait_for_output "$sock" ||
        die "the desktop session ended while waiting for a screen"

    ensure_credentials
    write_wayvnc_config

    # ⚠ BACKGROUNDED, THEN exec. The watcher has to outlive this shell and die
    # with the unit; systemd's cgroup takes care of the second, and exec'ing
    # wayvnc as the main process takes care of the first — a wrapper that
    # stayed in the middle would make `systemctl --user status` report on a
    # shell rather than on the server.
    # ⚠ watcher_main, NOT watch_clients: the wrapper is what installs the TERM
    # trap, and it installs it in THIS background subshell rather than in the
    # caller — which is what lets the suite call watch_clients directly without
    # having its own cleanup trap replaced.
    # ⛔ STARTED ON THE RIGHT SCREEN, because it cannot be moved there later —
    # see ensure_output(). Left to itself wayvnc takes the first output it is
    # told about, which since synui 610 is the virtual display.
    local start
    start=$(startup_output) || start=
    printf '%s\n' "$start" > "$BOUND" 2>/dev/null
    watcher_main &
    # ⛔ THE LOCKOUT GOES IN WITH PAM. wayvnc's own PAM policy counts nothing
    # (cmd_auth), so with PAM sign-in on, wayvnc runs with the guard in front
    # of pam_authenticate: three wrong passwords lock it for ten minutes. A
    # machine without the guard says so rather than serving PAM unguarded
    # silently.
    if [ "$(setting pam off)" = on ]; then
        if [ -r "$PAMGUARD" ]; then
            LD_PRELOAD="$PAMGUARD${LD_PRELOAD:+:$LD_PRELOAD}" \
            SYN_REMOTE_PAMGUARD_STATE="$PAMGUARD_STATE" \
                exec wayvnc --config="$WAYVNC_CONF" ${start:+"--output=$start"}
        fi
        err "the sign-in lockout is not installed ($PAMGUARD): wrong passwords are not counted"
    fi
    exec wayvnc --config="$WAYVNC_CONF" ${start:+"--output=$start"}
}

# ── Status ────────────────────────────────────────────────

# ⛔ ZERO UNLESS THE SERVER IS ACTUALLY RUNNING, whatever the file says. This
# is read by the bar, and a state file outliving the thing that wrote it would
# leave an indicator claiming somebody is watching this screen over a server
# that is not there — which is worse than no indicator at all, and is the
# failure synui's Recording.qml has a paragraph about avoiding.
#
# ⚠ It narrows the window rather than closing it: a watcher that died under a
# live wayvnc could still over-report until the unit is restarted. The count is
# wayvnc's own (connection_count), so that needs the event stream to break
# while the server survives it.
connections() {
    systemctl --user is-active "$UNIT" >/dev/null 2>&1 || { printf '0'; return; }
    sed -n 's/^connections=//p' "$STATE" 2>/dev/null | tail -1
}

cmd_status() {
    local active enabled n vnc_n stream_n sock stream_active route
    active=$(systemctl --user is-active "$UNIT" 2>/dev/null || true)
    enabled=$(systemctl --user is-enabled "$UNIT" 2>/dev/null || true)
    stream_active=$(systemctl --user is-active "$STREAM_UNIT" 2>/dev/null || true)
    # ⛔ TWO SERVERS, ONE QUESTION. `connections` is how many people are looking
    # at this screen BY ANY ROUTE, because that is what it is read for: the
    # bar's pill is the only thing on the desktop that says somebody is
    # watching, and a stream is every bit as much somebody watching as a VNC
    # viewer is. The split is below it for anything that needs to know which.
    vnc_n=$(connections); vnc_n=${vnc_n:-0}
    stream_n=$(stream_connections); stream_n=${stream_n:-0}
    n=$((vnc_n + stream_n))
    if   [ "$vnc_n" -gt 0 ] && [ "$stream_n" -gt 0 ]; then route=both
    elif [ "$stream_n" -gt 0 ];                       then route=stream
    elif [ "$vnc_n" -gt 0 ];                          then route=vnc
    else                                                   route=none
    fi
    sock=$(wayland_socket)

    if [ "${1:-}" = "--rec" ]; then
        # ⚠ MACHINE-READABLE AND NEVER TRANSLATED — the window matches on these
        # values. First row names the columns, as everywhere else here.
        printf 'field\tvalue\n'
        printf 'running\t%s\n'     "$([ "$active" = active ] && echo yes || echo no)"
        printf 'atlogin\t%s\n'     "$([ "$enabled" = enabled ] && echo yes || echo no)"
        printf 'connections\t%s\n' "$n"
        # ⚠ APPENDED, never inserted. The window and the bar read this record by
        # field NAME, but a row added in the middle still moves every line a
        # reader counted on — and each value here is a short word that would
        # look plausible in the wrong place.
        printf 'vnc_connections\t%s\n'    "$vnc_n"
        printf 'stream_connections\t%s\n' "$stream_n"
        # ⛔ WHICH ROUTE, because `scope` and `port` below describe the VNC
        # listener alone. A streaming host is on the network whatever those
        # say — sunshine has no loopback-only mode — so a reader drawing a
        # sentence from scope for a stream would draw the wrong one.
        printf 'route\t%s\n'              "$route"
        printf 'streaming\t%s\n'          "$([ "$stream_active" = active ] && echo yes || echo no)"
        printf 'stream_port\t%s\n'        "$(stream_port)"
        printf 'address\t%s\n'     "$(bind_address)"
        printf 'port\t%s\n'        "$(bind_port)"
        printf 'scope\t%s\n'       "$([ "$(bind_address)" = 127.0.0.1 ] && echo local || echo lan)"
        printf 'auth\t%s\n'        "$([ "$(setting pam off)" = on ] && echo pam || echo password)"
        # ⚠ BOTH, because they answer different questions: what was asked for,
        # and what is on screen right now. They disagree exactly when wayvnc has
        # switched heads under a viewer, which is the failure this row exists for.
        printf 'output\t%s\n'      "$(setting output auto)"
        printf 'capturing\t%s\n'   "$(wayvnc_outputs 2>/dev/null | awk '$2=="yes"{print $1; exit}')"
        printf 'session\t%s\n'     "$([ -n "$sock" ] && echo yes || echo no)"
        printf 'wayvnc\t%s\n'      "$(have wayvnc && echo yes || echo no)"
        return 0
    fi

    printf '%s\n' "SynapseOS remote desktop"
    note "Server        $([ "$active" = active ] && echo 'running' || echo 'stopped')"
    note "At login      $([ "$enabled" = enabled ] && echo 'yes' || echo 'no')"
    note "Listening on  $(bind_address):$(bind_port)$([ "$(bind_address)" = 127.0.0.1 ] && echo '   (this machine only)' || echo '   (reachable from the LAN)')"
    note "Sign in with  $([ "$(setting pam off)" = on ] && echo 'your account password (PAM)' || echo "syn-remote password")"
    [ "$vnc_n" -gt 0 ] && note "Connected     $vnc_n"
    note "Waking it     $PROG wakeable"
    # The other way in, said here because this is the command people run to ask
    # what this machine is doing — and a stream nobody mentioned is the same
    # surprise this package's own indicator exists to prevent.
    if [ "$stream_active" = active ]; then
        note ""
        note "Streaming     running on port $(stream_port)$([ "$stream_n" -gt 0 ] && printf ', %s connected' "$stream_n")"
        note "              $PROG stream status"
    fi
    have wayvnc || note "⚠ wayvnc is not installed — nothing can serve."
    [ -n "$sock" ] || note "⚠ No desktop session yet. Nothing exists to share until somebody logs in."
    return 0
}

cmd_address() {
    local a p
    a=$(bind_address); p=$(bind_port)
    if [ "$a" = 127.0.0.1 ]; then
        printf 'This machine only. From somewhere else, tunnel it:\n\n'
        printf '  ssh -N -L %s:localhost:%s %s@%s\n\n' "$p" "$p" "${USER:-$(id -un)}" "$(hostname 2>/dev/null || echo this-machine)"
        printf 'then point a VNC viewer at localhost:%s.\n' "$p"
        printf '\nTo listen on the network instead:  %s listen lan\n' "$PROG"
    else
        printf 'Point a VNC viewer at:\n\n'
        local ip
        ip=$(ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)
        printf '  %s:%s\n' "${ip:-$(hostname 2>/dev/null || echo this-machine)}" "$p"
    fi
}

# ── Switching it on ───────────────────────────────────────

cmd_on() {
    have wayvnc || die "wayvnc is not installed — install it and try again"
    ensure_credentials
    write_wayvnc_config
    systemctl --user enable --now "$UNIT" >/dev/null 2>&1 ||
        die "could not start $UNIT — see: systemctl --user status $UNIT"
    printf 'Remote desktop is on, and will start with every login.\n\n'
    cmd_address
}

cmd_off() {
    systemctl --user disable --now "$UNIT" >/dev/null 2>&1
    rm -f "$STATE"
    printf 'Remote desktop is off.\n'
}

cmd_start() { systemctl --user start "$UNIT" || die "could not start $UNIT"; }
cmd_stop()  { systemctl --user stop  "$UNIT"; rm -f "$STATE"; }

# ── Where it listens ──────────────────────────────────────

cmd_listen() {
    case "${1:-}" in
        local)
            set_setting address 127.0.0.1
            printf 'Listening on this machine only. Reach it over an SSH tunnel:\n\n'
            cmd_address ;;
        lan)
            # ⚠ SAID OUT LOUD, because synnet's default-drop input chain reads
            # like protection and is not, for this: it accepts everything from
            # 10/8, 172.16/12 and 192.168/16. Binding here really does mean
            # every device on the network can reach the port.
            set_setting address 0.0.0.0
            printf 'Listening on the network.\n\n'
            note "Everything on this LAN can now reach port $(bind_port)."
            note "synnet's firewall accepts private-range sources by design, so"
            note "there is no second door to unlock — the TLS certificate and"
            note "the password are what stand between the LAN and this desktop."
            printf '\n'
            cmd_address ;;
        ""|status) printf '%s\n' "$([ "$(bind_address)" = 127.0.0.1 ] && echo local || echo lan)" ;;
        *) die "listen takes 'local' or 'lan'" ;;
    esac
    if systemctl --user is-active "$UNIT" >/dev/null 2>&1; then
        write_wayvnc_config
        systemctl --user restart "$UNIT" >/dev/null 2>&1
    fi
}

cmd_port() {
    case "${1:-}" in
        "") bind_port; return 0 ;;
        *[!0-9]*|"") die "a port is a number" ;;
    esac
    [ "$1" -ge 1 ] && [ "$1" -le 65535 ] || die "a port is 1-65535"
    set_setting port "$1"
    if systemctl --user is-active "$UNIT" >/dev/null 2>&1; then
        write_wayvnc_config
        systemctl --user restart "$UNIT" >/dev/null 2>&1
    fi
    printf 'Listening on port %s.\n' "$1"
}

# ── Who may connect ───────────────────────────────────────

cmd_password() {
    case "${1:-}" in
        new)
            set_setting password ""
            ensure_credentials
            write_wayvnc_config
            systemctl --user is-active "$UNIT" >/dev/null 2>&1 &&
                systemctl --user restart "$UNIT" >/dev/null 2>&1
            printf '%s\n' "$(setting password "")" ;;
        "")
            ensure_credentials
            printf '%s\n' "$(setting password "")" ;;
        *)
            set_setting password "$1"
            write_wayvnc_config
            systemctl --user is-active "$UNIT" >/dev/null 2>&1 &&
                systemctl --user restart "$UNIT" >/dev/null 2>&1
            printf 'Password set.\n' ;;
    esac
}

cmd_auth() {
    case "${1:-}" in
        pam)
            # ⛔ WAYVNC'S OWN POLICY COUNTS NOTHING. /etc/pam.d/wayvnc (the
            # wayvnc package's) is pam_unix alone. Its deny=3 and unlock_time
            # are pam_tally2's options, gone from Linux-PAM since 1.5: pam_unix
            # logs "unrecognized option" for both and ignores them, and its
            # nodelay drops the failure delay too. pam_faillock cannot be added
            # either — wayvnc runs as the user, and the tally is root's, in
            # /run/faillock — and the file is replaced on every wayvnc upgrade.
            # So the lockout is syn-remote's own: `run` preloads
            # syn-remote-pamguard.c into wayvnc. Without it, this says there
            # is none.
            [ -r "$WAYVNC_PAM" ] ||
                die "wayvnc ships no PAM policy on this machine"
            set_setting pam on
            printf 'Sign in with your own account password.\n'
            if [ -r "$PAMGUARD" ]; then
                printf 'Three wrong passwords lock this sign-in for 10 minutes.\n'
            else
                printf 'This sign-in has no lockout: wrong passwords are neither counted nor delayed.\n'
            fi ;;
        password)
            set_setting pam off
            ensure_credentials
            printf 'Sign in with the generated password: %s password\n' "$PROG" ;;
        ""|status) [ "$(setting pam off)" = on ] && echo pam || echo password ;;
        *) die "auth takes 'pam' or 'password'" ;;
    esac
    if systemctl --user is-active "$UNIT" >/dev/null 2>&1; then
        write_wayvnc_config
        systemctl --user restart "$UNIT" >/dev/null 2>&1
    fi
}

# ── The names the certificate answers to ──────────────────

# Re-issue if anything above changed, put it in wayvnc's config, and restart a
# running server so it is serving the certificate that was just made rather
# than the one it started with.
# ⚠ SAYS NOTHING ITSELF. ensure_credentials already explains a re-issue, and
# telling somebody twice that their clients must re-trust reads as two events.
reissue() {
    ensure_credentials
    write_wayvnc_config
    if systemctl --user is-active "$UNIT" >/dev/null 2>&1; then
        systemctl --user restart "$UNIT" >/dev/null 2>&1
    fi
    return 0
}

cmd_names() {
    local action=${1:-} name=${2:-}
    case "$action" in
        ""|list)
            local have
            have=$(extra_sans)
            if [ -n "$have" ]; then
                printf 'The certificate also vouches for:\n\n'
                printf '%s\n' "$have" | sed 's/^/  /'
                printf '\n'
            else
                printf 'The certificate vouches for this machine'"'"'s own addresses only.\n\n'
            fi
            note "Always included: $(uname -n 2>/dev/null || echo synapse), localhost,"
            note "and every address this machine holds."
            # ⛔ SAID EVERY TIME, because the failure it prevents is silent and
            # looks like a firewall. A viewer validates against what it DIALLED,
            # so an address this machine cannot see — a public IP in front of a
            # port forward, a dynamic-DNS name — is not in there and cannot be.
            note ""
            note "An address reached through a port forward, or a dynamic-DNS name,"
            note "is NOT one of those and has to be named here:"
            note "  $PROG names add myhouse.duckdns.org"
            ;;
        add)
            valid_san "$name" ||
                die "a name is letters, digits, dot, colon, dash or underscore"
            if extra_sans | grep -qxF "$name"; then
                note "$name is already in the list."
            else
                local cur
                cur=$(setting names "")
                set_setting names "${cur:+$cur,}$name" ||
                    die "could not save the name"
            fi
            # ⚠ UNCONDITIONALLY, even when the name was already saved. A setting
            # that is stored and a certificate that carries it are two facts, and
            # repairing the second here is what stops `names` reporting a name
            # that nothing vouches for.
            reissue
            printf 'The certificate now vouches for %s.\n' "$name"
            ;;
        remove|rm)
            valid_san "$name" || die "no such name"
            extra_sans | grep -qxF "$name" ||
                die "'$name' is not one of the added names"
            local kept
            kept=$(extra_sans | grep -vxF "$name" | paste -sd, -)
            set_setting names "$kept" || die "could not save the change"
            # ⛔ FORCED. Removing a name means the certificate must stop vouching
            # for it, and nothing else here would notice: the re-issue check asks
            # whether every WANTED name is present, and a name that is no longer
            # wanted is still present quite happily.
            rm -f "$CERT" "$KEY"
            reissue
            printf 'The certificate no longer vouches for %s.\n' "$name"
            ;;
        *)  die "names takes nothing, 'add <name>' or 'remove <name>'" ;;
    esac
}

# ── Being woken ───────────────────────────────────────────
#
# The last gap in "reach this desktop from somewhere else": a machine that is
# asleep answers nothing at all. Wake-on-LAN closes it — the network card stays
# powered and watches for one magic packet — but it is off by default on most
# cards and there is no obvious place to switch it on.
#
# ⚠ TWO MECHANISMS, TWO JOBS, AND NOT A CHOICE BETWEEN THEM.
#   NetworkManager REMEMBERS: `802-3-ethernet.wake-on-lan` is re-applied every
#   time the connection is activated, which is what survives a reboot, a cable
#   replug and a driver that resets the flag on link-down.
#   The helper APPLIES: it sets the flag on the live interface now, without
#   activating anything — because activating the connection you are reaching
#   this machine over drops the link underneath you.
# Setting only the first leaves the machine unwakeable until its next reboot;
# setting only the second loses it AT that reboot.
WOL_HELPER="${SYN_REMOTE_WOL_HELPER:-/usr/lib/syn-remote/syn-remote-wol}"
# ⚠ A TEST SEAM, and it redirects a WRITE — so it is named after the tool it
# stands in for and is never used on a path that escalates. Neither the helper
# nor nmcli is run through pkexec by the suite: the suite runs the wrapper's
# own logic against stand-ins and asserts the live connection is untouched.
NMCLI="${SYN_REMOTE_NMCLI:-nmcli}"
# ⚠ A TEST SEAM FOR A READ ONLY, and the same trick synui's lid test uses for
# /sys/class/power_supply: which interface a magic packet would arrive on is a
# decision made by walking sysfs, and a decision that picks `docker0` is a
# switch that arms the wrong card and reports success. It is reachable in a
# fixture; the shipped default is the real one.
NET_DIR="${SYN_REMOTE_NET_DIR:-/sys/class/net}"

# The interface a magic packet would arrive on: wired, and carrying a link.
#
# ⛔ WIRED ONLY, said out loud rather than quietly skipped. Wi-Fi wake
# (WoWLAN) needs the card to stay associated through suspend, and on the cards
# in these machines it does not — offering the switch for a wlan device would
# be offering something that cannot work.
wired_iface() {
    local d
    for d in "$NET_DIR"/*; do
        [ -e "$d/device" ] || continue          # skip lo, bridges, veth, docker0
        [ -e "$d/wireless" ] && continue
        [ -e "$d/phy80211" ] && continue
        # DEVTYPE is set for bridges, vlans and bonds, which have a `device`
        # link of their own on some kernels; a plain NIC has none.
        grep -q '^DEVTYPE=' "$d/uevent" 2>/dev/null && continue
        [ "$(cat "$d/carrier" 2>/dev/null)" = 1 ] || continue
        printf '%s' "${d##*/}"
        return 0
    done
    return 1
}

# `field<TAB>value` from the helper, escalating ONCE if the kernel says the
# read needs privilege — which it does for everybody but root, because the same
# ioctl can return a SecureOn password.
#
# ⚠ ON THE EXIT CODE, NOT ON `id -u`. Asking "am I root" is asking the wrong
# question: the answer that matters is whether the ioctl was refused, and a
# test rig, a container or a machine with the capability granted gets through
# without a polkit round trip it does not need.
wol_query() {   # wol_query <iface>
    local out rc
    out=$("$WOL_HELPER" get "$1" 2>/dev/null); rc=$?
    if [ "$rc" -eq 77 ] && have pkexec; then
        out=$(pkexec "$WOL_HELPER" get "$1" 2>/dev/null); rc=$?
    fi
    [ "$rc" -eq 0 ] || return "$rc"
    printf '%s\n' "$out"
}

wol_apply() {   # wol_apply <iface> on|off
    local rc
    "$WOL_HELPER" set "$1" "$2" >/dev/null 2>&1; rc=$?
    if [ "$rc" -eq 77 ] && have pkexec; then
        pkexec "$WOL_HELPER" set "$1" "$2" >/dev/null 2>&1; rc=$?
    fi
    return "$rc"
}

# The NetworkManager connection carrying an interface, if NM is what manages it.
nm_connection() {   # nm_connection <iface>
    have "$NMCLI" || return 1
    "$NMCLI" -t -f NAME,DEVICE connection show --active 2>/dev/null |
        awk -F: -v d="$1" '$2==d {print $1; found=1; exit} END {exit !found}'
}

# What NM will re-apply at the next activation: magic, none, or default
# (= "leave whatever the driver came up with", which is a coin toss).
nm_wol_setting() {   # nm_wol_setting <connection>
    have "$NMCLI" || return 1
    "$NMCLI" -t -f 802-3-ethernet.wake-on-lan connection show "$1" 2>/dev/null |
        sed 's/^[^:]*://'
}

cmd_output() {
    local v=${1:-}
    if [ -z "$v" ]; then
        printf 'serving   %s\n' "$(setting output auto)"
        printf 'on screen %s\n' "$(wayvnc_outputs 2>/dev/null | awk '$2=="yes"{print $1; exit}')"
        printf '\nEvery screen this machine has:\n'
        wayvnc_outputs 2>/dev/null | while read -r n c; do
            printf '  %-12s %s\n' "$n" "$([ "$c" = yes ] && echo '(being served)')"
        done
        printf '\nServe one of them:  %s output <name>\n' "$PROG"
        printf 'Or follow the primary screen:  %s output auto\n' "$PROG"
        return 0
    fi
    # ⛔ VALIDATED AGAINST THE MACHINE, not just for shape. A name with a typo
    # in it would be written down, silently match nothing for ever, and leave
    # the choice to wayvnc -- which is the behaviour this setting exists to stop.
    if [ "$v" != auto ] && ! wayvnc_outputs 2>/dev/null | awk -v w="$v" '$1==w{f=1} END{exit !f}'; then
        err "this machine has no screen called '$v'"
        wayvnc_outputs 2>/dev/null | while read -r n _; do note "  $n"; done
        return 1
    fi
    set_setting output "$v" || die "could not save the setting"
    ensure_output
    printf '%s\n' "$([ "$v" = auto ] && echo 'Serving the primary screen.' || echo "Serving $v.")"
}

cmd_wakeable() {
    local iface con want=${1:-status}
    case "$want" in on|off|status|--rec|"") ;; *) die "wakeable takes 'on', 'off' or nothing" ;; esac
    [ -n "$want" ] || want=status
    [ "$want" = --rec ] && want=status

    iface=$(wired_iface) || die "no wired network interface with a link — a magic packet has nowhere to arrive"
    con=$(nm_connection "$iface" || true)

    if [ "$want" != status ]; then
        local on=off; [ "$want" = on ] && on=on
        # ⛔ THE LIVE FLAG FIRST. If the card cannot do magic packets at all,
        # the helper says so and exits 2, and nothing has been written to a
        # NetworkManager profile that would claim otherwise for ever.
        local rc; wol_apply "$iface" "$on"; rc=$?
        case "$rc" in
            0)  ;;
            2)   die "$iface cannot be woken by a magic packet — the card does not support it" ;;
            77)  die "not allowed to change it from here — this needs a session at the machine itself" ;;
            # ⛔ NAMED, because this is what a half-installed package looks like
            # from here and "could not change the flag" would send somebody to
            # look at their network card.
            127) die "the helper is missing: $WOL_HELPER — reinstall syn-remote" ;;
            *)   die "could not change the wake flag on $iface" ;;
        esac
        if [ -n "$con" ]; then
            "$NMCLI" connection modify "$con" \
                  802-3-ethernet.wake-on-lan "$([ "$on" = on ] && echo magic || echo none)" \
                  >/dev/null 2>&1 ||
                note "⚠ set on $iface now, but NetworkManager would not remember it — it will be lost at the next reboot."
        else
            note "⚠ $iface is not managed by NetworkManager, so this is set until the next reboot only."
        fi
    fi

    # ── What it actually is now, asked rather than assumed ──
    local q supported magic
    q=$(wol_query "$iface" || true)
    supported=$(printf '%s\n' "$q" | awk -F'\t' '$1=="supported"{print $2}')
    magic=$(printf '%s\n' "$q" | awk -F'\t' '$1=="magic"{print $2}')

    if [ "${1:-}" = "--rec" ] || [ "${SYN_REMOTE_REC:-}" = 1 ]; then
        printf 'field\tvalue\n'
        printf 'interface\t%s\n' "$iface"
        printf 'supported\t%s\n' "${supported:-unknown}"
        printf 'armed\t%s\n'     "${magic:-unknown}"
        printf 'remembered\t%s\n' "$(if [ -n "$con" ]; then nm_wol_setting "$con"; else echo none; fi)"
        printf 'mac\t%s\n'       "$(cat "$NET_DIR/$iface/address" 2>/dev/null)"
        return 0
    fi

    case "$magic" in
        yes) printf 'This machine can be woken over the network.\n\n' ;;
        no)  printf 'This machine cannot be woken over the network.\n\n' ;;
        *)   printf 'Cannot tell whether this machine can be woken.\n\n' ;;
    esac
    note "Interface     $iface  ($(cat "$NET_DIR/$iface/address" 2>/dev/null))"
    # ⛔ THREE ANSWERS, NOT TWO. "could not ask" is not "no": a helper that is
    # missing or refused would otherwise be reported as a card that cannot be
    # woken, which is a hardware verdict this has no business reaching.
    note "Card can      $(case "$supported" in
            yes) echo 'wake on a magic packet' ;;
            no)  echo 'not wake on a magic packet' ;;
            *)   echo 'not known — the card could not be asked' ;;
        esac)"
    note "Right now     $(case "$magic" in
            yes) echo 'armed' ;;
            no)  echo 'not armed' ;;
            *)   echo 'not known' ;;
        esac)"
    [ -n "$magic" ] || note "⚠ $WOL_HELPER could not be run, so this is what is remembered, not what is set." 
    # ⚠ REPORTED SEPARATELY FROM "armed", because they disagree in the case
    # that matters: armed now, forgotten at the next boot, which reads as
    # working right up until the reboot nobody connects to it after.
    if [ -n "$con" ]; then
        local remembered; remembered=$(nm_wol_setting "$con")
        note "Next boot     $(case "$remembered" in
                magic) echo 'still armed' ;;
                none)  echo 'not armed' ;;
                *)     echo "whatever the driver decides (NetworkManager: ${remembered:-default})" ;;
            esac)"
    fi
    [ "$magic" = yes ] || { note ""; note "Switch it on:  $PROG wakeable on"; return 0; }

    note ""
    note "From another machine on this network:"
    note "  syn-remote wake <name>          (a saved connection)"
    note "Anything that sends a magic packet to $(cat "$NET_DIR/$iface/address" 2>/dev/null) will do."
    note ""
    # ⛔ SAID EVERY TIME IT IS ON, because these are the two reasons it is
    # armed and still does not work, and neither of them is visible from here.
    note "A magic packet is a broadcast: it does not cross a router, so the"
    note "machine sending it has to be on this network. And a machine that was"
    note "shut down rather than suspended also needs Wake-on-LAN enabled in its"
    note "own firmware setup."
    return 0
}

# ── The other end: connecting OUT ─────────────────────────
#
# Everything above serves THIS machine. Everything below reaches somebody
# else's, because a remote desktop that only answers the door is half a tool —
# and the half that is missing is the one a person uses from the couch.
#
# ⛔ THE VIEWER IS OURS, AND THAT IS NOT NOT-INVENTED-HERE. It is the only way
# a saved password can ever be used. wayvnc authenticates over VeNCrypt — a
# username and a password carried INSIDE the TLS session — and no packaged
# client can be handed either one without a human typing it:
#
#   - TigerVNC's `vncviewer -passwd FILE` is the obfuscated file used by
#     classic VncAuth (RFB security type 2). It is not consulted for VeNCrypt
#     Plain, and vncviewer(1) documents no way to supply a username at all.
#   - gtk-vnc's own gvncviewer builds a dialog in its credential callback.
#
# So a connection manager wrapping either of them would remember a password it
# could never use, and prompt anyway — a padlock drawn on a door that does not
# lock. syn-remote-view is a GtkVncDisplay and a credential callback that
# answers from this file instead of from a dialog, which is about two hundred
# lines and is the entire reason the feature is real.

HOSTS="$CONF_DIR/hosts"
# ⛔ TAB IS AN IFS *WHITESPACE* CHARACTER, so `IFS=$'\t' read` treats a RUN of
# tabs as one separator and an EMPTY FIELD SIMPLY DISAPPEARS — every field
# after it shifts one column left, silently. A connection saved with no user
# name is exactly that record, and it read back with the NEXT column's value in
# the user's place: the TUI showed the wrong password state for such a host
# long before there was a mac column for it to eat.
#
# ⚠ So every record is re-separated onto a NON-whitespace character before it
# is read. US (0x1f) is the ASCII unit separator, it is what the character is
# for, and `add` refuses a value containing a control character — so it cannot
# appear inside a field and be mistaken for the boundary between two.
SEP=$'\x1f'
SECRETS="$CONF_DIR/secrets"
VIEWER=/usr/lib/syn-remote/syn-remote-view
GETCERT=/usr/lib/syn-remote/syn-remote-getcert
# ⛔ ONE PINNED CERTIFICATE PER SAVED CONNECTION, not one trust store. wayvnc's
# certificate is self-signed, so there is no authority to check it against and
# the only meaningful question is "is this the same machine I trusted before".
# A shared store would answer that for the wrong host the moment two machines
# were saved.
PINS="$CONF_DIR/certs"

# ⛔ A NAME IS A KEY IN THREE PLACES — this file, the keyring attribute, and the
# window title — so it is restricted rather than escaped. A tab would split a
# record, a newline would forge one, and a leading dash would be read as an
# option by whatever the name is eventually passed to.
valid_name() {
    case "${1:-}" in
        ""|-*)          return 1 ;;
        *[!A-Za-z0-9._-]*) return 1 ;;
    esac
    return 0
}

hosts_init() {
    mkdir -p "$CONF_DIR" || die "cannot create $CONF_DIR"
    chmod 700 "$CONF_DIR" 2>/dev/null
    [ -e "$HOSTS" ] || { : > "$HOSTS"; }
    chmod 600 "$HOSTS" 2>/dev/null
}

# One record, by name. Prints `host<TAB>port<TAB>user<TAB>mac<TAB>kind` or
# nothing.
#
# ⚠ FIVE FIELDS EVEN FOR A RECORD SAVED WITH THREE. awk prints an absent field
# as empty, so a hosts file written before there was a MAC column — or before
# there was a KIND one — reads back with them empty rather than short, and every
# caller can split into five variables without asking how old the file is.
#
# ⚠ AN EMPTY kind IS `vnc`, which is what every record written before streaming
# existed is. Callers ask host_kind() rather than testing the field, so that
# default lives in exactly one place.
host_record() {
    [ -r "$HOSTS" ] || return 1
    awk -F'\t' -v n="$1" '$1==n {print $2 "\t" $3 "\t" $4 "\t" $5 "\t" $6; found=1; exit}
                          END {exit !found}' "$HOSTS"
}

host_kind() {   # host_kind <kind-field> -> vnc|stream
    case "${1:-}" in stream) printf 'stream' ;; *) printf 'vnc' ;; esac
}

# ── The magic packet ──────────────────────────────────────

# ⛔ SIX PAIRS OF HEX, and nothing else, because this string is expanded into
# the packet a machine is woken with and is read back out of a file that a
# person edits. Both separators are accepted because both are what gets pasted:
# `ip link` prints colons, a router's DHCP table often prints dashes.
valid_mac() {
    case "${1:-}" in
        [0-9A-Fa-f][0-9A-Fa-f]:[0-9A-Fa-f][0-9A-Fa-f]:[0-9A-Fa-f][0-9A-Fa-f]:[0-9A-Fa-f][0-9A-Fa-f]:[0-9A-Fa-f][0-9A-Fa-f]:[0-9A-Fa-f][0-9A-Fa-f]) return 0 ;;
        [0-9A-Fa-f][0-9A-Fa-f]-[0-9A-Fa-f][0-9A-Fa-f]-[0-9A-Fa-f][0-9A-Fa-f]-[0-9A-Fa-f][0-9A-Fa-f]-[0-9A-Fa-f][0-9A-Fa-f]-[0-9A-Fa-f][0-9A-Fa-f]) return 0 ;;
    esac
    return 1
}

# The hardware address a name or an address currently answers from, out of the
# neighbour table — so `add` can fill the column in while the machine is still
# awake, which is the only moment it can be learned at all.
#
# ⚠ A PING FIRST. The neighbour table only holds what this machine has recently
# talked to, so a host that has just been named to us is usually not in it; one
# packet puts it there. A failure is not an error — a machine that is already
# asleep, or behind a router, simply has no entry to learn, and `add` says so
# rather than refusing to save the connection.
mac_of_host() {   # mac_of_host <host>
    have ip || return 1
    local ip4
    ip4=$(getent ahostsv4 "$1" 2>/dev/null | awk 'NR==1{print $1}')
    [ -n "$ip4" ] || return 1
    have ping && ping -c1 -W1 -n "$ip4" >/dev/null 2>&1
    ip neigh show "$ip4" 2>/dev/null |
        awk '{for (i=1;i<NF;i++) if ($i=="lladdr") {print $(i+1); found=1; exit}}
             END {exit !found}'
}

# ⚠ python3, WHICH IS ALREADY A DEPENDENCY (it is the certificate fetcher), and
# not a new one: bash cannot send this. A magic packet goes to the BROADCAST
# address, and a socket has to have SO_BROADCAST set before the kernel will let
# it — which `/dev/udp` gives no way to do. There is no wakeonlan package in the
# dependency list for the same reason there is no ethtool in it.
#
# ⛔ SENT TWICE, to the broadcast address AND to the host's own address. The
# first is what reaches a sleeping machine; the second is what reaches one whose
# address the switch still remembers, on a network where broadcast is filtered.
# Neither is reliable alone and both are one UDP datagram.
magic_packet() {   # magic_packet <mac> [host]
    have python3 || { err "python3 is missing — nothing here can send a magic packet"; return 1; }
    python3 - "$1" "${2:-}" <<'PY'
import socket, sys

mac = sys.argv[1].replace(":", "").replace("-", "")
host = sys.argv[2] if len(sys.argv) > 2 else ""
packet = b"\xff" * 6 + bytes.fromhex(mac) * 16

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sent = 0
# Port 9 (discard) and port 7 (echo) are both conventional for this; a card
# watching for a magic packet does not care which, and some home routers
# forward only one of them.
for dest in filter(None, ["255.255.255.255", host]):
    for port in (9, 7):
        try:
            s.sendto(packet, (dest, port))
            sent += 1
        except OSError:
            pass
sys.exit(0 if sent else 1)
PY
}

# ── Where a password lives ────────────────────────────────
#
# ⛔ NEVER BRANCH ON secret-tool's EXIT STATUS. With no keyring daemon running
# it prints "The name is not activatable" to stderr and EXITS 0 — measured on
# this desktop, which has secret-tool installed and no daemon started. For a
# credential store that is the worst failure available: telling somebody their
# password is saved when there is no password anywhere. So every write is read
# back and compared byte for byte, and the answer to "where is it" is whichever
# store actually produced the bytes.
#
# ⚠ AND THE FALLBACK IS A FILE, DELIBERATELY. A keyring-only store would make
# this feature do nothing at all on a machine with no keyring daemon — which is
# the default SynapseOS install. The file is 0600 inside a 0700 directory,
# exactly where this package already keeps the SERVER's password, and it is
# base64 so a password containing a tab or a newline survives the round trip.
# ⛔ base64 IS NOT ENCRYPTION and nothing here pretends otherwise: `hosts` names
# the store for every entry, so a person can see which of their passwords is in
# a keyring and which is in a file on disk.
secret_keyring_get() {
    have secret-tool || return 1
    secret-tool lookup service syn-remote host "$1" 2>/dev/null
}

secret_file_get() {
    [ -r "$SECRETS" ] || return 1
    local b64
    b64=$(awk -F'\t' -v n="$1" '$1==n {print $2; exit}' "$SECRETS")
    [ -n "$b64" ] || return 1
    printf '%s' "$b64" | base64 -d 2>/dev/null
}

# keyring | file | none
secret_where() {
    [ -n "$(secret_keyring_get "$1")" ] && { printf 'keyring'; return 0; }
    [ -n "$(secret_file_get    "$1")" ] && { printf 'file';    return 0; }
    printf 'none'
}

secret_get() {
    local v
    v=$(secret_keyring_get "$1"); [ -n "$v" ] && { printf '%s' "$v"; return 0; }
    v=$(secret_file_get    "$1"); [ -n "$v" ] && { printf '%s' "$v"; return 0; }
    return 1
}

secret_file_put() {   # secret_file_put <name> <password>
    hosts_init
    local tmp="$SECRETS.new"
    { grep -v "^$1	" "$SECRETS" 2>/dev/null || true
      printf '%s\t%s\n' "$1" "$(printf '%s' "$2" | base64 -w0)"
    } > "$tmp" || return 1
    # ⛔ BEFORE THE RENAME, AND ON EVERY WRITE — the same rule set_setting
    # learned the hard way. chmod'ing once at creation is undone by the next
    # write through a fresh temporary.
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$SECRETS"
}

secret_put() {   # secret_put <name> <password>; prints where it landed
    if have secret-tool; then
        printf '%s' "$2" | secret-tool store --label="syn-remote: $1" \
            service syn-remote host "$1" >/dev/null 2>&1
        # THE READ-BACK. Not the exit status — see the block comment above.
        if [ "$(secret_keyring_get "$1")" = "$2" ]; then
            # Any older copy on disk is now a stale second answer to the same
            # question, and the one that would be found first if the keyring
            # were ever locked. Removed rather than left to disagree.
            secret_file_clear "$1"
            printf 'keyring'; return 0
        fi
    fi
    secret_file_put "$1" "$2" || return 1
    printf 'file'
}

secret_file_clear() {
    [ -r "$SECRETS" ] || return 0
    local tmp="$SECRETS.new"
    grep -v "^$1	" "$SECRETS" 2>/dev/null > "$tmp"
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$SECRETS"
}

secret_clear() {
    have secret-tool && secret-tool clear service syn-remote host "$1" >/dev/null 2>&1
    secret_file_clear "$1"
}

# ── The saved connections ─────────────────────────────────

cmd_hosts() {
    hosts_init
    if [ "${1:-}" = "--tsv" ]; then
        # ⚠ MACHINE-READABLE AND NEVER TRANSLATED — the window and the TUI both
        # match on these values. First row names the columns, as everywhere
        # else here.
        # ⚠ mac is APPENDED, not inserted. The window and the TUI both index
        # these columns by position, and a column added in the middle would
        # silently shift every one after it — a saved password reading as a
        # port number, in a build where nothing failed.
        printf 'name\thost\tport\tuser\tsecret\tpinned\tmac\tkind\n'
        while IFS="$SEP" read -r n h p u m k; do
            [ -n "$n" ] || continue
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$n" "$h" "$p" "$u" \
                   "$(secret_where "$n")" \
                   "$([ -s "$(pin_path "$n")" ] && echo yes || echo no)" \
                   "$m" "$(host_kind "$k")"
        done < <(tr '\t' "$SEP" < "$HOSTS")
        return 0
    fi

    if [ ! -s "$HOSTS" ]; then
        printf 'No saved connections.\n\n'
        note "Add one:  $PROG add <name> <host>[:port] [user]"
        return 0
    fi
    printf 'Saved connections\n'
    while IFS="$SEP" read -r n h p u m k; do
        [ -n "$n" ] || continue
        local where kind; where=$(secret_where "$n"); kind=$(host_kind "$k")
        note "$(printf '%-16s %s:%s%s  [%s%s]' "$n" "$h" "$p" \
                 "$([ -n "$u" ] && printf ' as %s' "$u")" \
                 "$(if [ "$kind" = stream ]; then
                        # ⚠ NO PAIRING STATE CLAIMED. Whether Moonlight is
                        # paired with a host is Moonlight's own record, kept in
                        # its config and forgettable from the host's web
                        # interface — a flag written here would be a second
                        # answer to a question we are not the owner of, and it
                        # would go stale the first time either end forgot.
                        echo 'stream'
                    else
                        case $where in
                            keyring) echo 'password in the keyring' ;;
                            file)    echo 'password in a file on disk' ;;
                            *)       echo 'no password saved' ;;
                        esac
                    fi)" \
                 "$([ -n "$m" ] && printf ', can be woken')")"
    done < <(tr '\t' "$SEP" < "$HOSTS")
}

cmd_add() {
    # --mac is pulled out first so it can be written anywhere in the line, and
    # the positional arguments keep the shape they have always had.
    local args=() mac="" kind=vnc
    while [ $# -gt 0 ]; do
        case "$1" in
            --mac) mac=${2:-}; shift 2 || true ;;
            # A machine running SynapseOS streaming, or any other Sunshine /
            # GameStream host — Moonlight opens it, not the VNC viewer.
            --stream) kind=stream; shift ;;
            --vnc)    kind=vnc;    shift ;;
            *)     args+=("$1"); shift ;;
        esac
    done
    set -- "${args[@]+"${args[@]}"}"

    local name=${1:-} target=${2:-} user=${3:-}
    valid_name "$name" || die "a name is letters, digits, dot, dash or underscore"
    [ -n "$target" ] || die "usage: $PROG add <name> <host>[:port] [user] [--mac <address>] [--stream]"
    [ -z "$mac" ] || valid_mac "$mac" || die "a hardware address is six pairs of hex, like bc:fc:e7:e8:fd:e3"

    local host port
    # ⚠ THE DEFAULT PORT FOLLOWS THE KIND. 5900 is VNC's; a streaming host is
    # reached on sunshine's base port, and a stream saved at 5900 fails with a
    # connection error that says nothing about the real mistake.
    local defport=$DEFAULT_PORT
    [ "$kind" = stream ] && defport=$DEFAULT_STREAM_PORT
    case "$target" in
        *:*) host=${target%:*}; port=${target##*:} ;;
        *)   host=$target;      port=$defport ;;
    esac
    [ -n "$host" ] || die "no host in '$target'"
    case "$port" in *[!0-9]*|"") die "a port is a number" ;; esac
    [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "a port is 1-65535"
    # ⛔ EVERY CONTROL CHARACTER, not just tab and newline. These fields are
    # written into a separated record and read back on a separator of their
    # own, so any one of them could forge a field boundary.
    case "$host$user" in *[[:cntrl:]]*) die "a host or user cannot contain a control character" ;; esac

    # Learned rather than asked for, and only when it was not given: the
    # machine being saved is nearly always awake at the moment somebody saves
    # it, and that is the only moment its hardware address can be read off the
    # network. Asking a person to find it is asking them to give up.
    local learned=no
    if [ -z "$mac" ]; then
        mac=$(mac_of_host "$host" 2>/dev/null || true)
        valid_mac "$mac" || mac=""
        [ -n "$mac" ] && learned=yes
    fi

    hosts_init
    local tmp="$HOSTS.new"
    { grep -v "^$name	" "$HOSTS" 2>/dev/null || true
      printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$name" "$host" "$port" "$user" "$mac" "$kind"
    } > "$tmp" || die "could not write $HOSTS"
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$HOSTS"

    printf 'Saved %s as %s:%s%s.\n' "$name" "$host" "$port" \
        "$([ "$kind" = stream ] && printf ' — a streaming host')"
    if [ "$kind" = stream ]; then
        # Pairing, not a password: a Moonlight client is trusted by the host
        # once and then remembered, and there is nothing here to type in later.
        note "Pair with it:           $PROG trust $name"
        note "Open it:                $PROG connect $name"
    else
        note "Remember its password:  $PROG saved $name set"
        note "Open it:                $PROG connect $name"
    fi
    if [ -n "$mac" ]; then
        note "Wake it when asleep:    $PROG wake $name$([ "$learned" = yes ] && printf '   (%s, read off the network)' "$mac")"
    else
        # ⚠ NOT AN ERROR, and not silent either. Everything else about the
        # connection works; the one thing that will not is waking it, and the
        # moment to say so is now rather than at midnight from a hotel.
        note ""
        note "Its hardware address could not be read, so $PROG cannot wake it."
        note "On that machine:  syn-remote wakeable   — then:  $PROG add $name $target --mac <address>"
    fi
}

# Is anything answering on that port yet?
#
# ⚠ bash's own /dev/tcp, so there is no nc/netcat dependency and no difference
# between the three incompatible netcats a distribution might have installed.
port_open() {   # port_open <host> <port>
    timeout 2 bash -c ": >/dev/tcp/$1/$2" 2>/dev/null
}

# ⛔ A WAKE IS NOT A REQUEST THAT ANSWERS. Nothing comes back from a magic
# packet — not an acknowledgement, not an error — so the only way to know it
# worked is to watch the port the machine will start answering on. Without this
# wait, `connect` would fire the packet and hand a sleeping machine to the
# viewer, which would fail with a connection error and no hint that a wake was
# even attempted.
wait_for_port() {   # wait_for_port <host> <port> <seconds>
    local waited=0
    while [ "$waited" -lt "$3" ]; do
        port_open "$1" "$2" && return 0
        sleep 1
        waited=$((waited + 1))
    done
    return 1
}

# ⚠ ONE PLACE, BECAUSE BOTH VERBS NEED IT. `connect` used to skip waking
# entirely when the saved record had no hardware address, while `wake` learned
# one and then woke — so a connection saved without a MAC could be woken or
# opened but never both in one command, and the way through was to run `wake`
# first and `connect` after. That is the whole of "it does one or the other".
host_learn_mac() {   # host_learn_mac <name> <host>  — prints the address it saved
    local mac
    mac=$(mac_of_host "$2" 2>/dev/null || true)
    valid_mac "$mac" || return 1
    host_set_mac "$1" "$mac"
    printf '%s' "$mac"
}

# ⛔ AN OPEN PORT IS NOT A DESKTOP. A machine coming out of suspend accepts TCP
# on 5900 before wayvnc has a session, an output or a frame to give — so a
# connect that races the wake hands the viewer a server that is listening and
# has nothing to draw, which is the grey rectangle. wayvnc greets with
# "RFB 003.00x" only once it is really serving, so the banner is the readiness
# signal and the accept is not.
#
# ⚠ The probe is a real connection, and that is deliberate: it is what makes
# the server turn its outputs back on (see watch_clients) a moment before the
# viewer attaches, rather than the viewer being the first thing to ask a
# blanked screen for a frame.
rfb_ready() {   # rfb_ready <host> <port>
    have python3 || { port_open "$1" "$2"; return; }
    python3 - "$1" "$2" <<'RFB'
import socket, sys
try:
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=3)
    s.settimeout(3)
    banner = s.recv(12)
    s.close()
except OSError:
    sys.exit(1)
sys.exit(0 if banner.startswith(b"RFB ") else 1)
RFB
}

# ⛔ AT MOST TWO PROBES, EVER, AND NEVER A STREAM OF THEM. Each probe is a real
# RFB session on the machine being reached: wayvnc accepts it, sets it up and
# logs it, and it ends without authenticating. It never reaches PAM, so it
# never counts toward the sign-in lockout — but a poll loop at one probe a
# second is forty-five sessions in somebody's log for one connect. Two is
# enough: the second one is what catches a compositor that was still bringing
# its outputs back.
#
# ⚠ It answers "ready or not" and the caller carries on either way — a machine
# that is answering is worth handing to the viewer even if it has not greeted
# yet, because the viewer's own error is a better one to end on than ours.
READY_PROBES=${SYN_REMOTE_READY_PROBES:-2}

wait_for_rfb() {   # wait_for_rfb <host> <port> <seconds>
    local budget=$3 tries=$READY_PROBES n=0
    [ "$budget" -gt 0 ] || return 1
    while [ "$n" -lt "$tries" ]; do
        rfb_ready "$1" "$2" && return 0
        n=$((n + 1))
        [ "$n" -lt "$tries" ] || break
        # Spread the second probe across the budget rather than retrying at
        # once: what it is waiting for is a compositor finishing, not a socket.
        sleep "$(( budget > 1 ? budget / tries : 1 ))"
    done
    return 1
}

cmd_wake() {
    local name=${1:-}
    valid_name "$name" || die "usage: $PROG wake <name>"
    local rec; rec=$(host_record "$name") || die "no saved connection called '$name'"
    local host port user mac
    IFS="$SEP" read -r host port user mac <<< "${rec//$'\t'/$SEP}"

    if [ -z "$mac" ]; then
        # Worth one attempt: a machine that is awake can still be learned from,
        # and then the column is filled in for the next time it is not.
        mac=$(host_learn_mac "$name" "$host" || true)
        if [ -n "$mac" ]; then
            note "Learned its hardware address: $mac"
        else
            err "$name has no hardware address saved, so there is nothing to send a packet to"
            die "add it with:  $PROG add $name $host:$port${user:+ $user} --mac <address>"
        fi
    fi

    if port_open "$host" "$port"; then
        printf '%s is already awake.\n' "$name"
        return 0
    fi

    magic_packet "$mac" "$host" || die "could not send the packet"
    printf 'Sent a magic packet to %s.\n\n' "$mac"
    if wait_for_port "$host" "$port" "$WAKE_WAIT"; then
        printf '%s is awake.\n\n' "$name"
        note "Open it:  $PROG connect $name"
        return 0
    fi
    # ⛔ NOT A FAILURE OF THE PACKET, which cannot fail visibly. Everything
    # this end can do was done; what is left is the list of reasons the other
    # end did not hear it, and they are all somewhere else.
    err "$name did not answer within ${WAKE_WAIT}s"
    note ""
    note "The packet was sent. If it never wakes, the reason is at the other end:"
    note "  - the machine has to be ON THIS NETWORK — a magic packet is a"
    note "    broadcast and does not cross a router;"
    note "  - it has to be armed:  syn-remote wakeable on   (run there);"
    note "  - a machine that was shut down rather than suspended also needs"
    note "    Wake-on-LAN turned on in its firmware setup."
    return 1
}

# Rewrites one record's MAC in place, leaving every other field as it was.
host_set_mac() {   # host_set_mac <name> <mac>
    hosts_init
    local tmp="$HOSTS.new"
    awk -F'\t' -v OFS='\t' -v n="$1" -v m="$2" \
        '$1==n {$5=m} {print $1, $2, $3, $4, $5}' "$HOSTS" > "$tmp" || return 1
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$HOSTS"
}

# What to read out to somebody trusting THIS machine from somewhere else.
cmd_fingerprint() {
    # ⚠ DOES NOT CALL ensure_credentials. Reading out a fingerprint is a
    # question, and a question must not mint a 2048-bit key and a ten-year
    # certificate as a side effect — least of all on a machine that only ever
    # connects OUT and will never serve anything.
    [ -s "$CERT" ] ||
        die "this machine has no certificate yet — it gets one from: $PROG on"
    printf '%s\n' "$(fingerprint "$CERT")"
}

cmd_forget() {
    local name=${1:-}
    valid_name "$name" || die "usage: $PROG forget <name>"
    host_record "$name" >/dev/null || die "no saved connection called '$name'"
    hosts_init
    local tmp="$HOSTS.new"
    grep -v "^$name	" "$HOSTS" 2>/dev/null > "$tmp"
    chmod 600 "$tmp" 2>/dev/null
    mv -f "$tmp" "$HOSTS"
    # ⛔ THE PASSWORD GOES WITH IT. A forgotten connection whose secret stays in
    # the keyring leaves a credential nothing can reach and nothing will ever
    # clean up — and it would silently come back if the same name were added
    # again, attached to a host it was never meant for.
    secret_clear "$name"
    rm -f "$(pin_path "$name")"
    printf 'Forgot %s, its password and its certificate.\n' "$name"
}

cmd_saved() {
    local name=${1:-} action=${2:-}
    valid_name "$name" || die "usage: $PROG saved <name> [set|clear]"
    local rec; rec=$(host_record "$name") || die "no saved connection called '$name'"

    # ⚠ SAID, NOT SILENTLY ACCEPTED. A streaming host has no password to
    # remember — Moonlight is paired with it once and carries that itself — so
    # saving one here would be storing a secret that nothing will ever send.
    local kind; kind=$(host_kind "$(printf '%s' "$rec" | cut -f5)")
    if [ "$kind" = stream ] && [ "${action:-}" != "" ] && [ "$action" != status ]; then
        err "$name is a streaming host — it is paired, not signed in to"
        die "pair it with:  $PROG trust $name"
    fi

    case "$action" in
        set)
            local pw
            # ⛔ READ, NOT AN ARGUMENT. A password on the command line is in
            # `ps` for every user on the machine and in the shell's history
            # afterwards.
            printf 'Password for %s: ' "$name" >&2
            IFS= read -rs pw; printf '\n' >&2
            [ -n "$pw" ] || die "nothing entered — the password is unchanged"
            local where; where=$(secret_put "$name" "$pw") || die "could not save the password"
            case "$where" in
                keyring) printf 'Saved in the keyring.\n' ;;
                file)    printf 'Saved.\n\n'
                         note "⚠ There is no keyring running, so it is in a file:"
                         note "  $SECRETS  (0600, and NOT encrypted)"
                         note "Start a keyring daemon and set it again to move it." ;;
            esac ;;
        clear)
            secret_clear "$name"
            printf 'Forgot the password for %s.\n' "$name" ;;
        ""|status)
            printf '%s\n' "$(secret_where "$name")" ;;
        *)  die "saved takes 'set' or 'clear'" ;;
    esac
}

# ── Trusting a server ─────────────────────────────────────
#
# ⛔ WITHOUT THIS, NOTHING CONNECTS AT ALL — and the way it failed is worth
# writing down, because every layer looked healthy. wayvnc offers exactly one
# security type this viewer can speak (VeNCrypt X509Plain), so the client must
# validate the server's certificate; gtk-vnc asks for a CA to check it against
# and gnutls then matches the ADDRESS DIALLED against the certificate's names.
# With no pinned certificate the TLS session comes up and is then dropped —
# no error on the client, and on the server nothing but "Client handshake
# timed out", which reads like a firewall problem and is not.

pin_path() { printf '%s/%s.pem' "$PINS" "$1"; }

fingerprint() {   # fingerprint <pem-file>
    openssl x509 -in "$1" -noout -fingerprint -sha256 2>/dev/null |
        sed 's/.*=//'
}

cmd_trust() {
    local name=${1:-} renew=${2:-}
    valid_name "$name" || die "usage: $PROG trust <name> [--renew]"
    local rec; rec=$(host_record "$name") || die "no saved connection called '$name'"
    local host port user mac kind
    IFS="$SEP" read -r host port user mac kind <<< "${rec//$'\t'/$SEP}"
    kind=$(host_kind "$kind")

    # ⛔ A STREAM IS TRUSTED THE OTHER WAY ROUND. There is no certificate to
    # fetch and pin: Moonlight shows a four-digit PIN and the HOST accepts it,
    # so the checking happens over there — `syn-remote stream pair <PIN>` on the
    # machine being reached, or its web interface. This end only has to start
    # the conversation and print what it is showing.
    #
    # ⚠ AND IT RUNS IN THE FOREGROUND. moonlight prints the PIN and then waits
    # for the host to accept it; backgrounding it would hide the one number the
    # person needs.
    if [ "$kind" = stream ]; then
        have moonlight || die "moonlight is not installed"
        printf 'Pairing with %s.\n\n' "$name"
        note "Moonlight shows a PIN below. On $host, accept it with:"
        note "  syn-remote stream pair <PIN>"
        printf '\n'
        exec moonlight pair "$host"
    fi

    hosts_init
    mkdir -p "$PINS" && chmod 700 "$PINS" 2>/dev/null
    local pin; pin=$(pin_path "$name")

    if [ -s "$pin" ] && [ "$renew" != "--renew" ]; then
        printf 'Already trusting %s:\n\n  %s\n\n' "$name" "$(fingerprint "$pin")"
        note "To accept a new certificate:  $PROG trust $name --renew"
        return 0
    fi

    [ -x "$GETCERT" ] || die "the certificate fetcher is missing: $GETCERT"

    local tmp="$pin.new"
    "$GETCERT" "$host" "$port" > "$tmp" 2>"$tmp.err" || {
        err "$(cat "$tmp.err" 2>/dev/null)"
        rm -f "$tmp" "$tmp.err"
        die "could not fetch a certificate from $host:$port"
    }
    rm -f "$tmp.err"
    [ -s "$tmp" ] || { rm -f "$tmp"; die "$host:$port sent no certificate"; }

    printf '%s is offering this certificate:\n\n' "$name"
    printf '  subject     %s\n' "$(openssl x509 -in "$tmp" -noout -subject 2>/dev/null | sed 's/^subject=//')"
    printf '  valid to    %s\n' "$(openssl x509 -in "$tmp" -noout -enddate 2>/dev/null | sed 's/^notAfter=//')"
    printf '  SHA-256     %s\n\n' "$(fingerprint "$tmp")"

    # ⚠ CONFIRMED BY A HUMAN, AGAINST THE FINGERPRINT. This is the one moment
    # the certificate is not yet trusted, so it is the only moment the identity
    # can be checked at all — every later connection just compares against what
    # was accepted here. Auto-accepting would make the pin a record of whoever
    # answered first rather than of the machine somebody meant.
    if [ -t 0 ]; then
        printf 'Compare that with `syn-remote fingerprint` on %s.\n' "$name"
        printf 'Trust it? [y/N] '
        local ans; IFS= read -r ans
        case "$ans" in
            [Yy]*) ;;
            *) rm -f "$tmp"; printf 'Not trusted; nothing was saved.\n'; return 1 ;;
        esac
    else
        rm -f "$tmp"
        err "not a terminal — refusing to accept a certificate nobody has seen"
        die "run:  $PROG trust $name"
    fi

    mv -f "$tmp" "$pin"
    chmod 600 "$pin" 2>/dev/null
    printf 'Trusted. %s will be checked against this certificate from now on.\n' "$name"
}

# ── Opening one ───────────────────────────────────────────

# The screen a stream is about to open on, in pixels: WxH, or nothing. The
# FOCUSED one, because that is where synui puts a new window; the primary one
# if nothing is focused.
#
# ⚠ size × scale. synctl reports the layout size, which is the mode divided by
# the scale — a 3840x2160 panel at 1.25 is [3072, 1728] there, and streaming
# THAT would be the soft picture this exists to prevent, one step smaller.
focused_screen_size() {
    have synctl || return 1
    synctl outputs 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
o = next((o for o in d if o.get("focused")), None) or \
    next((o for o in d if o.get("primary")), None)
try:
    w, h = o["size"]
    s = float(o.get("scale") or 1)
except Exception: sys.exit(1)
if w <= 0 or h <= 0 or s <= 0: sys.exit(1)
print("%dx%d" % (round(w * s), round(h * s)), end="")
' 2>/dev/null | grep . || return 1
}

# How big a Moonlight stream opens: the screen it opens on, or whatever
# Moonlight's own settings say.
cmd_resolution() {
    local v=${1:-}
    if [ -z "$v" ]; then
        printf '%s\n' "$(setting connect_resolution screen)"
        return 0
    fi
    case "$v" in screen|moonlight) ;; *) die "usage: $PROG resolution screen|moonlight" ;; esac
    set_setting connect_resolution "$v" || die "could not save that"
    if [ "$v" = screen ]; then
        printf 'A stream opens at the size of the screen it opens on.\n'
        note "Moonlight picks the bitrate for that size."
    else
        printf 'A stream opens at the resolution and bitrate set in Moonlight.\n'
    fi
}

cmd_connect() {
    local nowake=no
    case "${1:-}" in --no-wake) nowake=yes; shift ;; esac
    case "${2:-}" in --no-wake) nowake=yes; set -- "${1:-}" ;; esac
    local name=${1:-}
    valid_name "$name" || die "usage: $PROG connect <name> [--no-wake]"
    local rec; rec=$(host_record "$name") || die "no saved connection called '$name'"
    local host port user mac kind
    IFS="$SEP" read -r host port user mac kind <<< "${rec//$'\t'/$SEP}"
    kind=$(host_kind "$kind")

    if [ "$kind" = stream ]; then
        have moonlight || die "moonlight is not installed — nothing here can open a stream"
    else
        [ -x "$VIEWER" ] || die "the viewer is missing: $VIEWER"
    fi

    # ⛔ ASKED BEFORE THE CERTIFICATE CHECK, because trusting a machine talks to
    # it: a sleeping host would fail the pin check with a connection error, and
    # the person would be told their certificate was the problem.
    #
    # ⚠ ONLY WHEN THE PORT IS SHUT. A magic packet costs nothing, but sending
    # one to a machine that is already answering is a wake for a machine that is
    # awake — and on a shared network it is a packet somebody has to explain.
    if [ "$nowake" != yes ] && ! port_open "$host" "$port"; then
        # ⚠ LEARNED HERE TOO, not only in `wake`. The gate used to be
        # `[ -n "$mac" ]`, so a connection saved without a hardware address was
        # never woken by `connect` at all — it had to be woken by hand first.
        if [ -z "$mac" ]; then
            mac=$(host_learn_mac "$name" "$host" || true)
            [ -n "$mac" ] && note "Learned its hardware address: $mac"
        fi
        if [ -n "$mac" ]; then
            note "$name is not answering — sending a wake packet."
            if magic_packet "$mac" "$host" && wait_for_port "$host" "$port" "$WAKE_WAIT"; then
                # ⛔ TWO WAITS, NOT ONE. Answering is not ready: the first wait
                # ends when something accepts on the port, and handing the
                # viewer to a server whose outputs are still coming back is
                # exactly the grey screen this is here to avoid.
                # ⛔ THE SECOND WAIT IS VNC'S ALONE. It watches for wayvnc's
                # "RFB 003.00x" greeting, which a streaming host does not speak
                # — and every probe is a session on the far machine that ends
                # without authenticating, which is why that wait is bounded
                # even where it applies. Moonlight does its own
                # reachability check and says so; there is nothing useful to
                # add here for a stream.
                if [ "$kind" = stream ]; then
                    note "$name is answering."
                else
                    note "$name is answering — waiting for its desktop."
                    if wait_for_rfb "$host" "$port" "$READY_WAIT"; then
                        note "$name is ready."
                    else
                        note "$name is answering but offered no desktop in ${READY_WAIT}s — trying anyway."
                    fi
                fi
            else
                # Not fatal. The viewer's own error is the better one to end on if
                # the machine was never asleep in the first place, and a person who
                # asked to connect asked to connect.
                note "$name did not answer within ${WAKE_WAIT}s — trying anyway."
            fi
        else
            # ⚠ SAID, NOT SILENT. This is the case that used to look like
            # "connect just does not wake": nothing to send a packet to.
            note "$name is not answering, and it has no hardware address saved."
            note "Give it one with:  $PROG add $name $host:$port${user:+ $user} --mac <address>"
        fi
        printf '\n' >&2
    fi

    # A stream is opened by Moonlight, which has its own remembered pairing with
    # the host and needs nothing from this end: no certificate to pin, no
    # password to spend. Everything above this line — the wake, the wait, the
    # saved address — is the same for both, which is the reason `connect` is one
    # verb and not two.
    if [ "$kind" = stream ]; then
        # ⛔ AT THE SIZE OF THE SCREEN IT OPENS ON. Moonlight's own default is
        # 1920x1080 whatever it is drawn on, so a 2560x1440 monitor was sent a
        # 1080p picture and stretched it to fit — every line of text soft. With
        # no --bitrate beside it, Moonlight works out the bitrate for the size
        # it is given, which is also why `resolution moonlight` exists: a size
        # here replaces the resolution AND the bitrate in Moonlight's settings.
        local size=""
        [ "$(setting connect_resolution screen)" = screen ] &&
            size=$(focused_screen_size || true)
        # ⚠ "Desktop" is the app sunshine ships in its default list and the one
        # `syn-remote stream` serves. Moonlight exits with an error naming the
        # apps it did find if a host has been given a different set.
        if [ -n "$size" ]; then
            exec moonlight stream "$host" "Desktop" --resolution "$size"
        fi
        exec moonlight stream "$host" "Desktop"
    fi

    # ⛔ NO PIN, NO CONNECTION — and it must say so rather than let the viewer
    # hang. Without a certificate to validate against, the TLS session comes up
    # and is then dropped with no error anywhere except "Client handshake timed
    # out" in the SERVER's journal. That is a bug report nobody can act on, so
    # the check happens here where the fix has a name.
    local pin; pin=$(pin_path "$name")
    if [ ! -s "$pin" ]; then
        if [ -t 0 ]; then
            note "First connection to $name — its certificate has to be checked."
            printf '\n'
            cmd_trust "$name" || exit 1
            printf '\n'
        else
            err "$name has no trusted certificate yet"
            die "run:  $PROG trust $name"
        fi
    fi

    local pw; pw=$(secret_get "$name" || true)

    # ⛔ ON STDIN, NOT ON argv AND NOT IN THE ENVIRONMENT. argv is world-visible
    # in `ps`; the environment is readable for the life of the process through
    # /proc/PID/environ. A pipe is read once and is gone.
    #
    # ⚠ AND THE VIEWER STILL ASKS IF THERE IS NOTHING TO SEND. An empty pipe
    # means "no saved password", not "the password is empty" — the viewer draws
    # its own prompt in that case rather than failing to authenticate.
    printf '%s' "$pw" | exec "$VIEWER" \
        --host "$host" --port "$port" --name "$name" \
        --cacert "$pin" \
        ${user:+--user "$user"}
}

# ── Streaming: sunshine, and Moonlight at the other end ───
#
# The second way to reach this desktop, and the one to use when the picture has
# to move: VNC sends rectangles of pixels, a stream sends an encoded video
# frame. On this machine that is the GPU's encoder rather than the CPU, which is
# the whole difference — 1440p at 120Hz is an ordinary stream and would be a
# slideshow over VNC.
#
# ⛔ IT CAPTURES THE SAME WAY wayvnc DOES, WHICH IS WHY IT NEEDS NO PORTAL.
# sunshine's Wayland grabber wants zwlr_export_dmabuf_manager_v1 and
# xdg_output; synui exports both (synui_main.c), so there is nothing to prompt
# and nothing to allow. `capture = wlr` is written into the config for exactly
# that reason — see write_sunshine_config, where getting it wrong is a stream of
# XWayland and nothing else.
#
# ⛔ AND IT IS ON THE NETWORK. There is no loopback-only streaming host: sunshine
# binds every interface and announces itself over mDNS, because a game stream
# nobody can reach is not a thing anybody wants. That is the opposite of this
# package's VNC default, and `stream status` says so in as many words.
#
# ⚠ WHAT IT SERVES IS USUALLY NOT A MONITOR. `stream display virtual` — the
# default — asks synui for a head with no cable behind it, and the stream gets
# its own resolution and refresh instead of a copy of whatever is on the desk.
# The head is made when the server starts and taken away when it stops; it is
# RESIZED, never replaced, when a client connects, because destroying an output
# re-homes every window that was on it.

STREAM_UNIT=syn-remote-stream.service
# The device sunshine (inputtino) creates for a client's RELATIVE mouse. Its
# name is the only handle on it: to the compositor it is a mouse like any other.
SUNSHINE_MOUSE="Mouse passthrough"
SUNSHINE_CONF="$CONF_DIR/sunshine.conf"
# ⚠ ITS OWN FILE, AND ITS OWN STATE. A state file describes THIS session and
# must not outlive it, the same rule $STATE follows — and the two servers get
# one each rather than sharing, because a count with two writers is a count
# nobody can trust.
STREAM_STATE="${XDG_RUNTIME_DIR:-/tmp}/syn-remote-stream.state"
# sunshine's BASE port. The web interface is this + 1 and the rest of the ports
# are offsets from it; Moonlight is given this one.
DEFAULT_STREAM_PORT=47989
# What the head comes up at before anybody has asked for anything.
DEFAULT_STREAM_MODE=1920x1080@60

stream_port() { setting stream_port "$DEFAULT_STREAM_PORT"; }

# ── The state file ────────────────────────────────────────
#
# Written by `stream run` before sunshine is exec'd and updated by the prep
# commands sunshine runs as a stream starts and ends. One key per line, same
# shape as the settings file.
# Let go of the mouse prep pinned, and only that: nothing is asked of synui
# unless the state file says prep made the pin.
stream_unpin() {
    [ -n "$(stream_state_get pinned)" ] || return 0
    have synctl && synctl input unmap "$SUNSHINE_MOUSE" >/dev/null 2>&1
    stream_state_set pinned ""
    return 0
}

stream_state_get() {   # stream_state_get <key>
    sed -n "s/^$1=//p" "$STREAM_STATE" 2>/dev/null | tail -1
}

stream_state_set() {   # stream_state_set <key> <value>
    local tmp="$STREAM_STATE.new"
    { grep -v "^$1=" "$STREAM_STATE" 2>/dev/null || true
      printf '%s=%s\n' "$1" "$2"
    } > "$tmp" 2>/dev/null || return 0
    mv -f "$tmp" "$STREAM_STATE" 2>/dev/null || true
}

# ⛔ ZERO UNLESS THE SERVER IS ACTUALLY RUNNING, for the reason connections()
# has the same guard: the bar draws a pill from this, and a state file that
# outlived the thing that wrote it would leave that pill saying somebody is
# watching this screen over a server that is not there.
stream_connections() {
    systemctl --user is-active "$STREAM_UNIT" >/dev/null 2>&1 || { printf '0'; return; }
    local n; n=$(stream_state_get connections)
    printf '%s' "${n:-0}"
}

# ── The idle inhibitor, held across two processes ─────────
#
# The VNC watcher holds synui's inhibitor as a coprocess for as long as it runs.
# Nothing here runs for that long: sunshine calls one command when a stream
# starts and another when it ends, so the inhibitor has to outlive the process
# that took it.
#
# ⚠ setsid, SO SUNSHINE REAPING ITS PREP COMMAND'S CHILDREN DOES NOT TAKE IT —
# and the unit's KillMode=control-group still does, which is what should happen
# when streaming is switched off. The helper exits on EOF, so the pipe is held
# open by a sleep rather than closed after the '1'.
inhibit_hold() {
    [ -x "$IDLE_INHIBIT" ] || return 0
    [ -n "$(stream_state_get inhibitor)" ] && return 0   # already holding one
    setsid sh -c '{ printf 1; sleep infinity; } | exec "$1"' sh "$IDLE_INHIBIT" \
        >/dev/null 2>&1 &
    stream_state_set inhibitor "$!"
}

inhibit_release() {
    local pid; pid=$(stream_state_get inhibitor)
    [ -n "$pid" ] || return 0
    # ⚠ THE GROUP, not the process. setsid made it a group leader, and the
    # sleep holding the pipe open is a different process from the sh that
    # started it — killing only the leader leaves the helper alive on a pipe
    # nobody will ever close.
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    stream_state_set inhibitor ""
}

# ── Which screen the stream serves ────────────────────────

# The mode a virtual display is created at, before any client has said what it
# wants. Validated here rather than at the compositor, so a typo is answered by
# the thing that was typed at.
valid_mode() {   # valid_mode <WxH[@Hz]>
    case "${1:-}" in
        [0-9]*x[0-9]*@[0-9]*|[0-9]*x[0-9]*) ;;
        *) return 1 ;;
    esac
    local wh=${1%@*} hz=${1#*@}
    case "${wh%x*}" in ""|*[!0-9]*) return 1 ;; esac
    case "${wh#*x}" in ""|*[!0-9]*) return 1 ;; esac
    case "$1" in *@*) case "$hz" in ""|*[!0-9.]*) return 1 ;; esac ;; esac
    return 0
}

# Every output synui has, one name per line.
synui_outputs() {
    have synctl || return 1
    synctl outputs 2>/dev/null | python3 -c '
import json, sys
try: d = json.load(sys.stdin)
except Exception: sys.exit(1)
for o in d: print(o.get("name",""))
' 2>/dev/null
}

# Make (or find) the screen this stream serves, and print its name.
#
# ⚠ THE FALLBACK IS LOUD. A synui too old to make a virtual display, or a
# session that cannot (a nested one), still streams — it streams the primary
# monitor — but which of those happened decides whether the desk has grown a
# phantom screen, so it is said rather than discovered later.
stream_prepare_display() {
    local want; want=$(setting stream_display virtual)

    if [ "$want" = virtual ]; then
        local mode; mode=$(setting stream_mode "$DEFAULT_STREAM_MODE")
        valid_mode "$mode" || mode=$DEFAULT_STREAM_MODE
        local out
        out=$(synctl virtual add "$mode" 2>/dev/null |
              python3 -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: sys.exit(1)
print(d.get("name","") if d.get("ok") else "", end="")' 2>/dev/null)
        if [ -n "$out" ]; then
            stream_state_set vdisplay "$out"
            printf '%s' "$out"
            return 0
        fi
        err "synui would not make a virtual display — streaming the primary screen instead"
        want=auto
    fi

    local out
    if [ "$want" = auto ]; then
        out=$(preferred_output) || out=""
    else
        out=$want
        # ⛔ CHECKED AGAINST THE SCREENS THAT EXIST. sunshine matches output_name
        # against the names it enumerates and simply finds nothing if it is
        # wrong — "Couldn't find monitor" in its log and a stream that never
        # starts, from a setting that looked fine.
        if synui_outputs | grep -qx "$out"; then :; else
            err "no screen called '$out' — streaming whatever synui calls primary"
            out=$(preferred_output) || out=""
        fi
    fi
    printf '%s' "$out"
}

# ── The generated sunshine config ─────────────────────────
#
# ⚠ OURS, AND NEVER HAND-EDITED. It is written from these settings at every
# start, so an edit made in it is an edit that disappears — which is why it
# lives in syn-remote's own directory rather than on top of a sunshine.conf
# somebody may already have written for themselves.
write_sunshine_config() {   # write_sunshine_config <output-name>
    local out=$1
    mkdir -p "$CONF_DIR" || return 1
    chmod 700 "$CONF_DIR" 2>/dev/null

    local latency; latency=$(setting stream_latency on)
    local encoder; encoder=$(setting stream_encoder auto)

    {
        printf '# Generated by syn-remote at every start — edits are overwritten.\n'
        printf '# Change these through: syn-remote stream …\n\n'
        printf 'sunshine_name = %s\n' "$(setting stream_name "$(uname -n)")"
        printf 'port = %s\n' "$(stream_port)"

        # ⛔ wlr, AND NEVER LEFT TO AUTODETECTION. sunshine prefers X11 when
        # DISPLAY is set, and synui runs XWayland — so autodetection lands on
        # X11 and says so in its own log: "Wayland detected, yet sunshine will
        # use X11 for screencasting, screencasting will only work on XWayland
        # applications". The stream comes up, connects, and shows a desktop
        # with no Wayland window on it. kms is the other candidate and wants
        # CAP_SYS_ADMIN on the binary, which this package does not set — and it
        # captures a CRTC, so it could not see a virtual display at all.
        printf 'capture = wlr\n'
        [ "$encoder" = auto ] || printf 'encoder = %s\n' "$encoder"
        [ -n "$out" ] && printf 'output_name = %s\n' "$out"

        # ⚠ The web interface, which is where pairing is accepted. `lan` is
        # sunshine's own default and is what `syn-remote stream pair` talks to
        # over loopback.
        printf 'origin_web_ui_allowed = lan\n'
        # ⛔ OFF. UPnP asks the router to forward these ports from the internet,
        # and a machine that opens a port in the household firewall because
        # somebody switched on a game stream is not a machine anybody asked for.
        printf 'upnp = off\n'
        printf 'min_log_level = warning\n'
        printf 'log_path = %s\n' "${XDG_RUNTIME_DIR:-/tmp}/sunshine.log"
        printf 'credentials_file = %s\n' "$CONF_DIR/sunshine-creds.json"
        printf 'file_state = %s\n' "$CONF_DIR/sunshine-state.json"

        if [ "$latency" = on ]; then
            # P1 is NVENC's fastest preset and two-pass is the one knob that
            # costs a whole frame of latency for quality nobody watching a
            # desktop is looking for.
            printf 'nvenc_preset = 1\n'
            printf 'nvenc_twopass = disabled\n'
        fi

        # ⛔ THE HOOK EVERYTHING ELSE HANGS OFF. sunshine runs `do` before a
        # stream starts and `undo` when it ends, with the client's width,
        # height and frame rate in the environment — so this is where the head
        # is resized to what the far end asked for, where the screen is woken,
        # and where the machine starts being held awake.
        printf 'global_prep_cmd = [{"do":"/usr/bin/syn-remote stream prep","undo":"/usr/bin/syn-remote stream unprep"}]\n'
    } > "$SUNSHINE_CONF" || return 1
    chmod 600 "$SUNSHINE_CONF" 2>/dev/null
}

# ── The web interface's own login ─────────────────────────
#
# sunshine will not serve anything until a username and password exist for its
# web interface: without them the first request is redirected to a page asking
# somebody to invent some, and pairing cannot happen until they have. Making
# them here is what lets `stream on` be one command.
stream_ensure_creds() {
    local user pass
    user=$(setting stream_user synapse)
    pass=$(setting stream_password "")
    if [ -n "$pass" ] && [ -s "$CONF_DIR/sunshine-creds.json" ]; then return 0; fi

    if [ -z "$pass" ]; then
        pass=$(tr -dc 'A-Za-z0-9' < /dev/urandom 2>/dev/null | head -c 20)
        [ -n "$pass" ] || pass=$(date +%s%N | sha256sum | head -c 20)
        set_setting stream_password "$pass" || return 1
        set_setting stream_user "$user"
    fi

    # ⚠ THROUGH sunshine ITSELF. The credentials file holds a salted hash, not
    # the password, and sunshine is the only thing that knows how it is made.
    sunshine "$SUNSHINE_CONF" --creds "$user" "$pass" >/dev/null 2>&1 ||
        err "sunshine would not take the web interface credentials"
}

# ── Running it ────────────────────────────────────────────

cmd_stream_run() {
    have sunshine || die "sunshine is not installed"
    local sock
    sock=$(wait_for_session) ||
        die "no Wayland session after ${SESSION_WAIT}s — nothing to stream yet"
    export WAYLAND_DISPLAY="$sock"

    # ⚠ FRESH EVERY START. The previous session's head is gone with the
    # compositor that held it, and its name in here would send sunshine looking
    # for a screen that no longer exists.
    printf 'connections=0\n' > "$STREAM_STATE" 2>/dev/null

    local out; out=$(stream_prepare_display)
    stream_state_set display "$out"
    write_sunshine_config "$out" || die "could not write $SUNSHINE_CONF"
    stream_ensure_creds

    [ -n "$out" ] && err "streaming $out on port $(stream_port)"
    exec sunshine "$SUNSHINE_CONF"
}

# ⛔ EVERY PATH THROUGH THESE TWO ENDS IN exit 0, WHATEVER HAPPENED. sunshine
# treats a failing `do` command as a reason to refuse the stream, so a machine
# with no synctl on it — or a compositor that said no to a resize — would answer
# a connection with nothing at all rather than with a slightly wrong picture.
# Everything below is an improvement to a stream that is going to happen anyway.
cmd_stream_prep() {
    local vd; vd=$(stream_state_get vdisplay)
    local out; out=$(stream_state_get display)

    # The size the client asked for. sunshine puts it in the environment of this
    # command and nowhere else, which is what makes a virtual display worth
    # having: the head becomes exactly what the far end is going to draw.
    if [ -n "$vd" ] && [ -n "${SUNSHINE_CLIENT_WIDTH:-}" ] &&
       [ -n "${SUNSHINE_CLIENT_HEIGHT:-}" ]; then
        local mode="${SUNSHINE_CLIENT_WIDTH}x${SUNSHINE_CLIENT_HEIGHT}"
        # ⚠ The frame rate matters as much as the size. A headless output's
        # refresh IS the rate its frame timer runs at, so a 120Hz client on a
        # 60Hz head is capped at 60 by the compositor before sunshine sees a
        # frame.
        [ -n "${SUNSHINE_CLIENT_FPS:-}" ] && mode="$mode@${SUNSHINE_CLIENT_FPS}"
        if valid_mode "$mode" && have synctl; then
            synctl virtual mode "$vd" "$mode" >/dev/null 2>&1 ||
                err "synui would not put $vd at $mode — streaming it as it is"
        fi
    fi

    # ⛔ A BLANKED OUTPUT CANNOT BE CAPTURED. It cannot happen to a virtual
    # display (synui's idle stage skips those) and it is the ordinary case for a
    # monitor nobody has touched in ten minutes, which is exactly the machine
    # somebody is connecting to from somewhere else.
    [ -n "$out" ] && wake_output "$out"

    # ⛔ THE CLIENT'S MOUSE GOES WHERE THE CLIENT IS LOOKING. sunshine hands
    # Moonlight's mouse to the seat as an ordinary device, and a relative mouse
    # moves the one shared cursor from wherever it already is — on the screens
    # in the room — so the person streaming moved a cursor they could not see
    # and the virtual display showed none. synui (614) pins a device by name to
    # one output and keeps the rule for a device that has not appeared yet,
    # which is the case here: sunshine makes its devices as the client connects.
    # ⚠ The relative device only. "Mouse passthrough (absolute)" already
    # addresses the whole desktop in sunshine's own coordinates.
    # ⚠ Recorded, so unprep and cleanup undo only a pin this made — a synctl
    # answering them without one would be talking to some other session.
    if [ -n "$vd" ] && have synctl; then
        if synctl input map "$vd" "$SUNSHINE_MOUSE" 2>/dev/null | grep -q '"ok":true'; then
            stream_state_set pinned "$SUNSHINE_MOUSE"
        else
            err "synui would not keep the client's mouse on $vd — it needs synui 614 or newer"
        fi
    fi

    # The room's own screens, off, while somebody works on this machine from
    # elsewhere. Only ever on request.
    if [ "$(setting stream_solo off)" = on ] && [ -n "$out" ] && have synctl; then
        synctl virtual solo "$out" >/dev/null 2>&1 ||
            err "synui would not solo $out"
    fi

    inhibit_hold
    stream_state_set connections 1
    return 0
}

cmd_stream_unprep() {
    # ⚠ THE HEAD STAYS. Taking the virtual display away at the end of every
    # stream would re-home its windows onto another screen each time somebody
    # disconnects, and make the next connection arrive at a desk that has been
    # rearranged. It goes when the server does — see `stream cleanup`.
    if [ "$(setting stream_solo off)" = on ] && have synctl; then
        synctl virtual solo off >/dev/null 2>&1 || true
    fi
    stream_unpin
    inhibit_release
    stream_state_set connections 0
    return 0
}

# ExecStopPost: the unit is going down, whatever took it down.
#
# ⚠ HERE RATHER THAN IN A TRAP, because a trap is only run by a process that
# gets to run. systemd runs this after the main process has gone however it
# went — cleanly, killed, or crashed — which is the only way the head does not
# outlive the server that made it.
cmd_stream_cleanup() {
    local vd; vd=$(stream_state_get vdisplay)
    inhibit_release
    stream_unpin
    if have synctl; then
        synctl virtual solo off >/dev/null 2>&1 || true
        [ -n "$vd" ] && synctl virtual remove "$vd" >/dev/null 2>&1
    fi
    rm -f "$STREAM_STATE"
    return 0
}

# ── Switching it on ───────────────────────────────────────

cmd_stream_on() {
    have sunshine || die "sunshine is not installed"
    systemctl --user enable --now "$STREAM_UNIT" >/dev/null 2>&1 ||
        die "could not enable $STREAM_UNIT"
    printf 'Streaming is on.\n'
    note "This machine is reachable by Moonlight on port $(stream_port)."
    note "Pair a client:  it shows a PIN, then here:  $PROG stream pair <PIN>"
}

cmd_stream_off() {
    systemctl --user disable --now "$STREAM_UNIT" >/dev/null 2>&1
    rm -f "$STREAM_STATE"
    printf 'Streaming is off.\n'
}

cmd_stream_start() { systemctl --user start "$STREAM_UNIT" || die "could not start $STREAM_UNIT"; }
cmd_stream_stop()  { systemctl --user stop  "$STREAM_UNIT"; }

# ── What it is doing ──────────────────────────────────────

cmd_stream_status() {
    local active enabled n
    active=$(systemctl --user is-active "$STREAM_UNIT" 2>/dev/null || true)
    enabled=$(systemctl --user is-enabled "$STREAM_UNIT" 2>/dev/null || true)
    n=$(stream_connections); n=${n:-0}

    if [ "${1:-}" = "--rec" ]; then
        printf 'field\tvalue\n'
        printf 'running\t%s\n'     "$([ "$active" = active ] && echo yes || echo no)"
        printf 'atlogin\t%s\n'     "$([ "$enabled" = enabled ] && echo yes || echo no)"
        printf 'connections\t%s\n' "$n"
        printf 'port\t%s\n'        "$(stream_port)"
        printf 'display\t%s\n'     "$(setting stream_display virtual)"
        # ⚠ BOTH, because they answer different questions: what was asked for,
        # and what is on screen right now. `serving` is empty until the server
        # has actually chosen one, which is the difference between "virtual" as
        # a wish and a head that exists.
        printf 'serving\t%s\n'     "$(stream_state_get display)"
        printf 'vdisplay\t%s\n'    "$(stream_state_get vdisplay)"
        printf 'mode\t%s\n'        "$(setting stream_mode "$DEFAULT_STREAM_MODE")"
        printf 'solo\t%s\n'        "$(setting stream_solo off)"
        printf 'encoder\t%s\n'     "$(setting stream_encoder auto)"
        printf 'latency\t%s\n'     "$(setting stream_latency on)"
        printf 'sunshine\t%s\n'    "$(have sunshine && echo yes || echo no)"
        return 0
    fi

    printf '%s\n' "SynapseOS streaming (Moonlight)"
    note "Server        $([ "$active" = active ] && echo 'running' || echo 'stopped')"
    note "At login      $([ "$enabled" = enabled ] && echo 'yes' || echo 'no')"
    note "Port          $(stream_port)   (reachable from the whole network)"
    local serving; serving=$(stream_state_get display)
    local vd;      vd=$(stream_state_get vdisplay)
    if [ -n "$vd" ]; then
        note "Showing       $vd — a virtual display, $(setting stream_mode "$DEFAULT_STREAM_MODE") until a client asks for something else"
    elif [ -n "$serving" ]; then
        note "Showing       $serving"
    else
        note "Showing       $(setting stream_display virtual)   (not running, so nothing is chosen yet)"
    fi
    note "Other screens $([ "$(setting stream_solo off)" = on ] && echo 'off while somebody is streaming' || echo 'left alone')"
    note "Encoder       $(setting stream_encoder auto)$([ "$(setting stream_latency on)" = on ] && echo ', tuned for latency')"
    note "Connections   $n"
    if ! have sunshine; then
        note ""
        note "sunshine is not installed, so nothing can be streamed."
    fi
}

# ── The settings ──────────────────────────────────────────

cmd_stream_display() {
    local v=${1:-}
    if [ -z "$v" ]; then
        printf '%s\n' "$(setting stream_display virtual)"
        return 0
    fi
    case "$v" in
        virtual|auto) ;;
        *) synui_outputs | grep -qx "$v" ||
               err "no screen called '$v' right now — saving it anyway" ;;
    esac
    set_setting stream_display "$v" || die "could not save that"
    printf 'The stream will show %s.\n' \
        "$(case $v in
               virtual) echo 'a virtual display of its own' ;;
               auto)    echo 'whichever screen synui calls primary' ;;
               *)       echo "$v" ;;
           esac)"
    note "Restart it to take effect:  $PROG stream stop && $PROG stream start"
}

cmd_stream_mode() {
    local v=${1:-}
    if [ -z "$v" ]; then
        printf '%s\n' "$(setting stream_mode "$DEFAULT_STREAM_MODE")"
        return 0
    fi
    valid_mode "$v" || die "a mode is WIDTHxHEIGHT[@HZ], like 2560x1440@120"
    set_setting stream_mode "$v" || die "could not save that"
    printf 'The virtual display starts at %s.\n' "$v"
    # ⚠ SAID EVERY TIME, because it is the thing that makes this setting look
    # broken: a client that asks for a size gets that size, and this one is only
    # what the head sits at in between.
    note "A connecting client's own resolution replaces this for as long as it is there."
}

cmd_stream_solo() {
    local v=${1:-}
    if [ -z "$v" ]; then
        printf '%s\n' "$(setting stream_solo off)"
        return 0
    fi
    case "$v" in on|off) ;; *) die "usage: $PROG stream solo on|off" ;; esac
    set_setting stream_solo "$v" || die "could not save that"
    if [ "$v" = on ]; then
        printf 'This machine'"'"'s own screens go dark while somebody is streaming.\n'
        note "They come back the moment the stream ends, and if the stream never ends"
        note "they come back when streaming is switched off."
    else
        printf 'This machine'"'"'s own screens stay on while somebody is streaming.\n'
    fi
}

cmd_stream_tune() {
    local what=${1:-} v=${2:-}
    case "$what" in
        "")
            note "encoder   $(setting stream_encoder auto)"
            note "latency   $(setting stream_latency on)"
            return 0 ;;
        encoder)
            [ -n "$v" ] || { printf '%s\n' "$(setting stream_encoder auto)"; return 0; }
            case "$v" in
                auto|nvenc|vaapi|quicksync|software) ;;
                *) die "an encoder is auto, nvenc, vaapi, quicksync or software" ;;
            esac
            set_setting stream_encoder "$v" || die "could not save that"
            printf 'Encoding with %s.\n' "$v" ;;
        latency)
            [ -n "$v" ] || { printf '%s\n' "$(setting stream_latency on)"; return 0; }
            case "$v" in on|off) ;; *) die "usage: $PROG stream tune latency on|off" ;; esac
            set_setting stream_latency "$v" || die "could not save that"
            printf 'Latency tuning is %s.\n' "$v" ;;
        *) die "usage: $PROG stream tune [encoder|latency] [value]" ;;
    esac
    note "Restart it to take effect:  $PROG stream stop && $PROG stream start"
}

# ── Pairing ───────────────────────────────────────────────
#
# A Moonlight client that has never seen this machine shows a four-digit PIN and
# waits; the machine has to accept it. sunshine's own way of doing that is its
# web interface, which means finding a browser, trusting a self-signed
# certificate and typing a password — on the machine you are trying to reach
# from somewhere else. This is the same request, made over loopback.
#
# ⚠ python3 rather than curl: python3 is already a dependency (it is the
# certificate fetcher) and curl is not.
cmd_stream_pair() {
    local pin=${1:-} from=${2:-}
    case "$pin" in
        ""|*[!0-9]*) die "usage: $PROG stream pair <PIN> [address]   — the four digits Moonlight is showing" ;;
    esac
    systemctl --user is-active "$STREAM_UNIT" >/dev/null 2>&1 ||
        die "streaming is not running — start it first:  $PROG stream start"

    local user pass port
    user=$(setting stream_user synapse)
    pass=$(setting stream_password "")
    [ -n "$pass" ] || die "no web interface password yet — start it once:  $PROG stream start"
    port=$(( $(stream_port) + 1 ))

    # ⛔ VERIFICATION OFF, AND ONLY BECAUSE THIS IS LOOPBACK. sunshine's web
    # certificate is self-signed and nothing has pinned it; what stops this
    # being a hole is the address, which is this machine talking to itself.
    #
    # ⛔ sunshine 2026.10 PAIRS ONE NAMED REQUEST, NOT WHOEVER IS WAITING. A PIN
    # posted without a `pairing_id` is refused 400, "pairing_id must contain
    # exactly 32 hexadecimal characters", so every pairing from here and from
    # Settings failed against it. A GET on the same path lists the requests that
    # are waiting, each with the client's address. An older sunshine has no GET
    # there and takes the PIN alone, which is what is still sent when that list
    # cannot be read. ⚠ THE PIN GOES TO ONE REQUEST ONLY: it is the key that
    # client's pairing is encrypted with, so offering it to the wrong one fails
    # that client outright. With two waiting, the address says which.
    python3 - "$user" "$pass" "$port" "$pin" "$from" <<'PY'
import base64, json, ssl, sys, urllib.error, urllib.request

user, pw, port, pin, want = (sys.argv[1], sys.argv[2], int(sys.argv[3]),
                             sys.argv[4], sys.argv[5])
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()

def call(body=None):
    req = urllib.request.Request(f"https://127.0.0.1:{port}/api/pin", data=body,
                                 method="GET" if body is None else "POST")
    req.add_header("Authorization", auth)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
        return json.loads(r.read().decode() or "{}")

def refuse(why):
    print(f"syn-remote: {why}", file=sys.stderr)
    sys.exit(1)

try:
    waiting = call().get("pairings")
except Exception:
    waiting = None

body = {"pin": pin, "name": "syn-remote"}
if isinstance(waiting, list):
    if want:
        waiting = [w for w in waiting if w.get("address") == want]
    if not waiting:
        refuse("no Moonlight client" + (f" at {want}" if want else "") +
               " is waiting to pair — start pairing on the client, then give "
               "the PIN it shows")
    if len(waiting) > 1:
        refuse(f"{len(waiting)} Moonlight clients are waiting to pair:\n" +
               "".join(f"  {w.get('address', '?')}  ({w.get('name', '?')})\n"
                       for w in waiting) +
               f"say which by its address:  syn-remote stream pair {pin} <address>")
    body["pairing_id"] = waiting[0].get("id", "")

try:
    answer = call(json.dumps(body).encode())
except urllib.error.HTTPError as e:
    # The status line alone is "Bad Request"; sunshine says why in the body.
    try:
        why = json.loads(e.read().decode() or "{}").get("error", "")
    except Exception:
        why = ""
    refuse(f"sunshine would not take the PIN: {e}" + (f" — {why}" if why else ""))
except Exception as e:
    refuse(f"sunshine would not take the PIN: {e}")

# ⚠ ANSWERED HONESTLY. sunshine returns 200 with {"status":"false"} for a PIN
# that was wrong or that nobody was waiting on — an exit status alone would
# call that a success.
if str(answer.get("status", "")).lower() == "true":
    print("Paired.")
else:
    refuse("that PIN was not accepted — it expires, so ask Moonlight for a new one")
PY
}

cmd_stream_web() {
    local port; port=$(( $(stream_port) + 1 ))
    local url="https://127.0.0.1:$port/"
    printf '%s\n' "$url"
    note "User      $(setting stream_user synapse)"
    note "Password  $(setting stream_password '(not set yet — start streaming once)')"
    # ⚠ NOT OPENED BY ITSELF. This prints a password, and a browser launched
    # from a command that prints a password is one that may be on a screen
    # somebody else is watching — which, on this machine, is the entire point of
    # the package.
    have xdg-open && note "" && note "Open it:  xdg-open '$url'"
}

cmd_stream() {
    local sub=${1:-status}; shift 2>/dev/null || true
    case "$sub" in
        run)      cmd_stream_run "$@" ;;
        prep)     cmd_stream_prep "$@" ;;
        unprep)   cmd_stream_unprep "$@" ;;
        cleanup)  cmd_stream_cleanup "$@" ;;
        on)       cmd_stream_on "$@" ;;
        off)      cmd_stream_off "$@" ;;
        start)    cmd_stream_start "$@" ;;
        stop)     cmd_stream_stop "$@" ;;
        status)   cmd_stream_status "$@" ;;
        display)  cmd_stream_display "$@" ;;
        mode)     cmd_stream_mode "$@" ;;
        solo)     cmd_stream_solo "$@" ;;
        tune)     cmd_stream_tune "$@" ;;
        pair)     cmd_stream_pair "$@" ;;
        web)      cmd_stream_web "$@" ;;
        *)        err "unknown: $PROG stream $sub"
                  note "try: on, off, start, stop, status, display, mode, solo, tune, pair, web"
                  return 1 ;;
    esac
}

# ── The other two faces ───────────────────────────────────

cmd_gui() {
    have syn-remote-gui || die "syn-remote-gui is not installed"
    exec syn-remote-gui "$@"
}

# Arrow keys, a list, and the same three verbs the window has. Reads the same
# --tsv the window does, so the two cannot disagree about what is saved.
cmd_tui() {
    hosts_init
    local names=() kinds=() rows=() n h p u sec pinned mac k sel=0
    # ⛔ EVERY COLUMN NAMED, INCLUDING THE ONES NOTHING HERE DRAWS. bash's read
    # puts the REST of the line in its last variable, separators and all — so
    # reading five variables out of an eight-column record left `sec` holding
    # "keyring<US>yes<US>bc:…", which matches neither `keyring` nor `file` and
    # fell through to "[no password]" for EVERY connection, whatever its
    # password state. It had been doing that since the `pinned` and `mac`
    # columns were appended: the record grew, the reader did not, and nothing
    # failed.
    while IFS="$SEP" read -r n h p u sec pinned mac k; do
        [ "$n" = name ] && continue
        [ -n "$n" ] || continue
        names+=("$n")
        kinds+=("$(host_kind "$k")")
        rows+=("$(printf '%-16s %s:%s  %s' "$n" "$h" "$p" \
                  "$(if [ "$(host_kind "$k")" = stream ]; then echo '[stream]'
                     else case $sec in
                              keyring) echo '[keyring]' ;;
                              file)    echo '[on disk]' ;;
                              *)       echo '[no password]' ;;
                          esac
                     fi)")")
    done < <(cmd_hosts --tsv | tr '\t' "$SEP")

    [ ${#names[@]} -gt 0 ] || { printf 'No saved connections. Add one:  %s add <name> <host>\n' "$PROG"; return 0; }

    local key
    while :; do
        printf '\033[H\033[2J'
        printf 'syn-remote — saved connections\n\n'
        local i
        for i in "${!rows[@]}"; do
            if [ "$i" -eq "$sel" ]; then printf '  \033[7m%s\033[0m\n' "${rows[$i]}"
            else                          printf '  %s\n' "${rows[$i]}"; fi
        done
        # ⚠ ONE KEY, TWO MEANINGS, AND IT SAYS WHICH. A streaming host has no
        # password to set — it is paired — so the row that is selected decides
        # what `p` is called as well as what it does.
        printf '\n  ↑/↓ choose   Enter connect   w wake   p %s   d forget   q quit\n' \
               "$([ "${kinds[$sel]}" = stream ] && echo 'pair' || echo 'password')"
        # On a streaming row only: a VNC viewer shows the far screen at its own
        # size, so there is nothing to choose for one.
        if [ "${kinds[$sel]}" = stream ]; then
            if [ "$(setting connect_resolution screen)" = screen ]; then
                printf "  r use Moonlight's own resolution — streams open at this screen's size now\n"
            else
                printf "  r match this screen — streams open at Moonlight's resolution now\n"
            fi
        fi

        IFS= read -rsn1 key || break
        case "$key" in
            $'\033')
                # An arrow is ESC [ A/B. Read the rest without blocking, so a
                # bare Escape is a quit rather than a hang.
                IFS= read -rsn2 -t 0.1 key || key=""
                case "$key" in
                    '[A') sel=$(( (sel - 1 + ${#names[@]}) % ${#names[@]} )) ;;
                    '[B') sel=$(( (sel + 1) % ${#names[@]} )) ;;
                    "")   return 0 ;;
                esac ;;
            k) sel=$(( (sel - 1 + ${#names[@]}) % ${#names[@]} )) ;;
            j) sel=$(( (sel + 1) % ${#names[@]} )) ;;
            "") printf '\033[H\033[2J'; cmd_connect "${names[$sel]}"; return $? ;;
            w) printf '\n'; cmd_wake "${names[$sel]}"; printf '\n  [any key]'; IFS= read -rsn1 ;;
            p) printf '\n'
               if [ "${kinds[$sel]}" = stream ]; then
                   # ⚠ A SUBSHELL, because cmd_trust execs moonlight for a
                   # stream — without one, pairing would replace the TUI and
                   # never come back to the list.
                   ( cmd_trust "${names[$sel]}" )
               else
                   cmd_saved "${names[$sel]}" set
               fi
               printf '\n  [any key]'; IFS= read -rsn1 ;;
            r) [ "${kinds[$sel]}" = stream ] || continue
               printf '\n'
               if [ "$(setting connect_resolution screen)" = screen ]; then
                   cmd_resolution moonlight
               else
                   cmd_resolution screen
               fi
               printf '\n  [any key]'; IFS= read -rsn1 ;;
            d) printf '\n'; cmd_forget "${names[$sel]}"; return 0 ;;
            q) return 0 ;;
        esac
    done
}

usage() {
    cat <<'EOF'
syn-remote — the desktop, from somewhere else

  syn-remote on | off          start it now and at every login, or stop
  syn-remote start | stop      just this session
  syn-remote status [--rec]    what it is doing
  syn-remote address           how to connect to it
  syn-remote listen local|lan  this machine only (default), or the network
  syn-remote port [N]          which port (default 5900)
  syn-remote password [new|X]  the password a viewer is asked for
  syn-remote auth pam|password sign in with your account, or that password
  syn-remote names [add|remove <name>]
                               extra names and addresses the certificate
                               vouches for — needed for a port forward or a
                               dynamic-DNS name, which this machine cannot see
  syn-remote wakeable [on|off] whether a magic packet may wake this machine
                               while it is asleep, and what its address is

Streaming this desktop (sunshine, for Moonlight):

  syn-remote stream on | off   start it now and at every login, or stop
  syn-remote stream start | stop | status
  syn-remote stream display virtual|auto|<screen>
                               a display of its own (default), whichever screen
                               is primary, or one by name
  syn-remote stream mode <WxH[@Hz]>
                               what that display starts at — a client's own
                               resolution replaces it while it is connected
  syn-remote stream solo on|off   turn this machine's own screens off while
                               somebody is streaming
  syn-remote stream tune [encoder|latency] [value]
  syn-remote stream pair <PIN> [address]
                               accept the PIN a Moonlight client is showing —
                               the address picks one when several are waiting
  syn-remote stream web       the address, user and password of sunshine's own
                               settings page

Video, not rectangles of pixels: the GPU encodes the frame, so a desktop at
1440p120 is an ordinary stream where VNC would be a slideshow. It captures the
same way VNC does — no portal, nothing to allow.

⚠ A streaming host is on the network. sunshine binds every interface and
announces itself; there is no loopback-only mode, which is the opposite of the
VNC default above.

Reaching somebody else's desktop:

  syn-remote hosts [--tsv]     the connections you have saved
  syn-remote add <name> <host>[:port] [user] [--mac <address>] [--stream]
                               its hardware address is read off the network if
                               it is reachable now — it is what `wake` sends to.
                               --stream saves it as a Moonlight host, which
                               `connect` opens with Moonlight and `trust` pairs
                               with rather than pinning a certificate
  syn-remote connect <name>    open it — waking it first if it is asleep
  syn-remote resolution screen|moonlight
                               how big a Moonlight stream opens: the size of
                               the screen it opens on (default), or the
                               resolution and bitrate set in Moonlight
  syn-remote wake <name>       just wake it, without opening anything
  syn-remote saved <name> [set|clear]   the password it is opened with
  syn-remote trust <name> [--renew]    check and pin its certificate
  syn-remote fingerprint       this machine's own certificate, to read out
  syn-remote forget <name>     drop it, its password and its certificate
  syn-remote gui | tui         the same list, in a window or in the terminal

The server is wayvnc; this adds the parts a wrapper has to: it wakes a blanked
screen when somebody connects (a blanked output cannot be captured at all) and
holds the machine awake while they are there.

Three different things are called waking a machine, and only the last needs
switching on. A blanked SCREEN is woken by connecting. A machine held awake
while somebody is watching needs nothing. A machine that is ASLEEP answers
nothing at all, and is woken by a magic packet — `wakeable` on the machine that
sleeps, `wake` on the machine you are sitting at. The two ends are the same
network: a magic packet is a broadcast and does not cross a router.

Nothing exists to share until somebody has logged in — there is no desktop
before a login on any Wayland system.

The viewer is syn-remote's own, because wayvnc authenticates over VeNCrypt and
no packaged VNC client can be handed a username or a password without somebody
typing it — so a saved password could never be used by one.
EOF
}

# ⚠ A TEST SEAM, the same one syn-install has. Everything above is a function
# that can be driven directly; sourcing with this set stops here so a suite can
# call them without the script doing anything to this machine.
[ -n "${SYN_REMOTE_SOURCE_ONLY:-}" ] && return 0 2>/dev/null

case "${1:-status}" in
    run)        shift; cmd_run "$@" ;;
    on)         shift; cmd_on "$@" ;;
    off)        shift; cmd_off "$@" ;;
    start)      shift; cmd_start "$@" ;;
    stop)       shift; cmd_stop "$@" ;;
    status)     shift; cmd_status "$@" ;;
    address)    shift; cmd_address "$@" ;;
    listen)     shift; cmd_listen "$@" ;;
    port)       shift; cmd_port "$@" ;;
    password)   shift; cmd_password "$@" ;;
    auth)       shift; cmd_auth "$@" ;;
    names)      shift; cmd_names "$@" ;;
    wakeable)   shift; cmd_wakeable "$@" ;;
    output)     shift; cmd_output "$@" ;;
    hosts)      shift; cmd_hosts "$@" ;;
    add)        shift; cmd_add "$@" ;;
    forget)     shift; cmd_forget "$@" ;;
    saved)      shift; cmd_saved "$@" ;;
    connect|view) shift; cmd_connect "$@" ;;
    resolution) shift; cmd_resolution "$@" ;;
    wake)       shift; cmd_wake "$@" ;;
    trust)      shift; cmd_trust "$@" ;;
    fingerprint) shift; cmd_fingerprint "$@" ;;
    stream)     shift; cmd_stream "$@" ;;
    gui)        shift; cmd_gui "$@" ;;
    tui)        shift; cmd_tui "$@" ;;
    -h|--help|help) usage ;;
    *)          err "unknown command: $1"; usage; exit 1 ;;
esac
