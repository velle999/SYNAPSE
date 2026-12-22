// syn-install-gui — the graphical face of syn-install.
//
// A FORM, and nothing more. Every answer collected here is written to an
// install profile and handed to `syn-install --config`, which is the same
// script the text installer runs and the only thing in SynapseOS that knows
// how to partition a disk. Nothing in this file runs parted, pacstrap or
// mkfs, and nothing in it decides whether a disk is safe to erase — that
// answer arrives as records from `syn-install --list-disks`.
//
// The rule is the one synfiles, synpkg and syn-disks are built on: the tool
// does the work and prints records, the window only renders them. It matters
// more here than anywhere else in the system, because the alternative is two
// implementations of the partition rules, and the second one would be the
// copy with no test suite behind it.
//
// ── The one rule for the profile ───────────────────────────────────────────
//
// A key this form omits is a question syn-install ASKS — on a terminal nobody
// is looking at, because the window is in front of it. So every key a run can
// reach has to be written, and the keys that answer nothing must NOT be
// (syn-install reports unused keys at the end, and that report is how a
// typo in a hand-written profile gets caught; filling it with noise from here
// would blunt it). See buildConfig(), where each conditional says which
// question it is answering.
//
// SynapseOS Project
// SPDX-License-Identifier: GPL-2.0-or-later

// No `pragma ComponentBehavior: Bound` here, though qmllint suggests it for
// every `root.` reached from inside a component. It also stops a delegate
// seeing `index` and `modelData` unless each is redeclared as a required
// property — so the pragma trades a class of lint warning for a class of
// runtime breakage, in the delegates. syn-disks carries the same warnings for
// the same reason.
//
// The two remaining warnings are Process.exited's QProcess::ExitStatus
// parameter, which QML cannot resolve. synpkg.qml has exactly the same pair.
// They are why the handlers below take no parameters — see the note there.

import QtQuick
import Quickshell
import Quickshell.Io
import QtQuick.Controls

FloatingWindow {
    id: root

    title: root.t("Install SynapseOS")
    implicitWidth: 900
    implicitHeight: 640
    // Below this the two-column summary and the disk rows stop fitting, and a
    // layout with no floor does not degrade — it paints over itself.
    minimumSize: Qt.size(760, 560)

    // ShellRoot outlives its window: without this, quickshell stays alive with
    // nothing on screen and every later launch exits 0 having drawn nothing.
    onClosed: Qt.quit()

    // Which way the window reads. Used by the layout below; see the comment on
    // LayoutMirroring there.
    readonly property bool rtl: {
        const code = String(root.aLocale).split(/[_.@-]/)[0].toLowerCase()
        return code === "ar" || code === "he" || code === "fa" || code === "ur"
    }


    // Every checkbox starts at its Standard value, which is what aPreset starts
    // at. Without this `picks` is an empty object, every row draws unticked, and
    // a Custom install that nobody touched would write "no" to all of them.
    Component.onCompleted: root.applyPresetPicks(root.aPreset)

    // Set the moment anything on the desktop page is clicked, and never unset.
    // Until then aDesktop is a DEFAULT rather than an answer, and the handler
    // below is free to keep moving it; afterwards it is the user's and only the
    // contradiction is worth overriding.
    property bool aDesktopChosen: false

    /*
     * Keep the desktop and the compositor checkbox agreeing.
     *
     * Deselecting the compositor while SynapseUI is the chosen desktop leaves
     * two answers that contradict each other, and the script refuses the pair
     * by name — better here than twenty minutes into an install.
     *
     * ⚠ THIS USED TO BE ONE-WAY, and one-way is a trapdoor. It moved synui→tty
     * when comp_synui went off and had nothing to say when it came back on, so
     * unticking the compositor and immediately re-ticking it left the desktop
     * on "None (headless)" — with the SynapseUI row enabled and unchecked, as
     * though headless were the default. Nothing said it had moved.
     *
     * So: while the user has not touched the page, the desktop simply FOLLOWS
     * what is available, which lands on synui in every preset because
     * comp_synui is std/full/min alike. Once they have chosen, only the
     * contradiction overrides them.
     */
    onPicksChanged: {
        if (!aDesktopChosen) {
            aDesktop = pickOn("comp_synui") ? "synui" : "tty"
            return
        }
        if (aDesktop === "synui" && !pickOn("comp_synui")) aDesktop = "tty"
    }

    readonly property string bin: Quickshell.env("SYN_INSTALL_BIN") || "syn-install"

    // ── The window's own words ──────────────────────────────────────────────
    //
    // ⛔ NOT qsTr(). quickshell installs no QTranslator and has no way to reach
    // one, so qsTr() compiles, returns its own argument, and translates nothing
    // — in every language, forever, while reading in a diff exactly like a
    // marked string. The bar learned this the expensive way; see
    // synui/quickshell/I18n.qml.
    //
    // ⚠ THE KEY IS THE ENGLISH SENTENCE, exactly as in syn-install.sh's own
    // catalogs — because they ARE those catalogs. `syn-install --strings`
    // prints the loaded one as `english<TAB>translation` records; a sentence
    // with no entry prints the English written here, which is the right
    // failure and the reason a half-finished language is still a usable window.
    //
    // ⚠ THE FILE IS READ BLOCKING, and syn-install-gui.sh writes it before
    // quickshell starts. Read asynchronously, the window would paint English
    // and repaint into Japanese a frame later, which is worse than either.
    property var strings: ({})

    // t(english) — the translation, or the English.
    //
    // ⚠ READS root.strings, WHICH IS WHAT MAKES IT A BINDING. Every call site
    // is inside a property binding, so QML records this property access and
    // re-evaluates the lot when the map is replaced — which is how picking a
    // language in the form below re-translates the window in place, with no
    // reload and no list of things to remember to update.
    // ⚠ THE LOOKUP HAS ITS OWN NAME, and tf() calls THAT rather than t().
    // tools/gui-strings.py reads every `root.t(` in this file as a sentence to
    // be translated, so `root.t(s)` inside tf() would be reported as a marked
    // string whose argument is a variable — the one failure this scheme has,
    // raised against the one call site that is not a failure.
    function lookup(s) {
        const v = root.strings[s]
        return v === undefined ? s : v
    }

    function t(s) { return root.lookup(s) }

    // tf(english, …) — a sentence with something in it. The English is still
    // the key; `%1`, `%2` … are replaced after the lookup, so a translation may
    // put them in any order its grammar needs.
    function tf(s) {
        let out = root.lookup(s)
        for (let i = 1; i < arguments.length; i++)
            out = out.replace("%" + i, arguments[i])
        return out
    }

    // The records, parsed once per catalog.
    //
    // ⚠ `\n` AND `\t` ARE ESCAPED IN BOTH COLUMNS — a third of these strings
    // are multi-line and the record separator is a newline. print_strings()
    // writes them escaped and this is the other half of that convention.
    function parseStrings(text) {
        const m = ({})
        for (const line of text.split("\n")) {
            if (!line) continue
            const tab = line.indexOf("\t")
            if (tab < 0) continue
            const k = line.slice(0, tab).replace(/\\n/g, "\n").replace(/\\t/g, "\t")
            const v = line.slice(tab + 1).replace(/\\n/g, "\n").replace(/\\t/g, "\t")
            if (k && v) m[k] = v
        }
        return m
    }

    FileView {
        // Absent on every path but the launcher's — a window started by hand,
        // or an English desktop, where no catalog was dumped. English is what
        // that means and it is already in the source.
        path: Quickshell.env("SYN_INSTALL_STRINGS") || ""
        blockLoading: true
        printErrors: false
        onLoaded: root.strings = root.parseStrings(this.text())
        onLoadFailed: root.strings = ({})
    }

    /*
     * …and again when the language is CHANGED in the form.
     *
     * The window is the only installer that can draw Japanese, Chinese, Korean,
     * Arabic or Hindi at all — a Linux VT cannot (512 glyphs, no shaper), which
     * is why the text installer keeps English prose for those five. So a person
     * whose language was not the one the image booted in picks it HERE, and the
     * window has to answer in it; sending them back to reboot with `lang=` to
     * see their own language would be the whole feature missing.
     *
     * ⚠ EMPTY OUTPUT IS A COMPLETE ANSWER — English, or a language with no
     * catalog — so the map is replaced either way rather than left holding the
     * previous language's words.
     */
    Process {
        id: stringsProbe
        // ⛔ THE COMMAND IS ASSIGNED, NOT BOUND. It was
        // `command: [root.bin, "--strings", root.aLocale]`, and the handler
        // below starts the process from the SAME property change — so the
        // process was launched with whatever `command` still held, which is the
        // PREVIOUS locale. On the path this exists for that previous value is
        // the startup default, en_US.UTF-8, and English prints zero records: a
        // live image, which always has a boot-language answer, opened the
        // window in the chosen language and then wiped it back to English a
        // moment later. Nothing warned; the dump was correct and the reader was
        // correct. Assigning it here removes the ordering question.
        stdout: StdioCollector {
            id: stringsOut
            onStreamFinished: root.strings = root.parseStrings(stringsOut.text)
        }
    }
    onALocaleChanged: {
        if (!root.aLocale) return
        // ⛔ A `running = true` ON AN ALREADY-RUNNING Process IS A SILENT NO-OP
        // in quickshell — the second language picked in quick succession would
        // simply never load. Stop first.
        stringsProbe.running = false
        stringsProbe.command = [root.bin, "--strings", root.aLocale]
        stringsProbe.running = true
    }
    // Where the profile is written. /run is a tmpfs, which is the point: it
    // holds a password until the install reads it and never reaches a disk.
    readonly property string confPath: Quickshell.env("SYN_INSTALL_CONF") || "/run/synapseos/install.conf"

    // ── Theme ───────────────────────────────────────────────────────────────
    //
    // Same source and shape as syn-disks, synfiles and the bar, so a theme
    // switch moves all of them together. The live session may have no
    // theme.json at all, so every colour below has a literal fallback.
    property var p: ({})
    readonly property bool isLight: p.scheme === "light"

    FileView {
        path: (Quickshell.env("HOME") || "/root") + "/.config/synui/theme.json"
        watchChanges: true
        onFileChanged: reload()
        onLoaded: { try { root.p = JSON.parse(this.text()) } catch (e) { root.p = ({}) } }
        onLoadFailed: root.p = ({})
    }

    // ── …and the colour the WALLPAPER offers ────────────────────────────────
    //
    // synui measures a small palette off the wallpaper and publishes it here;
    // the bar reads this same file, in synui's quickshell/Theme.qml. This
    // window read theme.json alone, so on a desktop with the wallpaper accent
    // switched on the bar went the colour of the picture and every app window
    // beside it stayed the preset's — the half-applied feature 387 fixed
    // inside the bar, one process further out.
    //
    // A file and not the bar's Theme singleton: that singleton lives in synui's
    // package and this is a different one, and an import across the two breaks
    // the moment either is installed alone. The contract is the file, exactly
    // as it already is for theme.json.
    //
    // ⚠ `ok` AND `use` BOTH HAVE TO HOLD. `ok` is the PICTURE's answer — a
    // greyscale wallpaper has no hue to offer. `use` is the SETTING (Control
    // panel ▸ Appearance ▸ Wallpaper accent, where auto means Prism and nothing
    // else) and synui writes the file whichever way it is set. Reading the
    // colour without checking it is how the bar came to wear the wallpaper on
    // themes that never asked for it (386).
    //
    // Missing, unreadable, or refused all come out as the empty string, which
    // falls through to the theme's own accent below — the same answer as a
    // desktop that has never measured one, or a synui too old to write the
    // file. None of those needs telling apart here.
    //
    // ⚠ NOT `paletteFile`. That name is theme.json's reader in some of these
    // windows, and QML answers a duplicate property by refusing to load the
    // TYPE, naming a line that is not this one.
    property string wpAccent: ""

    property FileView wpPaletteFile: FileView {
        path: (Quickshell.env("HOME") || "/root") + "/.config/synui/palette.state"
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

    function themed(key, fallback) {
        const c = root.p[key]
        if (c === undefined || c === null) return fallback
        if (typeof c === "string") return c
        // synui writes {r,g,b} floats in 0..1.
        if (c.r !== undefined) return Qt.rgba(c.r, c.g, c.b, c.a === undefined ? 1 : c.a)
        return fallback
    }

    // ── Legibility ──────────────────────────────────────────────────────────
    //
    // The contrast corrector synfiles, synpkg, syn-disks and the bar all carry.
    // It is here for the WALLPAPER accent alone — see cAccent below for why the
    // theme's own accent is deliberately not put through it.
    function lum(c) {
        function ch(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
        return 0.2126 * ch(c.r) + 0.7152 * ch(c.g) + 0.0722 * ch(c.b)
    }
    function contrast(a, b) {
        const la = lum(a), lb = lum(b)
        return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
    }
    function readable(c, on, want) {
        if (contrast(c, on) >= want) return c
        const up = lum(on) <= 0.18
        let out = c
        for (let i = 0; i < 16; i++) {
            out = up ? Qt.lighter(out, 1.25) : Qt.darker(out, 1.25)
            if (contrast(out, on) >= want) return out
        }
        return up ? "#ffffff" : "#000000"
    }

    readonly property color cBg:     themed("bg",     isLight ? "#f2f4f7" : "#12151a")
    readonly property color cPanel:  themed("panel",  isLight ? "#ffffff" : "#1a1f27")
    readonly property color cText:   themed("fg",     isLight ? "#12151a" : "#e6ecf3")
    readonly property color cDim:    themed("dim",    isLight ? "#5a6472" : "#8b97a8")
    // ⚠ THE CORRECTOR RUNS ON THE MEASURED COLOUR ONLY, and the asymmetry is
    // the point: a theme's accent was chosen by a person against these exact
    // surfaces, and a hue lifted off a photograph was not. Putting the preset
    // through it as well would re-tint windows this change is not about.
    readonly property color cAccent: root.wpAccent !== ""
                                     ? readable(Qt.color(root.wpAccent), cPanel, 4.5)
                                     : themed("accent", "#33ccff")
    readonly property color cWarn:   themed("warn",   "#ffb454")
    readonly property color cErr:    themed("error",  "#ff5c66")
    readonly property color cLine:   isLight ? "#d3d9e0" : "#2a323d"

    /*
     * ⛔ A VIEW THAT SCROLLS SHOWS THAT IT SCROLLS. Without a bar there is
     * nothing on screen saying there is anything past the edge of the view,
     * nothing saying how much, and no way to cross a long list in one gesture.
     * velle, 2026-08-28: "you keep making windows without scrollbars and thats
     * dumb."
     *
     * ⚠ VISIBLE AT REST, which is why this exists rather than a bare ScrollBar:
     * Qt's default fades the handle out unless `active` — true while the view
     * moves or the bar is hovered, and false in exactly the state where
     * somebody is deciding whether there is more to see.
     *
     * ⚠ AsNeeded, so a view shorter than its window draws no furniture.
     *
     * ⚠ ORIENTATION-AWARE: attached as `ScrollBar.horizontal` it has to be
     * short and wide, not a vertical handle lying on its side.
     *
     * ⚠ INLINE, because this app carries its own palette — as every window here
     * does — and a scrollbar belongs with the colours it is drawn against.
     * There is no QML module shared across these packages to put it in.
     * Pinned by preflight's `scrollbar` gate.
     */
    component SynScrollBar: ScrollBar {
        id: sb
        readonly property bool vert: sb.orientation === Qt.Vertical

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
        padding: 2
        implicitWidth:  sb.vert ? 11 : 48
        implicitHeight: sb.vert ? 48 : 11

        contentItem: Rectangle {
            implicitWidth:  sb.vert ? 7 : 32
            implicitHeight: sb.vert ? 32 : 7
            radius: Math.min(width, height) / 2
            color: sb.pressed ? root.cAccent : sb.hovered ? root.cText : root.cDim
            opacity: sb.pressed || sb.hovered ? 1.0 : 0.5
            Behavior on color   { ColorAnimation  { duration: 90 } }
            Behavior on opacity { NumberAnimation { duration: 90 } }
        }

        background: Rectangle {
            radius: Math.min(width, height) / 2
            color: Qt.rgba(root.cText.r, root.cText.g, root.cText.b, 0.08)
            opacity: sb.hovered || sb.pressed ? 1.0 : 0.0
            Behavior on opacity { NumberAnimation { duration: 120 } }
        }
    }

    color: cBg

    // ── The answers ─────────────────────────────────────────────────────────
    //
    // Defaults match the text installer's defaults exactly. Where they drift
    // the two installers become two products, and the one people compare
    // against is whichever they used first.
    property string aDisk: ""
    property string aMode: "erase"          // erase | alongside
    property string aFs: "ext4"
    property string aBoot: "grub"
    property bool   aSnapshots: false
    property bool   aEncrypt: false
    property string aLuks: ""
    property string aPreset: "standard"
    property string aModel: "mistral-7b"
    // ── Custom, and why every one of these has a default ────────────────────
    //
    // Custom is the text installer's fourth preset. Every question it asks has
    // to be written by this window, because a key left out is a question asked
    // at a terminal nobody is looking at — the install stops on a prompt behind
    // the window with nothing on screen saying why. So these ARE the answers,
    // and their defaults are Standard's, exactly as the script's are.
    property bool aBluetooth: true
    property bool aPrinting: true
    property bool aWine: true
    property bool aPhone: true
    property bool aSteam: false
    property bool aBlackarch: true
    property bool aNix: false

    // ── The checkbox pages ──────────────────────────────────────────────────
    //
    // A TABLE, not seventy hand-written Check blocks, and it mirrors
    // SEL_COMPONENTS / SEL_SW_* in syn-install.sh row for row: same keys, same
    // order, same std/full defaults, same `min` column. The window renders it
    // and buildConfig() walks it, so adding a package here is one line in each
    // of two files instead of five places in this one.
    //
    // `min` means "a Minimal install keeps it" — the script's `core` group.
    // Nothing in the sw groups is ever min.
    readonly property var packGroups: [
        { title: root.t("SynapseOS packages"),
          note: root.t("Everything the system is made of. What you cannot drop is what "
              + "something else you kept depends on — those are turned back on "
              + "and named before anything is installed."),
          rows: [
            { key: "comp_synui",       std: 1, full: 1, min: 1, label: root.t("SYNAPSE UI — the Wayland desktop") },
            { key: "comp_synapd",      std: 1, full: 1, min: 1, label: root.t("synapd — the local AI daemon") },
            { key: "comp_synsh",       std: 1, full: 1, min: 1, label: root.t("synsh — the AI-native shell") },
            { key: "comp_synguard",    std: 1, full: 1, min: 1, label: root.t("synguard + kernel module") },
            { key: "comp_synnet",      std: 1, full: 1, min: 1, label: root.t("synnet — network policy") },
            { key: "comp_synpkg",      std: 1, full: 1, min: 1, label: root.t("Software — the package manager") },
            { key: "comp_synfiles",    std: 1, full: 1, min: 1, label: root.t("Files — the file manager") },
            { key: "comp_syntty",      std: 1, full: 1, min: 1, label: root.t("Terminal (synui depends on it)") },
            { key: "comp_synsettings", std: 1, full: 1, min: 1, label: root.t("Settings") },
            { key: "comp_syndisks",    std: 1, full: 1, min: 1, label: root.t("Disks") },
            { key: "comp_synedit",     std: 1, full: 1, min: 1, label: root.t("Editor") },
            { key: "comp_syncal",      std: 1, full: 1, min: 1, label: root.t("Calendar") },
            { key: "comp_synvault",    std: 1, full: 1, min: 1, label: root.t("File Vault — a locked folder") },
            { key: "comp_synclean",    std: 1, full: 1, min: 1, label: root.t("Disk Cleanup — caches, and secure delete") },
            { key: "comp_synscan",     std: 1, full: 1, min: 1, label: root.t("Malware Scan — a weekly ClamAV sweep") },
            { key: "comp_synupdate",   std: 1, full: 1, min: 1, label: root.t("syn-update — how fixes arrive") },
            { key: "comp_syn",         std: 1, full: 1, min: 1, label: root.t("syn — the top-level CLI") },
            { key: "comp_synmodel",    std: 1, full: 1, min: 1, label: root.t("syn-model — fetch AI models") },
            { key: "comp_synfirstboot", std: 1, full: 1, min: 1, label: root.t("syn-firstboot") },
            { key: "comp_synconfine",  std: 1, full: 1, min: 1, label: root.t("syn-confine — the sandbox") },
            { key: "comp_fetch",       std: 1, full: 1, min: 1, label: root.t("fetch — the About OS readout") },
            { key: "comp_arcade",      std: 1, full: 1, min: 0, label: root.t("Arcade — overlay, pads, big screen") },
            { key: "comp_mouse",       std: 1, full: 1, min: 0, label: root.t("Mouse Buttons — rebind a gaming mouse, per game") },
            { key: "comp_cliamp",      std: 1, full: 1, min: 0, label: root.t("cliamp — the music player") },
            { key: "comp_synplay",     std: 1, full: 1, min: 0, label: root.t("Player — playlists, shuffle and history, on mpv") },
            { key: "comp_synstudio",   std: 1, full: 1, min: 0, label: root.t("Studio — photo darkroom and video") },
            { key: "comp_gfn",         std: 1, full: 1, min: 0, label: root.t("GeForce NOW — cloud gaming in a browser") },
            { key: "comp_remote",      std: 1, full: 1, min: 0, label: root.t("Remote desktop — reach this machine from another") },
            { key: "comp_arsenal",     std: 1, full: 1, min: 0, label: root.t("Arsenal — BlackArch browser") },
            { key: "comp_voice",       std: 1, full: 1, min: 0, label: root.t("Speech engine — dictation and voice (~900 MB)") },
            { key: "comp_chibi",       std: 1, full: 1, min: 0, label: root.t("Chibi — voice companion") },
            { key: "comp_vibe",        std: 1, full: 1, min: 0, label: root.t("Vibe — AI coding assistant") },
            { key: "comp_wpengine",    std: 1, full: 1, min: 0, label: root.t("Animated wallpapers (~317 MB)") },
            { key: "comp_nexus",       std: 0, full: 1, min: 0, label: root.t("Nexus Chat (pulls in Firefox)") },
            { key: "comp_tepris",      std: 0, full: 1, min: 0, label: root.t("TEPRIS (pulls in Firefox)") }
          ] },
        { title: root.t("Web and communication"),
          note: root.t("None of this is ours; every name is in the Arch repositories. "
              + "Firefox is on by default because an installed SynapseOS used to "
              + "arrive with no browser at all."),
          rows: [
            { key: "sw_firefox",     std: 1, full: 1, min: 0, label: root.t("Firefox") },
            { key: "sw_chromium",    std: 0, full: 0, min: 0, label: root.t("Chromium") },
            { key: "sw_vivaldi",     std: 0, full: 0, min: 0, label: root.t("Vivaldi") },
            { key: "sw_thunderbird", std: 0, full: 1, min: 0, label: root.t("Thunderbird — mail") },
            { key: "sw_discord",     std: 0, full: 0, min: 0, label: root.t("Discord") },
            { key: "sw_telegram",    std: 0, full: 0, min: 0, label: root.t("Telegram") },
            { key: "sw_signal",      std: 0, full: 0, min: 0, label: root.t("Signal") },
            { key: "sw_keepassxc",   std: 0, full: 1, min: 0, label: root.t("KeePassXC — passwords") },
            { key: "sw_qbittorrent", std: 0, full: 0, min: 0, label: root.t("qBittorrent") },
            { key: "sw_syncthing",   std: 0, full: 0, min: 0, label: root.t("Syncthing — file sync") },
            // Flatpak, not pacman — see the `flat` group in syn-install.sh.
            { key: "sw_localsend",   std: 0, full: 1, min: 0, label: root.t("LocalSend — send to phone (Flatpak)") }
          ] },
        { title: root.t("Audio and video"), note: "",
          rows: [
            { key: "sw_vlc",       std: 0, full: 1, min: 0, label: root.t("VLC") },
            // ⚠ STANDARD, and it is not about mpv being a nice player: big
            // screen mode's disc tile is gated on it, so a machine with a
            // Blu-ray in the drive and no mpv shows nothing at all. See the
            // same row in syn-install.sh — the two tables must agree.
            { key: "sw_mpv",       std: 1, full: 1, min: 0, label: root.t("mpv") },
            { key: "sw_obs",       std: 0, full: 0, min: 0, label: root.t("OBS Studio") },
            { key: "sw_audacity",  std: 0, full: 0, min: 0, label: root.t("Audacity") },
            { key: "sw_kdenlive",  std: 0, full: 0, min: 0, label: root.t("Kdenlive") },
            { key: "sw_handbrake", std: 0, full: 0, min: 0, label: root.t("HandBrake") },
            { key: "sw_spotify",   std: 0, full: 0, min: 0, label: root.t("Spotify") }
          ] },
        { title: root.t("Office and graphics"), note: "",
          rows: [
            { key: "sw_libreoffice", std: 0, full: 1, min: 0, label: root.t("LibreOffice") },
            { key: "sw_gimp",        std: 0, full: 1, min: 0, label: root.t("GIMP") },
            { key: "sw_inkscape",    std: 0, full: 0, min: 0, label: root.t("Inkscape") },
            { key: "sw_krita",       std: 0, full: 0, min: 0, label: root.t("Krita") },
            { key: "sw_blender",     std: 0, full: 0, min: 0, label: root.t("Blender") },
            { key: "sw_calibre",     std: 0, full: 0, min: 0, label: root.t("Calibre") }
          ] },
        { title: root.t("Development and admin"), note: "",
          rows: [
            { key: "sw_code",        std: 0, full: 0, min: 0, label: root.t("VS Code (OSS build)") },
            { key: "sw_neovim",      std: 0, full: 0, min: 0, label: root.t("Neovim") },
            { key: "sw_gitlfs",      std: 0, full: 0, min: 0, label: root.t("git-lfs") },
            { key: "sw_docker",      std: 0, full: 0, min: 0, label: root.t("Docker") },
            { key: "sw_virtmanager", std: 0, full: 0, min: 0, label: root.t("virt-manager") },
            { key: "sw_gparted",     std: 0, full: 0, min: 0, label: root.t("GParted") },
            { key: "sw_btop",        std: 0, full: 1, min: 0, label: root.t("btop") },
            { key: "sw_filezilla",   std: 0, full: 0, min: 0, label: root.t("FileZilla") },
            { key: "sw_remmina",     std: 0, full: 0, min: 0, label: root.t("Remmina") },
            { key: "sw_archivers",   std: 0, full: 1, min: 0, label: root.t("7zip + unrar") }
          ] },
        { title: root.t("Games, launchers and helpers"),
          note: root.t("Steam is in the options below rather than here: it is the only "
              + "one that turns on a second architecture and a third repository."),
          rows: [
            { key: "sw_lutris",       std: 0, full: 0, min: 0, label: root.t("Lutris") },
            { key: "sw_prism",        std: 0, full: 0, min: 0, label: root.t("Prism — Minecraft") },
            { key: "sw_retroarch",    std: 0, full: 0, min: 0, label: root.t("RetroArch") },
            { key: "sw_dolphinemu",   std: 0, full: 0, min: 0, label: root.t("Dolphin — GameCube/Wii") },
            { key: "sw_ppsspp",       std: 0, full: 0, min: 0, label: root.t("PPSSPP — PSP") },
            { key: "sw_scummvm",      std: 0, full: 0, min: 0, label: root.t("ScummVM") },
            { key: "sw_pinball",      std: 0, full: 1, min: 0, label: root.t("Space Cadet Pinball (Flatpak)") },
            { key: "sw_dosbox",       std: 0, full: 0, min: 0, label: root.t("DOSBox") },
            { key: "sw_mame",         std: 0, full: 0, min: 0, label: root.t("MAME") },
            { key: "sw_protontricks", std: 0, full: 0, min: 0, label: root.t("Protontricks") },
            { key: "sw_winetricks",   std: 0, full: 0, min: 0, label: root.t("Winetricks") },
            { key: "sw_goverlay",     std: 0, full: 0, min: 0, label: root.t("GOverlay — MangoHud") },
            { key: "sw_antimicrox",   std: 0, full: 0, min: 0, label: root.t("AntiMicroX — pad remap") },
            { key: "sw_openrgb",      std: 0, full: 0, min: 0, label: root.t("OpenRGB") },
            { key: "sw_corectrl",     std: 0, full: 0, min: 0, label: root.t("CoreCtrl") }
          ] }
    ]

    // key -> bool, for every row above.
    //
    // ⚠ NEVER mutate this in place. Assigning to a property of the SAME object
    // changes nothing QML can see — no binding re-evaluates, so the tick does
    // not move and the answer written at the end is whatever the object started
    // as. setPick() copies, edits the copy, and assigns.
    property var picks: ({})

    function setPick(k, v) {
        const p = Object.assign({}, root.picks)
        p[k] = v
        root.picks = p
    }
    function pickOn(k) { return root.picks[k] === true }

    // Fill every row from the preset's column — the same three columns
    // sel_reset() reads in the script, so the window and the terminal cannot
    // disagree about what Standard means.
    function applyPresetPicks(preset) {
        const p = {}
        for (let g = 0; g < root.packGroups.length; g++) {
            const rows = root.packGroups[g].rows
            for (let i = 0; i < rows.length; i++) {
                const r = rows[i]
                p[r.key] = (preset === "full" ? r.full
                          : preset === "minimal" ? r.min
                          : r.std) === 1
            }
        }
        root.picks = p
    }

    // The dependencies the script re-ticks in sel_resolve_deps(). Mirrored here
    // so the window agrees with the machine BEFORE the summary rather than
    // after: this is the list of hard `depends=` in our own PKGBUILDs.
    //   need : because
    readonly property var packDeps: [
        ["comp_syntty",     "comp_synui"],
        ["comp_synapd",     "comp_synnet"],
        ["comp_synapd",     "comp_vibe"],
        ["comp_synconfine", "comp_vibe"],
        ["comp_voice",      "comp_chibi"],
        ["comp_synmodel",   "comp_synfirstboot"]
    ]
    function forcedOn(key) {
        for (let i = 0; i < root.packDeps.length; i++)
            if (root.packDeps[i][0] === key && root.pickOn(root.packDeps[i][1])) return true
        if (key === "comp_synmodel" && root.aPreset !== "minimal" && root.aModel !== "none") return true
        return false
    }
    property string aUser: "syn"
    property string aFullname: ""
    property string aPass: ""
    property string aPass2: ""
    property string aDesktop: "synui"
    property string aLocale: "en_US.UTF-8"
    property string aKeymap: "us"
    property string aXkb: "us"
    property string aTz: "UTC"
    property bool   aGpuInference: true

    // The label of the language row these came from, and the font pack it named.
    // aLangKnown is what says the pair is trustworthy: a language picked off the
    // list carries its own font pack (an empty one is a real answer — Latin
    // needs nothing beyond noto-fonts), while a locale typed by hand carries no
    // idea of what script it is, so the key is left out and syn-install falls
    // back to the widest cover it has.
    property string aLangLabel: "English (US)"
    property string aFonts: ""
    property bool   aLangKnown: true

    // Facts discovered about the machine, not chosen.
    property bool   hasNvidia: false
    property string release: ""

    property int page: 0
    // ⚠ MARKED, AND THEREFORE A BINDING. This is the rail across the top of the
    // window — the seven words a person reads first — and as a plain array of
    // literals it stayed English in all thirteen languages while the page under
    // it was translated. Reading root.t() here is what re-evaluates the list
    // when the language is picked on the Region page.
    readonly property var pageNames: [root.t("Welcome"), root.t("Disk"),
                                      root.t("Software"), root.t("Account"),
                                      root.t("Region"), root.t("Summary"),
                                      root.t("Install")]

    // ── Disk records ────────────────────────────────────────────────────────
    //
    // dev, bytes, size, model, live, usable, reason — straight from
    // `syn-install --list-disks`. `live` marks the installer's own media and
    // `usable` is that plus the minimum size; both are decided there, not here.
    property var disks: []

    // …and `reason` is a TOKEN, drawn here. It used to be English prose on the
    // wire, which no window can translate — see list_disks(). Anything
    // unrecognised is printed as it arrived, so an older syn-install still says
    // something rather than nothing.
    function diskReason(r) {
        if (r === "live") return root.t("the installer's own media")
        if (r.indexOf("small:") === 0) {
            const p = r.split(":")
            return root.tf("%1 GiB — SynapseOS needs at least %2 GiB", p[1], p[2])
        }
        return r
    }

    Process {
        id: diskProc
        command: [root.bin, "--list-disks"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                const out = []
                for (const line of this.text.split("\n")) {
                    if (!line.trim()) continue
                    const f = line.split("\t")
                    if (f.length < 6) continue
                    out.push({
                        dev: f[0], bytes: parseInt(f[1]) || 0, size: f[2],
                        model: f[3], live: f[4] === "1", usable: f[5] === "1",
                        reason: f.length > 6 ? f[6] : ""
                    })
                }
                root.disks = out
                // Preselect the first disk that can actually be installed to,
                // never merely the first one: on a live USB the first row is
                // very often the stick itself.
                for (const d of out) { if (d.usable) { root.aDisk = d.dev; break } }
            }
        }
    }

    // ── Does it fit ─────────────────────────────────────────────────────────
    //
    // `syn-install --space-needed` answers from the same table the text
    // installer warns from. Asked each time the summary opens, because any page
    // before it can change the answer. Empty strings mean the script could not
    // tell, and then nothing is said.
    property string spaceNeed: ""
    property string spaceHave: ""
    property bool   spaceShort: false

    function spaceArgs() {
        const L = ["disk=" + aDisk, "install_mode=" + aMode, "preset=" + aPreset,
                   "ai_model=" + aModel, "desktop=" + aDesktop,
                   "gpu_inference=" + (aGpuInference ? "yes" : "no")]
        if (aPreset === "custom") {
            for (let g = 0; g < packGroups.length; g++) {
                const rows = packGroups[g].rows
                for (let i = 0; i < rows.length; i++)
                    L.push(rows[i].key + "=" + yn(pickOn(rows[i].key) || forcedOn(rows[i].key)))
            }
            L.push("want_bluetooth=" + yn(aBluetooth), "want_printing=" + yn(aPrinting),
                   "want_wine=" + yn(aWine), "want_phone=" + yn(aPhone),
                   "want_steam=" + yn(aSteam), "want_nix=" + yn(aNix))
        }
        return L
    }

    onPageChanged: {
        if (page !== 5) return
        spaceNeed = ""; spaceHave = ""; spaceShort = false
        spaceProc.running = false
        spaceProc.command = [root.bin, "--space-needed"].concat(spaceArgs())
        spaceProc.running = true
    }

    Process {
        id: spaceProc
        running: false
        stdout: StdioCollector {
            onStreamFinished: {
                const f = this.text.trim().split("\t")
                if (f.length < 3) return
                root.spaceNeed = f[0]; root.spaceHave = f[1]
                root.spaceShort = f[2] === "1"
            }
        }
    }

    // ── Region records ──────────────────────────────────────────────────────
    //
    // Four lists, all of them printed by syn-install for the same reason the
    // disks are: the answers are a locale table with a font column, and two
    // keyboard namespaces that disagree, and a second copy of any of that here
    // would be the copy no test suite reads. `--list-keymaps` and
    // `--list-xkb-layouts` report what THIS image can actually resolve, which is
    // the check the install makes on the answer anyway.
    //
    // Each list may come back empty — an image without xkeyboard-config, say.
    // That is not an error: the picker still opens, and the filter box is a text
    // field, so a name can always be typed. Which is the whole point of the
    // sheet: it is a helper for a question that never stops accepting a
    // hand-typed answer.
    property var locales: []
    property var timezones: []
    property var keymaps: []
    property var xkbLayouts: []

    // A tab-separated record list, parsed into {value, label} plus whatever else
    // the record carries. `mk` turns the fields of one line into an option.
    function parseRecords(text, mk, minFields) {
        const out = []
        for (const line of text.split("\n")) {
            if (!line.trim()) continue
            const f = line.split("\t")
            if (f.length < minFields) continue
            out.push(mk(f))
        }
        return out
    }

    Process {
        command: [root.bin, "--list-locales"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: root.locales = root.parseRecords(this.text, f => ({
                // value is the locale: it is what gets written, and what the
                // filter box should match when someone types "en_GB".
                value: f[1], label: f[0],
                keymap: f[2], xkb: f[3], fonts: f.length > 4 ? f[4] : ""
            }), 4)
        }
    }
    /*
     * The language already chosen this boot — by the bootloader's `lang=`, or
     * by the live image's own picker before this window was started.
     *
     * ⚠ WITHOUT THIS THE WINDOW OVERRULES THE BOOT MENU IN SILENCE. It writes
     * a profile, and a profile beats the recorded boot answer on purpose (it is
     * a written instruction about this install) — so a GUI install would carry
     * this window's default, English, however carefully the language was picked
     * thirty seconds earlier. Reading it back is what makes the two agree.
     *
     * Runs after --list-locales for no ordering reason: it sets the answers
     * directly and does not need the list.
     */
    Process {
        command: [root.bin, "--boot-language"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: {
                const f = this.text.split("\n")[0].split("\t")
                if (f.length < 4 || !f[1].trim()) return
                root.aLangLabel = f[0]
                root.aLocale    = f[1]
                root.aKeymap    = f[2]
                root.aXkb       = f[3]
                root.aFonts     = f.length > 4 ? f[4] : ""
                root.aLangKnown = true
            }
        }
    }

    /*
     * ── Connectivity ────────────────────────────────────────────────────────
     *
     * syn-install downloads the base system, so an offline install cannot
     * start. The script has always known that and checks before it touches a
     * disk — but this window did not, and it writes `wifi_picker=no` into the
     * profile (it cannot draw nmtui), which turns the script's patient retry
     * loop into an immediate die(). So being offline meant filling in every
     * page, pressing Install, and watching the window disappear with all of it.
     *
     * The same test the script uses, so the two cannot disagree about what
     * "online" means.
     */
    property bool netOk: false
    property bool netChecked: false     // false until the first probe returns
    property bool netProbing: false

    function netProbe() {
        // ⚠ Assigning running=true to a Process that is ALREADY running is a
        // silent no-op in quickshell, so a Retry pressed while the previous
        // ping is still in flight would do nothing at all and read as a dead
        // button. Refuse instead, and let the in-flight probe report.
        if (netProc.running) return
        root.netProbing = true
        netProc.running = true
    }

    Process {
        id: netProc
        command: ["sh", "-c",
                  "ping -c1 -W3 8.8.8.8 >/dev/null 2>&1 || ping -c1 -W3 1.1.1.1 >/dev/null 2>&1"]
        running: true
        onExited: (code) => {
            root.netOk = (code === 0)
            root.netChecked = true
            root.netProbing = false
        }
    }

    // Hand the user at the machine somewhere to actually fix it. synui owns the
    // network panel on the live session (the same one Super+I opens), so this
    // is the picker the comment in buildConfig() says this window cannot draw —
    // it just belongs to the compositor rather than to us.
    Process { id: netPanel; command: ["synctl", "dispatch", "network"] }
    function netOpenSettings() { if (!netPanel.running) netPanel.running = true }

    Process {
        command: [root.bin, "--list-timezones"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: root.timezones = root.parseRecords(this.text, f => ({
                value: f[0], label: f[1]
            }), 1)
        }
    }
    Process {
        command: [root.bin, "--list-keymaps"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: root.keymaps = root.parseRecords(this.text, f => ({
                value: f[0], label: f.length > 1 ? f[1] : ""
            }), 1)
        }
    }
    Process {
        command: [root.bin, "--list-xkb-layouts"]
        running: true
        stdout: StdioCollector {
            onStreamFinished: root.xkbLayouts = root.parseRecords(this.text, f => ({
                value: f[0], label: f.length > 1 ? f[1] : ""
            }), 1)
        }
    }

    // The description a list gives for a value, for the closed selector's
    // caption. A binding, so it fills in when the list finishes loading rather
    // than staying blank because the window drew first.
    function describe(list, value) {
        for (const o of list) if (o.value === value) return o.label
        return ""
    }
    function withDescription(list, value) {
        const d = describe(list, value)
        if (!d) return value
        // UTC's label in the table is "UTC — no local time", which appended to
        // its own name reads "UTC — UTC — no local time".
        if (d.indexOf(value) === 0) return d
        return value + "  —  " + d
    }

    // The release the ISO says it is. Same source as the text installer's
    // header: /etc/os-release, stamped by archiso/build.sh from iso_version.
    Process {
        id: relProc
        command: ["sh", "-c", ". /etc/os-release 2>/dev/null; [ \"$ID\" = synapseos ] && printf %s \"$VERSION_ID\""]
        running: true
        stdout: StdioCollector { onStreamFinished: root.release = this.text.trim() }
    }

    // gpu_inference is asked ONLY on NVIDIA, so it may only be written on
    // NVIDIA — see the note at the top about not blunting the unused-key
    // report.
    Process {
        id: gpuProc
        command: ["sh", "-c", "lspci 2>/dev/null | grep -qiE 'vga|3d|display' && lspci 2>/dev/null | grep -qi nvidia && echo yes || echo no"]
        running: true
        stdout: StdioCollector { onStreamFinished: root.hasNvidia = this.text.trim() === "yes" }
    }

    // ── Validation ──────────────────────────────────────────────────────────
    //
    // Each page reports why Next is unavailable rather than greying the button
    // out silently. A disabled control with no reason is a bug report.
    function pageProblem(n) {
        // Page 0, before a single question is answered. syn-install cannot run
        // offline at all, so saying so on the FIRST page is the whole point:
        // the alternative is what this used to do — let the form be filled in
        // and fail at the end, which throws the answers away with the window.
        //
        // Only once the probe has actually returned. Blocking Next on a probe
        // that has not finished yet would read as the button being broken on a
        // machine that is perfectly online.
        if (n === 0 && netChecked && !netOk)
            return root.t("No connection. SynapseOS downloads the base system while it installs, "
                        + "so this needs a working network before it can start.")
        if (n === 1) {
            if (!aDisk) return root.t("Choose a disk to install to.")
            if (aEncrypt && aLuks.length < 8)
                return root.t("The encryption passphrase needs at least 8 characters.")
        }
        // The Software page can now produce a machine with no desktop and no
        // terminal on it. That is a supported answer — but not one to arrive at
        // by accident, so it is caught on the page it was made on rather than
        // being discovered on the summary.
        if (n === 2 && aPreset === "custom") {
            if (!pickOn("comp_synpkg") && !pickOn("comp_synui"))
                return root.t("With neither the package manager nor the desktop, this install "
                            + "has no way to add either one back. Keep at least one.")
        }
        if (n === 3) {
            if (!/^[a-z_][a-z0-9_-]*$/.test(aUser))
                return root.t("A username is lower-case letters, digits, - and _, and cannot start with a digit.")
            if (aPass.length < 1) return root.t("Set a password for the account.")
            if (aPass !== aPass2) return root.t("The two passwords do not match.")
        }
        if (n === 4) {
            if (!aLocale.trim()) return root.t("A locale is needed, e.g. en_US.UTF-8.")
            if (!aTz.trim()) return root.t("A timezone is needed, e.g. Europe/Lisbon.")
        }
        return ""
    }

    function selectedDisk() {
        for (const d of disks) if (d.dev === aDisk) return d
        return null
    }

    // ── The picker sheet ────────────────────────────────────────────────────
    //
    // One sheet, driven by pickKey, rather than a dropdown per field. Two
    // reasons, and neither is taste:
    //
    // - The lists are 599 timezones and 252 keymaps. A dropdown that drops is a
    //   list you scroll looking for a name you already know; a sheet with a
    //   filter box is one you type three letters into. The filter is the helper.
    // - A popup anchored under its field has to be positioned, and the body
    //   Rectangle it would live in is `clip: true`. Positioning it means
    //   mapToItem, whose result must not be BOUND (it does not re-evaluate when
    //   an ancestor moves — the panel ends up where the field used to be). A
    //   centred sheet has no geometry to get wrong.
    //
    // pickKey is also the open/closed state: "" is closed. One property, so
    // there is no way for it to be open and pointing at nothing.
    property string pickKey: ""
    property string pickTitle: ""
    property string pickNote: ""
    property string pickCurrent: ""
    property string pickFilter: ""

    // Derived from pickKey rather than handed to openPicker, so the sheet shows
    // the list as it IS and not as it was when the sheet opened. Each list
    // arrives from its own subprocess: a sheet opened with a copy would be empty
    // for whichever query had not answered yet, and would stay empty for as long
    // as it was open.
    readonly property var pickOptions:
          pickKey === "language" ? locales
        : pickKey === "timezone" ? timezones
        : pickKey === "keymap"   ? keymaps
        : pickKey === "xkb"      ? xkbLayouts
        : []

    readonly property var pickFiltered: {
        const f = pickFilter.trim().toLowerCase()
        if (!f) return pickOptions
        const out = []
        for (const o of pickOptions) {
            if (o.value.toLowerCase().indexOf(f) >= 0) { out.push(o); continue }
            if (o.label && o.label.toLowerCase().indexOf(f) >= 0) out.push(o)
        }
        return out
    }

    // Whether the filter text is itself an answer nobody offered. This is the
    // escape hatch the text installer's "Other" is, kept in the same place a
    // search box already is: glibc has 500 locales and this list has fifteen.
    readonly property string pickTyped: {
        const t = pickFilter.trim()
        if (!t) return ""
        for (const o of pickOptions) if (o.value === t) return ""
        return t
    }

    function openPicker(key, title, note, current) {
        pickKey = key; pickTitle = title; pickNote = note
        pickCurrent = current
        pickFilter = ""
    }
    function closePicker() { pickKey = ""; pickFilter = "" }

    // opt is the whole record when a row was picked, and null when the value was
    // typed into the filter box — which is exactly the difference between
    // "picked a language" and "typed a locale", and the reason lang_fonts is
    // written in one case and not the other.
    function applyPick(value, opt) {
        switch (pickKey) {
        case "language":
            aLocale = value
            if (opt) {
                // A language row answers all four questions at once. That is the
                // point of it: the keymap/layout pair is where a hand-typed
                // answer goes wrong, and the four rows where the two namespaces
                // disagree are already right in this table.
                aLangLabel = opt.label; aKeymap = opt.keymap
                aXkb = opt.xkb; aFonts = opt.fonts; aLangKnown = true
            } else {
                aLangLabel = ""; aFonts = ""; aLangKnown = false
            }
            break
        case "timezone": aTz = value; break
        case "keymap":   aKeymap = value; break
        case "xkb":      aXkb = value; break
        }
        closePicker()
    }

    // ── The profile ─────────────────────────────────────────────────────────
    //
    // key=value lines, the format syn-install's config_load reads directly.
    // Read the header note before adding a key: every one here has to be a
    // question this run will actually reach.
    // The installer's y/n vocabulary. `answer` maps yes->y and no->n, so these
    // are the words a hand-written profile uses too.
    function yn(b) { return b ? "yes" : "no" }

    // ── What Custom chose, in words ─────────────────────────────────────────
    //
    // For the summary. The word "custom" is not a read-back of nineteen answers,
    // and the summary is the only page between them and a partitioned disk.
    function joinPicked(pairs) {
        const out = []
        for (const p of pairs) if (p[0]) out.push(p[1])
        return out.join(", ")
    }
    // Counts, not names: twenty-five components and forty-seven programs do not
    // fit in a summary row, and a list that elides is worse than a number.
    function pickedCount(prefix) {
        let n = 0
        for (let g = 0; g < packGroups.length; g++) {
            const rows = packGroups[g].rows
            for (let i = 0; i < rows.length; i++)
                if (rows[i].key.indexOf(prefix) === 0
                    && (pickOn(rows[i].key) || forcedOn(rows[i].key))) n++
        }
        return n
    }
    // The SynapseOS packages that were turned OFF, because that is the short
    // list and the one worth reading twice.
    function customCompDropped() {
        const out = []
        const rows = packGroups[0].rows
        for (let i = 0; i < rows.length; i++)
            if (!pickOn(rows[i].key) && !forcedOn(rows[i].key))
                out.push(rows[i].label.split(" — ")[0])
        return out.join(", ")
    }
    // And the ordinary software that was turned on, which IS worth naming: it is
    // the half of the page somebody ticked deliberately.
    function customSoftware() {
        const out = []
        for (let g = 1; g < packGroups.length; g++) {
            const rows = packGroups[g].rows
            for (let i = 0; i < rows.length; i++)
                if (pickOn(rows[i].key)) out.push(rows[i].label.split(" — ")[0])
        }
        return out.join(", ")
    }
    function customOpts() {
        // ⚠ THE PRODUCT NAMES ARE NOT MARKED. Bluetooth, Wine, Steam, Nix and
        // KDE Connect are what they are called in every language; only the two
        // that are English WORDS are translated.
        return joinPicked([[aBluetooth, "Bluetooth"], [aPrinting, root.t("printing")], [aWine, "Wine"],
                           [aPhone, "KDE Connect"], [aSteam, "Steam"],
                           [aBlackarch, root.tf("%1 repo", "BlackArch")], [aNix, "Nix"]])
    }

    // The two-column grid. Custom's three lines are NOT here: they are sentences
    // ("Bluetooth, printing, Wine, KDE Connect, Steam, BlackArch repo, Nix") and
    // a half-width cell elides them, on the one page whose whole job is to be
    // read. They get full-width rows of their own below the grid.
    //
    // ⚠ WHOLE SENTENCES, NEVER A CONCATENATED FRAGMENT. `aFs + " on LUKS2"`
    // would ship those two English words inside every language, and no
    // translator could reach them — the catalog can only replace a whole key.
    // tf() takes the value as %1 and lets the translation put it where its
    // grammar wants it. The VALUES themselves stay as they are: a filesystem
    // name, a disk node and a locale are what the profile is written with.
    function summaryRows() {
        const R = []
        R.push([root.t("Disk"), aDisk + "  (" + (selectedDisk() ? selectedDisk().size : "?") + ")"])
        R.push([root.t("Mode"), aMode])
        R.push([root.t("Filesystem"), aEncrypt ? root.tf("%1 on LUKS2", aFs) : aFs])
        R.push([root.t("Bootloader"), aFs === "btrfs" && aBoot === "limine" && aSnapshots
                                 ? root.tf("%1 + snapshots", aBoot) : aBoot])
        R.push([root.t("Install"), aPreset])
        R.push([root.t("AI model"), aPreset === "minimal" ? root.t("none") : aModel])
        R.push([root.t("Account"), aUser + (aFullname ? "  (" + aFullname + ")" : "")])
        R.push([root.t("Desktop"), aDesktop])
        R.push([root.t("Locale"), root.tf("%1   keys %2 / %3", aLocale, aKeymap, aXkb)])
        R.push([root.t("Timezone"), aTz])
        if (spaceNeed) R.push([root.t("Space"),
                               root.tf("about %1 GiB of %2 GiB", spaceNeed, spaceHave)])
        return R
    }

    function customRows() {
        if (aPreset !== "custom") return []
        const off = customCompDropped()
        const R = [[root.t("SynapseOS"), off ? root.tf("%1 package(s) — WITHOUT %2",
                                            pickedCount("comp_"), off)
                                       : root.tf("%1 package(s)", pickedCount("comp_"))],
                   [root.t("Software"), customSoftware() || root.t("none")],
                   [root.t("Options"), customOpts() || root.t("none")]]
        return R
    }

    function buildConfig() {
        const L = []
        L.push("# Written by syn-install-gui. Answers a graphical run; not meant to be kept.")
        L.push("disk=" + aDisk)
        L.push("install_mode=" + aMode)
        // The destructive confirmation is per-mode and each one is a separate
        // question in the script. Pressing Install on the summary page IS this
        // answer — the summary is the read-back the text installer prints
        // before asking, in the same words.
        L.push(aMode === "erase" ? "confirm_erase=yes" : "confirm_alongside=yes")
        L.push("filesystem=" + aFs)
        L.push("bootloader=" + aBoot)
        // snapshots is only ASKED for btrfs + limine. Writing it anywhere else
        // would land in the unused-key report.
        if (aFs === "btrfs" && aBoot === "limine") L.push("snapshots=" + (aSnapshots ? "yes" : "no"))
        L.push("disk_plan_ok=yes")
        L.push("encrypt=" + (aEncrypt ? "yes" : "no"))
        // luks_passphrase is read only when encrypt=yes, and the form already
        // refuses one under 8 characters, so short_passphrase_ok is never asked.
        if (aEncrypt) L.push("luks_passphrase=" + aLuks)
        L.push("preset=" + aPreset)
        // Custom's questions are asked ONLY under custom — writing them under
        // any other preset would put them in the unused-key report, which is
        // the report that has to stay quiet to be worth reading.
        //
        // EVERY checkbox, not just the ticked ones: multi_select() draws its
        // page and blocks on `read -r` the moment one row on it is unanswered,
        // so an omitted key is not a default, it is a hung install behind a
        // window. tests/config_test.sh checks both directions of this.
        if (aPreset === "custom") {
            for (let g = 0; g < packGroups.length; g++) {
                const rows = packGroups[g].rows
                for (let i = 0; i < rows.length; i++)
                    L.push(rows[i].key + "=" + yn(pickOn(rows[i].key) || forcedOn(rows[i].key)))
            }
            L.push("want_bluetooth=" + yn(aBluetooth))
            L.push("want_printing=" + yn(aPrinting))
            L.push("want_wine=" + yn(aWine))
            L.push("want_phone=" + yn(aPhone))
            L.push("want_steam=" + yn(aSteam))
            L.push("want_blackarch=" + yn(aBlackarch))
            L.push("want_nix=" + yn(aNix))
        }
        // The model question is asked on every preset except minimal.
        if (aPreset !== "minimal") L.push("ai_model=" + aModel)
        L.push("selection_ok=yes")
        L.push("username=" + aUser)
        L.push("fullname=" + aFullname)
        L.push("password=" + aPass)
        L.push("desktop=" + aDesktop)
        // "other" plus the three explicit keys, never a menu number: a number
        // means whatever that row is on the day it runs.
        L.push("language=other")
        L.push("locale=" + aLocale)
        // The font pack that goes with the language, and ONLY when the language
        // came off the table — see aLangKnown. An empty value is a real answer
        // (Latin needs nothing past noto-fonts); leaving the key out is the
        // different answer "no idea what script this is", which syn-install
        // covers with noto-fonts-extra.
        if (aLangKnown) L.push("lang_fonts=" + aFonts)
        L.push("keymap=" + aKeymap)
        L.push("xkb_layout=" + aXkb)
        L.push("timezone=" + aTz)
        // Only asked when there is no connection, and the install cannot start
        // without one — answering it keeps a flaky link from stopping on a
        // picker this window cannot draw.
        L.push("wifi_picker=no")
        if (hasNvidia) L.push("gpu_inference=" + (aGpuInference ? "yes" : "no"))
        return L.join("\n") + "\n"
    }

    // ── Running the install ─────────────────────────────────────────────────
    property bool running: false
    property bool finished: false
    property int exitCode: -1
    property string lastLine: ""

    // A ListModel, not a string the view splits. An install prints thousands of
    // lines, and `model: text.split("\n")` rebuilds and re-diffs the entire
    // list on every one of them — the window gets slower the longer the install
    // runs, which is precisely backwards.
    ListModel { id: logModel }

    function appendLog(s) {
        for (const l of String(s).split("\n")) logModel.append({ line: l })
        const t = String(s).trim()
        if (t) lastLine = t
        logView.positionViewAtEnd()
    }

    FileView {
        id: confWriter
        path: root.confPath
        // The file does not exist yet, and FileView will not write a path it
        // has never loaded unless it is allowed to create one.
        preload: false
        atomicWrites: true
    }

    // ── Why the exit status travels in the OUTPUT ───────────────────────────
    //
    // Quickshell's signal is exited(int, QProcess::ExitStatus), and QML cannot
    // resolve that second type — so a handler that declares parameters fails to
    // compile and then simply NEVER RUNS. Silently: no error at load, the
    // window just sits there. Both handlers here were written that way at
    // first, which meant the install never started and the finished state never
    // arrived.
    //
    // So the handlers below take no parameters, and each command reports its
    // own status as a line on stdout that the parser picks out. That also
    // survives the thing an exit code cannot describe — a process killed
    // before it ever reported.
    property bool confOk: false

    function startInstall() {
        if (running) return
        page = 6
        running = true; finished = false; exitCode = -1; confOk = false
        logModel.clear(); lastLine = "Starting…"
        writeProc.running = true
    }

    Process {
        id: writeProc
        // umask BEFORE the redirect, or the file is created with the session's
        // umask and only then narrowed — a window in which a profile holding a
        // password is world-readable.
        command: ["sh", "-c",
                  "umask 077; mkdir -p \"$(dirname \"$1\")\" && cat > \"$1\" && echo __syn_conf_ok",
                  "sh", root.confPath]
        running: false
        stdinEnabled: true
        onStarted: {
            write(root.buildConfig())
            stdinEnabled = false     // EOF, or `cat` never returns
        }
        stdout: SplitParser {
            onRead: (data) => { if (data.indexOf("__syn_conf_ok") >= 0) root.confOk = true }
        }
        stderr: SplitParser { onRead: (data) => root.appendLog(data) }
        onExited: {
            if (!root.confOk) {
                root.appendLog("Could not write " + root.confPath)
                root.running = false; root.finished = true; root.exitCode = 1
                root.lastLine = root.t("Could not write the install profile.")
                return
            }
            root.appendLog("Profile written to " + root.confPath)
            installProc.running = true
        }
    }

    Process {
        id: installProc
        command: ["sh", "-c", "\"$@\"; echo \"__syn_install_exit=$?\"",
                  "sh", root.bin, "--config", root.confPath]
        running: false
        // SplitParser, not StdioCollector: a collector fires once, when the
        // stream ENDS, which for a twenty-minute install means a blank window
        // for twenty minutes and then everything at once. This is the half of
        // live progress that lives on the reading side.
        stdout: SplitParser {
            onRead: (data) => {
                const m = /__syn_install_exit=(\d+)/.exec(data)
                if (m) { root.exitCode = parseInt(m[1]); return }
                root.appendLog(data)
            }
        }
        stderr: SplitParser { onRead: (data) => root.appendLog(data) }
        onExited: {
            root.running = false; root.finished = true
            root.lastLine = root.exitCode === 0
                ? root.t("Installation complete.")
                : root.t("Installation failed — see the log.")
            // The profile holds the account password and the LUKS passphrase.
            // /run is a tmpfs so it never reached a disk, but it should not sit
            // readable in the live session either.
            shredProc.running = true
        }
    }

    Process {
        id: shredProc
        command: ["sh", "-c", "rm -f \"$1\"", "sh", root.confPath]
        running: false
    }

    // ── Widgets ─────────────────────────────────────────────────────────────
    component Btn: Rectangle {
        id: btn
        property string text: ""
        property bool primary: false
        // NOT `enabled`: that is QQuickItem's own property, and shadowing it
        // means the base class's and this one's disagree about the same word.
        property bool canPress: true
        // Disabled controls stay OUT of the chain — tabbing onto something that
        // cannot be pressed just costs a press to get past.
        activeFocusOnTab: btn.canPress
        signal clicked()
        implicitWidth: label.implicitWidth + 34
        implicitHeight: 34
        radius: 6
        color: !btn.canPress ? Qt.rgba(0.5, 0.5, 0.5, 0.12)
             : btn.primary ? (ma.containsMouse ? Qt.lighter(root.cAccent, 1.15) : root.cAccent)
             : (ma.containsMouse ? Qt.rgba(1, 1, 1, 0.10) : Qt.rgba(1, 1, 1, 0.05))
        border.width: btn.primary ? 0 : 1
        border.color: root.cLine
        Text {
            id: label
            anchors.centerIn: parent
            text: btn.text
            font.pixelSize: 14
            font.bold: btn.primary
            color: !btn.canPress ? root.cDim
                 : btn.primary ? (root.isLight ? "#ffffff" : "#0b0f14") : root.cText
        }
        // The focus ring. A separate rectangle rather than a change to the border
        // below, so it reads the same on a primary button (which has no border) as
        // on one that does, and cannot be confused with the "checked" border.
        Rectangle {
            anchors.fill: parent
            anchors.margins: -3
            visible: btn.activeFocus
            radius: parent.radius + 3
            color: "transparent"
            border.width: 2
            border.color: root.cAccent
        }
        /*
         * Keyboard. Tab and Shift+Tab walk the controls (Qt builds that chain out of
         * activeFocusOnTab above); the arrows continue along the same chain, so a
         * whole install can be done without touching the mouse.
         *
         * The arrows move focus rather than changing the value, which is the opposite
         * of what a radio group does elsewhere — deliberately. These pages mix single
         * choices, checkboxes and buttons in one column, so "the next thing" is the
         * only meaning that holds for every control on them, and a Left that silently
         * changed an answer while the user was only looking around would be a much
         * worse surprise than one that just moves.
         *
         * ⚠ Text fields are NOT given this. Left and Right there move the caret, and
         * stealing them would make the username box impossible to edit.
         */
        Keys.onPressed: (e) => {
            switch (e.key) {
            case Qt.Key_Space:
            case Qt.Key_Return:
            case Qt.Key_Enter:
                if (btn.canPress) btn.clicked()
                e.accepted = true
                return
            case Qt.Key_Right:
            case Qt.Key_Down:
                nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                e.accepted = true
                return
            case Qt.Key_Left:
            case Qt.Key_Up:
                nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
                e.accepted = true
                return
            }
        }
        MouseArea {
            id: ma
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: btn.canPress ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: if (btn.canPress) btn.clicked()
        }
    }

    component Choice: Rectangle {
        id: ch
        property string text: ""
        property string subtext: ""
        property bool checked: false
        // See Btn: `enabled` belongs to QQuickItem.
        property bool selectable: true
        activeFocusOnTab: ch.selectable
        signal picked()
        implicitHeight: 44
        // ⚠ AND A WIDTH FROM ITS CONTENT. Every card below is laid out at a
        // pixel width measured against the ENGLISH label, and nothing clipped
        // or wrapped when the label got longer — the Row inside is anchored, so
        // it simply drew straight over the next card. Japanese put
        // "~0.4 GB — 性能はかなり下がります" through the card beside it, and
        // `systemd-boot` was over its 118px in English already. The call sites
        // ask for Math.max(their number, this), so English keeps the width it
        // was drawn at and a longer language gets the room instead of a mess.
        implicitWidth: chRow.implicitWidth + 24
        radius: 6
        color: ch.checked ? Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.14)
             : cma.containsMouse && ch.selectable ? Qt.rgba(1, 1, 1, 0.05) : "transparent"
        border.width: 1
        border.color: ch.checked ? root.cAccent : root.cLine
        opacity: ch.selectable ? 1 : 0.45
        Row {
            id: chRow
            anchors.left: parent.left
            anchors.leftMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            spacing: 10
            Rectangle {
                width: 14; height: 14; radius: 7
                anchors.verticalCenter: parent.verticalCenter
                color: "transparent"
                border.width: 2
                border.color: ch.checked ? root.cAccent : root.cDim
                Rectangle {
                    anchors.centerIn: parent
                    width: 6; height: 6; radius: 3
                    color: root.cAccent
                    visible: ch.checked
                }
            }
            Column {
                anchors.verticalCenter: parent.verticalCenter
                spacing: 1
                Text { text: ch.text; color: root.cText; font.pixelSize: 14 }
                Text {
                    text: ch.subtext; color: root.cDim; font.pixelSize: 11
                    visible: ch.subtext !== ""
                }
            }
        }
        // The focus ring. A separate rectangle rather than a change to the border
        // below, so it reads the same on a primary button (which has no border) as
        // on one that does, and cannot be confused with the "checked" border.
        Rectangle {
            anchors.fill: parent
            anchors.margins: -3
            visible: ch.activeFocus
            radius: parent.radius + 3
            color: "transparent"
            border.width: 2
            border.color: root.cAccent
        }
        /*
         * Keyboard. Tab and Shift+Tab walk the controls (Qt builds that chain out of
         * activeFocusOnTab above); the arrows continue along the same chain, so a
         * whole install can be done without touching the mouse.
         *
         * The arrows move focus rather than changing the value, which is the opposite
         * of what a radio group does elsewhere — deliberately. These pages mix single
         * choices, checkboxes and buttons in one column, so "the next thing" is the
         * only meaning that holds for every control on them, and a Left that silently
         * changed an answer while the user was only looking around would be a much
         * worse surprise than one that just moves.
         *
         * ⚠ Text fields are NOT given this. Left and Right there move the caret, and
         * stealing them would make the username box impossible to edit.
         */
        Keys.onPressed: (e) => {
            switch (e.key) {
            case Qt.Key_Space:
            case Qt.Key_Return:
            case Qt.Key_Enter:
                if (ch.selectable) ch.picked()
                e.accepted = true
                return
            case Qt.Key_Right:
            case Qt.Key_Down:
                nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                e.accepted = true
                return
            case Qt.Key_Left:
            case Qt.Key_Up:
                nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
                e.accepted = true
                return
            }
        }
        MouseArea {
            id: cma
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: ch.selectable ? Qt.PointingHandCursor : Qt.ArrowCursor
            onClicked: if (ch.selectable) ch.picked()
        }
    }

    // A checkbox row. Choice is the 44px card the pages are built from and is
    // right for four options; nineteen of them is 840 pixels of card, so the
    // Custom lists get this instead — a square box, one line, 26px.
    component Check: Rectangle {
        id: ck
        property string text: ""
        property bool checked: false
        signal toggled()
        activeFocusOnTab: true
        implicitWidth: ckRow.implicitWidth + 6
        implicitHeight: 26
        color: ckma.containsMouse ? Qt.rgba(1, 1, 1, 0.05) : "transparent"
        radius: 4
        Row {
            id: ckRow
            anchors.left: parent.left
            anchors.leftMargin: 4
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8
            Rectangle {
                width: 14; height: 14; radius: 3
                anchors.verticalCenter: parent.verticalCenter
                color: ck.checked ? root.cAccent : "transparent"
                border.width: ck.checked ? 0 : 1
                border.color: root.cDim
                Text {
                    anchors.centerIn: parent
                    text: "✓"
                    visible: ck.checked
                    font.pixelSize: 11
                    font.bold: true
                    color: root.isLight ? "#ffffff" : "#0b0f14"
                }
            }
            Text {
                text: ck.text
                color: root.cText
                font.pixelSize: 13
                anchors.verticalCenter: parent.verticalCenter
            }
        }
        // The focus ring. A separate rectangle rather than a change to the border
        // below, so it reads the same on a primary button (which has no border) as
        // on one that does, and cannot be confused with the "checked" border.
        Rectangle {
            anchors.fill: parent
            anchors.margins: -3
            visible: ck.activeFocus
            radius: parent.radius + 3
            color: "transparent"
            border.width: 2
            border.color: root.cAccent
        }
        /*
         * Keyboard. Tab and Shift+Tab walk the controls (Qt builds that chain out of
         * activeFocusOnTab above); the arrows continue along the same chain, so a
         * whole install can be done without touching the mouse.
         *
         * The arrows move focus rather than changing the value, which is the opposite
         * of what a radio group does elsewhere — deliberately. These pages mix single
         * choices, checkboxes and buttons in one column, so "the next thing" is the
         * only meaning that holds for every control on them, and a Left that silently
         * changed an answer while the user was only looking around would be a much
         * worse surprise than one that just moves.
         *
         * ⚠ Text fields are NOT given this. Left and Right there move the caret, and
         * stealing them would make the username box impossible to edit.
         */
        Keys.onPressed: (e) => {
            switch (e.key) {
            case Qt.Key_Space:
            case Qt.Key_Return:
            case Qt.Key_Enter:
                if (true) ck.toggled()
                e.accepted = true
                return
            case Qt.Key_Right:
            case Qt.Key_Down:
                nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                e.accepted = true
                return
            case Qt.Key_Left:
            case Qt.Key_Up:
                nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
                e.accepted = true
                return
            }
        }
        MouseArea {
            id: ckma
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: ck.toggled()
        }
    }

    // A closed selector: what is chosen, and a click that opens the sheet. It
    // holds no list of its own — the caller passes one to openPicker, so there
    // is one place a list is turned into a choice.
    component Selector: Column {
        id: selr
        property string label: ""
        property string caption: ""
        property string hint: ""
        signal opened()
        spacing: 4
        width: 300
        Text { text: selr.label; color: root.cDim; font.pixelSize: 12 }
        Rectangle {
            id: selBox
            // The pickers behind this (locale, timezone, keymap) were otherwise
            // unreachable without a mouse: the Column is not focusable and the
            // click lives on the MouseArea below.
            activeFocusOnTab: true
            Keys.onPressed: (e) => {
                switch (e.key) {
                case Qt.Key_Space:
                case Qt.Key_Return:
                case Qt.Key_Enter:
                    selr.opened(); e.accepted = true; return
                case Qt.Key_Right:
                case Qt.Key_Down:
                    nextItemInFocusChain(true).forceActiveFocus(Qt.TabFocusReason)
                    e.accepted = true; return
                case Qt.Key_Left:
                case Qt.Key_Up:
                    nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
                    e.accepted = true; return
                }
            }
            Rectangle {
                anchors.fill: parent
                anchors.margins: -3
                visible: selBox.activeFocus
                radius: parent.radius + 3
                color: "transparent"
                border.width: 2
                border.color: root.cAccent
            }
            width: parent.width
            height: 32
            radius: 5
            color: selma.containsMouse ? Qt.rgba(1, 1, 1, 0.10)
                 : root.isLight ? "#ffffff" : Qt.rgba(1, 1, 1, 0.05)
            border.width: 1
            border.color: selma.containsMouse ? root.cAccent : root.cLine
            Text {
                anchors.left: parent.left
                anchors.leftMargin: 8
                anchors.right: arrow.left
                anchors.rightMargin: 6
                anchors.verticalCenter: parent.verticalCenter
                text: selr.caption
                color: root.cText
                font.pixelSize: 14
                elide: Text.ElideRight
            }
            Text {
                id: arrow
                anchors.right: parent.right
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                text: "▾"
                color: root.cDim
                font.pixelSize: 12
            }
            MouseArea {
                id: selma
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: selr.opened()
            }
        }
        Text {
            text: selr.hint; color: root.cDim; font.pixelSize: 11
            visible: selr.hint !== ""
            width: parent.width
            elide: Text.ElideRight
        }
    }

    component Field: Column {
        id: fld
        property string label: ""
        property string hint: ""
        property alias text: input.text
        property bool secret: false
        // The starting value, assigned ONCE. Binding `text` to the answer it
        // also writes back is a loop with nothing to break it — it settles
        // today only because the values happen to be equal by the time it
        // re-evaluates.
        property string initial: ""
        Component.onCompleted: if (initial !== "") text = initial
        spacing: 4
        width: 300
        Text { text: fld.label; color: root.cDim; font.pixelSize: 12 }
        Rectangle {
            width: parent.width
            height: 32
            radius: 5
            color: root.isLight ? "#ffffff" : Qt.rgba(1, 1, 1, 0.05)
            border.width: 1
            border.color: input.activeFocus ? root.cAccent : root.cLine
            TextInput {
                id: input
                // TextInput does NOT take tab focus by default, so without this
                // the username, password and hostname boxes were the three
                // things Tab could not reach — the ones a keyboard user most
                // needs. Left/Right stay the caret's here; the arrow-to-move
                // handling deliberately lives only on the non-text controls.
                activeFocusOnTab: true
                anchors.fill: parent
                anchors.margins: 8
                verticalAlignment: TextInput.AlignVCenter
                color: root.cText
                font.pixelSize: 14
                selectByMouse: true
                echoMode: fld.secret ? TextInput.Password : TextInput.Normal
                clip: true
            }
        }
        Text {
            text: fld.hint; color: root.cDim; font.pixelSize: 11
            visible: fld.hint !== ""
        }
    }

    // A bar that is honest about what it knows — the same one syn-settings and
    // SYNAPSE Software draw, so the three windows show a wait the same way.
    //
    // There is no percentage here and there is not going to be a fake one: an
    // install is pacstrap, then a package set, then a multi-gigabyte model
    // download, and the only honest split between those is "still going". The
    // shuttle says that. What it adds over the log is the quiet stretches — a
    // long download prints nothing for minutes, and a window with a frozen
    // last line is where someone decides the installer has hung.
    component ProgressTrack: Rectangle {
        id: track
        property bool active: false
        height: 3
        radius: height / 2
        color: "transparent"
        clip: true

        Rectangle {
            id: shuttle
            visible: track.active
            width: Math.max(48, track.width * 0.22)
            height: parent.height
            radius: parent.radius
            color: root.cAccent
            opacity: 0.8
            x: -width
        }

        // from/to are read at (re)start, not bound, so a resize must restart it
        // or the shuttle keeps sweeping the width the window used to have.
        NumberAnimation {
            id: shuttleAnim
            target: shuttle
            property: "x"
            from: -shuttle.width
            to: track.width
            duration: 1400
            loops: Animation.Infinite
            running: shuttle.visible
        }
        onWidthChanged: if (shuttle.visible) shuttleAnim.restart()
    }

    component Head: Column {
        id: hd
        property string title: ""
        property string blurb: ""
        // ⚠ AS WIDE AS THE PAGE, so the block below can sit against the right
        // margin in Arabic. The 640 is a MEASURE, not a position: a paragraph
        // is read by the line, and a blurb wrapped at the full card width is a
        // worse paragraph in every language.
        width: parent ? parent.width : 640
        spacing: 4
        // Addressed through the id, never `parent`: inside a Column, `parent`
        // happens to be this same object, so the two read alike right up until
        // something is nested one level deeper and it silently is not.
        // ⚠ THE TITLE IS GIVEN THE BLURB'S WIDTH so the two agree in Arabic.
        // A Text with no width has nothing to align inside, so under mirroring
        // it stays where a left-to-right language puts it while the paragraph
        // under it moves to the right margin — one heading and one paragraph,
        // on opposite sides of the card.
        Text {
            text: hd.title; color: root.cText; font.pixelSize: 20; font.bold: true
            width: Math.min(640, hd.width); elide: Text.ElideRight
            // ⛔ x, NOT anchors. A Column DROPS a child that anchors itself —
            // it disappears and contributes no height, silently.
            x: hd.LayoutMirroring.enabled ? hd.width - width : 0
        }
        Text {
            text: hd.blurb; color: root.cDim; font.pixelSize: 13
            visible: hd.blurb !== ""
            width: Math.min(640, hd.width); wrapMode: Text.WordWrap
            x: hd.LayoutMirroring.enabled ? hd.width - width : 0
        }
    }

    // ── Layout ──────────────────────────────────────────────────────────────
    Rectangle {
        anchors.fill: parent
        color: root.cBg

        // ── Arabic reads the other way ──────────────────────────────────────
        //
        // Translating the sentences is not the whole of a right-to-left
        // language: the step rail counts from the right, the radio dot sits on
        // the right of its label, Back and Next swap sides, and a wrapped
        // paragraph starts at the right margin. Qt does all of it from one
        // flag, and childrenInherit is what carries it into the pages —
        // without that only this rectangle mirrors and every row inside stays
        // left-handed.
        //
        // ⛔ IT GOES ON AN ITEM, NOT ON THE WINDOW. `LayoutMirroring` attached
        // to the FloatingWindow logs "only works with Items and Windows" and
        // does nothing at all — quickshell's window type is neither.
        // ⚠ AND IT FOLLOWS THE ANSWER, not the environment: the language is
        // picked on the Region page, in this window, so a locale read once at
        // startup would leave somebody who chose Arabic here reading it left
        // to right.
        LayoutMirroring.enabled: root.rtl
        LayoutMirroring.childrenInherit: true

        // Step rail.
        Row {
            id: rail
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: 16
            spacing: 6
            Repeater {
                model: root.pageNames
                Row {
                    spacing: 6
                    Rectangle {
                        width: 22; height: 22; radius: 11
                        anchors.verticalCenter: parent.verticalCenter
                        color: index === root.page ? root.cAccent
                             : index < root.page ? Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.35)
                             : "transparent"
                        border.width: 1
                        border.color: index <= root.page ? root.cAccent : root.cLine
                        Text {
                            anchors.centerIn: parent
                            text: index < root.page ? "✓" : String(index + 1)
                            font.pixelSize: 11
                            color: index === root.page ? (root.isLight ? "#ffffff" : "#0b0f14") : root.cText
                        }
                    }
                    Text {
                        text: modelData
                        anchors.verticalCenter: parent.verticalCenter
                        color: index === root.page ? root.cText : root.cDim
                        font.pixelSize: 12
                        font.bold: index === root.page
                    }
                    Rectangle {
                        width: 18; height: 1
                        anchors.verticalCenter: parent.verticalCenter
                        color: root.cLine
                        visible: index < root.pageNames.length - 1
                    }
                }
            }
        }

        Rectangle {
            id: body
            anchors.top: rail.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: foot.top
            anchors.margins: 16
            radius: 8
            color: root.cPanel
            border.width: 1
            border.color: root.cLine
            clip: true

            // ── 0: Welcome ──────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 16
                visible: root.page === 0
                // Offline, said on the first page and nowhere near the end.
                // Shown only once the probe has answered, so a machine that is
                // online never sees it flash on the way past.
                Rectangle {
                    width: parent.width
                    visible: root.netChecked && !root.netOk
                    height: netCol.implicitHeight + 24
                    radius: 8
                    color: Qt.rgba(root.cWarn.r, root.cWarn.g, root.cWarn.b, 0.10)
                    border.width: 1
                    border.color: Qt.rgba(root.cWarn.r, root.cWarn.g, root.cWarn.b, 0.55)
                    Column {
                        id: netCol
                        anchors.fill: parent
                        anchors.margins: 12
                        spacing: 8
                        Text {
                            text: root.t("No network connection")
                            color: root.cWarn
                            font.pixelSize: 15
                            font.bold: true
                        }
                        Text {
                            width: netCol.width
                            wrapMode: Text.Wrap
                            color: root.cText
                            font.pixelSize: 13
                            text: root.t("The base system is downloaded while it installs, so this "
                                + "cannot start offline. Plug in a cable or join a network, "
                                + "then press Re-check — the answers on these pages are kept.")
                        }
                        Row {
                            spacing: 8
                            Btn {
                                // ⚠ THE BLURB ABOVE NAMES THIS BUTTON. "press
                                // Re-check" and the word on the button have to
                                // be the same word, so if one is translated
                                // both are.
                                text: root.netProbing ? root.t("Checking…")
                                                      : root.t("Re-check")
                                canPress: !root.netProbing
                                onClicked: root.netProbe()
                            }
                            Btn {
                                text: root.t("Wi-Fi settings")
                                onClicked: root.netOpenSettings()
                            }
                        }
                    }
                }
                Head {
                    title: root.t("Install SynapseOS") + (root.release ? " " + root.release : "")
                    blurb: root.t("This asks for a disk, an account and a few preferences, then hands "
                        + "the answers to the same installer the text version runs. Nothing "
                        + "is written to any disk until the last page, and that page says "
                        + "exactly what it is about to do.")
                }
                Column {
                    spacing: 8
                    Repeater {
                        model: [
                            root.t("A disk is partitioned and formatted"),
                            root.t("The base system and the SynapseOS packages are installed"),
                            root.t("An account and a desktop are set up"),
                            root.t("A bootloader is written")
                        ]
                        Row {
                            spacing: 8
                            Text { text: "•"; color: root.cAccent; font.pixelSize: 14 }
                            Text { text: modelData; color: root.cText; font.pixelSize: 14 }
                        }
                    }
                }
                Rectangle {
                    width: parent.width; height: 1; color: root.cLine
                }
                Text {
                    text: root.t("Partitioning an existing layout by hand is the text installer's "
                        + "ADVANCED mode — quit this and run `syn-install` in a terminal for that.")
                    color: root.cDim; font.pixelSize: 12
                    width: parent.width; wrapMode: Text.WordWrap
                }
            }

            // ── 1: Disk ─────────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 14
                visible: root.page === 1
                Head {
                    title: root.t("Where should SynapseOS go?")
                    blurb: root.t("The installer's own media is listed and cannot be chosen.")
                }
                Column {
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: root.disks
                        Choice {
                            width: parent.width
                            text: modelData.dev + "   " + modelData.size
                            subtext: modelData.usable ? modelData.model
                                                      : modelData.model + " — " + root.diskReason(modelData.reason)
                            selectable: modelData.usable
                            checked: root.aDisk === modelData.dev
                            onPicked: root.aDisk = modelData.dev
                        }
                    }
                    Text {
                        text: root.t("No disks found.")
                        color: root.cErr; font.pixelSize: 13
                        visible: root.disks.length === 0
                    }
                }
                Row {
                    spacing: 22
                    Column {
                        spacing: 6
                        Text { text: root.t("Mode"); color: root.cDim; font.pixelSize: 12 }
                        Row {
                            spacing: 6
                            Choice {
                                width: Math.max(190, implicitWidth); text: root.t("Erase the disk")
                                subtext: root.t("every partition and all data")
                                checked: root.aMode === "erase"
                                onPicked: root.aMode = "erase"
                            }
                            Choice {
                                width: Math.max(190, implicitWidth); text: root.t("Install alongside")
                                subtext: root.t("use free space, UEFI only")
                                checked: root.aMode === "alongside"
                                onPicked: root.aMode = "alongside"
                            }
                        }
                    }
                }
                Row {
                    spacing: 22
                    Column {
                        spacing: 6
                        Text { text: root.t("Filesystem"); color: root.cDim; font.pixelSize: 12 }
                        Row {
                            spacing: 6
                            Repeater {
                                model: ["ext4", "btrfs", "xfs", "f2fs"]
                                Choice {
                                    width: Math.max(92, implicitWidth); text: modelData
                                    checked: root.aFs === modelData
                                    onPicked: root.aFs = modelData
                                }
                            }
                        }
                    }
                    Column {
                        spacing: 6
                        Text { text: root.t("Bootloader"); color: root.cDim; font.pixelSize: 12 }
                        Row {
                            spacing: 6
                            Repeater {
                                model: ["grub", "systemd-boot", "limine"]
                                Choice {
                                    width: Math.max(118, implicitWidth); text: modelData
                                    checked: root.aBoot === modelData
                                    onPicked: root.aBoot = modelData
                                }
                            }
                        }
                    }
                }
                Row {
                    spacing: 18
                    Choice {
                        width: Math.max(240, implicitWidth)
                        text: root.t("Snapshots")
                        subtext: root.t("btrfs + limine only")
                        selectable: root.aFs === "btrfs" && root.aBoot === "limine"
                        checked: root.aSnapshots && selectable
                        onPicked: root.aSnapshots = !root.aSnapshots
                    }
                    Choice {
                        width: Math.max(240, implicitWidth)
                        text: root.t("Encrypt the disk")
                        subtext: root.t("LUKS2")
                        checked: root.aEncrypt
                        onPicked: root.aEncrypt = !root.aEncrypt
                    }
                    Field {
                        width: 240
                        label: root.t("Passphrase")
                        secret: true
                        visible: root.aEncrypt
                        hint: root.t("8 characters or more")
                        onTextChanged: root.aLuks = text
                    }
                }
            }

            // ── 2: Software ─────────────────────────────────────────────────
            //
            // The one page that can outgrow the window: Custom opens nineteen
            // checkboxes below the four presets. Hence the Flickable — and it
            // costs nothing on the other three presets, where the content is
            // shorter than the view and the scroll indicator stays hidden.
            //
            // (A Flickable takes the pointer grab off its delegates once the
            // pointer moves far enough — which kills drag-and-drop, and there is
            // none here. A click that does not travel is still a click.)
            Flickable {
                // A view that scrolls says so — see SynScrollBar above.
                ScrollBar.vertical: SynScrollBar {}
                id: swFlick
                anchors.fill: parent
                anchors.margins: 24
                visible: root.page === 2
                contentWidth: width
                contentHeight: swCol.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                clip: true

                Column {
                    id: swCol
                    // swFlick, not `parent`: a Flickable's children are parented
                    // to its contentItem, whose width is not the view's.
                    width: swFlick.width
                    spacing: 14

                    Head {
                        title: root.t("What should be installed?")
                        blurb: root.t("The SynapseOS core — the compositor, the daemons and the "
                            + "applications it is built on — is installed by every choice here.")
                    }
                    Column {
                        width: parent.width
                        spacing: 6
                        // Picking a preset re-fills every checkbox from that
                        // preset's column, so switching to Custom afterwards
                        // starts from what the preset meant rather than from
                        // whatever was ticked two presets ago.
                        Choice {
                            width: parent.width; text: root.t("Full")
                            subtext: root.t("Standard + Steam + Nix + more software")
                            checked: root.aPreset === "full"
                            onPicked: { root.aPreset = "full"; root.applyPresetPicks("full") }
                        }
                        Choice {
                            width: parent.width; text: root.t("Standard")
                            subtext: root.t("the SynapseOS suite, Firefox, AI model, Bluetooth, printing, Wine, phone")
                            checked: root.aPreset === "standard"
                            onPicked: { root.aPreset = "standard"; root.applyPresetPicks("standard") }
                        }
                        Choice {
                            width: parent.width; text: root.t("Minimal")
                            subtext: root.t("core daemons only — no apps, no software, no model")
                            checked: root.aPreset === "minimal"
                            onPicked: { root.aPreset = "minimal"; root.applyPresetPicks("minimal") }
                        }
                        Choice {
                            width: parent.width; text: root.t("Custom")
                            subtext: root.t("tick every package yourself, ours and the ordinary software")
                            checked: root.aPreset === "custom"
                            onPicked: root.aPreset = "custom"
                        }
                    }

                    // ── Custom ──────────────────────────────────────────────
                    //
                    // The same pages the text installer draws, from the same
                    // table: SynapseOS packages first, then five groups of
                    // ordinary software, then the handful of options that are a
                    // subsystem rather than a package.
                    //
                    // Two columns per group, because twenty-five checkboxes in
                    // one column is a page nobody reads to the bottom of. The
                    // whole thing is inside the Flickable this page already has.
                    Column {
                        width: parent.width
                        spacing: 14
                        visible: root.aPreset === "custom"

                        Rectangle { width: parent.width; height: 1; color: root.cLine }

                        // ⚠ ids, not `parent.modelData`. A Repeater's parent is
                        // the layout it fills, and a QQuickItem has no
                        // modelData — `parent.parent.modelData.rows` type-checks
                        // as an unqualified lookup, resolves to undefined at
                        // run time, and renders an empty group with no error
                        // anywhere. qmllint names it; nothing else does.
                        Repeater {
                            model: root.packGroups
                            delegate: Column {
                                id: grp
                                required property var modelData
                                width: parent.width
                                spacing: 4

                                Text {
                                    text: grp.modelData.title
                                    color: root.cText
                                    font.pixelSize: 13
                                    font.bold: true
                                }
                                Text {
                                    text: grp.modelData.note
                                    visible: grp.modelData.note !== ""
                                    color: root.cDim
                                    font.pixelSize: 11
                                    width: grp.width
                                    wrapMode: Text.WordWrap
                                    bottomPadding: 4
                                }
                                Grid {
                                    id: grid
                                    columns: 2
                                    width: grp.width
                                    Repeater {
                                        model: grp.modelData.rows
                                        delegate: Item {
                                            id: cell
                                            required property var modelData
                                            width: Math.floor(grid.width / 2)
                                            height: 26
                                            Check {
                                                anchors.left: cell.left
                                                anchors.verticalCenter: cell.verticalCenter
                                                // A forced row is ticked and
                                                // says why, rather than being
                                                // silently re-ticked at the
                                                // machine — the summary and the
                                                // install then agree.
                                                // ⚠ THE WORD IS MARKED, THE SPACING IS NOT.
                                                // "  (required)" as one literal would put
                                                // two leading spaces into the catalog key,
                                                // which no translator can see and every
                                                // editor eats.
                                                text: cell.modelData.label
                                                    + (root.forcedOn(cell.modelData.key)
                                                       ? "  " + root.t("(required)") : "")
                                                checked: root.pickOn(cell.modelData.key)
                                                    || root.forcedOn(cell.modelData.key)
                                                onToggled: {
                                                    if (root.forcedOn(cell.modelData.key)) return
                                                    root.setPick(cell.modelData.key,
                                                                 !root.pickOn(cell.modelData.key))
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        Rectangle { width: parent.width; height: 1; color: root.cLine }

                        Text {
                            text: root.t("Options")
                            color: root.cText
                            font.pixelSize: 13
                            font.bold: true
                        }
                        Text {
                            text: root.t("Not packages: a repository, an architecture or a service. "
                                + "Each is a decision with a consequence that does not fit on a "
                                + "checkbox above.")
                            color: root.cDim
                            font.pixelSize: 11
                            width: parent.width
                            wrapMode: Text.WordWrap
                        }
                        Grid {
                            columns: 2
                            width: parent.width
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("Bluetooth")
                                    checked: root.aBluetooth
                                    onToggled: root.aBluetooth = !root.aBluetooth
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("Printing (CUPS)")
                                    checked: root.aPrinting
                                    onToggled: root.aPrinting = !root.aPrinting
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("Wine — run Windows .exe/.msi")
                                    checked: root.aWine
                                    onToggled: root.aWine = !root.aWine
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("KDE Connect — pair a phone")
                                    checked: root.aPhone
                                    onToggled: root.aPhone = !root.aPhone
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("Steam + game stack + Proton (~3.1 GB)")
                                    checked: root.aSteam
                                    onToggled: root.aSteam = !root.aSteam
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("BlackArch repo — ~5000 tools, none installed")
                                    checked: root.aBlackarch
                                    onToggled: root.aBlackarch = !root.aBlackarch
                                }
                            }
                            Item {
                                width: Math.floor(parent.width / 2); height: 26
                                Check {
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.t("Nix + Home Manager")
                                    checked: root.aNix
                                    onToggled: root.aNix = !root.aNix
                                }
                            }
                        }

                        // The two deselections worth stopping on, said where they
                        // are made rather than in a summary line: without
                        // syn-update the machine can never receive another
                        // SynapseOS package, and without the compositor the
                        // Desktop page below has nothing to offer.
                        Text {
                            text: root.t("syn-update is off: this machine will have no way to receive "
                                + "another SynapseOS package. Fixing that later means installing "
                                + "it by hand from the ISO, or reinstalling.")
                            color: root.cErr
                            font.pixelSize: 11
                            visible: !root.pickOn("comp_synupdate")
                            width: parent.width
                            wrapMode: Text.WordWrap
                        }
                        Text {
                            text: root.t("synui is off: this will not be a SynapseOS desktop. The Desktop "
                                + "page offers KDE, GNOME or no GUI.")
                            color: root.cWarn
                            font.pixelSize: 11
                            visible: !root.pickOn("comp_synui")
                            width: parent.width
                            wrapMode: Text.WordWrap
                        }
                    }

                    Column {
                        spacing: 6
                        visible: root.aPreset !== "minimal"
                        Text { text: root.t("AI model — downloaded during the install"); color: root.cDim; font.pixelSize: 12 }
                        Row {
                            spacing: 6
                            Choice {
                                width: Math.max(190, implicitWidth); text: root.t("Mistral 7B"); subtext: root.t("~4.1 GB — recommended")
                                checked: root.aModel === "mistral-7b"
                                onPicked: root.aModel = "mistral-7b"
                            }
                            Choice {
                                width: Math.max(170, implicitWidth); text: root.t("Phi-3 Mini"); subtext: root.t("~2.2 GB — weaker")
                                checked: root.aModel === "phi3"
                                onPicked: root.aModel = "phi3"
                            }
                            Choice {
                                width: Math.max(170, implicitWidth); text: root.t("Qwen2 0.5B"); subtext: root.t("~0.4 GB — much weaker")
                                checked: root.aModel === "tiny"
                                onPicked: root.aModel = "tiny"
                            }
                            Choice {
                                width: Math.max(150, implicitWidth); text: root.t("None"); subtext: root.t("AI stays inert")
                                checked: root.aModel === "none"
                                onPicked: root.aModel = "none"
                            }
                        }
                    }
                    Choice {
                        width: Math.max(340, implicitWidth)
                        visible: root.hasNvidia
                        text: root.t("NVIDIA GPU inference")
                        subtext: root.t("the CUDA runtime, ~4.7 GiB")
                        checked: root.aGpuInference
                        onPicked: root.aGpuInference = !root.aGpuInference
                    }
                }

                // There is more page than window under Custom, and a page that
                // scrolls with nothing saying so is a page whose bottom half does
                // not exist. Hidden when everything fits.
                Rectangle {
                    anchors.right: parent.right
                    width: 3
                    radius: 1.5
                    color: root.cDim
                    opacity: 0.5
                    visible: swFlick.contentHeight > swFlick.height
                    height: Math.max(24, swFlick.height * (swFlick.height / swFlick.contentHeight))
                    y: swFlick.contentY
                       + (swFlick.height - height) * (swFlick.contentHeight > swFlick.height
                          ? swFlick.contentY / (swFlick.contentHeight - swFlick.height) : 0)
                }
            }

            // ── 3: Account ──────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 14
                visible: root.page === 3
                Head { title: root.t("Who is this machine for?") }
                Row {
                    spacing: 18
                    Field {
                        label: root.t("Username"); initial: root.aUser
                        hint: root.t("lower-case, no spaces")
                        onTextChanged: root.aUser = text
                    }
                    Field {
                        label: root.t("Full name (optional)"); initial: root.aFullname
                        onTextChanged: root.aFullname = text
                    }
                }
                Row {
                    spacing: 18
                    Field {
                        label: root.t("Password"); secret: true
                        onTextChanged: root.aPass = text
                    }
                    Field {
                        label: root.t("Password again"); secret: true
                        hint: root.aPass2.length > 0 && root.aPass !== root.aPass2 ? root.t("They do not match") : ""
                        onTextChanged: root.aPass2 = text
                    }
                }
                Column {
                    spacing: 6
                    Text { text: root.t("Desktop"); color: root.cDim; font.pixelSize: 12 }
                    Row {
                        spacing: 6
                        // Only honest while synui is ticked on the Software
                        // page. Choosing it otherwise writes desktop=synui
                        // against comp_synui=no, which the script refuses by
                        // name — better to refuse the click than to let the
                        // install stop twenty minutes later.
                        Choice {
                            width: Math.max(200, implicitWidth); text: root.t("SynapseUI")
                            subtext: root.pickOn("comp_synui") ? root.t("the native compositor")
                                                               : root.t("synui is not selected")
                            enabled: root.pickOn("comp_synui")
                            opacity: root.pickOn("comp_synui") ? 1.0 : 0.45
                            checked: root.aDesktop === "synui"
                            onPicked: if (root.pickOn("comp_synui")) { root.aDesktop = "synui"; root.aDesktopChosen = true }
                        }
                        Choice {
                            width: Math.max(150, implicitWidth); text: root.t("KDE Plasma")
                            checked: root.aDesktop === "kde"
                            onPicked: { root.aDesktop = "kde";   root.aDesktopChosen = true }
                        }
                        Choice {
                            width: Math.max(130, implicitWidth); text: root.t("GNOME")
                            checked: root.aDesktop === "gnome"
                            onPicked: { root.aDesktop = "gnome"; root.aDesktopChosen = true }
                        }
                        Choice {
                            width: Math.max(130, implicitWidth); text: root.t("None"); subtext: root.t("headless")
                            checked: root.aDesktop === "tty"
                            onPicked: { root.aDesktop = "tty";   root.aDesktopChosen = true }
                        }
                    }
                }
            }

            // ── 4: Region ───────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 14
                visible: root.page === 4
                Head {
                    title: root.t("Language, keyboard and time")
                    blurb: root.t("Pick a language and the other three follow it. The console keymap "
                        + "and the desktop layout are separate on purpose — Swedish is "
                        + "'sv-latin1' to the console and 'se' to the desktop — so they can be "
                        + "changed on their own afterwards.")
                }
                Row {
                    spacing: 18
                    Selector {
                        label: root.t("Language")
                        caption: root.aLangKnown && root.aLangLabel
                                 ? root.aLangLabel + "  —  " + root.aLocale
                                 : root.aLocale
                        hint: root.aLangKnown ? root.t("sets the keyboard and the fonts too")
                                              : root.t("typed by hand — fonts cover as much as possible")
                        onOpened: root.openPicker(
                            "language", root.t("Language"),
                            root.t("Sets the locale, both keyboard names and the font pack. "
                                 + "Any locale glibc has can be typed instead."),
                            root.aLocale)
                    }
                    Selector {
                        label: root.t("Timezone")
                        caption: root.withDescription(root.timezones, root.aTz)
                        onOpened: root.openPicker(
                            "timezone", root.t("Timezone"),
                            root.t("The common zones first, then every name tzdata ships."),
                            root.aTz)
                    }
                }
                Row {
                    spacing: 18
                    Selector {
                        label: root.t("Console keymap")
                        caption: root.aKeymap
                        hint: root.t("loadkeys — the text console and the greeter")
                        onOpened: root.openPicker(
                            "keymap", root.t("Console keymap"),
                            root.t("Every keymap this image can load. This one names a file "
                                 + "loadkeys has to find, which is why it is not the same list "
                                 + "as the desktop layout."),
                            root.aKeymap)
                    }
                    Selector {
                        label: root.t("Desktop layout")
                        caption: root.withDescription(root.xkbLayouts, root.aXkb)
                        hint: root.t("XKB — the compositor")
                        onOpened: root.openPicker(
                            "xkb", root.t("Desktop keyboard layout"),
                            root.t("The layouts xkbcommon can compile. 'uk' is a console keymap "
                                 + "and not a layout here — the layout is 'gb'."),
                            root.aXkb)
                    }
                }
            }

            // ── 5: Summary ──────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 12
                visible: root.page === 5
                Head {
                    title: root.t("Read this back")
                    blurb: root.t("Nothing has been written yet. The next button is the one that starts.")
                }
                Rectangle {
                    width: parent.width
                    height: 44
                    radius: 6
                    color: Qt.rgba(root.cErr.r, root.cErr.g, root.cErr.b, 0.14)
                    border.width: 1
                    border.color: root.cErr
                    Text {
                        anchors.centerIn: parent
                        text: root.aMode === "erase"
                              ? root.tf("EVERY PARTITION ON %1 WILL BE DELETED", root.aDisk)
                              : root.tf("SynapseOS will be installed into the free space on %1",
                                        root.aDisk)
                        color: root.cText
                        font.pixelSize: 14
                        font.bold: true
                    }
                }
                Grid {
                    id: sumGrid
                    // Explicit, so the cells can be sized from it: a cell width
                    // derived from a Grid whose own width is derived from its
                    // cells is a loop.
                    width: parent.width
                    columns: 2
                    columnSpacing: 24
                    rowSpacing: 6
                    Repeater {
                        // A function, not a literal, so the row set can depend on
                        // the answers. The binding still re-evaluates: QML records
                        // every property the call reads, the same way the
                        // selectedDisk() call already relied on.
                        model: root.summaryRows()
                        Row {
                            width: (sumGrid.width - sumGrid.columnSpacing) / 2
                            spacing: 10
                            Text {
                                text: modelData[0]; color: root.cDim
                                font.pixelSize: 13; width: 96
                            }
                            Text {
                                text: modelData[1]; color: root.cText; font.pixelSize: 13
                                // A summary that runs off the edge of the panel is
                                // not a read-back. Half a cell is enough for every
                                // value here; the ones that need a whole line are
                                // below.
                                width: parent.width - 106
                                elide: Text.ElideRight
                            }
                        }
                    }
                }
                Text {
                    visible: root.spaceShort
                    width: parent.width
                    text: root.tf("This selection may not fit: it needs about %1 GiB and there are "
                                + "%2 GiB. Go back and choose a smaller AI model or fewer packages, "
                                + "or use a larger disk.", root.spaceNeed, root.spaceHave)
                    color: root.cWarn
                    font.pixelSize: 13
                    font.bold: true
                    wrapMode: Text.WordWrap
                }
                // Custom's answers, one full-width line each and wrapped rather
                // than elided: they are the part of this page that is not
                // recoverable from a glance at the disk.
                Column {
                    width: parent.width
                    spacing: 6
                    visible: root.aPreset === "custom"
                    Rectangle { width: parent.width; height: 1; color: root.cLine }
                    Repeater {
                        model: root.customRows()
                        Row {
                            width: sumGrid.width
                            spacing: 10
                            Text {
                                text: modelData[0]; color: root.cDim
                                font.pixelSize: 13; width: 96
                            }
                            Text {
                                text: modelData[1]
                                color: modelData[1].indexOf("WITHOUT") === 0 ? root.cWarn : root.cText
                                font.pixelSize: 13
                                width: parent.width - 106
                                wrapMode: Text.WordWrap
                            }
                        }
                    }
                }
            }

            // ── 6: Install ──────────────────────────────────────────────────
            Column {
                anchors.fill: parent
                anchors.margins: 24
                spacing: 12
                visible: root.page === 6
                Head {
                    title: root.finished ? (root.exitCode === 0 ? root.t("SynapseOS is installed")
                                                                : root.t("The install stopped"))
                                         : root.t("Installing SynapseOS")
                    blurb: root.finished && root.exitCode === 0
                           ? root.t("Reboot and remove the installation media.")
                           : root.finished ? root.t("The log below is the whole story — the last lines say why.")
                           : root.t("This takes a while: the base system and the packages are downloaded, "
                                  + "and an AI model is gigabytes on its own.")
                }
                Rectangle {
                    width: parent.width
                    height: 28
                    radius: 4
                    color: Qt.rgba(1, 1, 1, 0.05)
                    clip: true

                    // Along the bottom of the status strip, running for as
                    // long as the install is.
                    ProgressTrack {
                        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
                        active: root.running
                        visible: active
                    }

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: root.lastLine
                        color: root.finished && root.exitCode !== 0 ? root.cErr : root.cText
                        font.pixelSize: 12
                        elide: Text.ElideRight
                        width: parent.width - 20
                    }
                }
                Rectangle {
                    width: parent.width
                    height: parent.height - y
                    radius: 6
                    color: root.isLight ? "#ffffff" : Qt.rgba(0, 0, 0, 0.25)
                    border.width: 1
                    border.color: root.cLine
                    clip: true
                    ListView {
                        // A view that scrolls says so — see SynScrollBar above.
                        ScrollBar.vertical: SynScrollBar {}
                        id: logView
                        anchors.fill: parent
                        anchors.margins: 8
                        model: logModel
                        clip: true
                        delegate: Text {
                            required property string line
                            text: line
                            color: root.cDim
                            font.family: "monospace"
                            font.pixelSize: 11
                            width: logView.width
                            wrapMode: Text.NoWrap
                            elide: Text.ElideRight
                        }
                    }
                }
            }
        }

        // ── Footer ──────────────────────────────────────────────────────────
        Item {
            id: foot
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 16
            height: 40

            Text {
                id: problem
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: root.pageProblem(root.page)
                color: root.cWarn
                font.pixelSize: 12
                width: parent.width - 320
                elide: Text.ElideRight
            }

            Row {
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8

                Btn {
                    text: root.t("Back")
                    visible: root.page > 0 && root.page < 6
                    onClicked: root.page--
                }
                Btn {
                    text: root.t("Next")
                    primary: true
                    visible: root.page < 5
                    canPress: root.pageProblem(root.page) === ""
                    onClicked: root.page++
                }
                Btn {
                    text: root.t("Install")
                    primary: true
                    visible: root.page === 5
                    // Re-checked here as well as on page 0: the link can drop
                    // while the form is being filled in, and this is the last
                    // moment before the script is handed answers it will refuse
                    // — with wifi_picker=no, it dies rather than retrying.
                    canPress: root.netOk
                    onClicked: root.startInstall()
                }
                Btn {
                    text: root.t("Reboot")
                    primary: true
                    visible: root.page === 6 && root.finished && root.exitCode === 0
                    onClicked: rebootProc.running = true
                }
                Btn {
                    text: root.t("Close")
                    visible: root.page === 6 && root.finished
                    onClicked: Qt.quit()
                }
            }
        }

        // ── The picker sheet ────────────────────────────────────────────────
        //
        // Last child of the frame, so it is drawn over the body AND the footer:
        // a sheet the Next button can be clicked through is a sheet that changes
        // the page underneath it while it is open.
        Rectangle {
            id: scrim
            anchors.fill: parent
            color: Qt.rgba(0, 0, 0, 0.45)
            visible: root.pickKey !== ""

            // Closes on a click outside the sheet, and swallows every click that
            // would otherwise reach the form.
            MouseArea {
                anchors.fill: parent
                onClicked: root.closePicker()
            }

            Rectangle {
                id: sheet
                anchors.centerIn: parent
                width: Math.min(600, parent.width - 48)
                height: Math.min(460, parent.height - 48)
                radius: 8
                color: root.cPanel
                border.width: 1
                border.color: root.cLine

                // Declared BEFORE the content, so it sits under it: this one only
                // stops a click on the sheet's own background from reaching the
                // scrim's close handler. Declared after, it would swallow the
                // rows' clicks instead and nothing would ever be selectable.
                MouseArea { anchors.fill: parent }

                Column {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10

                    Text {
                        text: root.pickTitle
                        color: root.cText
                        font.pixelSize: 16
                        font.bold: true
                    }
                    Text {
                        text: root.pickNote
                        color: root.cDim
                        font.pixelSize: 11
                        width: parent.width
                        wrapMode: Text.WordWrap
                        visible: root.pickNote !== ""
                    }

                    // The filter box IS the free-text field. Whatever is typed
                    // here either narrows the list or becomes the answer through
                    // the row at the bottom — so the sheet never takes away what
                    // the text installer's "Other" offers.
                    Rectangle {
                        width: parent.width
                        height: 32
                        radius: 5
                        color: root.isLight ? "#ffffff" : Qt.rgba(1, 1, 1, 0.05)
                        border.width: 1
                        border.color: filterInput.activeFocus ? root.cAccent : root.cLine
                        TextInput {
                            id: filterInput
                            anchors.fill: parent
                            anchors.margins: 8
                            verticalAlignment: TextInput.AlignVCenter
                            color: root.cText
                            font.pixelSize: 14
                            selectByMouse: true
                            clip: true
                            // One direction only. `text: root.pickFilter` as well
                            // would look tidier and be a lie: assigning text
                            // below (to clear it) BREAKS that binding, and from
                            // then on the box and the filter it drives disagree
                            // whenever anything but typing changes pickFilter.
                            // The field owns the text; pickFilter follows it.
                            onTextChanged: root.pickFilter = text
                            // Opening the sheet is asking for the keyboard: the
                            // list is 599 rows and the answer is three letters.
                            Connections {
                                target: root
                                function onPickKeyChanged() {
                                    if (root.pickKey !== "") {
                                        filterInput.text = ""
                                        filterInput.forceActiveFocus()
                                    }
                                }
                            }
                            Keys.onEscapePressed: root.closePicker()
                            // Enter takes the first row, or the typed value when
                            // nothing matches — the two things Enter can mean
                            // here, in the order they are on screen.
                            Keys.onReturnPressed: {
                                if (root.pickFiltered.length > 0) {
                                    const o = root.pickFiltered[0]
                                    root.applyPick(o.value, o)
                                } else if (root.pickTyped !== "") {
                                    root.applyPick(root.pickTyped, null)
                                }
                            }
                            Text {
                                anchors.fill: parent
                                verticalAlignment: Text.AlignVCenter
                                text: root.t("type to filter, or type a name that is not listed")
                                color: root.cDim
                                font.pixelSize: 13
                                visible: filterInput.text === ""
                            }
                        }
                    }

                    Rectangle {
                        width: parent.width
                        // Fills what the title, the note, the filter box and the
                        // typed-value row leave: `parent.height - y` is the
                        // remaining space in a Column, and the row below it is
                        // subtracted only when it is on screen.
                        height: parent.height - y - (typedRow.visible ? typedRow.height + parent.spacing : 0)
                        radius: 6
                        color: root.isLight ? "#ffffff" : Qt.rgba(0, 0, 0, 0.2)
                        border.width: 1
                        border.color: root.cLine
                        clip: true

                        ListView {
                            // A view that scrolls says so — see SynScrollBar above.
                            ScrollBar.vertical: SynScrollBar {}
                            id: pickList
                            anchors.fill: parent
                            anchors.margins: 4
                            model: root.pickFiltered
                            clip: true
                            // The current answer, in view the moment the sheet
                            // opens — a picker that opens at the top of 599 rows
                            // does not show what is already chosen.
                            Connections {
                                target: root
                                function onPickOptionsChanged() {
                                    for (let i = 0; i < root.pickFiltered.length; i++) {
                                        if (root.pickFiltered[i].value === root.pickCurrent) {
                                            pickList.positionViewAtIndex(i, ListView.Center)
                                            return
                                        }
                                    }
                                    pickList.positionViewAtBeginning()
                                }
                            }
                            delegate: Rectangle {
                                id: prow
                                required property var modelData
                                width: pickList.width
                                height: 30
                                radius: 4
                                color: prow.modelData.value === root.pickCurrent
                                       ? Qt.rgba(root.cAccent.r, root.cAccent.g, root.cAccent.b, 0.16)
                                       : pma.containsMouse ? Qt.rgba(1, 1, 1, 0.06) : "transparent"
                                Row {
                                    anchors.left: parent.left
                                    anchors.leftMargin: 8
                                    anchors.right: parent.right
                                    anchors.rightMargin: 8
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: 10
                                    Text {
                                        text: prow.modelData.value
                                        color: root.cText
                                        font.pixelSize: 13
                                        font.family: "monospace"
                                    }
                                    Text {
                                        text: prow.modelData.label ? prow.modelData.label : ""
                                        color: root.cDim
                                        font.pixelSize: 12
                                    }
                                }
                                MouseArea {
                                    id: pma
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.applyPick(prow.modelData.value, prow.modelData)
                                }
                            }
                        }

                        Text {
                            anchors.centerIn: parent
                            width: parent.width - 24
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                            text: root.pickOptions.length === 0
                                  ? root.t("Nothing to list on this image — type the name instead.")
                                  : root.t("Nothing matches — the row below uses what you typed.")
                            color: root.cDim
                            font.pixelSize: 12
                            visible: root.pickFiltered.length === 0
                        }
                    }

                    Rectangle {
                        id: typedRow
                        width: parent.width
                        height: 32
                        radius: 6
                        visible: root.pickTyped !== ""
                        color: tma.containsMouse ? Qt.rgba(1, 1, 1, 0.10) : Qt.rgba(1, 1, 1, 0.05)
                        border.width: 1
                        border.color: root.cAccent
                        Text {
                            anchors.centerIn: parent
                            text: root.tf("Use “%1” as typed", root.pickTyped)
                            color: root.cText
                            font.pixelSize: 13
                        }
                        MouseArea {
                            id: tma
                            anchors.fill: parent
                            hoverEnabled: true
                            cursorShape: Qt.PointingHandCursor
                            onClicked: root.applyPick(root.pickTyped, null)
                        }
                    }
                }
            }
        }
    }

    Process {
        id: rebootProc
        command: ["systemctl", "reboot"]
        running: false
    }
}
