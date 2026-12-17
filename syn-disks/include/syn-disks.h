/* syn-disks — the SynapseOS disk utility.
 *
 * Same shape as synfiles, synpkg and syn-settings: a C core that answers
 * questions, a line-oriented machine-readable output, and a front-end that is
 * only ever a renderer. Nothing in the QML knows what a block device is, and
 * nothing in C knows what a row looks like.
 *
 * ── Where the answers come from ────────────────────────────────────────────
 *
 * sysfs first, tools second, and never a library:
 *
 *   - the shape of the machine's storage is READ FROM /sys/class/block, which
 *     is the kernel's own account of it. No daemon, no D-Bus, no udev library,
 *     and it works in a rescue shell where nothing else is running.
 *   - filesystem types, labels and UUIDs come from `lsblk -P`, because they
 *     live in the udev database rather than in sysfs and lsblk is the tool
 *     that already reads it. Its KEY="value" form is designed to be parsed.
 *   - what is mounted comes from /proc/self/mounts and NEVER from lsblk. On
 *     this machine lsblk reports exactly one mount point for /dev/mapper/
 *     cryptroot — "/var/log" — because it is a btrfs with five subvolumes,
 *     and the one it happens to print is not the one that matters. A safety
 *     check built on that would have concluded the root filesystem was not
 *     mounted anywhere.
 *   - health comes from smartctl, which owns it. It is optional; without it
 *     there is no health row, never a guess.
 *   - mounting, unmounting and powering off are delegated to udisks2, which
 *     owns the polkit rules that let a desktop user do them without being
 *     root. A disk utility that called mount(2) itself would have to run
 *     privileged to do the same job worse.
 *
 * ── Output ─────────────────────────────────────────────────────────────────
 *
 * `--rec` emits tab-separated records whose FIRST record names the columns, so
 * a column added in C appears in the GUI with no QML change and the two can
 * never quietly disagree about what field three is.
 *
 *   EVERY FIELD IS PERCENT-ENCODED. Not just the paths.
 *
 * A filesystem label is arbitrary bytes, a mount point is a path that may hold
 * a tab, and a drive model is a vendor string that has already been observed
 * to arrive padded with control characters. Encoding some fields and not
 * others means every consumer has to know which is which, and the day that
 * list drifts is the day a tab in a label shifts every column of a row and the
 * GUI offers to format a different device than the one on screen.
 *
 * So there is one rule with no exceptions: encode on the way out, decode on
 * the way in, and the encoded form is the identity — the decoded form is for
 * display only and must never be handed back to this program.
 *
 * SynapseOS Project — GPL-2.0-or-later
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef SYN_DISKS_H
#define SYN_DISKS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <sys/types.h>

typedef enum { OUT_HUMAN, OUT_REC } out_mode_t;

extern out_mode_t g_out;
extern bool g_color;
extern bool g_verbose;

/* ── util.c ─────────────────────────────────────────────────────────────── */

void  *xmalloc(size_t n);
void  *xrealloc(void *p, size_t n);
char  *xstrdup(const char *s);
char  *xstrndup(const char *s, size_t n);
char  *xasprintf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

void   die(const char *fmt, ...) __attribute__((format(printf, 1, 2), noreturn));
void   warn(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

const char *C_RESET(void);
const char *C_BOLD(void);
const char *C_DIM(void);
const char *C_ACCENT(void);
const char *C_WARN(void);
const char *C_BAD(void);

/* Percent-encode `s` against the RFC 3986 unreserved set. `keep_slash` leaves
 * '/' literal so a path stays readable to somebody debugging by eye. */
char *pct_encode(const char *s, bool keep_slash);
/* Inverse. Invalid escapes pass through verbatim rather than being guessed at,
 * and a %00 is refused — a decoded NUL would truncate the string it belongs
 * to, and nothing this program handles can legitimately contain one. */
char *pct_decode(const char *s);

/* One record: fields joined by tab, terminated by newline. Every argument is
 * encoded here, so callers pass plain strings and cannot forget. */
void rec_row(int nfields, ...);

/* Bind the message catalog. Called once from main(), before anything prints.
 * Lives in util.c; see include/i18n.h for what is and is not translated. */
void syn_disks_i18n_init(void);

char **split(char *text, char sep, size_t *n);
void   strip_trailing_newline(char *s);
/* Trim ASCII whitespace from both ends, in place. sysfs pads model, vendor and
 * serial with trailing spaces out of the SCSI inquiry page — "ST8000VN004-2M21"
 * arrives with none but "WD Blue SN570 1TB" arrives with twenty-three. */
char  *trim(char *s);
char  *human_size(unsigned long long bytes);
bool   have_cmd(const char *name);
char  *slurp(const char *path);
char  *run_capture(char *const argv[], int *status, bool quiet_stderr);

/* For a tool that WRITES TO A DISK. Same capture, but the tool's output goes to
 * an anonymous file rather than to a pipe this process holds — so that killing
 * this process, or the window that started it, cannot SIGPIPE a mkfs half way
 * through writing a filesystem. `input`, if given, reaches stdin the same way.
 *
 * Every destructive command uses this. See the comment on the definition: a
 * window close aborting a format mid-write is not hypothetical, it is what this
 * program did. */
char  *run_capture_detached(char *const argv[], const char *input, int *status);
/* Value of KEY="..." in one `lsblk -P` line, anchored on the delimiters so
 * that asking for NAME does not match the NAME inside PKNAME. malloc'd, or
 * NULL. */
char  *kv_val(const char *line, const char *key);

/* Like run_capture, but `input` is written to the child's stdin and the pipe is
 * then closed. sfdisk takes its script that way and there is no argument form
 * of it, so this is what stands between a partition request and a shell. */
char  *run_capture_in(char *const argv[], const char *input, int *status);

/* An argv rendered as the command line somebody could type themselves.
 *
 * Arguments holding a space are QUOTED. The command is executed as an array and
 * a label of "My Stick" is one argument either way — but printed bare it reads
 * as two, and the whole point of showing the command is that it can be checked
 * or run by hand. A description that is not the thing it describes is worse
 * than no description at all. */
char  *cmd_display(char *const argv[]);

/* "512MiB", "20G", "1.5 TiB", "4096". IEC suffixes are powers of 1024 and the
 * two-letter SI ones (KB, MB, GB, TB) are powers of 1000, which is the same
 * split every other tool on the system uses. Returns false — rather than a
 * guess — on anything it does not fully understand, including a negative
 * number, an overflow, and trailing rubbish. */
bool   parse_size(const char *s, unsigned long long *bytes);

/* ── sysfs.c — the kernel's account of the storage tree ─────────────────────
 *
 * Everything here works on a KERNEL NAME ("sda1", "nvme0n1", "dm-0"), never on
 * a /dev path, because /dev is full of symlinks that all lead to the same
 * device under different names and comparing two of them as strings is how a
 * check gets skipped.
 */

/* Resolve any /dev path — including /dev/mapper/cryptroot and the by-uuid
 * symlinks — to its kernel name, via st_rdev and /sys/dev/block/MAJ:MIN.
 * Following the number rather than the name is what makes two spellings of one
 * device compare equal. malloc'd; NULL if it is not a block device. */
char *sd_kernel_name(const char *devpath);

/* Read one sysfs attribute of a block device, trimmed. malloc'd, or NULL. */
char *sd_attr(const char *kname, const char *rel);

/* Size in bytes. /sys/class/block/<x>/size is in 512-byte units ALWAYS —
 * it is not scaled by the device's logical block size, and a 4Kn drive read as
 * though it were would come out eight times too small. */
unsigned long long sd_size_bytes(const char *kname);

/* Is this a partition of something else? */
bool sd_is_partition(const char *kname);
/* The disk a partition belongs to, from the sysfs hierarchy. malloc'd, NULL if
 * `kname` is not a partition. */
char *sd_parent_disk(const char *kname);

/* The set of PHYSICAL DISKS a device ultimately sits on, as kernel names.
 *
 * This is the function the format guard is built on, so it walks all the way
 * down: `slaves/` handles device-mapper, LUKS, LVM and MD (a device can have
 * several), and the partition link handles the last hop to the disk. On this
 * machine "/" is /dev/mapper/cryptroot -> dm-0 -> nvme1n1p2 -> nvme1n1, and a
 * check that stopped at the first hop would have found nothing in common with
 * a request to format /dev/nvme1n1p2.
 *
 * Caller frees the array and every string in it. */
char **sd_base_disks(const char *kname, size_t *n);
void   sd_free_list(char **v, size_t n);

/* Every PHYSICAL disk on the machine, in kernel-name order. Excludes the
 * virtual block devices nobody manages from a disk utility (loop, ram, zram)
 * and anything built on top of something else — an unlocked LUKS volume or an
 * LVM volume is not a drive, and listing it beside the drive it lives on
 * claims the machine has hardware it does not. Those appear under `parts`
 * instead, nested below the partition holding them. */
char **sd_all_disks(size_t *n);

/* The partitions of a disk, ordered by partition NUMBER rather than by name —
 * a string sort files sda10 between sda1 and sda2, and a partition table shown
 * in the wrong order is one somebody will act on by position. */
char **sd_partitions(const char *kname, size_t *n);
int    sd_count_partitions(const char *kname);

/* What is built ON this device: the unlocked LUKS volume over a container, the
 * LVM volume over a physical volume. The inverse of slaves/. */
char **sd_holders(const char *kname, size_t *n);

/* What this device is built OUT OF — the container under an unlocked LUKS
 * volume, the physical volumes under an LVM one. The inverse of sd_holders,
 * and one rung only: dm-0's slave is nvme1n1p2, not the disk under it. */
char **sd_slaves(const char *kname, size_t *n);

/* usb, nvme, sata, scsi, virtio, mmc, dm, or "" when the device link says
 * nothing recognisable. Derived from the sysfs path, which names the bus it
 * hangs off. */
const char *sd_transport(const char *kname);

/* usb-stick / sd-card / optical / ssd / hdd / dm / unknown.
 *
 * REMOVABLE IS CHECKED BEFORE ROTATIONAL, and that ordering is the whole point
 * of this function: the SanDisk Cruzer Blade in this machine reports
 * queue/rotational = 1. Flash reporting itself as spinning rust is common on
 * USB bridges, so a straight reading of that flag labels a memory stick a hard
 * disk. */
const char *sd_kind(const char *kname);

/* ── mounts.c — /proc/self/mounts ──────────────────────────────────────────*/

/* Every mount point of a device, as an array of paths. A btrfs with subvolumes
 * has several and lsblk shows one of them, which is why nothing here asks
 * lsblk. Caller frees with sd_free_list. */
char **mt_points_of(const char *kname, size_t *n);
/* Is anything at all mounted from this device right now? */
bool mt_is_mounted(const char *kname);
/* The kernel name backing "/", or NULL. */
char *mt_root_device(void);
/* Filesystem type as the kernel reports it for a mount point, or NULL. */
const char *mt_fstype_at(const char *point);
/* Bytes used and total at a mount point. Both 0 means "unknown" and must never
 * be rendered as "empty".
 *
 * f_bavail, not f_bfree: the difference is the blocks reserved for root, and
 * counting those as free is how a full disk reads "8% free" to a user who
 * cannot write a single byte to it.
 *
 * Never called on an autofs trigger — asking would MOUNT the filesystem as a
 * side effect of drawing a meter, spinning up a sleeping disk to do it. */
void mt_usage(const char *point, unsigned long long *used, unsigned long long *total);
/* Is this path an autofs trigger rather than a real mount? */
bool mt_is_autofs(const char *point);

/* Every device with swap active on it right now, as kernel names, from
 * /proc/swaps.
 *
 * Swap is NOT in /proc/self/mounts, so every check built on mounts alone
 * reports the swap partition as idle. Deleting it out from under a running
 * kernel takes the machine down at the next page-out, which is minutes later
 * and looks like unrelated hardware failure. SYN_DISKS_SWAPS overrides the
 * file. Caller frees with sd_free_list. */
char **mt_swap_devices(size_t *n);

/* Does /etc/fstab name this device — by path, UUID=, LABEL=, PARTUUID= or
 * PARTLABEL=? The entry's mount point is returned, or NULL.
 *
 * A partition listed in fstab is one the system expects to find at the next
 * boot whether or not it happens to be mounted this minute. /boot on a machine
 * that is up and running is very often not mounted, and deleting it is not less
 * destructive for that. SYN_DISKS_FSTAB overrides the file. */
char *mt_fstab_point(const char *kname);

/* ── lsblk.c — the udev database, for what sysfs does not carry ────────────*/

/* What lsblk knows and sysfs does not, for one kernel name. Returns an
 * all-NULL record if lsblk is absent or says nothing — every caller must
 * degrade to "unknown" rather than failing, because the storage tree is still
 * fully described without it. */
typedef struct {
	char *fstype;
	char *label;
	char *uuid;
	char *partlabel;
	char *parttype;       /* PARTTYPENAME — "EFI System", for a human */
	char *parttype_raw;   /* PARTTYPE — the GUID, or the hex code on MBR */
	char *partuuid;       /* what fstab means by PARTUUID= */
	char *pttype;         /* the TABLE's type: "gpt", "dos", or absent */
	char *model;
} lsblk_t;

const lsblk_t *lsblk_for(const char *kname);
void lsblk_done(void);

/* ── disks.c ────────────────────────────────────────────────────────────── */
int cmd_list(int argc, char **argv);
int cmd_parts(int argc, char **argv);
int cmd_info(int argc, char **argv);

/* ── smart.c ────────────────────────────────────────────────────────────────
 * smartctl needs to open the raw device, which a desktop user cannot do, so
 * the health pane is the one place this program asks for privilege — and only
 * when asked to, via --elevate. Reading health on window open would pop a
 * polkit prompt at somebody who just wanted to see how full a disk was. */
int cmd_smart(int argc, char **argv);

/* ── guard.c — the rules that stop this program destroying the machine ──────
 *
 * Everything destructive asks here first, and every answer is a SENTENCE
 * naming what is in the way rather than a bare bool: the GUI prints it beside
 * the greyed-out button, the command line prints it as the refusal, and
 * `table` puts it in a column — so all three explain a refusal in the same
 * words and none of them re-derives the rule for itself.
 *
 * Two tiers, and the difference is deliberate:
 *
 *   FORMAT refuses anything sharing a physical disk with "/" — the whole
 *   drive, no override. Writing a filesystem is total and the blast radius of
 *   getting it wrong is the machine.
 *
 *   PARTITIONING refuses the partitions that matter and allows the free space
 *   around them, which is the only way the feature is usable on a one-drive
 *   machine. What it refuses is anything "/" rests on, anything mounted,
 *   anything holding live swap, anything with a volume unlocked on top of it,
 *   and anything fstab expects at the next boot.
 */

/* Every device in the stack UNDER `kname`, inclusive: itself, whatever it is
 * built on (slaves/), and the disk a partition belongs to. sd_base_disks stops
 * at physical hardware; this keeps the rungs in between, which is where the
 * partition holding an encrypted root actually is. */
char **sd_stack_under(const char *kname, size_t *n);

/* Does the running system's "/" ultimately rest ON this exact device? True for
 * /dev/nvme1n1p2 and for /dev/nvme1n1 when "/" is a btrfs inside a LUKS volume
 * on that partition. */
bool  guard_holds_root(const char *kname);
/* The physical disk this device and "/" have in common, or NULL. Format's
 * rule, and deliberately wider than guard_holds_root. */
char *guard_shares_root_disk(const char *kname);
/* First mount point on this device or anything built on it, or NULL. */
char *guard_mounted_under(const char *kname);
/* /dev path of active swap on this device or under it, or NULL. */
char *guard_swap_under(const char *kname);
/* A volume unlocked or assembled on top of this one — an open LUKS mapping, an
 * LVM physical volume in a live group. Its /dev path, or NULL. */
char *guard_holder_of(const char *kname);

typedef enum {
	/* The entry goes away: rmpart, mktable. Refuses everything below,
	 * including a partition fstab expects but has not mounted. */
	GUARD_DESTROY,
	/* The entry stays and its extent changes: resize. Same rules minus the
	 * fstab one — growing a partition does not change its UUID, so an fstab
	 * entry naming it still resolves afterwards. */
	GUARD_MODIFY,
	/* Nothing is written to it at all, but every byte is READ: the source of
	 * copypart. The same four in-use rules apply for the same reason — a
	 * filesystem being written to while it is read is copied in a state it was
	 * never in, and the result mounts. fstab is no objection to reading, and
	 * neither is the kernel's read-only flag: a read-only device is a perfectly
	 * good thing to copy FROM, and that is often exactly why it is read-only. */
	GUARD_READ,
	/* A NEW entry in free space, and nothing that exists is touched: mkpart.
	 * None of the in-use rules apply, and applying them anyway would be the
	 * end of the feature — the disk holding "/" is protected precisely
	 * because "/" is on it, so asking it about the system drive refuses the
	 * free space on the only drive most machines have. What is left is
	 * whether the device can be written to at all. */
	GUARD_ADD
} guard_mode_t;

/* One sentence naming why this device may not be touched, or NULL if it may.
 * malloc'd. This is the single place the rules live.
 *
 * `fix`, when not NULL, receives a static WORD for the way out — "unmount",
 * "swapoff", "lock", "fstab", "readonly", "mktable", "reread", or "none" when
 * there is no way out. It is set
 * beside the sentence at each return rather than derived from it: a front-end
 * that decided whether to offer an Unmount button by matching the prose would
 * be re-deriving the rule from a string, and would silently stop offering it
 * the day the wording improved. */
char *guard_why_protected(const char *kname, guard_mode_t mode,
                          const char **fix);

/* `/sys/block/<x>/ro` — the kernel's own answer, read in ONE place. */
bool guard_readonly_flag(const char *kname);

/* Asked AFTER a write has failed, never before it.
 *
 * The read-only flag above is only as honest as the device: a stick whose
 * Mode Sense answers "Write Protect is off" at plug-in passes every check
 * there is, refuses every write, and only THEN does the kernel re-read it and
 * mark it read-only. Before the write there was nothing to find; a second
 * afterwards the fact exists, and it is the whole answer.
 *
 * Returns the sentence (malloc'd) with `fix` set to "readonly", or NULL when
 * the device is not write-protected and the tool failed for its own reasons. */
char *guard_write_protected_now(const char *kname, const char **fix);

/* guard_why_protected, reported as a refusal: records under --rec, the house
 * style on stderr otherwise, with the way out where there is one. Returns true
 * when the caller must STOP. */
bool guard_refuse(const char *kname, const char *dev, const char *verb,
                  guard_mode_t mode);

/* The same reporting, for a refusal a caller worked out for itself — format's
 * system-disk rule is wider than the guard's and lives in actions.c, but a
 * front-end must not be able to tell the two apart. */
void guard_report_refusal(const char *dev, const char *why, const char *fix);
void guard_print_fix(const char *dev, const char *fix);

/* ── actions.c ──────────────────────────────────────────────────────────── */

/* A failed tool's output with its reason moved to the front: the last line in
 * the `tool: message` form, or the last non-empty line when there is none. The
 * rest follows in the order it was printed, without the line that moved.
 * malloc'd; nothing dropped and nothing repeated.
 *
 * For the front-end that has one line to show: mkfs and sfdisk both narrate at
 * length and then fail on the last line, so the first line of their output is
 * a version banner and the reason is the part an elided label cuts off. dd
 * states its reason and then prints a byte count, which is why the shape of the
 * line matters more than its position. */
char *reason_first(const char *out);

/* True for a line shaped `tool: message` — see reason_first. */
bool tool_line(const char *s, size_t len);

int cmd_mount(int argc, char **argv);
int cmd_unmount(int argc, char **argv);
int cmd_eject(int argc, char **argv);
/* DESTRUCTIVE. Gated behind --yes, and refused outright — with no override —
 * for any device that is mounted or that shares a physical disk with "/".
 * See the file header in actions.c for why there is no --force. */
int cmd_format(int argc, char **argv);

/* The filesystems this program is willing to create, each with the tool that
 * makes it. A FIXED TABLE and not "mkfs.$fs", which would turn an argument
 * into a choice of which program to execute. Shared so that `mkpart --fs=`
 * offers exactly what `format --fs=` does and the two lists cannot drift. */
typedef struct {
	const char *name;
	const char *tool;
	const char *label_flag;
	const char *note;
	/* The kernel driver(s) that MOUNT this, space-separated, because the
	 * name of a filesystem is not the name of its driver: mkfs.ntfs writes
	 * NTFS and the kernel calls the driver "ntfs3". Having mkfs is not the
	 * same capability as being able to mount the result — a stick was
	 * formatted exFAT on a machine with no exfat driver and then would not
	 * mount, which looked like a bad format. */
	const char *kmod;
} fs_kind_t;

const fs_kind_t *fs_all(size_t *n);
const fs_kind_t *fs_find(const char *name);
/* A label reaches a tool that writes it into a superblock, so it is checked
 * rather than trusted. Conservative on purpose. */
bool fs_label_ok(const char *s);
/* Build the mkfs argv for a device, pkexec prefix and all. Returns the number
 * of arguments written into `out` (which must hold at least 10). The strings
 * are borrowed — from the arguments, from static tables, and from the
 * process-lifetime cache behind the ownership flags below. Only `out` itself
 * is the caller's, and there is nothing in it to free. */
int fs_mkfs_argv(const fs_kind_t *fs, const char *label, const char *dev,
                 char **out);
/* The pkexec this program runs things under, or NULL when it must not use one
 * — a root shell, and the test suite, where there is nothing to ask. */
const char *priv_prefix(void);

/* ── who owns the filesystem fs_mkfs_argv is about to create ────────────────
 *
 * mkfs runs as root, so without this the root directory of the new filesystem
 * belongs to root and the person who formatted the stick cannot write to it.
 * fs_mkfs_argv already puts the right flag in the command line for the three
 * filesystems that store ownership (ext4, btrfs, xfs); two of those flags name
 * a scratch file that has to exist before the command runs.
 *
 * So a REAL format is prepare → run → cleanup, and a dry run is neither: the
 * paths are decided when the argv is built, so --dry-run still prints the exact
 * command, and describing an operation leaves nothing on disk. Both calls are
 * no-ops for the filesystems that need no scratch file, so a caller does not
 * have to know which is which. Failure to prepare is not fatal and never
 * silent: it says so on stderr and the filesystem comes out owned by root.
 *
 * vfat, exfat and ntfs store no ownership at all — the mount options decide it
 * and udisks already mounts them as the user. Nothing is done for them. */
void fs_owner_prepare(const fs_kind_t *fs);
void fs_owner_cleanup(const fs_kind_t *fs);
/* Who that is: the person who asked, not the process that writes. 0 when there
 * is nobody to hand it to, which is how the callers above spot "do nothing". */
uid_t fs_owner_uid(void);
gid_t fs_owner_gid(void);

/* Can the RUNNING kernel mount what this would create? Creating and mounting
 * are two capabilities and only the first is a package dependency: a kernel
 * upgrade with no reboot deletes the running kernel's module tree, and every
 * driver that was not already resident becomes unloadable. Formatting still
 * works perfectly and the result will not mount, here, until a reboot.
 *
 * Returns true when it can. On false, *why (when not NULL) is set to a
 * malloc'd sentence naming which of the two reasons it is — the caller frees.
 * Never blocks a format: a stick made for a camera or a Windows box does not
 * care what this kernel can mount. It is a warning, and it is the answer to
 * the question the mount error is about to raise. */
bool fs_kernel_can_mount(const fs_kind_t *fs, char **why);

/* ── table.c — the partition table, as geometry ─────────────────────────────
 *
 * Read from SYSFS, never from sfdisk. Every partition's `start` and `size` are
 * there in 512-byte units, so the layout of a drive — and therefore where its
 * free space is — can be worked out by a desktop user with no privilege and no
 * authentication prompt. `sfdisk --json /dev/nvme1n1` is "Permission denied"
 * for anybody who is not root, and a window that had to ask for a password
 * before it could draw a bar chart would ask on every open.
 *
 * sfdisk is used for WRITING and nothing else.
 */
typedef struct {
	char *kname;                    /* "" for a gap */
	int   number;                   /* partition number; 0 for a gap */
	unsigned long long start;       /* bytes from the start of the disk */
	unsigned long long bytes;
	bool  gap;
	/* A filesystem written over the whole drive, with no partition table
	 * around it — how nearly every USB stick and camera card arrives. It is
	 * neither a partition nor free space, and calling it either is a lie a
	 * user then acts on: "free space" invites a partition into a drive that
	 * is entirely full of somebody's files. */
	bool  whole;
} pt_slot_t;

/* Every partition of `disk` and every usable gap between them, in ON-DISK
 * order. `*label` receives "gpt", "dos", or "" when there is no table (the
 * caller must not free it — it is owned by the lsblk cache).
 *
 * Gaps smaller than a megabyte are not reported: they are the rounding left
 * over by whoever partitioned the drive, not somewhere a partition can go. */
pt_slot_t *pt_layout(const char *disk, size_t *n, const char **label);
void       pt_free_layout(pt_slot_t *v, size_t n);

/* Partitions are aligned to a megabyte. Not a preference: an unaligned
 * partition on a 4Kn drive, or on any SSD, makes every write a read-modify-
 * write of the block underneath it. */
#define PT_ALIGN (1024ULL * 1024ULL)

/* The last byte of the disk a partition may occupy. GPT keeps a backup header
 * and its entry array in the final 33 sectors, and a partition written over
 * them destroys the very copy the kernel falls back to. */
unsigned long long pt_usable_end(const char *disk, const char *label);

/* The lowest partition number not in use, or 0 when all 128 are. GPT numbers
 * are slots and not an ordering, so a disk holding 1, 2 and 4 has 3 free. */
int pt_next_number(const char *disk);

int cmd_table(int argc, char **argv);

/* ── partition.c ────────────────────────────────────────────────────────────
 * All four are DESTRUCTIVE to some degree and all four take --yes and
 * --dry-run, exactly as format does. */
int cmd_mkpart(int argc, char **argv);
int cmd_rmpart(int argc, char **argv);
int cmd_resize(int argc, char **argv);
int cmd_mktable(int argc, char **argv);

/* Describe a command under --dry-run, or run it under --yes — from ONE argv,
 * so the two can never differ. `script` is written to the tool's stdin (NULL
 * for a tool that takes none), `tool` is the executable whose absence blocks
 * it, and `warn` is a sentence that does NOT block it. Returns the exit status
 * the command should give: 0 done, 1 the tool refused, 2 described but --yes
 * was missing, 3 the tool is not installed. */
int pt_plan_do(char *const argv[], const char *script, const char *dev,
               const char *what, const char *tool, const char *warn,
               bool yes, bool dry);

/* The verdict on a finished run, for a command whose tool's own words are not
 * one: dd's last line is a byte count whether it copied everything or a fifth
 * of it, and ddrescue reports what it could not read in a mapfile rather than
 * in its exit status.
 *
 * `status` is a RECORD value and is never translated: "ok", "partial" (it
 * finished, and something is missing — still the device's new contents) or
 * "failed". `sentence` is ours, translated, and leads the detail; the tool's
 * own output follows it there. `hint` is the next command, for the terminal
 * only — a front-end gets the `fix` code and words it for itself. */
struct plan_verdict {
	const char *status;
	char       *sentence;   /* malloc'd */
	char       *hint;       /* malloc'd, or NULL */
	const char *fix;
	int         exit_code;
};
typedef void (*plan_judge_fn)(const char *out, int st, void *ctx,
                              struct plan_verdict *v);

/* pt_plan_do, with the report decided by `judge` once the tool has exited.
 * Dry runs and the --yes gate are pt_plan_do's, unchanged. */
int pt_plan_do_judged(char *const argv[], const char *script, const char *dev,
                      const char *what, const char *tool, const char *warn,
                      bool yes, bool dry, plan_judge_fn judge, void *ctx);

/* ── copy.c ─────────────────────────────────────────────────────────────────
 * DESTRUCTIVE to the destination, which is an existing partition it overwrites
 * byte for byte. It does not create one: see the file header for why creating
 * and copying under a single confirmation is a worse failure state than two
 * commands that each describe themselves. */
int cmd_copypart(int argc, char **argv);

/* ── about.c ────────────────────────────────────────────────────────────── */
int cmd_about(int argc, char **argv);

/* Where "Support" points, named identically in synfiles and synpkg so the
 * suite's windows cannot end up pointing at different places. */
#define SYNAPSE_DONATE_URL "https://buymeacoffee.com/velle999"

#endif /* SYN_DISKS_H */
