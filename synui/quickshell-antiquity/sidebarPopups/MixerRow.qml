import QtQuick
import Quickshell.Services.Pipewire
import ".."

/*
 * One row of the mixer: a mute glyph, a name, a drag/scroll track and a
 * percentage, bound straight to one PipeWire node's audio interface.
 *
 * A port of synui/quickshell/components/MixerSlider.qml into this shell's
 * palette and fonts; the behaviour is the same and so are the reasons, which
 * that file gives at length. In short:
 *
 *   - `audio` may be null and every read guards for it: a stream can be
 *     destroyed between the model listing it and this row binding to it, and an
 *     unguarded `audio.volume` would take the whole shell's QML down.
 *   - Writes clamp to 1.0 although PipeWire takes more: a stray scroll is a bad
 *     way to discover software boost. The readout shows the true value.
 *   - Input devices get a level meter, and it OPENS A CAPTURE STREAM on the
 *     microphone, so it runs only while the mixer is on screen (`metering`).
 *   - The hit area is the full strip, not the groove.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
Item {
    id: row

    // PwNodeAudioIface, or null.
    required property var audio

    property string label: ""
    property string sublabel: ""

    // Device rows only: a radio that makes this the default device.
    property bool selectable: false
    property bool selected: false
    signal selectRequested

    // Capture side. Changes the glyph: a speaker on a microphone row reads as
    // "this is where the sound comes out", which is backwards.
    property bool input: false

    // Held while a drag is in progress, so the mixer's scroller cannot take a
    // vertical wobble away from a slider mid-drag.
    property bool held: false

    readonly property bool muted: audio ? audio.muted : false
    readonly property real level: audio ? audio.volume : 0

    readonly property color ink: Config.colors.textLight
    readonly property color dim: Qt.rgba(ink.r, ink.g, ink.b, 0.5)
    readonly property color accent: Config.colors.accent

    // ── Input devices only: what the microphone is hearing ──
    property var meterNode: null
    property bool metering: false
    readonly property bool hasMeter: meterNode !== null

    // dB, -60 to 0: on a linear scale speech sits in the bottom fifth.
    readonly property real floorDb: -60
    readonly property real peakDb: row.dbOf(meter.peak)
    // The loudest moment of the last 1.5 s, held so a word can be read.
    property real holdDb: -96

    function dbOf(v) {
        return v > 0.000016 ? 20 * Math.log(v) / Math.LN10 : -96;
    }
    function frac(db) {
        return Math.max(0, Math.min(1, (db - floorDb) / -floorDb));
    }
    // A voice belongs between -24 and -6 dB; past -3 it is close to clipping.
    // The palettes carry no green, so the good zone is the accent.
    function zoneColor(db) {
        return db >= -3 ? Config.colors.danger : (db >= -6 ? Config.colors.warning : (db >= -24 ? row.accent : row.dim));
    }

    PwNodePeakMonitor {
        id: meter
        node: row.meterNode
        enabled: row.hasMeter && row.metering
    }

    onPeakDbChanged: {
        if (peakDb >= holdDb) {
            holdDb = peakDb;
            hold.restart();
        }
    }
    Timer {
        id: hold
        interval: 1500
        onTriggered: row.holdDb = row.peakDb
    }
    onMeteringChanged: if (!metering)
        holdDb = -96

    implicitHeight: hasMeter ? 50 : 40

    function setLevel(v) {
        if (audio)
            audio.volume = Math.max(0, Math.min(1, v));
    }

    // ── Top line: mute glyph, radio, name ────────────────
    Text {
        id: glyph
        anchors {
            left: parent.left
            top: parent.top
        }
        width: 20
        horizontalAlignment: Text.AlignHCenter
        // Material Symbols: mic / mic_off, volume_off / _mute / _down / _up.
        text: row.input ? (row.muted ? "" : "") : (row.muted ? "" : (row.level >= 0.66 ? "" : (row.level >= 0.33 ? "" : "")))
        color: row.muted ? row.dim : row.accent
        font.family: iconFont.name
        font.pixelSize: 16

        MouseArea {
            anchors {
                fill: parent
                margins: -4
            }
            cursorShape: Qt.PointingHandCursor
            onClicked: if (row.audio)
                row.audio.muted = !row.audio.muted
        }
    }

    // A radio, not a colour cue: it is the only thing saying which device the
    // sound actually comes out of. It carries its OWN MouseArea — the bar's
    // first version had none, and clicking the mark did nothing.
    Rectangle {
        id: radio
        visible: row.selectable
        anchors {
            left: glyph.right
            leftMargin: 6
            verticalCenter: glyph.verticalCenter
        }
        width: 12
        height: 12
        radius: 6
        color: "transparent"
        border.width: 1
        border.color: row.selected ? row.accent : row.dim

        Rectangle {
            anchors.centerIn: parent
            width: 6
            height: 6
            radius: 3
            visible: row.selected
            color: row.accent
        }

        MouseArea {
            anchors {
                fill: parent
                margins: -5
            }
            enabled: row.selectable
            cursorShape: Qt.PointingHandCursor
            onClicked: row.selectRequested()
        }
    }

    Text {
        id: name
        anchors {
            left: radio.visible ? radio.right : glyph.right
            leftMargin: 8
            right: parent.right
            verticalCenter: glyph.verticalCenter
        }
        text: row.label + (row.sublabel !== "" ? "  ·  " + row.sublabel : "")
        color: row.muted ? row.dim : row.ink
        font.family: fontRecia.name
        font.pixelSize: 13
        elide: Text.ElideRight

        MouseArea {
            anchors.fill: parent
            enabled: row.selectable
            cursorShape: row.selectable ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: row.selectRequested()
        }
    }

    // ── Bottom line: track and readout ───────────────────
    Text {
        id: pct
        anchors {
            right: parent.right
            verticalCenter: trackArea.verticalCenter
        }
        width: 38
        horizontalAlignment: Text.AlignRight
        text: Math.round(row.level * 100) + "%"
        color: row.muted ? row.dim : row.ink
        font.family: Config.fontMono
        font.pixelSize: 11
    }

    Item {
        id: trackArea
        anchors {
            left: glyph.right
            leftMargin: 6
            right: pct.left
            rightMargin: 8
            bottom: parent.bottom
            bottomMargin: row.hasMeter ? 12 : 1
        }
        height: 18

        Rectangle {
            id: groove
            anchors {
                left: parent.left
                right: parent.right
                verticalCenter: parent.verticalCenter
            }
            height: 4
            radius: 2
            color: Config.colors.highlight

            Rectangle {
                anchors {
                    left: parent.left
                    top: parent.top
                    bottom: parent.bottom
                }
                // Unanimated on purpose: a fill that eases after the pointer
                // reads as lag.
                width: parent.width * Math.min(1, row.level)
                radius: 2
                color: row.muted ? row.dim : row.accent
            }
        }

        // The same handle as the Control Panel's volume slider.
        Rectangle {
            width: 14
            height: 14
            radius: 7
            anchors.verticalCenter: parent.verticalCenter
            x: Math.max(0, Math.min(groove.width - width, groove.width * Math.min(1, row.level) - width / 2))
            color: row.held ? "#f0f0f0" : "#f6f6f6"
            border.color: "#bdbebf"
        }

        MouseArea {
            anchors.fill: parent
            // Without this the mixer's Flickable steals a vertical wobble
            // mid-drag and the slider stops following the pointer.
            preventStealing: true
            cursorShape: Qt.PointingHandCursor

            onPressed: m => {
                row.held = true;
                row.setLevel(m.x / width);
            }
            onPositionChanged: m => {
                if (pressed)
                    row.setLevel(m.x / width);
            }
            onReleased: row.held = false
            onCanceled: row.held = false
            onWheel: w => row.setLevel(row.level + (w.angleDelta.y > 0 ? 0.05 : -0.05))
        }
    }

    // ── The meter ────────────────────────────────────────
    // Under the groove and the same width, so a level and the volume that
    // produced it line up. The band marks the target for a voice; the tick is
    // the held peak, and the readout is that peak in dB.
    Item {
        id: meterArea
        visible: row.hasMeter
        anchors {
            left: trackArea.left
            right: trackArea.right
            bottom: parent.bottom
            bottomMargin: 2
        }
        height: 6

        Rectangle {
            anchors.fill: parent
            radius: 2
            color: Config.colors.highlight
        }
        Rectangle {
            x: parent.width * row.frac(-24)
            width: parent.width * (row.frac(-6) - row.frac(-24))
            height: parent.height
            radius: 2
            color: Qt.rgba(row.accent.r, row.accent.g, row.accent.b, 0.22)
        }
        Rectangle {
            anchors {
                left: parent.left
                top: parent.top
                bottom: parent.bottom
            }
            width: parent.width * row.frac(row.peakDb)
            radius: 2
            color: row.muted ? row.dim : row.zoneColor(row.peakDb)
        }
        Rectangle {
            visible: row.holdDb > row.floorDb
            x: Math.min(parent.width - width, parent.width * row.frac(row.holdDb))
            width: 2
            height: parent.height
            color: row.zoneColor(row.holdDb)
        }
    }

    Text {
        visible: row.hasMeter
        anchors {
            right: parent.right
            verticalCenter: meterArea.verticalCenter
        }
        text: row.holdDb > row.floorDb ? Math.round(row.holdDb) + " dB" : "-∞ dB"
        color: row.holdDb > row.floorDb ? row.zoneColor(row.holdDb) : row.dim
        font.family: Config.fontMono
        font.pixelSize: 10
    }
}
