/* alpmctx.c — libalpm handle setup and the transaction callbacks.
 *
 * SynapseOS Project — GPL-2.0-or-later
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#define _GNU_SOURCE
#include "synpkg.h"
#include "i18n.h"

#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

const char *sp_alpm_err(alpm_handle_t *h)
{
	return alpm_strerror(alpm_errno(h));
}

alpm_list_t *sp_syncdbs(alpm_handle_t *h)
{
	return alpm_get_syncdbs(h);
}

/* ── callbacks ──────────────────────────────────────────────────────────── */

/* ── WHICH FILES A FAILED DOWNLOAD COULD NOT GET ────────────────────────────
 *
 * libalpm says THAT a download failed (ALPM_EVENT_PKG_RETRIEVE_FAILED, then
 * ALPM_ERR_RETRIEVE from the commit) and never WHICH file: the names exist only
 * as download-callback results. Without this list an upgrade that died on one
 * file out of six hundred said "failed to retrieve some packages" and
 * "transaction failed: failed to retrieve some files", and nothing else, in the
 * terminal, the journal or pacman.log.
 *
 * Seen 2026-12-08 on an installed machine: one package's .sig failed once on
 * the mirror that had served the package (the only mirror libalpm asks for a
 * .sig, see sp_download_retry below), libalpm stopped queueing at the first
 * failure, and 312 packages sat un-upgraded behind a message that named none
 * of it.
 *
 * ⚠ COLLECTED ONLY BETWEEN PKG_RETRIEVE_START AND ITS END. libalpm reports
 * result -1 for an OPTIONAL file it could not get too: every refresh of an Arch
 * repository "fails" core.db.sig, because the mirrors carry no database
 * signature and DatabaseOptional says that is fine. A list that also gathered
 * the refresh would name those as the reason a later package download failed.
 * An optional package .sig (a repository set to `SigLevel = Optional`) can
 * still land here, and naming it is true: no mirror had it. */
static char **dl_failed;
static size_t n_dl_failed;
static bool dl_collecting;
/* Set when libalpm reports that the package download as a whole failed; read
 * by sp_download_retry() to tell a failed download from any other failure. */
static bool dl_phase_failed;

static void dl_failed_clear(void)
{
	for (size_t i = 0; i < n_dl_failed; i++)
		free(dl_failed[i]);
	free(dl_failed);
	dl_failed = NULL;
	n_dl_failed = 0;
}

static void dl_failed_note(const char *filename)
{
	if (!dl_collecting || !filename)
		return;
	for (size_t i = 0; i < n_dl_failed; i++)
		if (!strcmp(dl_failed[i], filename))
			return;
	dl_failed = xrealloc(dl_failed, (n_dl_failed + 1) * sizeof *dl_failed);
	dl_failed[n_dl_failed++] = xstrdup(filename);
}

/* libalpm's own messages: the server and the reason behind each failed
 * download ("failed retrieving file 'x' from host : The requested URL returned
 * error: 404"), a truncated file, a signature it could not check, a directory
 * whose permissions differ from the package's. pacman's CLI prints every
 * ERROR and WARNING; without a callback libalpm prints none of them, and synpkg
 * had none.
 *
 * ⚠ ONLY ERRORS UNDER --tsv. The window shows the FIRST stderr line of a
 * failed transaction as its reason (data/synpkg.qml, actProc), so a warning
 * that came first, such as a mirror that failed before the next one served the
 * file, would stand in for the real cause. In a terminal both levels print,
 * as pacman prints them.
 *
 * The download half runs in a sandboxed child when DownloadUser is set, and
 * libalpm forwards that child's log lines to this callback through a pipe
 * (lib/libalpm/sandbox.c, _alpm_sandbox_cb_log), so they arrive here as well. */
static void cb_log(void *ctx, alpm_loglevel_t level, const char *fmt,
                   va_list args)
{
	(void)ctx;
	const char *tag, *colour;
	if (level == ALPM_LOG_ERROR) {
		tag = "error:";
		colour = C_ERR();
	} else if (level == ALPM_LOG_WARNING && g_out != OUT_TSV) {
		tag = "warning:";
		colour = C_WARN();
	} else {
		return;
	}

	/* A download bar may be mid-line. Close it, or the message lands on top
	 * of it and the next redraw wipes it. */
	progress_end();
	fprintf(stderr, "%s%s%s ", colour, tag, C_RESET());
	vfprintf(stderr, fmt, args);
	size_t n = strlen(fmt);
	if (n == 0 || fmt[n - 1] != '\n')
		fputc('\n', stderr);
	fflush(stderr);
}

static void cb_event(void *ctx, alpm_event_t *event)
{
	(void)ctx;
	switch (event->type) {
	case ALPM_EVENT_CHECKDEPS_START:
		info("checking dependencies");
		break;
	case ALPM_EVENT_FILECONFLICTS_START:
		info("checking for file conflicts");
		break;
	case ALPM_EVENT_RESOLVEDEPS_START:
		info("resolving dependencies");
		break;
	case ALPM_EVENT_INTERCONFLICTS_START:
		info("looking for conflicting packages");
		break;
	case ALPM_EVENT_INTEGRITY_START:
		info("checking package integrity");
		break;
	case ALPM_EVENT_KEYRING_START:
		info("checking keyring");
		break;
	case ALPM_EVENT_PACKAGE_OPERATION_START: {
		alpm_event_package_operation_t *op = &event->package_operation;
		const char *verb = NULL;
		alpm_pkg_t *pkg = op->newpkg ? op->newpkg : op->oldpkg;
		switch (op->operation) {
		case ALPM_PACKAGE_INSTALL:   verb = "installing";   break;
		case ALPM_PACKAGE_UPGRADE:   verb = "upgrading";    break;
		case ALPM_PACKAGE_REINSTALL: verb = "reinstalling"; break;
		case ALPM_PACKAGE_DOWNGRADE: verb = "downgrading";  break;
		case ALPM_PACKAGE_REMOVE:    verb = "removing";     break;
		}
		if (verb && pkg)
			info("%s %s", verb, alpm_pkg_get_name(pkg));
		break;
	}
	case ALPM_EVENT_PACNEW_CREATED:
		/* Loud on purpose: a .pacnew nobody merges is how a config silently
		 * stops matching the package that owns it. */
		warn(_("new config saved as %s.pacnew — merge it"),
		     event->pacnew_created.file);
		break;
	case ALPM_EVENT_PACSAVE_CREATED:
		warn(_("config saved as %s.pacsave"), event->pacsave_created.file);
		break;
	case ALPM_EVENT_SCRIPTLET_INFO:
		fputs(event->scriptlet_info.line, stderr);
		break;
	case ALPM_EVENT_DB_RETRIEVE_FAILED:
		warn(_("failed to retrieve some databases"));
		break;
	case ALPM_EVENT_PKG_RETRIEVE_START:
		dl_failed_clear();
		dl_collecting = true;
		dl_phase_failed = false;
		break;
	case ALPM_EVENT_PKG_RETRIEVE_DONE:
		dl_collecting = false;
		dl_failed_clear();
		break;
	case ALPM_EVENT_PKG_RETRIEVE_FAILED:
		dl_collecting = false;
		dl_phase_failed = true;
		if (n_dl_failed == 0)
			warn(_("failed to retrieve some packages"));
		for (size_t i = 0; i < n_dl_failed; i++)
			warn(_("could not download %s"), dl_failed[i]);
		dl_failed_clear();
		break;
	case ALPM_EVENT_OPTDEP_REMOVAL:
		warn(_("%s optionally requires %s, which is being removed"),
		     alpm_pkg_get_name(event->optdep_removal.pkg),
		     event->optdep_removal.optdep->name);
		break;
	default:
		break;
	}
}

/* Every question gets an explicit answer. Defaulting by leaving `answer`
 * untouched means alpm takes the "no" branch silently, which turns "replace
 * package X with Y" into a transaction that quietly does not do what was asked.
 */
static void cb_question(void *ctx, alpm_question_t *question)
{
	(void)ctx;
	switch (question->type) {
	case ALPM_QUESTION_INSTALL_IGNOREPKG:
		/* Honour IgnorePkg — the user put it there. */
		question->install_ignorepkg.install = 0;
		break;
	case ALPM_QUESTION_REPLACE_PKG: {
		alpm_question_replace_t *q = &question->replace;
		info("replacing %s with %s/%s", alpm_pkg_get_name(q->oldpkg),
		     alpm_db_get_name(q->newdb), alpm_pkg_get_name(q->newpkg));
		q->replace = 1;
		break;
	}
	case ALPM_QUESTION_CONFLICT_PKG: {
		alpm_question_conflict_t *q = &question->conflict;
		/* Never resolve a conflict by removing something behind the user's
		 * back — that is how a package manager eats a working system. Refuse
		 * and let prepare() fail with a message naming both packages. */
		const char *p1 = alpm_pkg_get_name(q->conflict->package1);
		const char *p2 = alpm_pkg_get_name(q->conflict->package2);
		warn(_("%s conflicts with %s"), p1, p2);
		q->remove = g_noconfirm ? 0 : confirm("  remove %s?", p2);
		break;
	}
	case ALPM_QUESTION_CORRUPTED_PKG: {
		alpm_question_corrupted_t *q = &question->corrupted;
		warn(_("%s is corrupted (%s) — deleting"), q->filepath,
		     alpm_strerror(q->reason));
		q->remove = 1;
		break;
	}
	case ALPM_QUESTION_REMOVE_PKGS:
		/* Unresolvable deps. Skipping the packages is what pacman offers;
		 * refuse and surface it instead of half-completing. */
		question->remove_pkgs.skip = 0;
		break;
	case ALPM_QUESTION_SELECT_PROVIDER: {
		alpm_question_select_provider_t *q = &question->select_provider;
		/* First provider, matching pacman's non-interactive behaviour. */
		q->use_index = 0;
		break;
	}
	case ALPM_QUESTION_IMPORT_KEY: {
		alpm_question_import_key_t *q = &question->import_key;
		/* Importing a signing key is a trust decision. Auto-yes here would
		 * make every SigLevel setting on the box decorative. */
		q->import = confirm("import PGP key %s, \"%s\"?", q->fingerprint,
		                    q->uid);
		break;
	}
	default:
		break;
	}
}

/* alpm's progress callback fires per percent; in human mode we redraw one line,
 * in TSV mode we stay silent so the GUI's stdout carries records only.
 *
 * ⚠ THE COUNTER GOES IN THE LABEL, not beside the bar, and that is not a
 * cosmetic choice: progress.c owns the whole line so that it can decide how
 * much of it is bar, and a caller printing its own prefix first would be
 * writing into a width progress.c had already budgeted. So "(3/162) foo" is one
 * string handed over, and the KEY is the package alone — the counter changes
 * with every package and would reset the chomp on each one anyway, but naming
 * the package is what makes the reset mean something. */
static void cb_progress(void *ctx, alpm_progress_t kind, const char *pkg,
                        int percent, size_t howmany, size_t current)
{
	(void)ctx;
	(void)kind;
	if (g_out == OUT_TSV || !pkg)
		return;

	char label[256];
	snprintf(label, sizeof label, "(%zu/%zu) %s", current, howmany, pkg);
	progress_draw(pkg, label, percent);
}

/* Downloading is the LONGEST part of installing a kernel — a couple of hundred
 * megabytes — and it used to be the only part that said nothing at all: this
 * reported one line per file, after that file had arrived, and only under
 * --verbose. Everything watching from outside a terminal (syn-settings' Kernel
 * pane, which forwards this to its window) therefore showed a frozen status
 * line for minutes, which reads as a hung application rather than a download.
 *
 * So progress is reported as it happens, in the same shape and on the same
 * stream as cb_progress above — one redrawn line, stderr, flushed — and under
 * the same rule: silent in TSV mode, because there the GUI's stdout carries
 * records and nothing else.
 *
 * Throttled to whole percents. libcurl calls this per chunk, which on a fast
 * mirror is thousands of times a second; unthrottled it is a hot loop on a
 * flush, and for a reader that keeps a line of history it is a flood of
 * identical lines.
 */
static void cb_download(void *ctx, const char *filename,
                        alpm_download_event_type_t type, void *data)
{
	(void)ctx;
	/* The percent last PRINTED, and the file it belongs to. alpm interleaves
	 * parallel downloads, so the filename is part of the identity — without it
	 * two files at the same percent would suppress each other's lines. */
	static int last_pct = -1;
	static char last_file[256] = "";

	/* BEFORE the TSV return: the window needs the name as much as a terminal
	 * does, and the warning that carries it is printed in both modes. */
	if (type == ALPM_DOWNLOAD_COMPLETED && data &&
	    ((alpm_download_event_completed_t *)data)->result < 0)
		dl_failed_note(filename);

	if (g_out == OUT_TSV || !filename)
		return;

	switch (type) {
	case ALPM_DOWNLOAD_PROGRESS: {
		alpm_download_event_progress_t *p = data;
		if (!p || p->total <= 0)
			return;   /* unknown size: nothing honest to draw */

		int pct = (int)((p->downloaded * 100) / p->total);
		if (pct < 0) pct = 0;
		if (pct > 100) pct = 100;
		if (pct == last_pct && !strcmp(filename, last_file))
			return;
		last_pct = pct;
		snprintf(last_file, sizeof last_file, "%s", filename);

		progress_draw(filename, filename, pct);
		break;
	}
	case ALPM_DOWNLOAD_COMPLETED:
		/* Ends the redrawn line, so the next thing printed does not land on
		 * top of it. Named at verbose only, as before — the difference is
		 * that the line above it now existed.
		 *
		 * ⚠ progress_end() UNCONDITIONALLY, not `if (last_pct >= 0)`. A file
		 * served from the cache completes without ever reporting progress, so
		 * this callback is the only one that fires — and the old guard was the
		 * front-end's own idea of whether a line was open, which is now
		 * progress.c's to know. Asking it is idempotent; guessing was not. */
		progress_end();
		last_pct = -1;
		last_file[0] = '\0';
		if (g_verbose)
			fprintf(stderr, "  %sdownloaded%s %s\n", C_DIM(), C_RESET(), filename);
		fflush(stderr);
		break;
	default:
		break;
	}
}

/* ── handle ─────────────────────────────────────────────────────────────── */

static void register_repos(alpm_handle_t *h)
{
	size_t nrepos = 0;
	char **repos = pconf_repo_list(&nrepos);

	for (size_t i = 0; i < nrepos; i++) {
		alpm_db_t *db = alpm_register_syncdb(h, repos[i], pconf_siglevel(repos[i]));
		if (!db) {
			warn(_("could not register repo %s: %s"), repos[i], sp_alpm_err(h));
			continue;
		}

		char *servers = pconf_repo(repos[i], "Server");
		size_t nsrv = 0;
		char **srv = split(servers, '\n', &nsrv);
		for (size_t j = 0; j < nsrv; j++)
			if (*srv[j])
				alpm_db_add_server(db, srv[j]);
		if (nsrv == 0)
			warn(_("repo %s has no servers configured"), repos[i]);
		free(srv);
		free(servers);

		/* Usage gates what a repo may be used FOR (Sync/Search/Install/
		 * Upgrade). A repo the user restricted to Search must not become an
		 * upgrade source just because we registered it. */
		char *usage = pconf_repo(repos[i], "Usage");
		int flags = 0;
		size_t nu = 0;
		char **uw = split(usage, '\n', &nu);
		for (size_t j = 0; j < nu; j++) {
			if (!strcmp(uw[j], "All"))          flags |= ALPM_DB_USAGE_ALL;
			else if (!strcmp(uw[j], "Sync"))    flags |= ALPM_DB_USAGE_SYNC;
			else if (!strcmp(uw[j], "Search"))  flags |= ALPM_DB_USAGE_SEARCH;
			else if (!strcmp(uw[j], "Install")) flags |= ALPM_DB_USAGE_INSTALL;
			else if (!strcmp(uw[j], "Upgrade")) flags |= ALPM_DB_USAGE_UPGRADE;
		}
		alpm_db_set_usage(db, flags ? flags : ALPM_DB_USAGE_ALL);
		free(uw);
		free(usage);
	}

	pconf_free_list(repos, nrepos);
}

/* Returns how many values were actually applied, so a caller can tell an
 * empty directive apart from one pacman-conf failed to answer. */
static size_t add_lines(alpm_handle_t *h, const char *directive,
                        int (*add)(alpm_handle_t *, const char *))
{
	char *raw = pconf(directive);
	size_t n = 0, applied = 0;
	char **words = split(raw, '\n', &n);
	for (size_t i = 0; i < n; i++)
		if (*words[i]) {
			add(h, words[i]);
			applied++;
		}
	free(words);
	free(raw);
	return applied;
}

alpm_handle_t *sp_alpm_init(bool for_write)
{
	char *root   = pconf("RootDir");
	char *dbpath = pconf("DBPath");
	if (!*root) {
		free(root);
		root = xstrdup("/");
	}
	if (!*dbpath) {
		free(dbpath);
		dbpath = xstrdup("/var/lib/pacman/");
	}

	alpm_errno_t err = 0;
	alpm_handle_t *h = alpm_initialize(root, dbpath, &err);
	if (!h) {
		/* The common cause by far is the db lock held by a running pacman,
		 * so say that rather than only echoing alpm's terse string. */
		die(_("cannot open the package database (%s)\n"
		    "  is another package manager running?"), alpm_strerror(err));
	}
	free(root);
	free(dbpath);

	add_lines(h, "CacheDir",    alpm_option_add_cachedir);
	add_lines(h, "Architecture", alpm_option_add_architecture);
	add_lines(h, "IgnorePkg",   alpm_option_add_ignorepkg);
	add_lines(h, "IgnoreGroup", alpm_option_add_ignoregroup);
	add_lines(h, "NoUpgrade",   alpm_option_add_noupgrade);
	add_lines(h, "NoExtract",   alpm_option_add_noextract);

	/* HookDir is NOT optional decoration. alpm_initialize() seeds only
	 * /usr/share/libalpm/hooks/; the /etc/pacman.d/hooks/ drop-in dir is added
	 * by pacman's CLI, not by the library. Omitting it drops every hook a user
	 * or a package placed there — and because pacman resolves same-named hooks
	 * by letting the LAST directory win, an /etc drop-in that deliberately
	 * overrides an Arch hook does not merely go missing: the hook it was
	 * shadowing runs in its place, silently doing the wrong thing.
	 *
	 * That is not hypothetical. limine-mkinitcpio-hook ships
	 * /etc/pacman.d/hooks/90-mkinitcpio-install.hook to override Arch's hook of
	 * the same name, so that a kernel upgrade also copies the new kernel into
	 * the bootloader's entry directory. Upgrading linux-cachyos through synpkg
	 * ran Arch's hook instead: /boot got the new kernel, limine's pinned copy
	 * kept the old one, and the same transaction deleted that old kernel's
	 * module tree. The result boots to a dead initramfs with no warning
	 * anywhere, because the bootloader's hashes still match its stale files. */
	if (add_lines(h, "HookDir", alpm_option_add_hookdir) == 0) {
		/* pacman-conf absent or silent. Falling through with library defaults
		 * would quietly reintroduce exactly the bug above, so use pacman's own
		 * default instead of running with fewer hooks than the rest of the
		 * system assumes will fire. */
		alpm_option_add_hookdir(h, "/etc/pacman.d/hooks/");
	}

	char *gpgdir = pconf("GPGDir");
	if (*gpgdir)
		alpm_option_set_gpgdir(h, gpgdir);
	free(gpgdir);

	char *logfile = pconf("LogFile");
	if (*logfile)
		alpm_option_set_logfile(h, logfile);
	free(logfile);

	/* pacman's own default; without it every download is serialised and a
	 * full -Syu feels an order of magnitude slower than pacman for no reason. */
	char *par = pconf("ParallelDownloads");
	alpm_option_set_parallel_downloads(h, *par ? (unsigned)atoi(par) : 5);
	free(par);

	/* The sandbox user drops privileges for the download half of a
	 * transaction. Skipping it would silently make synpkg less safe than the
	 * pacman it replaces.
	 *
	 * The directive is "DownloadUser" in pacman.conf and the libalpm setter is
	 * "sandboxuser"; asking pacman-conf for the libalpm name gets a bare
	 * "unknown directive" warning and no user, which is exactly the silent
	 * downgrade this is here to prevent. */
	char *sandbox = pconf("DownloadUser");
	if (*sandbox)
		alpm_option_set_sandboxuser(h, sandbox);
	free(sandbox);

	/* ⛔ SIGNATURES — the same trap as HookDir above. libalpm's default for all
	 * three levels is 0, which verifies nothing; pacman's CLI sets them from
	 * [options]. Every repo without a SigLevel line of its own (core, extra and
	 * multilib on a stock pacman.conf) is registered with ALPM_SIG_USE_DEFAULT,
	 * which libalpm resolves to THIS. Before it was set, synpkg installed from
	 * those repos without checking a signature, and refreshed their databases
	 * without fetching one: blackarch.db was replaced and its .sig from the
	 * previous refresh stayed, so pacman called the pair invalid from then on.
	 *
	 * pacman-conf always prints [options] SigLevel, so an empty answer means it
	 * failed. Fail closed at Arch's shipped "Required DatabaseOptional", never
	 * at libalpm's 0. The file levels default to USE_DEFAULT, as pacman's do. */
	alpm_option_set_default_siglevel(h, pconf_global_siglevel("SigLevel",
	        ALPM_SIG_PACKAGE | ALPM_SIG_DATABASE | ALPM_SIG_DATABASE_OPTIONAL));
	alpm_option_set_local_file_siglevel(h,
	        pconf_global_siglevel("LocalFileSigLevel", ALPM_SIG_USE_DEFAULT));
	alpm_option_set_remote_file_siglevel(h,
	        pconf_global_siglevel("RemoteFileSigLevel", ALPM_SIG_USE_DEFAULT));

	register_repos(h);

	if (for_write) {
		alpm_option_set_eventcb(h, cb_event, NULL);
		alpm_option_set_questioncb(h, cb_question, NULL);
		alpm_option_set_progresscb(h, cb_progress, NULL);
		alpm_option_set_dlcb(h, cb_download, NULL);
		alpm_option_set_logcb(h, cb_log, NULL);
	}

	return h;
}

/* ── a failed download, tried once more ─────────────────────────────────────
 *
 * ⛔ A PACKAGE'S .sig IS FETCHED FROM ONE MIRROR ONLY. libalpm builds the
 * signature download from the URL that served the package and gives it no
 * server list (lib/libalpm/dload.c, pacman 7.1.0, and master as of 2026-12),
 * so one failed request for a few hundred bytes ends the transaction however
 * many mirrors pacman.conf names. A package file falls back across mirrors;
 * its signature never does.
 *
 * That is how a 312-package upgrade stopped on 2026-12-08: the .sig of one
 * package failed once on the mirror that had just served the package, and
 * nothing was installed. Running it again would have worked.
 *
 * So install and upgrade build the transaction again and commit once more
 * when THIS says the package download failed. Safe, which is the only reason
 * it exists: libalpm downloads before it installs anything, so a failed
 * download leaves the system exactly as it was, and every file that did
 * arrive is already in the cache, so the second attempt fetches only what is
 * missing.
 *
 * ⚠ REBUILT, NOT RECOMMITTED. libalpm moves the transaction to
 * STATE_DOWNLOADING when the download starts and leaves it there on failure
 * (sync.c), so a second alpm_trans_commit() on it fails with "transaction not
 * prepared". The caller releases it and starts again from alpm_trans_init().
 *
 * ONLY for a failed DOWNLOAD — the PKG_RETRIEVE_FAILED event, not an errno,
 * because a download failure arrives as RETRIEVE, LIBCURL or SERVER_BAD_URL
 * depending on how it failed — and only once. A file that is really absent
 * from a mirror fails twice and is reported; a conflict, a bad signature or a
 * full disk is not a download and is not repeated. */
#define SP_RETRY_PAUSE 3

bool sp_download_retry(void)
{
	if (!dl_phase_failed)
		return false;
	dl_phase_failed = false;
	info("retrying the download in %d seconds — files that already arrived are kept",
	     SP_RETRY_PAUSE);
	sleep(SP_RETRY_PAUSE);
	return true;
}

void sp_alpm_free(alpm_handle_t *h)
{
	if (h)
		alpm_release(h);
}
