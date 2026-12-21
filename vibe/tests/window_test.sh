#!/bin/bash
# window_test.sh — the assistant window, loaded for real and measured.
#
# ⛔ WHAT THIS EXISTS TO CATCH. The header shipped as one Row anchored to the
# right edge of the window. That fits at 820 wide and runs off the LEFT at 420:
# dragged to its minimum the window drew `efault ▾` where the persona chip was,
# and the model name — anchored between the left edge and a Row wider than the
# window — had negative width and was not drawn at all. Nothing failed, nothing
# was logged, and every static check passed, because a QML Row is perfectly
# happy to be wider than its parent.
#
# So the header is MEASURED here, at the size the window actually opens at.
#
# ⚠ `ReferenceError|TypeError`, NOT `Error:`. A QML file with a missing property
# loads, draws, and reports it as a warning on stderr; grepping for "Error:"
# finds nothing and the test goes green over a window that came up empty.
#
# ⚠ QT_ASSUME_STDERR_HAS_CONSOLE=1 or console.log() prints NOTHING and every
# check below reads as an empty answer — a green suite that tested silence.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later
set -u

HERE=$(cd "$(dirname "$0")/.." && pwd)
QML="$HERE/data/vibe.qml"
fails=0

check() {  # check <what> <want> <got>
    if [ "$2" = "$3" ]; then
        echo "  ok    $1"
    else
        echo "  FAIL  $1"
        echo "        want: $2"
        echo "        got:  $3"
        fails=$((fails + 1))
    fi
}

if ! command -v quickshell >/dev/null 2>&1; then
    echo "  skip  quickshell not installed, cannot load the window"
    exit 0
fi

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/home/.config/synui" "$T/run"

# ⛔ THE DESKTOP FONT IS THE CONDITION, AND WITHOUT IT THIS TEST IS THEATRE.
# Offscreen Qt defaults to a narrow sans at 100%, and the header that shipped
# FITS under those: measured against the default font the broken layout came
# back at ctrls.x = 118, comfortably inside the window. velle's desktop is
# JetBrains Mono at 115% — every label half again as wide — and the same header
# came back at ctrls.x = -8, drawn off the left edge, which is the screenshot.
# A window test that does not wear the desktop's font tests a window nobody has.
printf 'family=JetBrains Mono\nsize=12\nmono=yes\nscale=115\n' \
    > "$T/home/.config/synui/font.state"

# A stand-in engine. It speaks the protocol and loads no model: what is under
# test is the window, and a window that needs a GPU to be checked is a window
# nobody checks.
cat > "$T/vibe" <<'STUB'
#!/bin/bash
printf 'S\tbackend\tsynapd\n'
printf 'S\tmodel\tsynapd (local)\n'
printf 'S\tcloud\tno\n'
printf 'S\tmode\tauto\n'
printf 'S\tpersona\tdefault\n'
printf 'S\tpersonas\tdefault coach mentor\n'
printf 'V\tspeak\tyes\n'
printf 'V\tlisten\tyes\n'
printf 'V\treading\tno\n'
printf 'V\twake\toff\n'
printf 'P\ttodos\t[{"id":1,"text":"buy milk","status":"todo","prio":2,"due":"","project":"inbox"},{"id":2,"text":"ship 25","status":"done","prio":1,"due":"","project":"inbox"}]\n'
printf 'P\thabits\t[{"id":1,"name":"read","icon":"*","streak":3,"today":true,"week":"..#.#.#"}]\n'
printf 'P\tgoals\t[{"id":1,"title":"ship the release","progress":40}]\n'
printf 'P\tstats\t{"total":2,"done":1,"active":1,"overdue":0,"today_done":1,"completion_rate":50.0}\n'
cat > /dev/null
STUB
chmod +x "$T/vibe"

# The probe: the shipping file, with a timer appended that reports and quits.
# ⚠ The report is taken from the REAL file — a replica of the header would be a
# second layout, and the one that goes wrong is always the one nobody copied.
probe() {  # probe <width> <height>
    awk -v w="$1" -v h="$2" 'BEGIN{RS="\0"} {
        n = match($0, /}[ \t\r\n]*$/)
        printf "%s\n    Component.onCompleted: { root.width = %s; root.height = %s }\n    Timer { running: true; interval: 1500; repeat: false; onTriggered: {\n", substr($0,1,n-1), w, h
        printf "        console.log(\"WIDTH=\"  + root.width)\n"
        printf "        console.log(\"HEAD=\"   + Math.round(ctrls.x + ctrls.width) + \"/\" + Math.round(head.width))\n"
        printf "        console.log(\"LEFT=\"   + Math.round(ctrls.x))\n"
        printf "        console.log(\"BURGER=\" + Math.round(burger.x + burger.width))\n"
        printf "        console.log(\"PANEL=\"  + root.panelOn)\n"
        printf "        console.log(\"TODOS=\"  + todos.count + \",\" + habits.count + \",\" + goals.count)\n"
        printf "        console.log(\"GOAL=\"   + (goals.count ? goals.get(0).progress : -1))\n"
        printf "        console.log(\"FS=\"     + fsBtn.visible + \",\" + Math.round(fsBtn.width))\n"
        printf "        console.log(\"FSLABEL=\" + root.roomForLabels)\n"
        # ⛔ A MENU THAT ELIDES ITS OWN LABELS. `Hide the companion p…` is a row
        # that has stopped saying what it does — and a Menu here does NOT grow
        # for its rows, so the width is computed from the text and every part of
        # the padding has to be counted. It came out short three separate times,
        # each looking fixed until it was looked at.
        printf "        var bad = 0\n"
        printf "        var menus = [mainMenu, modeMenu]\n"
        printf "        for (var mi = 0; mi < menus.length; mi++) {\n"
        printf "            menus[mi].measure()\n"
        printf "            for (var i = 0; i < menus[mi].count; i++) {\n"
        printf "                var it = menus[mi].itemAt(i)\n"
        printf "                if (it && it.text && it.contentItem.width < it.contentItem.contentWidth) bad++\n"
        printf "            } }\n"
        printf "        console.log(\"MENUFIT=\" + bad)\n"
        printf "        Qt.quit() } }\n%s", substr($0,n)
    }' "$QML" > "$T/probe.qml"

    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/probe.qml" 2>&1
}

field() { sed -n "s/.*$1=\([^ ]*\).*/\1/p" <<<"$2" | head -1; }

echo "the assistant window"

# ── the small box, which is the size it opens at ────────────────────────────
small=$(probe 460 380)

bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$small")
check "the window loads with no QML errors" "0" "$bad"

# ⛔ THE ONE THAT WOULD HAVE CAUGHT IT. `ctrls.x` is where the right-hand
# controls begin; below zero they are drawn off the left edge of the window and
# the first of them is cut in half, which is exactly what shipped.
left=$(field LEFT "$small")
if [ -n "$left" ] && [ "$left" -gt 0 ] 2>/dev/null; then
    check "the header controls start inside the window at 460 wide" "yes" "yes"
else
    check "the header controls start inside the window at 460 wide" "yes" "no (x=$left)"
fi

# …and clear of the menu button, so the model name between them has room.
burger=$(field BURGER "$small")
if [ -n "$left" ] && [ -n "$burger" ] && [ "$left" -gt "$burger" ] 2>/dev/null; then
    check "the model name has room between the menu and the controls" "yes" "yes"
else
    check "the model name has room between the menu and the controls" "yes" \
          "no (menu ends $burger, controls start $left)"
fi

check "the controls end at the window's right edge" "$(field HEAD "$small" | cut -d/ -f2)" \
      "$(field HEAD "$small" | cut -d/ -f1 | awk '{print $1 + 12}')"

check "full size is a button, and it is on screen" "true" \
      "$(field FS "$small" | cut -d, -f1)"

# ⛔ A BUTTON IS ITS OWN LABEL. `⤢` alone in the dim colour every other chip
# uses is what shipped, and velle looked at it and asked for a full-size button
# — so at the size the window opens at, it carries the word.
check "full size carries its word at the default size" "true" \
      "$(field FSLABEL "$small")"

check "no menu row is cut off by its own menu" "0" "$(field MENUFIT "$small")"

check "the companion records reached the window" "2,1,1" "$(field TODOS "$small")"
check "a goal's progress survives the wire" "40" "$(field GOAL "$small")"

# ⚠ NO PANEL ON THE SMALL BOX. 320 pixels of sidebar in a 460-pixel window is
# the window; the ☰ menu is the way in at this size and it names every list.
check "no companion panel on the small box" "false" "$(field PANEL "$small")"

# ── the smallest the window goes ────────────────────────────────────────────
#
# ⚠ THE MINIMUM IS THE CASE THAT BROKE. velle's screenshot was the window
# dragged until it stopped, which is this size and not the default one.
tiny=$(probe 360 260)
left=$(field LEFT "$tiny")
if [ -n "$left" ] && [ "$left" -gt 0 ] 2>/dev/null; then
    check "the header fits at the window's minimum width" "yes" "yes"
else
    check "the header fits at the window's minimum width" "yes" "no (x=$left)"
fi
check "full size is still reachable at the minimum" "true" \
      "$(field FS "$tiny" | cut -d, -f1)"

# ── full size ───────────────────────────────────────────────────────────────
big=$(probe 1200 800)
bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$big")
check "the window loads at full size with no QML errors" "0" "$bad"
check "the companion panel opens where there is room" "true" "$(field PANEL "$big")"

left=$(field LEFT "$big")
if [ -n "$left" ] && [ "$left" -gt 0 ] 2>/dev/null; then
    check "the header still fits at 1200 wide" "yes" "yes"
else
    check "the header still fits at 1200 wide" "yes" "no (x=$left)"
fi

# ── workflows: a run watched in the chat, and the editor ────────────────────
#
# The records are the engine's own: the layout comes from vibe/flow_view.py,
# so a box the window cannot place is a box the engine sent.
python3 - "$HERE" > "$T/flowdata.js" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
from vibe import flows, flow_view as fv
crew = {"researcher": {"role": "finds things out", "level": 3},
        "coder": {"role": "writes code", "level": 2}, "writer": {"role": "writes", "level": 1},
        "reviewer": {"role": "checks", "level": 1}, "assistant": {"role": "the assistant", "level": 1}}
line = 'researcher > route(code: coder, "invoice, receipt": writer, else: assistant) > loop(writer > reviewer, 3)'
lay = fv.layout(flows.parse(line), crew)
reply = {"for": "open", "name": "notes", "line": line, "layout": lay, "description": "d",
         "budget": "", "wait": "10", "error": "",
         "members": [{"name": n, **v} for n, v in crew.items()], "flows": [], "presets": []}
evs = [{"ev": "start", "run": "j1", "flow": "notes", "line": line, "layout": lay},
       {"ev": "step", "run": "j1", "at": "0.0", "who": "researcher", "state": "done"},
       {"ev": "lane", "run": "j1", "at": "0.1", "lane": 0, "to": "0.1.0"},
       {"ev": "step", "run": "j1", "at": "0.1.0.0", "who": "coder", "state": "done"},
       {"ev": "pass", "run": "j1", "at": "0.2", "n": 2, "of": 3},
       {"ev": "step", "run": "j1", "at": "0.2.0", "who": "writer", "state": "working"},
       {"ev": "start", "run": "j2", "flow": "short", "line": "researcher",
        "layout": fv.layout(flows.parse("researcher"), crew)},
       {"ev": "step", "run": "j2", "at": "0.0", "who": "researcher", "state": "done"},
       {"ev": "end", "run": "j2", "status": "done", "why": "", "partial": False, "handoff": ""}]
print("var REPLY = %s; var EVS = %s;" % (json.dumps(reply), json.dumps(evs)))
PY

flowprobe() {  # flowprobe <width> <height>
    python3 - "$QML" "$T/flowdata.js" "$1" "$2" > "$T/flowprobe.qml" <<'PY'
import sys
src, data, w, h = open(sys.argv[1]).read(), open(sys.argv[2]).read(), sys.argv[3], sys.argv[4]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function probeData() { %s return [REPLY, EVS] }
    Timer { running: true; interval: 1200; onTriggered: {
        var d = root.probeData()
        root.onFlowReply(d[0]); root.editorOn = true; root.feSel = "0.2"
        for (var i = 0; i < d[1].length; i++) root.onWatch(d[1][i])
        probe2.start() } }
    Timer { id: probe2; interval: 800; onTriggered: {
        var r1 = root.flowRuns["j1"], r2 = root.flowRuns["j2"], skipped = 0
        for (var k in r1.states) if (r1.states[k] === "skipped") skipped++
        console.log("FLOWROWS=" + log.count)
        console.log("RUN2=" + r2.status + "," + r2.states["out"])
        console.log("SKIPPED=" + skipped + "," + r1.states["0.1.0"] + "," + r1.notes["0.2"].replace(/ /g, "_"))
        console.log("CLOSE=" + Math.round(feClose.x + feClose.width) + "/" + Math.round(flowEditor.width))
        console.log("CHOSEN=" + flowEditor.what + "," + feView.selected)
        Qt.quit() } }
""" % (w, h, data) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/flowprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    fl=$(flowprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$fl")
    check "a watched run and the editor load with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$fl" | head -5
    check "two runs are two rows in the chat at $w wide" "2" "$(field FLOWROWS "$fl")"
    close=$(field CLOSE "$fl")
    if [ -n "$close" ] && [ "${close%/*}" -le "${close#*/}" ] 2>/dev/null; then
        check "the editor's Close is inside the window at $w wide" "yes" "yes"
    else
        check "the editor's Close is inside the window at $w wide" "yes" "no ($close)"
    fi
done
check "a finished run says so, and its answer is out" "done,done" "$(field RUN2 "$fl")"
# The lane taken is lit; the two not taken, and their steps, are dimmed.
check "a route's lanes not taken are dimmed, the one taken lit, the loop's pass noted" \
      "4,done,pass_2_of_3" "$(field SKIPPED "$fl")"
check "a box chosen in the editor is the box its toolbar acts on" "loop,0.2" "$(field CHOSEN "$fl")"

# ── what feedback taught: the cards and the list (vibe/learn.py) ────────────
# The records are the engine's own, made by learn.py against a scratch ledger:
# a rating with words, a rule, a briefed turn, and the list.
python3 - "$HERE" "$T" > "$T/learndata.js" <<'PY'
import json, os, sys
sys.path.insert(0, sys.argv[1])
os.environ["VIBE_JOBS_DB"] = os.path.join(sys.argv[2], "learn-jobs.db")
os.environ["XDG_CONFIG_HOME"] = os.path.join(sys.argv[2], "learn-config")
from vibe import learn
a = learn.record("j1", learn.DOWN, words="too long, three bullets at most",
                 task="summarise the release notes", agents=["assistant", "writer"])
b = learn.add_rule("always answer in metric")
shown = learn.brief("openrouter", "anything")["shown"] * 3
rows = [{"id": x["id"], "verdict": x["verdict"], "task": x["task"], "agents": x["agents"],
         "at": str(x["updated"])[:16], "used": x["used"], **learn.show(x)} for x in learn.lessons()]
recs = [{"kind": "learned", **a}, {"kind": "learned", **b},
        {"kind": "briefed", "rules": shown},
        {"kind": "list", "on": True, "lessons": rows * 8},
        {"kind": "undone", "id": a["id"], "what": "removed", "text": a["text"]}]
print("var LRECS = %s;" % json.dumps([json.dumps(r) for r in recs]))
PY

learnprobe() {  # learnprobe <width> <height>
    python3 - "$QML" "$T/learndata.js" "$1" "$2" > "$T/learnprobe.qml" <<'PY'
import sys
src, data, w, h = open(sys.argv[1]).read(), open(sys.argv[2]).read(), sys.argv[3], sys.argv[4]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function learnData() { %s return LRECS }
    function cardOf(i) {
        var t = chat.itemAtIndex(i)
        if (!t) return null
        for (var k = 0; k < t.children.length; k++)
            if (t.children[k].item && t.children[k].item.d !== undefined) return t.children[k].item
        return null
    }
    Timer { running: true; interval: 1200; onTriggered: {
        var d = root.learnData()
        for (var i = 0; i < 3; i++) root.onRecord("L\\t" + encodeURIComponent(d[i]))
        root.openLessons()
        root.onRecord("L\\t" + encodeURIComponent(d[3]))
        learn2.start() } }
    Timer { id: learn2; interval: 600; onTriggered: {
        var d = root.learnData()
        var c0 = root.cardOf(0), c1 = root.cardOf(1), c2 = root.cardOf(2)
        console.log("LEARNROWS=" + log.count + "," + log.get(0).kind + "," + log.get(2).kind)
        console.log("CARDH=" + (c0 && c0.height > root.ui(30) ? "ok" : "short:" + (c0 ? c0.height : -1))
                    + "," + (c2 && c2.height > root.ui(40) ? "ok" : "short:" + (c2 ? c2.height : -1)))
        console.log("UNDO=" + (c0 ? Math.round(c0.undoRight) + "/" + Math.round(c0.width) : "none"))
        console.log("WHO=" + (c0 ? c0.who.replace(/ /g, "_") : "") + "," + (c1 ? c1.who.replace(/ /g, "_") : ""))
        console.log("MORE=" + (c2 ? c2.shownN + "/" + c2.rules.length : ""))
        root.onRecord("L\\t" + encodeURIComponent(d[4]))
        console.log("GONE=" + (c0 ? c0.gone : "") + "," + (c1 ? c1.gone : ""))
        console.log("LIST=" + lvList.count + "," + lessonsView.visible)
        console.log("LCLOSE=" + Math.round(lvClose.x + lvClose.width) + "/" + Math.round(lessonsView.width))
        console.log("LADD=" + Math.round(lvAdd.x + lvAddBtn.x + lvAddBtn.width) + "/" + Math.round(lessonsView.width))
        Qt.quit() } }
""" % (w, h, data) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/learnprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    lp=$(learnprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$lp")
    check "the learned and briefed cards load with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$lp" | head -5
    check "two lessons and a briefing are three cards at $w wide" "3,learned,briefed" "$(field LEARNROWS "$lp")"
    check "each card is tall enough for its words at $w wide" "ok,ok" "$(field CARDH "$lp")"
    u=$(field UNDO "$lp")
    if [ -n "$u" ] && [ "$u" != none ] && [ "${u%/*}" -le "${u#*/}" ] 2>/dev/null; then
        check "a card's Undo is inside it at $w wide" "yes" "yes"
    else
        check "a card's Undo is inside it at $w wide" "yes" "no ($u)"
    fi
    for k in LCLOSE:Close LADD:Add; do
        v=$(field ${k%:*} "$lp")
        if [ -n "$v" ] && [ "${v%/*}" -le "${v#*/}" ] 2>/dev/null; then
            check "the lessons view's ${k#*:} is inside the window at $w wide" "yes" "yes"
        else
            check "the lessons view's ${k#*:} is inside the window at $w wide" "yes" "no ($v)"
        fi
    done
done
check "a card says who learned it, and a rule says it is yours" \
      "assistant,_writer_learned,Learned_your_rule" "$(field WHO "$lp")"
check "a briefing of six lessons shows three until it is opened" "3/6" "$(field MORE "$lp")"
check "an undone lesson's card says so, and the other card does not" "true,false" "$(field GONE "$lp")"
check "the lessons view lists every lesson the engine sent" "16,true" "$(field LIST "$lp")"

# ── the usage calendar (vibe/usage.py) ──────────────────────────────────────
# The D record as the engine sends it, from a scratch ledger: jobs on three
# days, paid requests on two — one with no known price, the other $1.50,
# over a $1 daily limit.
python3 - "$HERE" "$T" > "$T/usagedata.js" <<'PY'
import datetime as dt, io, json, os, sqlite3, sys
sys.path.insert(0, sys.argv[1])
os.environ["VIBE_DESKTOP_LOG"] = os.devnull
os.environ["VIBE_JOBS_DB"] = os.path.join(sys.argv[2], "usage-jobs.db")
os.environ["VIBE_SPEND_DB"] = os.path.join(sys.argv[2], "usage-spend.db")
os.environ["XDG_CONFIG_HOME"] = os.path.join(sys.argv[2], "usage-config")
os.environ["VIBE_SPEND_DAY"] = "1"
from vibe import jobs, serve, spend
today = dt.date.today()
for back, n in ((0, 3), (2, 1), (9, 6)):
    for i in range(n):
        jobs.create(f"u{back}-{i}", "a task")
with jobs._db() as con:
    for back, n in ((0, 3), (2, 1), (9, 6)):
        con.execute("UPDATE jobs SET started = ? WHERE id LIKE ?",
                    ((today - dt.timedelta(days=back)).isoformat() + " 10:00:00", f"u{back}-%"))
spend.record("openrouter", "m", spend.usage(100, 20), "u0-0")
with spend._db() as con:
    con.execute("INSERT INTO spend (day, job, provider, model, tokens_in, tokens_out, cost)"
                " VALUES (?, 'u2-0', 'openrouter', 'm', 5000, 900, 1.5)",
                ((today - dt.timedelta(days=2)).isoformat(),))
out = io.StringIO()
serve.Server(serve.Wire(out)).emit_usage()
rec = [ln for ln in out.getvalue().splitlines() if ln.startswith("D\t")][0]
print("var UREC = %s;" % json.dumps(rec))
PY

usageprobe() {  # usageprobe <width> <height>
    python3 - "$QML" "$T/usagedata.js" "$1" "$2" > "$T/usageprobe.qml" <<'PY'
import sys
src, data, w, h = open(sys.argv[1]).read(), open(sys.argv[2]).read(), sys.argv[3], sys.argv[4]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function usageRec() { %s return UREC }
    Timer { running: true; interval: 1200; onTriggered: {
        root.openUsage()
        root.onRecord(root.usageRec())
        usage2.start() } }
    Timer { id: usage2; interval: 600; onTriggered: {
        var last = uvCells.itemAt(uvCells.count - 1), far = null
        for (var k = 0; k < uvCells.count; k++) {
            var c = uvCells.itemAt(k)
            if (!far || c.x + c.width > far.x + far.width) far = c
        }
        var lit = 0
        for (k = 0; k < uvCells.count; k++) if (uvCells.itemAt(k).lv > 0) lit++
        console.log("UDAYS=" + uvCells.count + "/" + root.usageCal.days.length + "," + usageView.visible)
        console.log("ULIT=" + lit)
        console.log("UFAR=" + Math.round(uvFlick.x + far.x + far.width) + "/" + Math.round(usageView.width))
        console.log("UCLOSE=" + Math.round(uvClose.x + uvClose.width) + "/" + Math.round(usageView.width))
        console.log("ULIMIT=" + Math.round(uvFlick.x + uvLimits.x + uvLimits.width) + "/" + Math.round(usageView.width))
        console.log("UCELL=" + (uvGrid.cs >= root.ui(7) ? "ok" : "small:" + uvGrid.cs))
        console.log("UTODAY=" + (uvDay.text.indexOf("3 jobs") >= 0 ? "ok" : uvDay.text.replace(/ /g, "_")))
        root.usageMetric = "spend"
        var over = 0
        for (k = 0; k < uvCells.count; k++) if (uvCells.itemAt(k).over) over++
        lit = 0
        for (k = 0; k < uvCells.count; k++) if (uvCells.itemAt(k).lv > 0) lit++
        console.log("USPEND=" + lit + "," + over)
        root.usageMetric = "tokens"
        lit = 0
        for (k = 0; k < uvCells.count; k++) if (uvCells.itemAt(k).lv > 0) lit++
        console.log("UTOKENS=" + lit)
        console.log("USCROLL=" + (uvFlick.contentHeight > uvFlick.height ? "scrolls" : "fits")
                    + "," + (uvFlick.ScrollBar.vertical ? "bar" : "nobar"))
        root.openLessons()
        console.log("USWAP=" + usageView.visible + "," + lessonsView.visible)
        Qt.quit() } }
""" % (w, h, data) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/usageprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    up=$(usageprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$up")
    check "the usage calendar loads with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$up" | head -5
    d=$(field UDAYS "$up")
    check "a square for every day the engine sent, at $w wide" "${d%%/*}" "$(cut -d/ -f2 <<<"$d" | cut -d, -f1)"
    check "the days with jobs are coloured, and only those, at $w wide" "3" "$(field ULIT "$up")"
    for k in UFAR:"the last week" UCLOSE:Close ULIMIT:"the limits card"; do
        v=$(field ${k%%:*} "$up")
        if [ -n "$v" ] && [ "${v%/*}" -le "${v#*/}" ] 2>/dev/null; then
            check "${k#*:} is inside the window at $w wide" "yes" "yes"
        else
            check "${k#*:} is inside the window at $w wide" "yes" "no ($v)"
        fi
    done
    check "a day's square is big enough to point at, at $w wide" "ok" "$(field UCELL "$up")"
    check "today is the day described when it opens, at $w wide" "ok" "$(field UTODAY "$up")"
    check "on Spend, the priced day is coloured and over its limit, at $w wide" "1,1" "$(field USPEND "$up")"
    check "on Tokens, the unpriced day is coloured too, at $w wide" "2" "$(field UTOKENS "$up")"
    check "opening the lessons closes the calendar, at $w wide" "false,true" "$(field USWAP "$up")"
done
check "on a short window the calendar scrolls, with a scrollbar" "scrolls,bar" "$(field USCROLL "$(usageprobe 460 300)")"

# ── an ask: what it wants, and the time left (vibe/asking.py) ───────────────
askprobe() {  # askprobe <width> <height>
    python3 - "$QML" "$1" "$2" > "$T/askprobe.qml" <<'PY'
import sys
src, w, h = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function rec() { return Array.prototype.slice.call(arguments).map(encodeURIComponent).join("\\t") }
    Timer { running: true; interval: 1200; onTriggered: {
        root.onRecord(root.rec("C", "c9", "write_file",
            JSON.stringify({ path: "/home/someone/notes/a-rather-long-name-for-a-file.md", content: "x\\ny\\n" }),
            "300", "Replace ~/notes/a-rather-long-name-for-a-file.md (2 lines)"))
        ask2.start() } }
    Timer { id: ask2; interval: 700; onTriggered: {
        console.log("AVIS=" + confirm.visible + "," + cfWants.visible + "," + cfLeft.visible)
        console.log("AWANTS=" + (cfWants.text.indexOf("Replace ~/notes/") === 0 ? "ok" : cfWants.text))
        console.log("ALEFT=" + (/^Declined in 4:5[0-9] unless you allow it$|^Declined in 5:00 unless you allow it$/.test(cfLeft.text) ? "ok" : cfLeft.text.replace(/ /g, "_")))
        console.log("ABAR=" + (cfBar.width > confirm.width * 0.95 ? "full" : Math.round(cfBar.width) + "/" + Math.round(confirm.width)))
        console.log("AFIT=" + Math.round(cfCol.x + cfCol.width) + "/" + Math.round(yes.x)
                    + "," + Math.round(no.x + no.width) + "/" + Math.round(confirm.width)
                    + "," + Math.round(cfCol.implicitHeight) + "/" + Math.round(confirm.height))
        root.pendingUntil = Date.now() + 20000
        root.pendingNow = Date.now()
        console.log("ALATE=" + confirm.late + "," + (String(cfLeft.color) === String(root.cBad)) + ","
                    + (cfBar.width < confirm.width * 0.1 ? "short" : "long"))
        root.onRecord(root.rec("C", "c8", "", "timeout"))
        console.log("ASTALE=" + root.pendingId)
        root.onRecord(root.rec("C", "c9", "", "timeout"))
        var last = log.get(log.count - 1)
        console.log("AGONE=" + root.pendingId + "," + confirm.visible + "," + last.kind + ","
                    + (last.text.indexOf("No answer in 5 min, so it was declined: Replace ~/notes/") >= 0 ? "said" : last.text))
        root.onRecord(root.rec("C", "c7", "bash", "{}"))
        console.log("AOLD=" + confirm.visible + "," + cfLeft.visible + "," + cfBar.visible)
        Qt.quit() } }
""" % (w, h) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/askprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    ap=$(askprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$ap")
    check "an ask loads with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$ap" | head -5
    check "an ask shows what it wants and the time left, at $w wide" "true,true,true" "$(field AVIS "$ap")"
    check "…in its own words, at $w wide" "ok" "$(field AWANTS "$ap")"
    check "…counting down from 5:00, at $w wide" "ok" "$(field ALEFT "$ap")"
    check "…with a full bar to begin with, at $w wide" "full" "$(field ABAR "$ap")"
    a=$(field AFIT "$ap")
    IFS=, read -r f1 f2 f3 <<<"$a"
    if [ "${f1%/*}" -le "${f1#*/}" ] && [ "${f2%/*}" -le "${f2#*/}" ] && [ "${f3%/*}" -le "${f3#*/}" ] 2>/dev/null; then
        check "the words stop short of Allow, Refuse is inside, the strip holds them, at $w wide" "yes" "yes"
    else
        check "the words stop short of Allow, Refuse is inside, the strip holds them, at $w wide" "yes" "no ($a)"
    fi
    check "the last half minute is red, and the bar nearly gone, at $w wide" "true,true,short" "$(field ALATE "$ap")"
    check "a timeout for another ask changes nothing, at $w wide" "c9" "$(field ASTALE "$ap")"
    check "a timeout clears it and says so in the chat, at $w wide" ",false,bad,said" "$(field AGONE "$ap")"
    check "an ask with no time given shows no countdown, at $w wide" "true,false,false" "$(field AOLD "$ap")"
done

# ── pictures under the answer (vibe/pictures.py) ────────────────────────────
# The G records as the engine sends them: a chart drawn, an image shown (a
# small PNG written here), and a picture whose file has gone.
python3 - "$HERE" "$T" > "$T/picdata.js" <<'PY'
import io, json, os, struct, sys, zlib
sys.path.insert(0, sys.argv[1])
os.environ["VIBE_DESKTOP_LOG"] = os.devnull
os.environ["XDG_DATA_HOME"] = os.path.join(sys.argv[2], "pic-data")
from vibe import pictures, serve
def png(path, w, h):
    raw = b"".join(b"\0" + bytes((40, 120, 220)) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    open(path, "wb").write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
photo = os.path.join(sys.argv[2], "a photo.png")
png(photo, 400, 300)
chart = pictures.draw_chart(kind="bar", title="Disk use by folder", labels=["Videos", "Games", "Music"],
                            series=[{"values": [412, 268, 61]}], unit="GB")
shown = pictures.show_image(path=photo, caption="The desk, this morning")
gone = pictures.draw_chart(kind="line", title="Gone", labels=["a", "b"], series=[{"values": [1, 2]}])
os.remove(os.path.join(pictures.pictures_dir(), pictures.found(gone)["id"] + ".svg"))
os.remove(os.path.join(pictures.pictures_dir(), pictures.found(gone)["id"] + ".light.svg"))
out = io.StringIO()
s = serve.Server(serve.Wire(out))
s._stream(iter(["\x00TOOL_START\x00draw_chart\x00{}\x00", f"\x00TOOL_END\x00{chart}\x00",
                "Videos take most of it.",
                "\x00TOOL_START\x00show_image\x00{}\x00", f"\x00TOOL_END\x00{shown}\x00",
                "\x00TOOL_START\x00draw_chart\x00{}\x00", f"\x00TOOL_END\x00{gone}\x00"]))
print("var PRECS = %s;" % json.dumps(out.getvalue().splitlines()))
PY

picprobe() {  # picprobe <width> <height>
    python3 - "$QML" "$T/picdata.js" "$1" "$2" > "$T/picprobe.qml" <<'PY'
import sys
src, data, w, h = open(sys.argv[1]).read(), open(sys.argv[2]).read(), sys.argv[3], sys.argv[4]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function picData() { %s return PRECS }
    function cardOf(i) {
        var t = chat.itemAtIndex(i)
        if (!t) return null
        for (var k = 0; k < t.children.length; k++)
            if (t.children[k].item && t.children[k].item.d !== undefined) return t.children[k].item
        return null
    }
    Timer { running: true; interval: 1200; onTriggered: {
        var d = root.picData()
        for (var i = 0; i < d.length; i++) root.onRecord(d[i])
        pic2.start() } }
    Timer { id: pic2; interval: 1500; onTriggered: {
        var kinds = []
        for (var i = 0; i < log.count; i++) kinds.push(log.get(i).kind)
        console.log("PROWS=" + kinds.join(","))
        var c = root.cardOf(1), p = root.cardOf(4), g = root.cardOf(6)
        console.log("PREADY=" + (c ? c.status : -1) + "," + (p ? p.status : -1) + "," + (g ? g.status : -1))
        console.log("PCHART=" + (c ? Math.round(c.picW) + "/" + Math.round(chat.width) : "none")
                    + "," + (c && Math.abs(c.shownH - c.picW * c.d.h / c.d.w) <= 1 ? "ratio" : "off"))
        console.log("PPHOTO=" + (p ? (Math.abs(p.shownH - p.picW * 0.75) <= 2 ? "ratio" : Math.round(p.shownH) + "/" + Math.round(p.picW)) : "none")
                    + "," + (p ? (p.picW <= 400 ? "own" : "stretched:" + Math.round(p.picW)) : ""))
        console.log("PTHEME=" + (c ? (c.file === c.d.src) + "," + (c.d.light.indexOf(".light.svg") > 0) : "none"))
        console.log("PGONE=" + (g ? g.shownH + "," + (g.height > 0) : "none"))
        root.picBefore = c ? c.height : 0
        if (c) c.numbers = true
        pic3.start() } }
    property real picBefore: 0
    Timer { id: pic3; interval: 300; onTriggered: {
        var c = root.cardOf(1)
        console.log("PNUM=" + (c ? c.numbersShown + "," + (c.height > root.picBefore + 30) : "none"))
        Qt.quit() } }
""" % (w, h, data) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/picprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    pp=$(picprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$pp")
    check "pictures load with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$pp" | head -5
    check "a picture takes its tool's place, and the words after it are a turn of their own, at $w wide" \
          "tool,picture,it,tool,picture,tool,picture" "$(field PROWS "$pp")"
    check "the chart and the image are drawn; the missing file is said, at $w wide" "1,1,3" "$(field PREADY "$pp")"
    pc=$(field PCHART "$pp")
    pw=${pc%%,*}
    if [ -n "$pw" ] && [ "${pw%/*}" -le "${pw#*/}" ] 2>/dev/null && [ "${pc#*,}" = ratio ]; then
        check "the chart fits the conversation, in its own proportions, at $w wide" "yes" "yes"
    else
        check "the chart fits the conversation, in its own proportions, at $w wide" "yes" "no ($pc)"
    fi
    check "the image keeps its proportions and is not stretched, at $w wide" "ratio,own" "$(field PPHOTO "$pp")"
    check "Numbers opens the chart's numbers under it, at $w wide" "true,true" "$(field PNUM "$pp")"
    check "a missing picture is a line saying so, not an empty frame, at $w wide" "0,true" "$(field PGONE "$pp")"
done
check "a dark window shows the dark chart; the light one is there too" "true,true" "$(field PTHEME "$pp")"

# ── pictures sent: attached for the next line (serve.attach) ────────────────
attachprobe() {  # attachprobe <width> <height>
    python3 - "$QML" "$T/a photo.png" "$1" "$2" > "$T/attachprobe.qml" <<'PY'
import json, sys
src, photo, w, h = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3], sys.argv[4]
i = src.rstrip().rfind("}")
rows = json.dumps([{"path": photo, "name": "a photo.png", "w": 400, "h": 300},
                   {"path": "/nowhere/a-very-long-name-for-a-holiday-picture-2026.jpg",
                    "name": "a-very-long-name-for-a-holiday-picture-2026.jpg", "w": 0, "h": 0}])
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function rec() { return Array.prototype.slice.call(arguments).map(encodeURIComponent).join("\\t") }
    property real askBefore: 0
    Timer { running: true; interval: 1200; onTriggered: {
        root.askBefore = ask.height
        root.onRecord(root.rec("S", "attached", %s))
        att2.start() } }
    Timer { id: att2; interval: 500; onTriggered: {
        console.log("ACHIPS=" + attachRow.visible + "," + root.attached.length)
        var r = attachRow.mapToItem(ask, 0, 0)
        console.log("AFIT=" + Math.round(r.x + attachRow.childrenRect.width) + "/" + Math.round(ask.width)
                    + "," + (ask.height > root.askBefore + 20))
        console.log("AHINT=" + (input.placeholderText.indexOf("Say what to do with it") === 0))
        input.text = ""
        input.submit({ modifiers: 0, accepted: false })
        console.log("ASENT=" + root.lastSent)
        root.dropping = true
        console.log("ADROP=" + dropper.children[0].visible)
        root.dropping = false
        root.onRecord(root.rec("S", "attached", "[]"))
        att3.start() } }
    Timer { id: att3; interval: 400; onTriggered: {
        console.log("AGONE=" + attachRow.visible + "," + (Math.abs(ask.height - root.askBefore) < 1))
        root.lastSent = ""
        input.submit({ modifiers: 0, accepted: false })
        console.log("AEMPTY=" + (root.lastSent === "" ? "nothing" : root.lastSent))
        Qt.quit() } }
""" % (w, h, json.dumps(rows)) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/attachprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    at=$(attachprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$at")
    check "attached pictures load with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$at" | head -5
    check "two attached pictures are two chips over the input, at $w wide" "true,2" "$(field ACHIPS "$at")"
    a=$(field AFIT "$at")
    if [ "${a%%,*}" != "" ] && [ "${a%%/*}" -le "$(cut -d/ -f2 <<<"${a%%,*}")" ] 2>/dev/null && [ "${a#*,}" = true ]; then
        check "the chips stay inside the input, which grows to hold them, at $w wide" "yes" "yes"
    else
        check "the chips stay inside the input, which grows to hold them, at $w wide" "yes" "no ($a)"
    fi
    check "the input says a picture can go on its own, at $w wide" "true" "$(field AHINT "$at")"
    check "with a picture attached, Enter on no words sends it, at $w wide" "ask" "$(field ASENT "$at")"
    check "a picture held over the window says what dropping it does, at $w wide" "true" "$(field ADROP "$at")"
    check "with nothing attached the chips go and the input is its own height, at $w wide" "false,true" "$(field AGONE "$at")"
    check "with nothing attached, Enter on no words sends nothing, at $w wide" "nothing" "$(field AEMPTY "$at")"
done

# ── E-STOP: the banner while everything is stopped (serve S halted) ─────────
haltprobe() {  # haltprobe <width> <height>
    python3 - "$QML" "$1" "$2" > "$T/haltprobe.qml" <<'PY'
import json, sys
src, w, h = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function rec() { return Array.prototype.slice.call(arguments).map(encodeURIComponent).join("\\t") }
    property real chatTop: 0
    Timer { running: true; interval: 1200; onTriggered: {
        root.chatTop = chat.mapToItem(null, 0, 0).y
        root.onRecord(root.rec("S", "halted", %s))
        h2.start() } }
    Timer { id: h2; interval: 400; onTriggered: {
        console.log("HSHOWN=" + haltBar.visible + "," + (haltText.text.indexOf("since Fri 14:02, from the phone") > 0))
        var bar = haltBar.mapToItem(null, 0, 0)
        console.log("HPUSH=" + (chat.mapToItem(null, 0, 0).y >= bar.y + haltBar.height - 1)
                    + "," + (chat.mapToItem(null, 0, 0).y > root.chatTop))
        var b = haltResume.mapToItem(null, 0, 0)
        console.log("HFIT=" + (b.x + haltResume.width <= root.width) + "," + (haltText.width > 40))
        haltResumeArea.clicked(null)
        console.log("HRESUME=" + root.lastSent)
        root.onRecord(root.rec("S", "halted", ""))
        h3.start() } }
    Timer { id: h3; interval: 400; onTriggered: {
        console.log("HGONE=" + haltBar.visible + "," + (Math.abs(chat.mapToItem(null, 0, 0).y - root.chatTop) < 1))
        Qt.quit() } }
""" % (w, h, json.dumps(json.dumps({"since": "since Fri 14:02, from the phone"}))) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/haltprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    hp=$(haltprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$hp")
    check "the E-STOP banner loads with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$hp" | head -5
    check "while held, the banner says so, and since when and from where, at $w wide" "true,true" "$(field HSHOWN "$hp")"
    check "…pushing the conversation down rather than covering it, at $w wide" "true,true" "$(field HPUSH "$hp")"
    check "…with Resume inside the window and room for the words, at $w wide" "true,true" "$(field HFIT "$hp")"
    check "…and Resume sends resume, at $w wide" "resume" "$(field HRESUME "$hp")"
    check "resumed, the banner goes and the conversation is where it was, at $w wide" "false,true" "$(field HGONE "$hp")"
done

# ── Quests: the card an empty conversation opens on, and "did that finish it?"
questprobe() {  # questprobe <width> <height>
    python3 - "$QML" "$1" "$2" "${SHOTDIR:-$T}" > "$T/questprobe.qml" <<'PY'
import json, sys
src, w, h = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3]
q = {"id": 7, "title": "Write the index page for the photo site, with the gallery grid",
     "goal": "Ship the photo site", "task": "Write index.html with a responsive gallery grid",
     "done_when": "~/site/index.html", "looks_done": True, "suggested": True,
     "open": 3, "done": 4, "streak": 2}
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function rec() { return Array.prototype.slice.call(arguments).map(encodeURIComponent).join("\\t") }
    function inside(it) {
        var p = it.mapToItem(null, 0, 0)
        return p.x >= 0 && p.y >= 0 && p.x + it.width <= root.width + 0.5 && p.y + it.height <= root.height + 0.5
    }
    Timer { running: true; interval: 1200; onTriggered: {
        console.log("QNONE=" + questCard.visible)
        root.onRecord(root.rec("S", "quest", %s))
        q2.start() } }
    Timer { id: q2; interval: 400; onTriggered: {
        console.log("QSHOWN=" + questCard.visible + "," + (questTitle.text.indexOf("index page") >= 0))
        console.log("QFIT=" + inside(questCard) + "," + inside(questNextBtn) + "," + (questCard.width > 200))
        console.log("QSCORE=" + (questScore.text.indexOf("4 quests done") === 0)
                    + "," + (questScore.text.indexOf("2-day streak") > 0)
                    + "," + (questWhen.text.indexOf("Looks done") > 0))
        questPlay.clicked()
        console.log("QPLAY=" + root.lastSent.replace(/ /g, "_"))
        questNextBtn.clicked()
        console.log("QNEXT=" + root.lastSent.replace(/ /g, "_"))
        questDoneBtn.clicked()
        console.log("QDONE=" + root.lastSent.replace(/ /g, "_"))
        root.onRecord(root.rec("S", "questdone", "Quest done: X. 5 quests done · 2-day streak. Next: Y."))
        q3.start() } }
    Timer { id: q3; interval: 300; onTriggered: {
        console.log("QDONELINE=" + (questDoneText.visible && questDoneText.text.indexOf("5 quests done") > 0)
                    + "," + (log.count === 0))
        // With the Done line too, the card is never taller than the
        // conversation, and its buttons are above where it ends.
        var cb = chat.mapToItem(null, 0, chat.height).y
        console.log("QROOM=" + (questCard.mapToItem(null, 0, questCard.height).y <= cb + 0.5)
                    + "," + (questNextBtn.mapToItem(null, 0, questNextBtn.height).y <= cb + 0.5))
        root.grab("questcard")
        q3b.start() } }
    Timer { id: q3b; interval: 500; onTriggered: {
        root.onRecord(root.rec("U", "Write index.html"))
        root.onRecord(root.rec("S", "questask", %s))
        q4.start() } }
    Timer { id: q4; interval: 400; onTriggered: {
        console.log("QGONE=" + questCard.visible)
        console.log("QASK=" + questStrip.visible + "," + inside(questNo) + "," + inside(questYes))
        console.log("QWHOLE=" + (!questAskText.truncated) + "," + (questAskText.width > 60))
        var s = questStrip.mapToItem(null, 0, 0), c = chat.mapToItem(null, 0, 0)
        console.log("QABOVE=" + (c.y + chat.height <= s.y + 1))
        root.grab("queststrip")
        q5.start() } }
    Timer { id: q5; interval: 500; onTriggered: {
        questYes.clicked()
        console.log("QYES=" + root.lastSent.replace(/ /g, "_"))
        questNo.clicked()
        console.log("QNO=" + root.lastSent.replace(/ /g, "_") + "," + questStrip.visible)
        root.onRecord(root.rec("S", "questdone", "Quest done: X."))
        console.log("QINLOG=" + (log.count === 2))
        Qt.quit() } }
    function grab(name) {
        chat.parent.grabToImage(function(r) { r.saveToFile("%s/" + name + "-%s.png") })
    }
""" % (w, h, json.dumps(json.dumps(q)),
       json.dumps(json.dumps({"id": 7, "title": "Write the index page", "ask": "Is the quest “Write the index page” done? Its file is there: ~/site/index.html"})),
       sys.argv[4] if len(sys.argv) > 4 else "/tmp", w) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/questprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    qp=$(questprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$qp")
    check "the quest card loads with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$qp" | head -5
    check "with no quest, an empty conversation shows no card, at $w wide" "false" "$(field QNONE "$qp")"
    check "an empty conversation opens on the active quest, at $w wide" "true,true" "$(field QSHOWN "$qp")"
    check "…inside the window, its buttons too, at $w wide" "true,true,true" "$(field QFIT "$qp")"
    check "…with the score, and the file that says it looks done, at $w wide" "true,true,true" "$(field QSCORE "$qp")"
    check "Play sends quest play with its number, at $w wide" "quest_play_7" "$(field QPLAY "$qp")"
    check "Next sends quest next, at $w wide" "quest_next" "$(field QNEXT "$qp")"
    check "Done sends quest done with its number, at $w wide" "quest_done_7" "$(field QDONE "$qp")"
    check "a pressed Done is said on the card while nothing is said yet, at $w wide" "true,true" "$(field QDONELINE "$qp")"
    check "…and the card, its buttons too, ends above the input, at $w wide" "true,true" "$(field QROOM "$qp")"
    check "the card goes with the first line, at $w wide" "false" "$(field QGONE "$qp")"
    check "after a played quest the strip asks whether it is done, its buttons inside, at $w wide" "true,true,true" "$(field QASK "$qp")"
    check "…its question whole, wrapping rather than cut, at $w wide" "true,true" "$(field QWHOLE "$qp")"
    check "…above the conversation's end, not over it, at $w wide" "true" "$(field QABOVE "$qp")"
    check "…Done sends quest done, at $w wide" "quest_done_7" "$(field QYES "$qp")"
    check "…Not yet sends quest later, and the strip goes, at $w wide" "quest_later,false" "$(field QNO "$qp")"
    check "a Done said once there is a conversation is a line of it, at $w wide" "true" "$(field QINLOG "$qp")"
done

# ── the end of the conversation stays in sight as strips come and go ────────
#
# ⛔ WHAT THIS EXISTS TO CATCH. A strip over the input (the rating, the quest's
# question, an ask) raises the conversation's bottom edge. In a conversation
# taller than the window that hid the answer's last lines, and "is the view at
# its end?" — asked AFTER the edge had moved — said no, so the lesson card and
# /xp that came next stayed below the fold too. An ask's strip did not raise
# the edge at all, and the conversation ran on under it, showing through.
stripprobe() {  # stripprobe <width> <height>
    python3 - "$QML" "$1" "$2" > "$T/stripprobe.qml" <<'PY'
import sys
src, w, h = open(sys.argv[1]).read(), sys.argv[2], sys.argv[3]
i = src.rstrip().rfind("}")
print(src[:i] + """
    Component.onCompleted: { root.width = %s; root.height = %s }
    function rec() { return Array.prototype.slice.call(arguments).map(encodeURIComponent).join("\\t") }
    function atEnd() { return chat.contentY + chat.height >= chat.contentHeight - 2 }
    function above(strip) {
        return chat.mapToItem(null, 0, chat.height).y <= strip.mapToItem(null, 0, 0).y + 0.5
    }
    Timer { running: true; interval: 1200; onTriggered: {
        for (var n = 0; n < 40; n++) root.say("it", "line " + n + " of a reply taller than the window")
        s2.start() } }
    Timer { id: s2; interval: 400; onTriggered: {
        console.log("SSTART=" + (chat.contentHeight > chat.height) + "," + root.atEnd())
        root.onRecord(root.rec("R", "j1", "assistant researcher"))
        s3.start() } }
    Timer { id: s3; interval: 400; onTriggered: {
        console.log("SRATE=" + rateStrip.visible + "," + root.atEnd() + "," + root.above(rateStrip))
        root.say("note", "a lesson that came after the rating")
        s4.start() } }
    Timer { id: s4; interval: 300; onTriggered: {
        console.log("SNEXT=" + root.atEnd())
        root.onRecord(root.rec("C", "c1", "write_file", "{}", "300", "Create ~/hedge.txt (2 lines)"))
        s5.start() } }
    Timer { id: s5; interval: 400; onTriggered: {
        console.log("SASK=" + confirm.visible + "," + root.atEnd() + "," + root.above(confirm))
        root.onRecord(root.rec("C", "c1", "", "timeout"))
        s6.start() } }
    Timer { id: s6; interval: 400; onTriggered: {
        // Scrolled up to re-read: a strip arriving does not pull them back.
        chat.contentY = 0
        root.onRecord(root.rec("R", "j2", "assistant"))
        s7.start() } }
    Timer { id: s7; interval: 400; onTriggered: {
        console.log("SKEPT=" + rateStrip.visible + "," + (chat.contentY < 5))
        root.onRecord(root.rec("S", "reset", "yes"))
        s8.start() } }
    Timer { id: s8; interval: 300; onTriggered: {
        console.log("SRESET=" + (log.count === 0) + "," + rateStrip.visible + "," + (root.rateJob === ""))
        root.onRecord(root.rec("R", "", "Kept: 25 XP each."))
        root.onRecord(root.rec("S", "reset", "yes"))
        console.log("SNOTE=" + rateStrip.visible + "," + (root.rateNote === ""))
        Qt.quit() } }
""" % (w, h) + src[i:])
PY
    HOME="$T/home" XDG_RUNTIME_DIR="$T/run" VIBE_BIN="$T/vibe" \
    QT_QPA_PLATFORM=offscreen GSETTINGS_BACKEND=memory \
    QT_ASSUME_STDERR_HAS_CONSOLE=1 \
        timeout 40 quickshell -p "$T/stripprobe.qml" 2>&1
}

for size in "460 380" "1200 800"; do
    sp=$(stripprobe $size)
    w=${size% *}
    bad=$(grep -cE 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$sp")
    check "the strips load with no QML errors at $w wide" "0" "$bad"
    [ "$bad" -eq 0 ] || grep -E 'ReferenceError|TypeError|Cannot assign|is not a type' <<<"$sp" | head -5
    check "a conversation taller than the window opens at its end, at $w wide" "true,true" "$(field SSTART "$sp")"
    check "the rating strip keeps the answer's end in sight, above it, at $w wide" "true,true,true" "$(field SRATE "$sp")"
    check "…and what is said after it follows, at $w wide" "true" "$(field SNEXT "$sp")"
    check "an ask keeps the end in sight, and the conversation stops above it, at $w wide" "true,true,true" "$(field SASK "$sp")"
    check "scrolled up, a rating strip does not pull the view down, at $w wide" "true,true" "$(field SKEPT "$sp")"
    check "a new conversation takes the rating strip with the old one, at $w wide" "true,false,true" "$(field SRESET "$sp")"
    check "…and a rating's note too, at $w wide" "false,true" "$(field SNOTE "$sp")"
done

echo ""
if [ "$fails" -eq 0 ]; then echo "all checks passed"; else echo "$fails check(s) failed"; exit 1; fi
