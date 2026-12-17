/* vt.c — the escape-sequence parser.
 *
 * ── It is a state machine over bytes, and it survives any split ────────────
 *
 * st_vt_feed can be called with any slice of the stream. A read() can end in
 * the middle of `ESC[3` or halfway through a three-byte UTF-8 sequence, and the
 * state carries to the next call. This is not defensive programming: with 256
 * KB reads it happens constantly, and a parser that assumed a read ended on a
 * boundary would work perfectly for a year and then corrupt one screen in ten
 * thousand — on exactly the fast paths that make the terminal worth writing.
 *
 * ── The printable fast path is the whole throughput story ──────────────────
 *
 * The measured target is 22 MB/s, which is what both kitty and foot do, and
 * essentially all of a real stream is printable ASCII in runs. So GROUND state
 * does not step byte by byte through a switch: it finds the length of the
 * printable run ahead, then writes that many cells straight into the row with
 * no per-character dispatch, no width lookup and no wrap check inside the loop
 * — the run is pre-clipped to what fits on the line.
 *
 * That is the loop to vectorise later. It is written as a plain scan first
 * because a SIMD version of the wrong shape is slower than a clear one, and
 * because `syntty bench` has to be able to prove the difference.
 *
 * SynapseOS Project — GPL-2.0-or-later
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "syntty.h"
#include "config.h"   /* SYNTTY_VERSION, for DA2 and XTVERSION */

/* `sub` marks subparameters one bit per parameter slot. */
_Static_assert(VT_MAX_PARAMS <= 32, "st_vt_t.sub has one bit per param");

#include <stdarg.h>
#include <stdlib.h>

#include <string.h>

int st_char_width(uint32_t cp);

static void vt_reset_params(st_vt_t *vt)
{
	memset(vt->params, 0, sizeof vt->params);
	vt->nparams = 0;
	vt->sub = 0;
	vt->param_seen = false;
	vt->intermediate = 0;
	vt->priv = 0;
}

void st_vt_init(st_vt_t *vt, st_grid_t *g)
{
	memset(vt, 0, sizeof *vt);
	vt->g = g;
	vt->state = VT_GROUND;
	memset(&vt->style, 0, sizeof vt->style);
	g->cur_style = st_style_intern(g, &vt->style);

	/* The built-in scheme until somebody says otherwise. A zero here would be
	 * an answer of "black" to OSC 11 from every path that has no renderer. */
	vt->col_fg     = ST_DEF_FG;
	vt->col_bg     = ST_DEF_BG;
	vt->col_cursor = ST_DEF_FG;
}

void st_vt_set_colors(st_vt_t *vt, uint32_t fg, uint32_t bg, uint32_t cursor)
{
	vt->col_fg     = fg     & 0xFFFFFFu;
	vt->col_bg     = bg     & 0xFFFFFFu;
	vt->col_cursor = cursor & 0xFFFFFFu;
}

/* A parameter that was never written is "absent", and absent is not zero:
 * `ESC[H` homes the cursor and `ESC[0;0H` also homes it, but `ESC[5A` and
 * `ESC[A` both mean one line where zero would mean none. Every caller states
 * its own default rather than sharing one. */
/* ── talking back to the child ──────────────────────────────────────────────
 *
 * A terminal answers questions: "which keyboard enhancements do you support?",
 * "what are you?", "where is the cursor?". Every answer is bytes written to the
 * pty, as though the person had typed them.
 *
 * ⚠ THE PARSER DOES NOT OWN A FILE DESCRIPTOR, deliberately. It is fed buffers
 * by whoever has one — `dump` from a file, `run` and the window from a pty —
 * and giving it an fd would mean the headless paths could no longer parse a
 * stream without one. So replies are QUEUED here and drained by the caller
 * after each feed. A caller that never drains loses only the replies, which is
 * the right failure for `dump`, whose input is a file that cannot be answered.
 *
 * The buffer is small and overflow is dropped rather than grown: replies are
 * tens of bytes, and a stream that generates more than this between drains is
 * a program spinning on queries, which growing a buffer would turn into
 * unbounded memory rather than a lost answer. */
static void vt_reply(st_vt_t *vt, const char *fmt, ...)
{
	char tmp[128];
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(tmp, sizeof tmp, fmt, ap);
	va_end(ap);
	if (n <= 0)
		return;
	if ((size_t)n >= sizeof tmp)
		n = (int)sizeof tmp - 1;

	if (vt->reply_len + n > (int)sizeof vt->reply) {
		vt->reply_dropped++;
		return;
	}
	memcpy(vt->reply + vt->reply_len, tmp, (size_t)n);
	vt->reply_len += n;
}

/* The enhancements in force right now: the top of the stack. */
static unsigned vt_kbd_flags(const st_vt_t *vt)
{
	return vt->kkp_stack[vt->kkp_depth];
}

/* The parser owns no memory except the image store, which arrives only if a
 * program sends a graphics sequence. Callers that build a vt on the stack — all
 * of them — still have to release that. */
void st_vt_free(st_vt_t *vt)
{
	st_gfx_free(vt->gfx);
	vt->gfx = NULL;
	/* Whatever the child last asked to copy and nobody took. A terminal that
	 * shows one OSC 52 and exits must not leak it — the same rule the image
	 * store above is here for. */
	free(vt->clip);
	vt->clip = NULL;
	vt->clip_len = 0;
	vt->clip_target = ST_CLIP_NONE;
}

unsigned st_vt_kbd_flags(const st_vt_t *vt)
{
	return vt_kbd_flags(vt);
}

/* The graphics protocol answers in its own transport — an APC sequence, not a
 * CSI — because that is what the program is listening for. */
void vt_gfx_reply(st_vt_t *vt, uint32_t id, const char *msg)
{
	if (id)
		vt_reply(vt, "\033_Gi=%u;%s\033\\", id, msg);
	else
		vt_reply(vt, "\033_G;%s\033\\", msg);
}

size_t st_vt_take_reply(st_vt_t *vt, char *out, size_t cap)
{
	size_t n = (size_t)vt->reply_len < cap ? (size_t)vt->reply_len : cap;
	memcpy(out, vt->reply, n);
	/* Emptied whole, not partially: a caller that could not take all of it has
	 * a buffer smaller than 128 bytes, and leaving a fragment of an escape
	 * sequence queued would send the child half an answer. */
	vt->reply_len = 0;
	return n;
}

/* ── OSC 52: the child asks for the clipboard ───────────────────────────────
 *
 *     ESC ] 52 ; <selection> ; <base64>  BEL
 *
 * This is how vim's `"+y`, tmux's copy mode and anything running over ssh put
 * text on the clipboard of the machine the person is actually sitting at —
 * there is no other channel from the far end of a pty to a local seat.
 *
 * ⚠ THE READ FORM IS REFUSED. `52;c;?` asks the terminal to send the clipboard
 * back as though typed, and the terminal has no idea who is asking: a program
 * on the far end of an ssh session, a script, anything sharing the pty. The
 * clipboard holds whatever was last copied, which is regularly a password or a
 * token. It is counted rather than ignored, so `--stats` can say that
 * something asked. */
static void osc52(st_vt_t *vt, const char *arg, int len)
{
	uint8_t target = ST_CLIP_CLIPBOARD;
	int i = 0;
	for (; i < len && arg[i] != ';'; i++) {
		/* The selection field is a set of letters. `c` is the clipboard; `p`
		 * and `s` are the primary — the one middle-click pastes. An empty
		 * field means the clipboard, which is what the spec says. */
		if (arg[i] == 'p' || arg[i] == 's')
			target = ST_CLIP_PRIMARY;
	}
	if (i >= len)
		return;                    /* no payload field at all */

	const char *b64 = arg + i + 1;
	int b64_len = len - i - 1;

	if (b64_len == 1 && b64[0] == '?') {
		vt->clip_reads_refused++;
		return;                    /* see the block above — never answered */
	}

	free(vt->clip);
	vt->clip = NULL;
	vt->clip_len = 0;
	vt->clip_target = target;
	vt->clip_sets++;

	if (b64_len <= 0)
		return;                    /* an empty payload clears the selection */

	/* 3 bytes out per 4 in, and the OSC buffer already bounds the input — the
	 * child cannot make this arbitrarily large by sending more. */
	size_t cap = (size_t)b64_len / 4 * 3 + 4;
	uint8_t *buf = xmalloc(cap);
	size_t n = st_b64_decode(b64, (size_t)b64_len, buf, cap);
	vt->clip = (char *)buf;
	vt->clip_len = n;
}

char *st_vt_take_clipboard(st_vt_t *vt, size_t *len, uint8_t *target)
{
	if (!vt->clip_target)
		return NULL;
	char *out = vt->clip;
	if (len)    *len = vt->clip_len;
	if (target) *target = vt->clip_target;
	vt->clip = NULL;
	vt->clip_len = 0;
	vt->clip_target = ST_CLIP_NONE;
	/* ⚠ An empty clipboard is still an answer — "the child cleared it" — so a
	 * NULL buffer with a target is handed back as an empty string rather than
	 * as "nothing happened". */
	return out ? out : xstrdup("");
}

/* ── one OSC handler, called from both terminators ──────────────────────────
 *
 * An OSC string ends with BEL or with ESC \, and the two paths used to carry
 * their own copy of what to do with the result. That is the shape every drift
 * bug in this codebase has had — a rule that exists in two places is a rule
 * that will shortly exist in one and a half. */
static void osc_dispatch(st_vt_t *vt, bool bel)
{
	/* ⚠ DROPPED WHOLE, NOT TRUNCATED. This used to dispatch the first
	 * VT_OSC_MAX bytes of an overlong string as though that were the message.
	 * For a window title it is cosmetic; for OSC 52 it means half a base64
	 * payload decoding cleanly into DIFFERENT text and landing on the
	 * clipboard, which is the kind of wrong nobody would ever suspect. */
	if (vt->osc_over) {
		vt->osc_over = false;
		vt->osc_len = 0;
		vt->osc_dropped++;
		return;
	}

	vt->osc[vt->osc_len] = 0;
	vt->osc_seen++;

	if (vt->osc_len >= 4 && !memcmp(vt->osc, "52;", 3)) {
		osc52(vt, vt->osc + 3, vt->osc_len - 3);
		return;
	}

	/* Titles: the one OSC stage 1 kept, because a test can assert it. */
	if (vt->osc_len > 2 && (vt->osc[0] == '0' || vt->osc[0] == '2')
	    && vt->osc[1] == ';') {
		snprintf(vt->title, sizeof vt->title, "%s", vt->osc + 2);
		return;
	}

	/* ── OSC 10/11/12 QUERY: "what colours are you?" ────────────────────────
	 *
	 * `ESC ] 11 ; ? BEL` asks for the background, 10 for the foreground, 12 for
	 * the cursor. It is how a program with two palettes picks one, and it is
	 * the ONLY channel it has: nothing else in the protocol tells a child
	 * whether it is drawing on silver or on near-black.
	 *
	 * ⚠ AN UNANSWERED QUERY IS NOT NEUTRAL — IT MEANS "DARK". Every program
	 * that asks has to time out and assume something, and the something is
	 * always a dark background, because that is what terminals have had.
	 * Measured here: Claude Code sends exactly this sequence at startup, got
	 * nothing back, and drew its dark palette — xterm 153 light blue, 220 gold,
	 * 246 grey — onto the win95 theme's #c0c0c0. The blue came out LIGHTER than
	 * the background it was on. So silence is not a missing feature, it is a
	 * wrong answer that the terminal is the only one able to correct.
	 *
	 * ⚠ ANSWERED WITH THE TERMINATOR WE WERE ASKED WITH. xterm does this, and
	 * a reader that scans for BEL will sit on an ST-terminated reply until its
	 * own timeout — which lands it back on the same wrong default, having been
	 * told the right thing.
	 *
	 * Only the plain `<n>;?` form is answered. xterm's chained
	 * `10;?;?;?` — where each further `?` means the next colour up — is left
	 * alone deliberately: nothing observed sends it, and guessing at it would
	 * mean answering questions that were not asked. */
	if (vt->osc_len == 4 && vt->osc[0] == '1' && vt->osc[2] == ';'
	    && vt->osc[3] == '?'
	    && vt->osc[1] >= '0' && vt->osc[1] <= '2') {
		int n = 10 + (vt->osc[1] - '0');
		uint32_t c = n == 10 ? vt->col_fg
		           : n == 11 ? vt->col_bg
		                     : vt->col_cursor;
		vt->col_queries++;
		vt_reply(vt, "\033]%d;rgb:%04x/%04x/%04x%s", n,
		         (c >> 16 & 0xFF) * 0x101u,
		         (c >>  8 & 0xFF) * 0x101u,
		         (c       & 0xFF) * 0x101u,
		         bel ? "\a" : "\033\\");
		return;
	}

	/* ── OSC 133: where the prompt is, and what the command did ─────────────
	 *
	 * The de-facto semantic-prompt standard (FinalTerm, then iTerm2, then
	 * everyone). Four marks:
	 *
	 *   A  a prompt starts here
	 *   B  the prompt ends and what the person types begins
	 *   C  the command was submitted; output starts here
	 *   D  the command finished, optionally `D;<exit status>`
	 *
	 * ⚠ WE PARSE THE STANDARD, not something of our own, even though we ship
	 * the shell at the other end. A terminal that only understands its own
	 * shell's private marks gets none of this from bash, zsh, fish or a remote
	 * ssh session — all of which already emit 133 — and a shell that emits
	 * something private is useless in every other terminal. Owning both ends
	 * is worth using to make the marks RELIABLE, not to make them ours. */
	if (vt->osc_len >= 5 && !memcmp(vt->osc, "133;", 4)) {
		char kind = vt->osc[4];
		switch (kind) {
		case 'A':
			vt->g->screen[vt->g->cy].mark = ST_MARK_PROMPT;
			vt->g->screen[vt->g->cy].dirty = true;
			break;
		case 'B':
			/* The command line begins. Nothing to mark on the grid — the row
			 * is already the prompt's — but it is where a jump-to-prompt
			 * wants the cursor to land. */
			vt->cmd_col = vt->g->cx;
			break;
		case 'C':
			vt->g->screen[vt->g->cy].mark = ST_MARK_OUTPUT;
			vt->g->screen[vt->g->cy].dirty = true;
			vt->cmd_start_ns = now_ns();
			vt->cmd_running = true;
			break;
		case 'D': {
			/* `D` or `D;<status>`. A missing status is not zero — it is
			 * unknown, and reporting unknown as success is how a failing
			 * command comes back green. */
			int status = -1;
			if (vt->osc_len > 6 && vt->osc[5] == ';')
				status = (int)strtol(vt->osc + 6, NULL, 10);

			if (vt->cmd_running) {
				st_cmd_t *c = &vt->cmds[vt->ncmds % ST_MAX_CMDS];
				c->duration_ns = now_ns() - vt->cmd_start_ns;
				c->status = status;
				c->row = vt->g->cy;
				vt->ncmds++;
				vt->cmd_running = false;
			}
			break;
		}
		default:
			break;
		}
	}
}

static int param(const st_vt_t *vt, int i, int def)
{
	if (i >= vt->nparams)
		return def;
	return vt->params[i] == 0 ? def : vt->params[i];
}

static int param_raw(const st_vt_t *vt, int i)
{
	return i < vt->nparams ? vt->params[i] : 0;
}

/* ── SGR ────────────────────────────────────────────────────────────────── */

static bool is_sub(const st_vt_t *vt, int i)
{
	return i < VT_MAX_PARAMS && (vt->sub >> i & 1u);
}

/* A colour given as SUBPARAMETERS: `38:5:n`, `38:2:r:g:b`, or T.416's own
 * `38:2:cs:r:g:b` with a colour-space id first (usually empty, `38:2::r:g:b`).
 * `s` is the first subparameter and `ns` how many there are. A shape it does
 * not know leaves the colour as it was and returns false — and the REST of the
 * SGR is unaffected either way, because subparameters delimit themselves.
 * That is the whole reason the colon form exists. */
static bool sub_colour(const st_vt_t *vt, int s, int ns, uint32_t *out)
{
	int kind = param_raw(vt, s);
	if (kind == 5 && ns >= 2) {
		*out = ST_COL_INDEXED | (uint32_t)(param_raw(vt, s + 1) & 0xFF);
		return true;
	}
	if (kind == 2 && ns >= 4) {
		int c = ns >= 5 ? s + 2 : s + 1;      /* step over the colour space */
		*out = ST_COL_RGB
		     | (uint32_t)(param_raw(vt, c)     & 0xFF) << 16
		     | (uint32_t)(param_raw(vt, c + 1) & 0xFF) << 8
		     | (uint32_t)(param_raw(vt, c + 2) & 0xFF);
		return true;
	}
	return false;
}

/* ⚠ SUBPARAMETERS BELONG TO THE PARAMETER BEFORE THEM. Until 0.1.0-45 the
 * parser treated ':' exactly like ';', so `4:3` — curly underline, which
 * neovim and kitty-aware programs send for spelling and diagnostics — arrived
 * as `4;3`: underline AND ITALIC. Each parameter now takes its own
 * subparameters (ns of them), uses what it understands, and the loop steps
 * past all of them; a subparameter is never read as an attribute. */
static void sgr(st_vt_t *vt)
{
	st_grid_t *g = vt->g;
	int n = vt->nparams ? vt->nparams : 1;

	for (int i = 0; i < n; i++) {
		int p = param_raw(vt, i);
		int ns = 0;
		while (i + 1 + ns < n && is_sub(vt, i + 1 + ns))
			ns++;
		switch (p) {
		case 0:  memset(&vt->style, 0, sizeof vt->style); break;
		case 1:  vt->style.attrs |= ST_BOLD; break;
		case 2:  vt->style.attrs |= ST_DIM; break;
		case 3:  vt->style.attrs |= ST_ITALIC; break;
		/* `4:0` is underline OFF; `4:1` to `4:5` are single, double, curly,
		 * dotted and dashed. All five are drawn as one straight line — the
		 * shape is not drawn yet, but the line is, and nothing else is. */
		case 4:
			if (ns > 0 && param_raw(vt, i + 1) == 0)
				vt->style.attrs &= (uint16_t)~ST_UNDERLINE;
			else
				vt->style.attrs |= ST_UNDERLINE;
			break;
		case 5:
		case 6:  vt->style.attrs |= ST_BLINK; break;
		case 7:  vt->style.attrs |= ST_REVERSE; break;
		case 8:  vt->style.attrs |= ST_HIDDEN; break;
		case 9:  vt->style.attrs |= ST_STRIKE; break;
		case 21:
		case 22: vt->style.attrs &= (uint16_t)~(ST_BOLD | ST_DIM); break;
		case 23: vt->style.attrs &= (uint16_t)~ST_ITALIC; break;
		case 24: vt->style.attrs &= (uint16_t)~ST_UNDERLINE; break;
		case 25: vt->style.attrs &= (uint16_t)~ST_BLINK; break;
		case 27: vt->style.attrs &= (uint16_t)~ST_REVERSE; break;
		case 28: vt->style.attrs &= (uint16_t)~ST_HIDDEN; break;
		case 29: vt->style.attrs &= (uint16_t)~ST_STRIKE; break;
		case 39: vt->style.fg = ST_COL_DEFAULT; break;
		case 49: vt->style.bg = ST_COL_DEFAULT; break;
		case 59: vt->style.ul = ST_COL_DEFAULT; break;

		/* 38/48/58 — text, background and UNDERLINE colour. In the
		 * semicolon form they take their arguments from the SAME parameter
		 * list, so the loop has to consume them here — a switch that ignored
		 * them would then read `5` and `196` as "blink" and "bright white".
		 *
		 * ⚠ 58 WAS THAT SWITCH until 0.1.0-45. It had no case, so
		 * `58;2;r;g;b` set DIM from the 2, BOLD from r=1, ITALIC from b=3 —
		 * whatever the colour's digits happened to spell — on the text after
		 * it. Now it is consumed like 38 and 48, and drawn (render.c). */
		case 38:
		case 48:
		case 58: {
			uint32_t *slot = (p == 38) ? &vt->style.fg
			               : (p == 48) ? &vt->style.bg : &vt->style.ul;
			if (ns > 0) {
				uint32_t c;
				if (sub_colour(vt, i + 1, ns, &c))
					*slot = c;
				break;
			}
			int kind = param_raw(vt, i + 1);
			if (kind == 5 && i + 2 < n) {
				*slot = ST_COL_INDEXED | (uint32_t)(param_raw(vt, i + 2) & 0xFF);
				i += 2;
			} else if (kind == 2 && i + 4 < n) {
				uint32_t r = (uint32_t)(param_raw(vt, i + 2) & 0xFF);
				uint32_t gg = (uint32_t)(param_raw(vt, i + 3) & 0xFF);
				uint32_t b = (uint32_t)(param_raw(vt, i + 4) & 0xFF);
				*slot = ST_COL_RGB | (r << 16) | (gg << 8) | b;
				i += 4;
			} else {
				i = n;   /* malformed: stop rather than misread the rest */
			}
			break;
		}
		default:
			if (p >= 30 && p <= 37)
				vt->style.fg = ST_COL_INDEXED | (uint32_t)(p - 30);
			else if (p >= 40 && p <= 47)
				vt->style.bg = ST_COL_INDEXED | (uint32_t)(p - 40);
			else if (p >= 90 && p <= 97)
				vt->style.fg = ST_COL_INDEXED | (uint32_t)(p - 90 + 8);
			else if (p >= 100 && p <= 107)
				vt->style.bg = ST_COL_INDEXED | (uint32_t)(p - 100 + 8);
			break;
		}
		i += ns;   /* its subparameters were its own, never attributes */
	}
	g->cur_style = st_style_intern(g, &vt->style);
}

/* ── mode setting ───────────────────────────────────────────────────────── */

static void save_cursor(st_vt_t *vt);
static void restore_cursor(st_vt_t *vt);

static void set_mode(st_vt_t *vt, bool on)
{
	st_grid_t *g = vt->g;
	for (int i = 0; i < (vt->nparams ? vt->nparams : 1); i++) {
		int p = param_raw(vt, i);
		if (vt->priv == '?') {
			switch (p) {
			/* ⚠ DECCKM, AND IT IS THE ARROW KEYS. `smkx` — what every
			 * full-screen program sends on the way in — turns this on and
			 * the cursor keys switch from `ESC [ A` to `ESC O A`. It was
			 * counted as an unhandled sequence until pkgrel 24, so vim,
			 * less and mc asked for the shape they bind and were sent the
			 * other one for the whole life of the window. */
			case 1:  g->app_cursor = on; break;
			case 6:  g->origin = on; st_move_to(g, 0, 0); break;
			case 7:  g->autowrap = on; break;
			case 25: g->cursor_visible = on; break;

			/* ── mouse reporting ────────────────────────────────────────────
			 *
			 * Three levels, and a program picks one: buttons only, buttons
			 * plus motion while held, or every motion. They are recorded
			 * rather than merged because a program that asked for 1000 and is
			 * sent 1003's motion events gets a flood it never wanted. */
			case 1000: g->mouse_mode = on ? 1000 : 0; break;
			case 1002: g->mouse_mode = on ? 1002 : 0; break;
			case 1003: g->mouse_mode = on ? 1003 : 0; break;
			/* SGR coordinates. The old encoding put the column in ONE BYTE
			 * offset by 32, so it breaks silently past column 223 — which is
			 * an ordinary width on a wide monitor. Programs ask for 1006 to
			 * get numbers instead. */
			case 1006: g->mouse_sgr = on; break;

			/* ⚠ BRACKETED PASTE IS A SAFETY FEATURE, not a convenience. With
			 * it off, pasting three lines into a shell RUNS the first two
			 * immediately — there is no chance to look at them. With it on,
			 * the paste arrives wrapped in markers the shell recognises as
			 * text rather than as typing. */
			case 2004: g->bracketed_paste = on; break;

			/* ── the alternate screen ───────────────────────────────────────
			 *
			 * 1049 is the modern one: switch, and save/restore the cursor with
			 * it. 47 and 1047 are the older forms that switch only. All three
			 * are still emitted in the wild by different programs. */
			case 1049:
			case 1047:
			case 47: {
				/* ⚠ 1049'S CURSOR IS THE PRIMARY'S DECSC CURSOR, since
				 * 0.1.0-51: ?1049h is ESC 7 on the primary, then the switch;
				 * ?1049l is the switch, then ESC 8 there. xterm does exactly
				 * that (charproc.c, CursorSave then ToAlternate; FromAlternate
				 * then CursorRestore) and so does foot (csi.c, term_save_cursor
				 * into the normal grid). Until 51 it was a cursor of its own,
				 * so an ESC 7 made before ?1049h survived it — ESC 7 at 2;3,
				 * a move to 5;5, ?1049h, ?1049l, ESC 8 answered 2;3 where foot
				 * answers 5;5 — and it restored the style INDEX but not the
				 * parser's own copy of the style, so the program's colour came
				 * back at the shell's next SGR: `?1049h ESC[31m ?1049l
				 * ESC[1m X` drew X red and bold, not bold.
				 *
				 * The restore carries the PENDING WRAP, as ESC 8 does (only
				 * where the cursor is back on the last column): until 47 the
				 * shell got the full-screen program's wrap instead, and its
				 * next character went to the row below.
				 *
				 * 1047 leaves through a clear of the alternate screen, which
				 * resets the wrap — xterm's ClearScreen calls ResetWrap, and
				 * foot measures the same — so the program's last write cannot
				 * make the shell's first character wrap. 47 switches only and
				 * keeps it, as xterm does (foot drops it there too). Only on
				 * an actual switch: `?1049l` or `?1047l` on the primary
				 * changes nothing, as in foot. */
				bool was_alt = g->on_alt;
				if (p == 1049 && on && !was_alt)
					save_cursor(vt);
				st_grid_alt_screen(g, on);
				if (p == 1049 && !on && was_alt)
					restore_cursor(vt);
				if (p == 1047 && was_alt && !on)
					g->wrap_next = false;
				break;
			}

			default: vt->unhandled_csi++; break;
			}
		} else {
			vt->unhandled_csi++;
		}
	}
}

/* ── DSR: "are you there?" and "where is the cursor?" ──────────────────────
 *
 *     CSI 5 n     → CSI 0 n                 status: the terminal is working
 *     CSI 6 n     → CSI row ; col R         CPR, 1-based
 *     CSI ? 6 n   → CSI ? row ; col ; 1 R   DECXCPR — xterm's form, page 1
 *
 * ⚠ AN UNANSWERED CPR IS A STALL, NOT A MISSING NICETY. prompt_toolkit — and
 * so IPython, ptpython, pgcli and everything else built on it — asks where the
 * cursor is before it draws, to know how much room is below the prompt. With
 * no answer it waits out its timeout, prints "your terminal doesn't support
 * cursor position requests (CPR)" into the session, and lays out its
 * completion menu on a guess. syntty answered nothing for 39 releases. Rust's
 * crossterm asks the same question in `cursor::position()`, so every TUI built
 * on it that wants to know where it starts waits out a timeout of its own.
 *
 * ⚠ THE ROW IS REGION-RELATIVE UNDER DECOM. With origin mode on, `CSI 1;1H`
 * means the top of the scroll region, and the answer has to be in the same
 * coordinates the program will address with: an absolute row would send a
 * program that saves a CPR and moves back to it `top` rows too low.
 *
 * The column is the cell the cursor is ON. A line that exactly fills the width
 * leaves the cursor on the last column with the wrap still pending, and that
 * last column is the answer — xterm's, and the one programs measure with; a
 * column past the edge would claim a cell that does not exist.
 *
 * Any other status number, or any other private form, is not a question this
 * terminal knows the answer to and is counted rather than guessed at. */
static void dsr(st_vt_t *vt)
{
	const st_grid_t *g = vt->g;
	int what = param_raw(vt, 0);
	int row = g->cy + 1 - (g->origin ? g->top : 0);
	int col = g->cx + 1;
	if (row < 1)
		row = 1;

	if (vt->priv == '?' && what == 6)
		vt_reply(vt, "\033[?%d;%d;1R", row, col);
	else if (vt->priv)
		vt->unhandled_csi++;
	else if (what == 5)
		vt_reply(vt, "\033[0n");
	else if (what == 6)
		vt_reply(vt, "\033[%d;%dR", row, col);
	else
		vt->unhandled_csi++;
}

/* ── "what are you?" — DA1, DA2 and XTVERSION ──────────────────────────────
 *
 *     CSI c     CSI 0 c    → CSI ? 62 ; 22 c          DA1: VT220-class, colour
 *     CSI > c   CSI > 0 c  → CSI > 1 ; 100 ; 0 c      DA2: VT220, version, 0
 *     CSI > q   CSI > 0 q  → DCS > | syntty(0.1.0) ST XTVERSION
 *
 * Any other parameter and any other private prefix (DA3 is `CSI = c`) is not
 * one of these questions and is counted. A sequence with an INTERMEDIATE byte
 * never gets here — csi_dispatch() counts it first, since 0.1.0-45 — and that
 * matters most for 'q': `CSI 5 SP q` is DECSCUSR, the cursor shape vim and
 * every vi-mode shell send on each mode change, and it must not be answered
 * with a version string.
 *
 * ── DA1 ──
 *
 * ⚠ AN UNANSWERED DA1 TURNS EVERY OTHER PROBE INTO A TIMEOUT. Every terminal
 * since the VT100 answers it, so programs send it as a SENTINEL after a query
 * that might go unanswered — crossterm's keyboard probe is `CSI ? u` then
 * `CSI c` — and read "DA1 arrived first" as "the other query is unsupported".
 *
 * ⚠ NO 4. Attribute 4 is SIXEL, and syntty speaks the kitty graphics protocol,
 * not sixel — DCS is swallowed whole. Claiming it would have chafa, lsix and
 * every sixel-aware program send images that vanish.
 *
 * ── DA2 ──
 *
 * Pp 1 is VT220, which is what DA1's 62 already says. Pc is 0, as xterm sends.
 *
 * ⚠ THE VERSION IS A FEATURE SWITCH IN OTHER PEOPLE'S CODE, so it is syntty's
 * own (major*10000 + minor*100 + patch: 0.1.0 is 100 — foot's numbering, which
 * foot 1.28.0 sends zero-padded as 012800) and not a borrowed xterm patch level. vim (term.c, handle_version_response) reads it
 * as one: below 95 it assumes the underline colour SGR 58 works (it does, since
 * 0.1.0-45 — in 44 it came out as dim, bold and italic) but leaves the mouse
 * without dragging; from 95 it turns dragging on; from 141 it starts XTGETTCAP
 * queries, a DCS syntty swallows unanswered; from 277 SGR mouse. emacs
 * (xterm.el) uses OSC 52 from 203, modifyOtherKeys from 216 and reads a Pp of
 * 1 above 2000 as gnome-terminal. 100 gets dragging and is short of the rest.
 *
 * ── XTVERSION ──
 *
 * `name(version)` in a DCS, the form xterm (`XTerm(390)`), foot and kitty
 * use. tmux matches the name against terminals it knows (tty-keys.c) and keeps
 * any other as the client's terminal type, so an unknown name is safe there. */
static void device_attributes(st_vt_t *vt)
{
	if (param_raw(vt, 0) != 0)
		vt->unhandled_csi++;
	else if (vt->priv == 0)
		vt_reply(vt, "\033[?62;22c");
	else if (vt->priv == '>')
		vt_reply(vt, "\033[>1;%d;0c", SYNTTY_VERSION_NUM);
	else
		vt->unhandled_csi++;
}

static void xtversion(st_vt_t *vt)
{
	if (vt->priv == '>' && param_raw(vt, 0) == 0)
		vt_reply(vt, "\033P>|syntty(%s)\033\\", SYNTTY_VERSION);
	else
		vt->unhandled_csi++;
}

/* ── the saved cursor: DECSC/DECRC (`ESC 7`/`ESC 8`) and `CSI s`/`CSI u` ──
 *
 * ONE PAIR, called from both dispatchers. They were two copies that matched
 * each other, and both lacked the same field.
 *
 * ⚠ THE PENDING WRAP IS PART OF WHAT IS SAVED. A line that exactly fills the
 * width leaves the cursor on the last column with the wrap still owed to the
 * next character. A program that saves there, draws somewhere else and
 * restores has to get that owed wrap back. xterm keeps it in the saved cursor
 * (`sc->wrap_flag`, cursor.c CursorSave2, put back "after CursorSet/ResetWrap"
 * in CursorRestoreFlags) on the word of Mattias Engdegård's wraptest, which it
 * quotes — the VT420 manual's "wrap flag" is the DECAWM mode, which DECSC does
 * not save — and foot 1.28 measured the same. Until 0.1.0-48 the restore went through st_move_to_abs(), which
 * clears the flag, so the next character overwrote the last cell instead of
 * starting the next line. Measured in a real window, `CSI 5;999 H` `x` `ESC 7`
 * `CSI H` `abc` `ESC 8` `Y`: foot reports 6;2, syntty reported 5;<width>.
 *
 * It comes back only if the cursor came back to the LAST COLUMN: a pending
 * wrap means the cursor is parked there, and the print path relies on it.
 *
 * ⚠ THE POSITION AND THE WRAP ARE KEPT IN THE GRID, not here, since 0.1.0-49.
 * A resize reflows the primary screen, and a saved cursor left behind at its
 * old coordinates restores onto whatever text has moved there since:
 * narrowed from 237 columns to 125, a cursor saved just after the last
 * character of a line went back to the OLD row, and the next character
 * landed at the start of the row below; foot writes it in the cell after
 * that character, where the line now ends. st_grid_resize carries it with
 * the text, as it carries the live one, and settles the owed wrap the way
 * foot does. The style stays here; it is the parser's, and a resize does
 * not change it.
 *
 * ⚠ ONE SAVED CURSOR PER SCREEN, since 0.1.0-50: each screen saves to and
 * restores from its own. Until then one slot served both, so a full-screen
 * program's ESC 7 replaced the shell's, and an ESC 8 on the alternate
 * screen with nothing saved there went to wherever the shell had saved.
 * xterm keeps `sc[whichBuf]` and foot a `saved_cursor` per grid; a slot
 * never saved to restores home and plain, as both do. 1049 saves into and
 * restores from the primary's, as both do (since 0.1.0-51; set_mode). */
static void save_cursor(st_vt_t *vt)
{
	st_grid_t *g = vt->g;
	int s = g->on_alt;
	g->saved[s].cx     = g->cx;
	g->saved[s].cy     = g->cy;
	g->saved[s].wrap   = g->wrap_next;
	vt->saved_style[s] = vt->style;
}

static void restore_cursor(st_vt_t *vt)
{
	st_grid_t *g = vt->g;
	int s = g->on_alt;
	vt->style = vt->saved_style[s];
	g->cur_style = st_style_intern(g, &vt->style);
	st_move_to_abs(g, g->saved[s].cx, g->saved[s].cy);
	g->wrap_next = g->saved[s].wrap && g->cx == g->cols - 1;
}

/* ── CSI dispatch ───────────────────────────────────────────────────────── */

static void csi_dispatch(st_vt_t *vt, uint8_t final)
{
	st_grid_t *g = vt->g;

	/* ⚠ SO DOES AN INTERMEDIATE BYTE, and none of the sequences that carry one
	 * is implemented. Until 0.1.0-45 this function never looked: the final
	 * byte alone chose the handler, so DECCARA (`CSI t;l;b;r;attr $ r`, a
	 * rectangle's attributes) SET THE SCROLL REGION, SR (`CSI n SP A`, scroll
	 * right) moved the cursor UP, SL (`CSI n SP @`) inserted blanks, and
	 * DECSCUSR (`CSI n SP q`, the cursor shape every vi-mode shell sends) was
	 * one 'q' away from XTVERSION. Every one of them is now counted and left
	 * alone — which is what a terminal that lacks them should do. */
	if (vt->intermediate) {
		vt->unhandled_csi++;
		return;
	}

	/* A PRIVATE prefix makes it a different sequence, not the same one with a
	 * decoration. `ESC[>4;2m` is XTMODKEYS and has nothing to do with SGR —
	 * falling through to the colour handler applied "4" as underline and "2"
	 * as dim to everything the program printed afterwards. Only the mode
	 * setters, the keyboard protocol, DECXCPR (`CSI ? 6 n`), DA2 (`CSI > c`)
	 * and XTVERSION (`CSI > q`) have a private form this stage understands —
	 * and each tests the prefix itself. */
	if (vt->priv && final != 'h' && final != 'l' && final != 'u' && final != 'n'
	    && final != 'c' && final != 'q') {
		vt->unhandled_csi++;
		return;
	}

	/* ── the kitty keyboard protocol's control sequences ────────────────────
	 *
	 * Four sequences, told apart ONLY by their private prefix — `CSI > 1 u`
	 * and `CSI < 1 u` and `CSI = 1 u` are three different operations that
	 * differ by one byte. This is the same trap as `ESC[>4;2m` above, which is
	 * why they are handled here, before the switch, rather than under case 'u'
	 * where the prefix would have to be re-tested.
	 *
	 * The protocol is PROGRESSIVE: a program declares which enhancements it
	 * wants, and a terminal that only understands some of them still says so
	 * honestly rather than claiming all of them. Programs push their flags on
	 * entry and pop on exit, so a program that crashes does not leave the
	 * terminal in a mode the shell cannot use — which is exactly why the stack
	 * exists and why popping past the bottom must be harmless. */
	if (final == 'u' && vt->priv) {
		switch (vt->priv) {
		case '?':
			/* Query. The answer is what we ACTUALLY implement, never what was
			 * asked for: a terminal that echoes the request back claims
			 * support for enhancements it does not have, and the program then
			 * sends key encodings it will never be able to read. */
			vt_reply(vt, "\033[?%uu", (unsigned)(vt_kbd_flags(vt) & KKP_SUPPORTED));
			break;
		case '>': {
			unsigned f = (unsigned)param(vt, 0, 0) & KKP_SUPPORTED;
			if (vt->kkp_depth < VT_KKP_DEPTH - 1)
				vt->kkp_stack[++vt->kkp_depth] = (uint8_t)f;
			else
				vt->kkp_overflow++;   /* counted, not silently dropped */
			break;
		}
		case '<': {
			int n = param(vt, 0, 1);
			/* Popping an empty stack is a no-op, not an error. It is what a
			 * program does when it pops on exit having failed to push on
			 * entry, and the base state is the correct place to land. */
			while (n-- > 0 && vt->kkp_depth > 0)
				vt->kkp_depth--;
			break;
		}
		case '=': {
			unsigned f = (unsigned)param(vt, 0, 0) & KKP_SUPPORTED;
			int mode = param(vt, 1, 1);
			uint8_t *cur = &vt->kkp_stack[vt->kkp_depth];
			if      (mode == 1) *cur = (uint8_t)f;
			else if (mode == 2) *cur |= (uint8_t)f;
			else if (mode == 3) *cur &= (uint8_t)~f;
			break;
		}
		default:
			vt->unhandled_csi++;
			break;
		}
		return;
	}

	switch (final) {
	case '@': st_insert_chars(g, param(vt, 0, 1)); break;
	case 'A': st_move_by(g, 0, -param(vt, 0, 1)); break;
	case 'B': st_move_by(g, 0,  param(vt, 0, 1)); break;
	case 'C': st_move_by(g,  param(vt, 0, 1), 0); break;
	case 'D': st_move_by(g, -param(vt, 0, 1), 0); break;
	/* ⚠ _abs, NOT st_move_to: these rows come from g->cy, which is already a
	 * screen row. st_move_to would add the region top again under DECOM —
	 * see st_move_to_abs. The two restores below are the same case. */
	case 'E': st_move_to_abs(g, 0, g->cy + param(vt, 0, 1)); break;
	case 'F': st_move_to_abs(g, 0, g->cy - param(vt, 0, 1)); break;
	case 'G':
	case '`': st_move_to_abs(g, param(vt, 0, 1) - 1, g->cy); break;
	case 'H':
	case 'f': st_move_to(g, param(vt, 1, 1) - 1, param(vt, 0, 1) - 1); break;
	case 'I': st_tab(g, param(vt, 0, 1)); break;
	case 'J': st_erase_display(g, param_raw(vt, 0)); break;
	case 'K': st_erase_line(g, param_raw(vt, 0)); break;
	case 'L': st_insert_lines(g, param(vt, 0, 1)); break;
	case 'M': st_delete_lines(g, param(vt, 0, 1)); break;
	case 'P': st_delete_chars(g, param(vt, 0, 1)); break;
	case 'S': st_scroll_up(g, param(vt, 0, 1)); break;
	case 'T': st_scroll_down(g, param(vt, 0, 1)); break;
	case 'X': st_erase_chars(g, param(vt, 0, 1)); break;
	case 'a': st_move_by(g, param(vt, 0, 1), 0); break;
	case 'd': st_move_to(g, g->cx, param(vt, 0, 1) - 1); break;
	case 'e': st_move_by(g, 0, param(vt, 0, 1)); break;
	case 'h': set_mode(vt, true); break;
	case 'l': set_mode(vt, false); break;
	case 'm': sgr(vt); break;
	case 'n': dsr(vt); break;
	/* DECSTBM. A missing or zero bottom is the last row, and a bottom past the
	 * screen is clamped to it — both xterm's reading.
	 *
	 * ⚠ AN INVALID REGION IS IGNORED, NOT RESET. A bottom that is not below
	 * the top (`CSI 10;5 r`, a one-line `CSI 5;5 r`, a top past the screen)
	 * leaves the region AND the cursor exactly as they were — xterm's
	 * `if (bot > top)` (charproc.c, CASE_DECSTBM), and foot 1.28 measured the
	 * same. Until 0.1.0-43 syntty reset the region to the whole screen and
	 * homed the cursor, so one bad sequence undid a program's pane layout.
	 * The check lives HERE, not in st_set_region(): RIS calls that too, and a
	 * reset must always land on the full screen. Counted, like any sequence
	 * that asked for nothing we do. */
	case 'r': {
		int top = param(vt, 0, 1) - 1;
		int bot = param(vt, 1, g->rows) - 1;
		if (bot > g->rows - 1)
			bot = g->rows - 1;
		if (bot > top)
			st_set_region(g, top, bot);
		else
			vt->unhandled_csi++;
		break;
	}
	case 's': save_cursor(vt);    break;
	case 'u': restore_cursor(vt); break;
	case 'c': device_attributes(vt); break;
	case 'q': xtversion(vt); break;
	default:
		/* COUNTED, not silently dropped. A stage with no renderer cannot
		 * tell "drew nothing" from "was never asked", so the parser keeps
		 * the tally and `syntty dump --stats` prints it. */
		vt->unhandled_csi++;
		break;
	}
}

static void esc_dispatch(st_vt_t *vt, uint8_t b)
{
	st_grid_t *g = vt->g;
	switch (b) {
	case '7': save_cursor(vt);    break;
	case '8': restore_cursor(vt); break;
	case 'D': st_newline(g); break;
	case 'E': st_carriage_return(g); st_newline(g); break;
	case 'M':
		if (g->cy == g->top)
			st_scroll_down(g, 1);
		else if (g->cy > 0)
			g->cy--;
		break;
	/* RIS — reset to the power-on state.
	 *
	 * ⚠ THE MODES ARE THE WHOLE POINT OF IT, and they were not being cleared.
	 * `reset` is what somebody types after a full-screen program has died
	 * without cleaning up, and what it has to undo is exactly this group: a
	 * crashed vim leaves mouse reporting on, so every click types `<0;40;12M`
	 * at the shell, and leaves DECCKM on, so every arrow key arrives in a
	 * shape the shell's line editor was not expecting. Clearing the screen and
	 * the attributes — which is all this did — fixes neither, and `reset`
	 * appearing not to work is how somebody ends up closing the window. */
	case 'c':
		/* ⚠ OFF THE ALTERNATE SCREEN FIRST, which until 0.1.0-50 this
		 * stayed on: `reset` after an editor died left the terminal on the
		 * editor's screen, and the next ?1049l brought back the shell's old
		 * text over the new session. xterm's reset leaves it (charproc.c,
		 * ReallyReset: FromAlternate) and so does foot (DECRQM ?1049 answers
		 * set before the reset, reset after). Not through the 1049 restore:
		 * everything it would restore is reset below. The alternate screen
		 * is cleared on its next entry, so nothing of the editor survives. */
		if (g->on_alt)
			st_grid_alt_screen(g, false);
		/* ⚠ AND THE COLOUR BEFORE THE ERASE. The erase paints with the
		 * current style, as every erase must (BCE); with the reset after
		 * it, as until 0.1.0-50, a program that died with a background set
		 * left the whole screen in it — `ESC [41m ESC c` gave a red
		 * window. xterm resets the colours first (reset_SGR_Colors, ahead
		 * of the ClearScreen). */
		memset(&vt->style, 0, sizeof vt->style);
		g->cur_style = st_style_intern(g, &vt->style);
		st_erase_display(g, 2);
		st_move_to(g, 0, 0);
		g->autowrap = true;
		st_set_region(g, 0, g->rows - 1);
		g->app_cursor      = false;
		g->cursor_visible  = true;
		g->mouse_mode      = 0;
		g->mouse_sgr       = false;
		g->bracketed_paste = false;
		g->origin          = false;
		/* ⚠ AND THE SAVED CURSOR, which until 0.1.0-49 outlived the reset:
		 * ESC 8 after `reset` went back to where the dead program had saved
		 * it, in its colour. xterm's reset ends by saving the cursor it has
		 * just homed (charproc.c, ReallyReset: CursorSet(0,0), CursorSave),
		 * and foot measured the same: 1;1 where this answered 5;10. Both
		 * screens' slots (foot homes both), to what a new terminal starts
		 * with: home, plain, no wrap owed — all zeroes. Plain as xterm's
		 * save is; foot keeps the old colour in the slot. */
		memset(g->saved, 0, sizeof g->saved);
		memset(vt->saved_style, 0, sizeof vt->saved_style);
		break;
	default:
		vt->unhandled_esc++;
		break;
	}
}

/* ── control characters ─────────────────────────────────────────────────── */

static void exec_c0(st_vt_t *vt, uint8_t b)
{
	switch (b) {
	case 0x07: break;                          /* BEL */
	case 0x08: st_backspace(vt->g); break;
	case 0x09: st_tab(vt->g, 1); break;
	case 0x0A:
	case 0x0B:
	case 0x0C: st_newline(vt->g); break;
	case 0x0D: st_carriage_return(vt->g); break;
	default: break;
	}
}

/* ── the printable fast path ────────────────────────────────────────────── */

/* How many bytes from p are plain printable ASCII. This is the loop that
 * decides the throughput number, and it is deliberately the simplest thing
 * that can be vectorised without changing any of its callers. */
static size_t ascii_run(const uint8_t *p, size_t n)
{
	size_t i = 0;
	while (i < n && p[i] >= 0x20 && p[i] < 0x7F)
		i++;
	return i;
}

/* Write a clipped run straight into the current row: no wrap test, no width
 * lookup, no function call per character. The caller has already guaranteed
 * the run fits.
 *
 * ⚠ IT STILL HAS TO MARK THE ROW DIRTY. This is the path essentially all
 * ordinary output takes, and for three releases it was the one path that wrote
 * cells without saying so — st_grid_putc marks, every erase marks, every
 * scroll marks a whole range, and the fast path silently did not. Rows written
 * by it were therefore never repainted, and the only reason a terminal was
 * usable at all is that something ELSE happened to dirty most of them: the
 * cursor forces the row it left and the row it arrived at, and the cursor
 * lands on almost every row when output arrives a few bytes at a time.
 *
 * It arrives a few bytes at a time in the TESTS. A pty read is 256 KB, so a
 * command that prints a block of text lands whole, the cursor touches only the
 * first row and the last, and every row between them is written and never
 * drawn — until a keystroke, a scroll or a drag-select dirties it and the text
 * appears all at once, as if it had been hiding. That is what `syntty about`
 * under a real compositor looked like: three visible lines out of nineteen.
 *
 * ⚠ AND IT IS WHY `damage-check --split=3` PASSED. Small chunks are harsher
 * for a missed MARK — a later chunk covering the same row hides one — but they
 * are the wrong tool for a missed row entirely, because they hand the cursor
 * to every row in turn and it does the marking the grid failed to do. The
 * suite now checks a single whole-stream feed as well, which is what a pty
 * actually delivers. */
static void put_run(st_grid_t *g, const uint8_t *p, size_t n)
{
	st_row_t *row = &g->screen[g->cy];
	row->dirty = true;
	if (g->cx + n > row->hi)
		row->hi = (uint16_t)(g->cx + n);
	st_cell_t *cells = row->cells + g->cx;
	uint16_t style = g->cur_style;
	for (size_t i = 0; i < n; i++) {
		cells[i].cp = p[i];
		cells[i].style = style;
		cells[i].width = 1;
		cells[i].flags = 0;
	}
	g->cx = (uint16_t)(g->cx + n);
}

/* ── the machine ────────────────────────────────────────────────────────── */

void st_vt_feed(st_vt_t *vt, const uint8_t *buf, size_t len)
{
	st_grid_t *g = vt->g;
	size_t i = 0;

	while (i < len) {
		uint8_t b = buf[i];

		if (vt->state == VT_GROUND && vt->utf_need == 0 &&
		    b >= 0x20 && b < 0x7F) {
			/* Take the whole printable run, clipped to what is left on the
			 * line. Everything about this branch exists to avoid touching
			 * the state machine 2.6 million times per benchmark. */
			size_t run = ascii_run(buf + i, len - i);
			while (run > 0) {
				if (g->wrap_next && g->autowrap) {
					g->screen[g->cy].wrapped = true;
					st_carriage_return(g);
					st_newline(g);
				}
				size_t room = (size_t)(g->cols - g->cx);
				if (room == 0) {   /* autowrap off: overwrite the last cell */
					st_put(g, buf[i], 1);
					i++; run--;
					continue;
				}
				size_t take = run < room ? run : room;
				put_run(g, buf + i, take);
				i += take;
				run -= take;
				if (g->cx >= g->cols) {
					g->cx = (uint16_t)(g->cols - 1);
					/* The cursor parks on the last column and the wrap
					 * happens on the NEXT character, not now: a line that
					 * exactly fills the width must not leave a blank row
					 * behind it. */
					g->wrap_next = true;
				}
			}
			continue;
		}

		i++;

		/* C0 controls are executed from any state except the string ones —
		 * a BEL inside an OSC terminates it, and a CR inside a CSI really
		 * does move the cursor on every terminal worth matching. */
		/* ⚠ THE STATES THAT SWALLOW THEIR OWN CONTROL BYTES must be listed
		 * here, and APC is one of them. Without it the C0 handler steals the
		 * ESC that TERMINATES the sequence: the payload accumulates, the
		 * terminator never arrives, and the collected bytes are silently
		 * dropped while the parser wanders off into VT_ESC. The symptom is a
		 * graphics protocol that answers nothing at all. */
		if (b < 0x20 && vt->state != VT_OSC && vt->state != VT_DCS_IGNORE
		    && vt->state != VT_APC && vt->state != VT_APC_ESC) {
			if (b == 0x1B) {
				vt->state = VT_ESC;
				vt_reset_params(vt);
				vt->utf_need = 0;
				continue;
			}
			exec_c0(vt, b);
			continue;
		}

		switch (vt->state) {
		case VT_GROUND: {
			/* UTF-8. Anything malformed becomes U+FFFD and resynchronises on
			 * the next lead byte — a decoder that swallowed the following
			 * bytes would turn one bad byte into a lost word. */
			if (vt->utf_need > 0) {
				if ((b & 0xC0) != 0x80) {
					st_put(g, 0xFFFD, 1);
					vt->utf_need = 0;
					i--;             /* reconsider this byte as a lead */
					continue;
				}
				vt->utf_cp = (vt->utf_cp << 6) | (uint32_t)(b & 0x3F);
				if (++vt->utf_seen == vt->utf_need) {
					uint32_t cp = vt->utf_cp;
					vt->utf_need = 0;
					st_put(g, cp, st_char_width(cp));
				}
				continue;
			}
			if (b < 0x80) {
				if (b == 0x7F)
					continue;        /* DEL is not a character */
				st_put(g, b, 1);
			} else if ((b & 0xE0) == 0xC0) {
				vt->utf_cp = (uint32_t)(b & 0x1F); vt->utf_need = 1; vt->utf_seen = 0;
			} else if ((b & 0xF0) == 0xE0) {
				vt->utf_cp = (uint32_t)(b & 0x0F); vt->utf_need = 2; vt->utf_seen = 0;
			} else if ((b & 0xF8) == 0xF0) {
				vt->utf_cp = (uint32_t)(b & 0x07); vt->utf_need = 3; vt->utf_seen = 0;
			} else {
				st_put(g, 0xFFFD, 1);
			}
			break;
		}

		case VT_ESC:
			/* ⚠ ESC, ANY NUMBER OF INTERMEDIATES (0x20-0x2F), ONE FINAL. Until
			 * 0.1.0-45 only the charset designators `( ) * +` were known as
			 * intermediates; any other — `#`, `%`, space — went to
			 * esc_dispatch() AS the final, and the real final was then
			 * PRINTED. `ESC # 8` (DECALN) left an "8" on the screen, `ESC % G`
			 * (select UTF-8) a "G", `ESC SP F` (7-bit replies) an "F". Now
			 * every intermediate is collected and the final consumes the
			 * whole sequence. None of these is implemented: the designations
			 * (`( ) * + - . /`, charsets — syntty draws UTF-8 only) are taken
			 * silently, because `ESC ( B` is in every terminfo's sgr0 and
			 * counting it would bury the real misses; the rest are counted. */
			if (b >= 0x20 && b <= 0x2F) {
				if (!vt->intermediate)
					vt->intermediate = (char)b;   /* the first names the family */
				continue;                         /* still VT_ESC: final is next */
			}
			if (vt->intermediate) {
				if (!strchr("()*+-./", vt->intermediate))
					vt->unhandled_esc++;
				vt->intermediate = 0;
				vt->state = VT_GROUND;
				break;
			}
			if (b == '[') { vt_reset_params(vt); vt->state = VT_CSI_ENTRY; }
			else if (b == ']') {
				vt->osc_len = 0;
				vt->osc_over = false;
				vt->state = VT_OSC;
			}
			else if (b == '_') {
				/* APC. Everything else in this family is still swallowed —
				 * DCS, SOS and PM have no meaning here — but APC is where the
				 * graphics protocol lives, so it is COLLECTED. */
				vt->apc_len = 0;
				vt->apc_over = false;
				vt->state = VT_APC;
			} else if (b == 'P' || b == 'X' || b == '^') {
				vt->state = VT_DCS_IGNORE;
			} else {
				esc_dispatch(vt, b);
				vt->state = VT_GROUND;
			}
			break;

		case VT_CSI_ENTRY:
		case VT_CSI_PARAM:
			if (b >= '0' && b <= '9') {
				if (vt->nparams == 0) vt->nparams = 1;
				if (vt->nparams <= VT_MAX_PARAMS) {
					int *p = &vt->params[vt->nparams - 1];
					if (*p < 100000000)
						*p = *p * 10 + (b - '0');
				}
				vt->param_seen = true;
				vt->state = VT_CSI_PARAM;
			} else if (b == ';' || b == ':') {
				if (vt->nparams == 0) vt->nparams = 1;
				if (vt->nparams < VT_MAX_PARAMS) {
					/* ':' opens a SUBPARAMETER of the one before it —
					 * see `sub` in syntty.h and sgr(). */
					if (b == ':')
						vt->sub |= 1u << vt->nparams;
					vt->params[vt->nparams++] = 0;
				}
				vt->state = VT_CSI_PARAM;
			} else if (b >= '<' && b <= '?') {
				vt->priv = (char)b;
				vt->state = VT_CSI_PARAM;
			} else if (b >= 0x20 && b <= 0x2F) {
				vt->intermediate = (char)b;
				vt->state = VT_CSI_INTERMEDIATE;
			} else if (b >= 0x40 && b <= 0x7E) {
				csi_dispatch(vt, b);
				vt->state = VT_GROUND;
			} else {
				vt->state = VT_CSI_IGNORE;
			}
			break;

		case VT_CSI_INTERMEDIATE:
			if (b >= 0x40 && b <= 0x7E) {
				csi_dispatch(vt, b);
				vt->state = VT_GROUND;
			} else if (b < 0x20 || b > 0x2F) {
				vt->state = VT_CSI_IGNORE;
			}
			break;

		case VT_CSI_IGNORE:
			if (b >= 0x40 && b <= 0x7E)
				vt->state = VT_GROUND;
			break;

		case VT_OSC:
			if (b == 0x07) {
				osc_dispatch(vt, true);
				vt->state = VT_GROUND;
			} else if (b == 0x1B) {
				vt->state = VT_OSC_ESC;
			} else if (vt->osc_len < VT_OSC_MAX - 1) {
				vt->osc[vt->osc_len++] = (char)b;
			} else {
				/* Past the buffer. The rest of the string is still consumed —
				 * the terminator has to be found or the parser would treat the
				 * remainder as text — but the whole sequence is discarded when
				 * it arrives. */
				vt->osc_over = true;
			}
			break;

		case VT_OSC_ESC:
			osc_dispatch(vt, false);
			/* ESC \ ends it; ESC anything-else means the string was
			 * abandoned and that byte starts a new sequence. */
			vt->state = VT_GROUND;
			if (b != '\\')
				i--;
			break;

		case VT_APC:
			if (b == 0x1B) {
				vt->state = VT_APC_ESC;
				break;
			}
			/* Overlong is DROPPED, not truncated-and-parsed: half a control
			 * string parsed as if whole is how a truncated image id becomes a
			 * different image id. The sequence is still consumed to its
			 * terminator so the rest of the stream stays in step. */
			if (vt->apc_len < VT_APC_MAX)
				vt->apc[vt->apc_len++] = (char)b;
			else
				vt->apc_over = true;
			break;

		case VT_APC_ESC:
			if (b == '\\') {
				if (vt->apc_over) {
					vt->apc_dropped++;
				} else {
					vt->apc[vt->apc_len] = '\0';
					st_gfx_apc(vt, vt->apc, (size_t)vt->apc_len);
				}
				vt->state = VT_GROUND;
			} else {
				/* An ESC that was not the terminator is part of the payload —
				 * put it back and keep collecting. */
				if (vt->apc_len < VT_APC_MAX)
					vt->apc[vt->apc_len++] = 0x1B;
				vt->state = VT_APC;
				i--;
			}
			break;

		case VT_DCS_IGNORE:
			if (b == 0x1B)
				vt->state = VT_DCS_ESC;
			break;

		case VT_DCS_ESC:
			vt->state = VT_GROUND;
			if (b != '\\')
				i--;
			break;
		}
	}
}
