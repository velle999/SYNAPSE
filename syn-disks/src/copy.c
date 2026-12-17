/* copy.c — copying one partition onto another, byte for byte.
 *
 * ── What this is, and what it deliberately is not ──────────────────────────
 *
 * copypart takes TWO PARTITIONS THAT ALREADY EXIST and writes the contents of
 * the first over the second. It does not create the destination, and that is a
 * decision rather than an omission:
 *
 *   - creating and copying in one command is two writes with one confirmation.
 *     If the copy fails halfway — a cable, a bad block, a full destination —
 *     the drive is left holding a new partition full of half a filesystem,
 *     which is a worse state than either of the two the user chose between.
 *   - `mkpart` already makes a partition of any size in any gap, and says what
 *     it will do first. Two commands that each describe themselves beat one
 *     that describes an outcome it may only half reach.
 *
 * Whole drives are refused at both ends. Cloning a DRIVE means copying its
 * partition table as well, and a table copied byte-for-byte carries the disk
 * GUID with it — two disks claiming one identity, which is a genuinely
 * different operation and not one to arrive at by pointing this at sda.
 *
 * ── Why the source has to be quiet ─────────────────────────────────────────
 *
 * A block-level copy of a MOUNTED filesystem is a copy of a filesystem
 * mid-write: the metadata on the destination describes a state the source was
 * in at no single moment. It mounts, it usually even passes a cursory look,
 * and it is corrupt. So the source is asked about with GUARD_READ, which
 * refuses anything mounted, anything holding "/", live swap and anything with
 * a volume unlocked on top — the same four rules the destructive modes use,
 * because the reason is the same: something else is writing to it.
 *
 * The destination is asked about with GUARD_DESTROY, because that is what
 * happens to it.
 *
 * ── The UUID the copy carries ──────────────────────────────────────────────
 *
 * A byte-for-byte copy of a filesystem has the filesystem's UUID in it. With
 * both attached, anything resolving a device by UUID — /etc/fstab, the
 * initramfs, a bootloader entry — may pick either one, and which one it picks
 * is not stable across boots. That is warned about every time and blocks
 * nothing: copying a partition and then wiping the original is exactly what
 * somebody replacing a disk is doing.
 *
 * ── When the source cannot be read ─────────────────────────────────────────
 *
 * dd stops at the first sector it cannot read. By then it has written the
 * source's boot sector, its allocation tables and its root directory — every
 * part of a filesystem that makes it LOOK whole — over a body it never reached.
 * That destination mounts, lists the right folders at the top, and holds
 * whatever was there before everywhere else. It happened: a Wii stick failing
 * 546 MB into 233 GB left a disk that was mounted read-write, kept for a month
 * as "the copy", and imaged to a backup drive before anyone opened a file.
 *
 * So a failed copy WIPES the destination's signatures before it reports, and
 * says how far it got and which end failed. A source that could not be read
 * gets pointed at --rescue, which copies around the damage with GNU ddrescue,
 * fills what it could not read with zeros, and reports exactly how much that
 * was. A rescued copy is not wiped: being incomplete is what was asked for.
 *
 * SynapseOS Project — GPL-2.0-or-later
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "syn-disks.h"
#include "i18n.h"

#include <ctype.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* Overridable so the suite can put a recorder on PATH and assert the argv
 * rather than copying a hundred gigabytes across the machine running it. */
static const char *dd_tool(void)
{
	const char *env = getenv("SYN_DISKS_DD");
	return (env && *env) ? env : "dd";
}

static const char *ddrescue_tool(void)
{
	const char *env = getenv("SYN_DISKS_DDRESCUE");
	return (env && *env) ? env : "ddrescue";
}

static const char *wipefs_tool(void)
{
	const char *env = getenv("SYN_DISKS_WIPEFS");
	return (env && *env) ? env : "wipefs";
}

/* ONE privileged command for the copy and for cleaning up after it. The wipe
 * has to happen inside the same authorisation: a second pkexec is a second
 * password prompt, asked AFTER the failure, and a dismissed one leaves exactly
 * the trap the wipe exists to remove.
 *
 * ⛔ THE SCRIPTS ARE CONSTANTS. Every value reaches them as a positional
 * argument and none is ever pasted into their text. This program runs tools
 * through execvp and not a shell because a shell in the middle turns a label
 * into a command line; a script that interpolates nothing gives that no way in.
 * (The device paths are /dev/<kernel name>, built from sysfs, in any case.)
 *
 * The tool's stdout goes nowhere. dd writes everything it has to say to stderr,
 * and ddrescue redraws a status screen on stdout every second for as long as it
 * runs — hours of it, on the drives rescue mode is for — while its errors go to
 * stderr.
 *
 * COPY_WRAP: $1 destination, $2 wipefs, the rest is dd and its arguments. */
static const char COPY_WRAP[] =
	"d=$1 w=$2; shift 2; \"$@\" >/dev/null && exit 0; "
	"\"$w\" -a -q -- \"$d\" && exit 65; exit 66";

/* RESCUE_WRAP: $1 destination, $2 wipefs, $3 ddrescue, $4 source, $5 mapfile.
 *
 * ddrescue does not write anything where it could not read: those blocks keep
 * whatever the destination held before. In a filesystem's tables that is far
 * worse than a hole — an old directory entry read back as a new one is how a
 * broken copy grows folders of garbage. So once it stops, everything the
 * mapfile does not mark as rescued ('+') is filled with zeros, which a
 * filesystem reads as empty.
 *
 * That holds when ddrescue stops EARLY, too — the source dropping off the bus
 * half way through is the usual end of a dying stick, and what was rescued by
 * then is worth keeping. Only when there is no mapfile to go by (it never
 * started) or the zeros cannot be written is the destination wiped instead. */
static const char RESCUE_WRAP[] =
	"d=$1 w=$2 r=$3 s=$4 m=$5; "
	"\"$r\" -f -- \"$s\" \"$d\" \"$m\" >/dev/null; c=$?; "
	"[ -s \"$m\" ] && \"$r\" -f \"--fill-mode=?*/-\" -- /dev/zero \"$d\" \"$m\" "
	">/dev/null && exit $((c ? 64 : 0)); "
	"\"$w\" -a -q -- \"$d\" && exit 65; exit 66";

/* 64: the rescue stopped early and the rest is zeros. 65: the copy failed and
 * the destination was wiped. 66: the wipe failed as well. pkexec's own 126 and
 * 127 mean nothing ran at all. */
enum { WRAP_RESCUE_STOPPED = 64, WRAP_WIPED = 65, WRAP_NOT_WIPED = 66 };

/* Where ddrescue keeps its account of what it read. In the user's runtime
 * directory, which nobody else can write to: ddrescue runs as root, and a
 * predictable name in /tmp would let another user point it at any file on the
 * machine with a symlink. The name is fixed per destination so the dry run
 * shows the path the real run uses. */
static char *rescue_map_path(const char *dk)
{
	const char *run = getenv("XDG_RUNTIME_DIR");
	if (run && *run)
		return xasprintf("%s/syn-disks-rescue-%s.map", run, dk);
	const char *home = getenv("HOME");
	return xasprintf("%s/.cache/syn-disks/rescue-%s.map",
	                 (home && *home) ? home : ".", dk);
}

/* `path` in `line` as a whole word: /dev/sdz1 must not be found inside
 * /dev/sdz10, which is the very pair a copy between neighbours involves. */
static bool mentions(const char *line, size_t len, const char *path)
{
	size_t pl = strlen(path);
	for (size_t i = 0; i + pl <= len; i++) {
		if (memcmp(line + i, path, pl))
			continue;
		if (i + pl == len || !isalnum((unsigned char)line[i + pl]))
			return true;
	}
	return false;
}

/* What dd said about itself: the byte count on its last summary line, and
 * which end its error named. dd's words are translated under pkexec, but the
 * number still leads its summary and the device path is still quoted in its
 * error, so neither is parsed out of a sentence. */
struct dd_said {
	bool have_bytes;
	unsigned long long bytes;
	enum { DD_UNKNOWN, DD_READ, DD_WRITE } end;
};

static struct dd_said dd_read_output(const char *out, const char *sdev,
                                     const char *ddev)
{
	struct dd_said s = { false, 0, DD_UNKNOWN };
	for (const char *p = out; p && *p; ) {
		const char *nl = strchr(p, '\n');
		size_t len = nl ? (size_t)(nl - p) : strlen(p);
		if (len && isdigit((unsigned char)p[0])) {
			char *end = NULL;
			errno = 0;
			unsigned long long b = strtoull(p, &end, 10);
			if (!errno && end && *end == ' ') {
				s.have_bytes = true;
				s.bytes = b;
			}
		}
		/* The FIRST error that names an end: dd's comes before anything the
		 * wrapper ran after it, and wipefs failing on the destination is
		 * not why the copy stopped. */
		if (s.end == DD_UNKNOWN && tool_line(p, len)) {
			if (mentions(p, len, ddev))      s.end = DD_WRITE;
			else if (mentions(p, len, sdev)) s.end = DD_READ;
		}
		if (!nl)
			break;
		p = nl + 1;
	}
	return s;
}

/* A ddrescue mapfile: comment lines, one status line, then `pos size status`
 * per block, where '+' is a block that was read and anything else — '-' bad
 * sector, '/' '*' '?' never finished — is a block the copy does not have. */
static bool map_unread(const char *path, unsigned long long *bad)
{
	char *text = slurp(path);
	if (!text)
		return false;
	*bad = 0;
	bool status_seen = false, blocks = false;
	for (char *line = strtok(text, "\n"); line; line = strtok(NULL, "\n")) {
		while (*line == ' ' || *line == '\t')
			line++;
		if (*line == '#' || !*line)
			continue;
		if (!status_seen) {
			status_seen = true;
			continue;
		}
		unsigned long long pos = 0, size = 0;
		char st = 0;
		if (sscanf(line, "%llx %llx %c", &pos, &size, &st) != 3) {
			free(text);
			return false;
		}
		blocks = true;
		if (st != '+')
			*bad += size;
	}
	free(text);
	return blocks;
}

struct copy_ctx {
	const char *src_arg, *dst_arg;
	const char *sdev, *ddev;
	unsigned long long sbytes;
	bool rescue, priv;
	const char *map;
};

static void copy_judge(const char *out, int st, void *vctx,
                       struct plan_verdict *v)
{
	const struct copy_ctx *c = vctx;

	if (c->priv && (st == 126 || st == 127)) {
		v->status = "failed";
		v->sentence = xasprintf(_("Nothing was copied: the authorisation was "
		                        "refused or dismissed, and %s is as it was."),
		                        c->ddev);
		v->exit_code = 1;
		return;
	}

	if (st == 0 && !c->rescue) {
		v->status = "ok";
		v->sentence = xasprintf(_("%s now holds a copy of %s."), c->ddev, c->sdev);
		v->exit_code = 0;
		return;
	}

	if (c->rescue && st == WRAP_RESCUE_STOPPED) {
		unsigned long long bad = 0;
		bool known = map_unread(c->map, &bad);
		unlink(c->map);
		char *hs = human_size(c->sbytes);
		char *hr = known ? human_size(bad <= c->sbytes ? c->sbytes - bad : 0) : NULL;
		v->status = "partial";
		v->sentence = hr
			? xasprintf(_("The rescue stopped before it finished, after "
			            "reading %s of %s from %s. %s holds what was read and "
			            "zeros everywhere else. Check the filesystem on it "
			            "before trusting it, and copy off what you need."),
			            hr, hs, c->sdev, c->ddev)
			: xasprintf(_("The rescue stopped before it finished. %s holds "
			            "what was read from %s and zeros everywhere else. "
			            "Check the filesystem on it before trusting it, and "
			            "copy off what you need."), c->ddev, c->sdev);
		v->exit_code = 4;
		free(hr);
		free(hs);
		return;
	}

	if (st == 0) {
		unsigned long long bad = 0;
		bool known = map_unread(c->map, &bad);
		unlink(c->map);
		if (!known) {
			v->status = "partial";
			v->sentence = xasprintf(_("The rescue copy finished, but its record "
			                        "of what it read is missing, so there is no "
			                        "telling how much of %s is complete. Check "
			                        "the filesystem on it before trusting it."),
			                        c->ddev);
			v->exit_code = 4;
		} else if (bad == 0) {
			v->status = "ok";
			v->sentence = xasprintf(_("%s now holds a complete copy of %s: every "
			                        "byte could be read."), c->ddev, c->sdev);
			v->exit_code = 0;
		} else {
			char *hb = human_size(bad);
			char *hs = human_size(c->sbytes);
			v->status = "partial";
			v->sentence = xasprintf(_("%s now holds a copy of %s with %s of its "
			                        "%s missing: those parts could not be read "
			                        "and are zeros on the copy. Check the "
			                        "filesystem on it before trusting it, and "
			                        "copy off what you need."),
			                        c->ddev, c->sdev, hb, hs);
			v->exit_code = 4;
			free(hs);
			free(hb);
		}
		return;
	}

	v->status = "failed";
	v->exit_code = 1;
	char *lead = NULL;
	bool unreadable = false;
	if (c->rescue) {
		unlink(c->map);
		lead = xstrdup(_("The rescue copy did not finish."));
	} else {
		struct dd_said s = dd_read_output(out, c->sdev, c->ddev);
		char *hb = s.have_bytes ? human_size(s.bytes) : NULL;
		char *hs = human_size(c->sbytes);
		unreadable = s.end == DD_READ;
		/* A sentence per case, never one assembled from parts: a language
		 * that orders "after X of Y, because Z" differently cannot be built
		 * by appending a clause. */
		if (s.end == DD_READ)
			lead = hb ? xasprintf(_("The copy stopped after %s of %s, because %s "
			                      "could not be read."), hb, hs, c->sdev)
			          : xasprintf(_("The copy could not start, because %s "
			                      "could not be read."), c->sdev);
		else if (s.end == DD_WRITE)
			lead = hb ? xasprintf(_("The copy stopped after %s of %s, because %s "
			                      "could not be written."), hb, hs, c->ddev)
			          : xasprintf(_("The copy could not start, because %s "
			                      "could not be written."), c->ddev);
		else
			lead = hb ? xasprintf(_("The copy stopped after %s of %s."), hb, hs)
			          : xstrdup(_("The copy did not finish."));
		free(hs);
		free(hb);
	}

	char *after;
	if (st == WRAP_WIPED)
		after = xasprintf(_("%s has been wiped, so the unfinished copy is no "
		                  "longer recognised as a filesystem."), c->ddev);
	else if (st == WRAP_NOT_WIPED)
		after = xasprintf(_("%s could not be wiped and still holds the "
		                  "unfinished copy, which may mount and cannot be "
		                  "trusted. Format it before using it."), c->ddev);
	else
		after = xasprintf(_("%s may hold part of the copy, which cannot be "
		                  "trusted. Format it before using it."), c->ddev);
	v->sentence = xasprintf("%s %s", lead, after);
	free(after);
	free(lead);

	if (unreadable) {
		v->fix = "rescue";
		v->hint = xasprintf(_("  To copy everything that can still be read: "
		                    "syn-disks copypart %s %s --rescue --yes"),
		                    c->src_arg, c->dst_arg);
	}
}

/* A partition, or a sentence saying why the argument is not one. The two ends
 * of this command have identical requirements, so they are checked by the same
 * code and cannot end up with different ideas of what a partition is. */
static char *resolve_part(const char *arg, const char *role)
{
	char *k = sd_kernel_name(arg);
	if (!k)
		die(_("copypart: %s is not a block device"), arg);

	if (!sd_is_partition(k)) {
		fprintf(stderr, _("%ssyn-disks: %s is a whole drive, and %s must be a "
		        "partition%s\n"), C_BAD(), arg, role, C_RESET());
		fprintf(stderr, _("  Copying a drive means copying its partition table "
		        "too, which would give two disks\n"
		        "  the same identity. Copy the partitions one at a time: "
		        "syn-disks table %s\n"), arg);
		free(k);
		return NULL;
	}
	return k;
}

int cmd_copypart(int argc, char **argv)
{
	const char *src_arg = NULL, *dst_arg = NULL;
	bool yes = false, dry = false, rescue = false;

	for (int i = 0; i < argc; i++) {
		const char *a = argv[i];
		if (!strcmp(a, "--yes"))                              yes = true;
		else if (!strcmp(a, "--dry-run") || !strcmp(a, "-n")) dry = true;
		else if (!strcmp(a, "--rescue"))                      rescue = true;
		else if (a[0] == '-') die(_("copypart: unknown option '%s'"), a);
		else if (!src_arg)    src_arg = a;
		else if (!dst_arg)    dst_arg = a;
		else die(_("copypart: two partitions — the source and the destination "
		         "(got '%s' as well)"), a);
	}

	if (!src_arg || !dst_arg)
		die(_("copypart: need a source and a destination partition "
		    "(see: syn-disks table <disk>)"));

	char *sk = resolve_part(src_arg, "the source");
	if (!sk)
		return 1;
	char *dk = resolve_part(dst_arg, "the destination");
	if (!dk) {
		free(sk);
		return 1;
	}

	/* Kernel names, so two spellings of one device compare equal: /dev/sdb1,
	 * /dev/disk/by-uuid/… and /dev/disk/by-partuuid/… all resolve through
	 * st_rdev to the same name. Comparing the strings the user typed would let
	 * a partition be copied over itself, which zeroes it. */
	if (!strcmp(sk, dk)) {
		fprintf(stderr, _("%ssyn-disks: %s and %s are the same partition%s\n"),
		        C_BAD(), src_arg, dst_arg, C_RESET());
		free(dk);
		free(sk);
		return 1;
	}

	char *sdev = xasprintf("/dev/%s", sk);
	char *ddev = xasprintf("/dev/%s", dk);

	/* GUARD_READ on the source: its extent is not touched, but its BYTES are,
	 * and a filesystem being written to while it is read is copied in a state
	 * it was never in. */
	if (guard_refuse(sk, sdev, N_("copy"), GUARD_READ)) {
		free(ddev);
		free(sdev);
		free(dk);
		free(sk);
		return 1;
	}
	/* GUARD_DESTROY on the destination, because that is precisely what this
	 * does to it — everything on it is gone, exactly as with rmpart. */
	if (guard_refuse(dk, ddev, N_("overwrite"), GUARD_DESTROY)) {
		free(ddev);
		free(sdev);
		free(dk);
		free(sk);
		return 1;
	}

	unsigned long long sbytes = sd_size_bytes(sk);
	unsigned long long dbytes = sd_size_bytes(dk);

	if (sbytes == 0) {
		fprintf(stderr, _("%ssyn-disks: %s reports no size%s\n"),
		        C_BAD(), sdev, C_RESET());
		free(ddev);
		free(sdev);
		free(dk);
		free(sk);
		return 1;
	}

	/* Refused BEFORE anything is offered, rather than discovered by dd running
	 * out of destination halfway through. A truncated copy is not a small copy:
	 * it is a filesystem whose superblock describes blocks that are not there,
	 * and it will mount. */
	if (dbytes < sbytes) {
		char *hs = human_size(sbytes);
		char *hd = human_size(dbytes);
		char *why = xasprintf(_("%s holds %s and %s is only %s"),
		                      sdev, hs, ddev, hd);
		if (g_out == OUT_REC) {
			guard_report_refusal(ddev, why, "none");
		} else {
			fprintf(stderr, _("%ssyn-disks: refusing to copy %s onto %s — %s.%s\n"),
			        C_BAD(), sdev, ddev, why, C_RESET());
			fprintf(stderr, _("  A copy that stopped short would be a filesystem "
			        "describing blocks that are not there.\n"
			        "  Grow it first: syn-disks resize %s --size=%llu --yes\n"),
			        ddev, sbytes);
		}
		free(why);
		free(hd);
		free(hs);
		free(ddev);
		free(sdev);
		free(dk);
		free(sk);
		return 1;
	}

	/* The UUID warning is unconditional, and the size one is added to it when
	 * it applies. One `warn` field, because a front-end that had to render an
	 * arbitrary number of them would render none. */
	char *warn = xasprintf(_("the copy carries %s's filesystem UUID and label; "
	                       "with both attached, anything that finds a "
	                       "filesystem by UUID may pick either"), sdev);
	if (dbytes > sbytes) {
		char *hs = human_size(sbytes);
		char *hd = human_size(dbytes);
		char *both = xasprintf(_("%s · %s is %s and the copy is %s, so the "
		                       "filesystem inside it will still end where %s's "
		                       "does — grow it with the tool that belongs to it"),
		                       warn, ddev, hd, hs, sdev);
		free(warn);
		warn = both;
		free(hd);
		free(hs);
	}

	/* bs=4M because the default of 512 bytes makes a hundred-gigabyte copy
	 * two hundred million write syscalls, and conv=fsync because dd otherwise
	 * returns while the tail of the copy is still in the page cache — "done"
	 * arriving before the data is on the disk is how a drive gets unplugged
	 * one second too early. */
	const char *priv = priv_prefix();
	const char *tool = rescue ? ddrescue_tool() : dd_tool();
	char *sif = xasprintf("if=%s", sdev);
	char *sof = xasprintf("of=%s", ddev);
	char *map = rescue_map_path(dk);

	/* [pkexec] sh -c <constant script> syn-disks <its arguments> — see
	 * COPY_WRAP and RESCUE_WRAP for what each one is. */
	char *cmd[16];
	int c = 0;
	if (priv)
		cmd[c++] = (char *)priv;
	cmd[c++] = (char *)"sh";
	cmd[c++] = (char *)"-c";
	cmd[c++] = (char *)(rescue ? RESCUE_WRAP : COPY_WRAP);
	cmd[c++] = (char *)"syn-disks";
	cmd[c++] = ddev;
	cmd[c++] = (char *)wipefs_tool();
	if (rescue) {
		/* No retry passes: the copying, trimming and scraping passes have
		 * already read every sector that is going to come back, and on a
		 * failing drive each retry is hours spent on the ones that will not. */
		cmd[c++] = (char *)tool;
		cmd[c++] = sdev;
		cmd[c++] = map;
	} else {
		cmd[c++] = (char *)tool;
		cmd[c++] = sif;
		cmd[c++] = sof;
		cmd[c++] = (char *)"bs=4M";
		cmd[c++] = (char *)"conv=fsync";
	}
	cmd[c] = NULL;

	char *hs = human_size(sbytes);
	char *what = rescue
		? xasprintf(_("destroys everything on %s and replaces it with as much "
		            "of the %s on %s as can be read"), ddev, hs, sdev)
		: xasprintf(_("destroys everything on %s and replaces it with the "
		            "%s on %s"), ddev, hs, sdev);

	/* A mapfile left by an earlier rescue would make ddrescue CONTINUE it — onto
	 * this destination, from whatever source that one was. */
	if (rescue && yes && !dry) {
		char *dir = xstrdup(map);
		char *slash = strrchr(dir, '/');
		if (slash) {
			*slash = '\0';
			mkdir(dir, 0700);
		}
		free(dir);
		if (unlink(map) < 0 && errno != ENOENT) {
			fprintf(stderr, _("%ssyn-disks: an earlier rescue's record is in "
			        "the way and cannot be removed: %s%s\n"),
			        C_BAD(), map, C_RESET());
			free(map);
			free(what);
			free(hs);
			free(sof);
			free(sif);
			free(warn);
			free(ddev);
			free(sdev);
			free(dk);
			free(sk);
			return 1;
		}
	}

	struct copy_ctx ctx = {
		.src_arg = src_arg, .dst_arg = dst_arg,
		.sdev = sdev, .ddev = ddev, .sbytes = sbytes,
		.rescue = rescue, .priv = priv != NULL, .map = map,
	};

	/* No script on stdin: dd and ddrescue are driven entirely by their
	 * arguments, and the empty stdin they get is what stops one reading the
	 * terminal if an argument is ever mistyped into a file that does not
	 * exist. */
	int rc = pt_plan_do_judged(cmd, NULL, ddev, what, tool, warn, yes, dry,
	                           copy_judge, &ctx);

	if ((rc == 0 || rc == 4) && yes && !dry && g_out != OUT_REC)
		printf("%s%s%s\n", C_WARN(), warn, C_RESET());

	free(map);
	free(what);
	free(hs);
	free(sof);
	free(sif);
	free(warn);
	free(ddev);
	free(sdev);
	free(dk);
	free(sk);
	return rc;
}
