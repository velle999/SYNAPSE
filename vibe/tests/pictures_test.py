"""Pictures in replies (vibe/pictures.py) — a chart drawn, an image shown —
in the window, the terminal, the ledger and the chat app.

  1. A chart, checked: what it takes, and what it says back when it cannot
     be drawn (so the model can fix it).
  2. Numbers as printed: in full under 10,000, compact past it, money with
     its cents, the sign kept.
  3. The SVG: Tiny 1.2, valid XML whatever the title says, a dark and a light
     file, the series in their fixed order, text in the text inks only, a
     legend for two or more series and none for one, bars no thicker than
     24, a gap where a line has no value, a whole in more than six parts
     folded into Other.
  4. The text form — the REPL's, and a phone's without librsvg.
  5. The tools: draw_chart and show_image keep a picture and name it; an
     image's size from its header; only an id this file made is looked up;
     the newest KEEP are kept.
  6. A PNG for a phone (rsvg-convert).
  7. Registered: every mode that has tools has them, PLAN included.
  8. The window's engine sends a G record in place of the tool's X result;
     the REPL prints the chart as text.
  9. A run logs its pictures, its crew's included; `vibe jobs show` lists
     them.
 10. Telegram, Discord and Slack each upload one (fakes of all three).
 11. The chat app end to end: a task whose model draws a chart gets the
     photo, then the answer under it; without librsvg, the chart as text.

Scratch everything, as channel_test.py does.
"""
import contextlib
import email.parser
import email.policy
import http.server
import io
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SCRATCH = pathlib.Path(tempfile.mkdtemp(prefix="vibe-pictures-test-"))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_BACKEND"] = "synapd"
os.environ["PYTHONPATH"] = str(ROOT)
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "home").mkdir()
BIN = SCRATCH / "bin"
BIN.mkdir()
for tool in ("systemctl", "notify-send"):
    (BIN / tool).write_text(f"#!/bin/sh\necho \"$*\" >> '{SCRATCH}/{tool}.log'\n")
    (BIN / tool).chmod(0o755)
(BIN / "secret-tool").write_text("#!/bin/sh\nexit 0\n")
(BIN / "secret-tool").chmod(0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"
sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen
from vibe import (channel, channel_cli, chibi_bridge, discord, jobs, modes,  # noqa: E402
                  pictures, routine_cli, runner, secrets, serve, slack, telegram, tools)
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
    from vibe import ui                   # prompt_toolkit warns of a stdin that is no terminal

secrets.keyring_get = lambda provider: ""
secrets.keyring_put = lambda provider, key: False
secrets.keyring_clear = lambda provider: None
chibi_bridge._tried = True
chibi_bridge._memory_mod = chibi_bridge._thoth_mod = None

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:400]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


def raises(spec):
    try:
        pictures.check(spec)
    except pictures.ChartError as e:
        return str(e)
    return ""


def png_file(path, w, h):
    raw = b"".join(b"\0" + bytes((40, 120, 220)) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    pathlib.Path(path).write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return str(path)


BAR = dict(kind="bar", title="Disk use by folder", labels=["Videos", "Games", "Music"],
           series=[{"values": [412, 268, 61]}], unit="GB", caption="home, today")

# ─────────────────────────────────────────────────────────────────────────────
print("1. a chart, checked")

c = pictures.check(BAR)
check("a bar chart is taken as given", c["kind"] == "bar" and c["series"][0]["values"] == [412, 268, 61]
      and c["unit"] == "GB", c)
check("pie, donut and column are the kinds they mean",
      [pictures.check({**BAR, "kind": k})["kind"] for k in ("pie", "donut", "column", "area")]
      == ["parts", "parts", "bar", "line"])
check("a bare list of numbers is one series",
      pictures.check({**BAR, "series": [1, 2, 3]})["series"] == [{"name": "", "values": [1, 2, 3]}])
check("numbers written as text are read, commas and $ and % included",
      pictures.check({**BAR, "series": [{"values": ["1,234", "$5.50", "7%"]}]})["series"][0]["values"]
      == [1234, 5.5, 7])
check("a missing point is a gap, NaN too",
      pictures.check({**BAR, "kind": "line", "series": [{"values": [1, None, float("nan")]}]})
      ["series"][0]["values"] == [1, None, None])
check("no labels: the points are numbered",
      pictures.check({"kind": "line", "title": "t", "series": [[3, 4, 5]]})["labels"] == ["1", "2", "3"])
two = pictures.check({**BAR, "series": [{"values": [1, 2, 3]}, {"name": "b", "values": [3, 2, 1]}]})
check("an unnamed series beside a named one is called Series 1",
      [s["name"] for s in two["series"]] == ["Series 1", "b"], two["series"])
for spec, words in (({**BAR, "kind": "radar"}, "kind is one of"),
                    ({**BAR, "title": "  "}, "needs a title"),
                    ({**BAR, "series": []}, "at least one series"),
                    ({**BAR, "series": [{"values": [1, 2]}]}, "has 2 values for 3 labels"),
                    ({**BAR, "series": [{"values": [1, "lots", 3]}]}, "'lots' is not a number"),
                    ({**BAR, "series": [{"values": [None, None, None]}]}, "no numbers to draw"),
                    ({**BAR, "labels": ["a"], "series": [[5]]}, "one bar is one number"),
                    ({**BAR, "kind": "line", "labels": ["a"], "series": [[5]]}, "at least two points"),
                    ({**BAR, "kind": "parts", "series": [[5, -1, 2]]}, "cannot be negative"),
                    ({**BAR, "kind": "parts", "series": [[5, 0, 0]]}, "fewer than two parts"),
                    ({**BAR, "series": [[1, 2, 3]] * 5}, "at most 4 series"),
                    ({**BAR, "kind": "parts", "series": [[1, 2, 3]] * 2}, "at most 1 series"),
                    ({**BAR, "labels": [str(i) for i in range(41)], "series": [list(range(41))]},
                     "at most 40 labels")):
    got = raises(spec)
    check(f"refused, saying so: {words}", words in got, got)
check("a whole may be drawn from nine parts (folded later)",
      raises({**BAR, "kind": "parts", "labels": list("abcdefghi"), "series": [list(range(1, 10))]}) == "")
r = pictures.draw_chart(**{**BAR, "series": []})
check("the tool answers a bad chart with what to fix, and draws nothing",
      r.startswith("Error: the chart was not drawn: give at least one series")
      and not list(pictures.pictures_dir().glob("*.json")), r)

# ─────────────────────────────────────────────────────────────────────────────
print("2. numbers as printed")

for v, u, want in ((1284, "", "1,284"), (12_900, "", "12.9K"), (41.2, "$", "$41.20"),
                   (12, "$", "$12"), (0.004, "$", "$0.004"), (2.5e6, "$", "$2.5M"),
                   (37.5, "%", "37.5%"), (-30_500, "", "-30.5K"), (-2.5, "$", "-$2.50"),
                   (3_000_000_000, "", "3B"), (0.00001, "", "1.0e-05"), (0, "", "0")):
    check(f"{v!r} {u or '(no unit)'} is printed {want}", pictures.fmt(v, u) == want, pictures.fmt(v, u))
check("one axis, one style: compact when the axis reaches 10,000",
      pictures.fmt(5000, "", compact=True) == "5K" and pictures.fmt(5000, "", compact=False) == "5,000")
check("a unit that is a word follows the number", pictures.amount(4.1, "GB") == "4.1 GB"
      and pictures.amount(4.1, "$") == "$4.10")
check("ticks are round numbers covering the data", pictures._ticks(0, 412) == [0, 100, 200, 300, 400, 500]
      and pictures._ticks(-30, 18) == [-30, -20, -10, 0, 10, 20], pictures._ticks(0, 412))

# ─────────────────────────────────────────────────────────────────────────────
print("3. the SVG")

NS = "{http://www.w3.org/2000/svg}"


def tree(spec, theme="dark"):
    s, h = pictures.svg(pictures.check(spec), theme)
    return ET.fromstring(s), s, h


root_, raw, h = tree(BAR)
check("an SVG Tiny 1.2 document, as tall as it says",
      root_.get("baseProfile") == "tiny" and root_.get("version") == "1.2"
      and root_.get("height") == str(h) and root_.get("width") == "720", root_.attrib)
check("it carries its title and its numbers for a screen reader",
      root_.find(NS + "title").text == "Disk use by folder"
      and "412 GB" in root_.find(NS + "desc").text)
check("it is drawn on the dark surface", root_.find(NS + "rect").get("fill") == "#191919")
lroot, _, _ = tree(BAR, "light")
check("…and in the light theme, on white", lroot.find(NS + "rect").get("fill") == "#ffffff")
paths = [p for p in root_.iter(NS + "path")]
check("one bar a value, in the first series colour", len(paths) == 3
      and all(p.get("fill") == "#338ced" for p in paths), [p.get("fill") for p in paths])
texts = [t.get("fill") for t in root_.iter(NS + "text")]
check("text is in the text inks, never a series colour",
      set(texts) <= {"#efefef", "#9c9c9c"}, set(texts))
check("a value at the end of each bar", all(v in raw for v in (">412<", ">268<", ">61<")))
check("one series: no legend (the title says what it is)", raw.count('rx="3"') == 0)
r2, raw2, _ = tree({**BAR, "series": [{"name": "this year", "values": [412, 268, 61]},
                                      {"name": "last year", "values": [300, 290, 80]}]})
check("two series: a legend naming both, and their bars in slots 1 and 2",
      ">this year<" in raw2 and ">last year<" in raw2 and raw2.count('rx="3"') == 2
      and {p.get("fill") for p in r2.iter(NS + "path")} == {"#338ced", "#e76624"})
lt = [t.get("fill") for t in lroot.iter(NS + "text")]
check("the light theme's text is in its own inks", set(lt) <= {"#191919", "#666666"}, set(lt))


def bar_widths(r):
    out = []
    for p in r.iter(NS + "path"):
        xs = [float(x.split(",")[0]) for x in p.get("d").replace("M", " ").replace("Q", " ").split()
              if "," in x]
        out.append(max(xs) - min(xs))
    return out


wide = {**BAR, "labels": ["a", "b"], "series": [[3, 5]]}
check("a bar is never thicker than 24, however much room there is",
      all(w <= 24.01 for w in bar_widths(tree(wide)[0])), bar_widths(tree(wide)[0]))
many = {**BAR, "labels": [f"repository {i}" for i in range(12)], "series": [list(range(1, 13))]}
mr, mraw, _ = tree(many)
check("twelve long labels: the bars lie down, labels to their left",
      mraw.count('text-anchor="end"') >= 12, mraw.count('text-anchor="end"'))
neg = {**BAR, "series": [[-12, 4, -30]]}
nr, nraw, nh = tree(neg)
check("negative values hang below a baseline drawn in the axis colour",
      'stroke="#474747"' in nraw and ">-30<" in nraw)
lr, lraw, _ = tree({"kind": "line", "title": "t", "labels": list("abcde"),
                    "series": [{"values": [1, 2, None, 4, 5]}]})
check("a line with a missing point is two lines, not a bridge over it",
      len(list(lr.iter(NS + "polyline"))) == 2)
check("a line is 2 wide with round joins, and ends in a ringed dot with its value",
      all(p.get("stroke-width") == "2" and p.get("stroke-linejoin") == "round"
          for p in lr.iter(NS + "polyline"))
      and any(c_.get("fill") == "#191919" and c_.get("r") == "6" for c_ in lr.iter(NS + "circle"))
      and ">5<" in lraw)
pr, praw, _ = tree({"kind": "parts", "title": "RAM", "labels": list("abcdefgh"),
                    "series": [[60, 20, 10, 5, 2, 1.5, 1, 0.5]], "unit": "GB"})
check("a whole in eight parts shows six, the smallest folded into Other",
      len([r for r in pr.iter(NS + "rect") if r.get("height") == "28.0"]) == 6
      and ">Other · 3 GB (3%)<" in praw, praw[-600:])
check("a share too narrow to print inside goes beside its name instead",
      "(3%)" in praw and ">3%<" not in praw)
pl, plraw, _ = tree({"kind": "parts", "title": "RAM", "labels": list("abcd"),
                     "series": [[10, 10, 10, 10]]}, "light")
check("on the light yellow fill the share is near-black; on the others, white",
      plraw.count('fill="#0b0b0b" text-anchor="start" font-weight="bold"') == 1
      and plraw.count('fill="#ffffff" text-anchor="start" font-weight="bold"') == 3)
evil = {**BAR, "title": 'Q3 <b>&</b> "costs"', "labels": ["<x>", "a&b", "c"]}
er, eraw, _ = tree(evil)
check("a title or label with markup in it stays text, and the SVG stays valid",
      er.find(NS + "title").text == 'Q3 <b>&</b> "costs"' and "&lt;x&gt;" in eraw)

# ─────────────────────────────────────────────────────────────────────────────
print("4. the text form")

t = pictures.text(pictures.check(BAR))
check("bars as a block bar and the value, the unit after it",
      t.splitlines()[0] == "Disk use by folder" and "Videos ████████████████████████ 412 GB" in t, t)
t = pictures.text(pictures.check({"kind": "line", "title": "Temp", "labels": ["00:00", "01:00", "02:00"],
                                  "series": [{"values": [40, 60, 50]}], "unit": "°C"}))
check("a line as a sparkline with its low, high and last",
      "▁█▄" in t and "00:00 → 02:00 · low 40 °C · high 60 °C · last 50 °C" in t, t)
t = pictures.text(pictures.check({"kind": "parts", "title": "RAM", "labels": ["a", "b"],
                                  "series": [[3, 1]], "unit": "GB"}))
check("parts as shares that make the whole", " 75% 3 GB" in t and " 25% 1 GB" in t, t)
t = pictures.text(two)
check("two series: each named, in a column of its own",
      "Videos Series 1" in t and "       b        " in t, t)

# ─────────────────────────────────────────────────────────────────────────────
print("5. the tools")

r = pictures.draw_chart(**BAR)
meta = pictures.found(r)
d = pictures.pictures_dir()
check("draw_chart keeps the chart in both themes and names it in its answer",
      meta is not None and (d / f"{meta['id']}.svg").is_file()
      and (d / f"{meta['id']}.light.svg").is_file() and f"(picture {meta['id']})" in r, r)
check("…and tells the model to say what it shows, not list it again",
      "do not list every value again" in r)
check("the model keeps the answer without the id, so it cannot say it back",
      pictures.for_model(r) == "Drawn and shown to the person under your answer: "
      "“Disk use by folder”. Say in a sentence what it shows; do not list every value again."
      and pictures.for_model("no picture") == "no picture", pictures.for_model(r))
check("the record knows its title, size and text", meta["title"] == "Disk use by folder"
      and meta["w"] == 720 and meta["h"] > 200 and "412 GB" in meta["text"])
check("only an id this file made is looked up", pictures.get("../../etc/passwd") is None
      and pictures.get("") is None and pictures.found("(picture ../x)") is None)
photo = png_file(SCRATCH / "a photo.png", 400, 300)
r = pictures.show_image(path=photo, caption="The desk")
im = pictures.found(r)
check("show_image keeps the image where it is, with its size from the header",
      im is not None and im["file"] == photo and (im["w"], im["h"]) == (400, 300)
      and im["title"] == "The desk", r)
check("…its name is the title when there is no caption",
      pictures.found(pictures.show_image(path=photo))["title"] == "a photo.png")
(SCRATCH / "fake.png").write_text("not a picture")
(SCRATCH / "notes.txt").write_text("words")
for args, words in (({"path": ""}, "give the image's path"),
                    ({"path": str(SCRATCH / "nothing.png")}, "no such file"),
                    ({"path": str(SCRATCH / "notes.txt")}, "is not a picture it can show"),
                    ({"path": str(SCRATCH / "fake.png")}, "is not an image, whatever its name says")):
    got = pictures.show_image(**args)
    check(f"show_image refuses: {words}", got.startswith("Error:") and words in got, got)
check("a path with ~ is the home folder",
      pictures.show_image(path="~/nothing.png").endswith(f"{SCRATCH}/home/nothing.png"))
gif = SCRATCH / "a.gif"
gif.write_bytes(b"GIF89a" + struct.pack("<HH", 33, 17) + b"\0" * 20)
webp = SCRATCH / "a.webp"
webp.write_bytes(b"RIFF\0\0\0\0WEBPVP8X" + b"\0" * 8 + (639).to_bytes(3, "little")
                 + (479).to_bytes(3, "little") + b"\0" * 10)
jpg = SCRATCH / "a.jpg"
jpg.write_bytes(b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
                + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, 480, 640) + b"\0" * 12 + b"\xff\xd9")
svgf = SCRATCH / "a.svg"
svgf.write_text('<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 32"></svg>')
check("sizes from GIF, WebP, JPEG and SVG headers",
      [pictures.dims(p) for p in (gif, webp, jpg, svgf)] == [(33, 17), (640, 480), (640, 480), (64, 32)],
      [pictures.dims(p) for p in (gif, webp, jpg, svgf)])
keep, pictures.KEEP = pictures.KEEP, 3
for i in range(5):
    pictures.draw_chart(**{**BAR, "title": f"chart {i}"})
    time.sleep(0.002)
kept = sorted(pictures.pictures_dir().glob("*.json"))
check("only the newest KEEP pictures are kept, their files with them",
      len(kept) == 3 and len(list(pictures.pictures_dir().glob("*.svg"))) <= 6, len(kept))
pictures.KEEP = keep

# ─────────────────────────────────────────────────────────────────────────────
print("6. a PNG for a phone")

meta = pictures.found(pictures.draw_chart(**BAR))
if shutil.which("rsvg-convert"):
    p = pictures.png(meta)
    check("rsvg-convert makes a 1440-wide PNG of the dark chart",
          p.endswith(".png") and pictures.dims(p)[0] == 1440, p)
    check("…once: asked again, the same file", pictures.png(meta) == p)
    sv = pictures.found(pictures.show_image(path=str(svgf)))
    check("an SVG image becomes a PNG too", pictures.png(sv).endswith(".png"))
else:
    print("  skip  rsvg-convert is not installed")
check("a PNG, JPEG, GIF or WebP image goes as it is",
      pictures.png(pictures.found(pictures.show_image(path=photo))) == photo
      and pictures.png(pictures.found(pictures.show_image(path=str(jpg)))) == str(jpg))
real_path = os.environ["PATH"]
os.environ["PATH"] = str(BIN)
meta2 = pictures.found(pictures.draw_chart(**BAR))
check("without rsvg-convert there is no PNG, and no error", pictures.png(meta2) == "")
os.environ["PATH"] = real_path

# ─────────────────────────────────────────────────────────────────────────────
print("7. registered")

names = {s_["function"]["name"] for s_ in tools.TOOL_SCHEMAS}
check("both are tools the model is told of, and that run",
      {"draw_chart", "show_image"} <= names and {"draw_chart", "show_image"} <= set(tools.TOOL_MAP))
plan = {s_["function"]["name"] for s_ in modes.tools_for(modes.PLAN, tools.TOOL_SCHEMAS)}
check("PLAN has them too: they change nothing", {"draw_chart", "show_image"} <= plan)
check("neither asks first", not ({"draw_chart", "show_image"}
                                 & set(__import__("vibe.llm", fromlist=["x"]).VibeModel._CONFIRM_TOOLS)))
r = tools.execute_tool("draw_chart", {**BAR, "colors": ["red"]})
r2 = tools.execute_tool("show_image", {"path": photo, "bogus": 1})
check("an argument either does not know is ignored, not a failed turn",
      "(picture " in r and "(picture " in r2, (r, r2))

# ─────────────────────────────────────────────────────────────────────────────
print("8. the window and the terminal")

out = io.StringIO()
srv = serve.Server(serve.Wire(out))
chart = pictures.draw_chart(**BAR)
srv._stream(iter(["\x00TOOL_START\x00draw_chart\x00{}\x00", f"\x00TOOL_END\x00{chart}\x00",
                  "\x00TOOL_START\x00glob\x00{}\x00", "\x00TOOL_END\x00a.txt\x00", "done"]))
recs = [ln.split("\t") for ln in out.getvalue().splitlines()]
tags = [r_[0] for r_ in recs]
check("a picture is a G record in place of its X result; other tools are unchanged",
      tags == ["X", "G", "X", "X", "T"], tags)
g = json.loads(urllib.parse.unquote(recs[1][1]))
check("…naming both themes' files, its size and its text",
      g["kind"] == "chart" and g["src"].endswith(".svg") and g["light"].endswith(".light.svg")
      and os.path.isfile(g["src"]) and g["w"] == 720 and "412 GB" in g["text"], g)
buf = io.StringIO()
real_console = ui.console
ui.console = __import__("rich.console", fromlist=["Console"]).Console(file=buf, width=100,
                                                                      color_system=None)
ui.print_tool_result(chart, "draw_chart")
ui.print_tool_result("Error: the chart was not drawn: x.", "draw_chart")
ui.console = real_console
check("the REPL prints the chart as text and where its file is",
      "Videos ████████████████████████ 412 GB" in buf.getvalue() and ".svg" in buf.getvalue()
      and "Error: the chart was not drawn" in buf.getvalue(), buf.getvalue())

# ─────────────────────────────────────────────────────────────────────────────
print("9. the ledger")

jobs.create("pj1", "chart my disk")
jobs.create("pj1.m1", "a member's part")
runner._pictures("pj1", f"\x00TOOL_END\x00{chart}\x00")
runner._pictures("pj1", "\x00TOOL_END\x00nothing here\x00")
member = pictures.draw_chart(**{**BAR, "title": "the member's"})
runner._pictures("pj1.m1", f"\x00TOOL_END\x00{member}\x00")
runner._pictures("pj1", f"\x00TOOL_END\x00{chart}\x00")
got = jobs.pictures("pj1")
check("a run's pictures, its crew's after, each once",
      [m["title"] for m in got] == ["Disk use by folder", "the member's"], [m["title"] for m in got])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    routine_cli.verb_jobs(["show", "pj1"])
check("`vibe jobs show` lists them, with their files",
      "pictures (2)" in buf.getvalue() and "• Disk use by folder" in buf.getvalue(), buf.getvalue())

# ─────────────────────────────────────────────────────────────────────────────
print("10. the three apps")


class Quiet(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


CALLS = []
SL_FAIL = {"scope": False}
TG_PHOTO_400 = {"on": False}


def form(headers, body):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body)
    out = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        out[name] = (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
    return out


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, body, code=200):
        out = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        ctype = self.headers.get("Content-Type", "")
        if ctype.startswith("multipart/"):
            args = form(self.headers, body)
        elif ctype.startswith("application/x-www-form-urlencoded"):
            args = dict(urllib.parse.parse_qsl(body.decode()))
        elif ctype.startswith("application/json"):
            args = json.loads(body or b"{}")
        else:
            args = body
        CALLS.append((self.path, args, ctype, self.headers.get("Authorization", "")))
        if self.path.startswith("/tg/"):
            method = self.path.rsplit("/", 1)[1]
            if method == "sendPhoto" and TG_PHOTO_400["on"]:
                return self._json({"ok": False, "error_code": 400,
                                   "description": "Bad Request: PHOTO_INVALID_DIMENSIONS"}, 400)
            return self._json({"ok": True, "result": {"message_id": len(CALLS)}})
        if self.path.startswith("/dc/"):
            return self._json({"id": str(len(CALLS))})
        if self.path == "/sl/api/files.getUploadURLExternal":
            if SL_FAIL["scope"]:
                return self._json({"ok": False, "error": "missing_scope"})
            port = self.server.server_port
            return self._json({"ok": True, "upload_url": f"http://127.0.0.1:{port}/sl/up/F1",
                               "file_id": "F1"})
        if self.path == "/sl/up/F1":
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"OK")
            return
        if self.path.startswith("/sl/api/"):
            return self._json({"ok": True, "channel": "D1", "ts": "1.0", "files": [{"id": "F1"}]})
        self._json({}, 404)


fake = Quiet(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{fake.server_port}"
os.environ["VIBE_TELEGRAM_API"] = BASE + "/tg"
os.environ["VIBE_DISCORD_API"] = BASE + "/dc"
os.environ["VIBE_SLACK_API"] = BASE + "/sl/api"
PNG = pathlib.Path(photo).read_bytes()

tg = telegram.Telegram("123:" + "A" * 35)
CALLS.clear()
tg.send_photo(77, photo, caption="The desk", reply_to=5)
path_, a, ct, _ = CALLS[0]
check("Telegram: sendPhoto, a form carrying the file as it is",
      path_.endswith("/sendPhoto") and ct.startswith("multipart/form-data")
      and a["photo"] == ("a photo.png", "image/png", PNG), (path_, ct))
check("…to the chat, its caption, as a reply to the task",
      a["chat_id"][2] == b"77" and a["caption"][2] == b"The desk"
      and json.loads(a["reply_parameters"][2])["message_id"] == 5)
CALLS.clear()
tg.send_photo(77, str(gif))
check("…a GIF goes as an animation", CALLS[0][0].endswith("/sendAnimation") and "animation" in CALLS[0][1])
CALLS.clear()
TG_PHOTO_400["on"] = True
tg.send_photo(77, photo)
TG_PHOTO_400["on"] = False
check("…one it will not take as a photo goes as a file",
      [c_[0].rsplit("/", 1)[1] for c_ in CALLS] == ["sendPhoto", "sendDocument"]
      and CALLS[1][1]["document"][2] == PNG)

dc = discord.Discord("dctoken")
CALLS.clear()
dc.send_photo("555", photo, caption="The *desk*", reply_to="901")
path_, a, ct, auth = CALLS[0]
pj = json.loads(a["payload_json"][2])
check("Discord: one message to the DM with the picture attached",
      path_ == "/dc/channels/555/messages" and a["files[0]"] == ("a photo.png", "image/png", PNG)
      and pj["attachments"] == [{"id": 0, "filename": "a photo.png"}] and auth == "Bot dctoken", pj)
check("…its caption escaped, pinging nobody, as a reply",
      pj["content"] == r"The \*desk\*" and pj["allowed_mentions"] == {"parse": []}
      and pj["message_reference"]["message_id"] == "901", pj)
CALLS.clear()
dc.send_photo("555", photo, reply_to="i:tok")
check("…not as a reply to a command's interaction",
      "message_reference" not in json.loads(CALLS[0][1]["payload_json"][2]))

sl = slack.Slack("xoxb-test", "xapp-test")
CALLS.clear()
sl.send_photo("D1", photo, caption="The desk")
steps = [c_[0] for c_ in CALLS]
check("Slack: ask for a place, put the bytes there, share it into the DM",
      steps == ["/sl/api/files.getUploadURLExternal", "/sl/up/F1", "/sl/api/files.completeUploadExternal"],
      steps)
check("…the place asked for by name and size, form-encoded",
      CALLS[0][1] == {"filename": "a photo.png", "length": str(len(PNG))}
      and CALLS[0][2].startswith("application/x-www-form-urlencoded") and CALLS[0][3] == "Bearer xoxb-test")
check("…the bytes as they are", CALLS[1][1] == PNG)
check("…shared into the DM with its title and the caption",
      json.loads(CALLS[2][1]["files"]) == [{"id": "F1", "title": "The desk"}]
      and CALLS[2][1]["channel_id"] == "D1" and CALLS[2][1]["initial_comment"] == "The desk", CALLS[2][1])
SL_FAIL["scope"] = True
try:
    sl.send_photo("D1", photo)
    check("an app without files:write is refused", False)
except slack.SlackError as e:
    check("an app without files:write is refused, saying so", "missing_scope" in str(e), str(e))
SL_FAIL["scope"] = False
check("the app's manifest asks for files:write",
      "files:write" in slack.manifest()["oauth_config"]["scopes"]["bot"])

# ─────────────────────────────────────────────────────────────────────────────
print("11. the chat app, end to end")

OWNER = 4242
secrets.put("telegram", "123:" + "A" * 35)
channel.save({"kind": "telegram", "bot": "test_vibe_bot",
              "owners": [{"id": OWNER, "chat": OWNER, "name": "o"}]})
replies = []


seen = []


class FakeLLM(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append(json.loads(self.rfile.read(n)))
        nxt = replies.pop(0) if replies else {"role": "assistant", "content": "(no more)"}
        out = json.dumps({"model": "m", "choices": [{"message": nxt, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 5, "completion_tokens": 5}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


llm = Quiet(("127.0.0.1", 0), FakeLLM)
threading.Thread(target=llm.serve_forever, daemon=True).start()
os.environ["VIBE_OPENROUTER_HOST"] = f"http://127.0.0.1:{llm.server_port}/api/v1"
os.environ["OPENROUTER_API_KEY"] = "sk-or-test"
os.environ["VIBE_BACKEND"] = "openrouter"
import vibe.config as cfg  # noqa: E402
real_backend, cfg.BACKEND = cfg.BACKEND, "openrouter"


def drawing_turn(answer):
    replies[:] = [{"role": "assistant", "content": "",
                   "tool_calls": [{"id": "c1", "type": "function", "function": {
                       "name": "draw_chart", "arguments": json.dumps(BAR)}}]},
                  {"role": "assistant", "content": answer}]


drawing_turn("Videos take more than half of it.")
CALLS.clear()
channel.spool_write("pjob1", {"task": "how is my disk split up?", "chat": OWNER, "msg": 31})
with contextlib.redirect_stderr(io.StringIO()):
    channel_cli.run_job("pjob1")
tg_calls = [(c_[0].rsplit("/", 1)[1], c_[1]) for c_ in CALLS if c_[0].startswith("/tg/")]
kinds = [k for k, _ in tg_calls if k in ("sendPhoto", "sendMessage")]
check("the photo, then the answer", kinds == ["sendPhoto", "sendMessage"], kinds)
ph = tg_calls[[k for k, _ in tg_calls].index("sendPhoto")][1]
check("…the chart as a PNG, a reply to the task",
      (not shutil.which("rsvg-convert")) or (ph["photo"][1] == "image/png"
                                             and ph["photo"][2][:8] == b"\x89PNG\r\n\x1a\n"
                                             and json.loads(ph["reply_parameters"][2])["message_id"] == 31))
ans = next(a for k, a in tg_calls if k == "sendMessage")
check("…and the answer says what it shows, with no picture code in it",
      "Videos take more than half" in ans["text"] and "(picture " not in ans["text"], ans["text"])
check("the run lists the picture", [m["title"] for m in jobs.pictures("pjob1")] == ["Disk use by folder"])
tool_msgs = [m for m in seen[-1]["messages"] if m.get("role") == "tool"]
check("the model was told it was drawn, without the picture's id",
      tool_msgs and "Drawn and shown" in tool_msgs[-1]["content"]
      and "(picture " not in tool_msgs[-1]["content"], tool_msgs)

drawing_turn("Videos lead.")
CALLS.clear()
os.environ["PATH"] = str(BIN)            # no rsvg-convert
channel.spool_write("pjob2", {"task": "again", "chat": OWNER, "msg": 32})
with contextlib.redirect_stderr(io.StringIO()):
    channel_cli.run_job("pjob2")
os.environ["PATH"] = real_path
tg_calls = [(c_[0].rsplit("/", 1)[1], c_[1]) for c_ in CALLS if c_[0].startswith("/tg/")]
texts = [a.get("text", "") for k, a in tg_calls if k == "sendMessage"]
check("without librsvg the chart arrives as text, monospaced, before the answer",
      len(texts) == 2 and "Videos ████████████████████████ 412 GB" in texts[0]
      and any(e_["type"] == "pre" for e_ in tg_calls[0][1].get("entities", []))
      and "Videos lead." in texts[1], texts)
check("…and the run notes why", any("librsvg" in (e_["detail"] or "") for e_ in jobs.events("pjob2")))

os.environ["VIBE_BACKEND"] = "synapd"
cfg.BACKEND = real_backend
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{npass} passed, {nfail} failed")
sys.exit(1 if nfail else 0)
