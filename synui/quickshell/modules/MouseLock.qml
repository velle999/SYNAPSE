import QtQuick
import Quickshell.Io
import "../components"
import ".."

/*
 * The mouse lock — the GUI half of `synctl pointer lock`.
 *
 * Click it and nothing holds the mouse: no game's pointer lock or confine is
 * enforced and game mode stops keeping the cursor on the game's screen, with
 * the game still focused. That is the case Alt-Tab cannot cover: a game left
 * running (a controller in hand, or paused) while the mouse goes to a browser
 * on another screen. Click again and the same lock holds again; the game does
 * not have to ask for it twice (constraints_set_lock() in constraints.c).
 *
 * ⚠ SHOWN ONLY WHEN SOMETHING CAN HOLD THE MOUSE: game mode engaged, a client
 * with a pointer constraint on file, or the lock already off. A permanent
 * mouse on the bar would be a switch for nothing on every desktop without a
 * game open. Off stays visible on purpose, so it can always be turned back on.
 *
 * ⚠ THE COMPOSITOR OWNS THE STATE. This polls `synctl pointer` and runs
 * `synctl pointer lock toggle`; it never remembers a value of its own, so the
 * CLI, every monitor's bar and a restart (which is always on) agree.
 */
BarModule {
    id: root

    property bool lockOn: true
    property bool relevant: false

    moduleVisible: root.relevant || !root.lockOn

    icon: root.lockOn ? Icons.mouseLock : Icons.mouseFree
    iconColor: root.lockOn ? root.pal.glyph : root.pal.red
    active: !root.lockOn

    tooltipText: root.lockOn
        ? I18n.tr("Mouse lock on: a game can hold the mouse") + "\n"
          + I18n.tr("Click to free the mouse")
        : I18n.tr("Mouse lock off: nothing holds the mouse") + "\n"
          + I18n.tr("Click to lock it again")

    function read(text) {
        try {
            const j = JSON.parse(text)
            root.lockOn = j.lock !== false
            root.relevant = (j.game && j.game.active === true)
                            || (Array.isArray(j.constraints) && j.constraints.length > 0)
        } catch (e) {
            // An older compositor without the lock answers no "lock" key at
            // all, and one that is restarting answers nothing: either way
            // there is no switch to offer.
            root.lockOn = true
            root.relevant = false
        }
    }

    Process {
        id: poll
        command: ["synctl", "pointer"]
        stdout: StdioCollector {
            onStreamFinished: root.read(this.text)
        }
    }

    Process {
        id: toggle
        command: ["synctl", "pointer", "lock", "toggle"]
        stdout: StdioCollector {
            onStreamFinished: {
                try { root.lockOn = JSON.parse(this.text).lock !== false } catch (e) {}
                poll.running = true
            }
        }
    }

    onClicked: {
        toggle.running = false
        toggle.running = true
    }

    Timer {
        interval: 2000
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: poll.running = true
    }
}
