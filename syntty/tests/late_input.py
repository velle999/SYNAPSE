#!/usr/bin/env python3
"""late_input.py <syntty> [case...] — input that arrives after the last tab closed.

A key closes a held window. Closing it takes the grid away, but everything
libwayland had already read is still dispatched to the window's handlers. Each
case here puts one more event behind that key, in the SAME write, and asks for
the child's exit status rather than a signal.

This is a compositor of its own: a socket, the five globals syntty binds, and
no screen. It is not the headless cage the rest of the suite uses because cage
does not offer wp_cursor_shape_manager_v1, and without that the pointer
handlers return before the line that crashed: under cage the broken build
passes. Nothing here touches a seat, a display or a running compositor.
"""
import array, os, resource, select, socket, struct, subprocess, sys, tempfile, time

KEYMAP = b"""xkb_keymap {
xkb_keycodes { minimum = 8; maximum = 255; <SPCE> = 65; };
xkb_types { type "ONE_LEVEL" { modifiers = none; level_name[Level1] = "Any"; }; };
xkb_compatibility { };
xkb_symbols { key <SPCE> { type = "ONE_LEVEL", [ space ] }; };
};\0"""
GLOBALS = [("wl_compositor", 4), ("wl_shm", 1), ("xdg_wm_base", 2),
           ("wl_seat", 5), ("wp_cursor_shape_manager_v1", 1)]
KEY_SPACE, BTN_LEFT, SHAPE_TEXT = 57, 0x110, 9


def fixed(v):
    return struct.pack("<i", int(v * 256))


def u(*v):
    return struct.pack("<%dI" % len(v), *v)


def string(s):
    b = s.encode() + b"\0"
    return u(len(b)) + b + b"\0" * (-len(b) % 4)


def ev(obj, op, body=b""):
    return u(obj, (len(body) + 8) << 16 | op) + body


class Fake:
    def __init__(self, sock):
        self.s, self.buf, self.type = sock, b"", {1: "wl_display"}
        self.id, self.frames, self.shown, self.pong = {}, [], None, 0
        self.commits, self.shape = 0, None

    def send(self, data, fd=None):
        anc = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                      array.array("i", [fd]))]
        self.s.sendmsg([data], anc)

    def pump(self, wait):
        """Answer requests for up to `wait` seconds; False when it hung up."""
        if not select.select([self.s], [], [], wait)[0]:
            return True
        try:
            data, anc, _, _ = self.s.recvmsg(65536, socket.CMSG_SPACE(64))
        except ConnectionResetError:
            return False
        for _, _, raw in anc:
            fds = array.array("i")
            fds.frombytes(raw[:len(raw) - len(raw) % 4])
            for fd in fds:
                os.close(fd)
        if not data:
            return False
        self.buf += data
        while len(self.buf) >= 8:
            obj, w = struct.unpack_from("<II", self.buf)
            if len(self.buf) < w >> 16:
                break
            body, self.buf = self.buf[8:w >> 16], self.buf[w >> 16:]
            self.request(obj, self.type.get(obj, "?"), w & 0xffff, body)
        return True

    def new(self, body, off, kind):
        i = struct.unpack_from("<I", body, off)[0]
        self.type[i], self.id[kind] = kind, i
        return i

    def request(self, obj, kind, op, body):
        if (kind, op) == ("wl_display", 0):                       # sync
            self.send(ev(struct.unpack("<I", body)[0], 0, u(1)))
        elif (kind, op) == ("wl_display", 1):                     # get_registry
            r = self.new(body, 0, "wl_registry")
            for n, (iface, ver) in enumerate(GLOBALS, 1):
                self.send(ev(r, 0, u(n) + string(iface) + u(ver)))
        elif (kind, op) == ("wl_registry", 0):                    # bind
            iface = GLOBALS[struct.unpack_from("<I", body)[0] - 1][0]
            i = self.new(body, len(body) - 4, iface)
            if iface == "wl_seat":
                self.send(ev(i, 0, u(3)))                         # pointer|keyboard
            elif iface == "wl_shm":
                self.send(ev(i, 0, u(0)) + ev(i, 0, u(1)))
        elif (kind, op) == ("wl_compositor", 0):
            self.new(body, 0, "wl_surface")
        elif (kind, op) == ("wl_seat", 0):
            self.new(body, 0, "wl_pointer")
        elif (kind, op) == ("wl_seat", 1):
            k = self.new(body, 0, "wl_keyboard")
            fd = os.memfd_create("keymap")
            os.write(fd, KEYMAP)
            self.send(ev(k, 0, u(1, len(KEYMAP))), fd)
            os.close(fd)
        elif (kind, op) == ("xdg_wm_base", 2):
            self.new(body, 0, "xdg_surface")
        elif (kind, op) == ("xdg_wm_base", 3):
            self.pong = struct.unpack("<I", body)[0]
        elif (kind, op) == ("xdg_surface", 1):
            self.new(body, 0, "xdg_toplevel")
        elif (kind, op) == ("wp_cursor_shape_manager_v1", 1):
            self.new(body, 0, "wp_cursor_shape_device_v1")
        elif (kind, op) == ("wp_cursor_shape_device_v1", 1):
            self.shape = struct.unpack("<II", body)[1]
        elif (kind, op) == ("wl_surface", 1):                     # attach
            self.shown = struct.unpack_from("<I", body)[0]
        elif (kind, op) == ("wl_surface", 3):                     # frame
            self.frames.append(struct.unpack("<I", body)[0])
        elif (kind, op) == ("wl_surface", 6):                     # commit
            if self.commits == 0:
                self.send(self.configure(1))
            self.commits += 1
            out = b"".join(ev(f, 0, u(1)) for f in self.frames)
            if self.shown:
                out += ev(self.shown, 0)                          # wl_buffer.release
            self.frames, self.shown = [], None
            if out:
                self.send(out)

    def until(self, what, cond, limit=20.0):
        end = time.monotonic() + limit
        while not cond():
            if time.monotonic() > end:
                raise RuntimeError("timed out waiting for " + what)
            if not self.pump(0.02):
                raise RuntimeError("the window went away waiting for " + what)

    def roundtrip(self, serial):
        self.send(ev(self.id["xdg_wm_base"], 0, u(serial)))
        self.until("a pong", lambda: self.pong == serial)

    # ── the events a case is made of ──
    def configure(self, serial, w=640, h=400):
        return (ev(self.id["xdg_toplevel"], 0, u(w, h, 0))
                + ev(self.id["xdg_surface"], 0, u(serial)))

    def key(self, down):
        return ev(self.id["wl_keyboard"], 3, u(50, 1000, KEY_SPACE, down))

    def enter(self, x, y):
        return ev(self.id["wl_pointer"], 0,
                  u(51, self.id["wl_surface"]) + fixed(x) + fixed(y))

    def leave(self):
        return ev(self.id["wl_pointer"], 1, u(52, self.id["wl_surface"]))

    def motion(self, x, y):
        return ev(self.id["wl_pointer"], 2, u(1001) + fixed(x) + fixed(y))

    def button(self, down):
        return ev(self.id["wl_pointer"], 3, u(53, 1002, BTN_LEFT, down))

    def wheel(self):
        p = self.id["wl_pointer"]
        return ev(p, 8, struct.pack("<Ii", 0, 1)) + ev(p, 4, u(1003, 0) + fixed(15)) + ev(p, 5)


# name: (sent while the window is still open, sent behind the closing key,
#        and whether the first pointer entry must have asked for the I-beam)
CASES = {
    "key":       (lambda c: b"", lambda c: b""),
    "cursor":    (lambda c: b"", lambda c: b"", True),
    "motion":    (lambda c: b"", lambda c: c.motion(200, 200)),
    "drag":      (lambda c: c.button(1), lambda c: c.motion(200, 200)),
    "enter":     (lambda c: c.leave(), lambda c: c.enter(90, 90)),
    "button":    (lambda c: b"", lambda c: c.button(1) + c.button(0)),
    "wheel":     (lambda c: b"", lambda c: c.wheel()),
    "configure": (lambda c: b"", lambda c: c.configure(9, 500, 300)),
}


def run(syntty, before, behind, cursor=False):
    with tempfile.TemporaryDirectory(prefix="stli.") as d:
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(d + "/wl")
        srv.listen(1)
        srv.settimeout(20)
        env = dict(os.environ, WAYLAND_DISPLAY=d + "/wl", XDG_RUNTIME_DIR=d)
        p = subprocess.Popen(
            [syntty, "--hold", "-e", "/bin/sh", "-c", "exit 7"], env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        try:
            c = Fake(srv.accept()[0])
            c.until("a first frame", lambda: c.commits >= 2)
            # Reaped and marked held in one step, so a pong sent after the
            # child has gone comes from a window that is already holding.
            kids = "/proc/%d/task/%d/children" % (p.pid, p.pid)
            c.until("the command to end", lambda: not open(kids).read().strip())
            c.send(ev(c.id["wl_keyboard"], 1, u(49, c.id["wl_surface"], 0))
                   + c.enter(40, 40) + before(c))
            c.roundtrip(77)
            if "wp_cursor_shape_device_v1" not in c.id:
                raise RuntimeError("the cursor shape protocol was never used: this run proves nothing")
            if cursor and c.shape != SHAPE_TEXT:
                raise RuntimeError("the pointer came in and the I-beam was not asked for")
            c.send(c.key(1) + c.key(0) + behind(c))
            end = time.monotonic() + 20
            while c.pump(0.02) and time.monotonic() < end:
                pass
            return p.wait(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            srv.close()


def main():
    red = 0
    for name in sys.argv[2:] or CASES:
        try:
            rc = run(sys.argv[1], *CASES[name])
            note = "" if rc == 7 else " (wanted the command's own 7)"
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            rc, note = "none", " (%s)" % e
        red |= rc != 7
        print("%s: %s%s" % (name, rc, note), flush=True)
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main())
