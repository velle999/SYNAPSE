/* syn-settings — AppArmor, the Security pane's second switch.
 *
 * WHAT THE SWITCH IS. AppArmor is built into Arch's kernels and left out of
 * their default LSM order (CONFIG_LSM=landlock,lockdown,yama,integrity,bpf),
 * so turning it on is a kernel command line change — an lsm= list with
 * apparmor in it — plus apparmor.service, which loads the profiles at boot.
 * Nothing changes until the next boot, so the row reports two things: what
 * the boot configuration says (the switch) and what this boot is running.
 * Snap is why it exists: without AppArmor snapd confines strict snaps only
 * partly, and says so.
 *
 * ⛔ bpf STAYS IN THE LIST. synguard's kernel enforcement — the switch above
 * this one, security.c — is a BPF-LSM program. An lsm= that names apparmor and
 * leaves out bpf boots a kernel with that gate silently gone. So the list
 * written here is the one the kernel is RUNNING, with apparmor inserted before
 * bpf, and an lsm= already on a line is edited in place — never replaced by a
 * list typed out in this file. (Arch's CONFIG_LSM is the fallback only when
 * securityfs cannot be read.)
 *
 * ⛔ IT EDITS WHERE THE COMMAND LINE COMES FROM, NOT THE BOOT MENU:
 *   limine        KERNEL_CMDLINE[…] in /etc/default/limine (syn-install
 *                 writes it), else /etc/kernel/cmdline — then limine-update
 *                 regenerates every kernel's entry from it. NOT a drop-in in
 *                 /etc/limine-entry-tool.d: a `+=` there makes the tool skip
 *                 /etc/kernel/cmdline, which leaves a command line of nothing
 *                 but lsm= and a machine that cannot find its root, and on a
 *                 syn-install machine /etc/default/limine's `=` overrides any
 *                 drop-in anyway.
 *   GRUB          GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub, then
 *                 grub-mkconfig.
 *   systemd-boot  the options line of every entry in loader/entries, plus
 *                 /etc/kernel/cmdline when it exists — kernel-install reads
 *                 it for every entry it writes later.
 * Writing happens only once the regenerating tool is known to be there, and
 * if regenerating fails every file is put back as it was.
 *
 * ⚠ AN EMPTY LINE IS NOT A COMMAND LINE. `KERNEL_CMDLINE[fallback]=` or an
 * empty /etc/kernel/cmdline mean "nothing set here" to their readers; giving
 * one a lone lsm= would turn "use the default" into "boot with no root=".
 * Those lines are left alone. (GRUB's _DEFAULT is the exception: it is
 * appended to _LINUX, so an empty one is still a safe place to add to.)
 *
 * ROOT, the way security.c gets it: `set apparmor on|off` re-runs this binary
 * under pkexec with --as-root, and the root half recomputes everything from
 * the files rather than trusting the unprivileged parent.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "synsettings.h"
#include "i18n.h"

#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>

#define AA_LIST_CAP 256
#define AA_MAX_SRC  32

/* ⚠ SEAMS, for the reason security.c's are: what this row says depends on how
 * THIS machine booted, and a test that read /sys would read the build box.
 * The boot files come from SYN_SETTINGS_BOOT_ROOT, boot.c's prefix. All of
 * them are cleared before a real write — see aa_apply(). */
static const char *lsm_path(void)
{
	return env_or("SYN_SETTINGS_LSM", "/sys/kernel/security/lsm");
}

static const char *module_path(void)
{
	return env_or("SYN_SETTINGS_APPARMOR_MODULE", "/sys/module/apparmor");
}

static const char *proc_cmdline_path(void)
{
	return env_or("SYN_SETTINGS_CMDLINE", "/proc/cmdline");
}

/* Built in or not. /sys/module/apparmor exists whenever the kernel has it,
 * enabled or not — its parameters/enabled says which, and the LSM list says
 * the same thing more usefully. */
static int kernel_has_apparmor(void)
{
	struct stat st;
	return stat(module_path(), &st) == 0 && S_ISDIR(st.st_mode);
}

static int refuse(const char *msg)
{
	fprintf(stderr, "syn-settings: %s\n", msg);
	return 2;
}

/* ── Comma lists ───────────────────────────────────────────────────────── */

static int list_has(const char *list, const char *item)
{
	size_t il = strlen(item);
	for (const char *p = list; p && *p; ) {
		size_t w = strcspn(p, ",");
		if (w == il && !strncmp(p, item, il)) return 1;
		p += w;
		if (*p == ',') p++;
	}
	return 0;
}

/* Append one item; one that would not fit is dropped whole, never cut. */
static void cat_item(char *out, size_t cap, size_t *o, const char *s, size_t n)
{
	if (*o + (*o ? 1 : 0) + n + 1 > cap) return;
	if (*o) out[(*o)++] = ',';
	memcpy(out + *o, s, n);
	*o += n;
	out[*o] = '\0';
}

static int item_is(const char *p, size_t w, const char *name)
{
	return name && strlen(name) == w && !strncmp(p, name, w);
}

/* `list` without `drop`, and without `drop2` when it is given. */
static void list_without(const char *list, const char *drop, const char *drop2,
                         char *out, size_t cap)
{
	size_t o = 0;
	out[0] = '\0';
	for (const char *p = list; p && *p; ) {
		size_t w = strcspn(p, ",");
		if (w && !item_is(p, w, drop) && !item_is(p, w, drop2))
			cat_item(out, cap, &o, p, w);
		p += w;
		if (*p == ',') p++;
	}
}

/* `list` with apparmor in it — just before bpf when bpf is there, so the
 * order the kernel stacks them in matches Arch's documented one, and at the
 * end when it is not. Already there: unchanged. */
static void list_with(const char *list, char *out, size_t cap)
{
	size_t o = 0;
	int placed = list_has(list, "apparmor");
	out[0] = '\0';
	for (const char *p = list; p && *p; ) {
		size_t w = strcspn(p, ",");
		if (w) {
			if (!placed && item_is(p, w, "bpf")) {
				cat_item(out, cap, &o, "apparmor", 8);
				placed = 1;
			}
			cat_item(out, cap, &o, p, w);
		}
		p += w;
		if (*p == ',') p++;
	}
	if (!placed) cat_item(out, cap, &o, "apparmor", 8);
}

/* The LSMs this boot is running, as securityfs lists them; "" when it cannot
 * be asked. */
static void running_lsms(char *out, size_t cap)
{
	char *s = slurp(lsm_path());
	snprintf(out, cap, "%s", s ? s : "");
	free(s);
	out[strcspn(out, " \t\r\n")] = '\0';
}

/* The list for a command line that has no lsm= of its own: the running order,
 * without capability (always first, never needs naming), with apparmor put in
 * or taken out. */
static void base_list(int on, char *out, size_t cap)
{
	char run[AA_LIST_CAP], trimmed[AA_LIST_CAP];
	running_lsms(run, sizeof run);
	if (!run[0]) snprintf(run, sizeof run, "landlock,lockdown,yama,integrity,bpf");
	list_without(run, "capability", "apparmor", trimmed, sizeof trimmed);
	if (on) list_with(trimmed, out, cap);
	else    snprintf(out, cap, "%s", trimmed);
}

/* ── Command lines ─────────────────────────────────────────────────────── */

struct buf { char *s; size_t len, cap; int oom; };

static void buf_add(struct buf *b, const char *s, size_t n)
{
	if (b->oom) return;
	if (b->len + n + 1 > b->cap) {
		size_t nc = b->cap ? b->cap * 2 : 256;
		while (nc < b->len + n + 1) nc *= 2;
		char *ns = realloc(b->s, nc);
		if (!ns) { b->oom = 1; return; }
		b->s = ns;
		b->cap = nc;
	}
	memcpy(b->s + b->len, s, n);
	b->len += n;
	b->s[b->len] = '\0';
}

static void buf_str(struct buf *b, const char *s) { buf_add(b, s, strlen(s)); }

/* The next blank-separated word, where a blank inside double quotes does not
 * separate — acpi_osi="Windows 2015" is one parameter. */
static int next_token(const char *s, size_t len, size_t *i, size_t *ts, size_t *te)
{
	size_t p = *i;
	while (p < len && (s[p] == ' ' || s[p] == '\t')) p++;
	if (p >= len) return 0;
	*ts = p;
	int q = 0;
	while (p < len && (q || (s[p] != ' ' && s[p] != '\t'))) {
		if (s[p] == '"') q = !q;
		p++;
	}
	*te = p;
	*i = p;
	return 1;
}

static int is_lsm_token(const char *s, size_t ts, size_t te)
{
	return te - ts >= 4 && !strncmp(s + ts, "lsm=", 4);
}

/* Did this boot's command line set lsm= at all? If not, the running list is
 * the kernel's own default. */
static int proc_cmdline_has_lsm(void)
{
	char *c = slurp(proc_cmdline_path());
	if (!c) return 0;
	size_t len = strlen(c), i = 0, ts, te;
	int found = 0;
	while (!found && next_token(c, len, &i, &ts, &te))
		found = is_lsm_token(c, ts, te);
	free(c);
	return found;
}

/* Every lsm= in one command line, with apparmor put in or taken out. Spacing
 * and every other parameter are kept byte for byte; an lsm= left with nothing
 * in it goes, blank before it included. *had: was there an lsm= at all.
 * NULL only when out of memory. */
static char *edit_value(const char *v, size_t len, int on, int *had)
{
	struct buf b = { 0 };
	size_t i = 0, ts, te, prev = 0;
	int skip_sep = 0;

	buf_add(&b, "", 0);
	while (next_token(v, len, &i, &ts, &te)) {
		size_t mark = b.len;
		if (!skip_sep) buf_add(&b, v + prev, ts - prev);
		skip_sep = 0;
		prev = te;

		int lsm = is_lsm_token(v, ts, te);
		if (lsm) *had = 1;
		if (!lsm || te - ts - 4 >= AA_LIST_CAP) {
			buf_add(&b, v + ts, te - ts);
			continue;
		}
		size_t ll = te - ts - 4;
		char list[AA_LIST_CAP], edited[AA_LIST_CAP];
		memcpy(list, v + ts + 4, ll);
		list[ll] = '\0';
		if (on) list_with(list, edited, sizeof edited);
		else    list_without(list, "apparmor", NULL, edited, sizeof edited);
		if (edited[0]) {
			buf_str(&b, "lsm=");
			buf_str(&b, edited);
		} else if (!b.oom) {
			b.len = mark;
			b.s[mark] = '\0';
			if (mark == 0) skip_sep = 1;
		}
	}
	if (!skip_sep) buf_add(&b, v + prev, len - prev);
	if (b.oom) { free(b.s); return NULL; }
	return b.s;
}

enum aa_fmt { AA_WHOLE, AA_LIMINE, AA_GRUB, AA_SDB };

struct aa_line {
	char  *text;        /* the line, without its newline */
	int    has;         /* carries a command line */
	size_t vs, ve;      /* the value, quotes excluded */
	char   key[64];     /* lines with one key build one command line */
	int    prio;        /* the highest in a key gets a new lsm= */
	char  *val;         /* the edited value */
	int    had;         /* had an lsm= */
};

static int blank_span(const char *s, size_t a, size_t b)
{
	for (; a < b; a++) if (s[a] != ' ' && s[a] != '\t') return 0;
	return 1;
}

/* Where the command line is in one line of one format. */
static int locate(enum aa_fmt f, struct aa_line *l, int idx)
{
	const char *s = l->text;
	size_t len = strlen(s), p = strspn(s, " \t");

	switch (f) {
	case AA_WHOLE:
		/* /etc/kernel/cmdline: the whole file is the command line. */
		if (blank_span(s, p, len)) return 0;
		l->vs = 0;
		l->ve = len;
		snprintf(l->key, sizeof l->key, "cmdline");
		l->prio = idx;
		return 1;

	case AA_LIMINE: {
		static const char kw[] = "KERNEL_CMDLINE[";
		if (strncmp(s + p, kw, sizeof kw - 1)) return 0;
		size_t k = p + sizeof kw - 1, ke = k;
		while (s[ke] && s[ke] != ']') ke++;
		if (!s[ke]) return 0;
		size_t q = ke + 1;
		if (s[q] == '+') q++;
		if (s[q] != '=') return 0;
		snprintf(l->key, sizeof l->key, "%.*s", (int)(ke - k), s + k);
		l->vs = q + 1;
		l->prio = idx;
		break;
	}

	case AA_GRUB: {
		static const char d[] = "GRUB_CMDLINE_LINUX_DEFAULT=";
		static const char x[] = "GRUB_CMDLINE_LINUX=";
		if (!strncmp(s + p, d, sizeof d - 1)) {
			l->vs = p + sizeof d - 1;
			l->prio = 2;
		} else if (!strncmp(s + p, x, sizeof x - 1)) {
			l->vs = p + sizeof x - 1;
			l->prio = 1;
		} else
			return 0;
		snprintf(l->key, sizeof l->key, "grub");
		break;
	}

	case AA_SDB:
		if (strncmp(s + p, "options", 7) || (s[p + 7] != ' ' && s[p + 7] != '\t'))
			return 0;
		l->vs = p + 7 + strspn(s + p + 7, " \t");
		l->ve = len;
		snprintf(l->key, sizeof l->key, "entry");
		l->prio = idx;
		return 1;
	}

	/* The shell-style ones: trailing blanks off, then one pair of matching
	 * quotes, which stay in the line around the edited value. */
	size_t ve = len;
	while (ve > l->vs && (s[ve - 1] == ' ' || s[ve - 1] == '\t')) ve--;
	if (ve - l->vs >= 2 && (s[l->vs] == '"' || s[l->vs] == '\'') && s[ve - 1] == s[l->vs]) {
		l->vs++;
		ve--;
	}
	l->ve = ve;
	if (f == AA_LIMINE && blank_span(s, l->vs, l->ve)) return 0;
	return 1;
}

/* One file's text with every command line in it edited. `append` is the list
 * to give a command line that has no lsm= anywhere in its key, or NULL. For
 * GRUB with no command line at all, a _DEFAULT line is added. *found: how
 * many lines carry a command line. NULL only when out of memory. */
static char *edit_text(enum aa_fmt f, const char *text, int on, const char *append,
                       int *found)
{
	*found = 0;
	size_t nl = 1;
	for (const char *c = text; *c; c++) if (*c == '\n') nl++;
	struct aa_line *L = calloc(nl, sizeof *L);
	if (!L) return NULL;

	size_t n = 0, tlen = strlen(text);
	int ends_nl = tlen > 0 && text[tlen - 1] == '\n';
	char *res = NULL;
	const char *c = text;
	do {
		size_t w = strcspn(c, "\n");
		L[n].text = strndup(c, w);
		if (!L[n].text) goto out;
		n++;
		c += w;
		if (*c == '\n') c++;
	} while (*c);

	for (size_t i = 0; i < n; i++) {
		L[i].has = locate(f, &L[i], (int)i);
		if (!L[i].has) continue;
		(*found)++;
		L[i].val = edit_value(L[i].text + L[i].vs, L[i].ve - L[i].vs, on, &L[i].had);
		if (!L[i].val) goto out;
	}

	/* A key with no lsm= anywhere gets one, on its highest line. */
	if (append) {
		for (size_t i = 0; i < n; i++) {
			if (!L[i].has) continue;
			int had = 0, top = 1;
			for (size_t j = 0; j < n; j++) {
				if (!L[j].has || strcmp(L[j].key, L[i].key)) continue;
				had |= L[j].had;
				if (L[j].prio > L[i].prio) top = 0;
			}
			if (had || !top) continue;
			struct buf b = { 0 };
			size_t vl = strlen(L[i].val);
			buf_str(&b, L[i].val);
			if (vl && L[i].val[vl - 1] != ' ' && L[i].val[vl - 1] != '\t')
				buf_str(&b, " ");
			buf_str(&b, "lsm=");
			buf_str(&b, append);
			if (b.oom) { free(b.s); goto out; }
			free(L[i].val);
			L[i].val = b.s;
			L[i].had = 1;
		}
	}

	struct buf o = { 0 };
	buf_add(&o, "", 0);
	for (size_t i = 0; i < n; i++) {
		const char *s = L[i].text;
		if (!L[i].has) {
			buf_str(&o, s);
		} else {
			/* An unquoted GRUB value that now has a blank in it would be
			 * two shell words; quote it. */
			int wrap = f == AA_GRUB && (L[i].vs == 0 ||
			           (s[L[i].vs - 1] != '"' && s[L[i].vs - 1] != '\''))
			           && strpbrk(L[i].val, " \t");
			buf_add(&o, s, L[i].vs);
			if (wrap) buf_str(&o, "\"");
			buf_str(&o, L[i].val);
			if (wrap) buf_str(&o, "\"");
			buf_str(&o, s + L[i].ve);
		}
		if (i + 1 < n || ends_nl) buf_str(&o, "\n");
	}
	if (f == AA_GRUB && *found == 0 && append) {
		if (o.len && o.s[o.len - 1] != '\n') buf_str(&o, "\n");
		buf_str(&o, "GRUB_CMDLINE_LINUX_DEFAULT=\"lsm=");
		buf_str(&o, append);
		buf_str(&o, "\"\n");
		*found = 1;
	}
	if (o.oom) free(o.s);
	else res = o.s;

out:
	for (size_t i = 0; i < nl; i++) { free(L[i].text); free(L[i].val); }
	free(L);
	return res;
}

/* ── The plan: which files, and what they become ───────────────────────── */

struct aa_src {
	char path[PATH_CAP];
	char *old, *new;
};

struct aa_plan {
	struct syn_boot bl;
	struct aa_src src[AA_MAX_SRC];
	int n;
	int changed;          /* sources the edit changes */
	int unreadable;       /* a source exists and could not be read */
	const char *why_not;  /* set when there is no plan at all */
};

static void plan_free(struct aa_plan *p)
{
	for (int i = 0; i < p->n; i++) { free(p->src[i].old); free(p->src[i].new); }
	p->n = 0;
}

/* Read one source and edit it. 1 when it carries a command line (and is now
 * in the plan), 0 when it does not, or does not exist. */
static int add_src(struct aa_plan *p, const char *path, enum aa_fmt f, int on,
                   const char *append)
{
	if (p->n >= AA_MAX_SRC) return 0;
	char *old = slurp(path);
	if (!old) {
		if (access(path, F_OK) == 0) p->unreadable = 1;
		return 0;
	}
	int found = 0;
	char *nw = edit_text(f, old, on, append, &found);
	if (!nw || !found) { free(old); free(nw); return 0; }
	struct aa_src *s = &p->src[p->n++];
	snprintf(s->path, sizeof s->path, "%s", path);
	s->old = old;
	s->new = nw;
	if (strcmp(old, nw)) p->changed++;
	return 1;
}

static int conf_name(const struct dirent *e)
{
	size_t l = strlen(e->d_name);
	return e->d_name[0] != '.' && l > 5 && !strcmp(e->d_name + l - 5, ".conf");
}

/* What `on` would write, for the one bootloader this machine has. 0 with a
 * plan, -1 with p->why_not saying why there is none. */
static int aa_plan(struct aa_plan *p, int on)
{
	memset(p, 0, sizeof *p);

	struct syn_boot bls[4];
	int nb = syn_boot_detect(bls, 4);
	if (nb == 0) {
		p->why_not = "no bootloader configuration found";
		return -1;
	}
	if (nb > 1) {
		p->why_not = "more than one bootloader is configured here, and which one "
		             "the firmware starts cannot be told — add apparmor to lsm= on "
		             "the kernel command line in the one you use";
		return -1;
	}
	p->bl = bls[0];

	/* A command line with no lsm= runs the kernel's default list. When that
	 * default already has apparmor (some kernels build it in), on needs
	 * nothing added and off needs a list written without it. */
	char run[AA_LIST_CAP], append[AA_LIST_CAP];
	running_lsms(run, sizeof run);
	int default_has = list_has(run, "apparmor") && !proc_cmdline_has_lsm();
	const char *app = NULL;
	if (on != default_has) {
		base_list(on, append, sizeof append);
		app = append;
	}

	const char *root = syn_boot_root();
	char path[PATH_CAP];

	switch (p->bl.kind) {
	case SYN_BL_LIMINE:
		snprintf(path, sizeof path, "%s/etc/default/limine", root);
		if (add_src(p, path, AA_LIMINE, on, app)) break;
		snprintf(path, sizeof path, "%s/etc/kernel/cmdline", root);
		if (add_src(p, path, AA_WHOLE, on, app)) break;
		p->why_not = "limine's entries take their command line from the running "
		             "system here, which is not a file Settings can change — put "
		             "it in /etc/kernel/cmdline first";
		return -1;

	case SYN_BL_GRUB:
		snprintf(path, sizeof path, "%s/etc/default/grub", root);
		if (add_src(p, path, AA_GRUB, on, app)) break;
		if (!app && !p->unreadable) break;   /* nothing to add, nothing there: already so */
		p->why_not = p->unreadable ? "/etc/default/grub cannot be read"
		                           : "/etc/default/grub is missing";
		return -1;

	case SYN_BL_SYSTEMD: {
		struct dirent **ents = NULL;
		int ne = scandir(p->bl.conf, &ents, conf_name, alphasort);
		if (ne < 0) {
			p->unreadable = 1;
			ne = 0;
		}
		for (int i = 0; i < ne; i++) {
			if (snprintf(path, sizeof path, "%s/%s", p->bl.conf, ents[i]->d_name)
			    < (int)sizeof path)
				add_src(p, path, AA_SDB, on, app);
			free(ents[i]);
		}
		free(ents);
		if (p->n == 0) {
			p->why_not = p->unreadable
			    ? "the boot entries cannot be read"
			    : "loader/entries holds no entry with an options line";
			return -1;
		}
		snprintf(path, sizeof path, "%s/etc/kernel/cmdline", root);
		add_src(p, path, AA_WHOLE, on, app);
		break;
	}

	default:
		p->why_not = "no bootloader configuration found";
		return -1;
	}
	return 0;
}

/* What the boot configuration says: 1 apparmor on every command line, 0 on
 * none, 2 on some, -1 cannot be read (the root half still can), -2 there is
 * nothing this switch could change. */
static int configured_state(void)
{
	struct aa_plan on, off;
	int r1 = aa_plan(&on, 1);
	int r2 = aa_plan(&off, 0);
	int st;
	if (r1 || r2)
		st = (on.unreadable || off.unreadable) ? -1 : -2;
	else if (on.unreadable || off.unreadable)
		st = -1;
	else if (!on.changed)
		st = 1;
	else if (!off.changed)
		st = 0;
	else
		st = 2;
	plan_free(&on);
	plan_free(&off);
	return st;
}

/* ── The row ───────────────────────────────────────────────────────────── */

void apparmor_rows(void)
{
	if (!kernel_has_apparmor()) {
		rec_row("switch\t%s\tunavailable\t-\t%s\t-", N_("AppArmor"),
		        N_("this kernel was built without AppArmor"));
		return;
	}

	char en[64] = "not installed", act[64] = "-";
	if (have_cmd("systemctl"))
		security_unit_state("apparmor.service", en, sizeof en, act, sizeof act);

	if (!have_cmd("apparmor_parser")) {
		rec_row("switch\t%s\tunavailable\t-\t%s\t-", N_("AppArmor"),
		        N_("needs the apparmor package, which holds the profiles and the tools that load them"));
		return;
	}

	char run[AA_LIST_CAP];
	running_lsms(run, sizeof run);
	int running = list_has(run, "apparmor");

	/* ⛔ A WHOLE SENTENCE PER BRANCH, as in security.c: the window looks up
	 * the whole cell, so a clause spliced in would be English everywhere. */
	const char *val, *detail, *action = "toggle:apparmor";
	switch (configured_state()) {
	case 1:
		val = "on";
		detail = running
		    ? N_("programs that ship an AppArmor profile run confined by it, Snap apps among them \xc2\xb7 turning it off asks for an administrator and takes effect at the next restart")
		    : N_("on from the next restart \xc2\xb7 this boot started without it");
		break;
	case 0:
		val = "off";
		detail = running
		    ? N_("off from the next restart \xc2\xb7 until then it still confines the programs it has profiles for")
		    : N_("Snap apps run with only part of their confinement \xc2\xb7 turning it on asks for an administrator, adds AppArmor to the kernel command line and takes effect at the next restart");
		break;
	case 2:
		val = "off";
		detail = N_("on for some boot entries and not others \xc2\xb7 turning it on adds it to every one");
		break;
	case -1:
		/* The boot files are root's to read here; what is running is still
		 * a true answer, and the root half reads the files itself. */
		val = running ? "on" : "off";
		detail = running
		    ? N_("programs that ship an AppArmor profile run confined by it, Snap apps among them \xc2\xb7 turning it off asks for an administrator and takes effect at the next restart")
		    : N_("Snap apps run with only part of their confinement \xc2\xb7 turning it on asks for an administrator, adds AppArmor to the kernel command line and takes effect at the next restart");
		break;
	default:
		val = running ? "on" : "off";
		detail = N_("the kernel command line on this machine is not in a file Settings can change \xc2\xb7 add apparmor to lsm= in the bootloader's configuration");
		action = "-";
		break;
	}

	rec_row("switch\t%s\t%s\t%s\t%s\t%s", N_("AppArmor"), val, act, detail, action);
	rec_row("unit\tapparmor.service\t%s\t%s\t%s\t-",
	        en, act, N_("loads the AppArmor profiles at boot"));
}

/* ── The write ─────────────────────────────────────────────────────────── */

/* --dry-run: each line that changes, as it will read. */
static void show_changes(const struct aa_src *s)
{
	const char *a = s->old, *b = s->new;
	while (*b) {
		size_t bw = strcspn(b, "\n"), aw = *a ? strcspn(a, "\n") : 0;
		if (!*a || aw != bw || strncmp(a, b, bw))
			printf("would write %s: %.*s\n", s->path, (int)bw, b);
		b += bw;
		if (*b == '\n') b++;
		if (*a) {
			a += aw;
			if (*a == '\n') a++;
		}
	}
}

static void restore(struct aa_plan *p, int upto)
{
	for (int i = 0; i < upto; i++) {
		if (!strcmp(p->src[i].old, p->src[i].new)) continue;
		if (write_atomic(p->src[i].path, p->src[i].old) != 0)
			fprintf(stderr, "syn-settings: could not put %s back — it still has "
			                "the new command line\n", p->src[i].path);
	}
}

/* The units: apparmor.service loads the profiles at boot; snapd's own loads
 * the snaps' profiles. Enabled, not started — with the LSM off they would
 * only be skipped by their ConditionSecurity. */
static int set_units(int on)
{
	const char *verb = on ? "enable" : "disable";
	char *a[] = { (char *)"systemctl", (char *)verb, (char *)"apparmor.service", NULL };
	int rc = run_or_show(a);
	if (access("/usr/lib/systemd/system/snapd.apparmor.service", F_OK) == 0) {
		char *b[] = { (char *)"systemctl", (char *)verb,
		              (char *)"snapd.apparmor.service", NULL };
		if (run_or_show(b) != 0) rc = 1;
	}
	return rc;
}

static int aa_apply(int on)
{
	if (!g_dry_run) {
		if (geteuid() != 0) return refuse("--as-root needs root");
		/* The seams steer what the test suite READS. A real write names
		 * real paths, whatever the environment said. */
		unsetenv("SYN_SETTINGS_BOOT_ROOT");
		unsetenv("SYN_SETTINGS_LSM");
		unsetenv("SYN_SETTINGS_APPARMOR_MODULE");
		unsetenv("SYN_SETTINGS_CMDLINE");
	}

	if (!kernel_has_apparmor())
		return refuse("this kernel was built without AppArmor");
	if (on && !have_cmd("apparmor_parser"))
		return refuse("install the apparmor package first — it holds the "
		              "profiles and the tools that load them");

	/* SELinux and Smack are, like AppArmor, the kind of LSM only one of
	 * which can run; whichever comes first in lsm= wins, and the other is
	 * silently not started. */
	char run[AA_LIST_CAP];
	running_lsms(run, sizeof run);
	if (on && (list_has(run, "selinux") || list_has(run, "smack")))
		return refuse("SELinux or Smack is running, and only one of them or "
		              "AppArmor can run at a time");

	struct aa_plan p;
	if (aa_plan(&p, on) != 0) {
		int rc = refuse(p.why_not);
		plan_free(&p);
		return rc;
	}
	if (p.unreadable) {
		plan_free(&p);
		return refuse("part of the boot configuration cannot be read, so it "
		              "cannot be changed safely");
	}

	/* The tool that turns the files into boot entries, checked BEFORE a
	 * file is touched. */
	if (p.changed && p.bl.kind == SYN_BL_LIMINE && !have_cmd("limine-update")) {
		plan_free(&p);
		return refuse("limine has no entry generator here — install "
		              "limine-mkinitcpio-hook, then switch this again");
	}
	if (p.changed && p.bl.kind == SYN_BL_GRUB && !have_cmd("grub-mkconfig")) {
		plan_free(&p);
		return refuse("grub-mkconfig is missing, and it is what turns "
		              "/etc/default/grub into boot entries");
	}

	for (int i = 0; i < p.n; i++) {
		struct aa_src *s = &p.src[i];
		if (!strcmp(s->old, s->new)) continue;
		if (g_dry_run) { show_changes(s); continue; }
		if (write_atomic(s->path, s->new) != 0) {
			restore(&p, i);
			plan_free(&p);
			return refuse("the boot configuration could not be written; "
			              "nothing was changed");
		}
	}

	if (p.changed) {
		int rc = 0;
		if (p.bl.kind == SYN_BL_LIMINE) {
			char *a[] = { (char *)"limine-update", NULL };
			rc = run_or_show_progress(a);
		} else if (p.bl.kind == SYN_BL_GRUB) {
			char *a[] = { (char *)"grub-mkconfig", (char *)"-o", p.bl.conf, NULL };
			rc = run_or_show_progress(a);
			if (rc == 0) syn_boot_grub_widen(p.bl.conf);
		}
		if (rc != 0) {
			restore(&p, p.n);
			plan_free(&p);
			return refuse("regenerating the boot entries failed; the command "
			              "line files were put back as they were");
		}
	}

	int urc = set_units(on);
	if (!g_dry_run) {
		if (p.changed)
			printf(on ? "AppArmor is on from the next restart\n"
			          : "AppArmor is off from the next restart\n");
		else
			printf(on ? "AppArmor was already on in the boot configuration\n"
			          : "AppArmor was already off in the boot configuration\n");
	}
	plan_free(&p);
	return urc;
}

/* `security apparmor on|off --as-root` — what pkexec runs. */
int apparmor_apply(const char *val)
{
	return aa_apply(!strcmp(val, "on"));
}
