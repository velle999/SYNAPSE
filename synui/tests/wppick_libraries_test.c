/*
 * wppick_libraries_test.c — the wallpaper picker looks in every Steam library.
 *
 * THE BUG THIS EXISTS FOR (synui 0.1.0-659): the picker scanned the Workshop
 * tree under ~/.local/share/Steam and nowhere else. Steam's "Move install
 * folder" takes Wallpaper Engine's Workshop content to another library folder
 * and leaves nothing behind, so moving it to another drive emptied the picker
 * of every subscription. No error either: "no Workshop tree" is the normal
 * state of a machine without Wallpaper Engine.
 *
 * The script's half — the engine that has to resolve the id the picker hands it
 * — is wpengine_libraries.sh. Both lay out the same folders, because the two
 * have to agree about what an id means.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 * https://github.com/velle999/SYNAPSE
 */

#define _GNU_SOURCE
#include <ftw.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#include "synui.h"

static int failures;
static int checks;

#define CHECK(cond, ...) do {                                    \
        checks++;                                                \
        if (cond) {                                              \
            printf("  ok   \xe2\x80\x94 "); printf(__VA_ARGS__);  \
            printf("\n");                                        \
        } else {                                                 \
            failures++;                                          \
            printf("  FAIL \xe2\x80\x94 "); printf(__VA_ARGS__);  \
            printf("\n");                                        \
        }                                                        \
    } while (0)

/* ── The compositor, stubbed ───────────────────────────────── */

void synui_wallhaven_ipc(syn_server_t *s, const char *fn) { (void)s; (void)fn; }
void synui_spawn(const char *cmd) { (void)cmd; }

void synui_render_wppick(syn_server_t *s) { (void)s; }
void ctlpanel_child_closed(syn_server_t *s, const char *a) { (void)s; (void)a; }
void wallpaper_reload(syn_server_t *s) { (void)s; }
void wallpaper_state_save(syn_server_t *s) { (void)s; }
void wallpaper_effective(syn_config_t *c, const char *name,
                         syn_wallpaper_src_t *src, const char **path,
                         syn_wallpaper_mode_t *mode)
{
    (void)c; (void)name;
    if (src)  *src  = SYN_WP_SRC_IMAGE;
    if (path) *path = "";
    if (mode) *mode = SYN_WALLPAPER_FILL;
}
void wallpaper_output_apply(syn_config_t *c, const char *name, const char *tok,
                            int mode)
{
    (void)c; (void)name; (void)tok; (void)mode;
}
void wallpaper_output_clear(syn_config_t *c, const char *name)
{
    (void)c; (void)name;
}
syn_wp_output_t *wallpaper_output_entry(syn_config_t *c, const char *name,
                                        bool create)
{
    (void)c; (void)name; (void)create;
    return NULL;
}
void wlr_output_schedule_frame(struct wlr_output *o) { (void)o; }
struct wl_event_loop *wl_display_get_event_loop(struct wl_display *d)
{
    (void)d; return NULL;
}
struct wl_event_source *wl_event_loop_add_timer(struct wl_event_loop *loop,
                                                int (*fn)(void *), void *data)
{
    (void)loop; (void)fn; (void)data; return NULL;
}
int wl_event_source_timer_update(struct wl_event_source *src, int ms)
{
    (void)src; (void)ms; return 0;
}
void syn_utf8_copy(char *dst, size_t n, const char *src)
{
    snprintf(dst, n, "%s", src ? src : "");
}

/* ── Fixture ───────────────────────────────────────────────── */

#define WE "steamapps/workshop/content/431960"

static char tmp[] = "/tmp/wppick_libraries.XXXXXX";
static char mainlib[256], moved[256];
static syn_server_t srv;

static int rm_one(const char *p, const struct stat *st, int flag, struct FTW *w)
{
    (void)st; (void)flag; (void)w;
    return remove(p);
}
static void cleanup(void) { nftw(tmp, rm_one, 16, FTW_DEPTH | FTW_PHYS); }

/* Write a file, making the directories above it. */
static void put(const char *path, const char *text)
{
    char p[512];
    snprintf(p, sizeof(p), "%s", path);
    for (char *c = p + 1; *c; c++)
        if (*c == '/') { *c = '\0'; mkdir(p, 0755); *c = '/'; }
    FILE *f = fopen(p, "w");
    if (!f) { perror(p); exit(1); }
    fputs(text, f);
    fclose(f);
}

static void wallpaper(const char *lib, const char *id, const char *json)
{
    char p[512];
    snprintf(p, sizeof(p), "%s/" WE "/%s/project.json", lib, id);
    put(p, json);
}

/* Steam's own list. "1" is on a drive that is not mounted and is LABELLED
 * "path"; "2" has a quote and a backslash in it, escaped as Steam does. */
static void library_list(const char *rel)
{
    char p[512], text[2048];
    snprintf(p, sizeof(p), "%s/%s", mainlib, rel);
    snprintf(text, sizeof(text),
        "\"libraryfolders\"\n{\n"
        "\t\"0\"\n\t{\n\t\t\"path\"\t\t\"%s\"\n\t\t\"label\"\t\t\"\"\n"
        "\t\t\"apps\"\n\t\t{\n\t\t\t\"228980\"\t\t\"369877462\"\n\t\t}\n\t}\n"
        "\t\"1\"\n\t{\n\t\t\"label\"\t\t\"path\"\n"
        "\t\t\"path\"\t\t\"%s/not mounted\"\n\t}\n"
        "\t\"2\"\n\t{\n\t\t\"path\"\t\t\"%s/fast drive/a\\\"b\\\\c\"\n"
        "\t\t\"apps\"\n\t\t{\n\t\t\t\"431960\"\t\t\"1231658591\"\n\t\t}\n\t}\n"
        "}\n", mainlib, tmp, tmp);
    put(p, text);
}

/* Open the picker, and answer with the row for `id` (or -1). */
static int row_of(const char *id)
{
    memset(&srv, 0, sizeof(srv));
    wl_list_init(&srv.outputs);
    wppick_show(&srv);
    for (int i = 0; i < srv.wppick.we_count; i++)
        if (strcmp(srv.wppick.we[i].id, id) == 0) return i;
    return -1;
}

int main(void)
{
    printf("wppick_libraries_test\n");
    if (!mkdtemp(tmp)) { perror("mkdtemp"); return 1; }
    atexit(cleanup);

    char sysroot[256], want[512];
    snprintf(mainlib, sizeof(mainlib), "%s/home/.local/share/Steam", tmp);
    snprintf(moved,   sizeof(moved),   "%s/fast drive/a\"b\\c", tmp);
    snprintf(sysroot, sizeof(sysroot), "%s/sysroot", tmp);
    snprintf(want,    sizeof(want),    "%s/home", tmp);
    setenv("HOME", want, 1);
    setenv("SYNUI_WPENGINE_SYSROOT", sysroot, 1);

    /* ── Moved to another library ───────────────────────────── */
    wallpaper(moved, "800000001",
              "{\"type\":\"scene\",\"title\":\"moved scene\","
              "\"preview\":\"preview.jpg\"}");
    wallpaper(moved, "800000002",
              "{\"title\":\"moved preset\",\"dependency\":\"800000001\","
              "\"preset\":{\"a\":\"1\"}}");
    library_list("steamapps/libraryfolders.vdf");

    int r = row_of("800000001");
    CHECK(r >= 0, "a wallpaper in another library folder has a row");
    CHECK(srv.wppick.we_count == 2, "and there are two rows (got %d)",
          srv.wppick.we_count);
    snprintf(want, sizeof(want), "%s/" WE "/800000001/preview.jpg", moved);
    CHECK(r >= 0 && strcmp(srv.wppick.we[r].preview, want) == 0,
          "its preview is the picture in that folder");
    r = row_of("800000002");
    CHECK(r >= 0 && srv.wppick.we[r].renderable,
          "a preset there finds its base wallpaper and can be picked");

    /* ── The main library still comes first ─────────────────── */
    wallpaper(mainlib, "800000001", "{\"type\":\"scene\",\"title\":\"main scene\"}");
    r = row_of("800000001");
    CHECK(r >= 0 && strcmp(srv.wppick.we[r].title, "main scene") == 0,
          "an id in both is the main library's");
    CHECK(srv.wppick.we_count == 2, "and is listed once (%d rows)",
          srv.wppick.we_count);

    /* ── Only config/ has the list ──────────────────────────── */
    snprintf(want, sizeof(want), "%s/steamapps/libraryfolders.vdf", mainlib);
    remove(want);
    r = row_of("800000002");
    CHECK(r < 0 && srv.wppick.we_count == 1,
          "without a list only the main library is searched (%d row)",
          srv.wppick.we_count);
    library_list("config/libraryfolders.vdf");
    CHECK(row_of("800000002") >= 0, "Steam's copy of the list in config/ does as well");

    printf("%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
