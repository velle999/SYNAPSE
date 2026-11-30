import QtQuick
import Quickshell.Services.Pipewire
import ".."

/*
 * One row of the mixer: a mute glyph, a name, a drag/scroll track and a
 * percentage, bound straight to one PipeWire node's audio interface.
 *
 * Shared by devices and application streams because the control is the same;
 * only the label differs. Devices additionally get the `selectable` radio,
 * which is what picks the default sink or source.
 *
 * `audio` is allowed to be null and every read below guards for it. A stream
 * node can be destroyed between the model listing it and this row binding to
 * it — closing a browser tab is enough — and an unguarded `audio.volume` would
 * take the whole bar's QML down with a TypeError, not just this row.
 */
Item {
    id: row

    // PwNodeAudioIface, or null.
    required property var audio

    property string label: ""
    property string sublabel: ""

    // Device rows only: a radio the user clicks to make this the default.
    property bool selectable: false
    property bool selected: false
    signal selectRequested()

    property color accent: Theme.magenta

    // Capture side. Only changes the glyph — a speaker drawn over a microphone
    // row reads as "this is where the sound comes out", which is backwards.
    property bool input: false

    // Held while a drag is in progress. The panel watches this so its
    // pointer-left dismissal timer cannot close the mixer out from under a
    // slider the user is still dragging — a drag that leaves the popup keeps
    // the implicit grab, so "pointer exited" fires while the gesture is live.
    property bool held: false

    readonly property bool muted: audio ? audio.muted : false
    // PipeWire will report above 1.0 when something else applied a software
    // boost, so the readout is the true value and only the fill is clamped.
    readonly property real level: audio ? audio.volume : 0

    // ── Input devices only: what the microphone is hearing ──
    // A level meter under the slider, so the input volume is set while
    // watching what it does. `meterNode` is the device's PwNode (null on every
    // other row) and `metering` says the mixer is open.
    //
    // ⛔ IT OPENS A CAPTURE STREAM ON THE MICROPHONE, so it runs only while the
    // mixer is on screen. The stream shows up in the graph as a recording
    // ("Quickshell Peak Detect"); Mixer.qml leaves it out of its own list.
    property var meterNode: null
    property bool metering: false
    readonly property bool hasMeter: meterNode !== null

    // The meter reads in dB, -60 to 0: on a linear scale speech sits in the
    // bottom fifth and the bar looks dead.
    readonly property real floorDb: -60
    readonly property real peakDb: row.dbOf(meter.peak)
    // The loudest moment of the last 1.5 s, held so a word can be read.
    property real holdDb: -96

    function dbOf(v) { return v > 0.000016 ? 20 * Math.log(v) / Math.LN10 : -96 }
    function frac(db) { return Math.max(0, Math.min(1, (db - floorDb) / -floorDb)) }
    // Target -24..-6 dB for a voice; past -3 it is close to clipping.
    function zoneColor(db) {
        return db >= -3 ? Theme.red : (db >= -6 ? Theme.orange
             : (db >= -24 ? Theme.green : Theme.fgDim))
    }

    PwNodePeakMonitor {
        id: meter
        node: row.meterNode
        enabled: row.hasMeter && row.metering
    }

    onPeakDbChanged: {
        if (peakDb >= holdDb) {
            holdDb = peakDb
            hold.restart()
        }
    }
    Timer {
        id: hold
        interval: 1500
        onTriggered: row.holdDb = row.peakDb
    }
    onMeteringChanged: if (!metering) holdDb = -96

    implicitHeight: hasMeter ? 44 : 34

    // Writes are clamped to 1.0 even though PipeWire would accept more: a
    // stray scroll on a bar popup is a bad way to discover software boost.
    function setLevel(v) {
        if (audio) audio.volume = Math.max(0, Math.min(1, v))
    }

    // ── Top line: mute glyph, radio, name ────────────────
    Text {
        id: glyph
        anchors { left: parent.left; top: parent.top }
        width: 16
        horizontalAlignment: Text.AlignHCenter
        text: row.input ? (row.muted ? Icons.micMuted : Icons.mic)
                        : (row.muted ? Icons.volMuted
                        : (row.level >= 0.66 ? Icons.volHigh
                        : (row.level >= 0.33 ? Icons.volMed : Icons.volLow)))
        color: row.muted ? Theme.fgDim : Theme.cyan
        font.family: Theme.iconFamily
        font.pixelSize: 12

        MouseArea {
            anchors { fill: parent; margins: -3 }
            onClicked: if (row.audio) row.audio.muted = !row.audio.muted
        }
    }

    // A radio, not a colour cue: on a light theme "dim vs bright" is nearly
    // invisible, and this mark is the only thing saying which device sound
    // actually comes out of. Same reasoning as BarMenu's [x] checkboxes.
    //
    // ⚠ It carries its OWN MouseArea. It used to have none — only the device
    // NAME beside it was clickable — so the one thing in the panel drawn as a
    // button was the one thing that was not one, and clicking the mark to pick
    // an output did nothing at all, silently. Reported as the mixer not letting
    // you choose an output; the radio was there the whole time and was inert.
    // Margins widen the target past the ~14px glyph, which is under the 20px
    // floor a pointer can reliably hit.
    Text {
        id: radio
        visible: row.selectable
        anchors { left: glyph.right; leftMargin: 6; top: parent.top }
        text: row.selected ? "(•)" : "( )"
        color: row.selected ? Theme.cyan : Theme.fgDim
        font.family: Theme.fontFamily
        font.pixelSize: 11

        MouseArea {
            anchors { fill: parent; margins: -4 }
            enabled: row.selectable
            onClicked: row.selectRequested()
        }
    }

    Text {
        id: name
        anchors {
            left: radio.visible ? radio.right : glyph.right
            leftMargin: 6
            right: parent.right
            top: parent.top
        }
        text: row.label + (row.sublabel !== "" ? "  ·  " + row.sublabel : "")
        color: row.muted ? Theme.fgDim : Theme.fg
        font.family: Theme.fontFamily
        font.pixelSize: 11
        elide: Text.ElideRight

        MouseArea {
            anchors.fill: parent
            enabled: row.selectable
            onClicked: row.selectRequested()
        }
    }

    // ── Bottom line: track and readout ───────────────────
    Text {
        id: pct
        anchors { right: parent.right; bottom: parent.bottom
                  bottomMargin: row.hasMeter ? 12 : 2 }
        width: 32
        horizontalAlignment: Text.AlignRight
        text: Math.round(row.level * 100) + "%"
        color: row.muted ? Theme.fgDim : Theme.fg
        font.family: Theme.fontFamily
        font.pixelSize: 10
    }

    // The hit area is the full 16px strip, not the 5px groove: a 5px drag
    // target on a popup that dismisses itself on pointer-leave is a good way
    // to close the mixer every time you miss.
    Item {
        id: trackArea
        anchors {
            left: glyph.right; leftMargin: 6
            right: pct.left;   rightMargin: 6
            bottom: parent.bottom
            bottomMargin: row.hasMeter ? 10 : 0
        }
        height: 16

        Rectangle {
            id: groove
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
            height: 5
            radius: 2.5
            color: Theme.hoverBg

            Rectangle {
                anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
                // Deliberately unanimated: this is direct manipulation, and a
                // fill that eases towards the pointer reads as lag.
                width: parent.width * Math.min(1, row.level)
                radius: 2.5
                color: row.muted ? Theme.fgDim : row.accent
            }
        }

        Rectangle {
            width: 10
            height: 10
            radius: 5
            anchors.verticalCenter: parent.verticalCenter
            x: Math.max(0, Math.min(groove.width - width,
                                    groove.width * Math.min(1, row.level) - width / 2))
            color: row.muted ? Theme.fgDim : row.accent
            border.color: Theme.popupBg
            border.width: 1
        }

        MouseArea {
            anchors.fill: parent
            // The panel scrolls when it outgrows the screen, and without this
            // the Flickable steals a vertical wobble mid-drag and the slider
            // stops following the pointer.
            preventStealing: true

            onPressed: (m) => { row.held = true; row.setLevel(m.x / width) }
            onPositionChanged: (m) => { if (pressed) row.setLevel(m.x / width) }
            onReleased: row.held = false
            onCanceled: row.held = false
            onWheel: (w) => row.setLevel(row.level + (w.angleDelta.y > 0 ? 0.05 : -0.05))
        }
    }

    // ── The meter ────────────────────────────────────────
    // Under the slider's groove, the same width, so a level and the volume
    // that produced it line up. The band behind it marks the target for a
    // voice; the tick is the held peak, and the readout beside it is that peak
    // in dB.
    Item {
        id: meterArea
        visible: row.hasMeter
        anchors {
            left: trackArea.left; right: trackArea.right
            bottom: parent.bottom; bottomMargin: 2
        }
        height: 6

        Rectangle {
            anchors.fill: parent
            radius: 2
            color: Theme.hoverBg
        }
        Rectangle {
            x: parent.width * row.frac(-24)
            width: parent.width * (row.frac(-6) - row.frac(-24))
            height: parent.height
            radius: 2
            color: Qt.rgba(Theme.green.r, Theme.green.g, Theme.green.b, 0.22)
        }
        Rectangle {
            anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
            width: parent.width * row.frac(row.peakDb)
            radius: 2
            color: row.muted ? Theme.fgDim : row.zoneColor(row.peakDb)
        }
        Rectangle {
            visible: row.holdDb > row.floorDb
            x: Math.min(parent.width - width, parent.width * row.frac(row.holdDb))
            width: 2
            height: parent.height
            color: row.zoneColor(row.holdDb)
        }
    }

    // Its own width, not pct's 32px column: "-10 dB" is wider than "100%", and
    // a fixed width clipped the unit. The meter stops 6px short of that column,
    // which is room enough.
    Text {
        visible: row.hasMeter
        anchors { right: parent.right; verticalCenter: meterArea.verticalCenter }
        text: row.holdDb > row.floorDb ? Math.round(row.holdDb) + " dB" : "-\u221E dB"
        color: row.holdDb > row.floorDb ? row.zoneColor(row.holdDb) : Theme.fgDim
        font.family: Theme.fontFamily
        font.pixelSize: 9
    }
}
