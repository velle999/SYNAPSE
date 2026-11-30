/*
 * socket_test.c — a reply goes to the client that asked, and only while it is
 * still there to read it.
 *
 * Links socket_server.c and wire.c with the model, the context store and the
 * logger stubbed, so it runs on a machine with no GPU and no model. The stub
 * model runs one request at a time, as the real one does under inf->lock, and
 * a prompt of "block" holds it until the test lets it go — which is how a
 * queue is built on purpose.
 *
 * The case it pins down, measured on a desktop 2026-11-30: a client asks, gives
 * up while its request is queued, and hangs up. The server closed that
 * connection's fd at once; the next client to connect was given the same
 * number; and the worker, when the abandoned request's turn came, ran it on
 * the model and wrote the answer to the newcomer. vibe asked "open TuxWire"
 * and read synapd's status line back as the answer.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 * https://github.com/velle999/SYNAPSE
 */

#include "synapd.h"
#include "socket_server.h"
#include "inference.h"
#include "context.h"
#include "offload.h"
#include "selected.h"
#include "log.h"

#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static int fails = 0, total = 0;
static void ok_(const char *what, int cond)
{
    total++;
    if (cond) printf("  ok    %s\n", what);
    else { printf("  FAIL  %s\n", what); fails++; }
}

/* ── The stub model ───────────────────────────────────────── */
static pthread_mutex_t m_run  = PTHREAD_MUTEX_INITIALIZER;  /* = inf->lock */
static pthread_mutex_t m_gate = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  c_gate = PTHREAD_COND_INITIALIZER;
static int  tickets;        /* "block" prompts allowed to finish */
static int  blocking;       /* a "block" prompt is holding the model */
static char ran[16][64];    /* every prompt the model was given, in order */
static int  n_ran;

int inference_run(synapd_state_t *s, const char *system_ctx, const char *prompt,
                  char *out_buf, size_t out_len, int max_tokens, int raw)
{
    (void)s; (void)system_ctx; (void)max_tokens; (void)raw;
    pthread_mutex_lock(&m_run);

    pthread_mutex_lock(&m_gate);
    if (n_ran < 16) snprintf(ran[n_ran++], sizeof(ran[0]), "%s", prompt);
    if (strcmp(prompt, "block") == 0) {
        blocking = 1;
        pthread_cond_broadcast(&c_gate);
        while (tickets == 0) pthread_cond_wait(&c_gate, &m_gate);
        tickets--;
        blocking = 0;
    }
    pthread_mutex_unlock(&m_gate);

    int n = snprintf(out_buf, out_len, "echo:%s", prompt);
    pthread_mutex_unlock(&m_run);
    return n;
}

int  inference_classify_syscall(synapd_state_t *s, const char *c, char *o, size_t l)
{ (void)s; (void)c; snprintf(o, l, "ALLOW"); return 0; }
int  inference_sched_hint(synapd_state_t *s, const char *i, int *d)
{ (void)s; (void)i; *d = 0; return 0; }
int  inference_embed(synapd_state_t *s, const char *t, float *o, int cap)
{ (void)s; (void)t; (void)o; (void)cap; return -1; }
void inference_describe(synapd_state_t *s, char *buf, size_t len)
{ (void)s; if (len) buf[0] = '\0'; }
void inference_error_get(char *buf, size_t len) { if (len) buf[0] = '\0'; }
int  inference_init(synapd_state_t *s) { (void)s; return -1; }
void inference_destroy(synapd_state_t *s) { (void)s; }
const char *offload_set_demand(synapd_state_t *s, int high)
{ (void)s; (void)high; return "stub"; }
int  synapd_model_resolve(const char *n, char *o, size_t l, const char **why)
{ (void)n; (void)o; (void)l; if (why) *why = "stub"; return -1; }
void synapd_selected_save(const char *b) { (void)b; }
void context_push(synapd_state_t *s, ctx_event_type_t t, pid_t p, const char *d)
{ (void)s; (void)t; (void)p; (void)d; }
void context_get_summary(synapd_state_t *s, char *o, size_t l)
{ (void)s; if (l) o[0] = '\0'; }
uint32_t context_used_tokens(synapd_state_t *s) { (void)s; return 0; }
void syn_log(int p, const char *fmt, ...) { (void)p; (void)fmt; }

/* ── Helpers ──────────────────────────────────────────────── */
static char g_path[108];

static void nap_ms(int ms)
{
    struct timespec ts = { ms / 1000, (long)(ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static int dial(void)
{
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof(a.sun_path), "%s", g_path);
    if (fd < 0 || connect(fd, (struct sockaddr *)&a, sizeof(a)) != 0) {
        perror("connect");
        exit(2);
    }
    struct timeval tv = { .tv_sec = 5 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    return fd;
}

static void ask(int fd, uint32_t id, const char *prompt)
{
    syn_msg_header_t h = {
        .magic = SYN_MAGIC, .version = SYNAPD_PROTOCOL_VER,
        .msg_type = SYN_MSG_QUERY, .payload_len = (uint32_t)strlen(prompt) + 1,
        .request_id = id,
    };
    /* One send, so the server's single read finds header and payload together. */
    char buf[sizeof(h) + 64];
    memcpy(buf, &h, sizeof(h));
    memcpy(buf + sizeof(h), prompt, h.payload_len);
    if (send(fd, buf, sizeof(h) + h.payload_len, MSG_NOSIGNAL) < 0) {
        perror("send");
        exit(2);
    }
}

/* One reply: 0 and its id and text, or -1 if none came within the timeout. */
static int answer(int fd, uint32_t *id, char *text, size_t cap)
{
    syn_msg_header_t h;
    if (recv(fd, &h, sizeof(h), MSG_WAITALL) != (ssize_t)sizeof(h)) return -1;
    char body[512] = {0};
    if (h.payload_len > sizeof(body)) return -1;
    if (h.payload_len && recv(fd, body, h.payload_len, MSG_WAITALL) != (ssize_t)h.payload_len)
        return -1;
    *id = h.request_id;
    snprintf(text, cap, "%s", body);
    return 0;
}

static void wait_blocking(void)
{
    pthread_mutex_lock(&m_gate);
    while (!blocking) pthread_cond_wait(&c_gate, &m_gate);
    pthread_mutex_unlock(&m_gate);
}

static void release_one(void)
{
    pthread_mutex_lock(&m_gate);
    tickets++;
    pthread_cond_broadcast(&c_gate);
    pthread_mutex_unlock(&m_gate);
}

static int was_run(const char *prompt)
{
    int hit = 0;
    pthread_mutex_lock(&m_gate);
    for (int i = 0; i < n_ran; i++) if (strcmp(ran[i], prompt) == 0) hit = 1;
    pthread_mutex_unlock(&m_gate);
    return hit;
}

int main(void)
{
    signal(SIGPIPE, SIG_IGN);   /* the daemon does the same in main.c */

    const char *tmp = getenv("TMPDIR");
    char dir[96];
    snprintf(dir, sizeof(dir), "%s/synapd-sock-XXXXXX", tmp && *tmp ? tmp : "/tmp");
    if (!mkdtemp(dir)) { perror("mkdtemp"); return 2; }
    snprintf(g_path, sizeof(g_path), "%s/s", dir);

    static synapd_state_t s;
    s.running              = 1;
    s.config.socket_path   = g_path;
    s.config.max_clients   = 16;
    s.config.context_window = 2048;
    s.model_loaded         = 1;
    pthread_rwlock_init(&s.model_rw, NULL);

    if (socket_server_start(&s) != 0) { printf("  FAIL  server did not start\n"); return 1; }

    uint32_t id; char text[256];

    /* ── 1. an abandoned request: not run, and its answer reaches no one ── */
    printf("a client that hangs up while queued:\n");
    int keeper = dial();
    ask(keeper, 1, "block");
    wait_blocking();                     /* the model is now busy */

    int quitter = dial();
    ask(quitter, 111, "from-quitter");
    nap_ms(200);                         /* the server has queued it */
    close(quitter);                      /* …and the asker gives up */
    nap_ms(200);                         /* the server has seen it go */

    int newcomer = dial();               /* the lowest free fd: the quitter's */
    ask(newcomer, 222, "from-newcomer");
    nap_ms(200);

    release_one();
    ok_("the request holding the model is answered to its own client",
        answer(keeper, &id, text, sizeof(text)) == 0 && id == 1 &&
        strcmp(text, "echo:block") == 0);

    int got = answer(newcomer, &id, text, sizeof(text));
    ok_("the next client to connect gets ITS OWN answer, not the quitter's",
        got == 0 && id == 222 && strcmp(text, "echo:from-newcomer") == 0);
    if (got == 0 && id != 222)
        printf("        (it was handed id=%u \"%s\")\n", id, text);
    ok_("the quitter's request never reaches the model", !was_run("from-quitter"));
    ok_("…and is counted as abandoned",
        atomic_load(&s.requests_abandoned) == 1);

    /* ── 2. a half-close is not leaving ───────────────────────────────── */
    printf("a client that half-closes and waits:\n");
    ask(keeper, 2, "block");
    wait_blocking();
    int halfway = dial();
    ask(halfway, 333, "from-halfway");
    shutdown(halfway, SHUT_WR);          /* done sending, still listening */
    nap_ms(200);
    release_one();
    ok_("the blocker is answered",
        answer(keeper, &id, text, sizeof(text)) == 0 && id == 2);
    ok_("a half-closed client is still answered",
        answer(halfway, &id, text, sizeof(text)) == 0 && id == 333 &&
        strcmp(text, "echo:from-halfway") == 0);
    ok_("the abandoned count did not move",
        atomic_load(&s.requests_abandoned) == 1);

    close(keeper); close(newcomer); close(halfway);
    s.running = 0;
    socket_server_stop(&s);
    rmdir(dir);

    printf("\n%d/%d passed\n", total - fails, total);
    return fails ? 1 : 0;
}
