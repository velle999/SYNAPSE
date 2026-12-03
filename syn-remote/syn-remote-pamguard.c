/* syn-remote-pamguard.c — a lockout for wayvnc's PAM sign-in.
 *
 * `syn-remote auth pam` lets a VNC viewer sign in with the account password,
 * and wayvnc asks PAM through /etc/pam.d/wayvnc. That file is the wayvnc
 * package's, and it counts nothing: `deny=3 unlock_time=600` are pam_tally2's
 * options, gone from Linux-PAM since 1.5, so pam_unix ignores them, and its
 * `nodelay` drops the failure delay too. pam_faillock cannot be added either:
 * wayvnc runs as the user, and faillock's tally is root's. Every wrong guess
 * was free, and the file is overwritten on every wayvnc upgrade (no backup=),
 * so editing it would not last.
 *
 * So `syn-remote run` preloads this into wayvnc when PAM sign-in is on, and it
 * stands in front of pam_authenticate():
 *
 *   - three failures within ten minutes lock the sign-in for ten minutes from
 *     the third. A locked sign-in is refused (PAM_MAXTRIES) WITHOUT asking
 *     PAM, so even the right password does not get in until it lifts — the
 *     same rule as faillock's deny=3 unlock_time=600. A refusal while locked
 *     is not counted, so it does not extend the lock.
 *   - a failure costs two seconds, the delay pam_unix gives without nodelay.
 *   - a success clears the count.
 *
 * The count is kept in SYN_REMOTE_PAMGUARD_STATE (syn-remote puts it in the
 * runtime dir), so restarting wayvnc does not reset it, and only this user
 * can write it. Without that variable it is kept in memory.
 *
 * SYN_REMOTE_PAMGUARD_DENY, _UNLOCK_S and _DELAY_MS override the numbers; the
 * suite shortens them.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <time.h>
#include <unistd.h>
#include <security/pam_appl.h>

#define MAX_DENY 16

static long knob(const char *name, long def, long lo, long hi)
{
    const char *v = getenv(name);
    char *end;
    long n;
    if (!v || !*v) return def;
    errno = 0;
    n = strtol(v, &end, 10);
    if (errno || *end || n < lo || n > hi) return def;
    return n;
}

/* The failures still inside the window, oldest first. */
typedef struct {
    int    n;
    time_t at[MAX_DENY];
} fails_t;

static fails_t mem_fails;          /* used when there is no state file */

static int state_open(void)
{
    const char *p = getenv("SYN_REMOTE_PAMGUARD_STATE");
    int fd;
    if (!p || !*p) return -1;
    fd = open(p, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return -1;
    while (flock(fd, LOCK_EX) < 0 && errno == EINTR) ;
    return fd;
}

static void state_read(int fd, fails_t *f)
{
    char buf[512];
    ssize_t n;
    char *p, *end;

    memset(f, 0, sizeof *f);
    if (fd < 0) { *f = mem_fails; return; }
    if (lseek(fd, 0, SEEK_SET) < 0) return;
    n = read(fd, buf, sizeof buf - 1);
    if (n <= 0) return;
    buf[n] = '\0';
    for (p = buf; f->n < MAX_DENY; p = end) {
        long long t = strtoll(p, &end, 10);
        if (end == p) break;
        f->at[f->n++] = (time_t)t;
    }
}

static void state_write(int fd, const fails_t *f)
{
    char buf[512];
    int len = 0, i;

    if (fd < 0) { mem_fails = *f; return; }
    for (i = 0; i < f->n && len < (int)sizeof buf - 24; i++)
        len += snprintf(buf + len, sizeof buf - (size_t)len, "%lld\n",
                        (long long)f->at[i]);
    if (ftruncate(fd, 0) == 0 && lseek(fd, 0, SEEK_SET) == 0 && len > 0)
        if (write(fd, buf, (size_t)len) < 0) { /* best effort */ }
}

/* Keep only the failures of the last `win` seconds. */
static void prune(fails_t *f, time_t now, long win)
{
    int i, k = 0;
    for (i = 0; i < f->n; i++)
        if (now - f->at[i] < win && f->at[i] <= now)
            f->at[k++] = f->at[i];
    f->n = k;
}

int pam_authenticate(pam_handle_t *pamh, int flags)
{
    static int (*real)(pam_handle_t *, int);
    long deny   = knob("SYN_REMOTE_PAMGUARD_DENY", 3, 1, MAX_DENY);
    long unlock = knob("SYN_REMOTE_PAMGUARD_UNLOCK_S", 600, 1, 86400);
    long delay  = knob("SYN_REMOTE_PAMGUARD_DELAY_MS", 2000, 0, 60000);
    fails_t f;
    time_t now;
    int fd, rc;

    if (!real) {
        real = (int (*)(pam_handle_t *, int))dlsym(RTLD_NEXT, "pam_authenticate");
        if (!real) {
            fprintf(stderr, "syn-remote: pam_authenticate not found behind the "
                    "lockout — refusing every sign-in\n");
            return PAM_ABORT;
        }
    }

    fd = state_open();
    now = time(NULL);
    state_read(fd, &f);

    /* Locked: `deny` failures inside one window, and the last of them less
     * than `unlock` ago. The lock runs from the LAST failure. */
    if (f.n >= deny) {
        time_t last = f.at[f.n - 1], first = f.at[f.n - deny];
        if (last <= now && last - first < unlock && now - last < unlock) {
            long left = unlock - (long)(now - last);
            if (fd >= 0) close(fd);
            fprintf(stderr, "syn-remote: PAM sign-in is locked for %ld more s "
                    "after %ld wrong passwords — refused without checking\n",
                    left, deny);
            return PAM_MAXTRIES;
        }
    }
    prune(&f, now, unlock);

    rc = real(pamh, flags);

    if (rc == PAM_SUCCESS) {
        f.n = 0;
        state_write(fd, &f);
        if (fd >= 0) close(fd);
        return rc;
    }

    if (f.n == MAX_DENY) {
        memmove(f.at, f.at + 1, sizeof f.at[0] * (MAX_DENY - 1));
        f.n--;
    }
    f.at[f.n++] = now;
    state_write(fd, &f);
    if (fd >= 0) close(fd);

    if (f.n >= deny)
        fprintf(stderr, "syn-remote: %d wrong passwords — PAM sign-in locked "
                "for %ld s\n", f.n, unlock);
    else
        fprintf(stderr, "syn-remote: PAM sign-in failed (%d of %ld before it "
                "locks)\n", f.n, deny);

    if (delay > 0) {
        struct timespec ts = { delay / 1000, (delay % 1000) * 1000000L };
        while (nanosleep(&ts, &ts) < 0 && errno == EINTR) ;
    }
    return rc;
}
