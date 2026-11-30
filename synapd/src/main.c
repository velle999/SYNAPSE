/*
 * synapd — SynapseOS AI Daemon
 * The persistent AI inference core for SynapseOS.
 *
 * Boots as PID-adjacent systemd service.
 * Exposes a Unix domain socket for kernel module (synapse_kmod)
 * and user-space clients (synsh, synguard, etc.).
 *
 * Architecture:
 *   main.c          → startup, signal handling, event loop
 *   inference.c     → llama.cpp bridge, model management
 *   socket_server.c → Unix socket IPC server
 *   context.c       → system context store (rolling window)
 *   scheduler.c     → AI hint feedback to kernel synapse sysfs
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
#include <signal.h>
#include <errno.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <fcntl.h>
#include <syslog.h>
#include <pthread.h>
#include <getopt.h>

#include "synapd.h"
#include "inference.h"
#include "http_server.h"
#include "socket_server.h"
#include "selected.h"
#include "context.h"
#include "offload.h"
#include "scheduler.h"
#include "log.h"

/* ── Global daemon state ──────────────────────────────────── */
struct synapd_state g_state = {
    .running       = 1,
    .debug         = 0,
    .model_loaded  = 0,
    .model_rw      = PTHREAD_RWLOCK_INITIALIZER,
    .socket_fd     = -1,
    .requests_total = 0,
    .config = {
        .socket_path    = SYNAPD_SOCKET_PATH,
        .model_path     = SYNAPD_DEFAULT_MODEL,
        .context_window = 4096,
        .n_threads      = 4,
        .n_gpu_layers   = -1,  /* -1 = auto-detect+offload to GPU (0 forces CPU) */
        .log_level      = LOG_INFO,
        .max_clients    = 64,
        /* Sampling was hardcoded greedy, so an identical prompt always came
         * back byte-identical. That is fine for a one-shot answer and wrong for
         * anything asked twice -- Chiron's faction leaders repeated themselves
         * word for word on every visit. 0 restores the old behaviour. */
        .temperature    = 0.8f,
        .top_p          = 0.95f,
        .top_k          = 40,
        .embed_model_path = SYNAPD_DEFAULT_EMBED_MODEL,
        /*
         * ── Automatic offload, ON by default ──
         *
         * The daemon holds the largest single allocation on the card (7300 MiB
         * with synapd up against 2655 without, measured for the suspend hook),
         * and until now it held it for the whole session whatever else the
         * desktop was trying to do. Defaulting this off would leave the common
         * case — a render, an encode or a CUDA job starting while the assistant
         * sits idle — exactly as bad as it was, for everybody who never finds
         * the setting.
         *
         * ⚠ THIS IS THE WHOLE OF THE AUTOMATIC BEHAVIOUR AND IT NEEDS NO
         * CLIENT. The watcher reads free VRAM every poll and defends the floor
         * on its own; SYN_MSG_DEMAND only swaps which floor. Nothing in the
         * tree sends that message as of synui 601, and the watcher is
         * unaffected by that — it never depended on one.
         *
         * ⛔ AND IT IS VRAM AND NOTHING ELSE. Shedding a layer moves it into
         * system RAM and onto the CPU: this subsystem RELIEVES the card by
         * spending the other two. That is the right trade for a desktop under
         * GPU pressure where somebody still wants an answer, and the wrong one
         * for anything competing for RAM or cores — which is why game mode
         * releases the model instead of asking for this.
         *
         * ⚠ 1024 MiB is a FLOOR TO LEAVE FREE, not an amount to use. 4096 while
         * a client declares high demand, on the reasoning that something asking
         * for the card is asking for most of it.
         *
         * ⚠ AND THE POLL IS SLOW ON PURPOSE. Every move destroys and reloads a
         * multi-GB model; 20s to notice plus a 120s dwell is the difference
         * between a daemon that yields and one that spends its life loading.
         */
        .auto_offload      = 1,
        .offload_floor_mib = 1024,
        .offload_game_mib  = 4096,
        .offload_dwell_s   = 120,
        .offload_poll_s    = 20,
        /*
         * ── RAM and cores ──
         *
         * ⚠ CONSERVATIVE ON PURPOSE, both of them. These release the model
         * outright, and coming back costs tens of seconds — so they are set
         * where they answer a machine in real trouble and stay silent through
         * ordinary use. 1536 MiB of MemAvailable on a desktop is trouble; a
         * minute in which tasks spent 40% of their time stalled is a machine
         * that is genuinely fighting for something.
         *
         * ⚠ AND THE CPU HALF BUYS LESS THAN IT LOOKS. An idle model costs no
         * CPU at all — llama.cpp computes only while answering — so releasing
         * on core pressure does not hand a build any cycles it was not already
         * getting. What it does is take synapd out of the running as a FUTURE
         * competitor, and give back the RAM at the same time. Worth doing,
         * worth not overstating.
         *
         * Either at 0 switches that half off and leaves the VRAM policy alone.
         */
        .offload_ram_floor_mib = 1536,
        .offload_psi_limit_pct = 40,
        /*
         * ⚠ 80, NOT 50. This only ever DEFERS taking layers back, so the cost
         * of reading it high is one more poll of waiting and the cost of
         * reading it low is a reload landing on a working card. A single NVML
         * sample is noisy; the bar is set where sustained real work sits.
         */
        .offload_gpu_busy_pct = 80,
        /*
         * ⚠ HALF A GIGABYTE. Smaller than this and the reload — tens of seconds
         * to minutes of saturated card — costs more than the headroom it buys.
         * On the shipped 12B model a layer is about 200 MiB, so this asks for a
         * real move rather than a nudge.
         */
        .offload_refit_min_mib = 512,
    },
    .offload_cap      = -1,   /* -1 = no cap; auto-detect decides, as it always did */
    .offload_resident = 0,
    .demand_high      = 0,
};

/* ── Signal handling ──────────────────────────────────────── */
static void signal_handler(int sig) {
    switch (sig) {
    case SIGTERM:
    case SIGINT:
        syn_log(LOG_INFO, "synapd: received signal %d, shutting down gracefully", sig);
        g_state.running = 0;
        break;
    case SIGHUP:
        syn_log(LOG_INFO, "synapd: SIGHUP — reloading config");
        synapd_reload_config(&g_state);
        break;
    case SIGPIPE:
        /* ignore — handled per-socket */
        break;
    default:
        break;
    }
}

static void setup_signals(void) {
    struct sigaction sa = {0};
    sa.sa_handler = signal_handler;
    sigemptyset(&sa.sa_mask);

    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT,  &sa, NULL);
    sigaction(SIGHUP,  &sa, NULL);

    sa.sa_handler = SIG_IGN;
    sigaction(SIGPIPE, &sa, NULL);
}

/* ── Daemonize ────────────────────────────────────────────── */
static void daemonize(void) {
    pid_t pid = fork();
    if (pid < 0) { perror("fork"); exit(EXIT_FAILURE); }
    if (pid > 0) exit(EXIT_SUCCESS); /* parent exits */

    if (setsid() < 0) { perror("setsid"); exit(EXIT_FAILURE); }

    /* Second fork — detach from session leader */
    pid = fork();
    if (pid < 0) { perror("fork2"); exit(EXIT_FAILURE); }
    if (pid > 0) exit(EXIT_SUCCESS);

    umask(0027);
    chdir("/");

    /* Redirect stdio to /dev/null */
    int devnull = open("/dev/null", O_RDWR);
    dup2(devnull, STDIN_FILENO);
    dup2(devnull, STDOUT_FILENO);
    dup2(devnull, STDERR_FILENO);
    close(devnull);

    /* Write PID file */
    FILE *pf = fopen(SYNAPD_PID_FILE, "w");
    if (pf) {
        fprintf(pf, "%d\n", getpid());
        fclose(pf);
    }
}

/* ── Runtime directory setup ─────────────────────────────── */
static int setup_runtime_dirs(void) {
    const char *dirs[] = {
        "/run/synapd",
        "/var/lib/synapd",
        "/var/log/synapd",
        "/var/lib/synapd/context",
        NULL
    };
    for (int i = 0; dirs[i]; i++) {
        if (mkdir(dirs[i], 0750) < 0 && errno != EEXIST) {
            fprintf(stderr, "synapd: cannot create %s: %s\n", dirs[i], strerror(errno));
            return -1;
        }
    }
    return 0;
}

/* ── Usage ────────────────────────────────────────────────── */
static void usage(const char *prog) {
    fprintf(stderr,
        "Usage: %s [OPTIONS]\n"
        "\n"
        "SynapseOS AI Daemon — kernel-native inference core\n"
        "\n"
        "Options:\n"
        "  -m, --model PATH       Path to GGUF model file\n"
        "  -s, --socket PATH      Unix socket path (default: " SYNAPD_SOCKET_PATH ")\n"
        "  -t, --threads N        Inference threads (default: 4)\n"
        "  -g, --gpu-layers N     Layers to offload to GPU (default: auto)\n"
        "  -c, --context N        Context window tokens (default: 4096)\n"
        "  -T, --temperature F    Sampling temperature, 0 = greedy (default: 0.8)\n"
        "  -P, --top-p F          Nucleus sampling cutoff (default: 0.95)\n"
        "  -K, --top-k N          Top-k candidates, 0 = off (default: 40)\n"
        "\n"
        "Giving the machine back (see offload.h, pressure.h):\n"
        "  -A, --auto-offload on|off  Watch and re-fit while running (default: on)\n"
        "  -F, --offload-floor MIB    Free VRAM to defend (default: 1024)\n"
        "  -G, --offload-game MIB     The same while a client declares high demand (4096)\n"
        "  -R, --offload-ram MIB      Release the model below this MemAvailable (1536)\n"
        "  -S, --offload-psi PCT      Release above this stall percentage (60s avg, 40)\n"
        "      --offload-gpu-busy PCT No reload while GPU load is this or higher (80)\n"
        "      --offload-refit-min MIB Smallest move worth a destroy+reload (512)\n"
        "  -W, --offload-dwell SEC    Minimum between moves (default: 120)\n"
        "  -L, --offload-poll SEC     How often to look (default: 20)\n"
        "\n"
        "  -d, --debug            Debug mode (no daemonize, verbose log)\n"
        "  -f, --foreground       Run in foreground (no daemonize)\n"
        "  -v, --version          Print version\n"
        "  -h, --help             This help\n",
        prog
    );
}

/* ── Main event loop ──────────────────────────────────────── */
static int run_event_loop(void) {
    syn_log(LOG_INFO, "synapd: entering main event loop");

    /*
     * Main loop delegates to the socket server's epoll/poll loop.
     * The socket server runs client connections in a thread pool.
     * This thread handles:
     *   - Periodic context flush to disk
     *   - Kernel synapse sysfs heartbeat
     *   - Stats logging
     */
    while (g_state.running) {
        /* Heartbeat: write AI daemon status to sysfs for kernel module */
        scheduler_heartbeat(&g_state);

        /* Flush context window to disk every 30s */
        static time_t last_flush = 0;
        time_t now = time(NULL);
        if (now - last_flush > 30) {
            context_flush(&g_state);
            last_flush = now;
        }

        /* Log stats every 60s */
        static time_t last_stats = 0;
        if (now - last_stats > 60) {
            syn_log(LOG_INFO,
                "synapd: stats — requests=%lu abandoned=%lu model=%s ctx_tokens=%u",
                g_state.requests_total,
                (unsigned long)atomic_load(&g_state.requests_abandoned),
                g_state.model_loaded ? "loaded" : "unloaded",
                context_used_tokens(&g_state)
            );
            last_stats = now;
        }

        sleep(1);
    }

    return 0;
}

/* ── Entry point ──────────────────────────────────────────── */
int main(int argc, char *argv[]) {
    int foreground = 0;

    static struct option long_opts[] = {
        {"model",      required_argument, 0, 'm'},
        {"embed-model", required_argument, 0, 'E'},
        {"socket",     required_argument, 0, 's'},
        {"threads",    required_argument, 0, 't'},
        {"gpu-layers", required_argument, 0, 'g'},
        {"context",    required_argument, 0, 'c'},
        {"temperature", required_argument, 0, 'T'},
        {"top-p",      required_argument, 0, 'P'},
        {"top-k",      required_argument, 0, 'K'},
        {"auto-offload",   required_argument, 0, 'A'},
        {"offload-floor",  required_argument, 0, 'F'},
        {"offload-game",   required_argument, 0, 'G'},
        {"offload-dwell",  required_argument, 0, 'W'},
        {"offload-poll",   required_argument, 0, 'L'},
        {"offload-ram",    required_argument, 0, 'R'},
        {"offload-psi",    required_argument, 0, 'S'},
        /* ⚠ Long-only, with vals past the ASCII range: the short letters are
         * nearly exhausted and a rule this specific does not earn one. */
        {"offload-gpu-busy",  required_argument, 0, 1000},
        {"offload-refit-min", required_argument, 0, 1001},
        {"debug",      no_argument,       0, 'd'},
        {"foreground", no_argument,       0, 'f'},
        {"version",    no_argument,       0, 'v'},
        {"help",       no_argument,       0, 'h'},
        {0, 0, 0, 0}
    };

    int opt;
    while ((opt = getopt_long(argc, argv, "m:E:s:t:g:c:T:P:K:A:F:G:W:L:R:S:dfvh", long_opts, NULL)) != -1) {
        switch (opt) {
        /* The *_set flags are what let a per-model profile fill in a value
         * without overriding one the operator asked for by name. */
        case 'T': g_state.config.temperature    = (float)atof(optarg);
                  g_state.config.temp_set       = 1; break;
        case 'P': g_state.config.top_p          = (float)atof(optarg);
                  g_state.config.top_p_set      = 1; break;
        case 'K': g_state.config.top_k          = atoi(optarg);
                  g_state.config.top_k_set      = 1; break;
        case 'm': g_state.config.model_path     = optarg; break;
        case 'E': g_state.config.embed_model_path = optarg; break;
        case 's': g_state.config.socket_path    = optarg; break;
        case 't': g_state.config.n_threads      = atoi(optarg); break;
        case 'g': g_state.config.n_gpu_layers   = atoi(optarg); break;
        case 'c': g_state.config.context_window = atoi(optarg); break;
        /* ⚠ "on"/"off", not 0/1: this reaches the service file and a drop-in a
         * person edits, and `--auto-offload 0` reads as a count of something. */
        case 'A': g_state.config.auto_offload = (strcmp(optarg, "off") != 0 &&
                                                 strcmp(optarg, "0")   != 0); break;
        case 'F': g_state.config.offload_floor_mib = (unsigned)atoi(optarg); break;
        case 'G': g_state.config.offload_game_mib  = (unsigned)atoi(optarg); break;
        case 'W': g_state.config.offload_dwell_s   = (unsigned)atoi(optarg); break;
        case 'L': g_state.config.offload_poll_s    = (unsigned)atoi(optarg); break;
        case 'R': g_state.config.offload_ram_floor_mib = (unsigned)atoi(optarg); break;
        case 'S': g_state.config.offload_psi_limit_pct = (unsigned)atoi(optarg); break;
        case 1000: g_state.config.offload_gpu_busy_pct  = (unsigned)atoi(optarg); break;
        case 1001: g_state.config.offload_refit_min_mib = (unsigned)atoi(optarg); break;
        case 'd': g_state.debug = 1; foreground = 1; break;
        case 'f': foreground = 1; break;
        case 'v':
            printf("synapd %s (SynapseOS — kernel-native AI daemon)\n", SYNAPD_VERSION);
            return 0;
        case 'h': usage(argv[0]); return 0;
        default:  usage(argv[0]); return 1;
        }
    }

    /* Root is NOT required. synapd used to insist on it for the one privileged
     * thing it does — writing /sys/kernel/synapse/ai_hints — but that made the
     * process that parses every byte arriving on the socket run as root, which
     * is exactly the wrong process to give privilege to.
     *
     * synapd-setup.service now does the privileged work up front (modprobe,
     * and handing ai_hints to the synapd user), and synapd.socket creates the
     * listening socket, so the daemon itself needs nothing. Losing the kmod is
     * already non-fatal — scheduler_init() falls back to userspace-only mode —
     * so a missing hints fd degrades rather than fails. */

    openlog("synapd", LOG_PID | LOG_NDELAY, LOG_DAEMON);
    syn_log_init(g_state.debug ? LOG_DEBUG : g_state.config.log_level);

    syn_log(LOG_INFO, "synapd %s starting up", SYNAPD_VERSION);

    if (setup_runtime_dirs() < 0)
        return EXIT_FAILURE;

    setup_signals();

    /* Initialize subsystems */
    if (context_init(&g_state) < 0) {
        syn_log(LOG_ERR, "synapd: context_init failed");
        return EXIT_FAILURE;
    }

    /* Socket first, model second: loading a multi-GB model takes tens of
     * seconds, and clients (synsh at boot) connect exactly once. With the
     * socket up-front they connect immediately; queries during the load
     * get a "model still loading" error instead of no daemon at all. */
    /* ⚠ AFTER the protocol the desktop uses, and NOT fatal. The compatibility
     * face is for other people's clients; a machine whose /run is odd should
     * still get an assistant rather than no daemon at all. */
    if (socket_server_start(&g_state) < 0) {
        syn_log(LOG_ERR, "synapd: socket_server_start failed");
        return EXIT_FAILURE;
    }

    http_server_start(&g_state);

    /* The model picked in the desktop wins over the one on the command line.
     *
     * It has to, to mean anything: synapd's ExecStart comes from a drop-in that
     * always names a model, so an --model that outranked the saved choice would
     * make every runtime switch last until the next restart and no longer. The
     * daemon cannot write that drop-in — it deliberately runs as an
     * unprivileged user — so the choice is kept in its own state directory
     * instead, and applied here.
     *
     * Loud on purpose. An operator who edits ExecStart and gets a different
     * model needs to be told where it came from and how to undo it, in the same
     * line, rather than reading it as synapd ignoring its configuration. */
    char remembered[256];
    if (synapd_selected_load(remembered, sizeof(remembered))) {
        snprintf(g_state.model_path_store, sizeof(g_state.model_path_store),
                 "%s/%s", SYNAPD_MODEL_DIR, remembered);
        if (strcmp(g_state.model_path_store, g_state.config.model_path) != 0)
            syn_log(LOG_INFO,
                    "synapd: loading %s — chosen in the desktop, overriding "
                    "--model %s (delete %s to go back)",
                    remembered, g_state.config.model_path, SYNAPD_SELECTED_FILE);
        g_state.config.model_path = g_state.model_path_store;
    }

    atomic_store(&g_state.model_loading, 1);
    if (inference_init(&g_state) < 0) {
        syn_log(LOG_WARNING, "synapd: no model loaded — running in shell-assist mode only");
        g_state.inference = NULL;
    }
    atomic_store(&g_state.model_loading, 0);

    /* ⚠ AFTER the first load, so the watcher's first poll sees a real
     * offload_resident rather than a zero that reads as "already in RAM". */
    offload_start(&g_state);

    if (scheduler_init(&g_state) < 0) {
        syn_log(LOG_WARNING, "synapd: scheduler_init failed — synapse_kmod not loaded?");
        /* non-fatal: synapd works without the kernel module */
    }

    if (!foreground)
        daemonize();

    syn_log(LOG_INFO, "synapd: ready — socket=%s model=%s",
             g_state.config.socket_path, g_state.config.model_path);

    /* Notify systemd we're ready */
    sd_notify_ready();

    int ret = run_event_loop();

    /* Teardown */
    syn_log(LOG_INFO, "synapd: shutting down");
    http_server_stop(&g_state);
    socket_server_stop(&g_state);
    /* Before the model goes: the watcher reloads it, and joining after the free
     * is how a shutdown turns into a use-after-free at the worst moment. */
    offload_stop(&g_state);
    inference_shutdown(&g_state);
    context_flush(&g_state);
    context_destroy(&g_state);
    scheduler_destroy(&g_state);

    unlink(SYNAPD_PID_FILE);
    closelog();

    return ret;
}
