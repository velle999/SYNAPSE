import Quickshell
import Quickshell.Wayland
import Quickshell.Services.Pipewire
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import ".."

import "../smallicons/" as Smallicons

/*
 * The volume mixer: output and input devices with a radio for the default,
 * the equalizer switch, and a slider per application stream.
 *
 * ⛔ WHY IT EXISTS. The Control Panel's volume button ran `pavucontrol`, which
 * SynapseOS does not ship, so it did nothing at all. The mixer SynapseOS does
 * have lives inside the SYNAPSE bar (synui/quickshell/components/Mixer.qml),
 * which is not running when this shell is — so the menu's Volume Mixer entry,
 * which asks the running bar over IPC, was dead here too. This is that mixer,
 * ported into this shell's look: opened from the volume button, from
 * `synctl dispatch mixer` (MixerState), and closed by a click anywhere else
 * (Sidebar.qml's closer panel) or Escape.
 *
 * Bound to PipeWire, not shelled out, so a change made here, from a media key
 * or from the Control Panel's slider shows in all of them at once.
 *
 * ⚠ PwObjectTracker IS LOAD-BEARING. An untracked node reports its name but an
 * EMPTY property map and a placeholder volume, so the whole node set is tracked
 * for as long as this window exists — tracking only while open would draw every
 * slider at 100% for a frame and then snap.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
PanelWindow {
    id: root

    // The planet this opens beside, in the sidebar's (= the screen's) pixels.
    property double positionX: 0
    property double positionY: 0
    property bool shown: false
    property var closeCallback: function () {}

    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "diinki_celestialantiquity:bars"
    // Exclusive, as AppLauncher.qml is and for its reason: Escape has to work
    // the moment the mixer opens, and opened from the menu's Volume Mixer or a
    // key bind there has been no click inside it. OnDemand leaves the keyboard
    // to whenever the compositor decides the surface was picked. The claim
    // lasts only while mapped, and the closer panel already makes the mixer
    // modal to the pointer, so this asks nothing more of the keyboard.
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
    exclusionMode: ExclusionMode.Ignore

    anchors {
        left: true
        top: true
    }

    // ── The graph ────────────────────────────────────────
    // Non-audio nodes (the dummy driver, MIDI bridges) are dropped here.
    readonly property var audioNodes: Pipewire.nodes.values.filter(n => n.audio)
    // isSink on a STREAM means it feeds a sink: playback. Capture streams are
    // isStream && !isSink.
    readonly property var sinks: audioNodes.filter(n => !n.isStream && n.isSink)
    readonly property var sources: audioNodes.filter(n => !n.isStream && !n.isSink)
    readonly property var playback: audioNodes.filter(n => n.isStream && n.isSink)
    // ⚠ Not the input meters' own streams: each MixerRow meter is a capture
    // stream named `quickshell`, and an open mixer would list itself.
    readonly property var capture: audioNodes.filter(n => n.isStream && !n.isSink && n.name !== "quickshell")

    PwObjectTracker {
        objects: root.audioNodes
    }

    // A device's nickname is the short human one; the description is the full
    // card string, which elides to nothing useful.
    function deviceLabel(node) {
        if (!node)
            return "";
        return node.nickname || node.description || node.name || "?";
    }
    // A stream's description is routinely empty (Firefox sets none), so the
    // application name leads and the node name is the floor.
    function streamLabel(node) {
        if (!node)
            return "";
        const p = node.properties || ({});
        return p["application.name"] || node.name || node.description || "?";
    }
    // media.name is the track or tab title, dropped when it repeats the app.
    function streamSub(node) {
        if (!node)
            return "";
        const p = node.properties || ({});
        const m = p["media.name"] || "";
        return m === streamLabel(node) ? "" : m;
    }

    // ── Window ───────────────────────────────────────────
    // 94 is the chrome the list does not get: the 40px title bar, the body's
    // 6 above and 12 below, the inner panel's 8 + 8 and the list's 10 + 10.
    readonly property int chrome: 94
    readonly property int screenH: screen ? screen.height : 1080
    implicitWidth: 460
    // Capped and scrolled rather than grown: several cards and a browser full
    // of tabs can list a dozen rows.
    implicitHeight: Math.min(chrome + col.implicitHeight, screenH - 16)

    // Centred on the planet, kept on screen.
    margins {
        left: positionX + 20
        top: Math.max(8, Math.min(positionY - implicitHeight / 2, screenH - implicitHeight - 8))
        bottom: 0
        right: 0
    }

    visible: shown
    color: "transparent"

    // The equalizer's state file may not have existed when the shell started
    // (the first `synui-eq on` creates it), and a watch cannot sit on a path
    // that was not there. Ask on open.
    onVisibleChanged: if (visible)
        EqState.refresh()

    SidebarPopupWindow {
        anchorWindow: parent

        focus: true
        Keys.onEscapePressed: root.closeCallback()

        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                color: Config.colors.base
                radius: 12
                bottomLeftRadius: 0
                bottomRightRadius: 0
                border.width: 1
                border.color: Config.colors.outline
                clip: true
                Smallicons.BackgroundPatternOne {
                    lineColor: Config.colors.patternLineColor
                    x: -450
                    y: -500
                    property real scale: 0.37
                    width: implicitWidth * scale
                    height: implicitHeight * scale
                }
                Text {
                    anchors.centerIn: parent
                    text: I18n.tr("Mixer")
                    font.family: fontQuilon.name
                    font.pixelSize: 22
                    font.weight: 600
                    color: Config.colors.accent
                }
            }

            Rectangle {
                Layout.fillHeight: true
                Layout.fillWidth: true
                Layout.margins: 12
                Layout.topMargin: 6
                radius: 7
                color: Config.colors.base
                border.width: 1
                border.color: Config.colors.outline
                clip: true
                Smallicons.BackgroundPatternOne {
                    lineColor: Config.colors.patternLineColor
                    x: -300
                    y: -320
                    property real scale: 0.3
                    width: implicitWidth * scale
                    height: implicitHeight * scale
                }

                Rectangle {
                    anchors.fill: parent
                    anchors.margins: 8
                    radius: 4
                    color: Config.colors.shadow
                    border.width: 1
                    border.color: Config.colors.highlight
                    clip: true

                    Flickable {
                        id: body
                        anchors.fill: parent
                        anchors.margins: 10
                        // A view that scrolls says so — see SynScrollBar.qml.
                        ScrollBar.vertical: SynScrollBar {}
                        contentWidth: width
                        contentHeight: col.implicitHeight
                        clip: true
                        // Only scrolls when it has to; otherwise a wheel over
                        // the panel would drag a fully visible list around.
                        interactive: contentHeight > height
                        boundsBehavior: Flickable.StopAtBounds

                        Column {
                            id: col
                            // Room for the scrollbar only when there is one.
                            width: body.width - (body.interactive ? 12 : 0)
                            spacing: 2

                            // ── Output devices ───────────────────
                            MixerHeading {
                                width: col.width
                                text: I18n.tr("Output")
                                rule: false
                            }
                            Repeater {
                                model: root.sinks
                                delegate: MixerRow {
                                    required property var modelData
                                    width: col.width
                                    audio: modelData.audio
                                    label: root.deviceLabel(modelData)
                                    selectable: true
                                    // From the ACTUAL default, not the last
                                    // request: a device that has gone away will
                                    // not take it, and the radio says what is true.
                                    selected: Pipewire.defaultAudioSink === modelData
                                    onSelectRequested: Pipewire.preferredDefaultAudioSink = modelData
                                }
                            }

                            // ── Equalizer ────────────────────────
                            // Under Output because that is what it is: switching
                            // it on inserts a filter-chain sink and makes it the
                            // default, so the list above grows a row for it.
                            MixerHeading {
                                width: col.width
                                text: I18n.tr("Equalizer")
                            }
                            MixerEqRow {
                                width: col.width
                                on: EqState.enabled
                                status: EqState.status
                                preset: EqState.preset
                                preamp: EqState.preamp
                                warning: EqState.warning
                                onToggleRequested: EqState.toggle()
                                // Closed first: the editor is compositor-drawn
                                // and modal, and two things on screen must not
                                // both believe they own Escape.
                                onOpenRequested: {
                                    root.closeCallback();
                                    EqState.openPanel();
                                }
                            }

                            // ── Input devices ────────────────────
                            MixerHeading {
                                width: col.width
                                text: I18n.tr("Input")
                                visible: root.sources.length > 0
                            }
                            Repeater {
                                model: root.sources
                                delegate: MixerRow {
                                    required property var modelData
                                    width: col.width
                                    audio: modelData.audio
                                    label: root.deviceLabel(modelData)
                                    input: true
                                    meterNode: modelData
                                    metering: root.visible
                                    selectable: true
                                    selected: Pipewire.defaultAudioSource === modelData
                                    onSelectRequested: Pipewire.preferredDefaultAudioSource = modelData
                                }
                            }

                            // ── Application streams ──────────────
                            MixerHeading {
                                width: col.width
                                text: I18n.tr("Applications")
                            }
                            Text {
                                visible: root.playback.length === 0
                                width: col.width
                                leftPadding: 26
                                topPadding: 4
                                bottomPadding: 4
                                text: I18n.tr("Nothing is playing")
                                color: Qt.rgba(Config.colors.textLight.r, Config.colors.textLight.g, Config.colors.textLight.b, 0.5)
                                font.family: fontRecia.name
                                font.pixelSize: 13
                            }
                            Repeater {
                                model: root.playback
                                delegate: MixerRow {
                                    required property var modelData
                                    width: col.width
                                    audio: modelData.audio
                                    label: root.streamLabel(modelData)
                                    sublabel: root.streamSub(modelData)
                                }
                            }

                            // ── Recording streams ────────────────
                            // Hidden when empty: a heading over nothing invites
                            // the reader to wonder what is recording.
                            MixerHeading {
                                width: col.width
                                text: I18n.tr("Recording")
                                visible: root.capture.length > 0
                            }
                            Repeater {
                                model: root.capture
                                delegate: MixerRow {
                                    required property var modelData
                                    width: col.width
                                    audio: modelData.audio
                                    label: root.streamLabel(modelData)
                                    sublabel: root.streamSub(modelData)
                                    input: true
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
