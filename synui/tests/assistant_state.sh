#!/usr/bin/env bash
# assistant_state.sh — the bar reads the assistant's state file the way vibe
# writes it, and the mixer's microphone meters run only while it is open.
#
# ⛔ 1. MORE THAN ONE PROCESS WRITES assistant.state. The hands-free service
#    and every open chat window each keep their own `wake.<pid>` and
#    `phase.<pid>` lines, and vibe writes a bare `wake` and `phase` summing
#    them up. The bar must read the bare keys and never a numbered one. Before
#    vibe 38 each writer replaced the whole file, so a window that opened or
#    closed wrote `wake = off` over the listening service and the bar dropped
#    its microphone while the microphone was open.
#
#    The patterns are taken out of Assistant.qml and run, not copied here: a
#    copy would go on passing after the module changed.
#
# ⛔ 2. A METER IS A CAPTURE STREAM ON THE MICROPHONE. PwNodePeakMonitor opens
#    one for as long as it is enabled, so an input row's meter must be enabled
#    only while the mixer is on screen, or the bar holds every microphone open
#    for the whole session. And the stream (`quickshell`, "Quickshell Peak
#    Detect") must not be listed under the mixer's own Recording heading.
#
# Static, and cheap, the same as popup_hover_dismiss.sh: running the bar means
# running a desktop, and on the development machine that is the live seat.
#
# Usage: assistant_state.sh /path/to/quickshell-tree
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

QS=${1:?usage: assistant_state.sh /path/to/quickshell-tree}
A="$QS/modules/Assistant.qml"
M="$QS/components/Mixer.qml"
S="$QS/components/MixerSlider.qml"
fails=0

check() {  # check <what> <want> <got>
    if [ "$2" = "$3" ]; then
        printf '  ok    %s\n' "$1"
    else
        printf '  FAIL  %s\n        want: %s\n        got:  %s\n' "$1" "$2" "$3"
        fails=$((fails + 1))
    fi
}

command -v python3 >/dev/null 2>&1 || { echo "SKIP: python3 is not installed."; exit 77; }

echo "the assistant's state, as the bar reads it"

# ── 1. the bare keys, and only those ─────────────────────
# `t.match(/…/m)` in Assistant.qml, for each key. JavaScript's syntax for
# these (\s, \S, ^ $ with m) is the same as Python's.
got=$(python3 - "$A" <<'EOF'
import re, sys
src = open(sys.argv[1], encoding="utf-8").read()
pats = dict((k, p) for p, k in
            ((p, re.match(r"\^\\s\*(\w+)", p).group(1))
             for p in re.findall(r"\.match\(/(.+?)/m\)", src)))
state = """# Written by vibe.
wake = on
phase = working
phase.4242 = speaking
wake.4242 = off
wake.977 = on
phase.977 = working
"""
for key in ("wake", "phase"):
    p = pats.get(key)
    if p is None:
        print(f"{key}=MISSING")
        continue
    hits = re.findall(p, state, re.M)
    print(f"{key}={','.join(hits)}")
EOF
)
check "Assistant.qml reads the bare wake and phase, never a numbered line" \
      "wake=on phase=working" "$(echo $got)"

# Every phase vibe writes has a state on the bar.
for ph in working speaking; do
    n=$(grep -c "assistantState.phase === \"$ph\"" "$A")
    check "the bar has a state for phase = $ph" "1" "$n"
done

# ── 2. the meters ────────────────────────────────────────
en=$(grep -E '^\s*enabled:' "$S" | grep -c 'row.metering')
check "a row's meter runs only while it is told to (enabled: …metering)" "1" "$en"

wired=$(awk '/Input devices/,/Application streams/' "$M" | grep -c 'metering: mixer.visible')
check "the mixer turns its input meters on only while it is visible" "1" "$wired"

own=$(grep -A2 'readonly property var capture:' "$M" | grep -c 'n.name !== "quickshell"')
check "the meters' own capture streams are not listed under Recording" "1" "$own"

echo
[ "$fails" -eq 0 ] && echo "all assistant/meter checks passed" || echo "$fails check(s) failed"
[ "$fails" -eq 0 ]
