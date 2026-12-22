/* x11_clip_listener — an X11 client that reads the clipboard the way Wine does.
 *
 * Most X11 programs ask for the clipboard when you paste. Wine asks when the
 * clipboard CHANGES: it listens for XFixes owner changes, requests TARGETS on
 * the spot, and keeps whatever answer it got. A refusal at that moment is an
 * empty clipboard until the next change, however long after it the paste is.
 *
 * This client does only that. It never asks on its own, so what it prints is
 * exactly what a Windows app would have to paste:
 *
 *     mapped
 *     refused            the owner change came, and the read was denied
 *     text <contents>    the owner change came, and the read was answered
 *
 * Stays alive until SIGTERM.
 */

#include <poll.h>
#include <signal.h>
#include <stdio.h>

#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xfixes.h>

static volatile sig_atomic_t quit = 0;

static void on_term(int sig) { (void)sig; quit = 1; }

int main(void)
{
    signal(SIGTERM, on_term);
    setvbuf(stdout, NULL, _IOLBF, 0);

    Display *dpy = XOpenDisplay(NULL);
    if (!dpy) {
        fprintf(stderr, "cannot open display\n");
        return 1;
    }
    int fixes, err;
    if (!XFixesQueryExtension(dpy, &fixes, &err)) {
        fprintf(stderr, "no XFixes\n");
        return 1;
    }

    Atom clipboard = XInternAtom(dpy, "CLIPBOARD", False);
    Atom targets   = XInternAtom(dpy, "TARGETS", False);
    Atom utf8      = XInternAtom(dpy, "UTF8_STRING", False);
    Atom prop      = XInternAtom(dpy, "X11_CLIP_LISTENER", False);

    Window win = XCreateSimpleWindow(dpy, DefaultRootWindow(dpy), 0, 0,
                                     400, 300, 0, 0, 0xffffff);
    XStoreName(dpy, win, "x11clip");
    XClassHint class = { .res_name = "x11clip", .res_class = "x11clip" };
    XSetClassHint(dpy, win, &class);
    XFixesSelectSelectionInput(dpy, win, clipboard,
                               XFixesSetSelectionOwnerNotifyMask);
    XMapWindow(dpy, win);
    XSync(dpy, False);
    printf("mapped\n");

    while (!quit) {
        while (XPending(dpy)) {
            XEvent ev;
            XNextEvent(dpy, &ev);

            if (ev.type == fixes + XFixesSelectionNotify) {
                if (((XFixesSelectionNotifyEvent *)&ev)->owner != None)
                    XConvertSelection(dpy, clipboard, targets, prop, win,
                                      CurrentTime);
            } else if (ev.type == SelectionNotify) {
                if (ev.xselection.property == None) {
                    printf("refused\n");
                    continue;
                }
                if (ev.xselection.target == targets) {
                    XDeleteProperty(dpy, win, prop);
                    XConvertSelection(dpy, clipboard, utf8, prop, win,
                                      CurrentTime);
                    continue;
                }
                Atom type;
                int format;
                unsigned long n, left;
                unsigned char *data = NULL;
                XGetWindowProperty(dpy, win, prop, 0, 1024, True,
                                   AnyPropertyType, &type, &format, &n, &left,
                                   &data);
                printf("text %s\n", data ? (char *)data : "");
                if (data) XFree(data);
            }
        }
        XFlush(dpy);
        struct pollfd p = { .fd = ConnectionNumber(dpy), .events = POLLIN };
        poll(&p, 1, 100);
    }
    XCloseDisplay(dpy);
    return 0;
}
