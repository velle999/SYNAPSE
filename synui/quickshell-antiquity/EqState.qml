pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Services.Pipewire

/*
 * EqState.qml — the system equalizer, as the Antiquity shell's mixer sees it.
 *
 * ⚠ A SECOND COPY OF synui/quickshell/EqState.qml, and deliberately: the two
 * shells share no QML module (see SynScrollBar.qml for the same choice). The
 * DSP, eq.state and every decision about what an equalizer is belong to
 * synui-eq(1); the ten-band editor is synui's own panel (src/eq.c). This is a
 * read-only view of that state plus the two verbs the mixer needs — switch it,
 * or open the editor. Read the bar's copy for why `running` comes from the
 * PipeWire graph and not from the file, and why the volume belongs to the
 * device behind the chain rather than to the chain.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 * https://github.com/velle999/SYNAPSE
 */
QtObject {
    id: root

    // synui-eq's NODE_NAME: "effect_input.${SINK_NAME}". The capture side of
    // the filter chain, which is what appears as a sink. Duplicated from the
    // script because there is nothing to ask without spawning it — and if it
    // ever moves, the symptom here is the honest one (the equalizer reads as
    // "not running"), not a wrong number.
    readonly property string chainSink: "effect_input.synui_eq"

    // ── From eq.state ────────────────────────────────────
    // What was last asked for. Not what is happening — see `running`.
    property bool enabled: false
    property string preset: "flat"
    property int preamp: 0

    // ── From the graph ───────────────────────────────────
    // Untracked nodes still report `name`, so this needs no PwObjectTracker of
    // its own; it does need SOMETHING in the process to have opened the
    // connection, which AudioSystem.qml's tracker does from the moment the
    // shell starts. Filter-and-index rather than find(): `values` is what the mixer
    // already filters, so this uses the call that is known to work on it.
    readonly property var chainNode: {
        const m = Pipewire.nodes.values.filter(n => n.name === root.chainSink)
        return m.length > 0 ? m[0] : null
    }
    readonly property bool running: chainNode !== null
    readonly property bool active: running && Pipewire.defaultAudioSink === chainNode

    // One word for the row to print. The three failure shapes are distinct
    // enough to name: nothing is filtering (the chain is gone), or something
    // is filtering but not this desktop's audio (the default moved away).
    readonly property string status: {
        if (!root.enabled) return "off"
        if (!root.running) return I18n.tr("not running")
        if (!root.active)  return I18n.tr("bypassed")
        return "on"
    }
    // True when the state file and the graph disagree, i.e. when the readout is
    // reporting a problem rather than a setting.
    readonly property bool warning: root.enabled && !root.active

    // ── The node that actually owns the volume ───────────
    //
    // NOT chainNode. The chain feeds a real sink, so both would apply their own
    // volume and the signal would be attenuated twice — velle's headset at 29%
    // squared to -64.5 dB, which is silence, reported 2026-08-08 as "turning eq
    // on mutes my music through bluetooth". So synui-eq pins the chain at unity
    // and the DEVICE keeps the level.
    //
    // Which means anything bound to Pipewire.defaultAudioSink for a VOLUME sits
    // at a flat 100% while the equalizer is on and never moves when the keys
    // are pressed. The OSD and the bar's readout bind to this instead.
    //
    // The name comes from synui-volume(1), which reads the live link, and not
    // from eq.state's prev_sink: prev_sink is the device as it was when the
    // equalizer was switched ON. The chain's output is passive, so connecting a
    // headset later moves the audio without the state file changing, and
    // prev_sink would have this reporting the speakers while the sound is in
    // someone's ears.
    property string targetName: ""
    readonly property var targetNode: {
        if (!root.active || root.targetName === "") return null
        const m = Pipewire.nodes.values.filter(n => n.name === root.targetName)
        return m.length > 0 ? m[0] : null
    }

    property Process targetProc: Process {
        command: ["synui-volume", "target"]
        stdout: StdioCollector {
            onStreamFinished: root.targetName = this.text.trim()
        }
    }
    function resolveTarget() {
        if (root.active) targetProc.running = true
        else root.targetName = ""
    }

    // Re-resolve on the two events that can move the target, rather than on a
    // timer: the equalizer coming on or going off, and a device appearing or
    // disappearing (which is what plugging in a headset looks like from here).
    // A poll would spawn a process every tick for a value that changes twice a
    // day.
    property Connections targetConn: Connections {
        target: Pipewire.nodes
        function onValuesChanged() { root.resolveTarget() }
    }
    onActiveChanged: resolveTarget()

    // ── Reading ──────────────────────────────────────────
    // QtObject has no default property, so the watcher is held by a named one —
    // the same shape Theme.qml uses for the palette.
    property FileView stateFile: FileView {
        path: (Quickshell.env("HOME") || "") + "/.config/synui/eq.state"
        watchChanges: true
        // No eq.state is the normal case on a box where the equalizer has never
        // been switched on. A WARN per bar start for an expected miss is how a
        // log becomes something nobody reads.
        printErrors: false
        onFileChanged: reload()
        onLoaded: root.parse(this.text())
        onLoadFailed: {
            root.enabled = false
            root.preset = "flat"
            root.preamp = 0
        }
    }

    // Ask the file again. Called when the mixer opens and after our own spawn
    // lands, because watchChanges cannot watch a path that does not exist yet:
    // the FIRST `synui-eq on` creates eq.state, and inotify has nothing to have
    // been watching. Without this the row would sit at "off" until the next
    // change to a file that by then does exist.
    function refresh() { stateFile.reload() }

    // key=value, one per line, defaults for anything absent — so a state file
    // written before a key existed still loads. Only the three keys the bar
    // shows are taken; the bands are the editor's business.
    function parse(text) {
        let enabled = false, preset = "flat", preamp = 0
        for (const line of (text || "").split("\n")) {
            const i = line.indexOf("=")
            if (i < 0) continue
            const k = line.slice(0, i).trim()
            const v = line.slice(i + 1).trim()
            if (k === "enabled")     enabled = (v === "on")
            else if (k === "preset") preset = v || "flat"
            else if (k === "preamp") preamp = parseInt(v, 10) || 0
        }
        root.enabled = enabled
        root.preset = preset
        root.preamp = preamp
    }

    // ── Acting ───────────────────────────────────────────
    // `toggle`, not `on`/`off`: the script decides from the file it owns, so a
    // stale reading here cannot turn a switch the wrong way. Turning it on
    // takes a moment (the chain has to come up and the streams have to be
    // moved), which is why nothing is assumed about the result — the file and
    // the graph both say when it has happened.
    property Process toggleProc: Process {
        command: ["synui-eq", "toggle"]
        onExited: root.refresh()
    }

    // The ten-band editor is synui's, drawn by the compositor and reachable
    // from Control panel ▸ Sound ▸ Equalizer. Dispatching the same action the
    // keybind takes means there is one editor, not two.
    property Process panelProc: Process {
        command: ["synctl", "dispatch", "equalizer"]
    }

    function toggle() { toggleProc.running = true }
    function openPanel() { panelProc.running = true }
}
