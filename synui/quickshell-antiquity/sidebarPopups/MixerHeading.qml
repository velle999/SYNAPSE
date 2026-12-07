import QtQuick
import ".."

/*
 * A section heading in the mixer, over a hairline that separates it from the
 * rows above. Its own file so the sections cannot drift apart. Column skips an
 * item whose `visible` is false, so a section that hides itself (an empty
 * Recording list) leaves no gap. The first heading sets `rule: false`: the
 * panel's own edge already separates it from the title.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
Item {
    id: heading

    property string text: ""
    property bool rule: true

    implicitHeight: label.implicitHeight + (rule ? 14 : 4)

    Rectangle {
        visible: heading.rule
        anchors {
            left: parent.left
            right: parent.right
            top: parent.top
            topMargin: 5
        }
        height: 1
        color: Config.colors.highlight
    }

    Text {
        id: label
        anchors {
            left: parent.left
            bottom: parent.bottom
        }
        // QML has no text-transform; done once here rather than at each site.
        text: heading.text.toUpperCase()
        color: Config.colors.accent
        font.family: fontRecia.name
        font.pixelSize: 11
        font.weight: 600
        font.letterSpacing: 1
    }
}
