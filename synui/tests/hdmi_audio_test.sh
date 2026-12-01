#!/bin/bash
# hdmi_audio_test.sh — synui-hdmi-audio against a fake graph.
#
#   hdmi_audio_test.sh <path/to/synui-hdmi-audio.sh>
#
# wpctl, pw-dump and pw-metadata are stubs on PATH over a world kept in files:
# the sinks present, and default.configured.audio.sink (the PIN). The actual
# default follows the pin when its sink is present and otherwise falls back to
# the first non-digital sink, as WirePlumber's priorities do on a laptop. The
# ELD tree is SYNUI_ELD_DIR. Nothing here reaches the real PipeWire graph.
#
# What it pins, above all: a hand pick of the speakers survives the TV
# sleeping and waking. Up to synui 651 a TV in standby (= restore, then
# follow) moved sound back to the TV every time.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

SCRIPT=${1:?usage: hdmi_audio_test.sh <synui-hdmi-audio.sh>}
[[ -r $SCRIPT ]] || { echo "no script at $SCRIPT" >&2; exit 2; }

W=$(mktemp -d "${TMPDIR:-/tmp}/hdmi-audio-test.XXXXXX")
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/bin" "$W/eld/card1" "$W/config"

SPK=alsa_output.pci-0000_00_1f.3.analog-stereo
TV=alsa_output.pci-0000_00_1f.3.hdmi-stereo
BT=bluez_output.00_11_22_33_44_55.1

# ── the stubs ───────────────────────────────────────────────────────────────
# $W/sinks: "<id>\t<node.name>\t<description>\t<digital 0|1>" per line
# $W/pin:   the configured sink's name; absent = no pin

cat > "$W/bin/pw-dump" <<'EOF'
#!/bin/bash
python3 -I - "$HDMI_TEST_W/sinks" <<'PY'
import json, sys
out = []
try:
    rows = [l.rstrip("\n").split("\t") for l in open(sys.argv[1]) if l.strip()]
except FileNotFoundError:
    rows = []
for i, name, desc, digital in rows:
    out.append({"id": int(i), "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink",
                                   "node.name": name, "node.description": desc,
                                   "api.alsa.path": "hdmi:0" if digital == "1" else "front:0"}}})
print(json.dumps(out))
PY
EOF

cat > "$W/bin/pw-metadata" <<'EOF'
#!/bin/bash
# pw-metadata [-d] 0 default.configured.audio.sink [value type]
del=0; [[ ${1:-} == -d ]] && { del=1; shift; }
key=${2:-}
[[ $key == default.configured.audio.sink ]] || exit 0
if (( del )); then rm -f "$HDMI_TEST_W/pin"; exit 0; fi
if [[ $# -ge 3 ]]; then
    printf '%s\n' "$3" | sed -n 's/.*"name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' > "$HDMI_TEST_W/pin"
    exit 0
fi
[[ -s $HDMI_TEST_W/pin ]] || exit 0
# WirePlumber's own compact spelling, which a reader must also accept.
printf "update: id:0 key:'default.configured.audio.sink' value:'{\"name\":\"%s\"}' type:'Spa:String:JSON'\n" \
    "$(cat "$HDMI_TEST_W/pin")"
EOF

cat > "$W/bin/wpctl" <<'EOF'
#!/bin/bash
S=$HDMI_TEST_W/sinks
case "${1:-}" in
inspect)
    pin=$(cat "$HDMI_TEST_W/pin" 2>/dev/null)
    cur=""
    [[ -n $pin ]] && cur=$(awk -F'\t' -v n="$pin" '$2 == n { print $2; exit }' "$S")
    [[ -n $cur ]] || cur=$(awk -F'\t' '$4 == 0 { print $2; exit }' "$S")
    [[ -n $cur ]] || exit 1
    printf 'id 1, type PipeWire:Interface:Node\n  * node.name = "%s"\n' "$cur"
    ;;
set-default)
    name=$(awk -F'\t' -v i="$2" '$1 == i { print $2; exit }' "$S")
    [[ -n $name ]] || exit 1
    printf '%s\n' "$name" > "$HDMI_TEST_W/pin"
    ;;
esac
EOF
chmod +x "$W/bin"/*

export HDMI_TEST_W=$W
export PATH="$W/bin:$PATH"
export XDG_CONFIG_HOME=$W/config
export SYNUI_ELD_DIR=$W/eld
export SYNUI_HDMI_WAIT=0

# ── the world ───────────────────────────────────────────────────────────────
sinks_add() { printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" >> "$W/sinks"; }
sinks_del() { awk -F'\t' -v n="$1" '$2 != n' "$W/sinks" > "$W/sinks.new"; mv "$W/sinks.new" "$W/sinks"; }
pin()       { cat "$W/pin" 2>/dev/null; }
pick()      { printf '%s\n' "$1" > "$W/pin"; }      # the user, in the mixer

screen_on() {   # <monitor name> — HPD up, ELD filled, sink appears
    printf 'monitor_present\t\t1\neld_valid\t\t1\nmonitor_name\t\t%s\n' "$1" > "$W/eld/card1/eld#0"
    sinks_del "$TV"; sinks_add 52 "$TV" "HDMI / DisplayPort" 1
}
screen_off() {  # standby or unplug: the same to the kernel
    printf 'monitor_present\t\t0\neld_valid\t\t0\n' > "$W/eld/card1/eld#0"
    sinks_del "$TV"
}
reset_world() {
    rm -f "$W/sinks" "$W/pin" "$W/config/synui/hdmi-audio.state"
    printf 'monitor_present\t\t0\neld_valid\t\t0\n' > "$W/eld/card1/eld#0"
    sinks_add 50 "$SPK" "Speakers" 0
}

follow()  { bash "$SCRIPT" follow  >/dev/null 2>&1; }
restore() { bash "$SCRIPT" restore >/dev/null 2>&1; }

fails=0
check() {   # <description> <expected pin> — "" means no pin
    local got; got=$(pin)
    if [[ $got == "$2" ]]; then
        echo "ok   $1"
    else
        echo "FAIL $1: pin is '${got:-<none>}', want '${2:-<none>}'"
        fails=$((fails + 1))
    fi
}

# 1. Plugged in with nothing chosen: sound follows; unplugged: no pin is left
#    behind, so a headset can still take over on connect.
reset_world
screen_on "LG TV"; follow
check "plugging in a screen moves sound to it" "$TV"
screen_off; restore
check "unplugging leaves no pin when there was none before" ""
[[ -e $W/config/synui/hdmi-audio.state ]] &&
    { echo "FAIL state file left behind after a clean restore"; fails=$((fails + 1)); }

# 2. A pin chosen before plugging in is the one put back.
reset_world
pick "$BT"
screen_on "LG TV"; follow
check "a screen takes sound over a pinned headset" "$TV"
screen_off; restore
check "unplugging puts the earlier pin back, not the playing sink" "$BT"

# 3. THE BUG: the speakers picked by hand while on the TV survive the TV
#    sleeping and waking.
reset_world
screen_on "LG TV"; follow
pick "$SPK"
screen_off; restore
check "the TV sleeping keeps the hand-picked speakers" "$SPK"
screen_on "LG TV"; follow
check "the TV waking does not take sound back" "$SPK"
screen_off; restore; screen_on "LG TV"; follow
check "nor the next wake" "$SPK"

# 4. The same, when standby keeps the ELD valid and restore never acts.
reset_world
screen_on "LG TV"; follow
pick "$SPK"
restore                                   # ELD still live: a no-op
follow
check "a wake that skipped restore does not take sound back" "$SPK"

# 5. Picking the TV again by hand withdraws the decline; after the next
#    unplug, the TV follows again.
reset_world
screen_on "LG TV"; follow; pick "$SPK"; screen_off; restore
screen_on "LG TV"; follow
pick "$TV"; follow
check "picking the TV by hand is kept" "$TV"
grep -q '^declined=LG TV$' "$W/config/synui/hdmi-audio.state" 2>/dev/null &&
    { echo "FAIL picking the TV by hand did not withdraw the decline"; fails=$((fails + 1)); }

# 6. A decline is of one screen: a different display still gets sound.
reset_world
screen_on "LG TV"; follow; pick "$SPK"; screen_off; restore
screen_on "Office Monitor"; follow
check "declining one TV does not decline another screen" "$TV"

# 7. Unplug racing the sink: the TV's sink is already gone and the playing
#    sink has fallen back to the speakers, but the pin is still ours. That is
#    not a hand pick. Up to 651 it read as one and left the TV pinned.
reset_world
screen_on "LG TV"; follow
screen_off; restore
check "an unplug is not mistaken for a hand pick" ""

# 8. A state file from before prev_pin restores the sink it names.
reset_world
screen_on "LG TV"; follow
printf 'prev=%s\nset=%s\n' "$SPK" "$TV" > "$W/config/synui/hdmi-audio.state"
screen_off; restore
check "an old state file still restores its sink" "$SPK"

if (( fails )); then echo "hdmi_audio_test: $fails failure(s)"; exit 1; fi
echo "hdmi_audio_test: OK"
