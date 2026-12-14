/*
 * secfeed.c — synguard security-verdict consumer
 *
 * Subscribes to synguard's verdict broadcast (/run/synguard.sock) on a
 * background thread and forwards each fixed-size record over a pipe. The
 * pipe's read end is a source in the compositor's event loop (secfeed_readable)
 * and, for any verdict whose pid matches a window's client process, sets that
 * window's security border — DENY/QUARANTINE → red "denied", ALERT → red
 * "alert". The border is a scene change, so it schedules its own frame.
 *
 * ⚠ The event loop, NOT the frame handler. Until 655 the pipe was read only on
 * frames, and a compositor drawing none (outputs off, or just idle) read
 * nothing: 409 records filled the pipe, the thread blocked in write(), and
 * synguard dropped synui as a backed-up subscriber, losing every verdict until
 * the reconnect (tests/secfeed_idle_drain.sh: 487 of 4000 taken).
 *
 * The thread never touches wlroots/Wayland state (which is single-threaded);
 * it only reads the socket and writes the pipe. All border updates happen on
 * the main thread in secfeed_dispatch(). A record (152 bytes) is smaller than
 * PIPE_BUF, so each pipe write is atomic and reads can't tear.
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
#include <time.h>
#include <pthread.h>
#include <sys/socket.h>
#include <sys/un.h>

#include "synui.h"

/* Must match synguard's sg_secfeed_msg_t / protocol constants. */
#define SECFEED_SOCKET   "/run/synguard.sock"
#define SECFEED_MAGIC    0x53474656u   /* "SGFV" */
#define SECFEED_VERSION  1

/* synguard sg_verdict_t values we care about. */
#define SG_VERDICT_ALERT       2
#define SG_VERDICT_DENY        4
#define SG_VERDICT_QUARANTINE  5

#pragma pack(push, 1)
typedef struct {
    uint32_t magic;
    uint32_t version;
    uint32_t pid;
    uint32_t uid;
    int32_t  verdict;
    int32_t  threat;
    char     comm[16];
    char     reason[112];
} secfeed_msg_t;
#pragma pack(pop)

/* The feed's socket: synguard's, unless SYNUI_SECFEED_SOCKET names a stand-in
 * (tests/secfeed_shutdown.sh). Read in secfeed_start(), on the main thread —
 * a getenv() on the feed thread would race the main thread's setenv()s. */
static char feed_path[sizeof(((struct sockaddr_un *)0)->sun_path)];

/* ── Background subscriber thread ─────────────────────────── */
static int secfeed_connect(void)
{
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    struct sockaddr_un addr = { .sun_family = AF_UNIX };
    strncpy(addr.sun_path, feed_path, sizeof(addr.sun_path) - 1);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void *secfeed_thread_fn(void *arg)
{
    syn_server_t *s = arg;
    int fd = -1;

    while (!atomic_load(&s->sec_stop)) {
        if (fd < 0) {
            fd = secfeed_connect();
            if (fd < 0) {
                /* synguard may not be up yet — retry periodically, in short
                 * slices so a shutdown request isn't stuck behind the sleep. */
                for (int i = 0; i < 20 && !atomic_load(&s->sec_stop); i++) {
                    struct timespec ts = { 0, 100 * 1000 * 1000 };
                    nanosleep(&ts, NULL);
                }
                continue;
            }
            /* Publish the fd so secfeed_stop() can shutdown() it to unblock
             * the recv below. */
            atomic_store(&s->sec_fd, fd);
            wlr_log(WLR_INFO, "synui: subscribed to synguard verdict feed");
        }

        secfeed_msg_t msg;
        ssize_t n = recv(fd, &msg, sizeof(msg), MSG_WAITALL);
        if (atomic_load(&s->sec_stop))
            break;
        if (n != (ssize_t)sizeof(msg)) {
            atomic_store(&s->sec_fd, -1);
            close(fd);
            fd = -1;
            /* Back off before reconnecting. Without this, a synguard that
             * accepts the connection but immediately closes it (recv returns
             * EOF on the first read) turns this into a tight
             * connect→log→EOF→reconnect busy-loop that floods the journal
             * with "subscribed" lines millions of times a second. Same
             * sliced wait as the connect-failure path so a shutdown request
             * isn't stuck behind the full delay. */
            for (int i = 0; i < 20 && !atomic_load(&s->sec_stop); i++) {
                struct timespec ts = { 0, 100 * 1000 * 1000 };
                nanosleep(&ts, NULL);
            }
            continue;   /* feed dropped — reconnect */
        }
        if (msg.magic != SECFEED_MAGIC || msg.version != SECFEED_VERSION)
            continue;   /* skip malformed/foreign records */

        /* Hand off to the main thread (atomic: record < PIPE_BUF). Blocks
         * while the pipe is full; secfeed_stop() ends that by closing the
         * read end, and that EPIPE is not an error. */
        if (write(s->sec_pipe[1], &msg, sizeof(msg)) != (ssize_t)sizeof(msg) &&
            !atomic_load(&s->sec_stop))
            wlr_log(WLR_ERROR, "synui: secfeed pipe write failed");
    }

    atomic_store(&s->sec_fd, -1);
    if (fd >= 0) close(fd);
    return NULL;
}

static int secfeed_readable(int fd, uint32_t mask, void *data);

void secfeed_start(syn_server_t *s)
{
    atomic_store(&s->sec_stop, 0);
    atomic_store(&s->sec_fd, -1);
    s->sec_src = NULL;
    if (s->sec_disabled) {
        s->sec_pipe[0] = s->sec_pipe[1] = -1;
        return;
    }
    const char *path = getenv("SYNUI_SECFEED_SOCKET");
    snprintf(feed_path, sizeof(feed_path), "%s",
             path && *path ? path : SECFEED_SOCKET);
    /* O_CLOEXEC so forked+exec'd children (autostart, AI "CMD:") don't hold
     * the pipe open past our own close. */
    if (pipe2(s->sec_pipe, O_CLOEXEC) < 0) {
        wlr_log(WLR_ERROR, "synui: secfeed pipe() failed");
        s->sec_pipe[0] = s->sec_pipe[1] = -1;
        return;
    }
    fcntl(s->sec_pipe[0], F_SETFL, O_NONBLOCK);   /* handler never blocks */

    /* SYNUI_SECFEED_NO_DRAIN is a test seam: tests/secfeed_shutdown.sh leaves
     * the pipe unread so the feed thread blocks in write(), the state a busy
     * main thread can still leave behind at shutdown. Read here, on the main
     * thread, like SYNUI_SECFEED_SOCKET. */
    const char *nodrain = getenv("SYNUI_SECFEED_NO_DRAIN");
    if (!(nodrain && *nodrain == '1')) {
        struct wl_event_loop *loop = wl_display_get_event_loop(s->display);
        s->sec_src = wl_event_loop_add_fd(loop, s->sec_pipe[0],
                                          WL_EVENT_READABLE, secfeed_readable, s);
        if (!s->sec_src)
            wlr_log(WLR_ERROR, "synui: secfeed event source failed; verdicts will back up");
    }

    if (pthread_create(&s->sec_thread, NULL, secfeed_thread_fn, s) != 0) {
        wlr_log(WLR_ERROR, "synui: secfeed thread failed");
        if (s->sec_src) {
            wl_event_source_remove(s->sec_src);
            s->sec_src = NULL;
        }
        close(s->sec_pipe[0]); close(s->sec_pipe[1]);
        s->sec_pipe[0] = s->sec_pipe[1] = -1;
        return;
    }
    s->sec_running = 1;
}

/* Shut the feed thread down: raise the stop flag, then shutdown() the feed
 * socket so a blocking recv returns immediately (a reconnect sleep exits
 * within ~100ms via the sliced wait). Join, then close the hand-off pipe.
 * Safe to call unconditionally.
 *
 * ⚠ The pipe's READ end is closed BEFORE the join. The pipe is read only while
 * the event loop runs, and here it no longer does: a burst that arrived while
 * the main thread was busy (or tearing down) leaves the thread blocked in
 * write() on a full pipe, which shutdown() of the socket does not reach. Up to
 * 642 the join then waited for ever and SIGTERM never finished
 * (tests/secfeed_shutdown.sh). With no reader left, that write fails with EPIPE
 * (SIGPIPE is ignored, see main()) and the thread sees sec_stop. The event
 * source goes first, so the loop never holds a closed fd. */
void secfeed_stop(syn_server_t *s)
{
    if (s->sec_src) {
        wl_event_source_remove(s->sec_src);
        s->sec_src = NULL;
    }
    if (s->sec_running) {
        atomic_store(&s->sec_stop, 1);
        int fd = atomic_load(&s->sec_fd);
        if (fd >= 0)
            shutdown(fd, SHUT_RDWR);
        if (s->sec_pipe[0] >= 0) { close(s->sec_pipe[0]); s->sec_pipe[0] = -1; }
        pthread_join(s->sec_thread, NULL);
        s->sec_running = 0;
    }
    if (s->sec_pipe[0] >= 0) { close(s->sec_pipe[0]); s->sec_pipe[0] = -1; }
    if (s->sec_pipe[1] >= 0) { close(s->sec_pipe[1]); s->sec_pipe[1] = -1; }
}

/* ── Main-thread application ──────────────────────────────── */

/* Find the mapped window whose client process is `pid`, if any. */
static syn_view_t *view_for_pid(syn_server_t *s, pid_t pid)
{
    for (int w = 0; w < WORKSPACE_MAX; w++) {
        syn_view_t *v;
        wl_list_for_each(v, &s->workspaces[w].windows, link) {
            if (!v->mapped) continue;
            /* view_pid() returns the real X11 app pid for xwayland views
             * (all of which otherwise share the Xwayland client). */
            if (view_pid(v) == pid) return v;
        }
    }
    return NULL;
}

static win_security_t verdict_to_security(int32_t verdict)
{
    switch (verdict) {
    case SG_VERDICT_DENY:
    case SG_VERDICT_QUARANTINE: return WIN_SECURE_DENIED;
    case SG_VERDICT_ALERT:      return WIN_SECURE_ALERT;
    default:                    return WIN_SECURE_NORMAL;
    }
}

static void secfeed_dispatch(syn_server_t *s)
{
    if (s->sec_disabled || s->sec_pipe[0] < 0) return;

    secfeed_msg_t msg;
    /* Bounded, so a flood cannot starve the rest of the loop. The source is
     * level-triggered: whatever is left wakes the next iteration. */
    for (int i = 0; i < 64; i++) {
        ssize_t n = read(s->sec_pipe[0], &msg, sizeof(msg));
        if (n != (ssize_t)sizeof(msg)) break;   /* EAGAIN / done */

        win_security_t state = verdict_to_security(msg.verdict);
        if (state == WIN_SECURE_NORMAL) continue;   /* not window-relevant */

        syn_view_t *v = view_for_pid(s, (pid_t)msg.pid);
        if (v) {
            view_set_security(v, state);
            wlr_log(WLR_INFO, "synui: security %s on pid=%u (%s)",
                    state == WIN_SECURE_DENIED ? "DENIED" : "ALERT",
                    msg.pid, msg.comm);
        }
    }
}

/* The pipe's read end in the event loop: verdicts are applied as they arrive,
 * with or without frames. */
static int secfeed_readable(int fd, uint32_t mask, void *data)
{
    (void)fd;
    (void)mask;
    secfeed_dispatch(data);
    return 0;
}
