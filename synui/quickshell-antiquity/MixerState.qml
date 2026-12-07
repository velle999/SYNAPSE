pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io

/*
 * MixerState — whether the volume mixer is open, and on which monitor.
 *
 * The same contract as synui/quickshell/MixerState.qml, so `synctl dispatch
 * mixer` (the menu's Volume Mixer, and any bind on that action) reaches this
 * shell exactly as it reaches the SYNAPSE bar: synui runs `synui-bar ipc call
 * mixer toggle <output>` and does not know which shell is up. Before this file
 * there was no `mixer` target here, so under `bar_shell = antiquity` that call
 * answered nothing, and the Control Panel's volume button ran pavucontrol,
 * which SynapseOS does not ship.
 *
 * The STATE is one thing and the WINDOW is per screen — see Sidebar.qml, where
 * each monitor's sidebar asks `shownOn(its name)`.
 *
 * ⚠ The output is passed in by whoever asks; the `synctl outputs` probe is only
 * a fallback for a caller that names none. synui is the one process that knows
 * which monitor has focus, and it is answering a request it just handled.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
QtObject {
    id: root

    property bool open: false
    property string output: ""

    function show(outputName) {
        if (outputName)
            root.output = outputName;
        else if (!root.output)
            outputProbe.running = true;
        root.open = true;
    }

    function close() {
        root.open = false;
    }

    // Asked on a DIFFERENT monitor, it moves there rather than closing — a
    // panel that vanishes when summoned on the screen you are looking at
    // reads as broken.
    function toggle(outputName) {
        if (root.open && (!outputName || outputName === root.output))
            root.close();
        else
            root.show(outputName);
    }

    // Whether the mixer belongs on this monitor. An empty output (the probe
    // has not answered) shows it everywhere rather than nowhere.
    function shownOn(name: string): bool {
        return root.open && (root.output === "" || root.output === name);
    }

    property Process outputProbe: Process {
        command: ["synctl", "outputs"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    for (const o of JSON.parse(this.text))
                        if (o.focused) {
                            root.output = o.name;
                            break;
                        }
                } catch (e) {
                    // A mixer on the wrong monitor is recoverable; a shell
                    // that threw on a malformed reply is not.
                }
            }
        }
    }
}
