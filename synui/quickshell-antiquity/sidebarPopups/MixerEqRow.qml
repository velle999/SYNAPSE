import QtQuick
import ".."

/*
 * The mixer's equalizer row: a switch, the curve in use, and a button through
 * to the ten-band editor — synui's own panel (Control Panel ▸ Sound ▸
 * Equalizer), which this does not reimplement. A port of
 * synui/quickshell/components/MixerEqRow.qml.
 *
 * Two targets, said out loud: the row toggles, the button opens. That split is
 * only readable because the button is drawn as one. And the switch is a box,
 * not a colour cue, because it is the only thing saying whether the equalizer
 * is in the path.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
Item {
    id: root

    // What eq.state asked for. The box follows THIS, so it moves on the click
    // rather than waiting for a filter chain that takes a moment to come up.
    property bool on: false
    // "off" | "on" | "bypassed" | "not running" — see EqState.
    property string status: "off"
    property string preset: "flat"
    property int preamp: 0
    // The file and the graph disagree: the row reports a fault, not a setting.
    property bool warning: false

    signal toggleRequested
    signal openRequested

    readonly property color ink: Config.colors.textLight
    readonly property color dim: Qt.rgba(ink.r, ink.g, ink.b, 0.5)

    implicitHeight: 30

    Rectangle {
        anchors.fill: parent
        radius: 4
        color: rowMouse.containsMouse ? Config.colors.highlight : "transparent"
    }

    Rectangle {
        id: box
        anchors {
            left: parent.left
            leftMargin: 4
            verticalCenter: parent.verticalCenter
        }
        width: 12
        height: 12
        radius: 2
        color: "transparent"
        border.width: 1
        border.color: root.on ? Config.colors.accent : root.dim

        Rectangle {
            anchors.centerIn: parent
            width: 6
            height: 6
            radius: 1
            visible: root.on
            color: Config.colors.accent
        }
    }

    Text {
        id: glyph
        anchors {
            left: box.right
            leftMargin: 8
            verticalCenter: parent.verticalCenter
        }
        text: ""   // Material Symbols: equalizer
        color: root.on ? Config.colors.accent : root.dim
        font.family: iconFont.name
        font.pixelSize: 16
    }

    Text {
        id: name
        anchors {
            left: glyph.right
            leftMargin: 6
            verticalCenter: parent.verticalCenter
        }
        text: I18n.tr("Equalizer")
        color: root.on ? root.ink : root.dim
        font.family: fontRecia.name
        font.pixelSize: 13
    }

    // The curve, or the complaint when the curve would be a lie.
    Text {
        anchors {
            left: name.right
            leftMargin: 8
            right: adjust.left
            rightMargin: 8
            verticalCenter: parent.verticalCenter
        }
        horizontalAlignment: Text.AlignRight
        elide: Text.ElideRight
        text: {
            if (root.warning)
                return root.status;
            if (!root.on)
                return I18n.tr("off");
            // ⛔ preset is the EQ preset's own name, as synui-eq writes it, and
            // dB is a unit symbol. Neither is a sentence to translate.
            return root.preset + (root.preamp !== 0 ? "  ·  " + (root.preamp > 0 ? "+" : "") + root.preamp + " dB" : "");
        }
        color: root.warning ? Config.colors.warning : (root.on ? root.ink : root.dim)
        font.family: Config.fontMono
        font.pixelSize: 11
    }

    // Everything but the button. Declared before the button, so the button's
    // own MouseArea is on top where they meet.
    MouseArea {
        id: rowMouse
        anchors {
            left: parent.left
            right: adjust.left
            top: parent.top
            bottom: parent.bottom
        }
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.toggleRequested()
    }

    // Drawn like the Control Panel's buttons: shadow fill, highlight edge,
    // accent edge under the pointer.
    Rectangle {
        id: adjust
        anchors {
            right: parent.right
            rightMargin: 2
            verticalCenter: parent.verticalCenter
        }
        width: Math.max(64, adjustLabel.implicitWidth + 20)
        height: 24
        radius: 4
        color: Config.colors.shadow
        border.width: 1
        border.color: adjustMouse.containsMouse ? Config.colors.accent : Config.colors.highlight

        Text {
            id: adjustLabel
            anchors.centerIn: parent
            text: I18n.tr("Adjust")
            color: Config.colors.accent
            font.family: fontRecia.name
            font.pixelSize: 12
        }

        MouseArea {
            id: adjustMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.openRequested()
        }
    }
}
