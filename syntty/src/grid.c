/* grid.c — the cell grid, the interned style table, and the scrollback.
 *
 * Every change the VT layer makes to the screen goes through this file. That
 * is a deliberate choke point: the cursor must stay inside the grid, the
 * scroll region must be honoured, and rows leaving the top must reach the
 * scrollback. Those three invariants held at one place are three invariants;
 * re-derived at every call site in vt.c they are forty chances to be wrong,
 * and the failure is a corrupted screen an hour later with nothing to point at.
 *
 * ── Rows are pointers, and scrolling moves the pointers ────────────────────
 *
 * Scrolling a 200x50 screen by one line moves 50 pointers, not 10,000 cells.
 * This is the difference between a terminal that keeps up with a build log and
 * one that does not, and it costs nothing but remembering that a row's cells
 * are owned by the row and not by the screen array.
 *
 * ── The scrollback is trimmed, the screen is not ───────────────────────────
 *
 * A live row is always `cols` wide because the cursor can be put anywhere on
 * it. A row that has scrolled off cannot be written to again, so it is
 * reallocated down to the last non-blank cell before being stored. Terminal
 * output is mostly short lines: on a real build log this is a 3–5x saving on
 * the structure there are ten thousand of, and the live screen is unaffected.
 *
 * SynapseOS Project — GPL-2.0-or-later
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "syntty.h"

#include <stdlib.h>
#include <string.h>

/* ── character width ────────────────────────────────────────────────────────
 *
 * NOT wcwidth(). wcwidth's answer depends on the locale the process happens to
 * be started in, which would make the golden-output tests pass or fail
 * according to an environment variable — the exact class of test that is worse
 * than no test. A compact table is deterministic everywhere, which is what a
 * parser's test suite needs.
 */
typedef struct { uint32_t lo, hi; } range_t;

static const range_t zero_width[] = {
	{ 0x0300, 0x036F }, { 0x0483, 0x0489 }, { 0x0591, 0x05BD },
	{ 0x0610, 0x061A }, { 0x064B, 0x065F }, { 0x0670, 0x0670 },
	{ 0x06D6, 0x06DC }, { 0x0700, 0x070F }, { 0x0711, 0x0711 },
	{ 0x0730, 0x074A }, { 0x07A6, 0x07B0 }, { 0x0900, 0x0902 },
	{ 0x093C, 0x093C }, { 0x0941, 0x0948 }, { 0x1AB0, 0x1AFF },
	{ 0x1DC0, 0x1DFF }, { 0x200B, 0x200F }, { 0x20D0, 0x20F0 },
	{ 0xFE00, 0xFE0F }, { 0xFE20, 0xFE2F }, { 0xE0100, 0xE01EF },
};

static const range_t wide[] = {
	{ 0x1100, 0x115F }, { 0x2E80, 0x303E }, { 0x3041, 0x33FF },
	{ 0x3400, 0x4DBF }, { 0x4E00, 0x9FFF }, { 0xA000, 0xA4CF },
	{ 0xAC00, 0xD7A3 }, { 0xF900, 0xFAFF }, { 0xFE10, 0xFE19 },
	{ 0xFE30, 0xFE6F }, { 0xFF00, 0xFF60 }, { 0xFFE0, 0xFFE6 },
	{ 0x1F300, 0x1F64F }, { 0x1F900, 0x1F9FF },
	{ 0x20000, 0x2FFFD }, { 0x30000, 0x3FFFD },
};

static bool in_ranges(uint32_t cp, const range_t *r, size_t n)
{
	size_t lo = 0, hi = n;
	while (lo < hi) {
		size_t mid = (lo + hi) / 2;
		if (cp < r[mid].lo)      hi = mid;
		else if (cp > r[mid].hi) lo = mid + 1;
		else                     return true;
	}
	return false;
}

int st_char_width(uint32_t cp)
{
	if (cp == 0)
		return 0;
	if (in_ranges(cp, zero_width, sizeof zero_width / sizeof *zero_width))
		return 0;
	if (in_ranges(cp, wide, sizeof wide / sizeof *wide))
		return 2;
	return 1;
}

/* ── style interning ────────────────────────────────────────────────────── */

static uint32_t style_hash(const st_style_t *s)
{
	/* FNV-1a over the twelve bytes. The struct is padded explicitly and
	 * memset before use, so hashing it whole is safe — hashing a struct with
	 * uninitialised padding is the classic way to get two identical styles
	 * with different hashes. */
	const uint8_t *p = (const uint8_t *)s;
	uint32_t h = 2166136261u;
	for (size_t i = 0; i < sizeof *s; i++) {
		h ^= p[i];
		h *= 16777619u;
	}
	return h;
}

/* ── the style table: grown, and collected ──────────────────────────────────
 *
 * ⛔ UNTIL 0.1.0-46 THE HASH WAS 1024 SLOTS FOREVER, AND NOTHING WAS FREED.
 * Styles were interned for the life of the grid and the table never grew, so
 * once a window had shown ~1023 distinct styles — one `lolcat`, one true-colour
 * image, one gradient — every NEW style scanned all 1024 slots, found no room,
 * and came back as index 0: the DEFAULT colour. For the rest of that window's
 * life, every colour not already seen was drawn as plain text, and clearing
 * the screen changed nothing. It was slow as well: 3.1 MB with a fresh RGB
 * colour per line took 268 ms against 33 ms when styles repeat.
 *
 * When an insert finds the table at its limit (half the slots — linear
 * probing stays short below that load):
 *
 *   COLLECT, if one is paid for (style_collect_due). Mark every index that
 *   something can still hold — every cell of the screen, of the alternate
 *   screen and of the scrollback, plus the current style and the one saved
 *   across 1049 — compact the survivors to the front IN ORDER (so index 0
 *   stays the default), rewrite every cell through the remap, and rehash.
 *   Nothing outside the grid holds an index: the renderer resolves
 *   cell->style at draw time, the parser's saved cursor keeps a STYLE (not an
 *   index), and pooled row buffers are zeroed when reused. A remapped cell
 *   draws exactly what it drew, so no row needs repainting.
 *
 *   GROW, if more than half the limit is still live after collecting, or if
 *   no collection is due yet. Growing is cheap — the whole table at its
 *   largest is 1.3 MB — and a collection costs one read of every cell.
 *
 * The CEILING is 65535 styles: indices are uint16 and 0xFFFF marks an empty
 * slot. Reaching it needs that many distinct styles still in the window, and
 * a scrollback of true-colour image art has them — 160 columns of it is 160
 * new styles a line. There, a collection also GIVES UP the styles whose
 * newest use is oldest, until a quarter of the table is free: their cells,
 * all in the far end of the scrollback, become the default colour, and new
 * output keeps its own. Measured on 3,000 lines of 160 distinct backgrounds:
 *
 *   free only what is unused   125 of 6,400 screen cells right
 *   give up the oldest         6,400 of 6,400
 *
 * because with every slot held by old history the only styles a collection
 * could free were those the ring had just evicted, and new output came out
 * in the default colour while the history nobody was looking at kept its own.
 *
 * ⛔ AND AT THE CEILING, COLLECTING ON EVERY INSERT HANGS THE WINDOW. A version
 * of this did exactly that: with every slot live, each new style ran a full
 * collection, found nothing to free, and only then fell back — one scan of
 * every cell (1.6 million of them at 10,000 lines of 160 columns) per cell of
 * input. 12,000 lines of image art had not finished after five minutes; now
 * they take 1.3 s, against 9.4 s for the full-table version this replaced.
 * Giving up the oldest guarantees a quarter of the table per collection, and
 * where even that cannot be had — both screens alone hold the styles — the
 * window falls back to the default until style_collect_due says a
 * collection is paid for.
 */
#define ST_STYLES_MAX   0xFFFFu      /* indices 0..0xFFFE; 0xFFFF = empty */
#define ST_HASH_MIN     1024u
#define ST_HASH_MAX     131072u      /* 2 * ST_STYLES_MAX, rounded up */

static uint32_t style_limit(const st_grid_t *g)
{
	uint32_t lim = (g->hash_mask + 1) / 2;
	return lim < ST_STYLES_MAX ? lim : ST_STYLES_MAX;
}

/* Is a collection worth its cost now?
 *
 * It costs one read of every cell, so it waits until the new styles asked for
 * since the last one number 1/32 of the cells: amortised, 32 cell reads per
 * new style, whatever the scrollback size. Below the ceiling that rarely
 * decides anything — the table grows instead — but AT the ceiling it is what
 * keeps a full window responsive, and those misses are counted even when
 * they fall back to the default, so the next collection does arrive.
 *
 * An erase of the display, a switch of screens or a reset releases cells
 * wholesale, so it sets `style_released` and the next miss may collect at
 * once: after `clear`, colour comes back on the very next style rather than
 * a few thousand later. */
static bool style_collect_due(const st_grid_t *g)
{
	if (g->style_released)
		return true;
	uint64_t cells = (uint64_t)g->cols *
	                 ((uint64_t)g->rows * (g->alt ? 2u : 1u) + g->count);
	return g->style_misses >= cells / 32;
}

static void style_rehash(st_grid_t *g, uint32_t slots)
{
	free(g->hash);
	g->hash_mask = slots - 1;
	g->hash = xmalloc((size_t)slots * sizeof *g->hash);
	memset(g->hash, 0xFF, (size_t)slots * sizeof *g->hash);
	for (uint32_t i = 0; i < g->nstyles; i++) {
		uint32_t h = style_hash(&g->styles[i]) & g->hash_mask;
		while (g->hash[h] != 0xFFFF)
			h = (h + 1) & g->hash_mask;
		g->hash[h] = (uint16_t)i;
	}
}

static void style_table_init(st_grid_t *g)
{
	g->styles_cap = 64;
	g->styles = xcalloc(g->styles_cap, sizeof *g->styles);
	g->nstyles = 0;
	g->hash = NULL;
	style_rehash(g, ST_HASH_MIN);

	/* Index 0 is the default style, always. That is what lets a cleared cell
	 * be all-zero and a fresh row be a single calloc. */
	st_style_t def;
	memset(&def, 0, sizeof def);
	st_style_intern(g, &def);
}

/* Apply `fn` to every row that holds cells: the screen, the alternate screen
 * (whichever of the two is not shown), and every row of the scrollback ring. */
static void each_row(st_grid_t *g, void (*fn)(st_row_t *, void *), void *ctx)
{
	for (uint16_t y = 0; y < g->rows; y++)
		fn(&g->screen[y], ctx);
	if (g->alt)
		for (uint16_t y = 0; y < g->rows; y++)
			fn(&g->alt[y], ctx);
	for (uint32_t i = 0; i < g->count; i++)
		fn(&g->scroll[(g->head + g->limit - g->count + i) % g->limit], ctx);
}

/* Marking records, for every style, the NEWEST row that still uses it — an
 * ordinal: 1 for the oldest scrollback row, `count` for the newest, `count+1`
 * for either screen, and UINT32_MAX for what is never given up (the default,
 * the current style, the one saved across 1049). 0 means unused. */
#define STYLE_KEEP UINT32_MAX

static void mark_row(uint32_t *last, uint32_t n, const st_row_t *r, uint32_t ord)
{
	if (!r->cells)
		return;
	for (uint16_t x = 0; x < r->len; x++) {
		uint16_t s = r->cells[x].style;
		if (s < n && last[s] < ord)
			last[s] = ord;
	}
}

typedef struct { const uint16_t *remap; uint32_t n; } style_remap_t;

static void remap_row(st_row_t *r, void *ctx)
{
	const style_remap_t *m = ctx;
	if (!r->cells)
		return;
	for (uint16_t x = 0; x < r->len; x++) {
		uint16_t s = r->cells[x].style;
		r->cells[x].style = s < m->n ? m->remap[s] : 0;
	}
}

/* Free every style nothing uses — and, if more than `keep_max` would still
 * be live, give up the styles whose newest use is OLDEST until no more than
 * that are. Those were only in the far end of the scrollback, and their cells
 * there become the default colour: at the ceiling something has to lose its
 * colour, and the history nobody is looking at is the right thing to lose.
 * Neither screen is ever given up. */
static void style_collect(st_grid_t *g, uint32_t keep_max)
{
	uint32_t n = g->nstyles;
	uint32_t *last = xcalloc(n, sizeof *last);
	last[0] = STYLE_KEEP;
	if (g->cur_style < n) last[g->cur_style] = STYLE_KEEP;
	if (g->alt_style < n) last[g->alt_style] = STYLE_KEEP;
	uint32_t screens = g->count + 1;
	for (uint16_t y = 0; y < g->rows; y++)
		mark_row(last, n, &g->screen[y], screens);
	if (g->alt)
		for (uint16_t y = 0; y < g->rows; y++)
			mark_row(last, n, &g->alt[y], screens);
	for (uint32_t i = 0; i < g->count; i++)
		mark_row(last, n, &g->scroll[(g->head + g->limit - g->count + i) % g->limit], i + 1);

	/* How many are live, and — only if that is too many — the newest
	 * scrollback row at or below which a style is given up. A counting sort
	 * on the ordinals: cutting at a row boundary may give up a few more than
	 * strictly needed, never fewer than it can. */
	uint32_t live = 0;
	for (uint32_t i = 0; i < n; i++)
		live += last[i] != 0;
	uint32_t cut = 0;
	if (live > keep_max && g->count > 0) {
		uint32_t *hist = xcalloc((size_t)g->count + 1, sizeof *hist);
		for (uint32_t i = 0; i < n; i++)
			if (last[i] && last[i] <= g->count)
				hist[last[i]]++;
		uint32_t need = live - keep_max, got = 0;
		while (cut < g->count && got < need)
			got += hist[++cut];
		free(hist);
	}

	uint16_t *remap = xmalloc((size_t)n * sizeof *remap);
	uint32_t k = 0, dropped = 0;
	for (uint32_t i = 0; i < n; i++) {
		if (last[i] > cut) {
			g->styles[k] = g->styles[i];
			remap[i] = (uint16_t)k++;
		} else {
			dropped += last[i] != 0;
			remap[i] = 0;
		}
	}
	style_remap_t rm = { remap, n };
	each_row(g, remap_row, &rm);
	g->cur_style = g->cur_style < n ? remap[g->cur_style] : 0;
	g->alt_style = g->alt_style < n ? remap[g->alt_style] : 0;
	g->nstyles = k;
	g->style_collections++;
	g->styles_dropped += dropped;
	g->style_misses = 0;
	g->style_released = false;

	/* A remapped cell draws what it drew, so ordinarily nothing needs
	 * repainting. A GIVEN-UP style changes how scrollback rows look, and a
	 * window scrolled back may be showing them. */
	if (dropped)
		st_grid_dirty_all(g);

	free(remap);
	free(last);
	style_rehash(g, g->hash_mask + 1);
}

uint16_t st_style_intern(st_grid_t *g, const st_style_t *s)
{
	for (;;) {
		uint32_t slot = style_hash(s) & g->hash_mask;
		uint16_t idx;
		while ((idx = g->hash[slot]) != 0xFFFF) {
			if (!memcmp(&g->styles[idx], s, sizeof *s))
				return idx;
			slot = (slot + 1) & g->hash_mask;
		}

		/* Not interned. Room for it below the limit? */
		g->style_misses++;
		if (g->nstyles < style_limit(g)) {
			if (g->nstyles == g->styles_cap) {
				g->styles_cap *= 2;
				g->styles = xrealloc(g->styles,
				                     g->styles_cap * sizeof *g->styles);
			}
			uint16_t new_idx = (uint16_t)g->nstyles++;
			g->styles[new_idx] = *s;
			g->hash[slot] = new_idx;
			return new_idx;
		}

		/* At the limit. Each branch that changes the table starts the
		 * lookup again — the slot found above means nothing after a rehash —
		 * and the retry counts this miss again: a collection zeroes the
		 * count, and growing gives the miss back first. */
		if (g->hash_mask + 1 < ST_HASH_MAX) {
			/* Below the ceiling, growing is the cheap answer; a collection
			 * runs only when it is paid for (style_collect_due), and grows
			 * the table too if most of it is still live. */
			if (style_collect_due(g)) {
				style_collect(g, UINT32_MAX);
				if (g->nstyles > style_limit(g) / 2)
					style_rehash(g, (g->hash_mask + 1) * 2);
			} else {
				style_rehash(g, (g->hash_mask + 1) * 2);
				g->style_misses--;
			}
			continue;
		}

		/* AT the ceiling: collect, giving up the oldest scrollback's styles
		 * until a quarter is free, so new output keeps its colour. Unless
		 * the last such collection could not free a quarter — the two
		 * screens alone hold that many styles — in which case wait until
		 * one is paid for, and fall back meanwhile. */
		if (!g->style_starved || style_collect_due(g)) {
			uint32_t lim = style_limit(g);
			style_collect(g, lim - lim / 4);
			g->style_starved = g->nstyles > lim - lim / 4;
			if (g->nstyles < lim)
				continue;
		}

		/* A wrong colour, never a crash, a corrupted index or a stall.
		 * Counted, so that enough of these pays for the next collection. */
		return 0;
	}
}

const st_style_t *st_style_get(const st_grid_t *g, uint16_t idx)
{
	return idx < g->nstyles ? &g->styles[idx] : &g->styles[0];
}

/* ── rows ───────────────────────────────────────────────────────────────── */

/* ── recycling full-width rows ───────────────────────────────────────────────
 *
 * Measured, not guessed. Parsing 2.56 MB of ordinary lines, and the order the
 * two fixes landed in:
 *
 *   no newlines at all        8.5 ms   257 MB/s   the ASCII path alone
 *   newlines, no scrollback  26.3 ms    97 MB/s   + row shuffling
 *   newlines, scrollback     96.1 ms    27 MB/s   where this started
 *                            81.4 ms    31 MB/s   after this pool
 *                            44.5 ms    58 MB/s   after the watermark
 *
 * Every scrolled line was a realloc to trim the row, a free of the row the
 * ring evicted, and a calloc for the row replacing it at the bottom — three
 * allocator round trips per line of output, four hundred thousand times. The
 * screen's rows are all exactly `cols` wide and there are only ever `rows` of
 * them in flight, so they can simply be handed back and reused: a memset
 * instead of a calloc, and no free at all.
 *
 * ⚠ It was worth 15%, and the watermark on st_row_t was worth 45%. The
 * allocator was the obvious suspect and the eighty-cell backward scan hidden
 * inside row_used() was the bigger one — thirty million comparisons over a
 * build log, invisible in every profile that only counts function calls.
 */
static st_cell_t *row_alloc(st_grid_t *g, uint16_t cols)
{
	if (g->npool > 0 && g->pool_cols == cols) {
		st_cell_t *cells = g->pool[--g->npool];
		memset(cells, 0, (size_t)cols * sizeof *cells);
		return cells;
	}
	return xcalloc(cols, sizeof(st_cell_t));
}

static void row_release(st_grid_t *g, st_cell_t *cells, uint16_t len)
{
	/* Only full-width buffers go back: a trimmed scrollback row is some other
	 * size and reusing it would hand out a buffer too short for a screen row,
	 * which is the kind of bug that shows up as one corrupted line an hour
	 * later. */
	if (!cells || len != g->cols || g->cols != g->pool_cols) {
		free(cells);
		return;
	}
	if (g->npool == g->pool_cap) {
		/* Bounded: the pool only ever needs to hold what is in flight, and a
		 * pool that grows without limit is a leak wearing a hat. */
		if (g->pool_cap >= (uint32_t)g->rows + 8u) {
			free(cells);
			return;
		}
		g->pool_cap = g->pool_cap ? g->pool_cap * 2 : 8;
		g->pool = xrealloc(g->pool, g->pool_cap * sizeof *g->pool);
	}
	g->pool[g->npool++] = cells;
}

/* ── what was tried for the TRIMMED rows, and rejected ───────────────────────
 *
 * After the watermark below, one malloc/free pair per scrolled line was all
 * that was left of the scrollback's cost — about 15 ms of the 42 it takes to
 * parse 2.6 MB. Two ways to remove it were built and measured:
 *
 *   size classes of 8 cells   41.9 ms   but 820 KB per 10k lines, up from 353
 *   size classes of 2 cells   44.0 ms   353 KB, and 1.5% — inside the noise
 *
 * Neither is worth it. glibc's tcache already serves same-sized short-lived
 * allocations about as well as a hand-rolled list can, and the coarse version
 * bought 6% by spending 2.3x the scrollback memory — a bad trade for a design
 * whose headline is the memory. A ring arena would be tighter still, since
 * these rows are allocated and evicted in strict FIFO order, but on this
 * evidence the ceiling is around 15 ms and the cost is every row's cells
 * becoming a pointer into one hand-managed buffer.
 *
 * Recorded rather than deleted quietly: the next person to look at this
 * profile will see the same 15 ms and have the same idea.
 */

/* A fresh row has never been drawn, so it starts dirty. */
static st_row_t make_row(st_grid_t *g, uint16_t cols)
{
	st_row_t r;
	r.cells = row_alloc(g, cols);
	r.len = cols;
	r.hi = 0;
	r.wrapped = false;
	r.dirty = true;
	/* ⚠ AND THE MARK, WHICH WAS LEFT UNINITIALISED. Rows are returned by
	 * value from here into the screen array and into the reflow's output, so
	 * whatever was on the stack became a row's OSC 133 mark — and
	 * st_grid_find_prompt walks marks to answer Ctrl+Up. A jump that lands
	 * somewhere with no prompt on it is this. */
	r.mark = ST_MARK_NONE;
	return r;
}

static void clear_row(st_row_t *r, uint16_t cols, uint16_t style)
{
	memset(r->cells, 0, (size_t)cols * sizeof *r->cells);
	/* A cleared row holds nothing — unless the clear painted a background,
	 * in which case every cell of it is meaningful. */
	r->hi = style ? cols : 0;
	if (style) {
		/* A cleared region inherits the current background, which is how
		 * `clear` on a themed prompt paints the whole screen rather than
		 * leaving the old colour in the untouched cells. */
		for (uint16_t i = 0; i < cols; i++)
			r->cells[i].style = style;
	}
	r->wrapped = false;
	r->dirty   = true;
}

static uint16_t row_used(const st_row_t *r)
{
	uint16_t n = r->hi < r->len ? r->hi : r->len;
	while (n > 0 && r->cells[n - 1].cp == 0 && r->cells[n - 1].style == 0)
		n--;
	return n;
}

/* ── the grid ───────────────────────────────────────────────────────────── */

void st_grid_init(st_grid_t *g, uint16_t cols, uint16_t rows, uint32_t limit)
{
	memset(g, 0, sizeof *g);
	g->cols = cols ? cols : 80;
	g->rows = rows ? rows : 24;
	g->limit = limit;

	g->screen = xmalloc((size_t)g->rows * sizeof *g->screen);
	for (uint16_t y = 0; y < g->rows; y++)
		g->screen[y] = make_row(g, g->cols);

	/* The ring's SLOTS are allocated; its rows are not. Ten thousand slots is
	 * 160 KB of pointers, and the rows behind them arrive only as output
	 * scrolls off. Reserving the rows here is how a terminal spends 40 MB
	 * and 30 ms before it has shown anything. */
	g->scroll = limit ? xcalloc(limit, sizeof *g->scroll) : NULL;
	g->pool_cols = g->cols;

	style_table_init(g);
	g->top = 0;
	g->bot = (uint16_t)(g->rows - 1);
	g->autowrap = true;
	g->cursor_visible = true;
}

void st_grid_free(st_grid_t *g)
{
	for (uint16_t y = 0; y < g->rows; y++)
		free(g->screen[y].cells);
	free(g->screen);
	for (uint32_t i = 0; i < g->count; i++) {
		uint32_t idx = (g->head + g->limit - g->count + i) % g->limit;
		free(g->scroll[idx].cells);
	}
	free(g->scroll);
	for (uint32_t i = 0; i < g->npool; i++)
		free(g->pool[i]);
	free(g->pool);
	free(g->styles);
	free(g->hash);

	/* ⚠ BEFORE THE memset, which is where this was not. The alternate screen
	 * is the one not currently shown, and `g->rows` is what says how many rows
	 * it has — zero the struct first and both the pointer and the count are
	 * gone, so the loop never runs and the whole screen leaks. It read as
	 * correct code sitting in the wrong place, and only the sanitiser noticed. */
	if (g->alt) {
		for (uint16_t y = 0; y < g->rows; y++)
			free(g->alt[y].cells);
		free(g->alt);
	}

	memset(g, 0, sizeof *g);
}

size_t st_grid_bytes(const st_grid_t *g)
{
	size_t n = sizeof *g;
	n += (size_t)g->rows * sizeof *g->screen;
	for (uint16_t y = 0; y < g->rows; y++)
		n += (size_t)g->screen[y].len * sizeof(st_cell_t);
	n += (size_t)g->limit * sizeof *g->scroll;
	for (uint32_t i = 0; i < g->count; i++) {
		uint32_t idx = (g->head + g->limit - g->count + i) % g->limit;
		n += (size_t)g->scroll[idx].len * sizeof(st_cell_t);
	}
	n += (size_t)g->styles_cap * sizeof *g->styles;
	n += ((size_t)g->hash_mask + 1) * sizeof *g->hash;
	return n;
}

/* A row leaving the top of the screen. Trimmed to its used width on the way
 * in — see the file header. */
static void push_scrollback(st_grid_t *g, st_row_t *r)
{
	if (g->limit == 0) {
		free(r->cells);
		r->cells = NULL;
		return;
	}
	uint16_t used = row_used(r);
	if (used == 0) {
		row_release(g, r->cells, r->len);
		r->cells = NULL;
	} else if (used < r->len) {
		/* Copy out and hand the full-width buffer BACK, rather than
		 * realloc'ing it down. A shrink keeps the big block out of
		 * circulation and forces the row replacing it at the bottom of the
		 * screen to be allocated fresh; this way the screen's rows cycle
		 * between the screen and the pool and never touch the allocator at
		 * all, and only the small trimmed copy is new. */
		st_cell_t *small = xmalloc((size_t)used * sizeof(st_cell_t));
		memcpy(small, r->cells, (size_t)used * sizeof(st_cell_t));
		row_release(g, r->cells, r->len);
		r->cells = small;
	}
	r->len = used;

	if (g->count == g->limit) {
		uint32_t oldest = (g->head + g->limit - g->count) % g->limit;
		free(g->scroll[oldest].cells);
		g->count--;
	}
	g->scroll[g->head] = *r;
	g->head = (g->head + 1) % g->limit;
	g->count++;
	/* ⚠ NOT the same number as `count`, which stops growing the moment the
	 * ring is full. This one never does, and it is what gives a line an
	 * address that survives the scrollback wrapping around underneath it. */
	g->scrolled++;
	r->cells = NULL;
}

/* ── damage ─────────────────────────────────────────────────────────────────
 *
 * Rows are moved by shuffling st_row_t structs, so a row's dirty flag travels
 * with its CONTENT — which is not what matters. What matters is its POSITION
 * on screen: a scroll leaves every row of the region showing something
 * different from what it showed before, whether or not its cells changed. So
 * anything that moves rows marks the whole region it touched.
 *
 * Over-marking costs one repaint. Under-marking leaves stale pixels that look
 * like memory corruption, so the bias here is deliberate and one-directional. */
static void dirty_range(st_grid_t *g, int from, int to)
{
	if (from < 0) from = 0;
	if (to >= g->rows) to = g->rows - 1;
	for (int y = from; y <= to; y++)
		g->screen[y].dirty = true;
}

/* ── addressing a line that is no longer on the screen ──────────────────────
 *
 * Every row this program has ever shown has an absolute line number: the top of
 * the live screen is line `scrolled`, the row above it is `scrolled - 1`, and
 * those numbers do not change when the screen scrolls or when the scrollback
 * ring wraps around. Screen rows are a VIEW of that sequence.
 *
 * ⚠ THIS IS THE ONE TRANSLATOR. st_grid_view_row is a wrapper over it — the
 * viewport still does not leak into the parser, and there is still exactly one
 * piece of code that knows how the ring is wound. */
static const st_row_t *row_at_line(const st_grid_t *g, int64_t line)
{
	int64_t rel = line - (int64_t)g->scrolled;   /* 0 = top of the live screen */
	if (rel >= 0)
		return rel < g->rows ? &g->screen[rel] : NULL;

	int64_t back = -rel;                          /* 1 = the newest history row */
	if (back > (int64_t)g->count || g->limit == 0)
		return NULL;                              /* older than anything kept */
	uint32_t idx = (uint32_t)((g->head + g->limit - (uint32_t)back) % g->limit);
	return &g->scroll[idx];
}

int64_t st_grid_abs_line(const st_grid_t *g, int row)
{
	return (int64_t)g->scrolled + row - (int64_t)g->view;
}

/* The visible row an absolute line is on. May be outside the window in either
 * direction, and callers are expected to cope: a selection whose far end has
 * scrolled off is still a selection. */
int st_grid_row_of(const st_grid_t *g, int64_t line)
{
	int64_t row = line - (int64_t)g->scrolled + (int64_t)g->view;
	if (row < -1)          return -1;
	if (row > g->rows)     return g->rows;
	return (int)row;
}

/* ── selected text ──────────────────────────────────────────────────────────
 *
 * The text between two cells, in reading order, as UTF-8.
 *
 * ⚠ A SOFT WRAP IS NOT A NEWLINE. When a long line ran past the right edge the
 * terminal broke it across two rows, but it is ONE line and the person who
 * copies it wants one line — paste it into a shell and a newline in the middle
 * runs half a command. The row's `wrapped` flag is what distinguishes the
 * break the terminal invented from the newline the program actually sent, and
 * it is the whole reason that flag is kept.
 *
 * Trailing blanks are trimmed per line, because the cells to the right of the
 * text are padding rather than spaces anybody typed.
 *
 * Coordinates here are ABSOLUTE LINES — see st_grid_abs_line. The view-coordinate
 * form below converts and calls this, so there is one implementation of what a
 * copy contains rather than two that can disagree. */
static char *sel_text_lines(const st_grid_t *g, int64_t r0, int c0,
                            int64_t r1, int c1)
{
	/* Normalise: the person may have dragged upwards or right-to-left. */
	if (r1 < r0 || (r1 == r0 && c1 < c0)) {
		int64_t tl = r0; r0 = r1; r1 = tl;
		int     tc = c0; c0 = c1; c1 = tc;
	}
	if (r1 < r0)
		return xstrdup("");

	size_t cap = 256, len = 0;
	char *out = xmalloc(cap);

	for (int64_t y = r0; y <= r1; y++) {
		const st_row_t *row = row_at_line(g, y);
		if (!row)
			continue;

		int from = (y == r0) ? c0 : 0;
		int to   = (y == r1) ? c1 : g->cols - 1;
		if (from < 0) from = 0;
		if (to >= row->len) to = row->len - 1;

		/* Trim the padding on the right of this line's selected span. */
		int last = from - 1;
		for (int x = from; x <= to; x++)
			if (row->cells[x].cp != 0 && row->cells[x].cp != ' ')
				last = x;

		for (int x = from; x <= last; x++) {
			uint32_t cp = row->cells[x].cp;
			if (row->cells[x].width == 0 && cp == 0)
				continue;             /* the tail of a wide glyph */
			if (cp == 0)
				cp = ' ';

			/* UTF-8, four bytes at most, plus room for a newline. */
			if (len + 8 > cap) {
				cap *= 2;
				out = xrealloc(out, cap);
			}
			if (cp < 0x80) {
				out[len++] = (char)cp;
			} else if (cp < 0x800) {
				out[len++] = (char)(0xC0 | cp >> 6);
				out[len++] = (char)(0x80 | (cp & 0x3F));
			} else if (cp < 0x10000) {
				out[len++] = (char)(0xE0 | cp >> 12);
				out[len++] = (char)(0x80 | (cp >> 6 & 0x3F));
				out[len++] = (char)(0x80 | (cp & 0x3F));
			} else {
				out[len++] = (char)(0xF0 | cp >> 18);
				out[len++] = (char)(0x80 | (cp >> 12 & 0x3F));
				out[len++] = (char)(0x80 | (cp >> 6 & 0x3F));
				out[len++] = (char)(0x80 | (cp & 0x3F));
			}
		}

		/* ⚠ Only where the terminal did NOT invent the break. */
		if (y < r1 && !row->wrapped) {
			if (len + 2 > cap) {
				cap *= 2;
				out = xrealloc(out, cap);
			}
			out[len++] = '\n';
		}
	}

	if (len + 1 > cap)
		out = xrealloc(out, len + 1);
	out[len] = '\0';
	return out;
}

/* The same, addressed the way a caller with a screen in front of it thinks —
 * by the rows it can see. `dump --select` and the test suite use this. */
char *st_grid_selection_text(const st_grid_t *g, int c0, int r0, int c1, int r1)
{
	if (r0 < 0) r0 = 0;
	if (r1 < 0) r1 = 0;
	if (r0 >= g->rows) r0 = g->rows - 1;
	if (r1 >= g->rows) r1 = g->rows - 1;
	return sel_text_lines(g, st_grid_abs_line(g, r0), c0,
	                      st_grid_abs_line(g, r1), c1);
}

/* ── selecting with the pointer ─────────────────────────────────────────────
 *
 * ⚠ THE ENDS ARE ABSOLUTE LINES, NOT SCREEN ROWS, and that is the whole reason
 * this state is on the grid rather than in the window. Somebody highlights a
 * filename in a build's output; the build keeps printing; the filename moves up
 * the screen. A selection stored as "row 12, columns 4 to 27" stays lit on rows
 * 12 while entirely different text scrolls through them, and what a copy then
 * produces has nothing to do with what is highlighted.
 *
 * What is NOT here, deliberately: dragging past the top of the window does not
 * scroll the view. The selection can be extended over history by scrolling
 * first with Shift+PageUp and then dragging, and auto-scroll is a timer plus a
 * rate curve that nobody has measured yet. Copying works over rows that have
 * since scrolled out — the ends are absolute and row_at_line reaches into the
 * scrollback — so the limitation is reaching them with the pointer, not
 * remembering them. */

/* The characters a double-click treats as part of one word.
 *
 * Alphanumerics and underscore, plus the punctuation that occurs INSIDE paths,
 * URLs and flags — which is the point of the feature: double-clicking
 * /usr/lib/libfoo.so.1 or https://host/path?a=b must select the whole thing,
 * and a set of "letters and digits" gives back `so` or `host`. Anything
 * non-ASCII counts, because this cannot know which scripts have word breaks. */
static bool word_char(uint32_t cp)
{
	if (cp >= 0x80)
		return true;
	if ((cp >= 'a' && cp <= 'z') || (cp >= 'A' && cp <= 'Z')
	    || (cp >= '0' && cp <= '9'))
		return true;
	switch (cp) {
	case '_': case '-': case '.': case '/': case '~': case '?':
	case '&': case '=': case '%': case '+': case '#': case '@':
	case ':': case ',':
		return true;
	default:
		return false;
	}
}

static uint32_t cell_cp(const st_row_t *row, int col)
{
	if (!row || col < 0 || col >= row->len)
		return 0;
	return row->cells[col].cp;
}

/* Widen one end of the selection to a whole word or a whole line. Derived on
 * every query rather than resolved at the click, so a double-click that turns
 * into a drag keeps snapping word by word. */
static void expand(const st_grid_t *g, uint8_t mode, int64_t line,
                   int *from, int *to)
{
	if (mode == ST_SEL_LINE) {
		*from = 0;
		*to   = g->cols - 1;
		return;
	}
	if (mode != ST_SEL_WORD)
		return;

	const st_row_t *row = row_at_line(g, line);
	if (!row)
		return;
	/* A click on whitespace selects that run of whitespace, not the word
	 * beside it — otherwise a double-click in the gap between two words picks
	 * one of them, apparently at random. */
	bool want = word_char(cell_cp(row, *from));
	while (*from > 0 && word_char(cell_cp(row, *from - 1)) == want)
		(*from)--;
	while (*to < g->cols - 1 && word_char(cell_cp(row, *to + 1)) == want)
		(*to)++;
}

/* The selection in reading order, with the mode's expansion applied. */
static bool sel_ordered(const st_grid_t *g, int64_t *l0, int *c0,
                        int64_t *l1, int *c1)
{
	const st_sel_t *s = &g->sel;
	if (!s->active)
		return false;

	*l0 = s->a_line; *c0 = s->a_col;
	*l1 = s->b_line; *c1 = s->b_col;
	if (*l1 < *l0 || (*l1 == *l0 && *c1 < *c0)) {
		int64_t tl = *l0; *l0 = *l1; *l1 = tl;
		int     tc = *c0; *c0 = *c1; *c1 = tc;
	}

	if (s->mode != ST_SEL_CHAR) {
		int lo = *c0, hi = *c0;
		expand(g, s->mode, *l0, &lo, &hi);
		*c0 = lo;
		lo = *c1; hi = *c1;
		expand(g, s->mode, *l1, &lo, &hi);
		*c1 = hi;
	}
	return true;
}

/* Repaint what the selection covered, what it covers now, or both. Called
 * before and after every change: a highlight that is removed without being
 * repainted stays on the screen, and one that is added without being repainted
 * is invisible until something else happens to dirty that row. */
static void sel_dirty(st_grid_t *g)
{
	int64_t l0, l1;
	int c0, c1;
	if (!sel_ordered(g, &l0, &c0, &l1, &c1))
		return;
	dirty_range(g, st_grid_row_of(g, l0), st_grid_row_of(g, l1));
}

void st_sel_start(st_grid_t *g, int col, int row, int mode)
{
	sel_dirty(g);
	if (col < 0) col = 0;
	if (col >= g->cols) col = g->cols - 1;

	g->sel.active = true;
	g->sel.mode   = (uint8_t)mode;
	g->sel.a_line = g->sel.b_line = st_grid_abs_line(g, row);
	g->sel.a_col  = g->sel.b_col  = col;
	sel_dirty(g);
}

void st_sel_extend(st_grid_t *g, int col, int row)
{
	if (!g->sel.active)
		return;
	if (col < 0) col = 0;
	if (col >= g->cols) col = g->cols - 1;

	int64_t line = st_grid_abs_line(g, row);
	if (line == g->sel.b_line && col == g->sel.b_col)
		return;
	sel_dirty(g);
	g->sel.b_line = line;
	g->sel.b_col  = col;
	sel_dirty(g);
}

void st_sel_clear(st_grid_t *g)
{
	if (!g->sel.active)
		return;
	sel_dirty(g);
	g->sel.active = false;
}

bool st_sel_active(const st_grid_t *g) { return g->sel.active; }

bool st_sel_row_span(const st_grid_t *g, int row, int *from, int *to)
{
	int64_t l0, l1;
	int c0, c1;
	if (!sel_ordered(g, &l0, &c0, &l1, &c1))
		return false;

	int64_t line = st_grid_abs_line(g, row);
	if (line < l0 || line > l1)
		return false;

	*from = (line == l0) ? c0 : 0;
	*to   = (line == l1) ? c1 : g->cols - 1;
	return *from <= *to;
}

char *st_sel_text(const st_grid_t *g)
{
	int64_t l0, l1;
	int c0, c1;
	if (!sel_ordered(g, &l0, &c0, &l1, &c1))
		return NULL;      /* ⚠ not "", which is what a blank line copies */
	return sel_text_lines(g, l0, c0, l1, c1);
}

/* ── the alternate screen ───────────────────────────────────────────────────
 *
 * A second screen, swapped in whole. Every full-screen program uses it — vim,
 * less, htop, man — so that quitting leaves the shell session exactly as it
 * was.
 *
 * ⚠ THE SCROLLBACK IS NOT FED WHILE IT IS SHOWING, which is the whole reason
 * it exists. st_scroll_up checks `on_alt`: without that, ten minutes in an
 * editor fills the history with fragments of its redraws and the commands the
 * person actually ran are gone. The symptom reads as "the scrollback is
 * broken", not as "the alternate screen is missing", which is why this is
 * worth a paragraph.
 *
 * Allocated LAZILY. A session that never opens a full-screen program never
 * pays for a second screen, and most of the startup budget this project is
 * built around is spent on exactly this kind of "just in case". */
void st_grid_alt_screen(st_grid_t *g, bool enable, bool save_cursor)
{
	if (enable == g->on_alt)
		return;

	if (!g->alt) {
		g->alt = xcalloc(g->rows, sizeof *g->alt);
		for (uint16_t y = 0; y < g->rows; y++)
			g->alt[y] = make_row(g, g->cols);
	}

	g->style_released = true;   /* see style_collect_due() */
	if (enable && save_cursor) {
		g->alt_cx = g->cx;
		g->alt_cy = g->cy;
		g->alt_style = g->cur_style;
		g->alt_wrap = g->wrap_next;
	}

	/* A pointer swap, not a copy: `alt` always holds whichever screen is not
	 * being shown. */
	st_row_t *tmp = g->screen;
	g->screen = g->alt;
	g->alt = tmp;
	g->on_alt = enable;

	if (enable) {
		/* Entering: the program expects a blank screen to draw on, and
		 * expects it blank EVERY time — a second `vim` that opened onto the
		 * first one's leftovers would be a memorable bug. */
		for (uint16_t y = 0; y < g->rows; y++)
			clear_row(&g->screen[y], g->cols, 0);
		st_move_to(g, 0, 0);
	} else if (save_cursor) {
		g->cx = g->alt_cx < g->cols ? g->alt_cx : 0;
		g->cy = g->alt_cy < g->rows ? g->alt_cy : 0;
		g->cur_style = g->alt_style;
		/* ⛔ AND THE PENDING WRAP, WHICH UNTIL 0.1.0-47 WAS NOT TOUCHED. The
		 * cursor came back by assignment, so `wrap_next` stayed whatever the
		 * FULL-SCREEN PROGRAM left it: a program whose last write ended on
		 * the last column made the shell's next character wrap to the row
		 * below the restored cursor. And a wrap pending when the program
		 * started was lost the other way — the next character overwrote the
		 * last column. The pending wrap is part of the saved cursor (xterm's
		 * CursorRestore sets do_wrap from it; foot measures the same), so it
		 * comes back with it — and only at the last column, the one place a
		 * wrap can be pending, in case the saved column no longer is. */
		g->wrap_next = g->alt_wrap && g->cx == g->cols - 1;
	}

	/* The whole surface is different now — including anything that was
	 * highlighted on it, which was highlighted on the OTHER screen. */
	g->view = 0;
	g->sel.active = false;
	st_grid_dirty_all(g);
}

/* ── the scrollback viewport ────────────────────────────────────────────────
 *
 * The scrollback is a ring of `count` rows, oldest first once unwound. With a
 * view offset of N, screen line 0 shows the row N lines above the live screen's
 * line 0 — so lines below N come from the live screen, shifted down, and lines
 * above it come from history.
 *
 * ⚠ The offset is bounded by what is actually KEPT, not by what has ever been
 * written: scrolling back further than the scrollback goes must stop, not wrap
 * around to something arbitrary. */
const st_row_t *st_grid_view_row(const st_grid_t *g, int y)
{
	if (y < 0 || y >= g->rows)
		return NULL;
	return row_at_line(g, st_grid_abs_line(g, y));
}

bool st_grid_view_scroll(st_grid_t *g, int delta)
{
	long v = (long)g->view + delta;
	if (v < 0)
		v = 0;
	if (v > (long)g->count)
		v = (long)g->count;
	if ((uint32_t)v == g->view)
		return false;
	g->view = (uint32_t)v;
	st_grid_dirty_all(g);
	return true;
}

bool st_grid_view_reset(st_grid_t *g)
{
	if (g->view == 0)
		return false;
	g->view = 0;
	st_grid_dirty_all(g);
	return true;
}

/* Walk outward from where we are looking until a row carrying a prompt mark
 * turns up, and return the offset that puts it at the TOP of the window —
 * which is what "jump to the previous prompt" has to mean, or the thing jumped
 * to is off the bottom of the screen. */
long st_grid_find_prompt(const st_grid_t *g, int dir)
{
	long limit = (long)g->count + g->rows;
	for (long off = (long)g->view + dir; off >= 0 && off <= limit; off += dir) {
		/* The row that would be at the top of the window at this offset. */
		long want = -off;
		const st_row_t *r;
		if (want >= 0)
			r = &g->screen[0];
		else {
			long back = off;
			if (back > (long)g->count)
				break;
			if (back == 0)
				r = &g->screen[0];
			else {
				uint32_t idx = (g->head + g->limit - (uint32_t)back) % g->limit;
				r = &g->scroll[idx];
			}
		}
		if (r && r->mark == ST_MARK_PROMPT)
			return off;
		if (dir < 0 && off == 0)
			break;
	}
	return -1;
}

bool st_grid_row_dirty(const st_grid_t *g, int row)
{
	return row >= 0 && row < g->rows && g->screen[row].dirty;
}

void st_grid_clear_dirty(st_grid_t *g)
{
	for (int y = 0; y < g->rows; y++)
		g->screen[y].dirty = false;
}

void st_grid_dirty_all(st_grid_t *g)
{
	dirty_range(g, 0, g->rows - 1);
}

void st_scroll_up(st_grid_t *g, int n)
{
	dirty_range(g, g->top, g->bot);
	if (n <= 0)
		return;
	int span = g->bot - g->top + 1;
	if (n > span)
		n = span;

	for (int i = 0; i < n; i++) {
		st_row_t going = g->screen[g->top];
		/* Only the top of the SCREEN feeds the scrollback. A program that
		 * set a scroll region is managing a pane — its discarded lines are
		 * not history, and putting them in the scrollback is how a full
		 * screen application fills it with garbage.
		 *
		 * ⚠ And NOTHING from the alternate screen does, which is the entire
		 * reason that screen exists: an editor's redraws are not history
		 * either. Miss this and ten minutes in vim erases the commands the
		 * person actually ran — read as "the scrollback is broken". */
		if (g->top == 0 && !g->on_alt)
			push_scrollback(g, &going);
		else
			row_release(g, going.cells, going.len);

		memmove(&g->screen[g->top], &g->screen[g->top + 1],
		        (size_t)(g->bot - g->top) * sizeof *g->screen);
		g->screen[g->bot] = make_row(g, g->cols);
		if (g->cur_style)
			clear_row(&g->screen[g->bot], g->cols, g->cur_style);
	}
}

void st_scroll_down(st_grid_t *g, int n)
{
	dirty_range(g, g->top, g->bot);
	if (n <= 0)
		return;
	int span = g->bot - g->top + 1;
	if (n > span)
		n = span;

	for (int i = 0; i < n; i++) {
		row_release(g, g->screen[g->bot].cells, g->screen[g->bot].len);
		memmove(&g->screen[g->top + 1], &g->screen[g->top],
		        (size_t)(g->bot - g->top) * sizeof *g->screen);
		g->screen[g->top] = make_row(g, g->cols);
		if (g->cur_style)
			clear_row(&g->screen[g->top], g->cols, g->cur_style);
	}
}

void st_set_region(st_grid_t *g, int top, int bot)
{
	if (top < 0) top = 0;
	if (bot > g->rows - 1) bot = g->rows - 1;
	if (top >= bot)
		{ top = 0; bot = g->rows - 1; }
	g->top = (uint16_t)top;
	g->bot = (uint16_t)bot;
	/* DECSTBM HOMES THE CURSOR — to 1;1 in the program's own coordinates,
	 * which st_move_to() already speaks: the region's first row under DECOM,
	 * the SCREEN's first row without it. Until 0.1.0-42 it went to the region
	 * top in both cases, so `CSI 8;3H CSI 5;10r` left the cursor on row 5
	 * where xterm and the VT510 manual put it on row 1. A program that sets a
	 * region and writes before moving drew its first line four rows low. */
	st_move_to(g, 0, 0);
}

void st_move_to(st_grid_t *g, int col, int row)
{
	if (g->origin) {
		row += g->top;
		if (row > g->bot)
			row = g->bot;
	}
	if (col < 0) col = 0;
	if (row < 0) row = 0;
	if (col > g->cols - 1) col = g->cols - 1;
	if (row > g->rows - 1) row = g->rows - 1;
	g->cx = (uint16_t)col;
	g->cy = (uint16_t)row;
	g->wrap_next = false;
}

/* The same move, for a row that is already a SCREEN row — one computed from
 * g->cy, or a saved cursor.
 *
 * ⚠ st_move_to() TAKES A PROGRAM'S COORDINATE, which under DECOM is counted
 * from the top of the scroll region, and adds g->top to it. Handing it g->cy —
 * which is absolute — counted the region top twice: with the region at rows
 * 5-10 and origin mode on, CHA (`CSI 7 G`) at region row 2 left the row alone
 * on every terminal but this one, where it landed on absolute row 9, clamped
 * to the region bottom. CNL, CPL and both cursor restores did the same. It
 * went unseen until 0.1.0-40 could answer CPR and the suite could ask.
 *
 * Under DECOM the row is still CONFINED to the region, as xterm confines a
 * restore: converted to region-relative, clamped to it, and passed on. With
 * origin mode off this is st_move_to() exactly. */
void st_move_to_abs(st_grid_t *g, int col, int row)
{
	if (g->origin) {
		if (row < g->top) row = g->top;
		if (row > g->bot) row = g->bot;
		row -= g->top;
	}
	st_move_to(g, col, row);
}

void st_move_by(st_grid_t *g, int dcol, int drow)
{
	int col = g->cx + dcol;
	int row = g->cy + drow;
	/* Vertical movement is CLAMPED BY THE REGION when the cursor is already
	 * inside it — CUU at the top of a scroll region must not walk out of the
	 * pane it belongs to. */
	if (drow < 0 && g->cy >= g->top && row < g->top)
		row = g->top;
	if (drow > 0 && g->cy <= g->bot && row > g->bot)
		row = g->bot;
	if (col < 0) col = 0;
	if (col > g->cols - 1) col = g->cols - 1;
	if (row < 0) row = 0;
	if (row > g->rows - 1) row = g->rows - 1;
	g->cx = (uint16_t)col;
	g->cy = (uint16_t)row;
	g->wrap_next = false;
}

void st_carriage_return(st_grid_t *g)
{
	g->cx = 0;
	g->wrap_next = false;
}

void st_newline(st_grid_t *g)
{
	g->wrap_next = false;
	if (g->cy == g->bot)
		st_scroll_up(g, 1);
	else if (g->cy < g->rows - 1)
		g->cy++;
}

void st_backspace(st_grid_t *g)
{
	if (g->wrap_next)
		g->wrap_next = false;
	else if (g->cx > 0)
		g->cx--;
}

void st_tab(st_grid_t *g, int n)
{
	/* Fixed eight-column stops. Programmable stops (HTS/TBC) are a later
	 * stage; nothing in the test corpus moves them, and pretending to
	 * support them would be worse than not. */
	for (int i = 0; i < n; i++) {
		int next = (g->cx / 8 + 1) * 8;
		if (next > g->cols - 1)
			next = g->cols - 1;
		g->cx = (uint16_t)next;
	}
	g->wrap_next = false;
}

void st_put(st_grid_t *g, uint32_t cp, int width)
{
	if (width == 0) {
		/* A combining mark belongs to the cell before the cursor. Stage 1
		 * keeps only the base character — recording it is a grid change, and
		 * changing the cell layout for it belongs with the renderer that has
		 * to draw it. */
		return;
	}

	if (g->wrap_next && g->autowrap) {
		g->screen[g->cy].wrapped = true;
		st_carriage_return(g);
		st_newline(g);
	}

	/* A double-width glyph will not straddle the right edge: it wraps whole.
	 * Splitting it puts half a character in each of two rows, and every
	 * consumer of the grid downstream then has to know about halves. */
	if (width == 2 && g->cx == g->cols - 1) {
		if (g->autowrap) {
			g->screen[g->cy].wrapped = true;
			st_carriage_return(g);
			st_newline(g);
		} else {
			return;
		}
	}

	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	if (g->cx + width > row->hi)
		row->hi = (uint16_t)(g->cx + width);
	row->cells[g->cx].cp = cp;
	row->cells[g->cx].style = g->cur_style;
	row->cells[g->cx].width = (uint8_t)width;

	if (width == 2 && g->cx + 1 < g->cols) {
		row->cells[g->cx + 1].cp = 0;
		row->cells[g->cx + 1].style = g->cur_style;
		row->cells[g->cx + 1].width = 0;   /* the tail of the glyph before it */
	}

	int advance = width;
	if (g->cx + advance > g->cols - 1) {
		g->cx = (uint16_t)(g->cols - 1);
		g->wrap_next = true;
	} else {
		g->cx = (uint16_t)(g->cx + advance);
	}
}

void st_erase_display(st_grid_t *g, int mode)
{
	g->style_released = true;   /* see style_collect_due() */
	switch (mode) {
	case 0:   /* cursor to end */
		st_erase_line(g, 0);
		for (uint16_t y = (uint16_t)(g->cy + 1); y < g->rows; y++)
			clear_row(&g->screen[y], g->cols, g->cur_style);
		break;
	case 1:   /* start to cursor */
		st_erase_line(g, 1);
		for (uint16_t y = 0; y < g->cy; y++)
			clear_row(&g->screen[y], g->cols, g->cur_style);
		break;
	case 2:   /* all */
	case 3:   /* all + scrollback; the scrollback half is below */
		for (uint16_t y = 0; y < g->rows; y++)
			clear_row(&g->screen[y], g->cols, g->cur_style);
		if (mode == 3) {
			for (uint32_t i = 0; i < g->count; i++) {
				uint32_t idx = (g->head + g->limit - g->count + i) % g->limit;
				free(g->scroll[idx].cells);
				g->scroll[idx].cells = NULL;
				g->scroll[idx].len = 0;
			}
			g->count = 0;
			g->head = 0;
		}
		break;
	default:
		break;
	}
	g->wrap_next = false;
}

void st_erase_line(st_grid_t *g, int mode)
{
	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	uint16_t from = 0, to = g->cols;
	if (mode == 0)      from = g->cx;
	else if (mode == 1) to = (uint16_t)(g->cx + 1);
	else if (mode != 2) return;

	for (uint16_t x = from; x < to && x < g->cols; x++) {
		row->cells[x].cp = 0;
		row->cells[x].width = 0;
		row->cells[x].style = g->cur_style;
	}
	if (g->cur_style)
		row->hi = g->cols;          /* a painted background is content */
	else if (mode == 0 && g->cx < row->hi)
		row->hi = g->cx;            /* everything from here is provably blank */
	g->wrap_next = false;
}

void st_erase_chars(st_grid_t *g, int n)
{
	if (n < 1) n = 1;
	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	for (int i = 0; i < n && g->cx + i < g->cols; i++) {
		row->cells[g->cx + i].cp = 0;
		row->cells[g->cx + i].width = 0;
		row->cells[g->cx + i].style = g->cur_style;
	}
	if (g->cur_style)
		row->hi = g->cols;
	g->wrap_next = false;
}

void st_insert_lines(st_grid_t *g, int n)
{
	dirty_range(g, g->cy, g->bot);
	if (g->cy < g->top || g->cy > g->bot)
		return;
	uint16_t saved_top = g->top;
	g->top = g->cy;
	st_scroll_down(g, n);
	g->top = saved_top;
	g->cx = 0;
	g->wrap_next = false;
}

void st_delete_lines(st_grid_t *g, int n)
{
	dirty_range(g, g->cy, g->bot);
	if (g->cy < g->top || g->cy > g->bot)
		return;
	uint16_t saved_top = g->top;
	g->top = g->cy;
	st_scroll_up(g, n);
	g->top = saved_top;
	g->cx = 0;
	g->wrap_next = false;
}

void st_insert_chars(st_grid_t *g, int n)
{
	if (n < 1) n = 1;
	if (n > g->cols - g->cx) n = g->cols - g->cx;
	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	memmove(&row->cells[g->cx + n], &row->cells[g->cx],
	        (size_t)(g->cols - g->cx - n) * sizeof *row->cells);
	row->hi = g->cols;
	for (int i = 0; i < n; i++) {
		row->cells[g->cx + i].cp = 0;
		row->cells[g->cx + i].width = 0;
		row->cells[g->cx + i].style = g->cur_style;
	}
	g->wrap_next = false;
}

void st_delete_chars(st_grid_t *g, int n)
{
	if (n < 1) n = 1;
	if (n > g->cols - g->cx) n = g->cols - g->cx;
	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	memmove(&row->cells[g->cx], &row->cells[g->cx + n],
	        (size_t)(g->cols - g->cx - n) * sizeof *row->cells);
	row->hi = g->cols;
	for (int i = 0; i < n; i++) {
		uint16_t x = (uint16_t)(g->cols - n + i);
		row->cells[x].cp = 0;
		row->cells[x].width = 0;
		row->cells[x].style = g->cur_style;
	}
	g->wrap_next = false;
}

/* Rebuild the ALTERNATE screen's rows for a new size, freeing what it drops.
 *
 * ⚠ THE ALTERNATE SCREEN IS THE ONLY SCREEN THAT STILL WORKS THIS WAY, and it
 * is right that it does. It is vim's canvas or less's, the program redraws the
 * whole of it the instant SIGWINCH arrives, and nothing on it is history — so
 * carrying its text across a resize would only mean showing a stale frame for
 * one repaint. The PRIMARY screen is reflowed instead: see reflow_primary.
 */
static st_row_t *alt_rows_resize(st_grid_t *g, st_row_t *old,
                                 uint16_t oldrows, uint16_t oldcols,
                                 uint16_t cols, uint16_t rows)
{
	st_row_t *ns = xmalloc((size_t)rows * sizeof *ns);
	int keep  = oldrows < rows ? oldrows : rows;
	int first = oldrows - keep;

	for (int y = 0; y < rows; y++) {
		int src = y + first;
		if (src >= first && src < oldrows) {
			ns[y] = old[src];
			if (cols != oldcols) {
				ns[y].cells = xrealloc(ns[y].cells,
				                       (size_t)cols * sizeof(st_cell_t));
				if (cols > ns[y].len)
					memset(&ns[y].cells[ns[y].len], 0,
					       (size_t)(cols - ns[y].len) * sizeof(st_cell_t));
				ns[y].len = cols;
				if (ns[y].hi > cols)
					ns[y].hi = cols;
			}
		} else {
			ns[y] = make_row(g, cols);
		}
	}
	for (int y = 0; y < first; y++)
		free(old[y].cells);
	for (int y = first + keep; y < oldrows; y++)
		free(old[y].cells);
	free(old);
	return ns;
}

/* ── reflow ─────────────────────────────────────────────────────────────────
 *
 * ⚠ A RESIZE MUST NOT CHANGE WHAT THE TERMINAL SAYS. That is the whole
 * requirement, and for three releases this file did not meet it: rows were
 * REALLOC'D to the new width and `len` was set to it, so narrowing a window by
 * one column deleted the last column of every row on screen — permanently, and
 * not into the scrollback either. Widening it back gave the space back and not
 * the text. Reported as `fastfetch` output that came back from a drag reading
 * `Resoluti`, with the rest of the line gone; the same drag left the window
 * full of empty prompts, because a shell whose prompt no longer fits redraws
 * it in pieces separated by line feeds and every one of those scrolls.
 *
 * A minimum window size (0.1.0-35) narrowed the range the damage happened in
 * and did not stop it happening: at any width at all, one column narrower is
 * still one column of everybody's text destroyed.
 *
 * So the text is REFLOWED, the way every other terminal has done it for
 * thirty years. The screen and the scrollback are one sequence of LOGICAL
 * lines — a run of rows joined by the `wrapped` flag, which is the flag that
 * records where the terminal invented a break rather than the program sending
 * one — and a resize re-wraps that sequence at the new width. Narrowing
 * pushes the overflow onto a second row instead of deleting it; widening pulls
 * it back up. Nothing is lost in either direction, and a drag out and back
 * lands on the text it started from.
 *
 * ⚠ AND ROWS COME BACK OUT OF THE SCROLLBACK. Growing the window used to add
 * BLANK rows at the bottom, so a drag that dipped short and came back left the
 * screen with a band of nothing where the text had been — the text was in the
 * history, unreachable without scrolling, which is not where the person put
 * it. What absorbs a height change is the BLANK TAIL below the last line of
 * output; only when there is none does the top of the screen move, and then it
 * moves into and back out of the scrollback symmetrically.
 */

/* Rows being assembled at the NEW width. */
typedef struct {
	st_grid_t *g;
	st_row_t  *v;
	int        n, cap;
	uint16_t   cols;
	int        col;     /* the next free column of v[n - 1] */
} emit_t;

/* Start another row. `cont` says the row before it is the same logical line,
 * which is exactly what `wrapped` means and what the next resize reads back. */
static void em_row(emit_t *e, bool cont)
{
	if (e->n > 0 && cont)
		e->v[e->n - 1].wrapped = true;
	if (e->n == e->cap) {
		e->cap = e->cap ? e->cap * 2 : 64;
		e->v = xrealloc(e->v, (size_t)e->cap * sizeof *e->v);
	}
	e->v[e->n++] = make_row(e->g, e->cols);
	e->col = 0;
}

/* One cell of the source line, at whatever width it needs.
 *
 * ⚠ A WIDE GLYPH IS TWO CELLS AND THEY MOVE TOGETHER. Copying them one at a
 * time puts the lead in the last column and its tail on the next row, which is
 * a glyph cut in half — the renderer draws the lead clipped and the row below
 * starts with a cell that has no lead to belong to. */
static int em_cell(emit_t *e, const st_row_t *r, int x, int n)
{
	const st_cell_t *c = &r->cells[x];
	int src_w = (c->width == 2) ? 2 : 1;
	int w = src_w;
	/* ⚠ AND A ONE-COLUMN GRID CANNOT HOLD ONE AT ALL. Two columns is not a
	 * size any window reaches — SYN_MIN_COLS is twenty — but st_grid_resize
	 * is called with whatever it is given, and `dump --resize=1x1` gives it
	 * this. Wrapping to a fresh row does not help when no row is wide enough:
	 * the tail was written one cell past the end of a one-cell row. Caught by
	 * AddressSanitizer, not by any screen looking wrong. */
	if (w > (int)e->cols)
		w = 1;
	if (e->col + w > (int)e->cols)
		em_row(e, true);

	st_row_t *o = &e->v[e->n - 1];
	o->cells[e->col] = *c;
	if (w == 2) {
		/* The tail carries the lead's STYLE, which is what paints the cell's
		 * background — a memset here loses the second half of a highlighted
		 * wide glyph. */
		if (x + 1 < n && r->cells[x + 1].width == 0)
			o->cells[e->col + 1] = r->cells[x + 1];
		else
			memset(&o->cells[e->col + 1], 0, sizeof(st_cell_t));
	} else if (src_w == 2) {
		o->cells[e->col].width = 1;
	}
	e->col += w;
	if (e->col > (int)o->hi)
		o->hi = (uint16_t)e->col;

	/* The tail in the SOURCE belongs to the lead and has just been dealt with
	 * either way; stepping over it is what keeps it from being emitted as a
	 * cell of its own on the next row. */
	if (src_w == 2 && x + 1 < n && r->cells[x + 1].width == 0)
		x++;
	return x + 1;
}

/* A cursor the reflow carries across: the live one, the one saved across
 * 1049, the DECSC one. It is followed by the CELL it is on, which moves with
 * its text, and comes out at that cell's new place. */
typedef struct {
	uint16_t *cx, *cy;   /* the old screen cell in, the new one out */
	bool     *wrap;      /* the wrap owed after that cell, in and out */
	int       row, col;  /* where the cell landed among the emitted rows */
} track_t;

/* Re-wrap the primary screen AND the scrollback at the new width, then decide
 * which of the result is on screen and which is history.
 *
 * The cursors are carried in and out: each is on a row of TEXT, that row has
 * just moved and may have become two rows, and clamping one instead — which
 * is what this did before — leaves it pointing at whatever text now happens
 * to be at that index. t[0] is the cursor the screen keeps in view; the rest
 * go wherever their text went.
 *
 * ⚠ A CURSOR IS PLACED WHERE ITS CELL LANDED, which is known only once the
 * cell is down. Until 0.1.0-49 it was placed where the cell was ABOUT to go:
 * a cell that did not fit on the row moved to the next one, and the cursor
 * stayed behind on the row it left, one cell short — narrowed from 20
 * columns to 10, a cursor on the 11th character came out on the 10th. And
 * a cursor on the right half of a wide glyph matched no cell at all (the
 * walk steps over the half) and was put at the end of the line.
 *
 * ⚠ AND A WRAP OWED AFTER THE CELL IS SETTLED, NOT DROPPED. A line that
 * filled the old width parks the cursor on its last character with the wrap
 * still owed. At the new width that character may no longer end a row: then
 * the cursor moves to the cell after it and owes nothing; where it still
 * ends one, the wrap stays owed. This is foot's rule (grid.c,
 * grid_resize_and_reflow, the `lcf` tests). Until 0.1.0-49 every resize
 * dropped the wrap, so the next character overwrote the last one written:
 * after a line that filled the width and a wider window, foot put the next
 * character in the column after the line (101, for 100 columns), and this
 * put it in the line's own last column (125, for 125), over its end. */
static void reflow_primary(st_grid_t *g, st_row_t **prim_p,
                           uint16_t oldrows, uint16_t cols, uint16_t rows,
                           track_t *t, int nt)
{
	st_row_t *prim = *prim_p;

	/* ── take the history, oldest first ─────────────────────────────────── */
	uint32_t nsb = g->limit ? g->count : 0;
	st_row_t *sb = NULL;
	if (nsb) {
		sb = xmalloc((size_t)nsb * sizeof *sb);
		for (uint32_t i = 0; i < nsb; i++)
			sb[i] = g->scroll[(g->head + g->limit - nsb + i) % g->limit];
	}
	/* Rows the ring has already thrown away. `scrolled` is what gives a line
	 * an address, and re-wrapping changes how many rows the same text is —
	 * but it must not go BACKWARDS, or every absolute line number in the
	 * program means something older than it did a moment ago. */
	uint64_t evicted = g->scrolled - nsb;
	g->count = 0;
	g->head  = 0;
	g->scrolled = 0;

	/* ── how much of the screen is real ─────────────────────────────────── */
	int last_sig = *t[0].cy;            /* the cursor's row always counts */
	for (int y = oldrows - 1; y >= 0; y--)
		if (row_used(&prim[y]) > 0) {
			if (y > last_sig)
				last_sig = y;
			break;
		}
	int nscr = last_sig + 1;
	/* Blank rows below the last line of output. This is the slack a height
	 * change is taken out of before anything scrolls. */
	int blank_tail = oldrows - nscr;

	/* ── re-wrap ────────────────────────────────────────────────────────── */
	emit_t e = { g, NULL, 0, 0, cols, 0 };
	int screen_first = -1;    /* the emitted row the screen's first row is on */
	int total = (int)nsb + nscr;
	bool prev_wrapped = false;

	for (int k = 0; k < nt; k++)
		t[k].row = -1;

	for (int i = 0; i < total; i++) {
		st_row_t *r = (i < (int)nsb) ? &sb[i] : &prim[i - (int)nsb];
		int sy = i - (int)nsb;    /* the screen row; negative in the history */

		if (!prev_wrapped) {
			em_row(&e, false);
			/* The mark describes where a PROMPT or its output began, so it
			 * belongs on the FIRST row of the line, not on every piece the
			 * re-wrap breaks the line into — jump-to-prompt walks these, and
			 * a line that became three rows would otherwise be three stops. */
			e.v[e.n - 1].mark = r->mark;
		}
		if (i == (int)nsb)
			screen_first = e.n - 1;

		/* A wrapped row runs to its full width by definition; only the row
		 * that ENDS a line has padding on the right to drop.
		 *
		 * ⚠ EXCEPT FOR THE ONE COLUMN A WIDE GLYPH WOULD NOT FIT IN. st_put
		 * refuses to straddle a double-width glyph across the right edge, so
		 * it wraps the glyph WHOLE and leaves the last column of the row
		 * unwritten. That column is padding, not a space anybody typed, and
		 * joining the line back up with it in place inserts a space into the
		 * middle of a word: `日本語テキスト` came back from a drag through a
		 * 27-column window as `日本語テキ スト`. Never more than one column,
		 * and only one that was never written to. */
		int n = r->wrapped ? r->len : row_used(r);
		if (r->wrapped && n > 0 &&
		    r->cells[n - 1].cp == 0 && r->cells[n - 1].width == 0)
			n--;
		/* Decided once per ROW, and an unwatched row takes the plain loop:
		 * the history is nearly every row a drag re-wraps, and no cursor is
		 * on any of it. Testing each cell instead made a 100-step drag over
		 * 10,000 lines 40% slower; this way it times the same as 0.1.0-48. */
		bool watched = false;
		for (int k = 0; k < nt; k++)
			if (t[k].row < 0 && sy == (int)*t[k].cy)
				watched = true;

		int x = 0;
		while (!watched && x < n)
			x = em_cell(&e, r, x, n);
		while (x < n) {
			int pn = e.n, pc = e.col;
			int nx = em_cell(&e, r, x, n);
			/* em_cell starts at most one row, and only to put the cell at
			 * its start. [x, nx) is the cell with any wide-glyph half. */
			int at_row = e.n - 1, at_col = (e.n != pn) ? 0 : pc;
			for (int k = 0; k < nt; k++)
				if (t[k].row < 0 && sy == (int)*t[k].cy &&
				    (int)*t[k].cx >= x && (int)*t[k].cx < nx) {
					t[k].row = at_row;
					t[k].col = at_col + ((int)*t[k].cx - x);
				}
			x = nx;
		}
		for (int k = 0; k < nt; k++) {
			if (t[k].row >= 0 || sy != (int)*t[k].cy)
				continue;
			/* Past the text on its own row — a cursor on a blank line, or
			 * parked at the end of a prompt whose padding was dropped. */
			int over = (int)*t[k].cx - n;
			if (over < 0)
				over = 0;
			t[k].row = e.n - 1;
			t[k].col = e.col + over;
			while (t[k].col >= cols) {
				t[k].col -= cols;
				t[k].row++;
			}
		}
		prev_wrapped = r->wrapped;
	}

	/* A saved cursor below the last line of output is on a row of the blank
	 * tail, which is not re-wrapped: it stays as far below the text as it
	 * was. foot moves it the same (5;5 became 6;5 when a line above it
	 * became two rows). t[0] never gets here; its row always counts. */
	for (int k = 0; k < nt; k++)
		if (t[k].row < 0) {
			t[k].row = e.n - 1 + ((int)*t[k].cy - last_sig);
			t[k].col = *t[k].cx;
		}

	for (uint32_t i = 0; i < nsb; i++)
		free(sb[i].cells);
	free(sb);
	for (uint16_t y = 0; y < oldrows; y++)
		free(prim[y].cells);
	free(prim);

	/* ── screen or history ──────────────────────────────────────────────── */
	int C = e.n;
	if (screen_first < 0)
		screen_first = 0;
	int shown = C - screen_first;   /* rows the screen's text now needs */

	int start;
	if (shown >= rows || blank_tail == 0)
		start = C - rows;      /* full: the top moves, symmetrically both ways */
	else
		start = screen_first;  /* the blank tail takes it; the text stays put */
	if (start < 0)
		start = 0;
	if (t[0].row - start > rows - 1)
		start = t[0].row - (rows - 1);
	if (start < 0)
		start = 0;

	for (int i = 0; i < start; i++)
		push_scrollback(g, &e.v[i]);
	g->scrolled += evicted;

	st_row_t *ns = xmalloc((size_t)rows * sizeof *ns);
	int k = 0;
	for (int i = start; i < C && k < rows; i++, k++) {
		ns[k] = e.v[i];
		ns[k].dirty = true;
	}
	for (int i = start + k; i < C; i++)
		free(e.v[i].cells);
	for (; k < rows; k++)
		ns[k] = make_row(g, cols);
	free(e.v);
	*prim_p = ns;

	for (int k = 0; k < nt; k++) {
		int cy = t[k].row - start;
		int cx = t[k].col;
		if (cy < 0)        cy = 0;
		if (cy > rows - 1) cy = rows - 1;
		if (cx > cols - 1) cx = cols - 1;
		if (*t[k].wrap && cx + 1 < cols) {
			cx++;
			*t[k].wrap = false;
		}
		*t[k].cx = (uint16_t)cx;
		*t[k].cy = (uint16_t)cy;
	}
}

void st_grid_resize(st_grid_t *g, uint16_t cols, uint16_t rows)
{
	/* Every row is at a new size or a new place. */
	st_grid_dirty_all(g);
	if (cols == 0 || rows == 0 || (cols == g->cols && rows == g->rows))
		return;

	/* ⚠ THE SELECTION DOES NOT SURVIVE A RESIZE, and it is dropped rather
	 * than adjusted. Re-wrapping moves every line to a new absolute number,
	 * so the ends a highlight is pinned to no longer mean what they meant —
	 * the highlight would land on text a few rows from the one it was made
	 * on. A selection that quietly moves is worse than one that goes away
	 * while the person is dragging the window edge. */
	g->sel.active = false;

	uint16_t oldrows = g->rows, oldcols = g->cols;

	/* ⚠ st_grid_alt_screen() IS A POINTER SWAP: `alt` holds whichever screen
	 * is NOT on show, so which pointer holds the PRIMARY depends on on_alt.
	 * Getting this backwards reflows an editor's canvas into the shell's
	 * history and truncates the shell's text instead. */
	st_row_t **prim  = g->on_alt ? &g->alt    : &g->screen;
	st_row_t **other = g->on_alt ? &g->screen : &g->alt;
	uint16_t   pcx   = g->on_alt ? g->alt_cx   : g->cx;
	uint16_t   pcy   = g->on_alt ? g->alt_cy   : g->cy;
	bool       pwrap = g->on_alt ? g->alt_wrap : g->wrap_next;

	/* The primary's cursor first — the screen keeps it in view — then the
	 * primary's DECSC cursor, which moves with its text whichever screen is
	 * on show. The alternate's is on a screen that is not reflowed: below. */
	track_t t[2] = {
		{ &pcx, &pcy, &pwrap, -1, 0 },
		{ &g->saved[0].cx, &g->saved[0].cy, &g->saved[0].wrap, -1, 0 },
	};

	/* The pool holds buffers of the OLD width; a row_alloc that handed one
	 * out now would return a buffer too short for a row. */
	for (uint32_t i = 0; i < g->npool; i++)
		free(g->pool[i]);
	g->npool = 0;
	g->pool_cols = cols;

	reflow_primary(g, prim, oldrows, cols, rows, t, 2);

	/* ⚠ AND THE SCREEN THAT IS NOT ON SHOW. After this ran on one screen
	 * alone, the other was left at the OLD row count while g->rows described
	 * the new one; everything that walks the stashed screen then reads
	 * g->rows rows out of a shorter array. It aborts — `free(): invalid
	 * pointer`, on resizing a window with any full-screen program in it. */
	if (*other)
		*other = alt_rows_resize(g, *other, oldrows, oldcols, cols, rows);

	g->cols = cols;
	g->rows = rows;
	g->top  = 0;
	g->bot  = (uint16_t)(rows - 1);

	/* The ALTERNATE screen is cut to size, not reflowed, so a cursor on it
	 * is clamped and owes no wrap: the character it was owed after may be
	 * gone, and the program redraws on SIGWINCH anyway. foot does the same
	 * (grid.c, grid_resize_without_reflow) — widened from 100 columns with
	 * a wrap pending on its alternate screen, the next character overwrote
	 * the last. */
	if (g->on_alt) {
		g->alt_cx = pcx;
		g->alt_cy = pcy;
		g->alt_wrap = pwrap;
		if (g->cx > cols - 1) g->cx = (uint16_t)(cols - 1);
		if (g->cy > rows - 1) g->cy = (uint16_t)(rows - 1);
		g->wrap_next = false;
	} else {
		g->cx = pcx;
		g->cy = pcy;
		g->wrap_next = pwrap;
	}
	/* ...and so is the cursor saved on it, whichever screen is on show. */
	if (g->saved[1].cx > cols - 1) g->saved[1].cx = (uint16_t)(cols - 1);
	if (g->saved[1].cy > rows - 1) g->saved[1].cy = (uint16_t)(rows - 1);
	g->saved[1].wrap = false;
	/* Reading history while the window changes shape: the row that offset
	 * named is not that row any more. Snap to live rather than to a
	 * neighbour of what they were looking at. */
	g->view = 0;
}

/* ── dumping ────────────────────────────────────────────────────────────── */

static void put_utf8(FILE *out, uint32_t cp)
{
	if (cp < 0x80) {
		fputc((int)cp, out);
	} else if (cp < 0x800) {
		fputc((int)(0xC0 | (cp >> 6)), out);
		fputc((int)(0x80 | (cp & 0x3F)), out);
	} else if (cp < 0x10000) {
		fputc((int)(0xE0 | (cp >> 12)), out);
		fputc((int)(0x80 | ((cp >> 6) & 0x3F)), out);
		fputc((int)(0x80 | (cp & 0x3F)), out);
	} else {
		fputc((int)(0xF0 | (cp >> 18)), out);
		fputc((int)(0x80 | ((cp >> 12) & 0x3F)), out);
		fputc((int)(0x80 | ((cp >> 6) & 0x3F)), out);
		fputc((int)(0x80 | (cp & 0x3F)), out);
	}
}

static void dump_row(const st_row_t *r, FILE *out)
{
	uint16_t used = row_used(r);
	for (uint16_t x = 0; x < used; x++) {
		if (r->cells[x].width == 0 && r->cells[x].cp == 0 && x > 0 &&
		    r->cells[x - 1].width == 2)
			continue;   /* the tail of a wide glyph prints nothing */
		put_utf8(out, r->cells[x].cp ? r->cells[x].cp : ' ');
	}
	fputc('\n', out);
}

void st_dump_text(const st_grid_t *g, FILE *out)
{
	for (uint16_t y = 0; y < g->rows; y++)
		dump_row(st_grid_view_row(g, y), out);
}

void st_dump_scrollback(const st_grid_t *g, FILE *out)
{
	for (uint32_t i = 0; i < g->count; i++) {
		uint32_t idx = (g->head + g->limit - g->count + i) % g->limit;
		dump_row(&g->scroll[idx], out);
	}
}

void st_dump_styled(const st_grid_t *g, FILE *out)
{
	/* Text line, then the style index per column in hex. A test can assert a
	 * colour changed without this file inventing a colour syntax nobody else
	 * uses — the indices are meaningless on their own, and that is the point:
	 * what a test checks is that two runs of text have DIFFERENT indices, or
	 * that a style survived a scroll. */
	for (uint16_t y = 0; y < g->rows; y++) {
		uint16_t used = row_used(&g->screen[y]);
		if (used == 0)
			continue;
		fprintf(out, "%2u| ", y);
		dump_row(&g->screen[y], out);
		fprintf(out, "  | ");
		for (uint16_t x = 0; x < used; x++)
			fprintf(out, "%x", g->screen[y].cells[x].style & 0xF);
		fputc('\n', out);
	}
	fprintf(out, "styles: %u\n", g->nstyles);
}
