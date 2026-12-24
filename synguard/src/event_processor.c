/*
 * event_processor.c — Event reading and processing pipeline
 *
 * Reads the syscall event stream from synapse_kmod via
 * /sys/kernel/synapse/syscall_log and runs each event through:
 *
 *   1. Baseline anomaly check (fast, in-memory)
 *   2. Rule engine evaluation  (fast, O(rules) matching)
 *   3. AI classification       (slow, only on ESCALATE)
 *   4. Action dispatch         (log / alert / deny / quarantine)
 *
 * The reader runs in a dedicated thread, polling at a configurable
 * interval. Events are parsed from the text format emitted by the
 * kmod ring buffer.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 * https://github.com/velle999/SYNAPSE
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <time.h>
#include <sys/stat.h>

#include "synguard.h"
#include "sg_log.h"
#ifdef SYNGUARD_HAVE_BPF_LSM
#include "sg_lower.h"
#include "sg_bpf.h"
#endif

/* ── kmod event log format ────────────────────────────────── */
/*
 * Each line from /sys/kernel/synapse/syscall_log:
 *   "<timestamp_ns> <pid> <uid> <syscall_nr> <comm> <filename>\n"
 *
 * filename may be "-" if not applicable.
 */

/* Syscall nr → event type mapping */
static evt_type_t syscall_to_evt(uint32_t nr)
{
    /* Linux x86_64 syscall numbers */
    switch (nr) {
    case 59:  /* execve    */
    case 322: /* execveat  */  return EVT_EXEC;
    case 257: /* openat    */
    case 2:   /* open      */  return EVT_OPEN;
    case 41:  /* socket    */
    case 42:  /* connect   */  return EVT_SOCKET;
    case 101: /* ptrace    */  return EVT_PTRACE;
    case 175: /* init_module */
    case 313: /* finit_module*/ return EVT_MODULE;
    case 165: /* mount     */
    case 429: /* move_mount */ return EVT_MOUNT;
    case 105: /* setuid    */
    case 106: /* setgid    */
    case 113: /* setreuid  */
    case 114: /* setregid  */
    case 117: /* setresuid */
    case 119: /* setresgid */
    case 122: /* setfsuid  */
    case 123: /* setfsgid  */
    case 126: /* capset    */  return EVT_SETUID;
    case 62:  /* kill      */
    case 200: /* tkill     */
    case 234: /* tgkill    */  return EVT_SIGNAL;
    case 85:  /* creat     */
    case 437: /* openat2   */  return EVT_OPEN;
    default:                   return EVT_UNKNOWN;
    }
}

int kmod_parse_event(const char *line, sg_event_t *out)
{
    /* comm and filename arrive ESCAPED (\xHH for whitespace/backslash), so each
     * is one token no matter what it contains — see synguard.h. The buffers are
     * sized for a fully-escaped field (4x) so a hostile comm can't be truncated
     * mid-escape. */
    char comm_esc[SG_ESC_MAX_COMM] = {0};
    char fname_esc[SG_ESC_MAX_FILENAME] = {0};
    char ret_tok[16] = {0};
    unsigned int wire_flags = 0;
    unsigned long long arg0 = 0;
    memset(out, 0, sizeof(*out));

    /* The kmod appends "flags arg0" after the filename (newer log format) and
     * "ret" after that (newer still); older kmods stop earlier, so every
     * trailing field is optional and absence must not be read as a value. */
    int n = sscanf(line, "%llu %u %u %u %79s %639s %x %llu %15s",
                   (unsigned long long *)&out->timestamp_ns,
                   &out->pid, &out->uid, &out->syscall_nr,
                   comm_esc, fname_esc, &wire_flags, &arg0, ret_tok);

    if (n < 5) return -1;

    sg_str_unescape(out->comm, sizeof(out->comm), comm_esc);

    if (n >= 6 && strcmp(fname_esc, "-") != 0)
        sg_str_unescape(out->filename, sizeof(out->filename), fname_esc);

    if (n >= 8) {
        out->evt_type = (uint8_t)wire_flags;
        out->arg0     = arg0;
        out->has_arg0 = 1;
    } else {
        out->evt_type = syscall_to_evt(out->syscall_nr);
    }

    /*
     * "-" is the kmod saying "reported at syscall entry, outcome unknown".
     * strtol() is not a substitute for that check: it returns 0 for a
     * non-numeric token, and 0 is "success" — the one misreading that would
     * turn a refused open back into an enforceable access.
     */
    if (n >= 9 && strcmp(ret_tok, "-") != 0) {
        char *end = NULL;
        long v = strtol(ret_tok, &end, 10);
        if (end && *end == '\0') {
            out->ret     = (int32_t)v;
            out->has_ret = 1;
        }
    }
    return 0;
}

/* ── Should a DENY actually kill? ─────────────────────────── */
/*
 * DENY means "this must not happen". It is dispatched from a record of
 * something that ALREADY happened, so there are two cases where the kill
 * prevents nothing at all and the process tree is destroyed for free. Both
 * have now occurred on a live desktop, which is why they are checked here
 * rather than documented as a caveat.
 *
 * Returns NULL to kill, or a short reason to log instead. The reason is
 * written into the alert, so a suppressed kill is never silent: the operator
 * still sees the detection and sees why enforcement stood down.
 */
/*
 * Whether the kernel gate is refusing opens RIGHT NOW, behind one indirection.
 *
 * The BPF layer is a compile-time option, so in a build without it the check
 * below would vanish entirely and the second half of this predicate would be
 * dead code that no test could reach. The seam lets the test drive both
 * answers on any build; the daemon never touches it.
 */
static int gate_live_default(void)
{
#ifdef SYNGUARD_HAVE_BPF_LSM
    return sg_bpf_enforcement_live();
#else
    return 0;
#endif
}

static int (*g_gate_live)(void) = gate_live_default;

void sg_deny_set_gate_probe_for_test(int (*fn)(void))
{
    g_gate_live = fn ? fn : gate_live_default;
}

const char *sg_deny_suppression_reason(synguard_state_t *s,
                                       const sg_event_t *e,
                                       const char *rule_name)
{
    /*
     * 1. The syscall failed. The probes report openat at syscall exit now, so
     *    a negative return is the kernel saying the access did not occur —
     *    ENOENT at lookup, EACCES at inode_permission, EPERM from an LSM.
     *    Killing for a refused access punishes an attempt the system already
     *    defeated. Detection still fires; only the kill stands down.
     *
     *    has_ret == 0 (an older kmod, or a probe still reporting at entry)
     *    deliberately falls through to the kill. Unknown is not success, but
     *    it is not failure either, and quietly disarming enforcement on every
     *    event an older kmod produces would be a far worse failure than the
     *    one this guards.
     */
    if (SG_EVENT_FAILED(e))
        return "syscall failed";

    /*
     * 2. The BPF-LSM gate is armed for this exact rule. It returns -EPERM
     *    from file_open synchronously, so the open this event describes was
     *    already refused in-kernel — or never reached the hook, which means
     *    it failed even earlier. sg_bpf_enforcement_live() is what makes this
     *    safe to assume: it is false during warmup, false with the budget
     *    spent, and false if the gate never attached, and in each of those
     *    cases the post-hoc kill is the only enforcement there is.
     */
    for (int i = 0; i < s->bpf_enforced_count; i++) {
        if (strcmp(s->bpf_enforced_rules[i], rule_name) != 0)
            continue;
        if (g_gate_live())
            return "denied in-kernel";
        break;   /* armed but not live — the post-hoc kill is all we have */
    }

    return NULL;
}

/* ── Verdict name (for logging) ───────────────────────────── */
static const char *verdict_name(sg_verdict_t v)
{
    switch (v) {
    case VERDICT_ALLOW:      return "ALLOW";
    case VERDICT_LOG:        return "LOG";
    case VERDICT_ALERT:      return "ALERT";
    case VERDICT_ESCALATE:   return "ESCALATE";
    case VERDICT_DENY:       return "DENY";
    case VERDICT_QUARANTINE: return "QUARANTINE";
    default:                 return "UNKNOWN";
    }
}

/* ── Active canary: detect probe blinding ─────────────────────
 *
 * The in-kernel self-integrity check can see a targeted disable_kprobe() but
 * NOT the global `echo 0 > /sys/kernel/debug/kprobes/enabled` switch, which
 * disarms every kprobe without setting per-probe flags (the flag it does set,
 * kprobes_all_disarmed, is not exported to modules).
 *
 * We close that gap from userspace: synguard periodically open()s a sentinel
 * path that IS on the kmod's sensitive list, then confirms the resulting event
 * comes back through the syscall feed. If our own opens stop showing up while
 * event capture is supposed to be on, the probes are disarmed — however it
 * happened — and we raise a CRITICAL alert.
 */
#define CANARY_PATH        "/sys/kernel/synapse/version"  /* matches "/sys/kernel/" */
#define CANARY_INTERVAL_S  20
#define CANARY_GRACE_S      6      /* must return within this after firing */
#define CANARY_MISS_ALERT   2      /* consecutive misses before alerting */

static time_t canary_last_fire = 0;
static time_t canary_fired_at  = 0;
static int    canary_pending   = 0;
static int    canary_misses    = 0;

/* True if the kmod says event capture is currently enabled. When it is off
 * (config events_enabled=0) a missing canary is expected, so the canary stands
 * down — and canary_tick() raises ONE alert saying capture is off instead.
 *
 * ⚠ That alert is new with synapse_kmod 29, and it is not optional. Before it,
 * the kmod's config attribute never reported 0: the switch disabled the probes
 * and the file went on reading events_enabled=1. So this function always said
 * "on", the canary kept firing into a blind kmod, and after two misses it
 * raised a CRITICAL — which is how switching capture off, by anyone, has
 * always been reported. Once the file tells the truth, standing down quietly
 * would have made the blinding switch the one silent way to blind synguard. It
 * cannot tell an admin (or game mode's game_quiet_kmod) from an attacker with
 * root, so it says so either way. */
static int kmod_events_enabled(void)
{
    int fd = open("/sys/kernel/synapse/config", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 1;   /* can't tell → assume on */
    char buf[128] = {0};
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return 1;
    return strstr(buf, "events_enabled=0") ? 0 : 1;
}

/* Recognise our own canary event coming back through the feed. */
static int capture_off_reported;   /* reader thread only */

static int is_canary_event(const sg_event_t *e)
{
    return e->evt_type == EVT_OPEN &&
           strcmp(e->comm, "synguard") == 0 &&
           strstr(e->filename, "synapse/version") != NULL;
}

/* Called each reader iteration: fire a new canary on schedule and alert if a
 * previously fired one never came back. */
static void canary_tick(synguard_state_t *s)
{
    if (!s->kmod_present) return;

    time_t now = time(NULL);

    /* A pending canary that blew its grace window is a miss. */
    if (canary_pending && (now - canary_fired_at) > CANARY_GRACE_S) {
        canary_pending = 0;
        canary_misses++;
        sg_log(LOG_WARNING,
               "canary: kmod did not report our sentinel open (miss %d)",
               canary_misses);
        if (canary_misses == CANARY_MISS_ALERT) {
            sg_alert_t a = {
                .timestamp = now,
                .verdict   = VERDICT_ALERT,
                .threat    = THREAT_CRITICAL,
            };
            strncpy(a.event.comm, "synapse_kmod", sizeof(a.event.comm) - 1);
            a.event.evt_type = EVT_UNKNOWN;
            snprintf(a.reason, sizeof(a.reason),
                     "canary: syscall probes are not reporting — monitoring "
                     "may be blinded (kprobes disabled / tampered)");
            snprintf(a.action_taken, sizeof(a.action_taken), "alert");
            s->stats.alerts++;
            action_alert(s, &a);
            if (s->config.audit_enabled)
                audit_write(s, &a);
        }
    }

    /* Fire a fresh canary on schedule (only while capture should be on). */
    if (!canary_pending && (now - canary_last_fire) >= CANARY_INTERVAL_S) {
        if (!kmod_events_enabled()) {
            canary_last_fire = now;
            if (!capture_off_reported) {
                capture_off_reported = 1;
                sg_alert_t a = {
                    .timestamp = now,
                    .verdict   = VERDICT_ALERT,
                    .threat    = THREAT_CRITICAL,
                };
                strncpy(a.event.comm, "synapse_kmod", sizeof(a.event.comm) - 1);
                a.event.evt_type = EVT_UNKNOWN;
                snprintf(a.reason, sizeof(a.reason),
                         "kmod event capture is switched OFF "
                         "(/sys/kernel/synapse/config events_enabled=0) — "
                         "synguard sees nothing until it is back on");
                snprintf(a.action_taken, sizeof(a.action_taken), "alert");
                s->stats.alerts++;
                action_alert(s, &a);
                if (s->config.audit_enabled)
                    audit_write(s, &a);
            }
            return;
        }
        if (capture_off_reported) {
            capture_off_reported = 0;
            canary_misses = 0;
            sg_log(LOG_WARNING, "canary: kmod event capture is back on");
        }
        int fd = open(CANARY_PATH, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) close(fd);
        canary_last_fire = now;
        canary_fired_at  = now;
        canary_pending   = 1;
    }
}

/* ── Worm / C2 egress detector (netwatch) ─────────────────────
 *
 * The kmod reports connect() with the destination ("A.B.C.D:port" or
 * "[v6]:port") in filename, syscall_nr 42. Per process, over a short sliding
 * window, we look for the shapes that actually separate a worm from a busy
 * browser:
 *
 *   sweep   many distinct hosts inside ONE /24 — lateral movement and worm
 *           spreading walk a subnet host by host; a browser never does.
 *   scan    many distinct hosts on non-web ports — a scanner hunting 22/445/
 *           3389 fans out wide; a browser only ever speaks 80/443/8080/8443.
 *   flood   a large number of connects to one or two hosts — a retry storm, or
 *           a beacon hammering its C2.
 *
 * Raw counts are NOT signatures, which is the trap the first version fell into:
 * "20 distinct hosts OR 80 connects in 10s" is an ordinary news page (~80
 * connections to ~30 CDN hosts), so it called Firefox a worm. Every rule here
 * has to stay silent for that and still fire on a subnet sweep.
 *
 * Loopback is skipped outright — connecting to 127.0.0.1 is not egress, and the
 * local AI daemons chat constantly.
 *
 * Purely additive: the event still flows through the normal rule pipeline.
 */
#define NW_TABLE       256         /* direct-mapped by pid (heuristic) */
#define NW_WINDOW_S     10         /* sliding window, seconds */
#define NW_DESTS        64         /* distinct hosts tracked per window */
#define NW_SUBNETS      32         /* distinct /24s tracked per window */
#define NW_SWEEP        20         /* distinct hosts in ONE /24 → sweep */
#define NW_SCAN         20         /* distinct non-web hosts → port scan */
#define NW_FLOOD       300         /* connects in the window ...          */
#define NW_FLOOD_HOSTS   2         /* ... spread over at most this many hosts */

struct nw_entry {
    uint32_t pid;
    time_t   win_start;
    int      conn_count;
    int      distinct;              /* distinct hosts this window */
    int      nonweb;                /* of those, how many on non-web ports */
    int      alerted;               /* one alert per window */
    uint32_t dest_hash[NW_DESTS];
    uint32_t sub_key[NW_SUBNETS];   /* /24 network address */
    uint16_t sub_hosts[NW_SUBNETS]; /* distinct hosts seen inside that /24 */
    int      nsubs;
    int      max_sub;               /* busiest /24's host count */
    char     max_sub_name[20];      /* "192.168.1.0/24" */
};
static struct nw_entry nw_table[NW_TABLE];
static pthread_mutex_t nw_lock = PTHREAD_MUTEX_INITIALIZER;

/*
 * Programs whose fan-out is their job (/etc/synguard/netwatch-exempt).
 *
 * Syncthing's relay pool connects to dozens of relays on 22067/22070 to rank
 * them: 5 "port scan" HIGH alerts in 5 boots, every one of them syncthing
 * (2026-10-15). The shape is exactly a scan's, so no threshold separates them —
 * the program does.
 *
 * Matched on /proc/<pid>/exe, never on comm: a worm can name itself
 * "syncthing" with one prctl(), but it cannot be /usr/bin/syncthing without
 * root. Resolved only when an alert is about to fire (once per pid per window),
 * so an ordinary connect pays nothing for it.
 */
#define NW_EXEMPT_MAX 32
static char nw_exempt[NW_EXEMPT_MAX][256];
static int  nw_exempt_n;

int netwatch_exempt_load(const char *path)
{
    char list[NW_EXEMPT_MAX][256];
    int n = 0;
    FILE *f = fopen(path, "r");
    int opened = f != NULL;
    if (f) {
        char line[512];
        while (fgets(line, sizeof(line), f) && n < NW_EXEMPT_MAX) {
            char *p = line;
            while (*p == ' ' || *p == '\t') p++;
            char *end = p + strcspn(p, "#\r\n");
            while (end > p && (end[-1] == ' ' || end[-1] == '\t')) end--;
            *end = '\0';
            if (*p != '/') {                /* blank, comment, or not a path */
                if (*p) sg_log(LOG_WARNING, "netwatch: %s: ignoring \"%s\" — "
                                            "not an absolute path", path, p);
                continue;
            }
            size_t len = (size_t)(end - p);
            if (len >= sizeof(list[0])) {   /* a cut path could match another */
                sg_log(LOG_WARNING, "netwatch: %s: ignoring a path of %zu "
                                    "bytes — the limit is %zu", path, len,
                       sizeof(list[0]) - 1);
                continue;
            }
            memcpy(list[n], p, len + 1);
            n++;
        }
        fclose(f);
    }
    pthread_mutex_lock(&nw_lock);
    memcpy(nw_exempt, list, sizeof(list[0]) * (size_t)n);
    nw_exempt_n = n;
    pthread_mutex_unlock(&nw_lock);
    return opened ? n : -1;
}

/* The listed path `pid` runs, or NULL. Called with nw_lock held. */
static const char *nw_exempt_exe(uint32_t pid)
{
    if (nw_exempt_n == 0) return NULL;
    char link[32], exe[256];
    snprintf(link, sizeof(link), "/proc/%u/exe", pid);
    ssize_t n = readlink(link, exe, sizeof(exe) - 1);
    if (n <= 0 || (size_t)n >= sizeof(exe) - 1)
        return NULL;                       /* gone, a kernel thread, or too long */
    exe[n] = '\0';
    /* A binary an upgrade replaced while it ran reads "<path> (deleted)". */
    size_t len = (size_t)n, sfx = strlen(" (deleted)");
    if (len > sfx && strcmp(exe + len - sfx, " (deleted)") == 0)
        exe[len - sfx] = '\0';
    for (int i = 0; i < nw_exempt_n; i++)
        if (strcmp(exe, nw_exempt[i]) == 0) return nw_exempt[i];
    return NULL;
}

static uint32_t nw_fnv1a(const char *s, size_t n)
{
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n && s[i]; i++) { h ^= (uint8_t)s[i]; h *= 16777619u; }
    return h ? h : 1;   /* reserve 0 for "empty slot" */
}

static int nw_is_web_port(unsigned port)
{
    return port == 80 || port == 443 || port == 8080 || port == 8443;
}

/* "A.B.C.D:port" / "[v6]:port" → host, port. IPv6 keeps its brackets. */
static int nw_split_dest(const char *dest, char *host, size_t hlen, unsigned *port)
{
    const char *colon = strrchr(dest, ':');
    if (!colon || colon == dest) return -1;

    size_t n = (size_t)(colon - dest);
    if (n >= hlen) return -1;

    memcpy(host, dest, n);
    host[n] = '\0';
    *port = (unsigned)strtoul(colon + 1, NULL, 10);
    return 0;
}

/* The /24 a host sits in. IPv4 only: there is no cheap IPv6 equivalent worth
 * the false positives, so v6 destinations simply never trip the sweep rule. */
static int nw_subnet24(const char *host, uint32_t *key, char *name, size_t nlen)
{
    unsigned a, b, c, d;
    char trailing;

    /* The %c catches trailing junk: a clean dotted quad matches exactly 4. */
    if (sscanf(host, "%u.%u.%u.%u%c", &a, &b, &c, &d, &trailing) != 4)
        return -1;
    if (a > 255 || b > 255 || c > 255 || d > 255)
        return -1;

    *key = (a << 24) | (b << 16) | (c << 8);
    snprintf(name, nlen, "%u.%u.%u.0/24", a, b, c);
    return 0;
}

/*
 * Record a connect and decide whether it trips a sweep/scan/flood alert.
 * Returns the threat level (THREAT_NONE when nothing tripped) and fills
 * `reason`, once per window.
 */
sg_threat_t netwatch_connect(const sg_event_t *e, char *reason, size_t rlen)
{
    char host[64];
    unsigned port = 0;

    if (e->filename[0] == '\0') return THREAT_NONE;
    if (nw_split_dest(e->filename, host, sizeof(host), &port) != 0)
        return THREAT_NONE;

    /* ⚠ PORT 0 IS AN ADDRESS LOOKUP, NOT A CONNECTION. glibc's getaddrinfo()
     * sorts its answers (RFC 6724) by connect()ing a UDP socket to each one
     * with port 0 to learn the source address; no packet leaves. One name with
     * twenty addresses was twenty "hosts on non-web ports", and 72 of 74 HIGH
     * scan alerts in one week were exactly that — Node's libuv workers,
     * Firefox's DNS Resolver, Chromium's thread pool. The probe sees connect()
     * at entry, with no socket type and no return value, so the port is the
     * only tell. Nothing can listen on port 0, so no service is reachable
     * there; a TCP "port 0 ping" used for host discovery is what this stops
     * counting. */
    if (port == 0)
        return THREAT_NONE;

    uint32_t subkey = 0;
    char subname[20] = {0};
    int have_sub = (nw_subnet24(host, &subkey, subname, sizeof(subname)) == 0);

    if (have_sub && (subkey >> 24) == 127)      /* loopback is not egress */
        return THREAT_NONE;

    uint32_t dh = nw_fnv1a(host, strlen(host));
    time_t now = time(NULL);
    sg_threat_t threat = THREAT_NONE;

    pthread_mutex_lock(&nw_lock);
    struct nw_entry *ent = &nw_table[e->pid % NW_TABLE];

    /* New pid in this slot, or window expired → start a fresh window. */
    if (ent->pid != e->pid || (now - ent->win_start) > NW_WINDOW_S) {
        memset(ent, 0, sizeof(*ent));
        ent->pid       = e->pid;
        ent->win_start = now;
    }

    ent->conn_count++;

    /* First sighting of this host in the window? Then it also counts towards
     * its /24 and, if the port isn't a web port, the scan tally. Repeat
     * connections to a host already seen only move conn_count. */
    int seen = 0;
    for (int i = 0; i < ent->distinct && i < NW_DESTS; i++)
        if (ent->dest_hash[i] == dh) { seen = 1; break; }

    if (!seen && ent->distinct < NW_DESTS) {
        ent->dest_hash[ent->distinct++] = dh;

        if (!nw_is_web_port(port))
            ent->nonweb++;

        if (have_sub) {
            int b;
            for (b = 0; b < ent->nsubs; b++)
                if (ent->sub_key[b] == subkey) break;

            if (b == ent->nsubs && ent->nsubs < NW_SUBNETS) {
                ent->sub_key[b]   = subkey;
                ent->sub_hosts[b] = 0;
                ent->nsubs++;
            }
            if (b < ent->nsubs) {
                ent->sub_hosts[b]++;
                if (ent->sub_hosts[b] > ent->max_sub) {
                    ent->max_sub = ent->sub_hosts[b];
                    snprintf(ent->max_sub_name, sizeof(ent->max_sub_name),
                             "%s", subname);
                }
            }
        }
    }

    /* The secfeed truncates a reason to 111 chars, so lead with the counts and
     * the destination — they are what a human acts on. */
    if (!ent->alerted) {
        if (ent->max_sub >= NW_SWEEP) {
            threat = THREAT_HIGH;
            snprintf(reason, rlen,
                     "netwatch: subnet sweep — %d hosts in %s in <%ds (last=%s)",
                     ent->max_sub, ent->max_sub_name, NW_WINDOW_S, e->filename);
        } else if (ent->nonweb >= NW_SCAN) {
            threat = THREAT_HIGH;
            snprintf(reason, rlen,
                     "netwatch: port scan — %d hosts on non-web ports in <%ds "
                     "(last=%s)", ent->nonweb, NW_WINDOW_S, e->filename);
        } else if (ent->conn_count >= NW_FLOOD &&
                   ent->distinct <= NW_FLOOD_HOSTS) {
            threat = THREAT_MEDIUM;
            snprintf(reason, rlen,
                     "netwatch: connect flood — %d conns to %d host(s) in <%ds "
                     "(last=%s)", ent->conn_count, ent->distinct,
                     NW_WINDOW_S, e->filename);
        }
        if (threat != THREAT_NONE) {
            ent->alerted = 1;
            const char *ex = nw_exempt_exe(e->pid);
            if (ex) {
                /* Logged, not alerted: the journal still says it happened. */
                sg_log(LOG_INFO, "netwatch: %s exempt (%s) — %s", ex,
                       SG_NETWATCH_EXEMPT_PATH, reason);
                threat = THREAT_NONE;
            }
        }
    }
    pthread_mutex_unlock(&nw_lock);
    return threat;
}

/* ── AI duty cycle on the reader thread ───────────────────── */
/*
 * synguard_ai_classify() is a blocking round trip to synapd with a 3s timeout,
 * and it runs ON THE DRAIN THREAD. Every sudo produces a setuid event that
 * escalate-setuid-to-root hands to the classifier, so under ordinary desktop
 * use the reader spent more wall time waiting on a model than reading the ring.
 *
 * Measured 2026-07-29: an ENFORCE daemon fell a full ring (~250s at 130
 * events/s) behind, and 100 rule-matching /etc/shadow opens were never
 * reported at all — while the same binary, same rules, with --no-ai reported
 * one in under a second. AUDIT mode looked healthy throughout because it does
 * not run the baseline check that feeds the classifier, which is what made
 * this read as a rule-matching bug for so long.
 *
 * That is the worst failure this daemon has: a detector whose throughput is
 * coupled to model latency goes blind exactly when something is generating
 * events, and generating events is free to any process that can touch a
 * watched path in a loop. It is also silent — `dropped` only counts a lapped
 * ring, not a reader that never got there.
 *
 * So the classifier gets a duty cycle rather than only a per-call timeout: it
 * may consume at most SG_AI_DUTY_PCT of the reader's wall time in any
 * SG_AI_DUTY_WINDOW_S window. Past that, classification is skipped using the
 * SAME safe fallback a timeout already produces (VERDICT_ALERT / THREAT_LOW),
 * so the event is still reported — only unrefined. Draining outranks
 * classifying, because an event never read cannot be classified at all.
 *
 * This bounds the coupling; it does not remove it. Moving classification to a
 * worker thread would, and is the deeper fix.
 */
/* Overridable so a build can put the ORIGINAL failure back and prove the lag
 * gauge below actually rises: at 100 the limiter never trips and the reader
 * blocks on the classifier exactly as it did before this existed. */
#ifndef SG_AI_DUTY_PCT
#define SG_AI_DUTY_PCT       20
#endif
#define SG_AI_DUTY_WINDOW_S  10

/* Reader lag past which detection is meaningfully degraded. A cycle is 100ms,
 * so seconds of lag already means events are being judged long after the fact;
 * once lag exceeds the ring's span they are lost outright. The span is a hint
 * for the message only — the ring is 32768 entries and the rate varies. */
/* Overridable so a build can drop the threshold under the lag a healthy reader
 * already shows, and prove the measure→threshold→warn path actually fires
 * rather than trusting an alarm nobody has ever seen go off. */
#ifndef SG_READER_LAG_WARN_MS
#define SG_READER_LAG_WARN_MS  5000
#endif
#define SG_READER_LAG_WARN_S   60
#define SG_RING_SPAN_HINT_S    250

static uint64_t mono_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* One budget per thread that classifies, each touched only by its own
 * thread: the reader's for the inline path, the worker's for everything else.
 *
 * The worker's is the one that matters on a desktop. The duty cap was written
 * for the reader, and when classification moved to the worker it stayed
 * behind on the inline path — which runs only if the worker thread cannot
 * start. So nothing limited the worker: on 2026-11-30 it asked a 12B model,
 * on the GPU that also draws the desktop, 708 questions in 26 minutes, back to
 * back, and the desktop hung until the AI was switched off. The same share of
 * the wall clock now bounds both. */
typedef struct {
    uint64_t start_ns;
    uint64_t spent_ns;
} sg_duty_t;

static sg_duty_t reader_duty;   /* reader thread only */
static sg_duty_t worker_duty;   /* classifier worker only */

/* Nonzero if the classifier may run now. Rolls the window when it expires so
 * a single early stall cannot disable classification forever. */
static int duty_allows(sg_duty_t *d, uint64_t now)
{
    if (!d->start_ns) {
        d->start_ns = now;
        return 1;
    }

    uint64_t elapsed = now - d->start_ns;
    if (elapsed >= (uint64_t)SG_AI_DUTY_WINDOW_S * 1000000000ull) {
        d->start_ns = now;
        d->spent_ns = 0;
        return 1;
    }

    /* Compare as spent*100 vs elapsed*PCT to stay in integers. */
    return (d->spent_ns * 100) <= (elapsed * SG_AI_DUTY_PCT);
}

static void duty_charge(sg_duty_t *d, uint64_t ns) { d->spent_ns += ns; }

/* ── The same question is asked once ──────────────────────────
 *
 * Every sudo is a setuid-to-root event, and every one asks the model the same
 * question: the prompt names the call, the comm, the uid and the path, and
 * only the pid and the timestamp differ. On 2026-11-30 that was up to 31
 * identical questions a minute, each a full model call.
 *
 * So the model's answer is kept for SG_AI_CACHE_TTL_S, keyed on the WHOLE
 * question it was shown with pid and time left out: anything else that
 * differs — a comm, a path, a uid, which call — is a different question and is
 * asked on its own, so no event can borrow an answer given about another.
 * Only the model's own parsed answer is kept, never a fallback (a timeout, a
 * parse error, a skip): the next asker gets a real try.
 *
 * Only one thread ever classifies — the worker, or the reader when the worker
 * could not start — so the table needs no lock. */
#ifndef SG_AI_CACHE_TTL_S
#define SG_AI_CACHE_TTL_S  600
#endif
#define SG_AI_CACHE_SLOTS  64

static struct {
    char           q[SG_AI_CTX_MAX];
    sg_ai_result_t a;
    uint64_t       at_ns;          /* 0 = empty */
} ai_cache[SG_AI_CACHE_SLOTS];

/* The question as the model is shown it, minus what every event has its own
 * of. Returns -1 if it cannot be built (the event is then not cached). */
static int ai_question(const sg_event_t *e, char *q, size_t qlen)
{
    sg_event_t k = *e;
    k.pid = 0;
    k.timestamp_ns = 0;
    return sg_ai_build_context(&k, q, qlen) < 0 ? -1 : 0;
}

static int ai_cache_get(const char *q, uint64_t now, sg_ai_result_t *out)
{
    for (int i = 0; i < SG_AI_CACHE_SLOTS; i++) {
        if (!ai_cache[i].at_ns ||
            now - ai_cache[i].at_ns >= (uint64_t)SG_AI_CACHE_TTL_S * 1000000000ull)
            continue;
        if (strcmp(ai_cache[i].q, q) == 0) {
            *out = ai_cache[i].a;
            return 1;
        }
    }
    return 0;
}

static void ai_cache_put(const char *q, const sg_ai_result_t *a, uint64_t now)
{
    int slot = 0;
    for (int i = 0; i < SG_AI_CACHE_SLOTS; i++) {
        if (ai_cache[i].at_ns && strcmp(ai_cache[i].q, q) == 0) { slot = i; break; }
        if (ai_cache[i].at_ns < ai_cache[slot].at_ns) slot = i;   /* empty = 0 = oldest */
    }
    snprintf(ai_cache[slot].q, sizeof(ai_cache[slot].q), "%s", q);
    ai_cache[slot].a     = *a;
    ai_cache[slot].at_ns = now;
}

/* ── A question that timed out is still running ───────────────
 *
 * synguard gives up after ai_timeout_ms and reconnects, but synapd finishes the
 * question it was already running — it drops only the ones still waiting
 * (synapd's worker_thread). Asking the next question at once queues it behind
 * that one, where it times out in turn. After a timeout nothing is asked for
 * SG_AI_PAUSE_S; events in the pause get the timeout's own fallback (ALERT). */
#ifndef SG_AI_PAUSE_S
#define SG_AI_PAUSE_S  15
#endif

static uint64_t ai_quiet_until_ns;   /* the classifying thread only */

static void ai_fallback(sg_ai_result_t *out, const char *why)
{
    memset(out, 0, sizeof(*out));
    out->verdict      = VERDICT_ALERT;
    out->threat_level = THREAT_LOW;
    snprintf(out->reason, sizeof(out->reason), "%s", why);
}

/* Classify `e` on the calling thread, within that thread's budget. Returns
 * nonzero when `out` is to be applied — the model's answer, fresh or kept, or
 * a fallback ALERT that says why the model was not asked — and zero when the
 * rule verdict should stand (no synapd, or a question that cannot be built). */
static int ai_classify_budgeted(synguard_state_t *s, const sg_event_t *e,
                                sg_ai_result_t *out, sg_duty_t *duty,
                                const char *over_budget)
{
    char ctx[SG_AI_CTX_MAX], q[SG_AI_CTX_MAX];
    if (sg_ai_build_context(e, ctx, sizeof(ctx)) < 0)
        return 0;
    int keyed = ai_question(e, q, sizeof(q)) == 0;

    uint64_t now = mono_ns();
    if (keyed && ai_cache_get(q, now, out)) {
        s->stats.ai_cached++;
        return 1;
    }
    if (now < ai_quiet_until_ns) {
        s->stats.ai_skipped++;
        ai_fallback(out, "AI skipped (synapd is still on a question that timed "
                         "out) — defaulting to alert");
        return 1;
    }
    if (!duty_allows(duty, now)) {
        s->stats.ai_skipped++;
        ai_fallback(out, over_budget);
        return 1;
    }

    int rc = synguard_ai_classify(s, e, ctx, out);
    uint64_t done = mono_ns();
    duty_charge(duty, done - now);
    if (rc != 0)
        return 0;
    if (out->outcome == SG_AI_ANSWERED && keyed)
        ai_cache_put(q, out, done);
    else if (out->outcome == SG_AI_NO_REPLY)
        ai_quiet_until_ns = done + (uint64_t)SG_AI_PAUSE_S * 1000000000ull;
    return 1;
}

/* ── Classifier worker ────────────────────────────────────── */
/*
 * The blocking synapd round trip now happens HERE, on its own thread, instead
 * of inside the ring-drain loop. The duty cycle above bounded that coupling;
 * this removes it.
 *
 * THE WORKER DOES EXACTLY ONE THING: it classifies, within its budget
 * (ai_classify_budgeted). It touches no baseline, no actions, no audit log,
 * and no stats but the atomic AI counters. Classified jobs go
 * back to the reader on a completion queue and the reader dispatches them, so
 * every piece of mutable daemon state keeps a single writer and this change
 * introduces no locking around any of it. Handing a security daemon a second
 * thread that can SIGKILL a process tree, on the argument that the counters
 * are "probably fine" racy, is not a trade worth making.
 *
 * Cost of the split: an AI-refined verdict lands on the next reader cycle
 * (≤100ms) after the model answers, rather than blocking the ring for up to
 * 3s to get it. Under --ai-enforce that means a model-recommended kill is
 * issued up to a poll interval later, and the stale-pid guard may then refuse
 * it because the target already exited — which is honest: it is what was
 * already happening whenever the classifier took longer than the process
 * lived, only now the rest of the ring is still being read while it happens.
 */
#define SG_AI_QUEUE_MAX 256

typedef struct {
    sg_event_t     e;
    sg_verdict_t   verdict;             /* rule verdict, pre-AI */
    char           rule[RULE_MAX_NAME]; /* the NAME, never the pointer: a rules
                                           reload frees the rule out from under
                                           an in-flight job */
    int            anomalous;
    sg_ai_result_t ai;                  /* filled in by the worker */
    int            ai_ok;
} sg_ai_job_t;

static struct {
    pthread_mutex_t lock;
    pthread_cond_t  work;      /* jobs available, or shutting down */
    pthread_cond_t  room;      /* space freed in `done` */
    sg_ai_job_t     jobs[SG_AI_QUEUE_MAX];
    int             jh, jn;
    sg_ai_job_t     done[SG_AI_QUEUE_MAX];
    int             dh, dn;
    pthread_t       thread;
    int             started;
    volatile int    stop;
} aiq;

/* Reader → worker. Returns -1 when full; the caller then handles the event
 * itself rather than dropping it. */
static int ai_job_push(const sg_ai_job_t *j)
{
    pthread_mutex_lock(&aiq.lock);
    if (aiq.jn >= SG_AI_QUEUE_MAX) {
        pthread_mutex_unlock(&aiq.lock);
        return -1;
    }
    aiq.jobs[(aiq.jh + aiq.jn) % SG_AI_QUEUE_MAX] = *j;
    aiq.jn++;
    pthread_cond_signal(&aiq.work);
    pthread_mutex_unlock(&aiq.lock);
    return 0;
}

/* Worker → reader. Returns -1 when empty. */
static int ai_done_pop(sg_ai_job_t *out)
{
    pthread_mutex_lock(&aiq.lock);
    if (aiq.dn == 0) {
        pthread_mutex_unlock(&aiq.lock);
        return -1;
    }
    *out = aiq.done[aiq.dh];
    aiq.dh = (aiq.dh + 1) % SG_AI_QUEUE_MAX;
    aiq.dn--;
    pthread_cond_signal(&aiq.room);
    pthread_mutex_unlock(&aiq.lock);
    return 0;
}

static void *ai_worker_fn(void *arg)
{
    synguard_state_t *s = arg;

    for (;;) {
        sg_ai_job_t j;

        pthread_mutex_lock(&aiq.lock);
        while (aiq.jn == 0 && !aiq.stop)
            pthread_cond_wait(&aiq.work, &aiq.lock);
        if (aiq.stop && aiq.jn == 0) {
            pthread_mutex_unlock(&aiq.lock);
            break;
        }
        j = aiq.jobs[aiq.jh];
        aiq.jh = (aiq.jh + 1) % SG_AI_QUEUE_MAX;
        aiq.jn--;
        pthread_mutex_unlock(&aiq.lock);

        /* A context that cannot be built is not sent: the job comes back
         * unclassified and the rule verdict stands (ESCALATE → ALERT). */
        j.ai.threat_level = THREAT_NONE;
        j.ai.verdict      = j.verdict;
        j.ai.confidence   = 0.0f;
        j.ai_ok = ai_classify_budgeted(s, &j.e, &j.ai, &worker_duty,
                      "AI skipped (classifier at its time budget) — "
                      "defaulting to alert");

        /* Wait for room rather than dropping: the reader has NOT acted on this
         * event, so losing it here would lose the event outright — the exact
         * failure this whole thread exists to end. The reader drains `done`
         * every cycle, so this waits ~one poll interval at worst. */
        pthread_mutex_lock(&aiq.lock);
        while (aiq.dn >= SG_AI_QUEUE_MAX && !aiq.stop)
            pthread_cond_wait(&aiq.room, &aiq.lock);
        if (aiq.dn < SG_AI_QUEUE_MAX) {
            aiq.done[(aiq.dh + aiq.dn) % SG_AI_QUEUE_MAX] = j;
            aiq.dn++;
        }
        pthread_mutex_unlock(&aiq.lock);
    }
    return NULL;
}

void synguard_ai_worker_start(synguard_state_t *s)
{
    pthread_mutex_init(&aiq.lock, NULL);
    pthread_cond_init(&aiq.work, NULL);
    pthread_cond_init(&aiq.room, NULL);
    aiq.jh = aiq.jn = aiq.dh = aiq.dn = 0;
    aiq.stop = 0;

    if (pthread_create(&aiq.thread, NULL, ai_worker_fn, s) != 0) {
        /* Not fatal, but say so plainly: without the worker, classification
         * falls back to running INLINE on the drain thread, which is the
         * configuration that went blind. The duty cycle still caps it there. */
        sg_log(LOG_WARNING,
               "ai_worker: pthread_create failed (%s) — classifying inline on "
               "the reader thread, capped at %d%% duty",
               strerror(errno), SG_AI_DUTY_PCT);
        aiq.started = 0;
        return;
    }
    aiq.started = 1;
    sg_log(LOG_INFO, "ai_worker: started — classification is off the drain path");
}

void synguard_ai_worker_stop(void)
{
    if (!aiq.started) return;
    pthread_mutex_lock(&aiq.lock);
    aiq.stop = 1;
    pthread_cond_broadcast(&aiq.work);
    pthread_cond_broadcast(&aiq.room);
    pthread_mutex_unlock(&aiq.lock);
    pthread_join(aiq.thread, NULL);
    aiq.started = 0;
    sg_log(LOG_INFO, "ai_worker: stopped");
}

/* ── Applying an AI answer, and dispatching ───────────────── */
/*
 * The one definition of what a model's answer may do. Pure, so
 * tests/ai_inject_test.c can walk every rule × answer × mode.
 *
 * ⛔ ALERT IS THE FLOOR. An ESCALATE rule with no model is an ALERT
 * (dispatch_verdict), so no answer may take it lower. This used to return
 * the model's verdict whatever it was, and ALLOW dispatches to nothing at
 * all — so the model could silence the very rules written to catch an exec
 * out of /tmp or a setuid to root. And the model reads the event's comm and
 * path, which the process being judged chooses: a file whose name carried a
 * finished "VERDICT: allow" answer got that answer back 2 runs of 2, and a
 * setuid(0) by a process named "kworkerx" came back "log", normal for a
 * kernel thread (measured 2026-09-21). Quieting is the one thing an
 * attacker wants from the classifier, so it is the one thing it cannot do.
 * Louder is allowed: under --ai-enforce the model may still raise to DENY.
 *
 * The classifier is advisory unless ai_enforce is set: a model hallucination
 * must never be able to SIGKILL a process tree. Only rules written by a human
 * may carry a DENY by default.
 */
sg_verdict_t sg_ai_bound_verdict(sg_verdict_t rule, sg_verdict_t ai,
                                 int ai_enforce)
{
    if (rule != VERDICT_ESCALATE)
        return rule;
    if (ai_enforce && (ai == VERDICT_DENY || ai == VERDICT_QUARANTINE))
        return ai;
    return VERDICT_ALERT;
}

/* Should this piece of unenforced advice be a journal warning, or is it the one
 * already given? One line a minute per process name, verdict and concern.
 *
 * The alert the same event raises is aggregated (action_engine.c), and its
 * "ALERT ×N" line carries the count. This line went out once per event beside
 * it: two ISO builds, which call sudo hundreds of times, wrote 1,391 copies of
 * one sentence on the 2026-12-21 boot. A full table forgets its oldest entry,
 * so it errs towards repeating itself, never towards silence. Reader thread
 * only, like everything that acts on a verdict. */
#define SG_ADVICE_SLOTS   16
#define SG_ADVICE_WINDOW  60      /* seconds, as ALERT_AGG_WINDOW */

int sg_ai_advice_is_new(const char *comm, sg_verdict_t verdict,
                        sg_concern_t concern, time_t now)
{
    static struct {
        char         comm[16];
        sg_verdict_t verdict;
        sg_concern_t concern;
        time_t       said;        /* 0 = empty */
    } tab[SG_ADVICE_SLOTS];
    int slot = 0;

    for (int i = 0; i < SG_ADVICE_SLOTS; i++) {
        if (tab[i].said && now - tab[i].said < SG_ADVICE_WINDOW &&
            tab[i].verdict == verdict && tab[i].concern == concern &&
            strncmp(tab[i].comm, comm, sizeof(tab[i].comm) - 1) == 0)
            return 0;
        if (tab[i].said < tab[slot].said)
            slot = i;
    }
    snprintf(tab[slot].comm, sizeof(tab[slot].comm), "%s", comm);
    tab[slot].verdict = verdict;
    tab[slot].concern = concern;
    tab[slot].said    = now;
    return 1;
}

/* Split out so the inline path and the worker-completion path cannot drift:
 * one place decides what an AI verdict is allowed to do, one place acts. */
static sg_verdict_t apply_ai_verdict(synguard_state_t *s, const sg_event_t *e,
                                     sg_verdict_t verdict,
                                     const sg_ai_result_t *ai)
{
    sg_verdict_t v = sg_ai_bound_verdict(verdict, ai->verdict,
                                         s->config.ai_enforce);

    if (verdict == VERDICT_ESCALATE && ai->verdict >= VERDICT_DENY && v != ai->verdict)
        sg_log(sg_ai_advice_is_new(e->comm, ai->verdict, ai->concern, time(NULL))
                   ? LOG_WARNING : LOG_DEBUG,
               "AI recommended %s for pid=%u (%s) — clamped to alert "
               "(--ai-enforce not set), concern=%s",
               verdict_name(ai->verdict), e->pid, e->comm,
               sg_concern_word(ai->concern));
    return v;
}

static void dispatch_verdict(synguard_state_t *s, const sg_event_t *e,
                             sg_verdict_t verdict, const char *rule_name,
                             const sg_ai_result_t *ai);

/* Reader thread: dispatch everything the classifier has finished. Returns how
 * many. Drained to empty so a completion cannot sit for more than one cycle. */
int synguard_ai_drain(synguard_state_t *s)
{
    sg_ai_job_t fin;
    int n = 0;
    while (ai_done_pop(&fin) == 0) {
        sg_verdict_t v = fin.verdict;
        if (fin.ai_ok) {
            sg_log(LOG_DEBUG,
                   "AI: threat=%d verdict=%s confidence=%.2f concern=%s",
                   (int)fin.ai.threat_level,
                   verdict_name(fin.ai.verdict),
                   fin.ai.confidence, sg_concern_word(fin.ai.concern));
            v = apply_ai_verdict(s, &fin.e, v, &fin.ai);
        } else {
            sg_log(LOG_DEBUG,
                   "AI classification failed — keeping rule verdict");
        }
        dispatch_verdict(s, &fin.e, v, fin.rule, &fin.ai);
        n++;
    }
    return n;
}

/* ── One event, two witnesses ─────────────────────────────────
 *
 * An absolute open of a watched path is seen by the kmod's probe (the string
 * the caller typed) and by the BPF-LSM hook (the file the kernel resolved), and
 * the two arrive on different channels in either order. The second copy within
 * a moment is dropped. Only ACROSS sources: the same source reporting the same
 * open twice is two opens.
 *
 * Keyed on pid, event and a hash of the path; a small table with a short
 * probe, because a missed match costs one duplicate alert — which the repeat
 * aggregation in action_engine collapses anyway — and a wrong match costs one
 * event, so the key is narrow. */
#define SG_DEDUP_SLOTS     512
#define SG_DEDUP_PROBE     4
#define SG_DEDUP_WINDOW_NS 2000000000ULL

static struct {
    uint64_t t;
    uint32_t pid, h;
    uint8_t  evt, src, used;
} dedup_tab[SG_DEDUP_SLOTS];

static uint32_t path_hash(const char *s, size_t max)
{
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < max && s[i]; i++)
        h = (h ^ (uint8_t)s[i]) * 16777619u;
    return h;
}

int sg_dedup_check(const sg_event_t *e, uint64_t now_ns)
{
    if ((e->evt_type != EVT_OPEN && e->evt_type != EVT_EXEC) || !e->filename[0])
        return 0;
    uint32_t h = path_hash(e->filename, sizeof(e->filename));
    uint32_t home = (h ^ (e->pid * 2654435761u)) % SG_DEDUP_SLOTS;
    int free_slot = -1;

    for (int k = 0; k < SG_DEDUP_PROBE; k++) {
        uint32_t i = (home + (uint32_t)k) % SG_DEDUP_SLOTS;
        int live = dedup_tab[i].used && now_ns - dedup_tab[i].t < SG_DEDUP_WINDOW_NS;
        if (live && dedup_tab[i].pid == e->pid && dedup_tab[i].h == h &&
            dedup_tab[i].evt == e->evt_type) {
            if (dedup_tab[i].src != e->source) {
                dedup_tab[i].used = 0;      /* matched once; a third is new */
                return 1;
            }
            dedup_tab[i].t = now_ns;
            return 0;
        }
        if (!live && free_slot < 0)
            free_slot = (int)i;
    }
    uint32_t i = free_slot >= 0 ? (uint32_t)free_slot : home;
    dedup_tab[i].t    = now_ns;
    dedup_tab[i].pid  = e->pid;
    dedup_tab[i].h    = h;
    dedup_tab[i].evt  = e->evt_type;
    dedup_tab[i].src  = e->source;
    dedup_tab[i].used = 1;
    return 0;
}

#ifdef SYNGUARD_HAVE_BPF_LSM
void sg_bpf_report_to_event(void *ctx, const struct sg_bpf_report *r)
{
    synguard_state_t *s = ctx;
    sg_event_t e;
    memset(&e, 0, sizeof(e));

    e.timestamp_ns = mono_ns();
    e.pid      = r->pid;
    e.uid      = r->uid;
    e.evt_type = (r->evt & 0x01) ? EVT_EXEC : EVT_OPEN;
    e.syscall_nr = e.evt_type == EVT_EXEC ? 59 : 257;
    /* The open's own flags, as the kmod ships an openat's: `access write`
     * rules read them. has_ret stays 0 — the hook runs before the open
     * completes, so the outcome is not known here. */
    e.arg0     = e.evt_type == EVT_OPEN ? r->flags : 0;
    e.has_arg0 = 1;
    memcpy(e.comm, r->comm, sizeof(e.comm));
    e.comm[sizeof(e.comm) - 1] = '\0';
    snprintf(e.filename, sizeof(e.filename), "%.*s",
             (int)sizeof(r->path), r->path);
    e.source = SG_SRC_LSM;

    s->stats.lsm_reports++;
    synguard_process_event(s, &e);
}
#endif

/* ── Full decision pipeline ───────────────────────────────── */
void synguard_process_event(synguard_state_t *s, const sg_event_t *e)
{
    s->stats.events_processed++;

    /* Skip our own events to prevent infinite loops */
    if (strcmp(e->comm, "synguard") == 0 ||
        strcmp(e->comm, "synapd")   == 0)
        return;

    if (sg_dedup_check(e, mono_ns())) {
        s->stats.dedup_skips++;
        return;
    }

    /* ── Step 0: Worm/C2 egress fan-out check (connect only) ── */
    /* syscall_nr 42 == connect; the kmod put the dest IP:port in filename. */
    if (e->evt_type == EVT_SOCKET && e->syscall_nr == 42 && e->filename[0]) {
        char nwreason[200];
        sg_threat_t nwthreat = netwatch_connect(e, nwreason, sizeof(nwreason));

        if (nwthreat != THREAT_NONE) {
            sg_alert_t nwalert = {
                .timestamp = time(NULL),
                .event     = *e,
                .verdict   = VERDICT_ALERT,
                .threat    = nwthreat,
            };
            strncpy(nwalert.reason, nwreason, sizeof(nwalert.reason) - 1);
            snprintf(nwalert.action_taken, sizeof(nwalert.action_taken), "alert");
            s->stats.alerts++;
            action_alert(s, &nwalert);
            if (s->config.audit_enabled)
                audit_write(s, &nwalert);
        }
    }

    /* ── Step 1: Baseline anomaly check ────────────────────── */
    int anomalous = 0;
    if (s->config.mode == MODE_LEARNING || s->config.mode == MODE_ENFORCE)
        anomalous = baseline_is_anomalous(s, e);

    /* ── Step 2: Rule engine ────────────────────────────────── */
    const sg_rule_t *matched_rule = NULL;
    sg_verdict_t verdict = rules_evaluate(s, e, &matched_rule);
    if (matched_rule) s->stats.rules_matched++;

    sg_log(LOG_DEBUG, "event: %s pid=%u evt=%02x → rule=%s verdict=%s anomalous=%d",
           e->comm, e->pid, e->evt_type,
           matched_rule ? matched_rule->name : "(default)",
           verdict_name(verdict),
           anomalous);

    /* ── Step 3: AI classification, OFF this thread ─────────── */
    sg_ai_result_t ai_result = {
        .threat_level = THREAT_NONE,
        .verdict      = verdict,
        .confidence   = 0.0f,
    };
    const char *rname = matched_rule ? matched_rule->name : "default";

    /* Baseline update happens here, on the reader, in ring order — for the
     * deferred path it can no longer wait until "after classification", and
     * this is the better place anyway: the classifier never modifies the
     * event, so the recorded baseline is identical either way, and doing it
     * in ring order keeps it deterministic instead of dependent on model
     * latency. */
    baseline_update(s, e);

    int wants_ai = (verdict == VERDICT_ESCALATE ||
                    (anomalous && s->config.ai_enabled &&
                     verdict >= VERDICT_LOG));

    if (wants_ai && aiq.started) {
        sg_ai_job_t j;
        memset(&j, 0, sizeof(j));
        j.e         = *e;
        j.verdict   = verdict;
        j.anomalous = anomalous;
        snprintf(j.rule, sizeof(j.rule), "%s", rname);

        if (ai_job_push(&j) == 0)
            return;   /* the worker owns this event; get back to the ring */

        /* Queue full: the classifier cannot keep up with the ring. Take the
         * same safe fallback a timeout produces rather than blocking here —
         * blocking here is the whole bug. */
        s->stats.ai_skipped++;
        ai_result.verdict      = VERDICT_ALERT;
        ai_result.threat_level = THREAT_LOW;
        strncpy(ai_result.reason,
                "AI queue full (classifier behind the ring) — defaulting to alert",
                sizeof(ai_result.reason) - 1);
        verdict = apply_ai_verdict(s, e, verdict, &ai_result);

    } else if (wants_ai) {
        /* No worker thread. Classify inline, but keep the duty cap so this
         * degrades to "late verdicts" instead of back to "blind". */
        if (ai_classify_budgeted(s, e, &ai_result, &reader_duty,
                "AI skipped (reader falling behind) — defaulting to alert"))
            verdict = apply_ai_verdict(s, e, verdict, &ai_result);
        else
            sg_log(LOG_DEBUG,
                   "AI classification failed — keeping rule verdict");
    }

    dispatch_verdict(s, e, verdict, rname, &ai_result);
}

/* What a person reads with an alert — the journal, the bar, chibi — and what
 * only the audit log gets. ai->reason is synguard's own words
 * (sg_ai_result_t); the model's sentence goes to ai_note and nowhere else. */
void sg_alert_fill_reason(sg_alert_t *alert, const char *rule_name,
                          const sg_ai_result_t *ai)
{
    snprintf(alert->reason, sizeof(alert->reason), "%s%s%s",
             rule_name ? rule_name : "default",
             ai->reason[0] ? " / AI: " : "",
             ai->reason);
    snprintf(alert->ai_note, sizeof(alert->ai_note), "%s", ai->note);
}

/* Dispatch a decided verdict. Reader thread only — this is where stats,
 * actions and the audit log are mutated, and keeping it single-writer is why
 * the worker hands results back instead of acting on them itself. */
static void dispatch_verdict(synguard_state_t *s, const sg_event_t *e,
                             sg_verdict_t verdict, const char *rule_name,
                             const sg_ai_result_t *ai)
{
    sg_ai_result_t ai_result = *ai;

    /* ── Step 4: Action dispatch ─────────────────────────────── */
    sg_alert_t alert = {
        .timestamp   = time(NULL),
        .event       = *e,
        .verdict     = verdict,
        .threat      = ai_result.threat_level,
    };
    sg_alert_fill_reason(&alert, rule_name, &ai_result);

    switch (verdict) {
    case VERDICT_ALLOW:
        /* Nothing to do */
        return;

    case VERDICT_LOG:
        sg_log(LOG_DEBUG, "LOG: %s pid=%u %s",
               e->comm, e->pid, e->filename[0] ? e->filename : "");
        if (s->config.audit_enabled)
            audit_write(s, &alert);
        return;

    case VERDICT_ALERT:
        s->stats.alerts++;
        snprintf(alert.action_taken, sizeof(alert.action_taken), "alert");
        action_alert(s, &alert);
        if (s->config.audit_enabled)
            audit_write(s, &alert);
        return;

    case VERDICT_ESCALATE:
        /* Still ESCALATE after AI? Treat as ALERT */
        s->stats.alerts++;
        snprintf(alert.action_taken, sizeof(alert.action_taken), "alert (escalated)");
        action_alert(s, &alert);
        if (s->config.audit_enabled)
            audit_write(s, &alert);
        return;

    case VERDICT_DENY: {
        s->stats.denials++;

        const char *pointless =
            sg_deny_suppression_reason(s, e, rule_name ? rule_name : "default");

        if (pointless) {
            snprintf(alert.action_taken, sizeof(alert.action_taken),
                     "alert (no kill: %s)", pointless);

            if (SG_EVENT_FAILED(e)) {
                s->stats.failed_syscall_skips++;
                sg_log(LOG_WARNING,
                       "DENY not enforced: %s pid=%u %s — the syscall itself "
                       "returned %d, so nothing was accessed; reason=%s",
                       e->comm, e->pid,
                       e->filename[0] ? e->filename : "",
                       e->ret, alert.reason);
            } else {
                s->stats.kernel_enforced_skips++;
                sg_log(LOG_WARNING,
                       "DENY not enforced: %s pid=%u %s — the BPF-LSM gate "
                       "already refused it in-kernel; reason=%s",
                       e->comm, e->pid,
                       e->filename[0] ? e->filename : "",
                       alert.reason);
            }
        } else {
            snprintf(alert.action_taken, sizeof(alert.action_taken),
                     s->config.mode == MODE_ENFORCE ? "SIGKILL" : "alert(audit-mode)");

            if (s->config.mode == MODE_ENFORCE || s->config.mode == MODE_LOCKDOWN) {
                action_deny(s, e, alert.reason);
            } else {
                /* In AUDIT/LEARNING mode, log but don't actually kill */
                sg_log(LOG_WARNING, "WOULD-DENY: %s pid=%u reason=%s",
                       e->comm, e->pid, alert.reason);
            }
        }
        action_alert(s, &alert);
        if (s->config.audit_enabled)
            audit_write(s, &alert);
        return;
    }

    case VERDICT_QUARANTINE:
        s->stats.quarantines++;
        snprintf(alert.action_taken, sizeof(alert.action_taken),
                 (s->config.mode == MODE_ENFORCE ||
                  s->config.mode == MODE_LOCKDOWN)
                     ? "quarantine" : "alert(audit-mode)");

        /* Mode-gated exactly like DENY above. This branch used to freeze
         * unconditionally, so a QUARANTINE rule would SIGSTOP a subtree even
         * in AUDIT and LEARNING mode — whose entire contract is that they
         * observe and do not act. Freezing is less final than killing, but a
         * hung process tree is still an action, and an operator running AUDIT
         * to sample a policy safely would have gotten one. */
        if (SG_EVENT_FAILED(e)) {
            /* Same reasoning as DENY: the access did not happen, so there is
             * nothing to contain. Only the failed-syscall half applies here —
             * QUARANTINE is never lowered to the kernel (an LSM hook cannot
             * freeze a subtree), so the gate can never have handled it. */
            s->stats.failed_syscall_skips++;
            snprintf(alert.action_taken, sizeof(alert.action_taken),
                     "alert (no freeze: syscall failed)");
            sg_log(LOG_WARNING,
                   "QUARANTINE not enforced: %s pid=%u %s — the syscall itself "
                   "returned %d, so nothing was accessed; reason=%s",
                   e->comm, e->pid, e->filename[0] ? e->filename : "",
                   e->ret, alert.reason);
        } else if (s->config.mode == MODE_ENFORCE || s->config.mode == MODE_LOCKDOWN) {
            action_quarantine(s, e);
        } else {
            sg_log(LOG_WARNING, "WOULD-QUARANTINE: %s pid=%u reason=%s",
                   e->comm, e->pid, alert.reason);
        }
        action_alert(s, &alert);
        if (s->config.audit_enabled)
            audit_write(s, &alert);
        return;
    }
}

/* ── kmod reader thread ───────────────────────────────────── */
static void *reader_thread_fn(void *arg)
{
    synguard_state_t *s = (synguard_state_t *)arg;

    /*
     * 32K a read, drained in a loop below. One 4K read per 100ms poll capped
     * this thread at ~620 events/sec, which is fine at the idle rate of ~46/s
     * and useless under a burst: 20,000 events in 51ms cost 15,930 of them,
     * measured. The buffer is the cheap half of the fix and the loop is the
     * important half.
     */
    char buf[32768];

    /*
     * Our position in the kmod's event ring, carried across reopens.
     * (off_t)-1 means "no position yet" — the device seeds a fresh reader at
     * the oldest buffered event, which is what we want on the first pass and
     * after a module reload.
     */
    off_t cursor = (off_t)-1;

    /*
     * Only used on the syscall_log fallback path. That read is a
     * non-destructive peek on a current kmod, so without a filter we would
     * reprocess the newest events on every poll — duplicate alerts, and
     * netwatch would manufacture a worm out of replayed connect()s. Timestamps
     * are monotonic (ktime_get_raw_ns), so "newer than the last one seen" is
     * the whole test. On an older kmod the drain never returns an old event
     * and this costs a comparison.
     */
    uint64_t last_ts = 0;
    int warned_fallback = 0;

    time_t   last_lag_warn = 0;

    sg_log(LOG_INFO, "kmod_reader: started, polling every %dms",
           s->config.poll_interval_ms);

    while (s->running) {
        int using_dev = 1;
        /* Newest event timestamp looked at THIS cycle, for the lag gauge
         * below. Separate from last_ts, which only gates the syscall_log
         * fallback. */
        uint64_t newest_ts = 0;
        int fd = open(KMOD_EVENT_DEV, O_RDONLY);

        if (fd < 0) {
            using_dev = 0;
            fd = open(KMOD_SYSCALL_LOG, O_RDONLY);
            if (fd >= 0 && !warned_fallback) {
                /* Worth saying once: on this path a second reader can still
                 * steal our events, which is the bug the device fixes. */
                sg_log(LOG_WARNING, "kmod_reader: %s absent — falling back to "
                       "%s (older kmod; shared, consumable ring)",
                       KMOD_EVENT_DEV, KMOD_SYSCALL_LOG);
                warned_fallback = 1;
            }
        }

        if (fd < 0) {
            /* kmod not loaded — degrade gracefully */
            if (!s->kmod_present) {
                sg_log(LOG_DEBUG, "kmod_reader: no kmod event source available");
            }
            /* A reload gives us a new ring; do not carry a stale position. */
            cursor = (off_t)-1;
            usleep(s->config.poll_interval_ms * 1000);
            continue;
        }

        s->kmod_present = 1;

        /* Resume where we stopped. Without this the device would restart us at
         * the ring tail on every poll and we would reprocess the backlog. */
        if (using_dev && cursor != (off_t)-1)
            lseek(fd, cursor, SEEK_SET);

        /*
         * Drain everything queued, not one buffer of it. A burst puts events
         * in the ring far faster than any poll interval, so a single read per
         * cycle guarantees the reader is lapped and the kmod reports the loss.
         *
         * Bounded so one cycle cannot run forever if events arrive as fast as
         * we consume them: at 32K a read that is ~470 events per batch, so the
         * cap is well over a full ring and the canary still ticks on schedule.
         */
        ssize_t n;
        int batches = 0;
        while ((n = read(fd, buf, sizeof(buf) - 1)) > 0) {
            buf[n] = '\0';

            /* Parse each line */
            char *line = strtok(buf, "\n");
            while (line) {
                /*
                 * "!dropped N" — the kmod telling us, in band, that the ring
                 * lapped and we missed N events. Treat it as a security event,
                 * not a statistic: flooding the ring is a way to hide inside
                 * the gap, and it is available to anything that can touch a
                 * sensitive path in a loop. A detector that goes blind quietly
                 * is worse than one that says so.
                 */
                if (line[0] == '!') {
                    unsigned long long lost = 0;
                    if (sscanf(line, "!dropped %llu", &lost) == 1 && lost) {
                        s->stats.events_dropped += lost;
                        sg_alert_t drop_alert = {
                            .timestamp = time(NULL),
                            .verdict   = VERDICT_ALERT,
                            .threat    = THREAT_HIGH,
                        };
                        snprintf(drop_alert.event.comm,
                                 sizeof(drop_alert.event.comm), "kernel");
                        snprintf(drop_alert.reason, sizeof(drop_alert.reason),
                                 "event-loss: %llu events missed — ring lapped; "
                                 "monitoring was blind for that window", lost);
                        snprintf(drop_alert.action_taken,
                                 sizeof(drop_alert.action_taken), "alert");
                        s->stats.alerts++;
                        action_alert(s, &drop_alert);
                        if (s->config.audit_enabled)
                            audit_write(s, &drop_alert);
                    }
                    line = strtok(NULL, "\n");
                    continue;
                }
                if (*line) {
                    sg_event_t evt;
                    if (kmod_parse_event(line, &evt) == 0 &&
                        (using_dev || evt.timestamp_ns > last_ts)) {
                        if (!using_dev)
                            last_ts = evt.timestamp_ns;
                        /* Our own canary open coming back = probes are live.
                         * Check before process_event, which skips synguard's
                         * own events. */
                        if (is_canary_event(&evt)) {
                            canary_pending = 0;
                            canary_misses  = 0;
                        }
                        if (evt.timestamp_ns > newest_ts)
                            newest_ts = evt.timestamp_ns;
                        synguard_process_event(s, &evt);
                    }
                }
                line = strtok(NULL, "\n");
            }

            if (++batches >= SG_MAX_BATCHES_PER_CYCLE)
                break;

            /* The syscall_log fallback is a repeating peek, not a queue: it
             * returns the same newest events every time, so draining it in a
             * loop would spin. One read per cycle is all that path supports. */
            if (!using_dev)
                break;
        }

        if (using_dev) {
            off_t now = lseek(fd, 0, SEEK_CUR);
            if (now != (off_t)-1)
                cursor = now;
        }
        close(fd);

#ifdef SYNGUARD_HAVE_BPF_LSM
        /* What the LSM hooks resolved since last time: on this thread, like
         * the kmod feed, so stats, actions and the audit log stay
         * single-writer. */
        sg_bpf_poll_reports();
#endif

        /*
         * How STALE is the stream, not merely whether the ring lapped.
         *
         * events_dropped counts a lapped ring only. A reader that simply never
         * arrived is invisible to it, and that is precisely how a blocking AI
         * call on this thread hid a total detection outage — 0 of 100
         * rule-matching opens reported — behind a clean-looking dropped=0 for
         * as long as it did. Lag is the gauge that would have shown it at a
         * glance, so it is now reported every cycle and warned about.
         *
         * Event timestamps are ktime_get_raw_ns(), so CLOCK_MONOTONIC_RAW is
         * the same clock: the subtraction is exactly the age of the newest
         * event we have looked at, with no clock-domain guessing.
         *
         * ⚠ Only events read THIS cycle count. A cycle that drained the ring
         * and found nothing is caught up, and its lag is 0. Carrying the last
         * timestamp over made silence read as lag: while game mode's
         * game_quiet_kmod had capture off, this warned every minute that the
         * reader was hours BEHIND (5232 times in one week on the desktop).
         * Probes that stop reporting are the canary's to catch, not this.
         */
        if (!newest_ts) {
            s->stats.reader_lag_ms = 0;
        } else {
            struct timespec rt;
            clock_gettime(CLOCK_MONOTONIC_RAW, &rt);
            uint64_t now_ns = (uint64_t)rt.tv_sec * 1000000000ull +
                              (uint64_t)rt.tv_nsec;
            uint64_t lag_ms = (now_ns > newest_ts)
                                  ? (now_ns - newest_ts) / 1000000ull : 0;

            s->stats.reader_lag_ms = lag_ms;
            if (lag_ms > s->stats.reader_lag_max_ms)
                s->stats.reader_lag_max_ms = lag_ms;

            /* Rate limited: a reader that is behind would otherwise flood the
             * journal with the news every poll interval. */
            time_t nowt = time(NULL);
            if (lag_ms >= SG_READER_LAG_WARN_MS &&
                nowt - last_lag_warn >= SG_READER_LAG_WARN_S) {
                last_lag_warn = nowt;
                sg_log(LOG_WARNING,
                       "kmod_reader: %llums BEHIND the ring — events are being "
                       "evaluated late and will be LOST once the lag exceeds "
                       "the ring (~%ds here). Detection is degraded now, not "
                       "when dropped starts counting.",
                       (unsigned long long)lag_ms,
                       SG_RING_SPAN_HINT_S);
            }
        }

        /*
         * Dispatch everything the classifier finished while we were reading.
         * This is why the worker hands results back instead of acting on them:
         * stats, actions and the audit log stay single-writer on this thread.
         * Drained to empty so a completion cannot sit for more than one cycle.
         */
        synguard_ai_drain(s);

        /* Runs whether or not anything arrived, so blinding is caught even on
         * a silent system. */
        canary_tick(s);
        usleep(s->config.poll_interval_ms * 1000);
    }

    sg_log(LOG_INFO, "kmod_reader: stopped");
    return NULL;
}

int kmod_reader_start(synguard_state_t *s)
{
    /* Check if kmod is present — either event source counts. */
    struct stat st;
    s->kmod_present = (stat(KMOD_EVENT_DEV, &st) == 0) ||
                      (stat(KMOD_SYSCALL_LOG, &st) == 0);

    if (!s->kmod_present)
        sg_log(LOG_WARNING, "synguard: synapse_kmod not loaded — "
                            "operating in userspace-only mode");

    /* Start the classifier before the reader, so the very first cycle already
     * has somewhere to hand work and never classifies inline. */
    synguard_ai_worker_start(s);

    if (pthread_create(&s->reader_thread, NULL, reader_thread_fn, s) != 0) {
        sg_log(LOG_ERR, "synguard: failed to start reader thread: %s",
               strerror(errno));
        return -1;
    }
    return 0;
}
