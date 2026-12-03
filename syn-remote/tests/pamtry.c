/* pamtry.c — one sign-in through real libpam, against a private policy.
 *
 *     pamtry <confdir> <service>     prints ok, fail or locked
 *
 * pam_start_confdir() reads <confdir>/<service> instead of /etc/pam.d, so the
 * suite can give wrong and right answers (pam_deny / pam_permit) without an
 * account, a password or anything from the machine running it — and the
 * lockout preloaded in front of pam_authenticate() is exercised exactly as it
 * is inside wayvnc.
 *
 * SynapseOS Project
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <stdio.h>
#include <stdlib.h>
#include <security/pam_appl.h>

static int conv(int n, const struct pam_message **m, struct pam_response **r,
                void *d)
{
    (void)m; (void)d;
    *r = calloc((size_t)n, sizeof **r);
    return *r ? PAM_SUCCESS : PAM_BUF_ERR;
}

int main(int argc, char **argv)
{
    struct pam_conv c = { conv, NULL };
    pam_handle_t *h = NULL;
    int rc;

    if (argc != 3) { fputs("usage: pamtry <confdir> <service>\n", stderr); return 2; }
    if (pam_start_confdir(argv[2], "nobody", &c, argv[1], &h) != PAM_SUCCESS) {
        puts("start-failed");
        return 2;
    }
    rc = pam_authenticate(h, 0);
    pam_end(h, rc);
    puts(rc == PAM_SUCCESS ? "ok" : rc == PAM_MAXTRIES ? "locked" : "fail");
    return 0;
}
