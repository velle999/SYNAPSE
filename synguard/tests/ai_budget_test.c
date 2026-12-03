/*
 * ai_budget_test.c — how much of the GPU synguard's classifier may take.
 *
 * On 2026-11-30 the desktop hung with the AI on: every sudo is a setuid-to-root
 * event that escalate-setuid-to-root hands to the model, and the classifier
 * worker asked the 12B model about each one back to back — 708 questions in
 * 26 minutes on the GPU that also draws the desktop, up to 31 identical sudo
 * questions in one minute, and a 3 s timeout that asked again while synapd was
 * still busy with the question it gave up on. The 20% duty cap only guarded
 * the inline path, which runs only when the worker thread cannot start.
 *
 * Each case runs in its own process (the worker, its budget and its cache are
 * process-wide) against a fake synapd on a private socket that counts the
 * questions and how long it spent answering them:
 *
 *  1. The same question twice is asked once: 30 sudo setuid events that
 *     differ only in pid and time cost one model call, and every one still
 *     carries the model's answer. A question that differs in anything the
 *     model is shown is asked on its own.
 *  2. A burst of different questions takes at most the budget: the rest are
 *     dispatched straight away as alerts that say why the model was not asked.
 *  3. Under a steady stream the model gets at most SG_AI_DUTY_PCT of the wall
 *     clock (plus the one call that may straddle the edge).
 *  4. After a question times out, nothing is asked for SG_AI_PAUSE_S — synapd
 *     is still busy with the one abandoned — and then classification resumes.
 *     A fallback is never cached: the same question is asked again.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdatomic.h>
#include <stdint.h>
#include <signal.h>
#include <time.h>
#include <pthread.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>

#include "synguard.h"

#ifndef SG_AI_DUTY_PCT
#define SG_AI_DUTY_PCT 20
#endif

/* ── Stubs: the pipeline's neighbours. action_alert is the observation
 * point — every event the worker finishes reaches it as an alert. ───────── */
static int  alerts_seen;
static char last_reason[512];
static int  reasons_model, reasons_skipped, reasons_timeout;

void action_alert(synguard_state_t *s, const sg_alert_t *a)
{
    (void)s;
    alerts_seen++;
    snprintf(last_reason, sizeof(last_reason), "%s", a->reason);
    if (strstr(a->reason, "privilege escalation")) reasons_model++;
    if (strstr(a->reason, "AI skipped"))           reasons_skipped++;
    if (strstr(a->reason, "AI timeout"))           reasons_timeout++;
}
void action_deny(synguard_state_t *s, const sg_event_t *e, const char *r)
{ (void)s; (void)e; (void)r; }
void action_quarantine(synguard_state_t *s, const sg_event_t *e) { (void)s; (void)e; }

static sg_rule_t escalate_rule = {
    .name = "escalate-setuid-to-root", .verdict = VERDICT_ESCALATE, .enabled = 1,
};
sg_verdict_t rules_evaluate(synguard_state_t *s, const sg_event_t *e,
                            const sg_rule_t **m)
{ (void)s; (void)e; *m = &escalate_rule; return VERDICT_ESCALATE; }
int  rules_load(synguard_state_t *s, const char *dir) { (void)s; (void)dir; return 0; }
void rules_free(synguard_state_t *s) { (void)s; }
int  secfeed_init(void) { return 0; }
void secfeed_close(void) { }

static int failures, checks;
#define CHECK(cond, ...) do {                                   \
    checks++;                                                   \
    if (!(cond)) {                                              \
        failures++;                                             \
        printf("  FAIL: "); printf(__VA_ARGS__); printf("\n");  \
    }                                                           \
} while (0)

/* ── The fake synapd ────────────────────────────────────────────────────── */
#pragma pack(push, 1)
typedef struct {
    uint32_t magic;
    uint8_t  version;
    uint8_t  msg_type;
    uint16_t flags;
    uint32_t payload_len;
    uint32_t request_id;
    uint32_t client_pid;
    uint64_t timestamp_ns;
} wire_hdr_t;
#pragma pack(pop)
#define WIRE_MAGIC 0x53594E41u

static atomic_int  q_count;        /* questions received */
static atomic_long q_busy_ms;      /* time spent "running the model" */
static atomic_int  q_delay_ms = 20;
static atomic_int  q_first_delay_ms = -1;   /* the next question only */
static int listen_fd = -1;
static char sock_path[108];

static const char model_reply[] =
    "THREAT: medium\nVERDICT: alert\nCONFIDENCE: 0.9\n"
    "CONCERN: privilege_escalation\nREASON: sudo became root\n";

static void *fake_conn(void *arg)
{
    int fd = (int)(intptr_t)arg;
    for (;;) {
        wire_hdr_t h;
        char buf[4096];
        if (recv(fd, &h, sizeof(h), MSG_WAITALL) != (ssize_t)sizeof(h)) break;
        if (h.payload_len > sizeof(buf)) break;
        if (recv(fd, buf, h.payload_len, MSG_WAITALL) != (ssize_t)h.payload_len) break;

        atomic_fetch_add(&q_count, 1);
        int d = atomic_exchange(&q_first_delay_ms, -1);
        if (d < 0) d = atomic_load(&q_delay_ms);
        usleep((useconds_t)d * 1000);
        atomic_fetch_add(&q_busy_ms, d);

        wire_hdr_t r = { .magic = WIRE_MAGIC, .version = 1, .msg_type = 0x80,
                         .payload_len = (uint32_t)sizeof(model_reply),
                         .request_id = h.request_id };
        if (send(fd, &r, sizeof(r), MSG_NOSIGNAL) != (ssize_t)sizeof(r) ||
            send(fd, model_reply, sizeof(model_reply), MSG_NOSIGNAL) !=
                (ssize_t)sizeof(model_reply))
            break;
    }
    close(fd);
    return NULL;
}

static void *fake_accept(void *arg)
{
    (void)arg;
    for (;;) {
        int c = accept4(listen_fd, NULL, NULL, SOCK_CLOEXEC);
        if (c < 0) return NULL;
        pthread_t t;
        pthread_create(&t, NULL, fake_conn, (void *)(intptr_t)c);
        pthread_detach(t);
    }
}

static int fake_start(void)
{
    snprintf(sock_path, sizeof(sock_path), "/tmp/sg-aib-%d.sock", (int)getpid());
    unlink(sock_path);
    listen_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    snprintf(a.sun_path, sizeof(a.sun_path), "%s", sock_path);
    if (listen_fd < 0 || bind(listen_fd, (struct sockaddr *)&a, sizeof(a)) < 0 ||
        listen(listen_fd, 16) < 0)
        return -1;
    pthread_t t;
    pthread_create(&t, NULL, fake_accept, NULL);
    pthread_detach(t);
    sg_synapd_socket_path = sock_path;   /* reconnects come here too */
    return 0;
}

/* ── The daemon under test ──────────────────────────────────────────────── */
static synguard_state_t S;

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

static void daemon_start(int timeout_ms)
{
    memset(&S, 0, sizeof(S));
    S.config.mode          = MODE_AUDIT;   /* no baseline: only rules ask */
    S.config.ai_enabled    = 1;
    S.config.ai_timeout_ms = timeout_ms;
    S.synapd_fd            = -1;
    S.baseline = calloc(1024, sizeof(*S.baseline));   /* core.c BASELINE_MAX_ENTRIES */
    pthread_mutex_init(&S.baseline_lock, NULL);
    if (fake_start() < 0 || sg_synapd_connect(&S) < 0) {
        CHECK(0, "fake synapd did not come up: %m");
        exit(1);
    }
    synguard_ai_worker_start(&S);
}

static void daemon_stop(void)
{
    synguard_ai_worker_stop();
    sg_synapd_disconnect(&S);
    unlink(sock_path);
}

/* A sudo becoming root, as the kmod reports it: the comm, uid and call are the
 * question; pid and time differ on every real sudo and are not. */
static uint32_t next_pid = 4000;
static void fire(const char *comm)
{
    sg_event_t e;
    memset(&e, 0, sizeof(e));
    e.timestamp_ns = now_ms() * 1000000ull;
    e.pid        = next_pid++;
    e.uid        = 1000;
    e.evt_type   = EVT_SETUID;
    e.syscall_nr = 105;
    e.arg0       = 0;
    e.has_arg0   = 1;
    snprintf(e.comm, sizeof(e.comm), "%s", comm);
    synguard_process_event(&S, &e);
}

/* Dispatch finished jobs until `want` alerts have been seen or `ms` pass. */
static void settle(int want, int ms)
{
    uint64_t end = now_ms() + (uint64_t)ms;
    while (alerts_seen < want && now_ms() < end) {
        synguard_ai_drain(&S);
        usleep(5000);
    }
    synguard_ai_drain(&S);
}

/* ── Cases ──────────────────────────────────────────────────────────────── */

static void case_same_question(void)
{
    printf("same question: 30 sudos that differ only in pid and time\n");
    daemon_start(3000);
    atomic_store(&q_delay_ms, 20);

    for (int i = 0; i < 30; i++) fire("sudo");
    settle(30, 5000);
    CHECK(alerts_seen == 30, "all 30 dispatched (got %d)", alerts_seen);
    CHECK(atomic_load(&q_count) == 1,
          "one model call for 30 identical questions (got %d)",
          atomic_load(&q_count));
    CHECK(reasons_model == 30,
          "every one carries the model's answer, cached or not (%d of 30; last '%s')",
          reasons_model, last_reason);

    /* Anything the model is shown that differs is a different question. */
    usleep(300 * 1000);
    fire("sudo-rs");
    settle(31, 3000);
    CHECK(atomic_load(&q_count) == 2,
          "a different comm is asked on its own (calls %d, want 2)",
          atomic_load(&q_count));
    daemon_stop();
}

static void case_burst(void)
{
    printf("burst: 20 different questions at once, 200 ms each\n");
    daemon_start(3000);
    atomic_store(&q_delay_ms, 200);

    char comm[32];
    uint64_t t0 = now_ms();
    for (int i = 0; i < 20; i++) {
        snprintf(comm, sizeof(comm), "burst%02d", i);
        fire(comm);
    }
    settle(20, 8000);
    uint64_t took = now_ms() - t0;
    CHECK(alerts_seen == 20, "all 20 dispatched (got %d)", alerts_seen);
    CHECK(atomic_load(&q_count) <= 2,
          "the budget took at most 2 of 20 (asked %d in %llu ms)",
          atomic_load(&q_count), (unsigned long long)took);
    CHECK(reasons_skipped >= 18,
          "the rest say the model was not asked (%d; last '%s')",
          reasons_skipped, last_reason);
    CHECK(took < 2000, "the burst cleared in %llu ms, not 20 × 200", (unsigned long long)took);
    daemon_stop();
}

static void case_steady(void)
{
    printf("steady: a new question every 50 ms for 3 s, 200 ms each\n");
    daemon_start(3000);
    atomic_store(&q_delay_ms, 200);

    char comm[32];
    int n = 0;
    uint64_t t0 = now_ms();
    while (now_ms() - t0 < 3000) {
        snprintf(comm, sizeof(comm), "steady%03d", n++);
        fire(comm);
        synguard_ai_drain(&S);
        usleep(50 * 1000);
    }
    uint64_t wall = now_ms() - t0;
    long busy = atomic_load(&q_busy_ms);
    settle(n, 5000);
    /* The budget is a share of the wall clock; one call may start just under
     * it and run its full length past it. */
    long allowed = (long)(wall * SG_AI_DUTY_PCT / 100) + 200;
    CHECK(busy <= allowed,
          "the model ran %ld ms of %llu ms wall (allowed %ld = %d%% + one call)",
          busy, (unsigned long long)wall, allowed, SG_AI_DUTY_PCT);
    CHECK(busy > 0, "the model was still asked (%ld ms)", busy);
    CHECK(alerts_seen == n, "all %d dispatched (got %d)", n, alerts_seen);
    daemon_stop();
}

static void case_pause_after_timeout(void)
{
    printf("timeout: synapd still busy with an abandoned question\n");
    daemon_start(300);
    atomic_store(&q_delay_ms, 20);
    atomic_store(&q_first_delay_ms, 1000);   /* the first one outlives 300 ms */

    fire("sudo");
    settle(1, 3000);
    CHECK(reasons_timeout == 1, "the first question timed out ('%s')", last_reason);
    uint64_t t_out = now_ms();

    /* Inside the pause, past what the duty cap alone would hold back. */
    usleep(2000 * 1000);
    fire("pkexec");
    settle(2, 3000);
    CHECK(atomic_load(&q_count) == 1,
          "nothing asked %llu ms after a timeout (calls %d)",
          (unsigned long long)(now_ms() - t_out), atomic_load(&q_count));
    CHECK(strstr(last_reason, "AI skipped") != NULL,
          "the alert says why the model was not asked ('%s')", last_reason);

    /* After it: the same question as the one that timed out is asked again —
     * a fallback is never cached. */
    while (now_ms() - t_out < (uint64_t)SG_AI_PAUSE_S * 1000 + 600)
        usleep(50 * 1000);
    fire("sudo");
    settle(3, 3000);
    CHECK(atomic_load(&q_count) == 2,
          "asked again after the pause, not served the cached fallback (calls %d)",
          atomic_load(&q_count));
    CHECK(strstr(last_reason, "privilege escalation") != NULL,
          "and answered by the model ('%s')", last_reason);
    daemon_stop();
}

static int run(void (*fn)(void))
{
    fflush(stdout);
    pid_t p = fork();
    if (p == 0) {
        fn();
        printf("  %d checks, %d failed\n", checks, failures);
        fflush(stdout);
        _exit(failures ? 1 : 0);
    }
    int st = 0;
    waitpid(p, &st, 0);
    if (WIFSIGNALED(st))
        printf("  FAIL: the case died on signal %d\n", WTERMSIG(st));
    return WIFEXITED(st) && WEXITSTATUS(st) == 0 ? 0 : 1;
}

int main(void)
{
    signal(SIGPIPE, SIG_IGN);
    int bad = 0;
    bad += run(case_same_question);
    bad += run(case_burst);
    bad += run(case_steady);
    bad += run(case_pause_after_timeout);
    printf("ai_budget: %d of 4 cases failed\n", bad);
    return bad ? 1 : 0;
}
