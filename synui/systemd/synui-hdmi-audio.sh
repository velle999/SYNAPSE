#!/bin/bash
# synui-hdmi-audio — move sound to the screen you just plugged in, and back.
#
#   synui-hdmi-audio follow    a screen appeared: make its sink the default
#   synui-hdmi-audio restore   a screen went away: put the old sink back
#   synui-hdmi-audio status    what it would do, and why
#
# Called by synui on output hotplug when `hdmi_audio` is on (Control Panel ▸
# Sound ▸ Screen audio). Plugging a laptop into a TV and getting no sound out of
# it is the complaint this answers.
#
# ── WHY THE ELD AND NOT THE SINK NAME ───────────────────────────────────────
#
# "Switch to the sink with `hdmi` in its name" is the obvious rule and it is
# wrong. A machine advertises an HDMI sink PER PIN on every GPU that has one,
# plugged in or not: the dev desk here has
# `alsa_output.pci-0000_08_00.1.hdmi-stereo` sitting in the graph permanently,
# on a GPU driving three DisplayPort monitors. Following the name would hand
# audio to a dead connector and produce silence — the exact failure this is
# supposed to fix, with an extra step.
#
# The kernel already knows the answer. Each HDMI/DP audio pin has an ELD in
# /proc/asound/card*/eld#*, and a pin with a display on it that can take audio
# reads `monitor_present 1` + `eld_valid 1` and carries the display's own name:
#
#     monitor_present  1
#     eld_valid        1
#     monitor_name     Pixio PX248P
#
# So the test is "is there a live ELD?", and the name it carries is what lets
# the status line say which screen the sound went to.
#
# ── WHY IT WAITS ────────────────────────────────────────────────────────────
#
# The sink does not exist yet at the moment the monitor appears. The compositor
# sees the connector immediately; the kernel then reads the EDID, fills in the
# ELD, and wireplumber notices and switches the card's profile to one with a
# digital output on it. That chain takes a second or two, and a one-shot check
# fired from the hotplug event reliably finds nothing at all.
#
# ── WHAT IT WILL NOT DO ─────────────────────────────────────────────────────
#
# It never moves audio away from a sink the user chose by hand SINCE the last
# time it acted — see PREV below. Grabbing the default sink is rude, and a rule
# that overrode a deliberate choice would have to be switched off permanently by
# anyone who ever plugs in a screen and wants sound to stay on their headphones.
#
# ⚠ "Since it last acted" has to survive the screen SLEEPING. A TV in standby
# drops hotplug, so DPMS and resume look exactly like unplug + plug: `restore`
# then `follow`. Up to 651 `restore` saw the hand pick, deleted the state as
# "served its purpose", and the next `follow` found no state, took the speakers
# for a fresh start and moved sound back to the TV. Every wake undid the pick.
# So moving sound off a screen is now remembered as a DECLINE of that screen
# (keyed by the display's ELD name), and `follow` leaves a declined screen
# alone until the user picks it again by hand.
#
# ── WHICH "DEFAULT" ─────────────────────────────────────────────────────────
#
# `wpctl set-default` does not merely point the audio somewhere: it writes
# WirePlumber's `default.configured.audio.sink` — the user's CHOICE, which wins
# by +30000 over anything that turns up later, a bluetooth headset included. Two
# consequences, both of which 651 and earlier got wrong:
#
#   * A hand pick is seen in that key, not in @DEFAULT_AUDIO_SINK@. The actual
#     default falls back to the speakers on its own the moment the screen's
#     sink disappears, so comparing against it read every unplug as "the user
#     moved it" and left the screen pinned for good.
#   * `restore` puts back what the key said BEFORE `follow` — deleting it when
#     there was none — rather than pinning the old sink as a fresh choice. A
#     fresh pin of the speakers is what silently stopped a headset from taking
#     over on connect (the same bug synui-eq had, synui 313).
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
# https://github.com/velle999/SYNAPSE
set -uo pipefail

STATE_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/synui"
# key=value, every key optional:
#   set=       the sink `follow` pinned; empty when it has not acted
#   screen=    the screen it pinned it for (see screen_key)
#   prev_pin=  default.configured.audio.sink before that — EMPTY IS A VALUE,
#              "there was no pin", so the line is written even when empty
#   prev=      the sink that was playing before, for the messages and for state
#              files written before prev_pin existed
#   declined=  a screen the user moved sound off by hand; one line per screen
PREV="$STATE_DIR/hdmi-audio.state"
# Declines are kept per screen so a laptop that visits two TVs keeps both
# answers. The oldest falls off past this many.
DECLINED_MAX=8

ELD_DIR="${SYNUI_ELD_DIR:-/proc/asound}"

# How long to wait for the sink to turn up, and how often to look. 8s covers a
# cold TV negotiating HDCP; the loop exits the moment it finds one, so the
# normal case costs a fraction of that.
WAIT_SECS="${SYNUI_HDMI_WAIT:-8}"
POLL_SECS=0.5

need() { command -v "$1" >/dev/null 2>&1; }

# ── Is a display with audio actually attached? ──────────────────────────────
#
# Prints "<card> <pin> <name>" for each live ELD, or nothing. `monitor_name` is
# optional even on a valid ELD (a few displays leave it empty), so it is filled
# in rather than required — an unnamed screen is still a screen.
live_elds() {
    local f card pin present valid name
    for f in "$ELD_DIR"/card*/eld#*; do
        [[ -e $f ]] || continue
        present=$(awk '$1=="monitor_present"{print $2}' "$f" 2>/dev/null)
        valid=$(awk '$1=="eld_valid"{print $2}' "$f" 2>/dev/null)
        [[ $present == 1 && $valid == 1 ]] || continue
        name=$(awk '$1=="monitor_name"{$1=""; sub(/^[ \t]+/,""); print}' "$f" 2>/dev/null)
        card=${f%/eld#*}; card=${card##*/card}
        pin=${f##*eld#}
        printf '%s %s %s\n' "$card" "$pin" "${name:-display}"
    done
}

has_live_eld() { [[ -n "$(live_elds)" ]]; }

# What a decline is remembered against: the names of the displays attached
# now. Not the sink — a laptop's one HDMI sink is the same node for every TV
# it is ever plugged into, and turning one TV down must not turn down the
# monitor at work.
screen_key() {
    live_elds | cut -d' ' -f3- | sort -u | paste -sd, -
}

# ── The graph ───────────────────────────────────────────────────────────────
#
# pw-dump + python3 rather than `wpctl status`: wpctl's output is a tree drawn
# for humans, and parsing it means depending on its indentation. jq would be the
# other option and is not installed on a stock SynapseOS.
#
# A sink counts as digital-display audio when its ALSA path or its profile says
# so — `api.alsa.path` is `hdmi:0` on the HDMI pins and `front:1` on the analog
# one, and the profile description carries "HDMI" or "Digital". Both are checked
# because a DisplayPort sink is not always spelled "hdmi" anywhere but the path.
pw_sinks() {   # -> "<id>\t<node.name>\t<description>\t<digital 0|1>" per line
    need pw-dump || return 1
    pw-dump 2>/dev/null | python3 -c '
import json, sys
try:
    objs = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for o in objs:
    if o.get("type") != "PipeWire:Interface:Node":
        continue
    p = o.get("info", {}).get("props", {})
    if p.get("media.class") != "Audio/Sink":
        continue
    blob = " ".join(str(p.get(k, "")) for k in
                    ("api.alsa.path", "device.profile.description",
                     "node.name", "node.description")).lower()
    digital = any(w in blob for w in ("hdmi", "displayport", "digital"))
    print("%s\t%s\t%s\t%d" % (o["id"], p.get("node.name", ""),
                              p.get("node.description", ""), digital))
' 2>/dev/null
}

default_sink_name() {
    need wpctl || return 1
    # `wpctl inspect @DEFAULT_AUDIO_SINK@` names it without any tree parsing.
    wpctl inspect @DEFAULT_AUDIO_SINK@ 2>/dev/null |
        awk -F'"' '/node\.name/ { print $2; exit }'
}

sink_id_by_name() {   # <node.name>
    pw_sinks | awk -F'\t' -v n="$1" '$2 == n { print $1; exit }'
}

# default.configured.audio.sink — see "WHICH DEFAULT" above. ⚠ The JSON has
# two spellings: pactl and wpctl write `{ "name": "x" }`, WirePlumber's state
# file restores compact `{"name":"x"}`. A reader matching one form returns
# empty for the other, which is indistinguishable from "no pin".
configured_sink() {
    need pw-metadata || return 0
    pw-metadata 0 default.configured.audio.sink 2>/dev/null |
        sed -n "/key:'default.configured.audio.sink'/s/.*\"name\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p"
}

set_configured_sink() {   # <node.name>, or "" for no pin
    need pw-metadata || return 1
    if [[ -n $1 ]]; then
        pw-metadata 0 default.configured.audio.sink \
            "{ \"name\": \"$1\" }" Spa:String:JSON >/dev/null 2>&1
    else
        pw-metadata -d 0 default.configured.audio.sink >/dev/null 2>&1
    fi
}

# ── The state file ──────────────────────────────────────────────────────────

st_set="" st_screen="" st_prev="" st_prev_pin="" st_has_prev_pin=0
st_declined=()

load_state() {
    st_set="" st_screen="" st_prev="" st_prev_pin="" st_has_prev_pin=0
    st_declined=()
    [[ -f $PREV ]] || return 0
    local k v
    while IFS='=' read -r k v; do
        case "$k" in
            set)      st_set=$v ;;
            screen)   st_screen=$v ;;
            prev)     st_prev=$v ;;
            prev_pin) st_prev_pin=$v; st_has_prev_pin=1 ;;
            declined) [[ -n $v ]] && st_declined+=("$v") ;;
        esac
    done < "$PREV"
}

# Writes what is held, or removes the file when nothing is.
save_state() {
    if [[ -z $st_set && ${#st_declined[@]} -eq 0 ]]; then
        rm -f "$PREV"
        return 0
    fi
    mkdir -p "$STATE_DIR" 2>/dev/null
    local d tmp="$PREV.tmp.$$"
    {
        if [[ -n $st_set ]]; then
            printf 'set=%s\nscreen=%s\nprev=%s\n' "$st_set" "$st_screen" "$st_prev"
            (( st_has_prev_pin )) && printf 'prev_pin=%s\n' "$st_prev_pin"
        fi
        for d in "${st_declined[@]}"; do printf 'declined=%s\n' "$d"; done
    } > "$tmp" && mv -f "$tmp" "$PREV"
}

clear_acted() { st_set="" st_screen="" st_prev="" st_prev_pin="" st_has_prev_pin=0; }

is_declined() {   # <screen key>
    local d
    for d in "${st_declined[@]}"; do [[ $d == "$1" ]] && return 0; done
    return 1
}

drop_declined() {   # <screen key>
    local d keep=()
    for d in "${st_declined[@]}"; do [[ $d == "$1" ]] || keep+=("$d"); done
    st_declined=("${keep[@]}")
}

add_declined() {   # <screen key> — newest last, oldest dropped past the cap
    [[ -n $1 ]] || return 0
    drop_declined "$1"
    st_declined+=("$1")
    while (( ${#st_declined[@]} > DECLINED_MAX )); do
        st_declined=("${st_declined[@]:1}")
    done
}

first_digital_sink() {   # -> "<id>\t<node.name>\t<description>"
    pw_sinks | awk -F'\t' '$4 == 1 { print $1 "\t" $2 "\t" $3; exit }'
}

# ── Actions ─────────────────────────────────────────────────────────────────

cmd_follow() {
    has_live_eld || { echo "synui-hdmi-audio: no display with audio attached"; return 0; }

    local screen; screen=$(screen_key)
    load_state

    # Wait for the sink. See "WHY IT WAITS" above.
    local waited=0 row=""
    while :; do
        row=$(first_digital_sink)
        [[ -n $row ]] && break
        # bash cannot compare floats; count in halves of a second.
        (( waited >= WAIT_SECS * 2 )) && break
        sleep "$POLL_SECS"
        waited=$((waited + 1))
    done

    if [[ -z $row ]]; then
        echo "synui-hdmi-audio: a display with audio is attached but no digital" \
             "sink appeared within ${WAIT_SECS}s — leaving the default alone" >&2
        return 0
    fi

    local id name desc
    IFS=$'\t' read -r id name desc <<<"$row"

    local pin cur
    pin=$(configured_sink)
    cur=$(default_sink_name)

    # Already chosen. A pin on this sink that is not ours is the user picking
    # the screen by hand, which withdraws any earlier "no" to it.
    if [[ $pin == "$name" ]]; then
        if [[ $st_set == "$name" ]]; then
            # Ours. The sink is per port, so this may be a different screen on
            # it (swapped while suspended); a later decline is of THIS one.
            if [[ $st_screen != "$screen" ]]; then
                st_screen=$screen
                save_state
            fi
        elif is_declined "$screen"; then
            drop_declined "$screen"
            save_state
        fi
        echo "synui-hdmi-audio: already on $desc"
        return 0
    fi

    # It acted, and the pin has moved since: the screen slept and woke without
    # `restore` getting to see it (the ELD stayed valid through standby, or the
    # helper never ran). Same answer as `restore` gives — a decline. A pin
    # still on st_set is ours, and this is a second screen arriving.
    if [[ -n $st_set && $pin != "$st_set" ]]; then
        add_declined "$st_screen"
        clear_acted
        save_state
    fi

    if is_declined "$screen"; then
        echo "synui-hdmi-audio: sound was moved off ${screen:-this screen} by hand — leaving it"
        return 0
    fi

    [[ $name == "$cur" ]] && { echo "synui-hdmi-audio: already on $desc"; return 0; }

    # Remember where we came from, so `restore` has somewhere to go back to.
    # st_set is empty here unless the pin is still ours, and a pin still ours
    # means one screen's sound is being handed to another: keep
    # the saved state, which describes the machine before ANY screen took it —
    # overwriting it with the first screen would strand the user on a
    # disconnected sink later.
    if [[ -z $st_set ]]; then
        st_prev=$cur
        st_prev_pin=$pin
        st_has_prev_pin=1
    fi
    st_set=$name
    st_screen=$screen
    save_state

    wpctl set-default "$id" 2>/dev/null &&
        echo "synui-hdmi-audio: sound -> $desc" ||
        echo "synui-hdmi-audio: could not set default sink $id" >&2
}

cmd_restore() {
    # Still a display attached? Then this was one screen of several going away
    # and there is nothing to restore to.
    has_live_eld && { echo "synui-hdmi-audio: a display with audio is still attached"; return 0; }

    load_state
    # Nothing it set. Declines stay: a screen in standby is not a screen gone.
    [[ -n $st_set ]] || return 0

    # ⚠ Only undo what we did — and ask the PIN, not the playing sink, which
    # has already fallen back to the speakers if the screen's sink is gone.
    local pin; pin=$(configured_sink)
    if [[ $pin != "$st_set" ]]; then
        add_declined "$st_screen"
        clear_acted
        save_state
        echo "synui-hdmi-audio: default sink was changed by hand — leaving it"
        return 0
    fi

    if (( st_has_prev_pin )); then
        set_configured_sink "$st_prev_pin" &&
            echo "synui-hdmi-audio: sound -> ${st_prev_pin:-the best available output}" ||
            echo "synui-hdmi-audio: could not restore the default sink" >&2
    else
        # A state file from before prev_pin: all it knows is the sink.
        local id; id=$(sink_id_by_name "$st_prev")
        if [[ -n $id ]]; then
            wpctl set-default "$id" 2>/dev/null &&
                echo "synui-hdmi-audio: sound -> $st_prev" ||
                echo "synui-hdmi-audio: could not restore sink $id" >&2
        else
            echo "synui-hdmi-audio: previous sink '$st_prev' is gone" >&2
        fi
    fi
    clear_acted
    save_state
}

cmd_status() {
    echo "elds:"
    live_elds | sed 's/^/  /'
    [[ -n "$(live_elds)" ]] || echo "  (none — no display with audio attached)"
    echo "default=$(default_sink_name)"
    echo "chosen=$(configured_sink)"
    echo "sinks:"
    pw_sinks | awk -F'\t' '{ printf "  %-6s %-52s digital=%s\n", $1, $2, $4 }'
    [[ -f $PREV ]] && { echo "saved:"; sed 's/^/  /' "$PREV"; }
    return 0
}

case "${1:-status}" in
    follow)  cmd_follow  ;;
    restore) cmd_restore ;;
    status)  cmd_status  ;;
    -h|--help) sed -n '2,7p' "$0" ;;
    *) echo "synui-hdmi-audio: unknown command '$1'" >&2; exit 2 ;;
esac
