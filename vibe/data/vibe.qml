// vibe — the SynapseOS assistant, as a window.
//
// A renderer, and nothing more. This file owns NO conversation.
//
// ── Why that is the whole design ───────────────────────────────────────────
//
// The obvious way to build a chat window on quickshell is to hold the messages
// in QML and call the model from here. That would be a second assistant: a
// second system prompt, a second tool loop, a second idea of when to ask before
// writing a file — and none of the tools, because the tools are Python. Instead
// a long-lived `vibe serve` holds the conversation; this window sends lines and
// draws records. The synsh keyword path, the agentic tool loop, the
// confirmation gate and every backend work here because none of them are here.
//
// ── The one rule for reading records ───────────────────────────────────────
//
// EVERY field arrives percent-encoded, including the ones that look like plain
// words — an answer can contain a tab, and a file the model quotes can contain
// any byte at all. So: decode every field, once, at the parse.
//
// SynapseOS Project
// SPDX-License-Identifier: GPL-2.0-or-later

// ⚠ Bound, so the delegate below may name ids from this file. Without it
// every reference out of a nested component is resolved at RUN time by
// scope lookup — which works until a property of the same name appears
// nearer, and then silently reads the wrong one.
pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Controls
import Quickshell
import Quickshell.Io

FloatingWindow {
    id: root

    title: "SYNAPSE Assistant"

    // ── The small box, and the button out of it ─────────────────────────────
    //
    // velle, 2026-08-30: *"i figures we'd have a button for full size window
    // and default to small box when you click like this"* — with a screenshot
    // of this window dragged down to its minimum.
    //
    // ⚠ THE DEFAULT IS THE QUICK ASK, NOT THE SESSION. Most of what this window
    // is for is one question and one answer; 820×640 landing on the desktop for
    // that is a window that has to be moved and resized before it can be used.
    // The long sessions are the other case, and they get a button.
    implicitWidth: 460
    implicitHeight: 380
    minimumSize: Qt.size(360, 260)

    // How much room there is, and what that is enough for. ⚠ MEASURED IN ui()
    // UNITS, not in pixels: at a 150% desktop font every control in the header
    // is half as wide again, and a breakpoint written in raw pixels would keep
    // showing a row that no longer fits.
    // ⚠ COMFORTABLY BELOW THE DEFAULT WIDTH, not level with it. A threshold set
    // to exactly the size the window opens at is a word that appears and
    // disappears as the window is nudged a pixel either way.
    readonly property bool roomForLabels: root.width >= root.ui(360)
    readonly property bool roomForVoice:  root.width >= root.ui(660)
    readonly property bool roomForPanel:  root.width >= root.ui(760)

    // The companion panel — velle.ai's half of this window. Auto: it is open
    // wherever there is room for it, which is what "full size" gets you.
    property bool panelWanted: true
    readonly property bool panelOn: root.roomForPanel && root.panelWanted

    // ShellRoot outlives its window: without this, quickshell stays alive with
    // nothing on screen and every later launch exits 0 having drawn nothing.
    onClosed: Qt.quit()

    readonly property string bin: Quickshell.env("VIBE_BIN") || "vibe"

    // ── Theme ───────────────────────────────────────────────────────────────
    //
    // Read from the desktop, not hardcoded, and the same source and shape as
    // syn-edit, synfiles and the bar — so a theme switch moves all of them
    // together instead of leaving this one window in last month's colours.
    property var p: ({})
    readonly property bool isLight: p.scheme === "light"

    // ⛔ ABSENT MEANS NOTHING IS RUNNING, which is also what a desktop that has
    // never started a timer looks like — so a failed load is the ordinary case
    // here, not an error worth printing.
    FileView {
        path: Quickshell.env("HOME") + "/.config/synui/pomodoro.state"
        watchChanges: true
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            const m = this.text().match(/^\s*ends\s*=\s*(\d+)\s*$/m)
            root.pomEnds = m ? parseInt(m[1]) : 0
            root.pomNow = Math.floor(Date.now() / 1000)
        }
        onLoadFailed: root.pomEnds = 0
    }

    Timer {
        id: rateNoteTimer
        interval: 6000
        onTriggered: root.rateNote = ""
    }

    Timer {
        // ⚠ Stopped when there is no timer: a 1 Hz repaint of a window that has
        // nothing to count is a wakeup a second, forever, on a laptop.
        running: root.pomEnds > 0
        interval: 1000
        repeat: true
        triggeredOnStart: true
        onTriggered: root.pomNow = Math.floor(Date.now() / 1000)
    }

    FileView {
        path: Quickshell.env("HOME") + "/.config/synui/theme.json"
        watchChanges: true
        onFileChanged: reload()
        onLoaded: { try { root.p = JSON.parse(this.text()) } catch (e) { root.p = ({}) } }
        onLoadFailed: root.p = ({})
    }

    // …and the colour the WALLPAPER offers. ⚠ `ok` AND `use` both have to hold:
    // `ok` is the picture's own answer (a greyscale wallpaper has no hue to
    // give) and `use` is the setting. Reading the colour without checking both
    // is how windows come to wear a wallpaper their theme never asked for.
    property string wpAccent: ""

    property FileView wpPaletteFile: FileView {
        path: Quickshell.env("HOME") + "/.config/synui/palette.state"
        watchChanges: true
        printErrors: false          // absent until a wallpaper has been measured
        onFileChanged: reload()
        onLoaded: {
            const t   = this.text()
            const ok  = /^\s*ok\s*=\s*yes\s*$/m.test(t)
            const use = !/^\s*use\s*=\s*no\s*$/m.test(t)
            const m   = t.match(/^\s*accent\s*=\s*(#[0-9A-Fa-f]{6})\s*$/m)
            root.wpAccent = (ok && use && m) ? m[1] : ""
        }
        onLoadFailed: root.wpAccent = ""
    }

    // ── The desktop's font ──────────────────────────────────────────────────
    //
    // ⚠ BOTH HALVES OR NEITHER. Qt resolves an application's default font ONCE
    // at startup and QML cannot change it afterwards, so the family has to be
    // named on every Text and every size has to go through ui(). Doing one and
    // not the other gives a window that follows the desktop right up until
    // somebody changes the setting — which looks fixed at exactly the moment it
    // is tested.
    property string uiFont: ""
    property int textScale: 100

    FileView {
        path: Quickshell.env("HOME") + "/.config/synui/font.state"
        watchChanges: true
        // No font.state is the normal case on a box where nobody has picked
        // one; a warning per start for an expected miss is how a log becomes
        // something nobody reads.
        printErrors: false
        onFileChanged: reload()
        onLoaded: {
            const t = this.text()
            const m = t.match(/^\s*family\s*=\s*(.+?)\s*$/m)
            root.uiFont = m ? m[1] : ""
            const sc = t.match(/^\s*scale\s*=\s*(\d+)\s*$/m)
            root.textScale = sc ? parseInt(sc[1]) : 100
        }
        onLoadFailed: { root.uiFont = ""; root.textScale = 100 }
    }

    function ui(px) { return Math.max(6, Math.round(px * root.textScale / 100)) }

    function themed(key, r, g, b, a) {
        const c = root.p[key]
        return (c && c.length === 3) ? Qt.rgba(c[0] / 255, c[1] / 255, c[2] / 255, a)
                                     : Qt.rgba(r / 255, g / 255, b / 255, a)
    }
    function pick(dark, light) { return root.isLight ? light : dark }
    function lum(c) {
        function ch(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
        return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b)
    }
    function contrast(a, b) {
        const la = root.lum(a), lb = root.lum(b)
        return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
    }
    // A theme accent is chosen to look good on the BAR, not to be legible as
    // text on this window's background. Nudged until it is, rather than trusted.
    function readable(c, on, want) {
        if (root.contrast(c, on) >= want) return c
        const up = root.lum(on) <= 0.18
        let out = c
        for (let i = 0; i < 16; i++) {
            out = up ? Qt.lighter(out, 1.25) : Qt.darker(out, 1.25)
            if (root.contrast(out, on) >= want) return out
        }
        return up ? "#ffffff" : "#000000"
    }

    readonly property color cPanel: themed("bar", 11, 11, 20, 1.0)
    readonly property color cBg:    isLight ? Qt.lighter(cPanel, 1.15) : Qt.darker(cPanel, 1.4)
    readonly property color cInk:   p.fg ? Qt.color(p.fg) : pick("#e6e9ef", "#12141a")
    readonly property color cText:  contrast(cInk, cBg) >= 4.5
                                    ? cInk : (lum(cBg) > 0.18 ? "#12141a" : "#e6e9ef")
    readonly property color cDim:   readable(pick("#8b93a7", "#4a5568"), cBg, 4.5)
    readonly property color cAccentRaw: root.wpAccent !== ""
                                        ? Qt.color(root.wpAccent)
                                        : themed("accent", 167, 139, 250, 1.0)
    readonly property color cAccent: readable(cAccentRaw, cBg, 4.5)
    readonly property color cWarn:  readable(pick("#e0af68", "#8a5a00"), cBg, 4.5)
    readonly property color cBad:   readable(pick("#f7768e", "#a01030"), cBg, 4.5)
    readonly property color cGood:  readable(pick("#9ece6a", "#2f6b16"), cBg, 4.5)
    readonly property color cLine:  pick(Qt.rgba(1, 1, 1, 0.07), Qt.rgba(0, 0, 0, 0.07))
    readonly property color cMine:  Qt.rgba(cAccent.r, cAccent.g, cAccent.b, 0.14)

    /*
     * ⛔ ONE SCROLLBAR, USED BY EVERY SCROLLING VIEW IN THIS WINDOW.
     *
     * The default ScrollBar is a hairline that fades to nothing when the view
     * is still, which on a dark chat window is indistinguishable from having no
     * scrollbar at all — which is how this window shipped without one. A view
     * that scrolls has to SAY it scrolls even when nobody is touching it: the
     * handle is the only thing on screen that says there is more above, how
     * much more, and where in it you are.
     *
     * ⚠ VISIBLE AT REST, not only while active. `active` is true while the
     * flickable moves or the bar is hovered — every state except the one where
     * a reader is deciding whether there is anything to scroll to.
     *
     * ⚠ AsNeeded, so a conversation shorter than the window has no bar. A rule
     * that every view scrolls is not a rule that every view draws furniture it
     * does not need.
     */
    component SynScrollBar: ScrollBar {
        id: sb
        policy: ScrollBar.AsNeeded
        /*
         * ⛔ NOTHING TO SCROLL MEANS NO SCROLLBAR AT ALL. AsNeeded hides the
         * handle by fading its OPACITY, and a custom contentItem replaces the
         * binding that does it — so a bar styled to be visible at rest became
         * visible at rest everywhere, a full-length handle that cannot move
         * sitting on every short list on the desktop. velle, 2026-08-28:
         * "if there's nothing to scroll the scrollbar should autohide. i don't
         * need the fucking scrollbars literally everywhere when they can't even
         * do anything."
         *
         * `size` is the fraction of the content the view can show: 1.0 means it
         * all fits. Visible at rest is for the case where there IS more — that
         * is the whole point of it — and is clutter in every other case.
         */
        readonly property bool needed:
            sb.policy === ScrollBar.AlwaysOn ||
            (sb.policy === ScrollBar.AsNeeded && sb.size < 1.0)
        visible: sb.needed
        implicitWidth: root.ui(11)
        implicitHeight: root.ui(11)         // the same bar, lying down
        padding: root.ui(2)

        contentItem: Rectangle {
            implicitWidth: root.ui(7)
            implicitHeight: root.ui(7)
            radius: width / 2
            color: sb.pressed ? root.cAccent : sb.hovered ? root.cText : root.cDim
            opacity: sb.pressed || sb.hovered ? 1.0 : 0.5
            Behavior on color   { ColorAnimation  { duration: 90 } }
            Behavior on opacity { NumberAnimation { duration: 90 } }
        }

        background: Rectangle {
            radius: width / 2
            color: root.cLine
            opacity: sb.hovered || sb.pressed ? 1.0 : 0.0
            Behavior on opacity { NumberAnimation { duration: 120 } }
        }
    }

    /*
     * ⛔ A MENU IS PART OF THE WINDOW, AND HAS TO LOOK LIKE IT.
     *
     * An unstyled QtQuick Controls Menu draws in Qt's default style: a WHITE
     * popup with a blue highlight, in a window that is otherwise the desktop's
     * own colours. That was survivable while the menus here were two rarely
     * opened pickers; it is not, now that ☰ is where the companion's lists are
     * found. A theme switch has to move this with everything else.
     *
     * ⚠ THE DELEGATE IS FOR THE ROWS QML DOES NOT DECLARE. A nested Menu is
     * turned into a row of its parent by `addMenu()`, which builds it from
     * `delegate` — so a file that styles only the items it wrote out gets a
     * themed menu with two default-styled submenu rows in the middle of it.
     */
    component SynMenuItem: MenuItem {
        id: mi
        implicitHeight: root.ui(27)
        // ⚠ SIZED TO THE LONGEST ROW, not to a number picked once. The mode
        // picker's rows are whole sentences and the panel toggle's label runs
        // to five words — pinned at a fixed width they elide to "Hide the
        // companion p…", which is a menu that has stopped saying what it does.
        // ⚠ PLUS THE MENU'S OWN PADDING. A row whose implicit width is exactly
        // its text's is handed `availableWidth` — the popup minus that padding
        // — and elides by those few pixels, which is a row that fits everywhere
        // except on screen.
        /*
         * ⛔ MEASURED WITH TextMetrics, NOT OFF THE LABEL'S OWN implicitWidth.
         *
         * An eliding Text inside a control is handed `availableWidth`, which is
         * derived from this very property — so asking the label how wide it
         * wants to be settles at whatever width it was already given. Every row
         * came back at the floor and the longest label elided in a menu with a
         * clear inch of room beside it, twice, at two different fixed points.
         * TextMetrics measures the string against the font and knows nothing
         * about the layout, which is the only way out of that loop.
         *
         * ⚠ EVERY PADDING IS COUNTED, INCLUDING THE MENU'S OWN. This row's (10
         * either side, plus the submenu arrow's room where there is one) AND
         * the popup's 4 each side — leaving those eight pixels out left the
         * longest label two characters short of fitting in a menu measured
         * exactly for it. Rounded up as well: TextMetrics answers in fractions
         * of a pixel and a row short by one elides as badly as one short by
         * twenty.
         */
        // ⚠ THE ROW OWNS ITS PADDING, so the sum below is complete. Left on the
        // label, the control's own inset sat between them uncounted and the
        // width came out eleven pixels short however carefully the text was
        // measured — which is two characters, which is an ellipsis.
        leftPadding: root.ui(10)
        rightPadding: mi.subMenu ? root.ui(26) : root.ui(10)

        implicitWidth: Math.max(root.ui(180),
                                Math.ceil(mlabelSize.width)
                                + mi.leftPadding + mi.rightPadding
                                + root.ui(14))          // the popup's own

        TextMetrics {
            id: mlabelSize
            text: mi.text
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(12)
        }

        contentItem: Text {
            text: mi.text
            color: mi.enabled ? root.cText : root.cDim
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(12)
        }
        background: Rectangle {
            color: mi.highlighted ? root.cMine : "transparent"
        }
        // ⚠ Drawn here rather than left to the style, for the same reason as
        // everything else in this block: the style's arrow is a dark glyph
        // chosen for a light popup.
        arrow: Text {
            visible: mi.subMenu
            anchors { right: parent.right; rightMargin: root.ui(8)
                      verticalCenter: parent.verticalCenter }
            text: "▸"
            color: root.cDim
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(11)
        }
    }

    component SynMenuSeparator: MenuSeparator {
        padding: root.ui(4)
        contentItem: Rectangle {
            implicitHeight: 1
            color: root.cLine
        }
    }

    component SynMenu: Menu {
        id: mnu
        padding: root.ui(4)
        delegate: SynMenuItem {}

        /*
         * ⛔ A Menu HERE DOES NOT GROW FOR ITS ROWS — IT IS THE BACKGROUND'S
         * WIDTH AND NOTHING ELSE.
         *
         * Measured, after two wrong fixes: with the background pinned at 210 the
         * popup was 210 whatever the rows asked for, and dropping the background
         * to 120 gave a 120-wide popup with EVERY label elided — `Start a …`,
         * `Read ans…`, `New conv…`. The row's own implicitWidth reaches the
         * popup's width calculation nowhere, so the widest row has to be
         * measured and handed over.
         *
         * ⚠ RE-MEASURED ON EVERY OPEN, not once. Half the labels here change
         * with what is true — "Full size" becomes "Exit full size", "Start a
         * focus timer" becomes "Stop the focus timer" — and a width taken when
         * the menu was built is the width of last time's words.
         */
        property int rowWidth: root.ui(150)

        function measure() {
            var w = root.ui(150)
            for (var i = 0; i < mnu.count; i++) {
                var it = mnu.itemAt(i)
                if (it && it.implicitWidth > w)
                    w = it.implicitWidth
            }
            mnu.rowWidth = w
        }

        implicitWidth: mnu.rowWidth
        onAboutToShow: mnu.measure()
        onCountChanged: mnu.measure()

        background: Rectangle {
            // ⚠ A FLOOR, NOT THE WIDTH. A Menu takes the wider of its
            // background's implicit width and its rows', so a background sized
            // to look right is a menu that never grows for a long label.
            implicitWidth: root.ui(120)
            radius: root.ui(6)
            color: root.cPanel
            border.width: 1
            border.color: root.cLine
        }
    }


    /*
     * ── A workflow, drawn ──────────────────────────────────────────────────
     *
     * ⛔ IT DRAWS WHAT IT IS GIVEN. Where every box goes is worked out by
     * vibe/flow_view.py (`layout`), and each box's id is the path the run
     * reports as it goes — so lighting up the step that is working is a
     * lookup here, never a second idea of what shape a flow is.
     *
     * In the chat it is a run being watched (`run`: the states and notes the
     * W records bring); in the editor it is the flow being changed
     * (`editing`: a box clicked is the box chosen).
     *
     * ⚠ `tick` IS THE ONLY THING THAT CHANGES when a step moves on: the run's
     * states are a plain object, and QML does not see a key set inside one.
     * Every reader goes through st() and note(), which read `tick` first, so
     * the binding knows to look again.
     */
    component FlowView: Item {
        id: fv
        property var lay: null
        property var run: null
        property int tick: 0
        property string selected: ""
        property bool editing: false
        property real k: root.textScale / 100
        signal picked(string id)
        readonly property int m: Math.round(8 * fv.k)

        implicitWidth: fv.lay ? Math.ceil(fv.lay.w * fv.k) + 2 * fv.m : 0
        implicitHeight: fv.lay ? Math.ceil(fv.lay.h * fv.k) + 2 * fv.m : 0

        function px(v) { return fv.m + v * fv.k }
        function fs(v) { return Math.max(7, Math.round(v * fv.k)) }
        function st(id) {
            return fv.tick >= 0 && fv.run && fv.run.states[id] ? fv.run.states[id] : ""
        }
        function note(id) {
            return fv.tick >= 0 && fv.run && fv.run.notes[id] ? fv.run.notes[id] : ""
        }
        function node(id) {
            if (!fv.lay) return null
            for (var i = 0; i < fv.lay.nodes.length; i++)
                if (fv.lay.nodes[i].id === id) return fv.lay.nodes[i]
            return null
        }
        function css(c, a) {
            return "rgba(" + Math.round(c.r * 255) + "," + Math.round(c.g * 255) + ","
                   + Math.round(c.b * 255) + "," + a + ")"
        }
        // From the right of one box to the left of the next, as a curve.
        function curve(e) {
            var a = fv.node(e.from), b = fv.node(e.to)
            if (!a || !b) return null
            var x0 = fv.px(a.x + a.w), y0 = fv.px(a.y + a.h / 2)
            var x3 = fv.px(b.x), y3 = fv.px(b.y + b.h / 2)
            var d = Math.max(20 * fv.k, (x3 - x0) / 2)
            return [x0, y0, x0 + d, y0, x3 - d, y3, x3, y3]
        }
        function along(c, t) {
            var u = 1 - t
            return { x: u * u * u * c[0] + 3 * u * u * t * c[2] + 3 * u * t * t * c[4] + t * t * t * c[6],
                     y: u * u * u * c[1] + 3 * u * u * t * c[3] + 3 * u * t * t * c[5] + t * t * t * c[7] }
        }
        // The dots: two on every arrow whose step before is done and whose
        // step after is working — the work on its way in.
        readonly property var movers: {
            var out = []
            if (!fv.lay || !fv.run || fv.tick < 0) return out
            for (var i = 0; i < fv.lay.edges.length; i++) {
                var e = fv.lay.edges[i]
                if (e.back || fv.st(e.from) !== "done" || fv.st(e.to) !== "working") continue
                var c = fv.curve(e)
                if (c) { out.push({ c: c, phase: 0 }); out.push({ c: c, phase: 0.5 }) }
            }
            return out
        }
        onTickChanged: wires.requestPaint()
        onLayChanged: wires.requestPaint()
        onKChanged: wires.requestPaint()

        // The boxes round branches: each, parts, turns, route, loop.
        Repeater {
            model: fv.lay ? fv.lay.frames : []
            delegate: Rectangle {
                id: fr
                required property var modelData
                readonly property bool chosen: fv.editing && fv.selected === fr.modelData.id
                readonly property string said: fv.note(fr.modelData.id)
                x: fv.px(fr.modelData.x)
                y: fv.px(fr.modelData.y)
                width: fr.modelData.w * fv.k
                height: fr.modelData.h * fv.k
                radius: fv.fs(8)
                color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, fr.chosen ? 0.12 : 0.04)
                border.width: fr.chosen ? 2 : 1
                border.color: fr.chosen ? root.cAccent
                                        : Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.45)
                Text {
                    x: fv.fs(8)
                    y: fv.fs(4)
                    width: fr.width - fv.fs(16)
                    elide: Text.ElideRight
                    text: {
                        var t = fr.modelData.label
                        if (fr.modelData.kind === "loop")
                            t += " · up to " + fr.modelData.passes
                                 + (fr.modelData.passes === 1 ? " pass" : " passes")
                        return fr.said ? t + " — " + fr.said : t
                    }
                    color: fr.said ? root.cAccent : root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: fv.fs(11)
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: fv.editing
                    cursorShape: Qt.PointingHandCursor
                    onClicked: fv.picked(fr.modelData.id)
                }
            }
        }

        // The arrows. A loop's return runs along the bottom of its box.
        Canvas {
            id: wires
            anchors.fill: parent
            // ⚠ A HIDDEN CANVAS DOES NOT PAINT, and does not catch up when it
            // is shown: the editor receives its flow while closed, and opened
            // with every box drawn and not one arrow between them.
            onVisibleChanged: if (wires.visible) wires.requestPaint()
            onWidthChanged: wires.requestPaint()
            onHeightChanged: wires.requestPaint()
            onPaint: {
                var g = getContext("2d")
                g.reset()
                if (!fv.lay) return
                g.lineWidth = Math.max(1, 1.5 * fv.k)
                for (var i = 0; i < fv.lay.edges.length; i++) {
                    var e = fv.lay.edges[i]
                    var a = fv.st(e.from), b = fv.st(e.to)
                    var lit = a === "done" && b !== "" && b !== "skipped"
                    var off = a === "skipped" || b === "skipped"
                    var col = lit ? fv.css(root.cAccent, 0.9) : fv.css(root.cDim, off ? 0.2 : 0.55)
                    g.strokeStyle = col
                    g.fillStyle = col
                    var ex, ey, dir
                    if (e.back) {
                        var s = fv.node(e.from), t = fv.node(e.to)
                        if (!s || !t) continue
                        var sx = fv.px(s.x + s.w / 2), sy = fv.px(s.y + s.h)
                        var tx = fv.px(t.x + t.w / 2), ty = fv.px(t.y + t.h)
                        var ky = fv.px(e.track)
                        g.beginPath()
                        g.moveTo(sx, sy)
                        g.lineTo(sx, ky)
                        g.lineTo(tx, ky)
                        g.lineTo(tx, ty + 6 * fv.k)
                        g.stroke()
                        ex = tx; ey = ty; dir = -Math.PI / 2
                    } else {
                        var c = fv.curve(e)
                        if (!c) continue
                        g.beginPath()
                        g.moveTo(c[0], c[1])
                        g.bezierCurveTo(c[2], c[3], c[4], c[5], c[6], c[7])
                        g.stroke()
                        ex = c[6]; ey = c[7]; dir = 0
                    }
                    var h = 6 * fv.k
                    g.beginPath()
                    g.moveTo(ex, ey)
                    g.lineTo(ex - h * Math.cos(dir) + 0.6 * h * Math.sin(dir),
                             ey - h * Math.sin(dir) - 0.6 * h * Math.cos(dir))
                    g.lineTo(ex - h * Math.cos(dir) - 0.6 * h * Math.sin(dir),
                             ey - h * Math.sin(dir) + 0.6 * h * Math.cos(dir))
                    g.closePath()
                    g.fill()
                }
            }
        }

        Repeater {
            model: fv.movers
            delegate: Rectangle {
                id: dot
                required property var modelData
                property real t: 0
                readonly property real u: (dot.t + dot.modelData.phase) % 1
                readonly property var pt: fv.along(dot.modelData.c, dot.u)
                width: Math.max(4, Math.round(7 * fv.k))
                height: dot.width
                radius: dot.width / 2
                color: root.cAccent
                x: dot.pt.x - dot.width / 2
                y: dot.pt.y - dot.height / 2
                opacity: Math.sin(Math.PI * dot.u)
                NumberAnimation on t { from: 0; to: 1; duration: 1400; loops: Animation.Infinite }
            }
        }

        // The steps, the lanes' words, the way in and the way out.
        Repeater {
            model: fv.lay ? fv.lay.nodes : []
            delegate: Item {
                id: nd
                required property var modelData
                readonly property string s: fv.st(nd.modelData.id)
                readonly property string kind: nd.modelData.kind
                readonly property bool port: nd.kind === "in" || nd.kind === "out"
                readonly property bool round: nd.port || nd.kind === "lane"
                readonly property bool chosen: fv.editing && fv.selected === nd.modelData.id
                readonly property bool bad: nd.s === "failed" || nd.modelData.missing === true
                x: fv.px(nd.modelData.x)
                y: fv.px(nd.modelData.y)
                width: nd.modelData.w * fv.k
                height: nd.modelData.h * fv.k
                opacity: nd.s === "skipped" ? 0.35 : 1.0

                Rectangle {          // the glow round the step that is working
                    anchors { fill: parent; margins: -Math.round(4 * fv.k) }
                    radius: nd.round ? height / 2 : fv.fs(9)
                    color: "transparent"
                    border.width: 2
                    border.color: root.cAccent
                    visible: nd.s === "working"
                    SequentialAnimation on opacity {
                        running: nd.s === "working"
                        loops: Animation.Infinite
                        NumberAnimation { from: 0.15; to: 0.9; duration: 650; easing.type: Easing.InOutSine }
                        NumberAnimation { from: 0.9; to: 0.15; duration: 650; easing.type: Easing.InOutSine }
                    }
                }
                Rectangle {
                    anchors.fill: parent
                    radius: nd.round ? height / 2 : fv.fs(6)
                    color: nd.s === "working" ? root.cMine
                         : nd.s === "done" ? Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b,
                                                     nd.port ? 0.85 : 0.10)
                         : root.cPanel
                    border.width: nd.chosen || nd.s === "working" ? 2 : 1
                    border.color: nd.bad ? root.cBad
                                : nd.chosen || nd.s === "working" || nd.s === "done" ? root.cAccent
                                : Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.6)
                }
                Text {
                    visible: nd.port
                    anchors.centerIn: parent
                    text: nd.kind === "in" ? "▶" : "■"
                    color: nd.s === "done" ? root.cBg : root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: fv.fs(10)
                }
                Column {
                    visible: nd.kind === "step" || nd.kind === "handoff"
                    anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter
                              leftMargin: fv.fs(8); rightMargin: fv.fs(18) }
                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        text: nd.kind === "handoff" ? "→ " + nd.modelData.label : nd.modelData.label
                        color: nd.bad ? root.cBad : root.cText
                        font.bold: true
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: fv.fs(12)
                    }
                    Text {
                        width: parent.width
                        elide: Text.ElideRight
                        // The level first: a role runs long, and an elided
                        // level is a number nobody can read.
                        text: nd.kind === "handoff" ? "hands the answer on"
                            : nd.modelData.missing === true ? "not on the crew"
                            : (nd.modelData.level ? "Lv " + nd.modelData.level
                                                    + (nd.modelData.role ? " · " : "") : "")
                              + (nd.modelData.role || "")
                        visible: text !== ""
                        color: nd.modelData.missing === true ? root.cBad : root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: fv.fs(10)
                    }
                }
                Text {
                    visible: nd.kind === "lane"
                    anchors { fill: parent; leftMargin: fv.fs(8); rightMargin: fv.fs(8) }
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    text: nd.modelData.label
                    font.italic: nd.modelData.other === true
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: fv.fs(11)
                }
                Text {               // where the step is: ✓ ✗ … –
                    visible: !nd.round && text !== ""
                    anchors { right: parent.right; top: parent.top
                              rightMargin: fv.fs(5); topMargin: fv.fs(3) }
                    text: nd.s === "done" ? "✓" : nd.s === "failed" ? "✗"
                        : nd.s === "working" ? "…" : (nd.s === "stopped" || nd.s === "left") ? "–" : ""
                    color: nd.s === "failed" ? root.cBad : root.cAccent
                    font.bold: true
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: fv.fs(12)
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: fv.editing
                    cursorShape: Qt.PointingHandCursor
                    onClicked: fv.picked(nd.modelData.id)
                }
            }
        }
    }

    // A workflow run, in the chat: who is working, what is done, which lane
    // it took, which pass a loop is on. Fitted to the chat's width down to a
    // little over half size; past that it scrolls sideways, and says so.
    component FlowCard: Rectangle {
        id: card
        property string runId: ""
        readonly property var run: root.flowTick >= 0 ? (root.flowRuns[card.runId] || null) : null
        readonly property var lay: card.run ? card.run.layout : null
        implicitHeight: cardHead.implicitHeight + (card.lay ? cardFlick.height : 0) + root.ui(18)
        radius: 8
        color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.05)
        border.width: 1
        border.color: root.cLine

        Text {
            id: cardHead
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.ui(8) }
            wrapMode: Text.Wrap
            // ⚠ READS flowTick ITSELF. `card.run` is the same object from the
            // first record to the last, so a binding on it alone is never told
            // the run finished — the card said "working" under a finished run.
            text: {
                var r = root.flowTick >= 0 ? card.run : null
                if (!r) return ""
                var t = "workflow " + r.flow + " — "
                if (r.status === "running") return t + "working"
                if (r.status === "done")
                    return t + (r.handoff ? "done, handed to " + r.handoff : "done")
                         + (r.partial ? " (a branch was left out)" : "")
                return t + r.status + (r.why ? ": " + r.why : "")
            }
            color: root.flowTick >= 0 && card.run && card.run.status !== "running"
                   && card.run.status !== "done" ? root.cBad : root.cDim
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(12)
        }
        Flickable {
            id: cardFlick
            anchors { left: parent.left; right: parent.right; top: cardHead.bottom
                      leftMargin: root.ui(4); rightMargin: root.ui(4); topMargin: root.ui(4) }
            height: cardView.implicitHeight + (cardBar.visible ? cardBar.height : 0)
            contentWidth: cardView.implicitWidth
            contentHeight: cardView.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            flickableDirection: Flickable.HorizontalFlick
            ScrollBar.horizontal: SynScrollBar { id: cardBar }
            FlowView {
                id: cardView
                lay: card.lay
                run: card.run
                tick: root.flowTick
                // The view is lay.w * k plus 8k of margin a side, rounded up:
                // fitted against all of that, or a diagram that fits shows a
                // scrollbar for the odd pixel.
                k: card.lay ? Math.max(0.55 * root.textScale / 100,
                                       Math.min(root.textScale / 100,
                                                (cardFlick.width - 3) / (card.lay.w + 16)))
                            : 1
            }
        }
    }

    // ── What feedback taught, in the chat (vibe/learn.py) ──────────────────
    //
    // LEARNED: a rating or a correction was kept. Its colour is what kind of
    // lesson it is — green to keep doing, amber to avoid, the accent for a
    // rule — and Undo takes it back (a new lesson goes, a changed one is put
    // back as it was).
    component LearnCard: Rectangle {
        id: lc
        property var d: ({})
        readonly property bool gone: root.lessonGoneSince(lc.d.id, lc.d.seq)
        readonly property color tone: root.toneColor(lc.d.tone)
        // Where Undo ends, for tests/window_test.sh: inside the card or not.
        readonly property real undoRight: lcUndo.x + lcUndo.width
        readonly property string who: lc.d.verdict === "rule" ? "Learned your rule"
            : ((lc.d.agents && lc.d.agents.length ? lc.d.agents.join(", ") : "The crew")
               + (lc.d["new"] ? " learned" : " learned more"))
        implicitHeight: (lcOn.visible ? lcOn.y + lcOn.implicitHeight : lcText.y + lcText.implicitHeight)
                        + root.ui(9)
        radius: 8
        color: Qt.rgba(lc.tone.r, lc.tone.g, lc.tone.b, lc.gone ? 0.03 : 0.09)
        border.width: 1
        border.color: Qt.rgba(lc.tone.r, lc.tone.g, lc.tone.b, lc.gone ? 0.15 : 0.45)

        Rectangle {         // the kind of lesson, down the left edge
            anchors { left: parent.left; top: parent.top; bottom: parent.bottom; margins: 1 }
            width: root.ui(3)
            radius: 2
            color: lc.tone
            opacity: lc.gone ? 0.3 : 1
        }
        Text {
            id: lcHead
            anchors { left: parent.left; leftMargin: root.ui(12); top: parent.top
                      topMargin: root.ui(7); right: lcUndo.left; rightMargin: root.ui(8) }
            text: "✦ " + lc.who
            elide: Text.ElideRight
            color: lc.gone ? root.cDim : lc.tone
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(11)
            font.bold: true
            font.letterSpacing: 0.4
        }
        Text {
            id: lcUndo
            anchors { right: parent.right; rightMargin: root.ui(10); verticalCenter: lcHead.verticalCenter }
            text: lc.gone ? "Undone" : "Undo"
            color: lc.gone ? root.cDim : (lcUndoArea.containsMouse ? root.cText : root.cAccent)
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(12)
            MouseArea {
                id: lcUndoArea
                anchors { fill: parent; margins: -6 }
                enabled: !lc.gone
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.send("unlearn " + lc.d.id)
            }
        }
        Text {
            id: lcText
            anchors { left: lcHead.left; right: parent.right; rightMargin: root.ui(10)
                      top: lcHead.bottom; topMargin: root.ui(3) }
            text: lc.d.text || ""
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            color: lc.gone ? root.cDim : root.cText
            font.strikeout: lc.gone
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(13)
        }
        Text {              // what the work was, when the words do not say
            id: lcOn
            visible: !!lc.d.task && (lc.d.text || "").indexOf(lc.d.task) < 0
            anchors { left: lcText.left; right: lcText.right; top: lcText.bottom; topMargin: root.ui(2) }
            text: "on “" + (lc.d.task || "") + "”"
            elide: Text.ElideRight
            color: root.cDim
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(11)
        }
    }

    // BRIEFED: this turn was told these lessons. Drawn only when they differ
    // from the last turn shown (serve._on_brief); Forget takes one out of
    // every turn from now on.
    component BriefCard: Rectangle {
        id: bc
        property var d: ({})
        property bool open: false
        readonly property var rules: bc.d.rules || []
        readonly property int shownN: bc.open ? bc.rules.length : Math.min(3, bc.rules.length)
        implicitHeight: bcCol.implicitHeight + root.ui(14)
        radius: 8
        color: "transparent"
        border.width: 1
        border.color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.25)

        Column {
            id: bcCol
            anchors { left: parent.left; right: parent.right; top: parent.top
                      leftMargin: root.ui(10); rightMargin: root.ui(10); topMargin: root.ui(7) }
            spacing: root.ui(3)
            Text {
                width: bcCol.width
                text: "◈ Briefed with your feedback"
                      + (bc.rules.length > 1 ? " · " + bc.rules.length + " lessons" : "")
                elide: Text.ElideRight
                color: root.cAccent
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(11)
                font.bold: true
                font.letterSpacing: 0.4
            }
            Repeater {
                model: bc.shownN
                delegate: Item {
                    id: br
                    required property int index
                    readonly property var r: bc.rules[br.index] || ({})
                    readonly property bool gone: root.lessonGoneSince(br.r.id, bc.d.seq)
                    width: bcCol.width
                    height: Math.max(brText.implicitHeight, brForget.implicitHeight)
                    Text {
                        id: brMark
                        anchors { left: parent.left; verticalCenter: parent.verticalCenter }
                        text: root.toneMark(br.r.tone)
                        color: br.gone ? root.cDim : root.toneColor(br.r.tone)
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                    }
                    Text {
                        id: brText
                        anchors { left: brMark.right; leftMargin: root.ui(6)
                                  right: brForget.left; rightMargin: root.ui(8)
                                  verticalCenter: parent.verticalCenter }
                        text: br.r.text || ""
                        elide: Text.ElideRight
                        textFormat: Text.PlainText
                        color: br.gone ? root.cDim : root.cText
                        font.strikeout: br.gone
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                    Text {
                        id: brForget
                        anchors { right: parent.right; verticalCenter: parent.verticalCenter }
                        text: br.gone ? "Forgotten" : "Forget"
                        color: br.gone ? root.cDim : (brArea.containsMouse ? root.cBad : root.cDim)
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                        MouseArea {
                            id: brArea
                            anchors { fill: parent; margins: -5 }
                            enabled: !br.gone
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.send("forget " + br.r.id)
                        }
                    }
                }
            }
            Text {
                visible: !bc.open && bc.rules.length > 3
                text: "+ " + (bc.rules.length - 3) + " more"
                color: root.cAccent
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(11)
                MouseArea {
                    anchors { fill: parent; margins: -5 }
                    cursorShape: Qt.PointingHandCursor
                    onClicked: bc.open = true
                }
            }
        }
    }

    // A chart the model drew, or an image it showed (vibe/pictures.py): the
    // picture, then Numbers — the chart as text, for whoever the colours do
    // not reach — and Open, full size in the picture viewer. A chart comes in
    // both themes and the window shows its own.
    component PictureCard: Item {
        id: pc
        property var d: ({})
        property bool numbers: false
        readonly property bool chart: pc.d.kind === "chart"
        readonly property string file: (root.isLight ? pc.d.light : pc.d.src) || pc.d.src || ""
        readonly property string url: pc.file === "" ? ""
            : "file://" + pc.file.split("/").map(encodeURIComponent).join("/")
        // A chart is drawn 720 wide; shown no wider than reads comfortably.
        // An image is never stretched past its own size (the engine read it
        // off the file's header; 0 when it could not).
        readonly property real cap: root.ui(pc.chart ? 600 : 520)
        readonly property real picW: Math.min(pc.width, pc.cap, pc.chart || !pc.d.w ? pc.cap : pc.d.w)
        // Where things ended up, for tests/window_test.sh.
        readonly property alias shownH: pcImg.height
        readonly property alias status: pcImg.status
        readonly property alias numbersShown: pcNums.visible
        implicitHeight: pcCol.implicitHeight

        Column {
            id: pcCol
            width: pc.width
            spacing: root.ui(4)
            Image {
                id: pcImg
                width: pc.picW
                height: pcImg.status === Image.Error ? 0
                      : pc.chart ? (pc.d.w ? Math.round(pc.picW * pc.d.h / pc.d.w) : 0)
                      : pc.d.w > 0 && pc.d.h > 0 ? Math.min(root.ui(420), Math.round(pc.picW * pc.d.h / pc.d.w))
                      : pcImg.implicitWidth > 0
                        ? Math.min(root.ui(420), Math.round(pc.picW * pcImg.implicitHeight / pcImg.implicitWidth))
                        : root.ui(120)
                source: pc.url
                // Twice the widest it is shown, so it stays sharp on a HiDPI
                // screen — and no more than an image's own pixels, which Qt
                // would otherwise scale up to fill.
                sourceSize.width: Math.round(pc.chart || !pc.d.w ? pc.cap * 2 : Math.min(pc.d.w, pc.cap * 2))
                fillMode: Image.PreserveAspectFit
                horizontalAlignment: Image.AlignLeft
                asynchronous: true
                smooth: true
                mipmap: true
                Accessible.role: Accessible.Graphic
                Accessible.name: pc.d.title || ""
                Accessible.description: pc.d.text || ""
                MouseArea {
                    anchors.fill: parent
                    enabled: pcImg.status === Image.Ready
                    cursorShape: Qt.PointingHandCursor
                    onClicked: Qt.openUrlExternally(pc.url)
                }
            }
            Text {
                visible: pcImg.status === Image.Error
                width: pc.picW
                text: "The picture could not be shown: " + pc.file
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                color: root.cBad
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            Item {
                width: pc.picW
                height: pcLinks.implicitHeight
                Text {
                    anchors { left: parent.left; right: pcLinks.left; rightMargin: root.ui(10)
                              verticalCenter: parent.verticalCenter }
                    text: pc.chart ? "" : (pc.d.title || "")
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                    color: root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(11)
                }
                Row {
                    id: pcLinks
                    anchors.right: parent.right
                    spacing: root.ui(14)
                    Text {
                        id: pcNumbers
                        visible: pc.chart && (pc.d.text || "") !== ""
                        text: pc.numbers ? "Hide numbers" : "Numbers"
                        color: pcNumArea.containsMouse ? root.cText : root.cAccent
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                        MouseArea {
                            id: pcNumArea
                            anchors { fill: parent; margins: -5 }
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: pc.numbers = !pc.numbers
                        }
                    }
                    Text {
                        visible: pcImg.status !== Image.Error && pc.url !== ""
                        text: "Open"
                        color: pcOpenArea.containsMouse ? root.cText : root.cAccent
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                        MouseArea {
                            id: pcOpenArea
                            anchors { fill: parent; margins: -5 }
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: Qt.openUrlExternally(pc.url)
                        }
                    }
                }
            }
            Text {
                id: pcNums
                visible: pc.numbers
                width: pc.picW
                text: pc.d.text || ""
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                color: root.cDim
                font.family: "monospace"
                font.pixelSize: root.ui(12)
            }
        }
    }

    // The editor's own controls, in the window's colours.
    component FeButton: Rectangle {
        id: fb
        property string text: ""
        signal clicked()
        implicitWidth: fbl.implicitWidth + root.ui(16)
        implicitHeight: root.ui(26)
        radius: root.ui(5)
        color: fbm.containsMouse && fb.enabled ? root.cMine : "transparent"
        border.width: 1
        border.color: fb.enabled ? Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.5) : root.cLine
        Text {
            id: fbl
            anchors.centerIn: parent
            text: fb.text
            color: fb.enabled ? root.cText : root.cDim
            font.family: root.uiFont || "sans-serif"
            font.pixelSize: root.ui(12)
        }
        MouseArea {
            id: fbm
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: fb.clicked()
        }
    }

    component FeField: TextField {
        id: ff
        color: root.cText
        placeholderTextColor: root.cDim
        selectByMouse: true
        implicitHeight: root.ui(28)
        leftPadding: root.ui(8)
        rightPadding: root.ui(8)
        font.family: root.uiFont || "sans-serif"
        font.pixelSize: root.ui(12)
        background: Rectangle {
            radius: root.ui(5)
            color: root.cBg
            border.width: 1
            border.color: ff.activeFocus ? root.cAccent
                                         : Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.4)
        }
    }

    // ── Engine state ────────────────────────────────────────────────────────
    property string backend: "…"
    property string modelName: ""
    property bool   cloud: false
    property bool   busy: false
    property string mode: "auto"
    // What AUTO actually chose for the turn being answered. Shown beside the
    // selector so a routed turn is legible: "auto · plan" is the assistant
    // saying which way it went, which is the only thing that makes an
    // automatic choice reviewable rather than mysterious.
    property string turnMode: ""
    // What this box can do with a voice, reported by the engine rather than
    // probed here — the window must not load piper to find out whether piper
    // is installed.
    property string canSpeak: "no"
    property string canHear: "no"

    // The assistant's voice, and the set to choose from. Both come from the
    // engine's state records rather than being listed here — a second copy of
    // the persona names in QML is a list that goes stale the day one is added.
    property string persona: "default"
    property var personaList: []
    // The backends, from the engine's provider list (vibe/providers.py), and
    // what the paid ones have cost today — the long line for the menu, the
    // short figure for the header.
    property var providerList: []
    property string spendLine: ""
    property bool lingerOn: false
    property string spendToday: ""

    // The focus timer, as the bar sees it: a deadline in epoch seconds, and a
    // clock that ticks only while there is something to count.
    property int pomEnds: 0
    property int pomNow: 0
    property bool   reading: false
    property bool   listening: false
    property bool   waking: false
    property string pendingId: ""
    // The rating strip (vibe/xp.py): the last turn that did real work, who did
    // it, and — once rated — what the rating did, for a few seconds.
    property string rateJob: ""
    property string rateWho: ""
    property string rateNote: ""
    // A missed rating asks what it should have done; until the next line is
    // sent, the input box says that is what it is for.
    property bool rateAsk: false

    // ── What feedback taught (vibe/learn.py) ────────────────────────────────
    //
    // L records. A card in the chat holds its own receipt; what has since been
    // undone or forgotten is looked up here, by lesson id, against the
    // sequence number the card was drawn at — so a later lesson with the same
    // id is not shown as undone, and a card scrolled out and drawn again
    // still knows.
    property bool learningOn: true
    // Pictures waiting to go with the next line ([{path, name, w, h}], the
    // engine's S attached), and whether one is being dragged over the window.
    property var attached: []
    // E-STOP (vibe/halt.py): held, and since when and from where — the
    // engine's S halted, which it re-sends when the phone or a terminal
    // changes it.
    property bool haltedOn: false
    property string haltedSince: ""
    // The active quest (vibe/quests.py), what an empty conversation opens
    // on; after a played one, {id,title,ask} — whether it is done; and the
    // line a pressed Done said, shown on the card while nothing is said yet.
    property var quest: null
    property var questAsk: null
    property string questDoneLine: ""
    property bool dropping: false
    // The last command sent to the engine, for tests/window_test.sh.
    property string lastSent: ""
    property bool lessonsOn: false
    property var lessonList: []
    property var lessonGone: ({})
    property int learnSeq: 0
    property int learnTick: 0
    function toneColor(t) { return t === "keep" ? root.cGood : t === "avoid" ? root.cWarn : root.cAccent }
    function toneMark(t) { return t === "keep" ? "▲" : t === "avoid" ? "▼" : "◆" }
    function openLessons() {
        root.editorOn = false; root.usageOn = false; root.lessonsOn = true; root.send("lessons")
    }

    // ☰ ▸ Usage…: the calendar the engine adds up (a D record, vibe/usage.py),
    // which of its three figures is drawn, and the day pointed at (an index
    // into its days; -1 until one arrives, then today).
    property bool usageOn: false
    property var usageCal: null
    property string usageMetric: "jobs"
    property int usageSel: -1
    readonly property var usageTitle: ({ jobs: "Jobs per day", spend: "What paid backends cost, per day",
                                         tokens: "Tokens on paid backends, per day" })
    function openUsage() {
        root.editorOn = false; root.lessonsOn = false
        root.usageSel = -1; root.usageOn = true; root.send("usage")
    }
    function lessonGoneSince(id, seq) {
        return root.learnTick >= 0 && (root.lessonGone[String(id)] || 0) > (seq || 0)
    }
    function onLesson(d) {
        if (d.kind === "learned" || d.kind === "briefed") {
            d.seq = ++root.learnSeq
            root.say(d.kind, JSON.stringify(d))
        } else if (d.kind === "list") {
            root.lessonList = d.lessons || []
            root.learningOn = !!d.on
        } else if (d.kind === "undone" || d.kind === "forgot") {
            var g = root.lessonGone
            g[String(d.id)] = ++root.learnSeq
            root.lessonGone = g
            root.learnTick++
        }
    }
    property string pendingTool: ""
    property string pendingArgs: ""
    // What the ask wants, in a sentence (vibe/asking.py), and when its answer
    // becomes no: the engine's seconds, made a deadline on this clock when
    // the C record arrives. `pendingNow` ticks only while something asks.
    property string pendingWants: ""
    property int pendingSecs: 0
    property real pendingUntil: 0
    property real pendingNow: 0
    readonly property real pendingLeft: root.pendingId === "" ? 0
                                        : Math.max(0, (root.pendingUntil - root.pendingNow) / 1000)
    function mmss(s) { s = Math.ceil(s); return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2) }

    // The turns on screen. `kind` is who is speaking: me, it, tool, note, bad
    // — or a card: flow, learned, briefed, picture (its JSON in `text`).
    ListModel { id: log }

    // ── The companion's own records ─────────────────────────────────────────
    //
    // ⛔ THEY ARRIVE AS FIELDS, NOT AS THE CLI's LINES. `/todo` prints
    // `[ ] !! #3 buy milk` and that is right in a terminal; a panel has to draw
    // a checkbox and know which id it belongs to, so the engine sends `P`
    // records carrying the rows themselves. Parsing the printed line back into
    // fields here would be a second renderer that goes wrong the day one of
    // them changes.
    ListModel { id: todos }
    ListModel { id: habits }
    ListModel { id: goals }
    property var stats: ({})

    function fill(model, json) {
        var arr = []
        try { arr = JSON.parse(json) } catch (e) { arr = [] }
        model.clear()
        for (var i = 0; i < arr.length; i++)
            model.append(arr[i])
    }

    // A tool result is whatever the tool returned — a grep over a big file is
    // thousands of lines, and pasting all of it into the transcript buries the
    // reply that follows. The head of it is the part that says whether it
    // worked.
    // ⚠ SIX LINES CUT THE ANSWER IN HALF. The budget was set for a directory
    // listing, where the first few rows are a sample and the rest is more of
    // the same. A machine's specifications are not a sample — clipped at six,
    // "pc stats" showed the CPU and the memory and hid every drive behind
    // "… (6 more lines)", which is a chat window keeping the answer from the
    // person who asked for it. A screenful, and anything genuinely long is
    // still cut rather than allowed to take the window.
    readonly property int clipLines: 16
    readonly property int clipChars: 1200

    function clip(text) {
        var lines = text.split("\n")
        var head = lines.slice(0, root.clipLines).join("\n")
        if (head.length > root.clipChars)
            head = head.substring(0, root.clipChars) + "…"
        if (lines.length > root.clipLines)
            head += "\n… (" + (lines.length - root.clipLines) + " more lines)"
        return head
    }

    // ⛔ FOLLOW THE TAIL ONLY WHEN THE READER IS AT IT. Jumping to the end on
    // every record is right while the answer is being watched and wrong the
    // moment somebody scrolls up to re-read something: a streaming reply would
    // yank them back to the bottom several times a second, which is a scrollbar
    // that cannot be used. Anchored at the bottom, it follows; scrolled away,
    // it stays put and the bar shows the new content arriving below.
    readonly property int followSlack: 24

    function atTail() {
        return chat.contentHeight <= chat.height ||
               chat.contentY >= chat.contentHeight - chat.height - root.followSlack
    }

    function follow() {
        if (root.atTail()) chat.positionViewAtEnd()
    }

    function say(kind, text) {
        const tail = root.atTail()
        log.append({ kind: kind, text: text })
        if (tail) chat.positionViewAtEnd()
    }

    // The assistant's reply arrives token by token, so the last turn GROWS
    // rather than a new one being appended per chunk — otherwise a paragraph
    // is fifty rows in the list and the scroll position fights the reader.
    function append(text) {
        const tail = root.atTail()
        if (log.count > 0 && log.get(log.count - 1).kind === "it") {
            log.setProperty(log.count - 1, "text", log.get(log.count - 1).text + text)
        } else {
            log.append({ kind: "it", text: text })
        }
        if (tail) chat.positionViewAtEnd()
    }


    // ── Workflows, drawn (vibe/flow_view.py) ────────────────────────────────
    //
    // A run being watched: its picture and where each step is, by the run's
    // job id — the chat row holds only the id. `flowTick` moves on every W
    // record, and the drawings look at it (see FlowView).
    property var flowRuns: ({})
    property int flowTick: 0
    // The editor: the flow on the canvas (name, line, layout, description,
    // budget, wait), the box chosen, and what the engine last said of it.
    property bool editorOn: false
    property var fe: ({})
    property bool feNew: true
    property string feSel: ""
    property string feMsg: ""
    property bool feBad: false
    property var feMembers: []
    property var feFlows: []
    property var fePresets: []

    function flowSend(req) { root.send("flow " + encodeURIComponent(JSON.stringify(req))) }
    function feEdit(op) { op.line = root.fe.line || ""; root.flowSend(op) }
    function openEditor() {
        root.lessonsOn = false
        root.usageOn = false
        root.editorOn = true
        root.flowSend(root.fe.line ? { op: "list" } : { op: "new" })
    }

    function onFlowReply(r) {
        if (r.members) root.feMembers = r.members
        if (r.flows) root.feFlows = r.flows
        if (r.presets) root.fePresets = r.presets
        if (r["for"] === "list") return
        root.feBad = !!r.error
        if (r.error) {
            // A change refused: the line it was made to comes back unchanged.
            root.feMsg = r.error
            if (r["for"] !== "open" && r["for"] !== "save" && r.layout)
                root.fe = Object.assign({}, root.fe, { line: r.line, layout: r.layout })
            return
        }
        if (r["for"] === "open" || r["for"] === "new" || r["for"] === "save") {
            root.fe = { name: r.name, line: r.line, layout: r.layout,
                        description: r.description, budget: r.budget, wait: r.wait }
            root.feNew = r["for"] === "new"
            root.feSel = ""
            root.feMsg = r["for"] === "save" ? "Saved " + r.saved + "." : ""
            return
        }
        root.fe = Object.assign({}, root.fe, { line: r.line, layout: r.layout })
        root.feSel = r.select || ""
        root.feMsg = ""
    }

    // Every box of a run at `prefix` or inside it.
    function runUnder(r, prefix, fn) {
        var ns = r.layout ? r.layout.nodes : []
        for (var i = 0; i < ns.length; i++)
            if (ns[i].id === prefix || ns[i].id.indexOf(prefix + ".") === 0) fn(ns[i].id)
    }
    // The branches of the box at `at` other than `keep`, dimmed: the lanes a
    // route did not take, the branches whose turn it was not.
    function runSkip(r, at, keep) {
        var ns = r.layout ? r.layout.nodes : []
        for (var i = 0; i < ns.length; i++) {
            var id = ns[i].id
            if (id.indexOf(at + ".") !== 0) continue
            var br = at + "." + id.substring(at.length + 1).split(".")[0]
            if (br !== keep) r.states[id] = "skipped"
        }
    }

    function onWatch(ev) {
        var runs = root.flowRuns
        if (ev.ev === "start") {
            runs[ev.run] = { flow: ev.flow, layout: ev.layout, states: { "in": "done" },
                             notes: {}, status: "running", why: "", handoff: "", partial: false }
            root.flowTick++
            const tail = root.atTail()
            log.append({ kind: "flow", text: ev.run })
            if (tail) chat.positionViewAtEnd()
            return
        }
        var r = runs[ev.run]
        if (!r) return
        if (ev.ev === "step") {
            r.states[ev.at] = ev.state
        } else if (ev.ev === "lane") {
            root.runSkip(r, ev.at, ev.to)
            r.states[ev.to] = "done"
        } else if (ev.ev === "turn") {
            root.runSkip(r, ev.at, ev.to)
            r.notes[ev.at] = "branch " + (ev.branch + 1) + "'s turn"
        } else if (ev.ev === "pass") {
            r.notes[ev.at] = "pass " + ev.n + " of " + ev.of
        } else if (ev.ev === "approved") {
            r.notes[ev.at] = "approved on pass " + ev.n
        } else if (ev.ev === "plan") {
            r.notes[ev.at] = ev.state === "working" ? "splitting the job…"
                           : ev.state === "failed" ? "could not split the job" : ""
        } else if (ev.ev === "parts") {
            r.notes[ev.at] = ev.n + " parts"
            for (var b = ev.branches; b < 6; b++)
                root.runUnder(r, ev.at + "." + b, function (id) { r.states[id] = "skipped" })
        } else if (ev.ev === "left") {
            root.runUnder(r, ev.at, function (id) {
                if (r.states[id] === "working" || !r.states[id]) r.states[id] = "left"
            })
        } else if (ev.ev === "end") {
            r.status = ev.status
            r.why = ev.why || ""
            r.handoff = ev.handoff || ""
            r.partial = !!ev.partial
            // A step still working when the run is over did not finish.
            for (var id in r.states)
                if (r.states[id] === "working") r.states[id] = "stopped"
            if (ev.status === "done") {
                if (ev.handoff) {
                    var ns = r.layout ? r.layout.nodes : []
                    for (var i = 0; i < ns.length; i++)
                        if (ns[i].kind === "handoff") r.states[ns[i].id] = "done"
                } else {
                    r.states["out"] = "done"
                }
            }
        }
        root.flowTick++
    }

    // ── The wire ────────────────────────────────────────────────────────────
    function dec(s) {
        // ⛔ "%00" IS THE ENGINE'S EMPTY FIELD, and decodeURIComponent turns it
        // into a NUL CHARACTER, which is not "". The X branch below tells a
        // tool CALL from its RESULT by asking whether the name is empty — so
        // without this line it never is, every result renders as the call's
        // "…", and the tool output is dropped exactly as it was before that
        // branch was written. Mirrors dec() in serve.py.
        if (s === "%00") return ""
        if (s.indexOf("%") < 0) return s
        try { return decodeURIComponent(s) } catch (e) { return s }
    }

    function onRecord(line) {
        if (line === "") return
        const f = line.split("\t")
        const tag = f[0]
        const a = f.length > 1 ? dec(f[1]) : ""
        const b = f.length > 2 ? dec(f[2]) : ""
        const c = f.length > 3 ? dec(f[3]) : ""

        if (tag === "S") {
            if (a === "backend")  root.backend = b
            else if (a === "model")    root.modelName = b
            else if (a === "cloud")    root.cloud = (b === "yes")
            else if (a === "mode")     root.mode = b
            else if (a === "persona")  root.persona = b
            else if (a === "personas") root.personaList = b.split(" ").filter(x => x.length)
            else if (a === "providers") root.providerList = b.split(" ").filter(x => x.length)
            else if (a === "spend")    root.spendLine = b
            else if (a === "spendtoday") root.spendToday = b
            else if (a === "linger")   root.lingerOn = (b === "on")
            else if (a === "learning") root.learningOn = (b === "on")
            else if (a === "attached") { try { root.attached = JSON.parse(b) } catch (e) { root.attached = [] } }
            else if (a === "halted") {
                root.haltedOn = b !== ""
                try { root.haltedSince = b !== "" ? (JSON.parse(b).since || "") : "" }
                catch (e) { root.haltedSince = "" }
            }
            else if (a === "quest") {
                try { root.quest = b !== "" ? JSON.parse(b) : null } catch (e) { root.quest = null }
            }
            else if (a === "questask") {
                try { root.questAsk = b !== "" ? JSON.parse(b) : null } catch (e) { root.questAsk = null }
            }
            else if (a === "questdone") {
                if (log.count === 0) root.questDoneLine = b
                else root.say("note", b)
            }
            else if (a === "reset") {
                log.clear(); root.flowRuns = ({}); root.questDoneLine = ""
                // The rating asked about a turn that is no longer on screen.
                root.rateJob = ""; root.rateNote = ""; root.rateAsk = false
                rateNoteTimer.stop()
            }
            root.firstRecord = true
        } else if (tag === "V") {
            if (a === "speak")          root.canSpeak = b
            else if (a === "listen")    root.canHear = b
            else if (a === "reading")   root.reading = (b === "yes")
            else if (a === "listening") root.listening = (b === "yes")
            else if (a === "wake")      root.waking = (b === "on")
            else if (a === "heard")     root.say("me", b)
        } else if (tag === "M") {
            root.turnMode = a
        } else if (tag === "U") {
            root.say("me", a)
            root.busy = true
            root.rateJob = ""
            root.rateNote = ""
            root.rateAsk = false
        } else if (tag === "K") {
            // synsh answered it. Marked as its own kind, because "the desktop
            // answered this without a model" is worth being able to see.
            root.say("note", a)
        } else if (tag === "N") {
            // A line of subtext from the engine itself — what a choice just
            // made means (a provider's note). Drawn like synsh's, dimmed.
            root.say("note", a)
        } else if (tag === "T") {
            root.append(a)
        } else if (tag === "X") {
            // ⛔ TWO RECORDS, TWO DIFFERENT FIELDS. The engine sends the CALL
            // as ("X", name, "…") and the RESULT as ("X", "", result) — so a
            // branch reading only `a` shows every call and DROPS every result,
            // errors included. That is how `Error: nothing here is called
            // 'downloads'` became a window that said the folder was open: the
            // one line saying otherwise was never drawn.
            if (a !== "") root.say("tool", a + "…")
            else if (b !== "") root.say(b.indexOf("Error") === 0 ? "bad" : "tool",
                                        root.clip(b))
        } else if (tag === "G") {
            // A picture under the answer, in place of its tool's result.
            root.say("picture", a)
        } else if (tag === "C") {
            if (b === "") {
                // Nobody answered in time: the engine took it as a no.
                if (root.pendingId === a) {
                    root.say("bad", "⌛ No answer in "
                                    + (root.pendingSecs >= 60 ? Math.round(root.pendingSecs / 60) + " min"
                                                              : root.pendingSecs + " s")
                                    + ", so it was declined: " + (root.pendingWants || root.pendingTool))
                    root.pendingId = ""
                }
            } else {
                root.pendingTool = b
                root.pendingArgs = c
                root.pendingWants = f.length > 5 ? dec(f[5]) : ""
                root.pendingSecs = f.length > 4 ? (parseInt(dec(f[4])) || 0) : 0
                root.pendingNow = Date.now()
                root.pendingUntil = root.pendingNow + root.pendingSecs * 1000
                root.pendingId = a
            }
        } else if (tag === "P") {
            if (a === "todos")       root.fill(todos, b)
            else if (a === "habits") root.fill(habits, b)
            else if (a === "goals")  root.fill(goals, b)
            else if (a === "stats")  { try { root.stats = JSON.parse(b) } catch (e) { root.stats = ({}) } }
        } else if (tag === "A") {
            root.say("bad", a)
        } else if (tag === "R") {
            // ("R", job, agents) offers a rating; ("R", "", text) says what
            // one did.
            if (a !== "") { root.rateJob = a; root.rateWho = b; root.rateNote = "" }
            else {
                root.rateJob = ""; root.rateNote = b
                root.rateAsk = (c === "ask")
                // Long enough to read the question and start the answer.
                rateNoteTimer.interval = root.rateAsk ? 20000 : 6000
                rateNoteTimer.restart()
            }
            Qt.callLater(function() { if (root.atTail()) chat.positionViewAtEnd() })
        } else if (tag === "L") {
            try { root.onLesson(JSON.parse(a)) } catch (e) {}
        } else if (tag === "D") {
            try {
                var cal = JSON.parse(a)
                if (root.usageSel < 0 || root.usageSel >= cal.days.length) root.usageSel = cal.days.length - 1
                root.usageCal = cal
            } catch (e) {}
        } else if (tag === "F") {
            // The workflow editor's answer (serve.flow_edit).
            try { root.onFlowReply(JSON.parse(a)) } catch (e) { root.feMsg = String(e); root.feBad = true }
        } else if (tag === "W") {
            // A workflow run, step by step (flows.py, "watching a run").
            try { root.onWatch(JSON.parse(a)) } catch (e) {}
        } else if (tag === "E") {
            root.busy = false
            // A turn may have run a job or paid for a request: the calendar
            // on screen is re-added up, not left a turn behind.
            if (root.usageOn) root.send("usage")
        }
    }

    // ⛔ NOTHING MAY BE WRITTEN BEFORE THE ENGINE HAS SPAWNED. A Process write
    // made before the child exists is DROPPED, in silence — so a line typed
    // into a window that opened a moment ago would vanish and the assistant
    // would look like it had ignored it. The engine's first record is the
    // proof it is there; anything typed before that waits in `queued`.
    property bool firstRecord: false
    property var queued: []

    function send(cmd) {
        root.lastSent = cmd
        if (!root.firstRecord) { root.queued.push(cmd); return }
        eng.write(cmd + "\n")
    }

    onFirstRecordChanged: {
        if (!root.firstRecord) return
        for (const q of root.queued) eng.write(q + "\n")
        root.queued = []
        // The panel has nothing in it until it is asked. ⚠ Asked ONCE, here,
        // rather than polled: every later change comes back on the `P` records
        // the engine sends at the end of a turn, so a timer would be a query a
        // second answering a question nothing had asked.
        root.send("companion")
    }

    // A companion command, run as though it had been typed. ⚠ THROUGH THE SAME
    // PATH: `serve._slash()` answers these before synsh and before the model,
    // so a menu entry and a typed line cannot come to mean different things.
    function slash(cmd) { root.send("ask " + encodeURIComponent(cmd)) }

    // …and for the ones that need an argument. ⛔ PREFILLED, NOT RUN. `/quant`
    // with no ticker prints its usage, and a menu entry whose whole effect is a
    // usage line teaches people that the menu does not work.
    function prefill(text) {
        input.text = text
        input.cursorPosition = text.length
        input.forceActiveFocus()
    }

    Process {
        id: eng
        running: true
        stdinEnabled: true
        command: [root.bin, "serve"]
        stdout: SplitParser {
            splitMarker: "\n"
            onRead: (line) => root.onRecord(line)
        }
        // The engine exiting is the window's cue to go too — otherwise the
        // window sits there taking lines that reach nothing.
        onExited: Qt.quit()
    }

    // ── Chrome ──────────────────────────────────────────────────────────────
    Rectangle {
        anchors.fill: parent
        color: root.cBg

        Rectangle {           // header
            id: head
            anchors { top: parent.top; left: parent.left; right: parent.right }
            height: Math.max(40, root.ui(40))
            color: root.cPanel

            /*
             * ⛔ A HEADER IS A BUDGET, NOT A CHAIN.
             *
             * Every control used to sit in one Row anchored to the RIGHT edge,
             * which fits at 820 wide and runs off the LEFT of the window at
             * 420: dragged to its minimum this window drew `efault ▾` where the
             * persona chip was, and the model name — anchored between the left
             * edge and a Row wider than the window — had negative width and was
             * not drawn at all. velle, 2026-08-30: "the text formatting is a
             * bit of a mess", over a screenshot of exactly that.
             *
             * A Row cannot be asked to fit. So the header is: one menu button
             * pinned left, the controls that must be reachable at any size
             * pinned right, the model name taking whatever is left over and
             * eliding, and EVERYTHING ELSE in the ☰ menu — which is one glyph
             * at one width whatever the window is doing.
             *
             * ⚠ THE BREAKPOINTS ARE IN ui() UNITS. At a 150% desktop font every
             * control here is half as wide again; a threshold written in raw
             * pixels would go on showing a row that no longer fits.
             */
            Text {
                id: burger
                anchors { left: parent.left; leftMargin: 12
                          verticalCenter: parent.verticalCenter }
                text: "☰"
                color: mainMenu.opened ? root.cAccent : root.cText
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(15)
                MouseArea {
                    anchors.fill: parent
                    anchors.margins: -6          // a 15px glyph is not a target
                    cursorShape: Qt.PointingHandCursor
                    onClicked: mainMenu.open()
                }

                /*
                 * ⛔ THIS IS WHERE THE COMPANION LIVES ON A SMALL WINDOW.
                 *
                 * velle, 2026-08-30: "i don't really see the velle.ai
                 * features". They shipped as slash commands and nothing on
                 * screen said so — a feature nobody can find is a feature that
                 * did not ship. Every one of them is named here, and the ones
                 * that need an argument PREFILL the input rather than running:
                 * a menu entry that fails because it was given no ticker
                 * teaches people not to use the menu.
                 */
                SynMenu {
                    id: mainMenu

                    SynMenuItem {
                        text: "Tasks"
                        onTriggered: root.slash("/todo")
                    }
                    SynMenuItem {
                        text: "Habits"
                        onTriggered: root.slash("/habit")
                    }
                    SynMenuItem {
                        text: "Goals"
                        onTriggered: root.slash("/goal")
                    }
                    // ⚠ IT SAYS WHICH WAY IT GOES. One entry that starts a
                    // timer and stops it is fine; one that does not say which
                    // is a coin toss on a timer somebody is relying on.
                    SynMenuItem {
                        text: root.pomEnds > 0 ? "Stop the focus timer"
                                               : "Start a focus timer"
                        onTriggered: root.slash(root.pomEnds > 0 ? "/pom stop"
                                                                 : "/pom start")
                    }
                    SynMenuItem {
                        text: "Markets…"
                        onTriggered: root.prefill("/quant ")
                    }

                    SynMenuSeparator {}

                    SynMenu {
                        title: "Persona"
                        // ⚠ The names come from the ENGINE (root.personaList,
                        // an S record), not from a list written out here — a
                        // second copy in QML is the one that goes stale the day
                        // a persona is added, and it would go stale silently.
                        Repeater {
                            model: root.personaList
                            SynMenuItem {
                                id: prow
                                required property string modelData
                                text: prow.modelData
                                onTriggered: root.send("persona " + prow.modelData)
                            }
                        }
                    }
                    SynMenu {
                        title: "Backend"
                        // ⚠ From the ENGINE, like the personas above: the
                        // list here used to be four names written out, and it
                        // was the copy that missed every provider added since.
                        Repeater {
                            model: root.providerList
                            SynMenuItem {
                                id: brow
                                required property string modelData
                                text: (brow.modelData === root.backend ? "● " : "   ")
                                      + brow.modelData
                                onTriggered: root.send("provider " + brow.modelData)
                            }
                        }

                        SynMenuSeparator {}

                        // Prefilled: a model id is typed, and `/models` lists
                        // what the provider has.
                        SynMenuItem {
                            text: "Model…"
                            onTriggered: root.prefill("/model ")
                        }

                        // ⚠ PREFILLED, NOT A LIST. Every other entry in this
                        // menu is a closed set the engine can name; a hostname
                        // is typed, and a machine this box has never heard of
                        // is the ordinary case. Same shape as "Markets…".
                        SynMenuItem {
                            text: "Remote synapd…"
                            onTriggered: root.prefill("/host ")
                        }

                        SynMenuSeparator {}

                        // ⚠ THE FIGURE IS THE LABEL, and pressing it shows the
                        // breakdown by provider and model.
                        SynMenuItem {
                            text: "Spent " + (root.spendLine || "$0.00 today")
                            onTriggered: root.slash("/spend")
                        }
                        SynMenuItem {
                            text: "Spending limits…"
                            onTriggered: root.prefill("/spend limit ")
                        }
                        SynMenuItem {
                            text: "Usage calendar…"
                            onTriggered: root.openUsage()
                        }
                    }

                    // Tasks it carries out on a schedule, and every run of
                    // one. Adding a routine is a line typed — a name, a
                    // schedule and a task — so it is prefilled.
                    SynMenu {
                        title: "Routines"
                        SynMenuItem {
                            text: "Routines"
                            onTriggered: root.slash("/routine")
                        }
                        SynMenuItem {
                            text: "Recent runs"
                            onTriggered: root.slash("/jobs")
                        }
                        SynMenuItem {
                            text: "New routine…"
                            onTriggered: root.prefill("/routine add ")
                        }
                        // What one may do without asking: prefilled, a
                        // routine's name and a rule are typed.
                        SynMenuItem {
                            text: "Allow a routine…"
                            onTriggered: root.prefill("/routine allow ")
                        }
                        SynMenuSeparator {}
                        // ⚠ THE MARK IS THE STATE, read from logind by the
                        // engine (S linger) — never assumed from the last
                        // press, which may have been refused.
                        SynMenuItem {
                            text: (root.lingerOn ? "● " : "   ") + "Run while logged out"
                            onTriggered: root.slash("/routine linger "
                                                    + (root.lingerOn ? "off" : "on"))
                        }
                    }
                    // Tasks started by a web request — a script, another
                    // machine, a GitHub webhook. Adding one prints its token,
                    // so it is a line typed. vibe/hooks.py.
                    SynMenu {
                        title: "Webhooks"
                        SynMenuItem {
                            text: "Webhooks"
                            onTriggered: root.slash("/hook")
                        }
                        SynMenuItem {
                            text: "New webhook…"
                            onTriggered: root.prefill("/hook add ")
                        }
                    }
                    SynMenu {
                        title: "Crew"
                        SynMenuItem {
                            text: "Crew"
                            onTriggered: root.slash("/crew")
                        }
                        SynMenuItem {
                            text: "Presets"
                            onTriggered: root.slash("/crew presets")
                        }
                        SynMenuItem {
                            text: "New member…"
                            onTriggered: root.prefill("/crew add ")
                        }
                        SynMenuItem {
                            text: "Levels and XP"
                            onTriggered: root.slash("/xp")
                        }
                        SynMenuItem {
                            text: "Working now"
                            onTriggered: root.slash("/station")
                        }
                    }
                    // What ratings and corrections taught the crew, and the
                    // person's own rules (vibe/learn.py). The mark is the
                    // engine's S learning record, never the last press.
                    SynMenu {
                        title: "Learning"
                        SynMenuItem {
                            text: "What it has learned…"
                            onTriggered: root.openLessons()
                        }
                        SynMenuItem {
                            text: "Add a rule…"
                            onTriggered: root.prefill("/learn add ")
                        }
                        SynMenuSeparator {}
                        SynMenuItem {
                            text: (root.learningOn ? "● " : "   ") + "Learn from feedback"
                            onTriggered: root.send("learning " + (root.learningOn ? "off" : "on"))
                        }
                    }
                    // Workflows: a task carried through the crew, step by
                    // step. Running one is a line typed — a name and a task —
                    // so it is prefilled. vibe/flows.py.
                    SynMenu {
                        title: "Workflows"
                        SynMenuItem {
                            text: "Workflows"
                            onTriggered: root.slash("/flow")
                        }
                        SynMenuItem {
                            text: "Edit workflows…"
                            onTriggered: root.openEditor()
                        }
                        SynMenuItem {
                            text: "Presets"
                            onTriggered: root.slash("/flow presets")
                        }
                        SynMenuItem {
                            text: "New workflow…"
                            onTriggered: root.prefill("/flow add ")
                        }
                        SynMenuItem {
                            text: "Run a workflow…"
                            onTriggered: root.prefill("/flow run ")
                        }
                    }
                    // What the person adds to the assistant: MCP servers'
                    // tools, and skills it loads for a kind of task.
                    // vibe/mcp_host.py, vibe/skills.py.
                    SynMenu {
                        title: "MCP servers"
                        SynMenuItem {
                            text: "MCP servers"
                            onTriggered: root.slash("/mcp")
                        }
                        SynMenuItem {
                            text: "Add a server…"
                            onTriggered: root.prefill("/mcp add ")
                        }
                        SynMenuItem {
                            text: "Import a config…"
                            onTriggered: root.prefill("/mcp import ")
                        }
                        SynMenuItem {
                            text: "Sign in to a server…"
                            onTriggered: root.prefill("/mcp login ")
                        }
                    }
                    SynMenu {
                        title: "Skills"
                        SynMenuItem {
                            text: "Skills"
                            onTriggered: root.slash("/skill")
                        }
                        SynMenuItem {
                            text: "New skill…"
                            onTriggered: root.prefill("/skill new ")
                        }
                        SynMenuItem {
                            text: "Add a skill folder…"
                            onTriggered: root.prefill("/skill add ")
                        }
                    }
                    // The phone: tasks sent from Telegram, Discord or Slack,
                    // and the questions an unattended run asks there.
                    // vibe/channel.py.
                    SynMenu {
                        title: "Chat app"
                        SynMenuItem {
                            text: "Chat app"
                            onTriggered: root.slash("/channel")
                        }
                        SynMenuItem {
                            text: "Connect Telegram…"
                            onTriggered: root.prefill("/channel add telegram ")
                        }
                        SynMenuItem {
                            text: "Connect Discord…"
                            onTriggered: root.prefill("/channel add discord ")
                        }
                        SynMenuItem {
                            text: "Connect Slack…"
                            onTriggered: root.prefill("/channel add slack ")
                        }
                        SynMenuItem {
                            text: "Slack app manifest"
                            onTriggered: root.slash("/channel manifest slack")
                        }
                        SynMenuItem {
                            text: "Pairing code"
                            onTriggered: root.slash("/channel pair")
                        }
                        SynMenuItem {
                            text: "Send a test message"
                            onTriggered: root.slash("/channel test")
                        }
                    }

                    SynMenuSeparator {}

                    // E-STOP: every run stopped and none started until
                    // Resume. It says which way it goes, as the focus timer
                    // does — this is the one entry that must never be a
                    // coin toss.
                    SynMenuItem {
                        text: root.haltedOn ? "Resume after E-STOP" : "E-STOP — stop everything"
                        onTriggered: root.send(root.haltedOn ? "resume" : "estop")
                    }
                    // The active quest, as a line of the conversation (an
                    // empty one shows it already, with Play / Done / Next).
                    SynMenuItem {
                        text: "Quest — the next step toward a goal"
                        onTriggered: root.slash("/quest")
                    }

                    SynMenuSeparator {}

                    // ⚠ HIDDEN, NOT GREYED, where the box cannot do it. A
                    // microphone that cannot be pressed is a question the user
                    // has to go and answer somewhere else; no microphone is a
                    // window that never raised it.
                    SynMenuItem {
                        text: root.reading ? "Stop reading aloud" : "Read answers aloud"
                        visible: root.canSpeak !== "no"
                        height: visible ? implicitHeight : 0
                        onTriggered: { root.send("hush")
                                       root.send("speak " + (root.reading ? "off" : "on")) }
                    }
                    SynMenuItem {
                        text: "Listen"
                        visible: root.canHear !== "no"
                        height: visible ? implicitHeight : 0
                        onTriggered: if (!root.listening) root.send("listen")
                    }
                    // ⛔ THE LOUDEST CONTROL IN THE WINDOW. Armed, this leaves a
                    // microphone open until it is turned off — so it says which
                    // state it is in rather than merely offering the switch.
                    SynMenuItem {
                        text: root.waking ? "Stop answering to its name"
                                          : "Answer to its name"
                        visible: root.canHear !== "no"
                        height: visible ? implicitHeight : 0
                        onTriggered: root.send("wake " + (root.waking ? "off" : "on"))
                    }

                    SynMenuSeparator {}

                    SynMenuItem {
                        text: root.panelWanted ? "Hide the companion panel"
                                               : "Show the companion panel"
                        // ⚠ It says why it cannot, rather than vanishing: a
                        // control that is not there reads as one that does not
                        // exist, and the panel does — there is no room for it.
                        enabled: root.roomForPanel
                        onTriggered: root.panelWanted = !root.panelWanted
                    }
                    SynMenuItem {
                        text: root.fullscreen ? "Leave full size" : "Full size"
                        onTriggered: root.fullscreen = !root.fullscreen
                    }
                    SynMenuItem {
                        text: "New conversation"
                        onTriggered: root.send("reset")
                    }
                }
            }

            // ⚠ BOUND ON BOTH SIDES, and elided. Anchored to the left alone it
            // keeps its full width at every window size, so shrinking the
            // window slides the model name straight under the controls — two
            // strings drawn in the same pixels, both unreadable.
            Text {
                anchors { left: burger.right; leftMargin: 10
                          right: ctrls.left; rightMargin: 10
                          verticalCenter: parent.verticalCenter }
                // On a paid backend, today's spend rides after the name — the
                // one figure worth seeing without opening a menu.
                text: root.modelName + (root.cloud && root.spendToday
                                        ? "  · " + root.spendToday : "")
                elide: Text.ElideRight
                color: root.cText
                font.pixelSize: root.ui(13)
                font.family: "monospace"
            }

            // The right-hand controls, laid out rather than chained. A Row
            // drops the ones that are hidden and closes the gap itself, which
            // is the whole reason the name above can anchor to its left edge:
            // there is one edge to anchor to whatever this box can do.
            Row {
                id: ctrls
                anchors { right: parent.right; rightMargin: 12; verticalCenter: parent.verticalCenter }
                spacing: 10

                // ── The focus timer ────────────────────────────────────────
                //
                // ⛔ IT READS THE STATE FILE, NOT THE ENGINE. The timer outlives
                // this window on purpose (see vibe/pomodoro.py), and the bar
                // shows the same file — so the chat window is a THIRD reader of
                // one fact rather than a second source of it. The countdown is
                // arithmetic on the deadline: nothing is spawned per second and
                // nothing has to be rewritten to stay true.
                Text {
                    id: pomChip
                    visible: root.pomEnds > 0
                    anchors.verticalCenter: parent.verticalCenter
                    text: {
                        const left = Math.max(0, root.pomEnds - root.pomNow)
                        if (left <= 0) return "focus done"
                        const m = Math.floor(left / 60), sec = left % 60
                        return m + ":" + (sec < 10 ? "0" : "") + sec
                    }
                    color: (root.pomEnds - root.pomNow) <= 0 ? root.cWarn : root.cDim
                    font.family: "monospace"
                    font.pixelSize: root.ui(12)
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.slash("/pom stop")
                    }
                }

                // ── The voice, where there is room for it ──────────────────
                //
                // ⚠ IN THE MENU AS WELL, ALWAYS. These two are the only
                // controls that come and go with the window's width, and a
                // control that disappears when a window is made smaller has to
                // still be somewhere — otherwise turning a listening microphone
                // off means making the window bigger first.
                Text {
                    id: micBtn
                    visible: root.canHear !== "no" && (root.roomForVoice || root.listening)
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.listening ? "◉ listening" : "🎤"
                    color: root.listening ? root.cWarn : root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(13)
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: if (!root.listening) root.send("listen")
                    }
                }

                Text {
                    id: readBtn
                    visible: root.canSpeak !== "no" && (root.roomForVoice || root.reading)
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.reading ? "🔊" : "🔇"
                    color: root.reading ? root.cAccent : root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(13)
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        // Left click turns reading on and off; while it is talking,
                        // any click shuts it up first — the button you reach for
                        // when a long answer starts reading itself is this one.
                        onClicked: {
                            root.send("hush")
                            root.send("speak " + (root.reading ? "off" : "on"))
                        }
                    }
                }

                // ⛔ THE WAKE INDICATOR IS NOT A CONVENIENCE AND DOES NOT HIDE.
                // Armed, a microphone in this room is open; a window narrow
                // enough to drop the switch must not drop the disclosure with
                // it. Off, there is nothing to say and it takes no room.
                Text {
                    id: wakeBtn
                    visible: root.waking
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.roomForLabels ? "◉ answering to its name" : "◉"
                    color: root.cBad
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(12)
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.send("wake off")
                    }
                }

                Rectangle {       // the cloud/local tell, in a word and a colour
                    id: pill
                    anchors.verticalCenter: parent.verticalCenter
                    width: tag.implicitWidth + root.ui(14)
                    height: root.ui(20)
                    radius: height / 2
                    color: root.cloud ? Qt.rgba(root.cWarn.r, root.cWarn.g, root.cWarn.b, 0.22)
                                      : Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.18)
                    Text {
                        id: tag
                        anchors.centerIn: parent
                        text: root.cloud ? "cloud" : "local"
                        color: root.cloud ? root.cWarn : root.cAccent
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                    }
                }

                Text {
                    id: modeBtn
                    anchors.verticalCenter: parent.verticalCenter
                    // ⚠ CAPPED AND ELIDED. `auto · plan ▾` is half again the
                    // width of `ask ▾`, and a control that grows with what the
                    // router chose is a header that reflows mid-answer.
                    width: Math.min(implicitWidth, root.width * 0.28)
                    elide: Text.ElideRight
                    text: root.mode + (root.mode === "auto" && root.turnMode !== ""
                                       ? " · " + root.turnMode : "") + " ▾"
                    color: root.cAccent
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(12)
                    MouseArea {
                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        onClicked: modeMenu.open()
                    }
                    SynMenu {
                        id: modeMenu
                        Repeater {
                            model: [["auto",  "Auto — picks per message"],
                                    ["ask",   "Ask — answers, touches nothing"],
                                    ["agent", "Agent — answers and does it"],
                                    ["plan",  "Plan — looks, and writes the steps"]]
                            SynMenuItem {
                                id: mrow
                                required property var modelData
                                text: mrow.modelData[1]
                                onTriggered: root.send("mode " + mrow.modelData[0])
                            }
                        }
                    }
                }

                /*
                 * ⛔ FULL SIZE IS A BUTTON, AND IT LOOKS LIKE ONE.
                 *
                 * This was already here as a bare `⤢` in the dim colour every
                 * other label uses, eighth along a row that had run off the
                 * edge of the window — velle, 2026-08-30: "i figures we'd have
                 * a button for full size window". It existed and it was not
                 * findable, which for a control is the same thing. A border, a
                 * hover, its own word where there is room, and pinned last so
                 * it is in the same place at every size.
                 *
                 * ⛔ FULLSCREEN IS A WINDOW PROPERTY, NOT A COMPOSITOR REQUEST.
                 * FloatingWindow carries `fullscreen`, so this works on KDE and
                 * GNOME as well as here — asking synui to do it would give the
                 * window a control that silently does nothing on two of the
                 * three desktops SynapseOS ships onto.
                 */
                Rectangle {
                    id: fsBtn
                    anchors.verticalCenter: parent.verticalCenter
                    width: fsRow.implicitWidth + root.ui(14)
                    height: root.ui(22)
                    radius: root.ui(5)
                    color: fsArea.containsMouse
                           ? Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.18)
                           : "transparent"
                    border.width: 1
                    border.color: fsArea.containsMouse ? root.cAccent : root.cDim
                    Behavior on color { ColorAnimation { duration: 90 } }

                    Row {
                        id: fsRow
                        anchors.centerIn: parent
                        spacing: root.ui(5)
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.fullscreen ? "⤡" : "⤢"
                            color: fsArea.containsMouse ? root.cAccent : root.cText
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(13)
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            visible: root.roomForLabels
                            text: root.fullscreen ? "Exit full size" : "Full size"
                            color: fsArea.containsMouse ? root.cAccent : root.cText
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(12)
                        }
                    }
                    MouseArea {
                        id: fsArea
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.fullscreen = !root.fullscreen
                    }
                }
            }
        }

        // While everything is stopped it says so, over the conversation and
        // not on top of it, with the one button that ends it.
        Rectangle {
            id: haltBar
            visible: root.haltedOn
            anchors { top: head.bottom; left: parent.left; right: parent.right }
            height: visible ? Math.max(root.ui(36), haltText.implicitHeight + root.ui(12)) : 0
            color: Qt.rgba(root.cBad.r, root.cBad.g, root.cBad.b, 0.16)
            Rectangle {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
                height: 1
                color: root.cBad
            }
            Text {
                id: haltText
                anchors { left: parent.left; leftMargin: 12; right: haltResume.left; rightMargin: 10
                          verticalCenter: parent.verticalCenter }
                text: "⛔ E-STOP: everything is stopped"
                      + (root.haltedSince !== "" ? " (" + root.haltedSince + ")" : "")
                      + ". Nothing starts until you resume."
                wrapMode: Text.Wrap
                color: root.cText
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            Rectangle {
                id: haltResume
                anchors { right: parent.right; rightMargin: 10; verticalCenter: parent.verticalCenter }
                width: haltResumeText.implicitWidth + root.ui(20)
                height: root.ui(26)
                radius: root.ui(5)
                color: haltResumeArea.containsMouse ? Qt.lighter(root.cPanel, 1.3) : root.cPanel
                border.width: 1
                border.color: root.cBad
                Text {
                    id: haltResumeText
                    anchors.centerIn: parent
                    text: "Resume"
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(12)
                }
                MouseArea {
                    id: haltResumeArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: root.send("resume")
                }
            }
        }

        ListView {             // the conversation
            id: chat
            anchors { top: haltBar.bottom; left: parent.left; bottom: ask.top
                      right: root.panelOn ? panel.left : parent.right }
            anchors.margins: 10
            // Room for the rating strip, so it never sits over the answer it
            // is asking about — and for an ask, whose fill is a tint: text
            // under it shows through.
            anchors.bottomMargin: (rateStrip.visible ? rateStrip.height + 10 : 10)
                                  + (questStrip.visible ? questStrip.height : 0)
                                  + (confirm.visible ? confirm.height : 0)
            clip: true

            // ⛔ A STRIP ARRIVING MUST NOT TAKE THE END OUT OF SIGHT. Raising
            // the bottom edge leaves contentY where it was, so in a
            // conversation taller than the window the answer's last lines went
            // under the fold — and atTail(), asked after the edge had moved,
            // said no, so every record after it (the lesson, /xp) stayed down
            // there too. Whether the view WAS at its end is decided against
            // the height it had before, and the end is put back in sight.
            // Scrolled up, it stays where the reader left it.
            property real lastHeight: 0
            onHeightChanged: {
                const was = chat.lastHeight
                chat.lastHeight = chat.height
                if (was > 0 && (chat.contentHeight <= was ||
                                chat.contentY >= chat.contentHeight - was - root.followSlack))
                    Qt.callLater(chat.positionViewAtEnd)
            }
            spacing: 8
            model: log

            // ⛔ A WINDOW THAT SCROLLS SHOWS THAT IT SCROLLS. A wheel and a
            // drag are not a substitute: without a bar there is nothing saying
            // there is anything above the top of the view, no way to see how
            // far back it goes, and no way to get there in one gesture.
            // The rule is pinned by preflight's `scrollbar` gate.
            ScrollBar.vertical: SynScrollBar {}
            delegate: Item {
                id: turn
                required property string kind
                required property string text
                width: chat.width
                readonly property bool card: turn.kind === "learned" || turn.kind === "briefed"
                height: turn.kind === "flow" ? flowRow.height
                        : turn.kind === "picture" ? picRow.height
                        : turn.card ? learnRow.height : bubble.height

                // A chart drawn or an image shown, under the answer.
                Loader {
                    id: picRow
                    active: turn.kind === "picture"
                    width: turn.width
                    height: picRow.item ? picRow.item.implicitHeight : 0
                    sourceComponent: Component {
                        PictureCard {
                            width: picRow.width
                            d: { try { return JSON.parse(turn.text) } catch (e) { return ({}) } }
                        }
                    }
                }

                // A workflow run: its picture, kept up to date as it goes.
                Loader {
                    id: flowRow
                    active: turn.kind === "flow"
                    width: turn.width
                    height: flowRow.item ? flowRow.item.implicitHeight : 0
                    sourceComponent: Component {
                        FlowCard {
                            width: flowRow.width
                            runId: turn.text
                        }
                    }
                }

                // What feedback taught, or what this turn was told of it.
                Loader {
                    id: learnRow
                    active: turn.card
                    width: turn.width
                    height: learnRow.item ? learnRow.item.implicitHeight : 0
                    sourceComponent: turn.kind === "learned" ? learnCardC : briefCardC
                }
                Component {
                    id: learnCardC
                    LearnCard {
                        width: learnRow.width
                        d: { try { return JSON.parse(turn.text) } catch (e) { return ({}) } }
                    }
                }
                Component {
                    id: briefCardC
                    BriefCard {
                        width: learnRow.width
                        d: { try { return JSON.parse(turn.text) } catch (e) { return ({}) } }
                    }
                }

                Rectangle {
                    id: bubble
                    visible: turn.kind !== "flow" && turn.kind !== "picture" && !turn.card
                    width: turn.width
                    height: body.implicitHeight + 16
                    radius: 8
                    color: turn.kind === "me" ? root.cMine : "transparent"
                    border.width: turn.kind === "bad" ? 1 : 0
                    border.color: root.cBad

                    Text {
                        id: body
                        anchors { fill: parent; margins: 8 }
                        text: turn.text
                        wrapMode: Text.Wrap
                        textFormat: Text.PlainText
                        font.family: turn.kind === "tool" ? "monospace"
                                                          : (root.uiFont || "sans-serif")
                        font.pixelSize: root.ui(turn.kind === "tool" ? 12 : 13)
                        color: turn.kind === "bad"  ? root.cBad
                             : turn.kind === "tool" ? root.cDim
                             : turn.kind === "note" ? root.cAccent
                                                    : root.cText
                    }
                }
            }
        }


        /*
         * ── The companion panel ─────────────────────────────────────────────
         *
         * ⛔ THE FEATURES HAD TO BE ON SCREEN. velle, 2026-08-30: "i don't
         * really see the velle.ai features". Todos, habits, goals and the focus
         * timer all shipped and all of them were reachable only by typing a
         * slash command that nothing in the window mentioned. A capability
         * nobody can find has not been delivered.
         *
         * ⚠ IT DRAWS `P` RECORDS, IT DOES NOT READ THE DATABASE. sqlite is two
         * processes away from here on purpose — one writer, one idea of what
         * "done" means, and the streak arithmetic a tick sets off lives in
         * productivity.py where the CLI calls it too.
         *
         * ⚠ ONLY WHERE THERE IS ROOM. On the small box a 300px panel is the
         * window; the ☰ menu is the way in there, and it names every one of
         * these lists. `panelOn` is the width test and the setting together.
         */
        Rectangle {
            id: panel
            visible: root.panelOn
            anchors { top: haltBar.bottom; right: parent.right; bottom: ask.top }
            width: root.panelOn ? Math.min(root.ui(320), Math.round(root.width * 0.34)) : 0
            color: root.isLight ? Qt.darker(root.cBg, 1.04) : Qt.lighter(root.cBg, 1.5)

            Rectangle {         // the seam, so the panel is a place and not a margin
                anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
                width: 1
                color: root.cLine
            }

            Flickable {
                id: panelView
                anchors { fill: parent; leftMargin: 1 }
                clip: true
                contentWidth: width
                contentHeight: sections.implicitHeight
                boundsBehavior: Flickable.StopAtBounds

                // ⛔ A VIEW THAT SCROLLS SAYS SO — the rule this window was
                // pinned by once already. A day's tasks outgrow 300 pixels.
                ScrollBar.vertical: SynScrollBar {}

                Column {
                    id: sections
                    width: panelView.width - root.ui(11)
                    spacing: root.ui(6)
                    topPadding: root.ui(10)
                    bottomPadding: root.ui(14)
                    leftPadding: root.ui(12)

                    // ── Focus ──────────────────────────────────────────────
                    //
                    // ⚠ ONE FACT, THREE READERS. This is the bar's file and the
                    // CLI's, arithmetic on a deadline rather than a countdown
                    // anybody has to keep writing down.
                    Text {
                        text: "FOCUS"
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(10)
                        font.letterSpacing: 1
                    }
                    Row {
                        spacing: root.ui(8)
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: {
                                if (root.pomEnds <= 0) return "—"
                                const left = Math.max(0, root.pomEnds - root.pomNow)
                                if (left <= 0) return "done"
                                const m = Math.floor(left / 60), s = left % 60
                                return m + ":" + (s < 10 ? "0" : "") + s
                            }
                            color: root.pomEnds > 0 ? root.cAccent : root.cDim
                            font.family: "monospace"
                            font.pixelSize: root.ui(18)
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: root.pomEnds > 0 ? "stop" : "start 25 min"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -4
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.slash(root.pomEnds > 0 ? "/pom stop"
                                                                      : "/pom start")
                            }
                        }
                    }

                    Item { width: 1; height: root.ui(8) }

                    // ── Tasks ──────────────────────────────────────────────
                    Row {
                        width: sections.width - root.ui(12)
                        spacing: root.ui(6)
                        Text {
                            text: "TASKS"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                            font.letterSpacing: 1
                        }
                        Text {
                            // ⚠ The overdue count is the one worth a colour. A
                            // panel that shades every number teaches the eye to
                            // ignore all of them.
                            visible: (root.stats.overdue || 0) > 0
                            text: (root.stats.overdue || 0) + " overdue"
                            color: root.cBad
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                        }
                        Text {
                            text: "＋"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -4
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.prefill("/todo add ")
                            }
                        }
                    }

                    Text {
                        visible: todos.count === 0
                        width: sections.width - root.ui(12)
                        text: "Nothing on the list. ＋, or type /todo add …"
                        wrapMode: Text.Wrap
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                    }

                    Repeater {
                        model: todos
                        Row {
                            id: trow
                            required property int id
                            required property string text
                            required property string status
                            required property int prio
                            required property string due
                            readonly property bool done: trow.status === "done"

                            width: sections.width - root.ui(12)
                            spacing: root.ui(6)

                            // ⛔ A TICK IS A TOGGLE, both ways — the engine
                            // reopens a task it finds already done. A checkbox
                            // that only goes one way turns a misclick into
                            // something to be undone from a terminal.
                            Text {
                                anchors.top: parent.top
                                text: trow.done ? "☑" : "☐"
                                color: trow.done ? root.cDim : root.cAccent
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(13)
                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -4
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.send("check todo " + trow.id)
                                }
                            }
                            Text {
                                width: trow.width - root.ui(25)
                                text: trow.text
                                      + (trow.due !== "" ? "  " + trow.due : "")
                                wrapMode: Text.Wrap
                                // ⚠ Struck through rather than removed. A list
                                // that deletes the row you just ticked gives no
                                // sign anything happened where you clicked.
                                font.strikeout: trow.done
                                color: trow.done ? root.cDim
                                     : trow.prio <= 1 ? root.cWarn : root.cText
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                            }
                        }
                    }

                    Item { width: 1; height: root.ui(8) }

                    // ── Habits ─────────────────────────────────────────────
                    Row {
                        width: sections.width - root.ui(12)
                        spacing: root.ui(6)
                        Text {
                            text: "HABITS"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                            font.letterSpacing: 1
                        }
                        Text {
                            text: "＋"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -4
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.prefill("/habit add ")
                            }
                        }
                    }

                    Text {
                        visible: habits.count === 0
                        width: sections.width - root.ui(12)
                        text: "No habits yet. ＋, or type /habit add …"
                        wrapMode: Text.Wrap
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                    }

                    Repeater {
                        model: habits
                        Row {
                            id: hrow
                            required property int id
                            required property string name
                            required property bool today
                            required property int streak
                            required property string week

                            width: sections.width - root.ui(12)
                            spacing: root.ui(6)

                            Text {
                                text: hrow.today ? "☑" : "☐"
                                color: hrow.today ? root.cAccent : root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(13)
                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -4
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.send("check habit " + hrow.id)
                                }
                            }
                            Text {
                                width: hrow.width - root.ui(96)
                                text: hrow.name
                                elide: Text.ElideRight
                                color: root.cText
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                            }
                            // ⚠ MONOSPACE, because it is a grid and not a word:
                            // seven cells that have to line up under each other
                            // down the column.
                            Text {
                                text: hrow.week
                                color: root.cAccent
                                font.family: "monospace"
                                font.pixelSize: root.ui(11)
                            }
                            Text {
                                text: hrow.streak > 0 ? hrow.streak + "d" : ""
                                color: root.cDim
                                font.family: "monospace"
                                font.pixelSize: root.ui(11)
                            }
                        }
                    }

                    Item { width: 1; height: root.ui(8) }

                    // ── Goals ──────────────────────────────────────────────
                    Row {
                        width: sections.width - root.ui(12)
                        spacing: root.ui(6)
                        Text {
                            text: "GOALS"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                            font.letterSpacing: 1
                        }
                        Text {
                            text: "＋"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -4
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.prefill("/goal add ")
                            }
                        }
                    }

                    Text {
                        visible: goals.count === 0
                        width: sections.width - root.ui(12)
                        text: "No goals yet. ＋, or type /goal add …"
                        wrapMode: Text.Wrap
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                    }

                    Repeater {
                        model: goals
                        Column {
                            id: grow
                            required property int id
                            required property string title
                            required property int progress

                            width: sections.width - root.ui(12)
                            spacing: root.ui(3)
                            topPadding: root.ui(3)

                            Row {
                                width: grow.width
                                spacing: root.ui(6)
                                Text {
                                    width: grow.width - root.ui(38)
                                    text: grow.title
                                    elide: Text.ElideRight
                                    color: root.cText
                                    font.family: root.uiFont || "sans-serif"
                                    font.pixelSize: root.ui(12)
                                }
                                Text {
                                    text: grow.progress + "%"
                                    color: root.cDim
                                    font.family: "monospace"
                                    font.pixelSize: root.ui(11)
                                }
                            }
                            Rectangle {
                                width: grow.width
                                height: root.ui(4)
                                radius: height / 2
                                color: root.cLine
                                Rectangle {
                                    width: parent.width * Math.max(0, Math.min(100, grow.progress)) / 100
                                    height: parent.height
                                    radius: parent.radius
                                    color: root.cAccent
                                }
                            }
                        }
                    }
                }
            }
        }

        // ── The confirmation strip ──────────────────────────────────────────
        //
        // ⚠ IT IS A STRIP AND NOT A DIALOG. A modal over a chat window steals
        // the keyboard from the thing the user was in the middle of typing, and
        // the answer here is one key either way.
        //
        // What it wants comes first, in a sentence; the tool and its own
        // arguments under it; then how long is left before the answer is no,
        // with a bar that drains to it — amber, then red in the last half
        // minute. Running out is said in the chat (the engine's `C id ""
        // timeout`), so a declined step is never silent.
        Rectangle {
            id: confirm
            visible: root.pendingId !== ""
            anchors { left: parent.left; right: parent.right; bottom: ask.top }
            height: visible ? Math.max(56, cfCol.implicitHeight + root.ui(14)) : 0
            color: Qt.rgba(root.cWarn.r, root.cWarn.g, root.cWarn.b, 0.14)
            readonly property bool late: root.pendingSecs > 0 && root.pendingLeft <= 30

            Timer {
                running: root.pendingId !== "" && root.pendingSecs > 0
                interval: 250
                repeat: true
                onTriggered: root.pendingNow = Date.now()
            }

            Column {
                id: cfCol
                anchors { left: parent.left; leftMargin: 12; right: yes.left; rightMargin: 8
                          verticalCenter: parent.verticalCenter }
                spacing: root.ui(2)
                Text {
                    id: cfWants
                    width: parent.width
                    visible: root.pendingWants !== ""
                    text: root.pendingWants
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(13)
                }
                Text {
                    id: cfTool
                    width: parent.width
                    text: root.pendingTool + "  " + root.pendingArgs
                    elide: Text.ElideRight
                    color: root.pendingWants !== "" ? root.cDim : root.cText
                    font.family: "monospace"
                    font.pixelSize: root.ui(root.pendingWants !== "" ? 11 : 12)
                }
                Text {
                    id: cfLeft
                    width: parent.width
                    visible: root.pendingSecs > 0
                    text: "Declined in " + root.mmss(root.pendingLeft) + " unless you allow it"
                    color: confirm.late ? root.cBad : root.cWarn
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(11)
                }
            }
            Rectangle {
                id: cfBar
                visible: root.pendingSecs > 0
                anchors { left: parent.left; bottom: parent.bottom }
                height: Math.max(2, Math.round(3 * root.textScale / 100))
                width: parent.width * (root.pendingSecs > 0 ? root.pendingLeft / root.pendingSecs : 0)
                color: confirm.late ? root.cBad : root.cWarn
            }
            Text {
                id: yes
                anchors { right: no.left; rightMargin: 14; verticalCenter: parent.verticalCenter }
                text: "Allow"
                color: root.cAccent
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(13)
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: { root.send("confirm " + root.pendingId + " yes"); root.pendingId = "" }
                }
            }
            Text {
                id: no
                anchors { right: parent.right; rightMargin: 14; verticalCenter: parent.verticalCenter }
                text: "Refuse"
                color: root.cBad
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(13)
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: { root.send("confirm " + root.pendingId + " no"); root.pendingId = "" }
                }
            }
        }

        // ── The active quest (vibe/quests.py) ───────────────────────────────
        //
        // What an empty conversation opens on: the next step toward one of
        // the person's goals, with Play (its task becomes the first line),
        // Done and Next. It goes with the first line said; a new conversation
        // brings it back.
        Rectangle {
            id: questCard
            visible: log.count === 0 && root.pendingId === ""
                     && (root.quest !== null || root.questDoneLine !== "")
            anchors { top: chat.top; horizontalCenter: chat.horizontalCenter
                      topMargin: chat.height < root.ui(320) ? root.ui(4) : root.ui(18) }
            width: Math.min(chat.width - root.ui(20), root.ui(540))
            // ⚠ NEVER TALLER THAN THE CONVERSATION. In a short window the words
            // scroll and Play / Done / Next stay in sight under them.
            height: Math.min(questCol.implicitHeight + questFoot.implicitHeight + root.ui(36),
                             chat.height - anchors.topMargin - root.ui(4))
            radius: root.ui(8)
            color: root.cPanel
            border.width: 1
            border.color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.45)

            Flickable {
                id: questFlick
                anchors { left: parent.left; right: parent.right; top: parent.top
                          bottom: questFoot.top; margins: root.ui(14); bottomMargin: root.ui(8) }
                contentHeight: questCol.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height
                ScrollBar.vertical: SynScrollBar {}

                Column {
                    id: questCol
                    width: questFlick.width - (questFlick.contentHeight > questFlick.height ? root.ui(12) : 0)
                    spacing: root.ui(6)

                    Text {
                        id: questDoneText
                        // A pressed Done, said where it was pressed.
                        visible: root.questDoneLine !== ""
                        width: parent.width
                        text: "✓ " + root.questDoneLine
                        wrapMode: Text.Wrap
                        color: root.cGood
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                    Text {
                        visible: root.quest !== null
                        width: parent.width
                        text: root.quest === null ? "" :
                              "QUEST" + (root.quest.suggested ? "  ·  ✦ suggested" : "")
                              + "  ·  toward " + root.quest.goal
                        elide: Text.ElideRight
                        color: root.cAccent
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(11)
                        font.letterSpacing: 0.6
                    }
                    Text {
                        id: questTitle
                        visible: root.quest !== null
                        width: parent.width
                        text: root.quest === null ? "" : root.quest.title
                        wrapMode: Text.Wrap
                        color: root.cText
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(17)
                        font.weight: Font.DemiBold
                    }
                    Text {
                        visible: root.quest !== null && root.quest.task !== ""
                        width: parent.width
                        text: root.quest === null ? "" : "Play hands over: " + root.quest.task
                        wrapMode: Text.Wrap
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                    Text {
                        id: questWhen
                        visible: root.quest !== null && root.quest.done_when !== ""
                        width: parent.width
                        text: root.quest === null ? "" :
                              (root.quest.looks_done ? "✓ Looks done: " + root.quest.done_when + " is there"
                                                     : "Done when " + root.quest.done_when + " exists")
                        wrapMode: Text.WrapAnywhere
                        color: root.quest !== null && root.quest.looks_done ? root.cGood : root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                }
            }

            Column {
                id: questFoot
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom
                          margins: root.ui(14) }
                spacing: root.ui(6)
                Row {
                    visible: root.quest !== null
                    spacing: root.ui(8)
                    FeButton {
                        id: questPlay
                        text: "▶ Play"
                        enabled: !root.haltedOn
                        onClicked: { root.questDoneLine = ""; root.send("quest play " + root.quest.id) }
                    }
                    FeButton {
                        id: questDoneBtn
                        text: "✓ Done"
                        onClicked: root.send("quest done " + root.quest.id)
                    }
                    FeButton {
                        id: questNextBtn
                        text: "Next"
                        enabled: root.quest !== null && root.quest.open > 1
                        onClicked: { root.questDoneLine = ""; root.send("quest next") }
                    }
                }
                Text {
                    id: questScore
                    width: parent.width
                    text: root.quest === null
                          ? "No open quest left. /quest add <step> adds one; /quest suggest asks for three."
                          : (root.quest.done + (root.quest.done === 1 ? " quest" : " quests") + " done"
                             + (root.quest.streak > 0 ? "  ·  " + root.quest.streak + "-day streak" : "")
                             + "  ·  " + root.quest.open + " open")
                    wrapMode: Text.Wrap
                    color: root.cDim
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(11)
                }
            }
        }

        // ── Did that finish it? ─────────────────────────────────────────────
        //
        // After a played quest. The run never finishes a quest by itself:
        // Done here does, Not yet leaves it open. It sits above the rating
        // strip — the run can be rated either way.
        Rectangle {
            id: questStrip
            visible: root.questAsk !== null && root.pendingId === "" && !hints.visible
            anchors { left: parent.left; bottom: rateStrip.top
                      right: root.panelOn ? panel.left : parent.right }
            height: visible ? Math.max(root.ui(36), questAskText.implicitHeight + root.ui(12)) : 0
            color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.12)
            Rectangle {
                anchors { left: parent.left; right: parent.right; top: parent.top }
                height: 1
                color: Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.5)
            }
            Text {
                id: questAskText
                anchors { left: parent.left; leftMargin: 12; right: questYes.left; rightMargin: 10
                          verticalCenter: parent.verticalCenter }
                text: root.questAsk === null ? "" : root.questAsk.ask
                wrapMode: Text.WrapAtWordBoundaryOrAnywhere
                maximumLineCount: 3
                elide: Text.ElideRight
                color: root.cText
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            FeButton {
                id: questYes
                anchors { right: questNo.left; rightMargin: 8; verticalCenter: parent.verticalCenter }
                text: "✓ Done"
                onClicked: root.send("quest done " + root.questAsk.id)
            }
            FeButton {
                id: questNo
                anchors { right: parent.right; rightMargin: 10; verticalCenter: parent.verticalCenter }
                text: "Not yet"
                onClicked: { root.questAsk = null; root.send("quest later") }
            }
        }

        // ── The rating strip ────────────────────────────────────────────────
        //
        // After a turn that ran a tool or handed work to the crew: nailed it
        // gives XP to every agent that worked on it, missed gives none and
        // takes none (vibe/xp.py). It goes when the next line is sent.
        Rectangle {
            id: rateStrip
            visible: root.pendingId === "" && !hints.visible
                     && (root.rateJob !== "" || root.rateNote !== "")
            anchors { left: parent.left; bottom: ask.top
                      right: root.panelOn ? panel.left : parent.right }
            height: visible ? root.ui(34) : 0
            color: root.cPanel

            Text {
                anchors { left: parent.left; leftMargin: 12; right: rateUp.left; rightMargin: 8
                          verticalCenter: parent.verticalCenter }
                text: root.rateNote !== "" ? root.rateNote
                      : "How did " + root.rateWho.split(" ").join(", ") + " do?"
                elide: Text.ElideRight
                color: root.rateNote !== "" ? root.cText : root.cDim
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            Text {
                id: rateUp
                visible: root.rateJob !== ""
                anchors { right: rateDown.left; rightMargin: 14; verticalCenter: parent.verticalCenter }
                text: "▲ Nailed it"
                color: root.cAccent
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(13)
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: { root.send("rate " + root.rateJob + " up"); root.rateJob = "" }
                }
            }
            Text {
                id: rateDown
                visible: root.rateJob !== ""
                anchors { right: parent.right; rightMargin: 14; verticalCenter: parent.verticalCenter }
                text: "▼ Missed"
                color: root.cDim
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(13)
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: { root.send("rate " + root.rateJob + " down"); root.rateJob = "" }
                }
            }
        }

        /*
         * ── What a slash can do ─────────────────────────────────────────────
         *
         * ⛔ THE SECOND HALF OF "I DON'T REALLY SEE THE velle.ai FEATURES".
         * The ☰ menu is where they are found; this is where they are LEARNT.
         * `/todo add buy milk` is only obvious to somebody who already knows
         * the list exists, and a chat box gives no hint that a leading slash
         * means anything at all — so the moment one is typed, the window says
         * what it has.
         *
         * ⚠ IT IS A HINT, NOT A COMPLETER. It takes no focus and swallows no
         * keys: `/todo add buy milk` typed straight through must reach the
         * engine exactly as it did before this existed. Clicking a row fills
         * the verb in; Enter still sends whatever is in the box.
         */
        Rectangle {
            id: hints
            // Only while the verb is still being typed — once there is a space
            // the user is writing arguments and a list of verbs is in the way.
            visible: root.pendingId === "" && /^\/[a-z]*$/.test(input.text)
            anchors { left: parent.left; right: parent.right; bottom: ask.top }
            anchors.margins: 0
            height: visible ? hintCol.implicitHeight + root.ui(10) : 0
            color: root.cPanel

            Column {
                id: hintCol
                anchors { left: parent.left; right: parent.right
                          top: parent.top; topMargin: root.ui(5)
                          leftMargin: root.ui(12); rightMargin: root.ui(12) }

                Repeater {
                    model: [["/todo",    "tasks — list, add, done"],
                            ["/habit",   "habits, and the streak on each"],
                            ["/goal",    "goals and their milestones"],
                            ["/pom",     "the focus timer"],
                            ["/quant",   "a ticker's price and indicators"],
                            ["/persona", "the voice it answers in"],
                            ["/host",    "which synapd answers — a host, or local"],
                            ["/model",   "which model the backend is asked for"],
                            ["/models",  "the models the backend offers"],
                            ["/spend",   "what paid backends cost today, and the limits"],
                            ["/routine", "tasks it carries out on a schedule — add, run, on, off, allow, linger, rm"],
                            ["/hook", "tasks started by a web request — add, show, token, test, on, off, rm"],
                            ["/jobs",    "the last runs, and what each one did"],
                            ["/crew",    "members the assistant can hand work to — add, set, show, rm"],
                            ["/flow",    "workflows: a task carried through the crew — add, run, show, preview, rm"],
                            ["/rate",    "up or down: nailed it or missed, for the last job that did work"],
                            ["/xp",      "every agent's level and XP, and yours"],
                            ["/learn",   "what ratings and corrections taught it; add a rule of your own"],
                            ["/station", "who on the crew is working now, and on what"],
                            ["/usage",   "what was used, day by day, the last 20 weeks"],
                            ["/attach",  "a picture to send with your next message — or drop one on the window"],
                            ["/estop",   "E-STOP: stop every run, and start none until /resume"],
                            ["/quest",   "your active quest: play, done, next, add, suggest"],
                            ["/mcp",     "MCP servers whose tools it may use — add, import, login, tools, allow, rm"],
                            ["/skill",   "skills it loads for a kind of task — new, add, show, on, off, rm"],
                            ["/channel", "the chat app — add telegram|discord|slack, pair, set, test"]]

                    Rectangle {
                        id: hrowItem
                        required property var modelData
                        // ⚠ Filtered on what has been typed so far, so `/h`
                        // narrows to the one line that matters instead of
                        // making the reader find it again.
                        readonly property bool hit:
                            hrowItem.modelData[0].indexOf(input.text) === 0
                        visible: hrowItem.hit
                        width: hintCol.width
                        height: visible ? root.ui(20) : 0
                        color: hintArea.containsMouse ? root.cMine : "transparent"

                        Row {
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: root.ui(8)
                            Text {
                                text: hrowItem.modelData[0]
                                color: root.cAccent
                                font.family: "monospace"
                                font.pixelSize: root.ui(12)
                            }
                            Text {
                                text: hrowItem.modelData[1]
                                color: root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(11)
                            }
                        }
                        MouseArea {
                            id: hintArea
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.prefill(hrowItem.modelData[0] + " ")
                        }
                    }
                }
            }
        }

        // A picture dropped anywhere on the conversation goes with the next
        // line; while one is held over it, the window says so.
        DropArea {
            id: dropper
            anchors { top: head.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
            z: 30
            onEntered: (drag) => { drag.accepted = drag.hasUrls; root.dropping = drag.hasUrls }
            onExited: root.dropping = false
            onDropped: (drop) => {
                root.dropping = false
                for (let i = 0; i < drop.urls.length; i++) {
                    const u = String(drop.urls[i])
                    if (u.indexOf("file://") === 0)
                        root.send("attach " + encodeURIComponent(decodeURIComponent(u.slice(7))))
                }
                drop.accept()
            }
            Rectangle {
                anchors { fill: parent; margins: 8 }
                visible: root.dropping
                radius: 10
                color: Qt.rgba(root.cBg.r, root.cBg.g, root.cBg.b, 0.88)
                border.width: 2
                border.color: root.cAccent
                Text {
                    anchors.centerIn: parent
                    width: parent.width - root.ui(30)
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    text: "Drop a picture to send it with your next message"
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(15)
                }
            }
        }

        Rectangle {            // the input
            id: ask
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            // ⚠ EVERY INSET IS PART OF THE HEIGHT. The frame insets 7 and the
            // scroller 8 more, top and bottom — 30 in all — so a strip built to
            // the text's height plus anything less than that clips the line
            // being typed, top and bottom, from the very first character.
            readonly property int chrome: 7 * 2 + 8 * 2
            // The chips' own height and the gap over them, when there are any.
            height: Math.min(160, input.implicitHeight + ask.chrome)
                    + (attachRow.visible ? attachRow.height + 7 : 0)
            color: root.cPanel

            // The pictures that go with the next line: dropped on the window
            // or `/attach PATH`. ✕ takes one off.
            Flow {
                id: attachRow
                visible: root.attached.length > 0
                anchors { left: parent.left; right: parent.right; top: parent.top
                          leftMargin: 9; rightMargin: 9; topMargin: visible ? 7 : 0 }
                height: visible ? implicitHeight : 0
                spacing: root.ui(6)
                Repeater {
                    model: root.attached
                    delegate: Rectangle {
                        id: chip
                        required property var modelData
                        width: chipRow.implicitWidth + root.ui(12)
                        height: root.ui(30)
                        radius: root.ui(5)
                        color: root.cMine
                        border.width: 1
                        border.color: root.cLine
                        Row {
                            id: chipRow
                            anchors { left: parent.left; leftMargin: root.ui(4); verticalCenter: parent.verticalCenter }
                            spacing: root.ui(6)
                            Image {
                                width: root.ui(22)
                                height: root.ui(22)
                                anchors.verticalCenter: parent.verticalCenter
                                source: "file://" + String(chip.modelData.path).split("/").map(encodeURIComponent).join("/")
                                sourceSize.width: root.ui(44)
                                sourceSize.height: root.ui(44)
                                fillMode: Image.PreserveAspectCrop
                                asynchronous: true
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                width: Math.min(implicitWidth, root.ui(180))
                                text: chip.modelData.name
                                elide: Text.ElideMiddle
                                color: root.cText
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                            }
                            Text {
                                anchors.verticalCenter: parent.verticalCenter
                                text: "✕"
                                color: chipX.containsMouse ? root.cBad : root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                                MouseArea {
                                    id: chipX
                                    anchors { fill: parent; margins: -6 }
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.send("detach " + encodeURIComponent(chip.modelData.path))
                                }
                            }
                        }
                    }
                }
            }

            Rectangle {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom
                          top: attachRow.bottom; margins: 7 }
                radius: 6
                color: root.cBg
                border.width: 1
                border.color: input.activeFocus ? root.cAccent : root.cLine

                // Past the cap the strip stops growing, so what is being typed
                // has to be able to move: without this the caret walks off the
                // bottom edge and the user is typing where they cannot see.
                //
                // ⚠ `TextArea.flickable`, NOT a TextArea parented to one. The
                // attached form is what sizes the editor to the viewport and
                // keeps the cursor in view as it is typed; a plain child scrolls
                // nowhere and takes its width from its own content, which loses
                // the wrap.
                Flickable {
                    id: scroller
                    anchors { fill: parent; margins: 8 }
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    // The input wraps and grows past its box on a long question,
                    // so it scrolls too — and says so, same as the conversation.
                    ScrollBar.vertical: SynScrollBar {}

                    TextArea.flickable: TextArea {
                        id: input
                        padding: 0
                        wrapMode: TextEdit.Wrap
                        color: root.cText
                        placeholderText: root.busy ? "thinking…"
                                         : root.rateAsk ? "What should it have done? It will remember."
                                         : root.attached.length ? "Say what to do with it, or just send it"
                                         : "Ask, or say what you want done"
                        placeholderTextColor: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(13)
                        background: null
                        focus: true

                        // Enter sends, Shift+Enter is a newline. The other way round
                        // is how a chat box comes to eat half-written questions.
                        //
                        // ⚠ THE NAMED HANDLERS, NOT `Keys.onPressed`. A TextArea is
                        // a TextEdit and takes Return for itself; a generic
                        // onPressed attached to one never sees it, which reads as
                        // an Enter key that does nothing while every other key
                        // types fine.
                        Keys.onReturnPressed: (e) => input.submit(e)
                        Keys.onEnterPressed: (e) => input.submit(e)

                        function submit(e) {
                            if (e.modifiers & Qt.ShiftModifier) { e.accepted = false; return }
                            e.accepted = true
                            const t = input.text.trim()
                            // A picture may go on its own, with no words.
                            if ((t === "" && root.attached.length === 0) || root.busy) return
                            root.send("ask " + encodeURIComponent(t))
                            input.text = ""
                        }
                    }
                }
            }
        }

        /*
         * ── What it has learned ─────────────────────────────────────────────
         *
         * Every lesson the person's ratings and corrections made, and their
         * own rules, newest first — each with what it is about, who learned
         * it, how often a turn has used it, and Forget. The engine sends the
         * list (L list records); this draws it and holds nothing of its own.
         */
        Rectangle {
            id: lessonsView
            visible: root.lessonsOn
            z: 20
            anchors { top: head.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
            color: root.cBg

            // ⚠ A Flow, NOT A Row, as in the workflow editor: on the small
            // box a Row runs off the right edge and takes Close with it.
            Flow {
                id: lvTop
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.ui(10) }
                spacing: root.ui(6)
                Text {
                    height: root.ui(26)
                    verticalAlignment: Text.AlignVCenter
                    text: "What it has learned"
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(14)
                    font.bold: true
                }
                Item { width: root.ui(8); height: 1 }
                FeButton {
                    text: root.learningOn ? "● Learning on" : "○ Learning off"
                    onClicked: root.send("learning " + (root.learningOn ? "off" : "on"))
                }
                FeButton {
                    id: lvClose
                    text: "Close"
                    onClicked: root.lessonsOn = false
                }
            }
            Text {
                id: lvSub
                anchors { left: parent.left; right: parent.right; top: lvTop.bottom
                          leftMargin: root.ui(12); rightMargin: root.ui(12); topMargin: root.ui(6) }
                wrapMode: Text.Wrap
                text: root.learningOn
                      ? "Rate a piece of work ▲ or ▼, or say what was wrong in the next line, "
                        + "and it is kept here. Every turn after is told the newest of these."
                      : "Learning is off: nothing new is kept, and nothing here is used. "
                        + "The lessons stay until it is on again."
                color: root.learningOn ? root.cDim : root.cWarn
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            ListView {
                id: lvList
                anchors { left: parent.left; right: parent.right; top: lvSub.bottom; bottom: lvAdd.top
                          leftMargin: root.ui(10); rightMargin: root.ui(4)
                          topMargin: root.ui(10); bottomMargin: root.ui(8) }
                clip: true
                spacing: root.ui(6)
                model: root.lessonList
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: SynScrollBar {}
                delegate: Rectangle {
                    id: lr
                    required property var modelData
                    readonly property color tone: root.toneColor(lr.modelData.tone)
                    width: lvList.width - root.ui(14)
                    height: lrCol.implicitHeight + root.ui(14)
                    radius: 6
                    color: Qt.rgba(lr.tone.r, lr.tone.g, lr.tone.b, 0.06)
                    border.width: 1
                    border.color: Qt.rgba(lr.tone.r, lr.tone.g, lr.tone.b, 0.3)
                    Rectangle {
                        anchors { left: parent.left; top: parent.top; bottom: parent.bottom; margins: 1 }
                        width: root.ui(3)
                        radius: 2
                        color: lr.tone
                    }
                    Column {
                        id: lrCol
                        anchors { left: parent.left; right: lrForget.left; top: parent.top
                                  leftMargin: root.ui(12); rightMargin: root.ui(8); topMargin: root.ui(7) }
                        spacing: root.ui(2)
                        Text {
                            width: lrCol.width
                            text: lr.modelData.text || ""
                            wrapMode: Text.Wrap
                            textFormat: Text.PlainText
                            color: root.cText
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(13)
                        }
                        Text {
                            width: lrCol.width
                            visible: !!lr.modelData.task
                                     && (lr.modelData.text || "").indexOf(lr.modelData.task) < 0
                            text: "on “" + (lr.modelData.task || "") + "”"
                            elide: Text.ElideRight
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                        }
                        Text {
                            width: lrCol.width
                            wrapMode: Text.Wrap
                            text: {
                                var v = lr.modelData.verdict
                                var kind = v === "up" ? "nailed it" : v === "down" ? "missed"
                                         : v === "correction" ? "a correction" : "your rule"
                                var who = (lr.modelData.agents || []).join(", ")
                                return kind + (who ? " · " + who : "") + " · " + (lr.modelData.at || "")
                                       + (lr.modelData.used ? " · used " + lr.modelData.used + "×"
                                                            : " · not used yet")
                            }
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(11)
                        }
                    }
                    FeButton {
                        id: lrForget
                        anchors { right: parent.right; rightMargin: root.ui(8); top: parent.top
                                  topMargin: root.ui(7) }
                        text: "Forget"
                        onClicked: root.send("forget " + lr.modelData.id)
                    }
                }
            }
            Text {
                anchors.centerIn: lvList
                width: lvList.width - root.ui(40)
                visible: root.lessonList.length === 0
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                text: "Nothing learned yet.\nRate a piece of work, correct it in the next line "
                      + "(\u201cyou forgot the footer\u201d), or add a rule of your own below."
                color: root.cDim
                font.family: root.uiFont || "sans-serif"
                font.pixelSize: root.ui(12)
            }
            Item {
                id: lvAdd
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom
                          margins: root.ui(10) }
                height: lvRule.implicitHeight
                FeField {
                    id: lvRule
                    anchors { left: parent.left; right: lvAddBtn.left; rightMargin: root.ui(6) }
                    placeholderText: "A rule of your own: always answer in metric"
                    onAccepted: lvAddBtn.clicked()
                    Keys.onEscapePressed: root.lessonsOn = false
                }
                FeButton {
                    id: lvAddBtn
                    anchors { right: parent.right; verticalCenter: lvRule.verticalCenter }
                    text: "Add"
                    enabled: lvRule.text.trim() !== ""
                    onClicked: {
                        if (lvRule.text.trim() === "") return
                        root.send("learn " + encodeURIComponent(lvRule.text.trim()))
                        lvRule.text = ""
                    }
                }
            }
        }

        /*
         * ── Usage ───────────────────────────────────────────────────────────
         *
         * The last twenty weeks, a square a day and a column a week: the jobs
         * run, what the paid backends cost, or their tokens, darker for more
         * (vibe/usage.py sends it all added up, as a D record). Pointing at a
         * day says what it was. Today is ringed; on Spend, a day over the
         * daily limit is ringed in amber. The spending limits sit under it.
         */
        Rectangle {
            id: usageView
            visible: root.usageOn
            z: 20
            anchors { top: head.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
            color: root.cBg
            readonly property var cal: root.usageCal
            readonly property int ncol: cal ? Math.ceil(cal.days.length / 7) : 20
            readonly property var sel: cal && root.usageSel >= 0 && root.usageSel < cal.days.length
                                       ? cal.days[root.usageSel] : null
            readonly property var lim: cal ? cal.limits : null
            function money(v) { return "$" + Number(v || 0).toFixed(2) }

            Flow {
                id: uvTop
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.ui(10) }
                spacing: root.ui(6)
                Text {
                    height: root.ui(26)
                    verticalAlignment: Text.AlignVCenter
                    text: "Usage"
                    color: root.cText
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(14)
                    font.bold: true
                }
                Item { width: root.ui(8); height: 1 }
                Repeater {
                    model: [["jobs", "Jobs"], ["spend", "Spend"], ["tokens", "Tokens"]]
                    FeButton {
                        required property var modelData
                        text: (root.usageMetric === modelData[0] ? "● " : "") + modelData[1]
                        border.color: root.usageMetric === modelData[0] ? root.cAccent
                                      : Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.5)
                        onClicked: root.usageMetric = modelData[0]
                    }
                }
                FeButton {
                    id: uvClose
                    text: "Close"
                    onClicked: root.usageOn = false
                }
            }

            Flickable {
                id: uvFlick
                anchors { left: parent.left; right: parent.right; top: uvTop.bottom; bottom: parent.bottom
                          leftMargin: root.ui(12); rightMargin: root.ui(4)
                          topMargin: root.ui(8); bottomMargin: root.ui(8) }
                clip: true
                contentHeight: uvCol.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: SynScrollBar {}

                Column {
                    id: uvCol
                    width: uvFlick.width - root.ui(14)
                    spacing: root.ui(10)

                    Text {
                        width: parent.width
                        wrapMode: Text.Wrap
                        text: (root.usageTitle[root.usageMetric] || "")
                              + (usageView.cal ? ", the last " + usageView.cal.weeks + " weeks" : "")
                              + (root.usageMetric === "jobs" ? "" : " — the local model is not metered")
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }

                    // The calendar. Weekday names down the left, months over
                    // the week their 1st falls in, a square a day.
                    Item {
                        id: uvGrid
                        readonly property real lw: root.ui(32)
                        readonly property real mh: root.ui(16)
                        // ⚠ NOT ui(): it never returns under 6, and a 6px
                        // gap and ring swallow a square this small.
                        readonly property real gap: Math.max(2, Math.round(3 * root.textScale / 100))
                        readonly property real ring: Math.max(1, Math.round(1.5 * root.textScale / 100))
                        readonly property real cs: Math.max(root.ui(7), Math.min(root.ui(22),
                                                   (width - lw) / Math.max(1, usageView.ncol) - gap))
                        width: parent.width
                        height: mh + 7 * (cs + gap)
                        Repeater {
                            model: usageView.cal ? usageView.cal.rows : []
                            Text {
                                required property var modelData
                                required property int index
                                y: uvGrid.mh + index * (uvGrid.cs + uvGrid.gap)
                                height: uvGrid.cs
                                verticalAlignment: Text.AlignVCenter
                                visible: index % 2 === 0 || uvGrid.cs >= root.ui(14)
                                text: modelData
                                color: root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(10)
                            }
                        }
                        Repeater {
                            model: usageView.cal ? usageView.cal.months : []
                            Text {
                                required property var modelData
                                x: uvGrid.lw + modelData[0] * (uvGrid.cs + uvGrid.gap)
                                text: modelData[1]
                                color: root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(10)
                            }
                        }
                        Repeater {
                            id: uvCells
                            model: usageView.cal ? usageView.cal.days : []
                            Rectangle {
                                required property var modelData
                                required property int index
                                readonly property int lv: modelData.lv[root.usageMetric] || 0
                                readonly property bool isToday: index === uvCells.count - 1
                                readonly property bool over: root.usageMetric === "spend" && modelData.over
                                x: uvGrid.lw + modelData.col * (uvGrid.cs + uvGrid.gap)
                                y: uvGrid.mh + modelData.row * (uvGrid.cs + uvGrid.gap)
                                width: uvGrid.cs
                                height: uvGrid.cs
                                radius: Math.max(1, uvGrid.cs / 6)
                                color: lv === 0 ? Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.14)
                                                : Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b,
                                                          [0, 0.32, 0.52, 0.76, 1][lv])
                                border.width: over || index === root.usageSel || isToday ? uvGrid.ring : 0
                                border.color: over ? root.cWarn : index === root.usageSel ? root.cText : root.cDim
                                MouseArea {
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    onEntered: root.usageSel = index
                                    onClicked: root.usageSel = index
                                }
                            }
                        }
                    }

                    Row {
                        spacing: root.ui(4)
                        Text {
                            text: "less"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                        }
                        Repeater {
                            model: 5
                            Rectangle {
                                required property int index
                                width: root.ui(10)
                                height: root.ui(10)
                                anchors.verticalCenter: parent.verticalCenter
                                radius: 2
                                color: index === 0 ? Qt.rgba(root.cDim.r, root.cDim.g, root.cDim.b, 0.14)
                                                   : Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b,
                                                             [0, 0.32, 0.52, 0.76, 1][index])
                            }
                        }
                        Text {
                            text: "more"
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(10)
                        }
                    }

                    Text {
                        id: uvDay
                        width: parent.width
                        wrapMode: Text.Wrap
                        text: usageView.sel ? usageView.sel.say : (usageView.cal ? "" : "Adding it up…")
                        color: root.cText
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(13)
                    }

                    Repeater {
                        model: usageView.cal && usageView.cal.say ? usageView.cal.say[root.usageMetric] : []
                        Text {
                            required property var modelData
                            width: uvCol.width
                            wrapMode: Text.Wrap
                            text: modelData
                            color: root.cDim
                            font.family: root.uiFont || "sans-serif"
                            font.pixelSize: root.ui(12)
                        }
                    }

                    // Spending limits, as a card under the calendar.
                    Rectangle {
                        id: uvLimits
                        width: parent.width
                        height: uvLimCol.implicitHeight + root.ui(16)
                        radius: 6
                        color: "transparent"
                        border.width: 1
                        border.color: root.cLine
                        Column {
                            id: uvLimCol
                            anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.ui(8) }
                            spacing: root.ui(6)
                            Text {
                                text: "Spending limits"
                                color: root.cText
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                                font.bold: true
                            }
                            Text {
                                width: parent.width
                                wrapMode: Text.Wrap
                                text: !usageView.lim ? ""
                                      : "Today " + usageView.money(usageView.lim.today)
                                        + (usageView.lim.day ? " of " + usageView.money(usageView.lim.day) + " a day"
                                                             : ", no daily limit")
                                        + (usageView.lim.job ? " · " + usageView.money(usageView.lim.job) + " a job"
                                                             : " · no limit a job")
                                        + " · " + usageView.money(usageView.lim.month) + " this month"
                                color: usageView.lim && usageView.lim.day
                                       && usageView.lim.today > usageView.lim.day ? root.cWarn : root.cDim
                                font.family: root.uiFont || "sans-serif"
                                font.pixelSize: root.ui(12)
                            }
                            Flow {
                                width: parent.width
                                spacing: root.ui(6)
                                FeButton {
                                    id: uvLimitBtn
                                    text: "Change limits…"
                                    onClicked: { root.usageOn = false; root.prefill("/spend limit ") }
                                }
                                FeButton {
                                    text: "By provider"
                                    onClicked: { root.usageOn = false; root.slash("/spend") }
                                }
                            }
                        }
                    }
                }
            }
        }

        /*
         * ── The workflow editor ─────────────────────────────────────────────
         *
         * A flow drawn, and changed by pointing: choose a box, then what to do
         * with it. Every change is a request to the engine (`flow` lines,
         * serve.flow_edit) and comes back as the new line and its picture —
         * ⛔ THIS HOLDS NO IDEA OF WHAT A FLOW IS. A change the command line
         * would refuse is refused here in the same words, and the line under
         * the canvas is the same line `vibe flow add` takes: typing in it and
         * pressing Enter redraws the picture.
         */
        Rectangle {
            id: flowEditor
            visible: root.editorOn
            z: 20
            anchors { top: head.bottom; left: parent.left; right: parent.right; bottom: parent.bottom }
            color: root.cBg

            // What is chosen, in words, and what can be done to it.
            readonly property var chosen: {
                var id = root.feSel, lay = root.fe.layout
                if (!id || !lay) return null
                for (var i = 0; i < lay.nodes.length; i++)
                    if (lay.nodes[i].id === id) return lay.nodes[i]
                for (var j = 0; j < lay.frames.length; j++)
                    if (lay.frames[j].id === id) return lay.frames[j]
                return null
            }
            readonly property string what: flowEditor.chosen ? flowEditor.chosen.kind : ""
            readonly property bool isSplit: ["each", "parts", "turns"].indexOf(flowEditor.what) >= 0
            readonly property bool isBox: flowEditor.isSplit || flowEditor.what === "route"
                                          || flowEditor.what === "loop"

            function saveIt() {
                root.flowSend({ op: "save", name: feName.text.trim().toLowerCase(),
                                line: root.fe.line || "", description: feDesc.text,
                                budget: feBudget.text.trim(), wait: feWait.text.trim() })
            }

            // ⚠ A Flow, NOT A Row: on the small box a Row runs off the right
            // edge and takes Close with it — the one way out of the editor.
            Flow {
                id: feTop
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: root.ui(10) }
                spacing: root.ui(6)

                FeButton {
                    id: feOpenBtn
                    text: "Open ▾"
                    enabled: root.feFlows.length > 0
                    onClicked: feOpenMenu.open()
                    SynMenu {
                        id: feOpenMenu
                        y: feOpenBtn.height
                        Instantiator {
                            model: root.feFlows
                            delegate: SynMenuItem {
                                required property var modelData
                                text: modelData.name
                                onTriggered: root.flowSend({ op: "open", name: modelData.name })
                            }
                            onObjectAdded: (i, o) => feOpenMenu.insertItem(i, o)
                            onObjectRemoved: (i, o) => feOpenMenu.removeItem(o)
                        }
                    }
                }
                FeButton {
                    id: feNewBtn
                    text: "New ▾"
                    onClicked: feNewMenu.open()
                    SynMenu {
                        id: feNewMenu
                        y: feNewBtn.height
                        SynMenuItem {
                            text: "A blank workflow"
                            onTriggered: root.flowSend({ op: "new" })
                        }
                        SynMenuSeparator {}
                        Instantiator {
                            model: root.fePresets
                            delegate: SynMenuItem {
                                required property var modelData
                                text: "From " + modelData.name
                                onTriggered: root.flowSend({ op: "new", preset: modelData.name })
                            }
                            onObjectAdded: (i, o) => feNewMenu.insertItem(i + 2, o)
                            onObjectRemoved: (i, o) => feNewMenu.removeItem(o)
                        }
                    }
                }
                FeField {
                    id: feName
                    width: root.ui(150)
                    placeholderText: "its name"
                    readOnly: !root.feNew
                    text: root.fe.name || ""
                }
                FeButton {
                    text: "Save"
                    enabled: feName.text.trim() !== "" && !!root.fe.line
                    onClicked: flowEditor.saveIt()
                }
                FeButton {
                    text: "Run…"
                    enabled: !root.feNew && !!root.fe.name
                    onClicked: { root.editorOn = false; root.prefill("/flow run " + root.fe.name + " ") }
                }
                FeButton {
                    id: feClose
                    text: "Close"
                    onClicked: root.editorOn = false
                }
            }

            // ⚠ ON A SHORT WINDOW THE CANVAS COMES FIRST: the description and
            // the budget give way to it, and keep what was typed in them.
            readonly property bool roomy: root.height >= root.ui(520)

            FeField {
                id: feDesc
                visible: flowEditor.roomy
                anchors { left: parent.left; right: parent.right; top: feTop.bottom
                          leftMargin: root.ui(10); rightMargin: root.ui(10); topMargin: root.ui(6) }
                placeholderText: "What it is for (shown in the list, and to the assistant)"
                text: root.fe.description || ""
            }

            Rectangle {
                id: feCanvas
                anchors { left: parent.left; right: parent.right
                          top: flowEditor.roomy ? feDesc.bottom : feTop.bottom; bottom: feFoot.top
                          leftMargin: root.ui(10); rightMargin: root.ui(10)
                          topMargin: root.ui(6); bottomMargin: root.ui(6) }
                radius: root.ui(6)
                color: root.isLight ? Qt.darker(root.cBg, 1.03) : Qt.lighter(root.cBg, 1.3)
                border.width: 1
                border.color: root.cLine

                Flickable {
                    id: feFlick
                    anchors { fill: parent; margins: 1 }
                    clip: true
                    contentWidth: Math.max(feView.implicitWidth, width)
                    contentHeight: Math.max(feView.implicitHeight, height)
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: SynScrollBar {}
                    ScrollBar.horizontal: SynScrollBar {}

                    MouseArea {             // empty canvas: nothing chosen
                        width: feFlick.contentWidth
                        height: feFlick.contentHeight
                        onClicked: root.feSel = ""
                    }
                    FlowView {
                        id: feView
                        lay: root.fe.layout || null
                        editing: true
                        selected: root.feSel
                        onPicked: (id) => root.feSel = id
                    }
                }
            }

            Column {
                id: feFoot
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom
                          margins: root.ui(10) }
                spacing: root.ui(6)

                Flow {
                    width: parent.width
                    spacing: root.ui(6)

                    Text {
                        height: root.ui(26)
                        verticalAlignment: Text.AlignVCenter
                        text: {
                            var c = flowEditor.chosen
                            if (!c) return "Choose a box to change it."
                            if (c.kind === "step") return c.label + (c.role ? " — " + c.role : "") + ":"
                            if (c.kind === "lane") return c.other ? "else — what the other lanes do not take"
                                                                  : "the lane for “" + c.label + "”:"
                            if (c.kind === "handoff") return "hands the answer to " + c.flow + ":"
                            if (c.kind === "in" || c.kind === "out") return c.label
                            return c.label + ":"
                        }
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }

                    // Nothing chosen: add to the end, or hand on.
                    FeButton {
                        id: feAddEnd
                        visible: !flowEditor.chosen
                        text: "Add a step ▾"
                        onClicked: { feWho.purpose = "end"; feWho.parent = feAddEnd; feWho.open() }
                    }
                    FeButton {
                        id: feHandBtn
                        visible: !flowEditor.chosen || flowEditor.what === "handoff"
                        enabled: root.feFlows.length > 0
                        text: flowEditor.what === "handoff" ? "Hand to ▾" : "Hand the answer on to ▾"
                        onClicked: feHandMenu.open()
                        SynMenu {
                            id: feHandMenu
                            y: feHandBtn.height
                            Instantiator {
                                model: root.feFlows
                                delegate: SynMenuItem {
                                    required property var modelData
                                    text: modelData.name
                                    onTriggered: root.feEdit({ op: "handoff", flow: modelData.name })
                                }
                                onObjectAdded: (i, o) => feHandMenu.insertItem(i, o)
                                onObjectRemoved: (i, o) => feHandMenu.removeItem(o)
                            }
                        }
                    }

                    // A step.
                    FeButton {
                        id: feWhoBtn
                        visible: flowEditor.what === "step"
                        text: "Who ▾"
                        onClicked: { feWho.purpose = "set"; feWho.parent = feWhoBtn; feWho.open() }
                    }
                    FeButton {
                        id: feAfterBtn
                        visible: flowEditor.what === "step"
                        text: "Add after ▾"
                        onClicked: { feWho.purpose = "after"; feWho.parent = feAfterBtn; feWho.open() }
                    }
                    FeButton {
                        id: feBeforeBtn
                        visible: flowEditor.what === "step"
                        text: "Add before ▾"
                        onClicked: { feWho.purpose = "before"; feWho.parent = feBeforeBtn; feWho.open() }
                    }
                    FeButton {
                        visible: flowEditor.what === "step" || flowEditor.isBox
                        text: "◀"
                        onClicked: root.feEdit({ op: "move", at: root.feSel, by: -1 })
                    }
                    FeButton {
                        visible: flowEditor.what === "step" || flowEditor.isBox
                        text: "▶"
                        onClicked: root.feEdit({ op: "move", at: root.feSel, by: 1 })
                    }
                    FeButton {
                        id: feWrapBtn
                        visible: flowEditor.what === "step" || flowEditor.isBox
                        text: "Put in a box ▾"
                        onClicked: feWrapMenu.open()
                        SynMenu {
                            id: feWrapMenu
                            y: feWrapBtn.height
                            SynMenuItem {
                                text: "Copy to each — branches work on the same thing"
                                onTriggered: root.feEdit({ op: "wrap", at: root.feSel, how: "each" })
                            }
                            SynMenuItem {
                                text: "Split the job — a part to each branch"
                                onTriggered: root.feEdit({ op: "wrap", at: root.feSel, how: "parts" })
                            }
                            SynMenuItem {
                                text: "Take turns — one branch a run"
                                onTriggered: root.feEdit({ op: "wrap", at: root.feSel, how: "turns" })
                            }
                            SynMenuItem {
                                text: "Sort by its words — one lane a run"
                                onTriggered: root.feEdit({ op: "wrap", at: root.feSel, how: "route" })
                            }
                            SynMenuItem {
                                text: "Draft and review — again until approved"
                                onTriggered: root.feEdit({ op: "wrap", at: root.feSel, how: "loop" })
                            }
                        }
                    }

                    // A box round steps.
                    FeButton {
                        id: feBranchBtn
                        visible: flowEditor.isSplit || flowEditor.what === "route"
                        text: flowEditor.what === "route" ? "Add a lane ▾" : "Add a branch ▾"
                        onClicked: { feWho.purpose = "branch"; feWho.parent = feBranchBtn; feWho.open() }
                    }
                    FeButton {
                        visible: flowEditor.what === "loop"
                        text: "− pass"
                        enabled: flowEditor.chosen !== null && flowEditor.chosen.passes > 1
                        onClicked: root.feEdit({ op: "passes", at: root.feSel, n: flowEditor.chosen.passes - 1 })
                    }
                    FeButton {
                        visible: flowEditor.what === "loop"
                        text: "+ pass"
                        enabled: flowEditor.chosen !== null && flowEditor.chosen.passes < 5
                        onClicked: root.feEdit({ op: "passes", at: root.feSel, n: flowEditor.chosen.passes + 1 })
                    }
                    FeButton {
                        visible: flowEditor.isBox
                        text: "Take out of the box"
                        onClicked: root.feEdit({ op: "unwrap", at: root.feSel })
                    }

                    // A lane's words.
                    FeField {
                        id: feWords
                        visible: flowEditor.what === "lane" && !flowEditor.chosen.other
                        width: root.ui(180)
                        placeholderText: "words, with commas"
                        text: flowEditor.what === "lane" ? flowEditor.chosen.label : ""
                        onAccepted: root.feEdit({ op: "lane", at: root.feSel, words: feWords.text })
                    }
                    FeButton {
                        visible: feWords.visible
                        text: "Set the words"
                        onClicked: root.feEdit({ op: "lane", at: root.feSel, words: feWords.text })
                    }

                    FeButton {
                        visible: flowEditor.chosen !== null && flowEditor.what !== "in"
                                 && flowEditor.what !== "out"
                                 && !(flowEditor.what === "lane" && flowEditor.chosen.other)
                        text: "Remove"
                        onClicked: root.feEdit(flowEditor.what === "handoff"
                                               ? { op: "handoff", flow: "" }
                                               : { op: "remove", at: root.feSel })
                    }
                }

                // The same line `vibe flow add` takes. Enter redraws from it.
                FeField {
                    id: feLine
                    width: parent.width
                    text: root.fe.line || ""
                    font.family: "monospace"
                    onAccepted: root.flowSend({ op: "line", line: root.fe.line || "", text: feLine.text })
                }

                Row {
                    visible: flowEditor.roomy
                    spacing: root.ui(6)
                    Text {
                        height: root.ui(28)
                        verticalAlignment: Text.AlignVCenter
                        text: "Budget $"
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                    FeField {
                        id: feBudget
                        width: root.ui(70)
                        placeholderText: "per job"
                        text: root.fe.budget || ""
                    }
                    Text {
                        height: root.ui(28)
                        verticalAlignment: Text.AlignVCenter
                        text: "  branches at once wait"
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                    FeField {
                        id: feWait
                        width: root.ui(50)
                        text: root.fe.wait || "10"
                    }
                    Text {
                        height: root.ui(28)
                        verticalAlignment: Text.AlignVCenter
                        text: "min"
                        color: root.cDim
                        font.family: root.uiFont || "sans-serif"
                        font.pixelSize: root.ui(12)
                    }
                }

                Text {
                    width: parent.width
                    visible: root.feMsg !== ""
                    wrapMode: Text.Wrap
                    text: root.feMsg
                    color: root.feBad ? root.cBad : root.cAccent
                    font.family: root.uiFont || "sans-serif"
                    font.pixelSize: root.ui(12)
                }
            }

            // The crew, for who does a step, or the next one, or a branch.
            SynMenu {
                id: feWho
                property string purpose: ""
                y: parent ? parent.height : 0
                Instantiator {
                    model: root.feMembers
                    delegate: SynMenuItem {
                        required property var modelData
                        text: modelData.name + (modelData.role ? " — " + modelData.role : "")
                        onTriggered: {
                            var p = feWho.purpose, who = modelData.name
                            if (p === "end") root.feEdit({ op: "add", at: "0", who: who })
                            else if (p === "set") root.feEdit({ op: "set", at: root.feSel, who: who })
                            else if (p === "branch") root.feEdit({ op: "branch", at: root.feSel, who: who })
                            else root.feEdit({ op: "add", at: root.feSel, who: who, where: p })
                        }
                    }
                    onObjectAdded: (i, o) => feWho.insertItem(i, o)
                    onObjectRemoved: (i, o) => feWho.removeItem(o)
                }
            }
        }
    }
}
