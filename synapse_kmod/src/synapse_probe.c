/*
 * synapse_probe.c — Syscall kprobes for SynapseOS
 *
 * Hooks into security-relevant syscalls using kprobes.
 * Captured events are written to a ring buffer which
 * synapd reads via /sys/kernel/synapse/syscall_log.
 *
 * Monitored syscalls — this list is the probe table below, and nothing else:
 *   execve / execveat   — process execution
 *   openat              — file opens (filtered to sensitive paths)
 *   socket / connect    — network activity (IP families only)
 *   ptrace              — TRACEME, ATTACH, SEIZE, PEEKTEXT
 *   init_module         — kernel module loading
 *   finit_module        — kernel module loading (fd-based)
 *   setuid              — setuid(0) only
 *
 * NOT monitored, though earlier versions of this comment said so: mount,
 * setgid, setreuid/setresuid, capset, kill, open, openat2, creat, io_uring.
 * A rule for an event nothing here produces loads and never fires. The
 * open/exec paths are also captured from the caller's own string, at syscall
 * entry — see docs/SECURITY-ROADMAP.md §5 for what that cannot see.
 *
 * Implementation uses kretprobes + kprobes depending on
 * whether we need pre or post-syscall inspection.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-only
 * https://github.com/velle999/SYNAPSE
 */

#include <linux/kernel.h>
#include <linux/kprobes.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/sched.h>
#include <linux/fs.h>
#include <linux/file.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/namei.h>
#include <linux/path.h>
#include <linux/dcache.h>
#include <linux/atomic.h>
#include <linux/mutex.h>
#include <linux/ktime.h>
#include <linux/syscalls.h>
#include <linux/socket.h>
#include <linux/in.h>
#include <linux/in6.h>
#include <linux/fcntl.h>
#include <linux/ptrace.h>

#include <linux/nsproxy.h>
#include <linux/cred.h>
#include <linux/pid.h>
#include <linux/sched/signal.h>
#include <linux/sched/task_stack.h>   /* task_pt_regs() */
#include <linux/compat.h>             /* in_compat_syscall() */
#include <asm/syscall.h>              /* syscall_get_nr() */
#include <linux/mount.h>
#include <uapi/linux/mount.h>
#include "synapse_kmod.h"
#include "synapse_probe.h"


/* ── Ring buffer ──────────────────────────────────────────── */
struct synapse_ring {
    struct synapse_syscall_event *events;
    int                           size;
    atomic_t                      head;   /* write position */
    atomic_t                      tail;   /* read position */
    spinlock_t                    lock;
};

static struct synapse_ring g_ring;

static int ring_init(int size)
{
    g_ring.events = kvzalloc(size * sizeof(*g_ring.events), GFP_KERNEL);
    if (!g_ring.events) return -ENOMEM;
    g_ring.size = size;
    atomic_set(&g_ring.head, 0);
    atomic_set(&g_ring.tail, 0);
    spin_lock_init(&g_ring.lock);
    return 0;
}

static void ring_free(void)
{
    kvfree(g_ring.events);
    g_ring.events = NULL;
}

/*
 * ring_push — add an event to the ring buffer.
 * If the ring is full, the oldest event is overwritten (lossy).
 *
 * head and tail are free-running counters that are never reset, so they WILL
 * wrap. Every use of them here is therefore unsigned: u32 wraparound is
 * defined, and `head - tail` stays the true distance across the wrap, which is
 * the same trick kfifo uses.
 *
 * They were plain signed ints, and that was a live out-of-bounds write waiting
 * on the clock. atomic_t is a signed 32-bit counter; this box logs ~440k
 * events/hour, so head reaches INT_MAX after roughly 200 days of uptime and
 * goes negative. C's % keeps the sign of the dividend, so `head % size` then
 * yields a NEGATIVE index and the memcpy below writes a ~200-byte event before
 * the start of the ring — kernel heap corruption on an uptime threshold, with
 * nothing in the logs leading up to it.
 *
 * It is the INDEX that breaks, not the distance: `head - tail` keeps returning
 * the correct gap across the wrap even when signed, because the kernel builds
 * with -fno-strict-overflow. Simulated at the boundary, the old code's push
 * index goes 4095 -> 0 -> -4095 while the gap stays a steady 100. So the read
 * path is not spared either — once tail wraps, `(tail + i) % size` is equally
 * negative and reads out of bounds.
 */
static void ring_push(const struct synapse_syscall_event *evt)
{
    spin_lock(&g_ring.lock);
    u32 size = (u32)g_ring.size;
    u32 head = (u32)atomic_read(&g_ring.head);
    memcpy(&g_ring.events[head % size], evt, sizeof(*evt));
    atomic_inc(&g_ring.head);
    /* Advance tail if we've lapped. Unsigned, so this stays correct when the
     * counters straddle the wrap. */
    if ((u32)atomic_read(&g_ring.head) - (u32)atomic_read(&g_ring.tail) > size)
        atomic_inc(&g_ring.tail);
    spin_unlock(&g_ring.lock);
}

/*
 * syn_escape — render src as a single whitespace-free token.
 *
 * The log below is whitespace-delimited, but a comm may legally contain spaces
 * (Firefox's "Socket Thread", prctl(PR_SET_NAME, "evil worm")) and so may a
 * path. Emitted raw, those shift every field after them: userspace read the
 * second word of the comm as the filename, which silently fed synguard a
 * constant string in place of the connect() destination. Escape anything that
 * could break the framing as \xHH; synguard's kmod_parse_event() reverses it.
 *
 * Bytes with no whitespace or backslash pass through unchanged, so the common
 * case is byte-identical to the old format and older readers keep working.
 */
static void syn_escape(char *dst, size_t dlen, const char *src, size_t slen)
{
    size_t o = 0;

    for (size_t i = 0; i < slen && src[i]; i++) {
        unsigned char c = (unsigned char)src[i];

        if (c <= 0x20 || c == 0x7f || c == '\\') {
            if (o + 4 >= dlen)
                break;
            o += scnprintf(dst + o, dlen - o, "\\x%02x", c);
        } else {
            if (o + 1 >= dlen)
                break;
            dst[o++] = (char)c;
        }
    }
    dst[o] = '\0';
}

/*
 * format_event — render one event as its wire line. Caller holds g_ring.lock.
 *
 * The scratch buffers are static rather than stack because a fully-escaped
 * filename is 4x its raw size; the lock serialises every caller.
 */
static int format_event(char *line, size_t line_len,
                        const struct synapse_syscall_event *e)
{
    static char comm_esc[SYN_ESC_MAX_COMM];
    static char name_esc[SYN_ESC_MAX_FILENAME];

    syn_escape(comm_esc, sizeof(comm_esc), e->comm, sizeof(e->comm));
    syn_escape(name_esc, sizeof(name_esc), e->filename, sizeof(e->filename));

    /* Trailing "flags arg0" lets userspace type events without guessing
     * from syscall_nr and see arg0 (setuid: target uid, openat: O_* flags).
     * Readers that stop at the filename keep working — fields only append.
     *
     * "ret" is last and is "-" for every probe that still reports at syscall
     * ENTRY, where the outcome is not yet known. It is NOT rendered as a
     * number-that-means-unknown: any sentinel integer is a return value some
     * syscall can legitimately produce, and a consumer that mistook one for
     * the other would draw exactly the wrong conclusion about whether the
     * access succeeded. "-" cannot be misread, and matches how an absent
     * filename has always been written. */
    char ret_buf[16];
    if (e->has_ret)
        scnprintf(ret_buf, sizeof(ret_buf), "%d", e->ret);
    else
        strscpy(ret_buf, "-", sizeof(ret_buf));

    return scnprintf(line, line_len,
        "%llu %u %u %u %s %s %02x %llu %s\n",
        e->timestamp_ns,
        e->pid, e->uid,
        e->syscall_nr,
        comm_esc,
        name_esc[0] ? name_esc : "-",
        e->flags,
        (unsigned long long)e->args[0],
        ret_buf
    );
}

u32 synapse_probe_ring_tail(void)
{
    return (u32)atomic_read(&g_ring.tail);
}

/*
 * synapse_probe_read_from — copy events after *cursor into buf.
 *
 * THE READ IS NOT DESTRUCTIVE. Only the caller's own cursor advances; the
 * ring's tail is moved by ring_push() alone, when a new event overwrites an
 * old one. That is the whole point:
 *
 * This used to `atomic_inc(&g_ring.tail)` per event emitted, making the ring a
 * single-consumer queue exposed as a file with nothing enforcing the single
 * consumer. Any second reader silently stole events from synguard. It was a
 * live footgun — `cat /sys/kernel/synapse/syscall_log` while testing a
 * detection rule consumed the very event under test, and did, twice — and a
 * post-root evasion primitive: drain the ring in a loop and events never reach
 * the detector, with no rmmod and no kprobe disarm for the integrity watchdog
 * to notice.
 *
 * With per-reader cursors, concurrent readers cannot affect each other. The
 * cost is that a reader can now fall behind and lose events instead of holding
 * them; that is reported rather than hidden, via *dropped.
 *
 * All arithmetic is u32: head and tail free-run and wrap after ~200 days at
 * this event rate, and a signed `%` would then yield a NEGATIVE index — an
 * out-of-bounds access handed to userspace. `head - cursor` is correct across
 * the wrap precisely because it is unsigned.
 */
ssize_t synapse_probe_read_from(char *buf, size_t buf_len,
                                u32 *cursor, u64 *dropped)
{
    static char line[SYN_LOG_LINE_MAX];
    size_t pos = 0;

    spin_lock(&g_ring.lock);

    u32 tail = (u32)atomic_read(&g_ring.tail);
    u32 head = (u32)atomic_read(&g_ring.head);
    u32 cur  = *cursor;

    /*
     * Has the writer lapped this reader? `cur - tail` underflows to a huge
     * value exactly when cur is behind tail, which is the test we want. The
     * events between are gone; skip forward and say how many were missed
     * rather than reading whatever now occupies those slots.
     */
    if ((u32)(cur - tail) > (u32)g_ring.size) {
        if (dropped)
            *dropped += (u64)(u32)(tail - cur);
        cur = tail;
    }

    while (cur != head) {
        struct synapse_syscall_event *e =
            &g_ring.events[cur % (u32)g_ring.size];

        int len = format_event(line, sizeof(line), e);

        /* Never emit a half line: leave the event for the next read rather
         * than handing userspace a truncated record to misparse. */
        if (pos + (size_t)len >= buf_len)
            break;

        memcpy(buf + pos, line, (size_t)len);
        pos += (size_t)len;
        cur++;
    }

    *cursor = cur;
    spin_unlock(&g_ring.lock);

    return (ssize_t)pos;
}

/*
 * synapse_probe_read_log — the sysfs syscall_log view.
 *
 * A bounded, NON-DESTRUCTIVE peek at the most recent events, for a human with
 * a shell. It consumes nothing, so `cat`ting this file can no longer blind
 * synguard. Real consumers use /dev/synapse-events, which gives each open its
 * own cursor.
 */
ssize_t synapse_probe_read_log(char *buf, size_t buf_len)
{
    static char line[SYN_LOG_LINE_MAX];
    size_t pos = 0;

    spin_lock(&g_ring.lock);

    u32 tail = (u32)atomic_read(&g_ring.tail);
    u32 head = (u32)atomic_read(&g_ring.head);

    /* Show the tail end of the ring: the newest events are what a human
     * looking at this file wants, and only ~PAGE_SIZE of them fit anyway. */
    u32 avail = head - tail;
    u32 show  = min(avail, 32u);
    u32 cur   = head - show;

    while (cur != head) {
        struct synapse_syscall_event *e =
            &g_ring.events[cur % (u32)g_ring.size];

        int len = format_event(line, sizeof(line), e);
        if (pos + (size_t)len >= buf_len)
            break;

        memcpy(buf + pos, line, (size_t)len);
        pos += (size_t)len;
        cur++;
    }

    spin_unlock(&g_ring.lock);

    return (ssize_t)pos;
}

/* ── Event construction helper ────────────────────────────── */
static void fill_event(struct synapse_syscall_event *e,
                        unsigned int syscall_nr,
                        uint8_t flags)
{
    struct task_struct *task = current;
    e->timestamp_ns = ktime_get_raw_ns();
    /*
     * Identity in the INITIAL namespaces, never the task's own view of itself.
     *
     * These were task_pid_vnr()/task_tgid_vnr() and
     * from_kuid_munged(current_user_ns(), ...), i.e. the pid and uid as seen
     * from inside whatever namespace the traced task happens to sit in. For a
     * security monitor that is exactly backwards: it lets the subject choose
     * the identity it is reported under.
     *
     * The uid was the dangerous half, and it was reachable by any local user.
     * kernel.unprivileged_userns_clone is 1 on a stock Arch kernel, so
     * `unshare -U -r` maps the caller to uid 0 inside its own user namespace —
     * and every event it generated was logged as uid=0. Measured, not
     * theorised: as uid 1000, `unshare -U -r /tmp/probe` produced ring records
     * reading `... 0 59 unshare /tmp/probe ...`.
     *
     * That is a detection bypass, because synguard's shipped policy has
     *   rule allow-root-exec { event exec  uid 0  verdict log  priority 5 }
     * and first match wins on the lowest priority number. So an unprivileged
     * user in a user namespace matched allow-root-exec ahead of every
     * exec-path rule (escalate-exec-from-tmp is 35, the alert-*-exec rules are
     * 26-46) and had all of their execs quietly downgraded to "log".
     *
     * The pid half is the same mistake with a different consequence: synguard
     * resolves these numbers against /proc in the ROOT namespace, so a
     * container-local pid pointed it at an unrelated process — a misdirected
     * scheduling hint today, and a misdirected kill if a deny rule is ever
     * added.
     *
     * init_user_ns/global pid it is. This is the identity that matches what
     * every consumer of syscall_log can actually look up.
     */
    e->pid          = task_pid_nr(task);
    e->tgid         = task_tgid_nr(task);
    e->uid          = from_kuid_munged(&init_user_ns, task_uid(task));
    e->syscall_nr   = syscall_nr;
    e->flags        = flags;
    memcpy(e->comm, task->comm, TASK_COMM_LEN);
    e->filename[0]  = '\0';
}

/*
 * syscall_uregs — recover the real syscall-argument registers.
 *
 * On x86_64 with CONFIG_ARCH_HAS_SYSCALL_WRAPPER (the only config where the
 * __x64_sys_* symbols we kprobe exist), each wrapper is called as
 * long __x64_sys_foo(const struct pt_regs *regs), so at kprobe entry the
 * SysV first argument — regs->di — is a *pointer* to the user task's
 * pt_regs. The actual syscall arguments (di, si, dx, r10, r8, r9) live
 * there, not in the wrapper's own register frame.
 *
 * Reading the wrapper frame directly (the previous behaviour) yielded the
 * pt_regs pointer itself as "arg0" and an unreadable userspace address for
 * every filename, so all path/arg-based detection silently never matched.
 */
static inline struct pt_regs *syscall_uregs(struct pt_regs *regs)
{
    return (struct pt_regs *)regs->di;
}

/* ── Sensitive path filter ────────────────────────────────── */
/*
 * We don't hook every open() — only opens of sensitive paths.
 * This dramatically reduces noise.
 *
 * THIS LIST IS THE REACHABILITY BOUNDARY FOR synguard's `event open` RULES.
 * A rule on a path outside it parses, loads, and counts toward the "N
 * enforceable rules" banner, but the kmod never reports the open, so the rule
 * can never match. Nothing said so, which is how deny-bpf-canary — the
 * positive control that exists purely to prove enforcement can fire — became
 * the one rule guaranteed not to fire (its /var/lib/synguard/ path was not
 * listed). A control that cannot trip is worse than no control: it reads as a
 * quiet system.
 *
 * So the list is published at /sys/kernel/synapse/sensitive_paths and
 * synguard checks every deny rule against it at load time. Add paths HERE and
 * only here; userspace reads this array rather than keeping a copy that drifts.
 */
const char *const synapse_sensitive_paths[] = {
    "/etc/passwd", "/etc/shadow", "/etc/sudoers",
    "/etc/ssh/",   "/root/",      "/proc/kcore",
    "/dev/mem",    "/dev/kmem",   "/boot/",
    "/sys/kernel/", "/proc/sysrq-trigger",
    /* Raw input devices: a userland keylogger reads keystrokes from
     * these. Only the compositor (synui) legitimately opens them, so
     * any other opener is worth a synguard verdict. */
    "/dev/input/",
    /* System persistence & injection surfaces. synguard already had rules
     * for several of these (ld.so.preload, cron, systemd units) that never
     * fired because the kmod wasn't reporting the paths. */
    "/etc/ld.so.preload", "/etc/cron", "/var/spool/cron/",
    "/etc/systemd/system/", "/etc/profile.d/", "/etc/xdg/autostart/",
    "/etc/rc.local",
    /* synguard's own state directory. baseline.db is what "known good"
     * means, so tampering with it is worth seeing; and this is what makes
     * the bpf-canary positive control reachable at all. */
    "/var/lib/synguard/",
    NULL
};

static bool is_sensitive_path(const char *path)
{
    for (int i = 0; synapse_sensitive_paths[i]; i++)
        if (strncmp(path, synapse_sensitive_paths[i],
                    strlen(synapse_sensitive_paths[i])) == 0)
            return true;
    return false;
}

/*
 * is_persistence_path — per-user auto-run/persistence files whose home prefix
 * varies (/home/<user>/…), so they need a substring rather than prefix match.
 * A trojan drops itself here to survive logout/reboot. These files are *read*
 * constantly (e.g. .bashrc on every shell), so the caller only reports a
 * write/create — a read is not interesting.
 */
static bool is_persistence_path(const char *path)
{
    static const char *const markers[] = {
        "/.config/autostart/", "/.config/systemd/",
        "/.bashrc", "/.bash_profile", "/.profile",
        "/.zshrc", "/.zshenv", "/.xprofile",
        NULL
    };
    for (int i = 0; markers[i]; i++)
        if (strstr(path, markers[i]))
            return true;
    return false;
}

/* ── execve kprobe ────────────────────────────────────────── */
/*
 * Hook sys_execve / sys_execveat.
 * We want the filename of what's being executed.
 */
static int execve_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_execve, SYNAPSE_EVT_EXEC);

    /*
     * execve(filename, argv, envp): the filename pointer is the user
     * pt_regs' first argument. Recover it via syscall_uregs().
     */
    struct pt_regs *u = syscall_uregs(regs);
    const char __user *filename = (const char __user *)u->di;
    /* The result is deliberately discarded, but say so: strncpy_from_user() is
     * __must_check, and an ignored -EFAULT here is harmless only because `e` is
     * zero-initialised, so a failed copy leaves an empty filename rather than
     * stack contents. Stating that keeps the build clean, so a real
     * unused-result warning elsewhere is not lost in the noise. */
    if (filename && strncpy_from_user(e.filename, filename,
                                      sizeof(e.filename) - 1) < 0)
        e.filename[0] = '\0';

    ring_push(&e);
    synapse_stat_event();
    synapse_stat_syscall();
    return 0;
}

static struct kprobe kp_execve = {
    .symbol_name = "__x64_sys_execve",
    .pre_handler = execve_pre_handler,
};

/*
 * execveat(dfd, filename, argv, envp, flags). It shared execve's handler,
 * which read the path from the FIRST argument — here the directory fd — so
 * every execveat was reported with an empty filename and matched no exec-path
 * rule. That is fexecve(), memfd "fileless" execution, and anything calling
 * execveat directly. An exec of an fd (AT_EMPTY_PATH with an empty path) is
 * written as "fd:<n>", so it reads as what it is instead of as nothing.
 */
static int execveat_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_execveat, SYNAPSE_EVT_EXEC);

    struct pt_regs *u = syscall_uregs(regs);
    int dfd = (int)u->di;
    const char __user *filename = (const char __user *)u->si;
    int flags = (int)u->r8;

    if (filename && strncpy_from_user(e.filename, filename,
                                      sizeof(e.filename) - 1) < 0)
        e.filename[0] = '\0';
    if (!e.filename[0] && (flags & AT_EMPTY_PATH))
        scnprintf(e.filename, sizeof(e.filename), "fd:%d", dfd);
    e.args[0] = (u64)(unsigned int)flags;

    ring_push(&e);
    synapse_stat_event();
    synapse_stat_syscall();
    return 0;
}

static struct kprobe kp_execveat = {
    .symbol_name = "__x64_sys_execveat",
    .pre_handler = execveat_pre_handler,
};

/* ── openat kretprobe ─────────────────────────────────────── */
/*
 * openat is the one probe that reports at syscall EXIT rather than entry, so
 * the event can carry whether the open actually happened.
 *
 * Entry-time reporting made a failed open indistinguishable from a successful
 * one. Every consumer therefore had to treat an attempt as an access, and
 * synguard's deny path did exactly that: it SIGKILLed a process for opening a
 * root-owned 0600 file it could never have read (EACCES at inode_permission),
 * and another for probing an ld.so preload file that did not exist (ENOENT at
 * lookup). Neither process ever saw a byte. The kernel had already refused
 * both, and the enforcement added nothing but a dead process tree.
 *
 * The filter still runs at entry, where the filename argument is a valid user
 * pointer and the O_* flags are readable — see the note on syscall_uregs(),
 * whose pt_regs indirection is only meaningful there. What the entry handler
 * decides to report is stashed in the kretprobe instance and pushed by the
 * return handler, which adds regs_return_value().
 *
 * The cost is one rethook instance per openat SYSTEM-WIDE, taken before the
 * entry handler runs and recycled immediately for the ~99.9% of opens the path
 * filter rejects. That is a freelist pop and push. The exhaustion case is the
 * one worth watching: no instance means no return probe and the event is lost
 * ENTIRELY, where the old entry-only probe would have recorded it. That must
 * never be silent, so kr_openat.nmissed is published in the stats attribute —
 * this ring has been through one episode of losing events with every counter
 * reading zero, and once was enough.
 */
struct openat_ctx {
    char kbuf[128];
    int  oflags;
    int  nr;        /* which of the open family this is */
};

/*
 * The shared half of every open-family entry handler: filter the caller's
 * string, and stash what to report. openat, legacy open, creat and openat2
 * differ only in where the filename and the flags are found, so each has a
 * three-line entry handler that finds them and hands them here — one filter,
 * one decision about what is sensitive.
 */
static int open_entry_common(struct kretprobe_instance *ri,
                             const char __user *filename, int oflags, int nr)
{
    struct openat_ctx *ctx = (struct openat_ctx *)ri->data;

    if (!filename) return 1;

    char kbuf[128] = {0};
    if (strncpy_from_user(kbuf, filename, sizeof(kbuf) - 1) <= 0)
        return 1;

    bool sens    = is_sensitive_path(kbuf);
    bool persist = sens ? false : is_persistence_path(kbuf);
    if (!sens && !persist) return 1;

    /* Persistence files are read on every shell/session start; only a
     * write/create/truncate is worth reporting. Sensitive system paths
     * (shadow, ssh keys, kernel) are reported on any access. */
    if (persist &&
        !(oflags & (O_WRONLY | O_RDWR | O_CREAT | O_TRUNC | O_APPEND)))
        return 1;

    /* Returning 0 arms the return handler, which is what holds the instance
     * for the duration of the syscall. Everything above returns 1 so the
     * instance is recycled now. */
    memcpy(ctx->kbuf, kbuf, sizeof(ctx->kbuf));
    ctx->oflags = oflags;
    ctx->nr     = nr;
    return 0;
}

/*
 * openat(dfd, filename, flags, mode) — probed where the OPEN happens, not on
 * the syscall wrapper.
 *
 * ⚠ __x64_sys_openat IS NOT CALLED ON THE CLANG KERNEL. Since 6.9 x86 dispatches
 * through the switch in x64_sys_call(), and 7.3.5-cachyos (clang 23, ThinLTO)
 * inlines the whole openat case into x64_sys_call.cold: build_open_flags,
 * do_getname, get_unused_fd_flags, do_file_open and fd_install are called from
 * the switch directly, and the out-of-line __x64_sys_openat and do_sys_openat2
 * are never entered for openat (objdump of both vmlinux). The kretprobe on the
 * wrapper registered ("25/25 probes registered") and never fired: from the
 * first boot of 7.3.5 every libc open() of a sensitive path went unreported,
 * and synguard's canary logged a miss every 20 s (9,099 by 12-03). 5,000
 * openat() of /sys/kernel/synapse/version raised events_captured by 4, the same
 * calls through legacy open() by 5,004. This is kmod 33's setuid problem again,
 * one call deeper.
 *
 * do_file_open (do_filp_open before 7.3) is where every open of a path is done,
 * out of line on both the clang and the gcc kernel. It also runs for open(),
 * creat(), openat2(), io_uring and the kernel's own filp_open(), so this handler
 * keeps to the caller's openat: its SYSCALL number, read from the task's own
 * pt_regs, must be __NR_openat. The others keep their wrapper probes, which both
 * kernels still call. The filename and flags are read from the same saved
 * registers the wrapper was handed, so the filter sees exactly what it saw.
 *
 * Two things move with the probe point. ret is the OPEN's result: -errno on
 * failure, 0 on success, because the descriptor is installed after the open
 * returns. And an openat the kernel refuses before it opens anything (invalid
 * flags, no free descriptor) is not reported. A name the kernel cannot copy
 * still is: since 7.3 do_file_open receives the failed name and returns its
 * error.
 */
static int openat_entry_handler(struct kretprobe_instance *ri,
                                struct pt_regs *regs)
{
    (void)regs;
    if (!synapse_events_enabled()) return 1;
    /* Kernel threads and io_uring workers have no syscall of their own; their
     * saved registers are zeroed at creation, which is not __NR_openat, but
     * that is not something to lean on. */
    if (current->flags & (PF_KTHREAD | PF_IO_WORKER)) return 1;
    /* A 32-bit caller's numbers are the ia32 table's: its openat is not 257. */
    if (in_compat_syscall()) return 1;

    struct pt_regs *u = task_pt_regs(current);
    if (syscall_get_nr(current, u) != __NR_openat) return 1;
    return open_entry_common(ri, (const char __user *)u->si, (int)u->dx,
                             __NR_openat);
}

/* open(filename, flags, mode) — the legacy call, still in every libc's
 * syscall(2) reach and in static binaries that predate openat. */
static int open_entry_handler(struct kretprobe_instance *ri,
                              struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 1;
    struct pt_regs *u = syscall_uregs(regs);
    return open_entry_common(ri, (const char __user *)u->di, (int)u->si,
                             __NR_open);
}

/* creat(filename, mode) is open(filename, O_CREAT|O_WRONLY|O_TRUNC, mode). */
static int creat_entry_handler(struct kretprobe_instance *ri,
                               struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 1;
    struct pt_regs *u = syscall_uregs(regs);
    return open_entry_common(ri, (const char __user *)u->di,
                             O_CREAT | O_WRONLY | O_TRUNC, __NR_creat);
}

/*
 * openat2(dfd, filename, struct open_how *how, size): the flags live in user
 * memory, first member of open_how. copy_from_user_nofault because this runs
 * with preemption off — the same reason the path copy cannot fault a page in.
 * Flags that cannot be read are reported as 0 (a read): the event still goes
 * out, which is the point of probing this call at all.
 */
static int openat2_entry_handler(struct kretprobe_instance *ri,
                                 struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 1;
    struct pt_regs *u = syscall_uregs(regs);
    u64 flags = 0;
    if (u->dx &&
        copy_from_user_nofault(&flags, (const void __user *)u->dx, sizeof(flags)))
        flags = 0;
    return open_entry_common(ri, (const char __user *)u->si, (int)flags,
                             __NR_openat2);
}

static void open_report(const struct openat_ctx *ctx, int32_t ret)
{
    struct synapse_syscall_event e = {0};

    /* Still the same task at the return, so comm/pid/uid are the caller's.
     * The timestamp is now the completion time rather than the attempt time —
     * a sub-microsecond shift on a syscall, and the more accurate one to
     * report for an access that did occur. */
    fill_event(&e, ctx->nr, SYNAPSE_EVT_OPEN);
    e.args[0] = (u64)(unsigned int)ctx->oflags;   /* open flags → wire arg0 */
    /* ⚠ strscpy(), NOT strncpy() — removed from <linux/string.h> in 7.2. The
     * padding strncpy did is not lost: `e` is declared `= {0}` and this event
     * goes to USERSPACE, so the tail past the filename must be zeros rather
     * than whatever was on the stack. It already is. */
    strscpy(e.filename, ctx->kbuf, sizeof(e.filename));

    e.ret     = ret;
    e.has_ret = 1;

    ring_push(&e);
    synapse_stat_event();
}

/* open(), creat(), openat2(): the wrapper returns the syscall's own value. */
static int open_ret_handler(struct kretprobe_instance *ri, struct pt_regs *regs)
{
    open_report((struct openat_ctx *)ri->data,
                (int32_t)regs_return_value(regs));
    return 0;
}

/* openat: do_file_open returns the struct file, or ERR_PTR(-errno). */
static int openat_ret_handler(struct kretprobe_instance *ri,
                              struct pt_regs *regs)
{
    struct file *f = (struct file *)regs_return_value(regs);
    open_report((struct openat_ctx *)ri->data,
                IS_ERR(f) ? (int32_t)PTR_ERR(f) : 0);
    return 0;
}

/*
 * maxactive bounds concurrent in-flight instances. Only opens that pass the
 * path filter hold one across the syscall; the rest are recycled inside the
 * entry handler, so the live count is bounded by CPUs plus however many
 * sensitive opens are blocked in lookup at once. 64 is generous for that, and
 * nmissed says so if it ever is not.
 */
/* do_file_open since 7.3; synapse_probe_init() falls back to the older name. */
static const char *const openat_funnel_syms[] = { "do_file_open", "do_filp_open" };

static struct kretprobe kr_openat = {
    .kp.symbol_name = "do_file_open",
    .entry_handler  = openat_entry_handler,
    .handler        = openat_ret_handler,
    .data_size      = sizeof(struct openat_ctx),
    .maxactive      = 64,
};

static struct kretprobe kr_open = {
    .kp.symbol_name = "__x64_sys_open",
    .entry_handler  = open_entry_handler,
    .handler        = open_ret_handler,
    .data_size      = sizeof(struct openat_ctx),
    .maxactive      = 64,
};

static struct kretprobe kr_creat = {
    .kp.symbol_name = "__x64_sys_creat",
    .entry_handler  = creat_entry_handler,
    .handler        = open_ret_handler,
    .data_size      = sizeof(struct openat_ctx),
    .maxactive      = 64,
};

static struct kretprobe kr_openat2 = {
    .kp.symbol_name = "__x64_sys_openat2",
    .entry_handler  = openat2_entry_handler,
    .handler        = open_ret_handler,
    .data_size      = sizeof(struct openat_ctx),
    .maxactive      = 64,
};

/* The kretprobes, registered, enabled, watched and torn down together. openat
 * stays first: its failure is the one reported loudest. */
static struct kretprobe *all_kretprobes[] = {
    &kr_openat, &kr_open, &kr_creat, &kr_openat2,
};
#define N_KRETPROBES ARRAY_SIZE(all_kretprobes)
static bool kretprobe_registered[ARRAY_SIZE(all_kretprobes)];

/* Published in the stats attribute: how many open events were lost because
 * no return instance was free — across the whole open family, which shares
 * one filter and one kind of loss. Losing events is the failure this ring has
 * actually suffered, so it gets a counter rather than a comment. */
unsigned long synapse_probe_openat_missed(void)
{
    unsigned long n = 0;
    for (int i = 0; i < (int)N_KRETPROBES; i++)
        n += all_kretprobes[i]->nmissed;
    return n;
}

/* ── socket / connect kprobe ─────────────────────────────── */
static int socket_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    struct pt_regs *u = syscall_uregs(regs);

    /* Skip AF_UNIX/AF_LOCAL (1) and AF_NETLINK (16): local IPC that every
     * desktop process spams (Plex, NetworkManager, wpa_supplicant …). Left
     * unfiltered it floods the lossy ring and buries real network activity.
     * We only care about IP-family sockets here. */
    long dom = (long)u->di;
    if (dom == AF_UNIX || dom == AF_NETLINK)
        return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_socket, SYNAPSE_EVT_SOCKET);
    e.args[0] = u->di;  /* domain */
    e.args[1] = u->si;  /* type   */
    e.args[2] = u->dx;  /* proto  */

    ring_push(&e);
    synapse_stat_event();
    return 0;
}

static struct kprobe kp_socket = {
    .symbol_name = "__x64_sys_socket",
    .pre_handler = socket_pre_handler,
};

/* ── connect kprobe ───────────────────────────────────────── */
/*
 * connect(fd, sockaddr, addrlen). We capture the *destination* for IPv4/IPv6
 * connections into e->filename as "A.B.C.D:port" / "[v6]:port" — this is the
 * signal synguard uses to spot worm scanning (fan-out to many hosts) and
 * trojan C2 beaconing. AF_UNIX/netlink/etc are skipped (local, high-volume,
 * uninteresting). Distinguished from socket() downstream by syscall_nr (42).
 */
static int connect_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    /* __sys_connect(fd, uservaddr, addrlen) is a plain C function: its
     * arguments are in its own registers, not behind a pt_regs pointer. */
    void __user *uaddr = (void __user *)regs->si;
    int addrlen = (int)regs->dx;
    /*
     * Zeroed, and it must stay that way. addrlen is attacker-controlled and
     * only has to clear sizeof(sa_family_t) (2) to get past the check below,
     * so a short connect() copies just a couple of bytes into this buffer —
     * while the AF_INET branch then formats sin_addr (offset 4) and sin_port
     * (offset 2), i.e. bytes copy_from_user() never wrote. Uninitialised, that
     * is kernel stack rendered as an "IP:port" into the event ring, from where
     * it reaches syscall_log, synguard, synapd's context, and anything the AI
     * summarises. Any local process could do it in a loop.
     */
    struct sockaddr_storage ss = {0};

    if (!uaddr || addrlen < (int)sizeof(sa_family_t))
        return 0;
    if (addrlen > (int)sizeof(ss))
        addrlen = (int)sizeof(ss);
    if (copy_from_user(&ss, uaddr, addrlen))
        return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_connect, SYNAPSE_EVT_SOCKET);
    e.args[0] = ss.ss_family;

    /*
     * Zeroing stops the leak; this stops the lie. A 2-byte AF_INET connect()
     * would otherwise be logged as a confident "0.0.0.0:0" that the process
     * never asked for. Require the address the family actually defines before
     * claiming to have read one — the kernel is going to reject these with
     * EINVAL anyway.
     */
    if (ss.ss_family == AF_INET && addrlen < (int)sizeof(struct sockaddr_in))
        return 0;
    if (ss.ss_family == AF_INET6 && addrlen < (int)sizeof(struct sockaddr_in6))
        return 0;

    if (ss.ss_family == AF_INET) {
        struct sockaddr_in *in = (struct sockaddr_in *)&ss;
        scnprintf(e.filename, sizeof(e.filename), "%pI4:%u",
                  &in->sin_addr, ntohs(in->sin_port));
    } else if (ss.ss_family == AF_INET6) {
        struct sockaddr_in6 *in6 = (struct sockaddr_in6 *)&ss;
        scnprintf(e.filename, sizeof(e.filename), "[%pI6c]:%u",
                  &in6->sin6_addr, ntohs(in6->sin6_port));
    } else {
        return 0;   /* not an IP connection — ignore */
    }

    ring_push(&e);
    synapse_stat_event();
    return 0;
}

/*
 * ⚠ ON __sys_connect, NOT THE WRAPPER. 7.3.5-cachyos (clang 23, ThinLTO) inlines
 * __x64_sys_connect into the x64_sys_call() switch, which calls __sys_connect
 * directly; the probe on the wrapper registered and never fired, and from the
 * first boot of 7.3.5 synguard's netwatch saw no connect at all (29 connect
 * events on the 11-26 boot on 7.2.7, 0 on 11-30..12-03). __sys_connect is out
 * of line on the clang and the gcc kernel and every entry calls it: x64, the
 * ia32 connect and the compat socketcall (objdump of both vmlinux). So 32-bit
 * callers are reported too now; the event still says syscall 42.
 */
static struct kprobe kp_connect = {
    .symbol_name = "__sys_connect",
    .pre_handler = connect_pre_handler,
};

/* ── ptrace kprobe ────────────────────────────────────────── */
static int ptrace_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    struct pt_regs *u = syscall_uregs(regs);
    long request = (long)u->di;
    /* TRACEME (0), PEEKTEXT (1), ATTACH and SEIZE. This said "ATTACH and
     * PEEKTEXT/DATA" and tested 0 and 1, which are TRACEME and PEEKTEXT —
     * PEEKDATA is 2 — and it did not test PTRACE_SEIZE at all, the attach
     * gdb and strace actually use. Every peek needs an attach first, so the
     * attach is the event; SEIZE is that attach under another name. */
    if (request != PTRACE_ATTACH && request != PTRACE_SEIZE &&
        request != PTRACE_TRACEME && request != PTRACE_PEEKTEXT)
        return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_ptrace, SYNAPSE_EVT_PTRACE);
    e.args[0] = u->di;  /* request */
    e.args[1] = u->si;  /* pid */

    ring_push(&e);
    synapse_stat_event();
    return 0;
}

static struct kprobe kp_ptrace = {
    .symbol_name = "__x64_sys_ptrace",
    .pre_handler = ptrace_pre_handler,
};

/* ── init_module kprobe ───────────────────────────────────── */
static int insmod_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_init_module, SYNAPSE_EVT_MODULE);
    snprintf(e.filename, sizeof(e.filename), "module_load pid=%u", e.pid);

    ring_push(&e);
    synapse_stat_event();

    pr_info("synapse_kmod: module load detected from pid=%u (%s)\n",
            e.pid, e.comm);
    return 0;
}

static struct kprobe kp_insmod = {
    .symbol_name = "__x64_sys_init_module",
    .pre_handler = insmod_pre_handler,
};

static struct kprobe kp_finit_module = {
    .symbol_name = "__x64_sys_finit_module",
    .pre_handler = insmod_pre_handler,
};

/* ── setuid kprobe ────────────────────────────────────────── */
/*
 * ⚠ THE ONE-ARGUMENT CREDENTIAL CALLS ARE PROBED ON __sys_*, NOT ON THEIR
 * SYSCALL WRAPPERS: setuid, setgid, setfsuid, setfsgid.
 *
 * Since 6.9, x86 dispatches syscalls through the switch in x64_sys_call(), and
 * clang (the CachyOS kernel's compiler) inlines these one-line __x64_sys_*
 * wrappers into it. x64_sys_call calls __sys_setuid directly, so a kprobe on
 * __x64_sys_setuid registers fine and never fires: setuid(0) went unreported on
 * the desktop's kernel, and kmod_vm_test caught it on 7.2.7-cachyos. Every
 * path (x64, the ia32 compat entry, setuid16) calls __sys_setuid out of line
 * on both the clang and the gcc kernel, so the probes sit there. That also
 * brings in the 32-bit calls, which no probe saw before. These are plain C
 * functions: the id is the first argument register itself, not a pt_regs
 * pointer, so syscall_uregs() does not apply.
 */
static int setuid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;

    uid_t target_uid = (uid_t)regs->di;
    /* Only interesting if escalating to root */
    if (target_uid != 0) return 0;

    struct synapse_syscall_event e = {0};
    fill_event(&e, __NR_setuid, SYNAPSE_EVT_SETUID);
    e.args[0] = target_uid;

    ring_push(&e);
    synapse_stat_event();
    return 0;
}

static struct kprobe kp_setuid = {
    .symbol_name = "__sys_setuid",
    .pre_handler = setuid_pre_handler,
};

/* ── the rest of the credential family ────────────────────── */
/*
 * setuid(0) was the only one probed, so setresuid(0,0,0) — what sudo, su and
 * every modern privilege change actually call — changed identity unseen, and
 * so did every gid change and capset. The rule stays the setuid probe's:
 * report a change whose TARGET is root (uid or gid 0). -1 means "unchanged"
 * and is never a target.
 */
static void cred_report(int nr, u64 target)
{
    struct synapse_syscall_event e = {0};
    fill_event(&e, nr, SYNAPSE_EVT_SETUID);
    e.args[0] = target;
    ring_push(&e);
    synapse_stat_event();
}

#define CRED_ID_ROOT(x) ((u32)(x) == 0)

static int setreuid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    if (CRED_ID_ROOT(u->di) || CRED_ID_ROOT(u->si)) cred_report(__NR_setreuid, 0);
    return 0;
}
static int setresuid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    if (CRED_ID_ROOT(u->di) || CRED_ID_ROOT(u->si) || CRED_ID_ROOT(u->dx))
        cred_report(__NR_setresuid, 0);
    return 0;
}
static int setfsuid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    if (CRED_ID_ROOT(regs->di)) cred_report(__NR_setfsuid, 0);   /* __sys_setfsuid: see setuid */
    return 0;
}
static int setgid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    if (CRED_ID_ROOT(regs->di)) cred_report(__NR_setgid, 0);   /* __sys_setgid: see setuid */
    return 0;
}
static int setregid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    if (CRED_ID_ROOT(u->di) || CRED_ID_ROOT(u->si)) cred_report(__NR_setregid, 0);
    return 0;
}
static int setresgid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    if (CRED_ID_ROOT(u->di) || CRED_ID_ROOT(u->si) || CRED_ID_ROOT(u->dx))
        cred_report(__NR_setresgid, 0);
    return 0;
}
static int setfsgid_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    if (CRED_ID_ROOT(regs->di)) cred_report(__NR_setfsgid, 0);   /* __sys_setfsgid: see setuid */
    return 0;
}

/*
 * capset(header, data): a process that is not root switching on an
 * administrator-class capability. Root sets capabilities all day (every
 * systemd unit with CapabilityBoundingSet= does, at start); a non-root process
 * turning on CAP_SYS_ADMIN is the one worth a line. arg0 is the effective set
 * it asked for. The set is in user memory, read without faulting (preemption
 * is off here); a set that cannot be read is not reported.
 */
#define CAPSET_ADMIN_MASK ( \
    (1ULL << 1)  /* DAC_OVERRIDE */ | (1ULL << 2)  /* DAC_READ_SEARCH */ | \
    (1ULL << 6)  /* SETGID */       | (1ULL << 7)  /* SETUID */          | \
    (1ULL << 12) /* NET_ADMIN */    | (1ULL << 16) /* SYS_MODULE */      | \
    (1ULL << 17) /* SYS_RAWIO */    | (1ULL << 19) /* SYS_PTRACE */      | \
    (1ULL << 21) /* SYS_ADMIN */    | (1ULL << 39) /* BPF */)

static int capset_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    if (from_kuid_munged(&init_user_ns, current_euid()) == 0) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    u32 d[6];                       /* two __user_cap_data_struct */
    if (!u->si || copy_from_user_nofault(d, (const void __user *)u->si, sizeof(d)))
        return 0;
    u64 eff = (u64)d[0] | ((u64)d[3] << 32);
    if (eff & CAPSET_ADMIN_MASK) cred_report(__NR_capset, eff);
    return 0;
}

static struct kprobe kp_setreuid  = { .symbol_name = "__x64_sys_setreuid",  .pre_handler = setreuid_pre_handler  };
static struct kprobe kp_setresuid = { .symbol_name = "__x64_sys_setresuid", .pre_handler = setresuid_pre_handler };
static struct kprobe kp_setfsuid  = { .symbol_name = "__sys_setfsuid",      .pre_handler = setfsuid_pre_handler  };
static struct kprobe kp_setgid    = { .symbol_name = "__sys_setgid",        .pre_handler = setgid_pre_handler    };
static struct kprobe kp_setregid  = { .symbol_name = "__x64_sys_setregid",  .pre_handler = setregid_pre_handler  };
static struct kprobe kp_setresgid = { .symbol_name = "__x64_sys_setresgid", .pre_handler = setresgid_pre_handler };
static struct kprobe kp_setfsgid  = { .symbol_name = "__sys_setfsgid",      .pre_handler = setfsgid_pre_handler  };
static struct kprobe kp_capset    = { .symbol_name = "__x64_sys_capset",    .pre_handler = capset_pre_handler    };

/* ── mount ─────────────────────────────────────────────────── */
/*
 * synguard ships `escalate-bind-mount` and nothing ever fed it: mount was not
 * probed. What is reported is what that rule is about — a bind or a move in
 * the HOST's mount namespace, which is how a root attacker lays a file over
 * /etc or /usr/bin. Mounting a new filesystem (a USB stick) is not, and
 * neither is anything inside another mount namespace: bubblewrap, flatpak
 * and every container mount constantly in their own. filename is the TARGET;
 * arg0 the MS_* flags.
 */
static bool in_host_mntns(void)
{
    return current->nsproxy && init_task.nsproxy &&
           current->nsproxy->mnt_ns == init_task.nsproxy->mnt_ns;
}

static void mount_report(int nr, const char __user *target, u64 flags)
{
    struct synapse_syscall_event e = {0};
    fill_event(&e, nr, SYNAPSE_EVT_MOUNT);
    e.args[0] = flags;
    if (target &&
        strncpy_from_user(e.filename, target, sizeof(e.filename) - 1) <= 0)
        e.filename[0] = '\0';
    ring_push(&e);
    synapse_stat_event();
}

/* mount(dev_name, dir_name, type, flags, data) */
static int mount_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    u64 flags = u->r10;
    if (!(flags & (MS_BIND | MS_MOVE)) || !in_host_mntns()) return 0;
    mount_report(__NR_mount, (const char __user *)u->si, flags);
    return 0;
}

/*
 * Is the detached mount behind `fd` a whole filesystem, root and all?
 *
 * The new mount API ends a new filesystem and a bind the same way:
 * fsopen -> fsmount -> move_mount(fd, "", ..., MOVE_MOUNT_F_EMPTY_PATH), and
 * open_tree(OPEN_TREE_CLONE) -> the same move_mount. util-linux's mount(8)
 * takes that path whenever the kernel has it, so every automount of a data
 * disk arrived as a "bind": 220 of the 240 escalate-bind-mount alerts in one
 * boot on the desktop were its two NTFS disks. fsmount's mount is its
 * superblock's root; a bind of a file or of a directory inside a filesystem
 * is not, and that is the bind the rule is for. A clone of a filesystem's own
 * root reads as new here, and is equivalent to mounting that filesystem
 * again, which is not reported either. A btrfs subvolume is not its
 * superblock's root, so a subvolume mount is still reported.
 *
 * fget_raw/fput: the fd table holds its own reference, so fput never drops
 * the last one here, and neither sleeps.
 */
static bool move_source_is_whole_fs(int fd)
{
    struct file *f = fget_raw((unsigned int)fd);
    bool whole = false;

    if (!f) return false;
    if (f->f_path.mnt && f->f_path.mnt->mnt_sb &&
        f->f_path.dentry == f->f_path.mnt->mnt_root &&
        f->f_path.mnt->mnt_root == f->f_path.mnt->mnt_sb->s_root)
        whole = true;
    fput(f);
    return whole;
}

/* move_mount(from_dfd, from_path, to_dfd, to_path, flags): the new mount API
 * attaches with this, so it is a mount by any other name. */
static int move_mount_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    if (!synapse_events_enabled()) return 0;
    if (!in_host_mntns()) return 0;
    struct pt_regs *u = syscall_uregs(regs);
    if ((u->r8 & MOVE_MOUNT_F_EMPTY_PATH) && move_source_is_whole_fs((int)u->di))
        return 0;   /* a new filesystem, attached */
    mount_report(__NR_move_mount, (const char __user *)u->r10, MS_MOVE);
    return 0;
}

static struct kprobe kp_mount      = { .symbol_name = "__x64_sys_mount",      .pre_handler = mount_pre_handler      };
static struct kprobe kp_move_mount = { .symbol_name = "__x64_sys_move_mount", .pre_handler = move_mount_pre_handler };

/* ── signals to the security daemons ───────────────────────── */
/*
 * Killing or stopping synguard is the first thing an attacker with root does,
 * and until now it left nothing but a restart line in the journal. Reported:
 * a terminating or stopping signal to pid 1, to synguard, synnet or synapd, or
 * to every process at once (kill -1). NOT reported: anything systemd sends —
 * stopping and restarting units is its job, and it logs that itself.
 *
 * The event is in the ring before the signal lands, and a restarted synguard
 * reads the ring from the oldest event still there, so killing it does not
 * erase the record of having killed it. filename is the target's comm (or
 * "(all)"); arg0 the signal.
 */
static bool signal_is_hostile(int sig)
{
    switch (sig) {
    case SIGINT: case SIGQUIT: case SIGABRT: case SIGKILL:
    case SIGTERM: case SIGSTOP: case SIGTSTP:
        return true;
    default:
        return false;
    }
}

static const char *const signal_watched[] = { "synguard", "synnet", "synapd", NULL };

static void signal_check(int nr, pid_t target, int sig)
{
    if (!synapse_events_enabled() || !signal_is_hostile(sig)) return;
    if (task_tgid_nr(current) == 1) return;           /* systemd */

    char comm[TASK_COMM_LEN] = "";
    if (target == -1) {
        strscpy(comm, "(all)", sizeof(comm));
    } else if (target > 0) {
        struct task_struct *t;
        bool watched = false;
        rcu_read_lock();
        t = pid_task(find_vpid(target), PIDTYPE_PID);
        if (t) {
            if (task_tgid_nr(t) == 1) {
                watched = true;
            } else {
                for (int i = 0; signal_watched[i]; i++)
                    if (strncmp(t->comm, signal_watched[i], TASK_COMM_LEN) == 0)
                        watched = true;
            }
            if (watched) memcpy(comm, t->comm, TASK_COMM_LEN);
        }
        rcu_read_unlock();
        if (!watched) return;
        comm[TASK_COMM_LEN - 1] = '\0';
    } else {
        return;                                        /* a process group */
    }

    struct synapse_syscall_event e = {0};
    fill_event(&e, nr, SYNAPSE_EVT_SIGNAL);
    e.args[0] = (u64)sig;
    e.args[1] = (u64)(s64)target;
    strscpy(e.filename, comm, sizeof(e.filename));
    ring_push(&e);
    synapse_stat_event();
}

/* kill(pid, sig) */
static int kill_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    struct pt_regs *u = syscall_uregs(regs);
    signal_check(__NR_kill, (pid_t)u->di, (int)u->si);
    return 0;
}
/* tkill(tid, sig) */
static int tkill_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    struct pt_regs *u = syscall_uregs(regs);
    signal_check(__NR_tkill, (pid_t)u->di, (int)u->si);
    return 0;
}
/* tgkill(tgid, tid, sig) */
static int tgkill_pre_handler(struct kprobe *p, struct pt_regs *regs)
{
    struct pt_regs *u = syscall_uregs(regs);
    signal_check(__NR_tgkill, (pid_t)u->si, (int)u->dx);
    return 0;
}

static struct kprobe kp_kill   = { .symbol_name = "__x64_sys_kill",   .pre_handler = kill_pre_handler   };
static struct kprobe kp_tkill  = { .symbol_name = "__x64_sys_tkill",  .pre_handler = tkill_pre_handler  };
static struct kprobe kp_tgkill = { .symbol_name = "__x64_sys_tgkill", .pre_handler = tgkill_pre_handler };

/* ── Probe table ──────────────────────────────────────────── */
/* openat is NOT here: it is a kretprobe and registers separately. Its inner
 * kp is still handed to the integrity watchdog below, so disarming it is as
 * visible as disarming any of these. */
static struct kprobe *all_probes[] = {
    &kp_execve,
    &kp_execveat,
    &kp_socket,
    &kp_connect,
    &kp_ptrace,
    &kp_insmod,
    &kp_finit_module,
    &kp_setuid,
    &kp_setreuid,
    &kp_setresuid,
    &kp_setfsuid,
    &kp_setgid,
    &kp_setregid,
    &kp_setresgid,
    &kp_setfsgid,
    &kp_capset,
    &kp_mount,
    &kp_move_mount,
    &kp_kill,
    &kp_tkill,
    &kp_tgkill,
};

#define N_PROBES  ARRAY_SIZE(all_probes)

/* Track which probes were successfully registered — some symbols may not
 * be kprobeable on a given kernel, and enable/disable/unregister on a
 * never-registered kprobe is undefined. */
static bool probe_registered[ARRAY_SIZE(all_probes)];


/* ── Enable / disable ─────────────────────────────────────── */
static bool g_probes_enabled = true;

/*
 * Odd while a flip is re-arming or disarming the probes. enable_kprobe()
 * takes a mutex and patches text, so a flip is one probe at a time over tens
 * of milliseconds, and the watchdog's integrity check (softirq, every 5 s)
 * landing inside it saw probes that were legitimately still off and logged
 * "possible tampering" for our own write — game mode flips capture off and
 * on around every game. The check skips any scan that overlaps a flip.
 */
static atomic_t g_probes_flip_seq = ATOMIC_INIT(0);
static DEFINE_MUTEX(g_probes_flip_lock);   /* one sysfs writer at a time */

void synapse_probe_set_enabled(bool enabled)
{
    mutex_lock(&g_probes_flip_lock);
    if (enabled == g_probes_enabled) goto out;

    atomic_inc(&g_probes_flip_seq);
    smp_mb__after_atomic();
    WRITE_ONCE(g_probes_enabled, enabled);

    if (g_ring.events) {
        if (enabled) {
            for (int i = 0; i < (int)N_PROBES; i++)
                if (probe_registered[i]) enable_kprobe(all_probes[i]);
            for (int i = 0; i < (int)N_KRETPROBES; i++)
                if (kretprobe_registered[i]) enable_kretprobe(all_kretprobes[i]);
            pr_info("synapse_kmod: probes enabled\n");
        } else {
            for (int i = 0; i < (int)N_PROBES; i++)
                if (probe_registered[i]) disable_kprobe(all_probes[i]);
            for (int i = 0; i < (int)N_KRETPROBES; i++)
                if (kretprobe_registered[i]) disable_kretprobe(all_kretprobes[i]);
            pr_info("synapse_kmod: probes disabled\n");
        }
    }

    smp_mb__before_atomic();
    atomic_inc(&g_probes_flip_seq);
out:
    mutex_unlock(&g_probes_flip_lock);
}

/* ── Self-integrity: are our probes still armed? ──────────── */
/*
 * Returns the number of probes we registered and intend to be active that
 * have been disarmed or removed out from under us (KPROBE_FLAG_DISABLED via
 * an external disable_kprobe(), or KPROBE_FLAG_GONE). 0 == healthy.
 *
 * This detects a targeted attempt to blind the monitor by disarming its
 * probes. It reads flags only, so it is safe from the watchdog timer
 * (softirq) context. Note: the global `echo 0 > .../kprobes/enabled` switch
 * disarms without setting per-probe flags and is not visible here — that
 * remains a known gap (no exported kprobes_all_disarmed).
 */
int synapse_probe_integrity_check(void)
{
    int i, tampered = 0;
    int seq = atomic_read(&g_probes_flip_seq);

    if (seq & 1) return 0;              /* a flip is re-arming or disarming them */
    smp_rmb();
    if (!READ_ONCE(g_probes_enabled)) return 0;   /* we disabled them on purpose */

    for (i = 0; i < (int)N_PROBES; i++) {
        if (!probe_registered[i]) continue;
        if (all_probes[i]->flags &
            (KPROBE_FLAG_DISABLED | KPROBE_FLAG_GONE))
            tampered++;
    }

    /* A kretprobe's inner kp carries the same flags, so the open family is
     * covered by the watchdog exactly as it was when openat was a plain
     * kprobe. Leaving them out would have made the file-open probes the ones
     * an attacker could disarm unobserved. */
    for (i = 0; i < (int)N_KRETPROBES; i++)
        if (kretprobe_registered[i] &&
            (all_kretprobes[i]->kp.flags & (KPROBE_FLAG_DISABLED | KPROBE_FLAG_GONE)))
            tampered++;

    smp_rmb();
    if (atomic_read(&g_probes_flip_seq) != seq) return 0;   /* a flip began mid-scan */
    return tampered;
}

/* ── Init / exit ──────────────────────────────────────────── */
int synapse_probe_init(int ring_size)
{
    int ret, i, ok = 0;

    ret = ring_init(ring_size);
    if (ret) return ret;

    /* Register probes individually — some symbols may not be
     * kprobeable on this kernel, and that's fine. */
    for (i = 0; i < (int)N_PROBES; i++) {
        ret = register_kprobe(all_probes[i]);
        if (ret) {
            pr_warn("synapse_kmod: kprobe %s failed: %d (skipping)\n",
                    all_probes[i]->symbol_name, ret);
            probe_registered[i] = false;
        } else {
            probe_registered[i] = true;
            ok++;
        }
    }

    /* openat separately: it is a kretprobe so it can report the syscall's
     * return value. A failure here is not fatal for the same reason the others
     * are not, but it is louder — openat is the probe the file-access rules are
     * built on, and losing it silently would leave a policy that looks armed
     * with nothing feeding it. */
    for (i = 0; i < (int)N_KRETPROBES; i++) {
        ret = register_kretprobe(all_kretprobes[i]);
        /* The open funnel was renamed: do_filp_open → do_file_open in 7.3.
         * A missing symbol fails before register_kretprobe() touches the
         * struct, so the next name can simply be tried in its place. */
        for (int k = 1; ret == -ENOENT && all_kretprobes[i] == &kr_openat &&
                        k < (int)ARRAY_SIZE(openat_funnel_syms); k++) {
            kr_openat.kp.symbol_name = openat_funnel_syms[k];
            kr_openat.kp.addr = NULL;
            ret = register_kretprobe(&kr_openat);
        }
        if (ret) {
            if (all_kretprobes[i] == &kr_openat)
                pr_warn("synapse_kmod: kretprobe %s failed: %d — file-open "
                        "events are NOT being reported this boot\n",
                        kr_openat.kp.symbol_name, ret);
            else
                pr_warn("synapse_kmod: kretprobe %s failed: %d (skipping)\n",
                        all_kretprobes[i]->kp.symbol_name, ret);
            kretprobe_registered[i] = false;
        } else {
            kretprobe_registered[i] = true;
            ok++;
            if (all_kretprobes[i] == &kr_openat)
                pr_info("synapse_kmod: openat is reported from %s\n",
                        kr_openat.kp.symbol_name);
        }
    }

    if (ok == 0) {
        pr_err("synapse_kmod: no kprobes registered — probes disabled\n");
        ring_free();
        return -ENODEV;
    }

    pr_info("synapse_kmod: %d/%zu probes registered (the open family as "
            "kretprobes), ring_size=%d\n", ok, N_PROBES + N_KRETPROBES, ring_size);
    return 0;
}

void synapse_probe_exit(void)
{
    int i;
    if (g_ring.events) {
        for (i = 0; i < (int)N_PROBES; i++) {
            if (probe_registered[i])
                unregister_kprobe(all_probes[i]);
        }
        /* unregister_kretprobe() waits out in-flight return instances, so no
         * handler can still be running against the ring we free below. */
        for (i = 0; i < (int)N_KRETPROBES; i++) {
            if (kretprobe_registered[i]) {
                unregister_kretprobe(all_kretprobes[i]);
                kretprobe_registered[i] = false;
            }
        }
        ring_free();
    }
}
