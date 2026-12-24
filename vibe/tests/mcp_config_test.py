"""mcp.json, hand-edited: a file that does not read is never written over.

The failure this exists for: mcp_host.load() answers "no servers" for a file it
cannot parse, and put() saved what load() gave it. One trailing comma, then
`vibe mcp add`, and every server in the file was gone, keys included — after
`vibe mcp` had said there were none.

  1. add, allow, off, timeout, rm and import on a file with a typo: refused,
     the file byte for byte as it was, and the answer names the line.
  2. `vibe mcp` says the file does not read, not that there are no servers.
  3. A file that is not there, or empty of servers, is written as before, and
     what else it holds is kept.

Needs no python-mcp (mcp_test.py does). Scratch everything.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-mcp-config-test-"))
F = SCRATCH / "config" / "synui" / "ai" / "mcp.json"
F.parent.mkdir(parents=True)
for d in ("home", "run"):
    (SCRATCH / d).mkdir(mode=0o700)
ENV = {k: v for k, v in os.environ.items()
       if not k.endswith("_API_KEY") and not k.startswith("VIBE_")
       and k not in ("WAYLAND_DISPLAY", "DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
ENV |= {"HOME": str(SCRATCH / "home"), "XDG_CONFIG_HOME": str(SCRATCH / "config"),
        "XDG_DATA_HOME": str(SCRATCH / "data"), "XDG_RUNTIME_DIR": str(SCRATCH / "run")}

npass = nfail = 0


def check(what, ok, detail=""):
    global npass, nfail
    npass, nfail = npass + bool(ok), nfail + (not ok)
    print(f"  {'ok   ' if ok else 'FAIL '} {what}" + ("" if ok else f"  [{detail}]"))


def vibe(*argv):
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "mcp", *argv], env=ENV,
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


TYPO = ('{"mcpServers": {\n'
        '  "notes": {"command": "notes-server", "env": {"KEY": "s3cret"}},\n'
        '  "github": {"url": "https://mcp.example.com/mcp"},\n'
        '}}\n')
try:
    json.loads(TYPO)
except json.JSONDecodeError as e:
    LINE = f"line {e.lineno},"          # which line it blames is the parser's to say
other = SCRATCH / "other.json"
other.write_text('{"mcpServers": {"more": {"command": "more-server"}}}')

print("1. a file with a typo is left alone")
for argv in (("add", "new", "--url", "https://x.example.com/mcp"),
             ("add", "notes", "--replace", "--url", "https://x.example.com/mcp"),
             ("allow", "notes", "--all"), ("off", "notes"), ("timeout", "notes", "30"),
             ("rm", "notes"), ("import", str(other))):
    F.write_text(TYPO)
    rc, out = vibe(*argv)
    check(f"mcp {' '.join(argv[:2])}: refused, the file untouched, the line named",
          rc == 1 and F.read_text() == TYPO and "mcp.json" in out and LINE in out,
          (rc, out[-200:], F.read_text()[:80]))
F.write_text('{"mcpServers": ["notes"]}')
rc, out = vibe("add", "new", "--url", "https://x.example.com/mcp")
check("mcpServers that is not an object: refused, untouched",
      rc == 1 and F.read_text() == '{"mcpServers": ["notes"]}', (rc, out[-200:]))

print("2. the list says so")
F.write_text(TYPO)
rc, out = vibe()
check("`vibe mcp` says the file does not read, not that there are no servers",
      "does not read" in out and LINE in out and "no MCP servers" not in out, out[-300:])

print("3. a file that reads, or is not there, is written as before")
F.unlink()
rc, out = vibe("add", "new", "--url", "https://x.example.com/mcp")
check("no file: made, 0600", rc == 0 and "new" in json.loads(F.read_text())["mcpServers"]
      and F.stat().st_mode & 0o777 == 0o600, (rc, out[-200:]))
F.write_text('{"theme": "dark"}')
rc, out = vibe("add", "new", "--url", "https://x.example.com/mcp")
c = json.loads(F.read_text())
check("no mcpServers in it yet: added, and the rest kept",
      rc == 0 and c.get("theme") == "dark" and "new" in c["mcpServers"], c)
F.write_text("")
rc, out = vibe("add", "new", "--url", "https://x.example.com/mcp")
check("an empty file is a file with no servers", rc == 0
      and "new" in json.loads(F.read_text())["mcpServers"], (rc, out[-200:]))

import shutil  # noqa: E402
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
