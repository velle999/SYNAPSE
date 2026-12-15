/* syn-settings — the writes.
 *
 * Every one of these hands the actual change to a systemd tool that does its
 * own polkit check. That is the whole security design and it is worth stating
 * plainly: this binary is NOT setuid, ships NO polkit policy of its own, and
 * adds no privilege. If localectl would have refused you at a terminal, it
 * refuses you here, for the same reason, with the same prompt.
 *
 * The alternative — a policy file granting "org.synapseos.settings.modify" and
 * a helper that writes /etc directly — is how a settings app becomes the most
 * interesting attack surface on the machine.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "synsettings.h"
#include "i18n.h"

#include <ctype.h>
#include <stdlib.h>
#include <string.h>
#include <arpa/inet.h>
#include <netinet/in.h>

static int refuse(const char *msg)
{
	fprintf(stderr, "syn-settings: %s\n", msg);
	return 2;
}

/* A value that reaches a command line has to be checked here, because the
 * tools downstream are forgiving in ways that matter: a keymap name is not a
 * path and a timezone is not an option. execvp means no shell, so this is not
 * about quoting — it is about not passing "--something" as a positional
 * argument to a tool that would then read it as a flag. */
static int sane_value(const char *v)
{
	if (!v || !*v) return 0;
	if (v[0] == '-') return 0;
	for (const char *p = v; *p; p++) {
		if ((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
		    (*p >= '0' && *p <= '9') ||
		    *p == '_' || *p == '-' || *p == '.' || *p == '/' || *p == '+')
			continue;
		return 0;
	}
	return 1;
}

/* The names the assistant answers to.
 *
 * Written here rather than handed to a tool, because there is no verb for it:
 * vibe's matcher reads wake.state directly. ⚠ Refused EMPTY — a wake.state with
 * no words in it is an assistant that cannot be woken at all, and the file
 * being present is exactly what stops the matcher falling back to its built-in
 * pair. "Delete the file" is the way back, and the message says so.
 *
 * Its own validator, because this is the one value in this app that legally
 * contains commas and spaces. Letters only otherwise: a wake word is something
 * a person SAYS, so punctuation in it could never be matched against a
 * transcription anyway.
 */
static int set_wake_words(const char *val)
{
	int any = 0;
	for (const char *p = val; *p; p++) {
		if (*p == ',' || *p == ' ')
			continue;
		if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z')))
			return refuse("a wake word is letters only, "
			              "separated by commas");
		any = 1;
	}
	if (!any)
		return refuse("wake-words needs at least one word "
		              "(delete ~/.config/synui/wake.state to go back to "
		              "the default)");

	char cfg[384], path[512], body[512];
	config_home(cfg, sizeof cfg);
	if (!cfg[0])
		return refuse("cannot find the config directory");
	snprintf(path, sizeof path, "%s/synui/wake.state", cfg);
	snprintf(body, sizeof body,
	         "# The names the assistant answers to. Comma separated.\n"
	         "words = %s\n", val);
	ensure_parent(path);
	if (write_atomic(path, body) != 0)
		return refuse("could not write wake.state");
	printf("wake words: %s\n", val);
	return 0;
}


int do_set(int argc, char **argv)
{
	/* Before the argument count and before the general value filter, because
	 * this one takes a role AND an application and validates the application
	 * where it is used — a .desktop name is checked by looking for the file,
	 * which is a stronger test than any character class. */
	if (argc >= 1 && !strcmp(argv[0], "app"))
		return do_set_app(argc - 1, argv + 1);

	if (argc < 2) return refuse("set needs a key and a value");

	const char *key = argv[0];
	const char *val = argv[1];

	/* ⛔ BEFORE sane_value(), AND ONLY THIS KEY. The generic gate rejects a
	 * comma, because almost every value here is handed to an external command
	 * and a comma is one of the characters that guard exists for. `wake-words`
	 * is a COMMA-SEPARATED LIST that reaches no command at all — it is written
	 * to a file this function writes itself — so the gate refuses every legal
	 * input for it and the row advertises a control that cannot be used.
	 *
	 * That is the dead-button failure in a new disguise, found by trying the
	 * exact value the row's own help text suggests. Loosening sane_value()
	 * instead would weaken the guard for the thirty keys that DO exec.
	 */
	if (!strcmp(key, "wake-words"))
		return set_wake_words(val);

	/* ⛔ BEFORE sane_value() TOO, for the same reason as wake-words: a login
	 * command has spaces in it, and it reaches no exec here — startup.c writes
	 * it into synuirc after its own checks, which are synui's rules for that
	 * line (length, one line, no ` #`). Every other value its keys take is
	 * on/off/remove, checked against that list; a unit name arrives in the KEY
	 * and is checked by name before it reaches systemctl. */
	{
		int rc = startup_set(key, val);
		if (rc >= 0) return rc;
	}

	if (!sane_value(val))
		return refuse("value rejected: letters, digits, . _ - / + only, "
		              "and it may not begin with '-'");

	if (!strcmp(key, "assistant-backend"))
		return assistant_set_backend(argc > 1 ? argv[1] : NULL);

	if (!strcmp(key, "keymap")) {
		char *a[] = { (char *)"localectl", (char *)"set-keymap",
		              (char *)val, NULL };
		return run_or_show(a);
	}
	if (!strcmp(key, "xkb")) {
		/* Variant is optional and separate: set-x11-keymap takes them as
		 * distinct arguments, and folding "us,intl" into one string is the
		 * mistake that produces a layout nobody asked for. */
		if (argc >= 3) {
			if (!sane_value(argv[2]))
				return refuse("variant rejected");
			char *a[] = { (char *)"localectl", (char *)"set-x11-keymap",
			              (char *)val, (char *)"", (char *)argv[2], NULL };
			return run_or_show(a);
		}
		char *a[] = { (char *)"localectl", (char *)"set-x11-keymap",
		              (char *)val, NULL };
		return run_or_show(a);
	}
	if (!strcmp(key, "locale")) {
		char *a[] = { (char *)"localectl", (char *)"set-locale",
		              (char *)val, NULL };
		return run_or_show(a);
	}
	/* ── The machine's name ──────────────────────────────────────────────
	 *
	 * `hostnamectl` does its own polkit check, exactly as localectl and
	 * timedatectl do above — so this stays a settings app that runs a
	 * systemd tool rather than one that ships a way to become root.
	 *
	 * ⚠ VALIDATED HERE ANYWAY, and more narrowly than sane_value: a hostname
	 * is not a filename. Letters, digits, hyphen and dot, no leading or
	 * trailing hyphen or dot, 63 characters. systemd would reject a bad one
	 * too — but it would reject it with an exit code, and "hostnamectl exited
	 * 1" is not a sentence that tells anybody what was wrong with what they
	 * typed.
	 *
	 * ⚠ Worth doing at all because EVERY SynapseOS install is `synapse`: two
	 * on one network and Avahi renames one of them `synapse-2.local`, with no
	 * say in which, and the .local address stops being stable. */
	if (!strcmp(key, "hostname")) {
		size_t n = strlen(val);
		if (n > 63) return refuse("a hostname is at most 63 characters");
		if (val[0] == '-' || val[0] == '.' || val[n - 1] == '-' || val[n - 1] == '.')
			return refuse("a hostname may not begin or end with '-' or '.'");
		for (const char *p = val; *p; p++) {
			if ((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
			    (*p >= '0' && *p <= '9') || *p == '-' || *p == '.')
				continue;
			return refuse("a hostname takes letters, digits, '-' and '.' only");
		}
		char *a[] = { (char *)"hostnamectl", (char *)"set-hostname",
		              (char *)val, NULL };
		return run_or_show(a);
	}

	/* The desktop's accent, on the RGB hardware. syn-rgb(1) owns the state,
	 * the systemd path unit and the hardware; this is the switch, and it is
	 * the SAME command the control panel's row runs — one owner, two doors.
	 *
	 * ⚠ No privilege anywhere: the lights are a user's own session, so this
	 * is the one write in this file that does not go through a tool with a
	 * polkit check because there is nothing to check. */
	if (!strcmp(key, "rgb")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("rgb takes on or off");
		char *a[] = { (char *)"syn-rgb", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "timezone")) {
		char *a[] = { (char *)"timedatectl", (char *)"set-timezone",
		              (char *)val, NULL };
		return run_or_show(a);
	}
	/* The radios. Both go through the tool that owns the device and does its
	 * own polkit check — nmcli for wifi, bluetoothctl for the adapter — for
	 * the same reason localectl handles the keymap.
	 *
	 * Deliberately NOT rfkill: it needs root outright, so a button wired to it
	 * would fail for the user it exists to serve. rfkill's soft/hard block
	 * stays a READ on the Bluetooth pane, because a hard block is a physical
	 * switch and no amount of software can clear it — showing it is the point,
	 * offering to toggle it would be a lie. */
	/* The AI backend. Handed straight to synui-ai-backend(1), which owns
	 * every part of making this stick — off has to MASK synapd.socket and
	 * synapd.service, not stop them, and record the choice outside /run. Four
	 * separate resurrection paths were closed in that helper; a second
	 * implementation here would reopen all four.
	 *
	 * The helper self-elevates with `sudo -n` for the writes, so this stays a
	 * plain exec and the privilege question is answered in one place. */
	if (!strcmp(key, "ai-backend")) {
		if (strcmp(val, "gpu") && strcmp(val, "cpu") && strcmp(val, "off"))
			return refuse("ai-backend takes gpu, cpu or off");
		if (!have_cmd("synui-ai-backend"))
			return refuse("synui-ai-backend is not installed "
			              "(it ships with the synui package)");
		char *a[] = { (char *)"synui-ai-backend", (char *)val, NULL };
		return run_or_show(a);
	}

	/* ── Speech ────────────────────────────────────────────────────────
	 *
	 * ⛔ EVERY ONE OF THESE HAS A ROW IN speech.c THAT NAMES IT. A pane that
	 * emits an action token with no verb here draws a control that does
	 * nothing when pressed — the dead-button failure this app has had before.
	 * If a row is added there, a case belongs here in the same commit.
	 *
	 * All of them go through the owning tool rather than writing the state
	 * file: `syn-speak on` also starts the announcer, `vibe wake on` also
	 * enables the user unit, and `syn-speak rate` speaks a sample so the
	 * number means something. A settings app that wrote the key and stopped
	 * would leave a desktop that is silent while its switch says On. */
	if (!strcmp(key, "screen-reader")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("screen-reader takes on or off");
		if (!have_cmd("syn-speak"))
			return refuse("syn-speak is not installed "
			              "(it ships with the synui package)");
		char *a[] = { (char *)"syn-speak", (char *)val, NULL };
		return run_or_show(a);
	}

	/* ── syn-remote ───────────────────────────────────────────────────── */
	/*
	 * ⚠ THROUGH syn-remote, never by writing its files. `syn-remote on` also
	 * makes the TLS certificate and the password on first use, enables the user
	 * unit and starts it; a settings app that flipped a key and stopped would
	 * leave a switch reading On with nothing listening.
	 */
	if (!strcmp(key, "remote-desktop")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("remote-desktop takes on or off");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed "
			              "\xc2\xb7 synpkg install syn-remote");
		char *a[] = { (char *)"syn-remote", (char *)val, NULL };
		return run_or_show(a);
	}

	/*
	 * ⛔ THE OTHER WAY IN, AND IT IS NOT THE SAME SWITCH. `remote-desktop` is
	 * VNC on loopback by default; this one is a video stream that binds every
	 * interface and announces itself over mDNS, because there is no
	 * loopback-only streaming host. Two switches because they are two servers
	 * and either can be on without the other — one switch with a mode would be
	 * a switch that turns something off nobody asked it to.
	 */
	if (!strcmp(key, "remote-stream")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("remote-stream takes on or off");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed "
			              "\xc2\xb7 synpkg install syn-remote");
		char *a[] = { (char *)"syn-remote", (char *)"stream", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "remote-stream-display")) {
		/* syn-remote's own words again: `virtual` is a head with no cable
		 * behind it, `auto` is whichever screen synui calls primary. */
		if (strcmp(val, "virtual") && strcmp(val, "auto"))
			return refuse("remote-stream-display takes virtual or auto");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed");
		char *a[] = { (char *)"syn-remote", (char *)"stream",
		              (char *)"display", (char *)val, NULL };
		return run_or_show(a);
	}

	/* ⚠ A PIN, NOT A SETTING — `set` is simply the verb this binary takes
	 * input through. syn-remote does the talking to sunshine and reports a
	 * wrong or expired PIN as a failure, which run_or_show passes on. Checked
	 * for shape here too, so a stray keystroke never reaches another tool. */
	if (!strcmp(key, "remote-stream-pair")) {
		size_t n = strlen(val);
		if (n < 4 || n > 8 || strspn(val, "0123456789") != n)
			return refuse("remote-stream-pair takes the digits Moonlight shows");
		/* ⚠ THE ADDRESS ONLY CHOOSES. With two Moonlight clients waiting at
		 * once, syn-remote will not guess which one the PIN is for — the PIN
		 * is the key that client's pairing is encrypted with, and offering it
		 * to the other fails that one — so it refuses and lists both
		 * addresses. The window had nowhere to give one back. An address
		 * literal and nothing else, checked by inet_pton rather than by a
		 * character class, because it is handed on as an argument. */
		const char *from = argc > 2 && argv[2][0] ? argv[2] : NULL;
		if (from) {
			unsigned char ab[sizeof(struct in6_addr)];
			if (inet_pton(AF_INET, from, ab) != 1 &&
			    inet_pton(AF_INET6, from, ab) != 1)
				return refuse("remote-stream-pair takes an IP address after the PIN");
		}
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed");
		char *a[] = { (char *)"syn-remote", (char *)"stream",
		              (char *)"pair", (char *)val, (char *)from, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "remote-stream-solo")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("remote-stream-solo takes on or off");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed");
		char *a[] = { (char *)"syn-remote", (char *)"stream",
		              (char *)"solo", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "remote-scope")) {
		/* ⛔ THE VALUES ARE syn-remote's OWN WORDS, not the row's. The row
		 * draws "this machine only" and "the network" because that is what a
		 * person needs to read; what travels here is `local` and `lan`, which
		 * is what the tool takes — and translating one would break the other. */
		if (strcmp(val, "local") && strcmp(val, "lan"))
			return refuse("remote-scope takes local or lan");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed");
		char *a[] = { (char *)"syn-remote", (char *)"listen", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "remote-auth")) {
		if (strcmp(val, "pam") && strcmp(val, "password"))
			return refuse("remote-auth takes pam or password");
		if (!have_cmd("syn-remote"))
			return refuse("syn-remote is not installed");
		char *a[] = { (char *)"syn-remote", (char *)"auth", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "wake-word")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("wake-word takes on or off");
		if (!have_cmd("vibe"))
			return refuse("vibe is not installed \xc2\xb7 synpkg install vibe");
		/* ⚠ `on` here OPENS A MICROPHONE and keeps it open. vibe prints what
		 * it has done; this does not add a second sentence, because the one
		 * place that should describe it is the one that owns it. */
		char *a[] = { (char *)"vibe", (char *)"wake", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "speech-rate") || !strcmp(key, "speech-volume")) {
		char *end = NULL;
		long n = strtol(val, &end, 10);
		if (!*val || (end && *end))
			return refuse("that is not a number");
		int rate = !strcmp(key, "speech-rate");
		if (rate ? (n < 80 || n > 450) : (n < 0 || n > 100))
			return refuse(rate ? "speech-rate takes 80 to 450"
			                   : "speech-volume takes 0 to 100");
		if (!have_cmd("syn-speak"))
			return refuse("syn-speak is not installed "
			              "(it ships with the synui package)");
		char *a[] = { (char *)"syn-speak",
		              (char *)(rate ? "rate" : "volume"), (char *)val, NULL };
		return run_or_show(a);
	}

	/* The firewall.
	 *
	 * ⚠ THROUGH synnet, not by writing /etc/synnet/firewall here. Off is two
	 * operations that have to happen together — record the preference AND take
	 * the chain down — and synnet already does both in one place. Writing only
	 * the file from here would leave the chain up until the daemon next looked;
	 * writing only the chain would have the daemon put it back within the
	 * minute. A second implementation gets exactly one of those wrong.
	 *
	 * pkexec, as the boot pane does: loading an nftables chain needs root, and
	 * no polkit policy of our own ships — so pkexec demands admin
	 * authentication, which is the right bar for the one setting in this app
	 * that makes the machine less safe. */
	/* Fingerprint for sudo — sudo's own PAM stack, so fprint.c hands it to
	 * the one script that owns that line, under pkexec. */
	if (!strcmp(key, "sudo-fingerprint"))
		return fprint_set_sudo(val);

	/* An account's finger picker (Users) — the finger is a token from the
	 * allowlist, checked again where it is used. */
	{
		int rc = users_set(key, val);
		if (rc >= 0) return rc;
	}

	/* kernel-enforce and apparmor: root-owned files with no systemd tool in
	 * front of them, so security.c asks pkexec, as boot.c and users.c do. */
	{
		int rc = security_set(key, val);
		if (rc >= 0) return rc;
	}

	/* A network's trust — through synnet, which records it and re-applies the
	 * firewall in one step, under pkexec like the firewall switch. The uuid is
	 * checked here too: it lands in argv, never a shell, but a key that is not
	 * one is refused rather than handed on. */
	if (!strncmp(key, "network/", 8)) {
		const char *u = key + 8;
		int okuuid = strlen(u) == 36;
		for (int i = 0; okuuid && i < 36; i++)
			okuuid = (i == 8 || i == 13 || i == 18 || i == 23)
			         ? u[i] == '-' : isxdigit((unsigned char)u[i]) != 0;
		if (!okuuid)
			return refuse("network/<uuid> takes a NetworkManager connection uuid");
		if (strcmp(val, "trusted") && strcmp(val, "untrusted"))
			return refuse("a network takes trusted or untrusted");
		if (!have_cmd("synnet"))
			return refuse("synnet is not installed — it is what applies the "
			              "firewall on this system");
		char *a[] = { (char *)"pkexec", (char *)"synnet",
		              (char *)(strcmp(val, "trusted") ? "--untrust-network"
		                                              : "--trust-network"),
		              (char *)u, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "firewall")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("firewall takes on or off");
		if (!have_cmd("synnet"))
			return refuse("synnet is not installed — it is what applies the "
			              "firewall on this system");
		char *a[] = { (char *)"pkexec", (char *)"synnet",
		              (char *)"--firewall", (char *)val, NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, N_("wifi"))) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("wifi takes on or off");
		char *a[] = { (char *)"nmcli", (char *)"radio", (char *)N_("wifi"),
		              (char *)val, NULL };
		return run_or_show(a);
	}
	if (!strcmp(key, "bluetooth")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("bluetooth takes on or off");
		char *a[] = { (char *)"bluetoothctl", (char *)"power",
		              (char *)val, NULL };
		return run_or_show(a);
	}

	/* The desktop clock's own three. Not a systemd tool and not privileged —
	 * this is the user's file in the user's config directory — but it goes
	 * through `set` like everything else so there is one write verb. */
	if (!strcmp(key, "time-format") || !strcmp(key, "time-seconds") ||
	    !strcmp(key, "date-format"))
		return do_set_clock(key, val);

	/* ── Malware scanning ──────────────────────────────────────────────
	 *
	 * ⛔ ONE SWITCH, ENABLE AND START, exactly as llama-api below. Two steps is
	 * how somebody ends up with a timer that is enabled and not running, or
	 * running now and gone after a reboot — and for the sweep in particular,
	 * `enable` alone leaves a machine that will scan itself in a week's time
	 * and has no scan of any kind until then.
	 *
	 * ⚠ systemctl DOES ITS OWN POLKIT CHECK, so these stay a settings app
	 * asking a systemd tool rather than a settings app that ships a way to
	 * become root. A user who cannot authorise gets the same refusal they would
	 * get at a terminal.
	 *
	 * ⚠ AND THE UNITS ARE NOT OURS TO REIMPLEMENT. syn-scan ships the timer and
	 * clamav ships the other two; this file knows their names and nothing else
	 * about them.
	 */
	if (!strcmp(key, "malware-scan")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("malware-scan takes on or off");
		if (!have_cmd("syn-scan"))
			return refuse("syn-scan is not installed "
			              "\xc2\xb7 synpkg install syn-scan");
		char *a[] = { (char *)"systemctl",
		              (char *)(strcmp(val, "on") ? "disable" : "enable"),
		              (char *)"--now",
		              (char *)"syn-scan.timer", NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "signature-updates")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("signature-updates takes on or off");
		char *a[] = { (char *)"systemctl",
		              (char *)(strcmp(val, "on") ? "disable" : "enable"),
		              (char *)"--now",
		              (char *)"clamav-freshclam.service", NULL };
		return run_or_show(a);
	}

	/* ⚠ THE ONE WITH A COST, AND THE ROW IN scan.c IS WHERE IT IS STATED:
	 * clamd holds the whole signature set resident, measured at 0.95 GB. It is
	 * off by default on this system for that reason and syn-scan does not need
	 * it — what it buys is a scan that starts instantly instead of spending
	 * five or six seconds reloading signatures on every run.
	 *
	 * ⛔ AND IT CANNOT START WITHOUT A DATABASE. Arch's clamav ships none, so
	 * on a machine where freshclam has not finished its first download this
	 * lands the unit in `failed` — which is systemd's message to relay, not a
	 * state to hide: the window shows what the unit actually says afterwards. */
	if (!strcmp(key, "scan-daemon")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("scan-daemon takes on or off");
		char *a[] = { (char *)"systemctl",
		              (char *)(strcmp(val, "on") ? "disable" : "enable"),
		              (char *)"--now",
		              (char *)"clamav-daemon.service", NULL };
		return run_or_show(a);
	}

	/* The loopback port that lets llama.cpp-shaped frontends reach synapd.
	 *
	 * ⛔ ONE SWITCH, enable AND start. The generic `unit` verb can do this in
	 * two steps, and two steps is how somebody ends up with a socket that is
	 * enabled and not listening — or listening now and gone after a reboot.
	 * Neither state is one anybody asked for.
	 *
	 * ⚠ THE SOCKET, NOT THE SERVICE. systemd starts the proxy on the first
	 * connection; enabling the service instead gets a proxy for a port nothing
	 * is listening on. */
	if (!strcmp(key, "llama-api")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("llama-api takes on or off");
		char *a[] = { (char *)"systemctl",
		              (char *)(strcmp(val, "on") ? "disable" : "enable"),
		              (char *)"--now",
		              (char *)"synapd-http-proxy.socket", NULL };
		return run_or_show(a);
	}

	if (!strcmp(key, "ntp")) {
		if (strcmp(val, "on") && strcmp(val, "off"))
			return refuse("ntp takes on or off");
		char *a[] = { (char *)"timedatectl", (char *)"set-ntp",
		              (char *)(strcmp(val, "on") ? "false" : "true"), NULL };
		return run_or_show(a);
	}

	return refuse("unknown key — try keymap, xkb, locale, timezone, ntp, "
	              "time-format, time-seconds, date-format, wifi, bluetooth, "
	              "malware-scan, signature-updates, scan-daemon, "
	              "kernel-enforce or llama-api");
}

/* Bring a single interface up or down.
 *
 * This is what was missing: the pane had a Wi-Fi RADIO toggle and nothing at
 * all for the wired link, so on a desktop whose only connection is ethernet
 * the Network pane could not change one thing. `nmcli device` covers both —
 * a radio switch and a link are different controls and both belong here.
 */
int do_device(int argc, char **argv)
{
	if (argc < 2) return refuse("device needs connect|disconnect and a name");

	const char *act = argv[0], *dev = argv[1];

	if (strcmp(act, "connect") && strcmp(act, "disconnect"))
		return refuse("device action must be connect or disconnect");

	/* An interface name, not a path and not a flag. */
	if (!sane_value(dev)) return refuse("that does not look like an interface");

	/* Refusing loopback here rather than letting NetworkManager do it: taking
	 * lo down breaks everything that talks to itself, which on this machine is
	 * every daemon with a UNIX socket, and the error you would get back is
	 * about NetworkManager rather than about what you just broke. */
	if (!strcmp(dev, "lo")) return refuse("refusing to touch loopback");

	if (!have_cmd("nmcli"))
		return refuse("NetworkManager is not installed");

	char *a[] = { (char *)"nmcli", (char *)"device", (char *)act,
	              (char *)dev, NULL };
	return run_or_show(a);
}

/* A SESSION service: `unit --user <start|stop|restart> <name>`.
 *
 * ⛔ NO enable/disable HERE. Every user unit this window lists sits under the
 * switch that turns it on, and that switch runs its owner's own command —
 * `syn-remote stream on` also writes config, `off` also clears state. A second
 * Enable on the unit row would be a way round all of that which reads the same.
 *
 * ⚠ syn-remote's two servers stop THROUGH syn-remote. `syn-remote stop` also
 * deletes the file its connection count lives in, and a bare systemctl stop
 * leaves "Connected now: 1" on this page for a server that is not running.
 * Restart goes to systemd: `run` writes the count afresh as it starts. */
static int do_user_unit(const char *act, const char *unit)
{
	if (strcmp(act, "restart") && have_cmd("syn-remote")) {
		if (!strcmp(unit, "syn-remote.service")) {
			char *a[] = { (char *)"syn-remote", (char *)act, NULL };
			return run_or_show(a);
		}
		if (!strcmp(unit, "syn-remote-stream.service")) {
			char *a[] = { (char *)"syn-remote", (char *)"stream",
			              (char *)act, NULL };
			return run_or_show(a);
		}
	}
	char *a[] = { (char *)"systemctl", (char *)"--user", (char *)act,
	              (char *)unit, NULL };
	return run_or_show(a);
}

int do_unit(int argc, char **argv)
{
	int user = 0;
	if (argc > 0 && !strcmp(argv[0], "--user")) { user = 1; argc--; argv++; }

	if (argc < 2) return refuse("unit needs an action and a unit name");

	const char *act = argv[0];
	const char *unit = argv[1];

	if (user) {
		if (strcmp(act, "start") && strcmp(act, "stop") &&
		    strcmp(act, "restart"))
			return refuse("a session service takes start, stop or restart "
			              "\xc2\xb7 its switch is what enables it");
	} else if (strcmp(act, "enable") && strcmp(act, "disable") &&
	           strcmp(act, "start")  && strcmp(act, "stop") &&
	           strcmp(act, "restart"))
		return refuse("action must be enable, disable, start, stop or restart");

	if (!sane_value(unit) || !strchr(unit, '.'))
		return refuse("that does not look like a unit name");

	if (user) return do_user_unit(act, unit);

	/* --no-block is deliberately NOT passed. A settings pane that reports
	 * success the instant it asked, rather than when the unit actually came
	 * up, is how "enabled" ends up meaning nothing — which is exactly the
	 * failure this app was built to make visible. */
	char *a[] = { (char *)"systemctl", (char *)act, (char *)unit, NULL };
	return run_or_show(a);
}
