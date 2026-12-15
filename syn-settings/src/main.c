/* syn-settings — SynapseOS system settings.
 *
 * The configuration surface of this OS is spread across the control panel,
 * synuirc, the installer, systemd units, sysctl drop-ins and raw CLI, and
 * several of its worst bugs have been configuration bugs that nothing SHOWED:
 * sleep units present but disabled after a reinstall, the installer setting a
 * console keymap while the desktop read the xkb one, a shipped sysctl file
 * quietly overridden from /etc.
 *
 * So the first job of this app is not to change settings. It is to display
 * the true current state, from the authority that owns it, with the layer it
 * came from. Writing is the smaller half and is handed to tools that already
 * do their own authorisation.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "synsettings.h"
#include "config.h"

#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void usage(void)
{
	printf(
"syn-settings " SYNSETTINGS_VERSION " — SynapseOS system settings\n"
"\n"
"usage: syn-settings <command> [args]\n"
"\n"
"  gui [pane]        open the settings window (display, region, time, network,\n"
"                    bluetooth, power, apps, kernel, ai, assistant, fprint,\n"
"                    speech, remote, scan, system)\n"
"\n"
"  --rec display     connectors: kernel state beside what the compositor drives\n"
"  --rec region      keyboard layout and locale\n"
"  --rec time        the system clock — zone, NTP — and how the desktop\n"
"                    WRITES it: 12/24-hour, seconds, date order\n"
"  --rec power       sleep-critical units, sleep hooks, last suspend\n"
"  --rec remote      whether this desktop can be reached from another\n"
"                    machine, and from how far away\n"
"  --rec speech      the screen reader, the wake word, and the voice this\n"
"                    box can actually use\n"
"  --rec scan        the scheduled malware sweep, the engines behind it, and\n"
"                    what the last one found\n"
"  --rec security    the intrusion monitor, whether the kernel refuses\n"
"                    what its deny rules forbid, and AppArmor\n"
"  --rec ai         the AI backend switch, the units that can restart it,\n"
"                    and which model is on disk\n"
"  --rec system      identity, and WHERE configuration actually lives\n"
"  --rec network     interfaces and their addresses, a MAC per interface,\n"
"                    radios, and whether a firewall is up\n"
"  --rec bluetooth   adapter, radio blocks, and what is paired\n"
"  --rec kernel      every kernel on offer, which are installed, which runs\n"
"  --rec fprint      the fingerprint reader, and which fingers are enrolled\n"
"  --rec assistant   which service the assistant talks to, and its API key\n"
"  --rec apps        the default application for each role, and WHICH file\n"
"                    decided it — a choice and a fallback read the same\n"
"                    everywhere else\n"
"\n"
"  set keymap <map>          console keymap        (localectl)\n"
"  set xkb <layout> [var]    desktop layout        (localectl)\n"
"  set remote-stream-pair <PIN> [address]\n"
"                            pair a Moonlight client (syn-remote); the address\n"
"                            only when two are waiting at once\n"
"  set locale <LANG>         system locale         (localectl)\n"
"  set timezone <zone>       time zone             (timedatectl)\n"
"  set ntp on|off            network time          (timedatectl)\n"
"  set time-format 12|24     how the desktop writes the time\n"
"  set time-seconds on|off   seconds in the bar clock\n"
"  set malware-scan on|off   the weekly malware sweep (syn-scan.timer)\n"
"  set signature-updates on|off\n"
"                            keep the virus signatures current (freshclam)\n"
"  set scan-daemon on|off    hold the signature set in memory (clamd) — it\n"
"                            makes a scan start instantly and costs about a\n"
"                            gigabyte. Off unless you switch it on.\n"
"  set kernel-enforce on|off whether the kernel refuses what synguard's deny\n"
"                            rules forbid (on by default); asks for an\n"
"                            administrator through pkexec\n"
"  set apparmor on|off       AppArmor, from the next restart: adds or removes\n"
"                            it in lsm= on the kernel command line, regenerates\n"
"                            the boot entries, and enables apparmor.service;\n"
"                            asks for an administrator through pkexec\n"
"  set llama-api on|off      a llama.cpp-compatible port on 127.0.0.1:8080,\n"
"                            so frontends written for llama-server or the\n"
"                            OpenAI API can use the model synapd already\n"
"                            has loaded. Off unless you switch it on.\n"
"  set date-format <layout>  the date order — `syn-settings choices\n"
"                            date-format` lists them, with examples\n"
"  set app <role> <app>      default application for a role — the app is a\n"
"                            .desktop NAME, or a command for `terminal`\n"
"  unit <action> <name>      enable|disable|start|stop|restart (systemctl)\n"
"  unit --user <action> <name>   start|stop|restart a session service —\n"
"                            its switch in the pane is what enables it\n"
"  device connect|disconnect <if>   bring an interface up or down (nmcli)\n"
"  probe <connector>         ask the kernel to re-detect a display (needs root)\n"
"  bench [host]              measure how fast synapd answers, here or on\n"
"                            another machine over the LAN bridge\n"
"  modes <connector>         list the modes that output can take\n"
"  apps <role>               list the applications that could take a role\n"
"  choices <key>             list what a setting can be set TO, with an\n"
"                            example of each: time-format, date-format\n"
"  mode <connector> <mode>   set one, e.g. DP-3 2560x1440@144 (wlr-randr)\n"
"  pkg install|remove <k>    add or remove a kernel, through synpkg\n"
"  enroll <finger>           enrol a fingerprint (fprintd's token, e.g.\n"
"                            right-index-finger); asks for several swipes\n"
"  forget all                remove every fingerprint for this account\n"
"  user add <name> [--admin] a new account; the password is read from\n"
"                            SYN_SETTINGS_SECRET or stdin, never argv\n"
"  user password <name>      set an account's password (same way in)\n"
"  user promote|demote <name>  make it an administrator (wheel), or not\n"
"  user remove <name> [--files]  remove it, and its home with --files\n"
"  user enroll <name> <finger>   enrol a fingerprint for that account\n"
"  user forget-prints <name>     remove every fingerprint for it\n"
"                            Each asks for an administrator through pkexec.\n"
"  boot <kernel> [--loader <name>] --confirm\n"
"                            make an installed kernel BOOTABLE: grub-mkconfig,\n"
"                            kernel-install, or limine-mkinitcpio-hook,\n"
"                            whichever this machine's bootloader needs\n"
"  default <kernel> [--loader <name>] --confirm\n"
"                            make an installed kernel the one that BOOTS:\n"
"                            limine's default_entry, bootctl set-default, or\n"
"                            grub-set-default\n"
"\n"
"  -n, --dry-run     print what would be run, change nothing\n"
"      --reveal      print addresses in full. Every MAC and IP in the record\n"
"                    is masked (\xe2\x80\xa2\xe2\x80\xa2:\xe2\x80\xa2\xe2\x80\xa2:\xe2\x80\xa2\xe2\x80\xa2:\xe2\x80\xa2\xe2\x80\xa2:\xe2\x80\xa2\xe2\x80\xa2:\xe2\x80\xa2\xe2\x80\xa2) until this is passed;\n"
"                    the window has a button that does the same. Applies to\n"
"                    the network pane and to the Bluetooth addresses.\n"
"\n"
"Most writes are performed by a systemd tool that does its own polkit check;\n"
"this binary is not setuid and ships no polkit policy of its own. `boot` is\n"
"the exception in that it needs root outright, so it goes through pkexec —\n"
"which, with no policy shipped, means it asks for admin authentication. It\n"
"also refuses to do anything at all without --confirm.\n"
"\n"
"--rec prints TSV — a header line, then rows. `syn-settings --rec region |\n"
"column -t -s$'\\t'` is meant to be a useful thing to type.\n"
"\n"
"Exit status: 0 success, 1 failure, 2 refused (bad argument).\n");
}

/* The GUI is a separate process rendering the same TSV any other consumer
 * would parse, exactly as synpkg and synfiles do it. The C binary stays usable
 * on a headless box and over SSH, which is where a settings tool is often
 * needed most. */
static int cmd_gui(int argc, char **argv)
{
	if (!getenv("WAYLAND_DISPLAY") && !getenv("DISPLAY")) {
		fprintf(stderr, "syn-settings: no display — try `syn-settings --rec system`\n");
		return 1;
	}
	if (!have_cmd("quickshell")) {
		fprintf(stderr, "syn-settings: quickshell is not installed\n");
		return 1;
	}

	/* Which pane to open on travels in the environment: quickshell takes no
	 * arguments of its own, and the start menu wants to point separate
	 * entries at separate panes. An unknown name is ignored by the QML rather
	 * than refused here — failing to open the window over a typo is a poor
	 * trade for a convenience. */
	if (argc > 0 && *argv[0])
		setenv("SYNSETTINGS_PANE", argv[0], 1);
	else
		/* No pane named means the DEFAULT pane, and saying so takes an
		 * unsetenv: an inherited SYNSETTINGS_PANE would otherwise decide it.
		 * Same shape as the QS_APP_ID inheritance below — an
		 * environment-passed argument is only an argument to the process it
		 * was set for. */
		unsetenv("SYNSETTINGS_PANE");

	/* The window's Wayland app_id. Without it quickshell names every window
	 * it opens "org.quickshell", so the dock cannot tell this app from any
	 * other QML app on the system, draws quickshell's generic icon, and
	 * offers no "New Window".
	 *
	 * OVERWRITTEN, not merely set. This is one process deciding what ITS OWN
	 * window is called, and no caller has ever had a reason to name it
	 * something else. An INHERITED value is the real and common accident:
	 * every one of these apps is a quickshell app that hands its whole
	 * environment to what it spawns, so launching this one from another gave
	 * it the OTHER app's identity and no dock entry of its own. */
	setenv("QS_APP_ID", "syn-settings", 1);

	const char *qml = SYNSETTINGS_DATADIR "/syn-settings.qml";
	if (access(qml, R_OK) != 0 && access("data/syn-settings.qml", R_OK) == 0)
		qml = "data/syn-settings.qml";

	char *child[] = { (char *)"quickshell", (char *)"-p", (char *)qml, NULL };
	execvp(child[0], child);
	fprintf(stderr, "syn-settings: could not start quickshell\n");
	return 1;
}

int main(int argc, char **argv)
{
	int i = 1;
	for (; i < argc; i++) {
		if (!strcmp(argv[i], "-n") || !strcmp(argv[i], "--dry-run"))
			g_dry_run = 1;
		else if (!strcmp(argv[i], "--reveal"))
			g_reveal = 1;
		else
			break;
	}

	if (i >= argc) { usage(); return 0; }

	const char *cmd = argv[i];
	int rest_argc = argc - i - 1;
	char **rest = argv + i + 1;

	if (!strcmp(cmd, "-h") || !strcmp(cmd, "--help") || !strcmp(cmd, "help")) {
		usage();
		return 0;
	}
	if (!strcmp(cmd, "--version")) {
		printf("syn-settings " SYNSETTINGS_VERSION "\n");
		return 0;
	}
	if (!strcmp(cmd, "gui"))  return cmd_gui(rest_argc, rest);
	if (!strcmp(cmd, "set"))  return do_set(rest_argc, rest);
	if (!strcmp(cmd, "unit")) return do_unit(rest_argc, rest);
	if (!strcmp(cmd, "device")) return do_device(rest_argc, rest);
	if (!strcmp(cmd, "probe")) return do_probe(rest_argc, rest);
	if (!strcmp(cmd, "bench")) return do_bench(rest_argc, rest);
	if (!strcmp(cmd, "modes")) return do_modes(rest_argc, rest);
	if (!strcmp(cmd, "mode"))  return do_mode(rest_argc, rest);
	if (!strcmp(cmd, "pkg"))   return do_pkg(rest_argc, rest);
	if (!strcmp(cmd, "enroll")) return cmd_enroll(rest_argc > 0 ? rest[0] : NULL);
	if (!strcmp(cmd, "forget")) return cmd_forget(rest_argc > 0 ? rest[0] : NULL);
	if (!strcmp(cmd, "user"))   return do_user(rest_argc, rest);
	/* What pkexec runs for `set kernel-enforce` and `set apparmor` — see
	 * security.c and apparmor.c. */
	if (!strcmp(cmd, "security")) return do_security(rest_argc, rest);
	/* The key comes in SYN_SETTINGS_SECRET, never in argv — see assistant.c. */
	if (!strcmp(cmd, "assistant-key"))
		return assistant_key(rest_argc > 0 ? rest[0] : NULL);
	if (!strcmp(cmd, "apps"))  return do_apps(rest_argc, rest);
	if (!strcmp(cmd, "choices")) return do_choices(rest_argc, rest);
	if (!strcmp(cmd, "boot"))  return do_boot(rest_argc, rest);
	if (!strcmp(cmd, "default")) return do_default(rest_argc, rest);

	if (!strcmp(cmd, "--rec")) {
		if (rest_argc < 1) { usage(); return 2; }
		const char *pane = rest[0];
		/* Also accepted AFTER the pane, because that is where it reads
		 * naturally — `syn-settings --rec network --reveal` — and a flag that
		 * works in one position and is silently ignored in the other is worse
		 * than one that does not exist. */
		for (int k = 1; k < rest_argc; k++) {
			if (!strcmp(rest[k], "--reveal")) { g_reveal = 1; continue; }
			fprintf(stderr, "syn-settings: unknown option '%s'\n", rest[k]);
			return 2;
		}
		if (!strcmp(pane, "display")) return pane_display();
		if (!strcmp(pane, "region"))  return pane_region();
		if (!strcmp(pane, "time"))    return pane_time();
		if (!strcmp(pane, "power"))   return pane_power();
		if (!strcmp(pane, "system"))  return pane_system();
		if (!strcmp(pane, "network"))   return pane_network();
		if (!strcmp(pane, "bluetooth")) return pane_bluetooth();
		if (!strcmp(pane, "kernel"))    return pane_kernel();
		if (!strcmp(pane, "apps"))      return pane_apps();
		if (!strcmp(pane, "ai"))        return pane_ai();
		if (!strcmp(pane, "speech"))    return pane_speech();
		if (!strcmp(pane, "remote"))    return pane_remote();
		if (!strcmp(pane, "scan"))      return pane_scan();
		if (!strcmp(pane, "security"))  return pane_security();
		if (!strcmp(pane, "fprint"))    return pane_fprint();
		if (!strcmp(pane, "startup"))   return pane_startup();
		if (!strcmp(pane, "users"))     return pane_users();
		if (!strcmp(pane, "assistant")) return pane_assistant();
		fprintf(stderr, "syn-settings: unknown pane '%s'\n", pane);
		return 2;
	}

	fprintf(stderr, "syn-settings: unknown command '%s'\n", cmd);
	usage();
	return 2;
}
