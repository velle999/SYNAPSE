"""Pictures in replies: a chart the assistant draws, or an image file on this
machine it shows — as StarNet 0.16.0's agents "draw a chart or picture in
their reply".

Two tools, neither of which changes anything:

  draw_chart   numbers the model has, drawn as an SVG (no plotting library:
               this file writes the SVG itself, to the reference palette and
               mark specs of the dataviz method — dark surface, fixed series
               order, thin marks, hairline grid, text in the text inks).
  show_image   an image file already on this machine.

Each picture is kept in data_dir()/pictures/<id>.json (and, for a chart,
<id>.svg and <id>.light.svg — the window shows the one its theme is), the
newest KEEP of them. The tool's answer to the model names the
picture as "(picture <id>)"; whoever shows the turn finds it there — the chat
window (a G record, drawn inline), the REPL (a text rendering and the path),
and a run's ledger (a `picture` event) from which the chat app sends it as a
photo. A phone gets a PNG: rsvg-convert (librsvg) makes one from the SVG;
without it the chart goes as text.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

TOOLS = ("draw_chart", "show_image")
KINDS = ("bar", "line", "parts")
ALIASES = {"pie": "parts", "donut": "parts", "share": "parts", "column": "bar",
           "columns": "bar", "bars": "bar", "hbar": "bar", "lines": "line",
           "area": "line", "trend": "line"}
MAX_LABELS = {"bar": 40, "line": 200, "parts": 24}
MAX_SERIES = {"bar": 4, "line": 8, "parts": 1}
PARTS_SHOWN = 6            # a whole in more parts than this folds the rest into Other
KEEP = 300
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MAX_IMAGE = 20 * 1024 * 1024
_ID = re.compile(r"\(picture (\d{9,11}-[0-9a-f]{6})\)")

# ── the palette: the dataviz reference instance ─────────────────────────────
# The eight categorical slots in their validated order (adjacent pairs clear
# the CVD and normal-vision floors on each surface), the chrome inks, and the
# ink for a share printed inside a fill. Each picture is written in both, and
# the window shows the one its theme is; a phone gets the dark one.
class _Theme:
    def __init__(self, **kw):
        self.__dict__.update(kw)


THEMES = {
    "dark": _Theme(surface="#191919", ink="#efefef", ink2="#9c9c9c", grid="#303030",
                   axis="#474747",
                   series=("#338ced", "#e76624", "#00a888", "#d28e05",
                           "#e24d8b", "#0aac23", "#9887ef", "#eb6263"),
                   on=("#ffffff",) * 8),
    "light": _Theme(surface="#ffffff", ink="#191919", ink2="#666666", grid="#e7e7e7",
                    axis="#c2c2c2",
                    series=("#257de0", "#f47230", "#00b894", "#f2a600",
                            "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"),
                    on=("#ffffff", "#ffffff", "#ffffff", "#0b0b0b",
                        "#ffffff", "#ffffff", "#ffffff", "#ffffff")),
}
_P = THEMES["dark"]
_LOCK = threading.Lock()
FONT = "sans-serif"
W = 720
CHARW = 0.58               # an average sans character, in ems — for fitting text


class ChartError(ValueError):
    """What is wrong with a chart the model asked for, said so it can fix it."""


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "draw_chart",
            "description": (
                "Draw a chart and show it to the person under your answer — in "
                "the chat window, and on their phone when the task came from the "
                "chat app. Use it when numbers compare or change and a picture "
                "says it faster than a list: `bar` to compare amounts across "
                "categories, `line` for values over time, `parts` for how one "
                "whole splits up. Changes nothing. Chart only the real numbers "
                "you have; never invent data to fill one. Afterwards say in a "
                "sentence what it shows — do not list every value again."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "title": {"type": "string",
                              "description": "What it shows, as a short headline"},
                    "labels": {"type": "array", "items": {"type": "string"},
                               "description": "The categories, or the points in time, in order"},
                    "series": {
                        "type": "array",
                        "description": ("One or more named lists of numbers, each as "
                                        "long as `labels` (null for a missing point)"),
                        "items": {"type": "object", "properties": {
                            "name": {"type": "string"},
                            "values": {"type": "array", "items": {"type": ["number", "null"]}}},
                            "required": ["values"]}},
                    "unit": {"type": "string",
                             "description": "What the numbers are: $, %, GB, tokens…"},
                    "caption": {"type": "string", "description": "One line under it: the source or the period"},
                },
                "required": ["kind", "title", "labels", "series"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "show_image",
            "description": (
                "Show the person an image file from this computer — PNG, JPEG, "
                "GIF, WebP or SVG — under your answer, in the chat window and on "
                "their phone when the task came from the chat app. Changes nothing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "caption": {"type": "string", "description": "One line under it"},
                },
                "required": ["path"],
            },
        },
    },
]


# ── the store ───────────────────────────────────────────────────────────────

def pictures_dir() -> Path:
    from vibe.store import data_dir
    d = data_dir() / "pictures"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _new_id() -> str:
    return f"{int(time.time())}-{os.urandom(3).hex()}"


def _prune() -> None:
    metas = sorted(pictures_dir().glob("*.json"), key=_age)
    for old in metas[:-KEEP] if len(metas) > KEEP else []:
        for f in pictures_dir().glob(old.stem + ".*"):
            try:
                f.unlink()
            except OSError:
                pass


def get(pid: str) -> dict | None:
    """A picture's record, or None. Only an id this file made is looked up."""
    if not re.fullmatch(r"\d{9,11}-[0-9a-f]{6}", pid or ""):
        return None
    try:
        return json.loads((pictures_dir() / f"{pid}.json").read_text())
    except (OSError, ValueError):
        return None


def for_model(result: str) -> str:
    """A tool's answer as the model keeps it: without the picture's id, which
    is for the window and the ledger — a model that saw it would say it back."""
    if "(picture " not in (result or ""):
        return result
    return re.sub(r"\s*\(picture \d{9,11}-[0-9a-f]{6}\)", "", result)


def ids(text: str) -> list[str]:
    """Every picture a tool's answer names."""
    return _ID.findall(text or "")


def found(result: str) -> dict | None:
    """The picture a draw_chart / show_image answer names, if it does."""
    m = _ID.search(result or "")
    return get(m.group(1)) if m else None


def wire(meta: dict) -> dict:
    """What the window is sent of a picture (serve.py's G record): the files
    it draws — a chart in each theme, or the image itself — and the words."""
    d = pictures_dir()
    if meta.get("kind") == "chart":
        src, light = str(d / f"{meta['id']}.svg"), str(d / f"{meta['id']}.light.svg")
    else:
        src = light = str(meta.get("file") or "")
    return {"id": meta.get("id", ""), "kind": meta.get("kind", ""), "title": meta.get("title", ""),
            "caption": meta.get("caption", ""), "src": src, "light": light,
            "w": meta.get("w", 0), "h": meta.get("h", 0), "text": meta.get("text", "")}


def png(meta: dict) -> str:
    """A PNG (or JPEG, GIF, WebP) of it for a phone, or "" when none can be
    made: a chart needs rsvg-convert, from librsvg."""
    src = meta.get("file") or ""
    if meta.get("kind") == "image" and Path(src).suffix.lower() in (".png", ".jpg", ".jpeg",
                                                                    ".gif", ".webp"):
        return src if os.path.isfile(src) else ""
    svg = src if meta.get("kind") == "image" else str(pictures_dir() / f"{meta['id']}.svg")
    out = pictures_dir() / f"{meta['id']}.png"
    if out.is_file():
        return str(out)
    tool = shutil.which("rsvg-convert")
    if not tool or not os.path.isfile(svg):
        return ""
    try:
        subprocess.run([tool, "-w", "1440", "-b", THEMES["dark"].surface if meta.get("kind") != "image" else "white",
                        "-o", str(out), svg], check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return str(out) if out.is_file() else ""


# ── the chart, checked ──────────────────────────────────────────────────────

def _num(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    try:
        f = float(str(v).replace(",", "").replace("$", "").replace("%", "").strip())
    except ValueError:
        raise ChartError(f"{v!r} is not a number") from None
    return f if math.isfinite(f) else None


def check(spec: dict) -> dict:
    """The chart the model asked for, tidied, or ChartError saying what to fix."""
    if not isinstance(spec, dict):
        raise ChartError("give kind, title, labels and series")
    kind = str(spec.get("kind") or "bar").strip().lower()
    kind = ALIASES.get(kind, kind)
    if kind not in KINDS:
        raise ChartError(f"kind is one of {', '.join(KINDS)}")
    title = " ".join(str(spec.get("title") or "").split())[:100]
    if not title:
        raise ChartError("a chart needs a title saying what it shows")
    labels = [" ".join(str(x).split())[:60] for x in (spec.get("labels") or [])]
    raw = spec.get("series") or []
    if isinstance(raw, dict):
        raw = [raw]
    if raw and all(isinstance(x, (int, float, str)) or x is None for x in raw):
        raw = [{"values": raw}]          # a bare list of numbers is one series
    series = []
    for i, s in enumerate(raw):
        if isinstance(s, (list, tuple)):
            s = {"values": list(s)}        # a series given as its numbers alone
        if not isinstance(s, dict):
            raise ChartError("each series is {\"name\": …, \"values\": […]}")
        vals = [_num(v) for v in (s.get("values") or [])]
        name = " ".join(str(s.get("name") or "").split())[:40] or (f"Series {i + 1}" if len(raw) > 1 else "")
        series.append({"name": name, "values": vals})
    if not series:
        raise ChartError("give at least one series of numbers")
    if not labels:
        labels = [str(i + 1) for i in range(len(series[0]["values"]))]
    n = len(labels)
    if n > MAX_LABELS[kind]:
        raise ChartError(f"a {kind} chart takes at most {MAX_LABELS[kind]} labels; group them")
    if len(series) > MAX_SERIES[kind]:
        raise ChartError(f"a {kind} chart takes at most {MAX_SERIES[kind]} series"
                         + ("; draw a line chart, or fewer" if kind == "bar" else ""))
    for s in series:
        if len(s["values"]) != n:
            raise ChartError(f"series {s['name'] or 1!r} has {len(s['values'])} values "
                             f"for {n} labels")
    if all(v is None for s in series for v in s["values"]):
        raise ChartError("there are no numbers to draw")
    if kind == "line" and n < 2:
        raise ChartError("a line needs at least two points; use a bar")
    if kind == "bar" and n == 1 and len(series) == 1:
        raise ChartError("one bar is one number: say it instead")
    if kind == "parts":
        if any(v is not None and v < 0 for v in series[0]["values"]):
            raise ChartError("the parts of a whole cannot be negative")
        if sum(1 for v in series[0]["values"] if v) < 2:
            raise ChartError("a whole in fewer than two parts is one number: say it instead")
    unit = " ".join(str(spec.get("unit") or "").split())[:20]
    caption = " ".join(str(spec.get("caption") or "").split())[:160]
    return {"kind": kind, "title": title, "labels": labels, "series": series,
            "unit": unit, "caption": caption}


# ── numbers, as they are printed ────────────────────────────────────────────

def _affix(unit: str) -> tuple[str, str]:
    u = unit.strip()
    if u in ("$", "usd", "USD", "dollars"):
        return "$", ""
    if u in ("€", "eur", "EUR"):
        return "€", ""
    if u in ("£", "gbp", "GBP"):
        return "£", ""
    if u == "%":
        return "", "%"
    return "", ""


def fmt(v: float, unit: str = "", compact: bool | None = None) -> str:
    """1,284 · 12.9K · $4.20 · $4.2M · 37.5% · -30.5K — in full under
    10,000, compact past it (or as `compact` says, for one axis's ticks)."""
    pre, post = _affix(unit)
    sign = "-" if v < 0 else ""
    a = abs(v)
    if compact is None:
        compact = a >= 10_000
    if compact and a >= 1_000:
        for div, s in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if a >= div:
                t = f"{a / div:.1f}".rstrip("0").rstrip(".")
                return f"{sign}{pre}{t}{s}{post}"
    if float(a).is_integer():
        t = f"{int(a):,}"
    elif pre and a >= 0.01:                      # money keeps its cents
        t = f"{a:,.2f}"
    elif a < 0.0001:
        t = f"{a:.1e}"
    elif a < 0.01:
        t = f"{a:.4f}".rstrip("0").rstrip(".")
    else:
        t = f"{a:,.2f}".rstrip("0").rstrip(".")
    return f"{sign}{pre}{t}{post}"


def amount(v: float, unit: str = "") -> str:
    """A value with its unit: $4.20, 37%, 4.1 GB."""
    t = fmt(v, unit)
    return t if not unit or _affix(unit) != ("", "") else f"{t} {unit}"


def _ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if hi == lo:
        hi = lo + (abs(lo) or 1)
    span = hi - lo
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if span / step <= n:
            break
    start = math.floor(lo / step + 1e-9) * step
    end = math.ceil(hi / step - 1e-9) * step
    k = int(round((end - start) / step))
    return [round(start + i * step, 10) for i in range(k + 1)]


# ── the SVG ─────────────────────────────────────────────────────────────────

def _esc(t) -> str:
    return html.escape(str(t), quote=True)


def _tw(text: str, size: float) -> float:
    return len(text) * size * CHARW


def _fit(text: str, size: float, room: float) -> str:
    if _tw(text, size) <= room:
        return text
    n = max(1, int(room / (size * CHARW)) - 1)
    return text[:n].rstrip() + "…"


def _text(x, y, t, size=12, fill=None, anchor="start", weight="normal") -> str:
    fill = fill or _P.ink2
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
            f'fill="{fill}" text-anchor="{anchor}"'
            + (f' font-weight="{weight}"' if weight != "normal" else "") + f'>{_esc(t)}</text>')


def _bar(x, y0, y1, w, r=4.0, horizontal=False) -> str:
    """A bar from its baseline y0 to its data end y1: the data end rounded,
    the baseline square. Horizontal: from x0 to x1 along x, `y` its top."""
    if horizontal:
        x0, x1, top, h = y0, y1, x, w
        length = abs(x1 - x0)
        r = min(r, length, h / 2)
        if length < 0.5:
            return ""
        if x1 >= x0:
            return (f'M{x0:.1f},{top:.1f} H{x1 - r:.1f} Q{x1:.1f},{top:.1f} {x1:.1f},{top + r:.1f} '
                    f'V{top + h - r:.1f} Q{x1:.1f},{top + h:.1f} {x1 - r:.1f},{top + h:.1f} H{x0:.1f} Z')
        return (f'M{x0:.1f},{top:.1f} H{x1 + r:.1f} Q{x1:.1f},{top:.1f} {x1:.1f},{top + r:.1f} '
                f'V{top + h - r:.1f} Q{x1:.1f},{top + h:.1f} {x1 + r:.1f},{top + h:.1f} H{x0:.1f} Z')
    length = abs(y1 - y0)
    r = min(r, length, w / 2)
    if length < 0.5:
        return ""
    if y1 <= y0:                                    # up from the baseline
        return (f'M{x:.1f},{y0:.1f} V{y1 + r:.1f} Q{x:.1f},{y1:.1f} {x + r:.1f},{y1:.1f} '
                f'H{x + w - r:.1f} Q{x + w:.1f},{y1:.1f} {x + w:.1f},{y1 + r:.1f} V{y0:.1f} Z')
    return (f'M{x:.1f},{y0:.1f} V{y1 - r:.1f} Q{x:.1f},{y1:.1f} {x + r:.1f},{y1:.1f} '
            f'H{x + w - r:.1f} Q{x + w:.1f},{y1:.1f} {x + w:.1f},{y1 - r:.1f} V{y0:.1f} Z')


def _head(c: dict, top: float = 34) -> tuple[list[str], float]:
    """The headline, the caption and unit under it, and a legend for two or
    more series. Returns the SVG and where the plot may start."""
    out = [_text(24, top, _fit(c["title"], 18, W - 48), 18, _P.ink, weight="bold")]
    y = top
    sub = " · ".join(x for x in (c["caption"], (c["unit"] if c["unit"] and _affix(c["unit"]) == ("", "")
                                                else "")) if x)
    if sub:
        y += 22
        out.append(_text(24, y, _fit(sub, 13, W - 48), 13, _P.ink2))
    if c["kind"] != "parts" and len(c["series"]) >= 2:
        y += 26
        x = 24
        for i, s in enumerate(c["series"]):
            label = _fit(s["name"], 12, 180)
            if x + 18 + _tw(label, 12) > W - 24:
                x = 24
                y += 20
            out.append(f'<rect x="{x}" y="{y - 10}" width="12" height="12" rx="3" fill="{_P.series[i]}"/>')
            out.append(_text(x + 18, y, label, 12, _P.ink2))
            x += 18 + _tw(label, 12) + 22
    return out, y + 18


def _frame(h: float, body: list[str], c: dict) -> str:
    desc = text(c, width=30)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" version="1.2" baseProfile="tiny" '
            f'width="{W}" height="{int(h)}" viewBox="0 0 {W} {int(h)}">'
            f'<title>{_esc(c["title"])}</title><desc>{_esc(desc)}</desc>'
            f'<rect x="0" y="0" width="{W}" height="{int(h)}" rx="10" fill="{_P.surface}"/>'
            + "".join(body) + "</svg>")


def _bars(c: dict) -> tuple[str, float]:
    labels, series, unit = c["labels"], c["series"], c["unit"]
    n, s = len(labels), len(series)
    vals = [v for se in series for v in se["values"] if v is not None]
    lo, hi = min(0.0, min(vals)), max(0.0, max(vals))
    ticks = _ticks(lo, hi)
    lo, hi = ticks[0], ticks[-1]
    compact = max(abs(lo), abs(hi)) >= 10_000
    tick_txt = [fmt(t, unit, compact) for t in ticks]
    head, top = _head(c)
    body = list(head)
    longest = max((_tw(x, 12) for x in labels), default=0)
    plot_w_guess = W - 24 - 60
    horizontal = n > 8 or n * s > 24 or longest > plot_w_guess / n - 6
    tip = s == 1 and n <= 16
    if horizontal:
        label_w = min(200.0, longest + 8)
        x0, x1 = 24 + label_w + 8, W - 24 - (64 if tip else 12)
        bar_h = min(24.0, max(8.0, (22.0 - 2 * (s - 1)) / s))
        row = s * bar_h + 2 * (s - 1) + 12
        y = top + 8
        def X(v):
            return x0 + (v - lo) / (hi - lo) * (x1 - x0)
        for t, tt in zip(ticks, tick_txt):
            body.append(f'<line x1="{X(t):.1f}" y1="{y - 4:.1f}" x2="{X(t):.1f}" '
                        f'y2="{y + n * row:.1f}" stroke="{_P.axis if t == 0 else _P.grid}" stroke-width="1"/>')
            body.append(_text(X(t), y + n * row + 18, tt, 11, _P.ink2, "middle"))
        for i, lab in enumerate(labels):
            ry = y + i * row + 6
            body.append(_text(x0 - 8, ry + (s * bar_h + 2 * (s - 1)) / 2 + 4,
                              _fit(lab, 12, label_w), 12, _P.ink2, "end"))
            for k, se in enumerate(series):
                v = se["values"][i]
                if v is None:
                    continue
                p = _bar(ry + k * (bar_h + 2), X(0), X(v), bar_h, horizontal=True)
                if p:
                    body.append(f'<path d="{p}" fill="{_P.series[k]}"/>')
                if tip:
                    tx = X(v) + (6 if v >= 0 else -6)
                    body.append(_text(tx, ry + bar_h / 2 + 4, fmt(v, unit), 12, _P.ink,
                                      "start" if v >= 0 else "end"))
        return _frame(y + n * row + 34, body, c), y + n * row + 34
    left = max(_tw(t, 11) for t in tick_txt) + 32
    x0, x1 = left, W - 24
    yt, yb = top + 14, top + 14 + 260
    def Y(v):
        return yb - (v - lo) / (hi - lo) * (yb - yt)
    for t, tt in zip(ticks, tick_txt):
        body.append(f'<line x1="{x0:.1f}" y1="{Y(t):.1f}" x2="{x1:.1f}" y2="{Y(t):.1f}" '
                    f'stroke="{_P.axis if t == 0 else _P.grid}" stroke-width="1"/>')
        body.append(_text(x0 - 10, Y(t) + 4, tt, 11, _P.ink2, "end"))
    # a value printed under a negative bar needs the row the labels sit on
    below = 22 if tip and lo < 0 else 0
    band = (x1 - x0) / n
    bw = min(24.0, (band * 0.7 - 2 * (s - 1)) / s)
    group = s * bw + 2 * (s - 1)
    for i, lab in enumerate(labels):
        gx = x0 + i * band + (band - group) / 2
        for k, se in enumerate(series):
            v = se["values"][i]
            if v is None:
                continue
            p = _bar(gx + k * (bw + 2), Y(0), Y(v), bw)
            if p:
                body.append(f'<path d="{p}" fill="{_P.series[k]}"/>')
            if tip:
                ty = Y(v) - 8 if v >= 0 else Y(v) + 18
                body.append(_text(gx + bw / 2, ty, fmt(v, unit), 12, _P.ink, "middle"))
        body.append(_text(x0 + i * band + band / 2, yb + 20 + below, _fit(lab, 12, band - 4),
                          12, _P.ink2, "middle"))
    return _frame(yb + 38 + below, body, c), yb + 38 + below


def _lines(c: dict) -> tuple[str, float]:
    labels, series, unit = c["labels"], c["series"], c["unit"]
    n, s = len(labels), len(series)
    vals = [v for se in series for v in se["values"] if v is not None]
    lo, hi = min(vals), max(vals)
    if lo >= 0 and lo <= hi * 0.25:
        lo = 0.0
    ticks = _ticks(lo, hi)
    lo, hi = ticks[0], ticks[-1]
    compact = max(abs(lo), abs(hi)) >= 10_000
    tick_txt = [fmt(t, unit, compact) for t in ticks]
    head, top = _head(c)
    body = list(head)
    ends = s <= 4
    end_w = max((_tw(fmt(next((v for v in reversed(se["values"]) if v is not None), 0), unit), 12)
                 for se in series), default=0) + 18 if ends else 0
    left = max(_tw(t, 11) for t in tick_txt) + 32
    x0, x1 = left, W - 24 - end_w
    yt, yb = top + 14, top + 14 + 250
    def X(i):
        return x0 + i * (x1 - x0) / (n - 1)
    def Y(v):
        return yb - (v - lo) / (hi - lo) * (yb - yt)
    for t, tt in zip(ticks, tick_txt):
        body.append(f'<line x1="{x0:.1f}" y1="{Y(t):.1f}" x2="{x1:.1f}" y2="{Y(t):.1f}" '
                    f'stroke="{_P.axis if t == ticks[0] else _P.grid}" stroke-width="1"/>')
        body.append(_text(x0 - 10, Y(t) + 4, tt, 11, _P.ink2, "end"))
    # x labels: as many as fit side by side, the first and last always.
    widest = max(_tw(x, 11) for x in labels) + 12
    step = max(1, math.ceil(widest / ((x1 - x0) / (n - 1))))
    shown = set(range(0, n, step)) | {n - 1}
    if n - 1 - (max(shown - {n - 1}) if len(shown) > 1 else 0) < step and n - 1 > 0:
        shown.discard(max(shown - {n - 1}))
    for i in sorted(shown):
        body.append(_text(X(i), yb + 20, labels[i], 11, _P.ink2,
                          "start" if i == 0 else "end" if i == n - 1 else "middle"))
    for k, se in enumerate(series):
        runs, cur = [], []
        for i, v in enumerate(se["values"]):
            if v is None:
                if cur:
                    runs.append(cur)
                cur = []
            else:
                cur.append((X(i), Y(v)))
        if cur:
            runs.append(cur)
        for r in runs:
            if len(r) == 1:
                body.append(f'<circle cx="{r[0][0]:.1f}" cy="{r[0][1]:.1f}" r="3" fill="{_P.series[k]}"/>')
                continue
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in r)
            body.append(f'<polyline points="{pts}" fill="none" stroke="{_P.series[k]}" stroke-width="2" '
                        f'stroke-linejoin="round" stroke-linecap="round"/>')
        last = next(((i, v) for i, v in reversed(list(enumerate(se["values"]))) if v is not None), None)
        if last:
            ex, ey = X(last[0]), Y(last[1])
            body.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="6" fill="{_P.surface}"/>')
            body.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="4" fill="{_P.series[k]}"/>')
            if ends:
                body.append(_text(ex + 10, ey + 4, fmt(last[1], unit), 12, _P.ink))
    return _frame(yb + 38, body, c), yb + 38


def _parts(c: dict) -> tuple[str, float]:
    labels, unit = c["labels"], c["unit"]
    items = [(lab, v) for lab, v in zip(labels, c["series"][0]["values"]) if v]
    if len(items) > PARTS_SHOWN:
        keep = sorted(items, key=lambda x: -x[1])[:PARTS_SHOWN - 1]
        rest = sum(v for lab, v in items if (lab, v) not in keep)
        items = [x for x in items if x in keep] + [("Other", rest)]
    total = sum(v for _, v in items)
    head, top = _head(c)
    body = list(head)
    x, y, h = 24.0, top + 14, 28.0
    span = W - 48 - 2 * (len(items) - 1)
    inside = []
    for i, (lab, v) in enumerate(items):
        w = span * v / total
        share = f"{v / total * 100:.0f}%"
        body.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(w, 1):.1f}" height="{h}" rx="4" '
                    f'fill="{_P.series[i]}"/>')
        fits = _tw(share, 13) + 16 <= w
        inside.append(fits)
        if fits:
            body.append(_text(x + 8, y + 19, share, 13, _P.on[i], weight="bold"))
        x += w + 2
    ly = y + h + 30
    col = (W - 48) / 2
    for i, (lab, v) in enumerate(items):
        cx, cy = 24 + (i % 2) * col, ly + (i // 2) * 24
        extra = f" · {amount(v, unit)}" + ("" if inside[i] else f" ({v / total * 100:.0f}%)")
        body.append(f'<rect x="{cx:.1f}" y="{cy - 10:.1f}" width="12" height="12" rx="3" fill="{_P.series[i]}"/>')
        body.append(_text(cx + 18, cy, _fit(lab, 12, col - 120) + extra, 12, _P.ink2))
    hh = ly + ((len(items) + 1) // 2) * 24 + 8
    return _frame(hh, body, c), hh


def svg(c: dict, theme: str = "dark") -> tuple[str, int]:
    """The chart (already checked) as SVG in `theme`, and its height."""
    global _P
    with _LOCK:
        _P = THEMES[theme]
        try:
            s, h = {"bar": _bars, "line": _lines, "parts": _parts}[c["kind"]](c)
        finally:
            _P = THEMES["dark"]
    return s, int(h)


# ── the chart as text: the REPL, and a phone with no PNG ────────────────────

def _spark(vals: list) -> str:
    marks = "▁▂▃▄▅▆▇█"
    have = [v for v in vals if v is not None]
    lo, hi = min(have), max(have)
    return "".join(" " if v is None else marks[0 if hi == lo else
                                                 min(7, int((v - lo) / (hi - lo) * 7.999))]
                   for v in vals)


def text(c: dict, width: int = 24) -> str:
    """What the chart says, in lines a terminal or a phone shows as they are."""
    unit = c["unit"]
    lines = [c["title"]] + ([c["caption"]] if c["caption"] else [])
    if c["kind"] == "line":
        for se in c["series"]:
            vals = se["values"]
            if len(vals) > 60:
                k = math.ceil(len(vals) / 60)
                vals = [v for i, v in enumerate(vals) if i % k == 0]
            have = [v for v in se["values"] if v is not None]
            last = next(v for v in reversed(se["values"]) if v is not None)
            lines.append((f"{se['name']}: " if se["name"] else "") + _spark(vals))
            lines.append(f"  {c['labels'][0]} → {c['labels'][-1]} · low {amount(min(have), unit)}"
                         f" · high {amount(max(have), unit)} · last {amount(last, unit)}")
        return "\n".join(lines)
    if c["kind"] == "parts":
        items = [(lab, v) for lab, v in zip(c["labels"], c["series"][0]["values"]) if v]
        total = sum(v for _, v in items)
        lw = min(18, max(len(lab) for lab, _ in items))
        for lab, v in items:
            n = round(v / total * width)
            lines.append(f"{lab[:lw]:<{lw}} {'█' * n}{' ' * (width - n)} "
                         f"{v / total * 100:3.0f}% {amount(v, unit)}")
        return "\n".join(lines)
    vals = [v for se in c["series"] for v in se["values"] if v is not None]
    top = max(abs(v) for v in vals) or 1
    lw = min(18, max(len(x) for x in c["labels"]))
    sw = max(len(se["name"]) for se in c["series"])
    for i, lab in enumerate(c["labels"]):
        for k, se in enumerate(c["series"]):
            v = se["values"][i]
            name = lab[:lw] if k == 0 else ""
            tag = f" {se['name']:<{sw}}" if len(c["series"]) > 1 else ""
            if v is None:
                lines.append(f"{name:<{lw}}{tag} –")
                continue
            n = round(abs(v) / top * width)
            lines.append(f"{name:<{lw}}{tag} {'█' * n or '▏'} {amount(v, unit)}")
    return "\n".join(lines)


# ── the tools ───────────────────────────────────────────────────────────────

def draw_chart(**spec) -> str:
    try:
        c = check(spec)
    except ChartError as e:
        return f"Error: the chart was not drawn: {e}."
    body, h = svg(c)
    pid = _new_id()
    d = pictures_dir()
    (d / f"{pid}.svg").write_text(body)
    (d / f"{pid}.light.svg").write_text(svg(c, "light")[0])
    meta = {"id": pid, "kind": "chart", "chart": c["kind"], "title": c["title"],
            "caption": c["caption"], "w": W, "h": h, "made": time.time(),
            "text": text(c)}
    (d / f"{pid}.json").write_text(json.dumps(meta, ensure_ascii=False))
    _prune()
    return (f"Drawn and shown to the person under your answer: “{c['title']}” "
            f"(picture {pid}). Say in a sentence what it shows; do not list every value again.")


def _is_image(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(512)
    except OSError:
        return False
    return (head.startswith(b"\x89PNG\r\n\x1a\n") or head.startswith(b"\xff\xd8\xff")
            or head[:6] in (b"GIF87a", b"GIF89a")
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or b"<svg" in head.lower())


def dims(path) -> tuple[int, int]:
    """An image's width and height from its header, or (0, 0) — so the
    window can show it at its own size without loading it whole first."""
    import struct
    try:
        with open(path, "rb") as f:
            head = f.read(64 * 1024)
    except OSError:
        return 0, 0
    try:
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return struct.unpack(">II", head[16:24])
        if head[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", head[6:10])
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            kind = head[12:16]
            if kind == b"VP8X":
                return (1 + int.from_bytes(head[24:27], "little"),
                        1 + int.from_bytes(head[27:30], "little"))
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", head[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                b = int.from_bytes(head[21:25], "little")
                return 1 + (b & 0x3FFF), 1 + ((b >> 14) & 0x3FFF)
        if head.startswith(b"\xff\xd8"):
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                m = head[i + 1]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7 or m == 0xFF:
                    i += 1 if m == 0xFF else 2
                    continue
                n = struct.unpack(">H", head[i + 2:i + 4])[0]
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", head[i + 5:i + 9])
                    return w, h
                i += 2 + n
            return 0, 0
        if b"<svg" in head.lower():
            tag = re.search(rb"<svg\b[^>]*>", head, re.I | re.S)
            t = tag.group(0) if tag else b""
            wm = re.search(rb'\swidth="([\d.]+)(px)?"', t)
            hm = re.search(rb'\sheight="([\d.]+)(px)?"', t)
            if wm and hm:
                return int(float(wm.group(1))), int(float(hm.group(1)))
            vb = re.search(rb'viewBox="[\d.\s,-]*?([\d.]+)[\s,]+([\d.]+)"', t)
            if vb:
                return int(float(vb.group(1))), int(float(vb.group(2)))
    except (struct.error, ValueError):
        pass
    return 0, 0


def show_image(path: str = "", caption: str = "") -> str:
    p = Path(os.path.expanduser(str(path or ""))).resolve()
    if not str(path or "").strip():
        return "Error: give the image's path."
    if p.suffix.lower() not in IMAGE_TYPES:
        return f"Error: {p.name} is not a picture it can show ({', '.join(IMAGE_TYPES)})."
    if not p.is_file():
        return f"Error: no such file: {p}"
    if p.stat().st_size > MAX_IMAGE:
        return f"Error: {p.name} is over {MAX_IMAGE // (1024 * 1024)} MB."
    if not _is_image(p):
        return f"Error: {p.name} is not an image, whatever its name says."
    pid = _new_id()
    title = " ".join(str(caption or "").split())[:160] or p.name
    w, h = dims(p)
    meta = {"id": pid, "kind": "image", "file": str(p), "title": title, "caption": "",
            "w": w, "h": h, "made": time.time(), "text": f"{title}\n{p}"}
    (pictures_dir() / f"{pid}.json").write_text(json.dumps(meta, ensure_ascii=False))
    _prune()
    return f"Shown to the person under your answer: {p.name} (picture {pid})."


# ── pictures IN: a photo from the phone, or one attached in the window ──────
#
# The message keeps its text a string, as everything that reads a message
# expects, and carries the pictures beside it: {"role": "user", "content":
# "…", "images": [path, …]}. Each backend's request is made from that here —
# an OpenAI-style image part (the cloud providers and ollama), an Anthropic
# image block, or, for a model that cannot see, a note saying a picture came
# and where it is. The text always names the file, so a task can do
# something with it ("set this as my wallpaper").

INBOX_KEEP = 100
MODEL_EDGE = 1568           # the longest edge a model is sent: Claude's own cap
MODEL_BYTES = 3_500_000     # and the most bytes, well under every provider's limit
MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".gif": "image/gif", ".webp": "image/webp"}
BLIND = re.compile(r"image|vision|multimodal|modalit|content must be a string|"
                   r"unknown variant|does not support", re.I)


def inbox_dir() -> Path:
    d = pictures_dir() / "in"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _age(q: Path) -> tuple:
    try:
        return (q.stat().st_mtime_ns, q.name)
    except OSError:
        return (0, q.name)


def receive(data: bytes, name: str = "") -> str:
    """Keep a picture somebody sent, and return its path — or "" when it is
    not a picture this can use (PNG, JPEG, GIF or WebP, at most MAX_IMAGE)."""
    if not data or len(data) > MAX_IMAGE:
        return ""
    head = data[:16]
    ext = (".png" if head.startswith(b"\x89PNG\r\n\x1a\n") else
           ".jpg" if head.startswith(b"\xff\xd8\xff") else
           ".gif" if head[:6] in (b"GIF87a", b"GIF89a") else
           ".webp" if head[:4] == b"RIFF" and data[8:12] == b"WEBP" else "")
    if not ext:
        return ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name or "").stem)[:40].strip("-.") or "picture"
    out = inbox_dir() / f"{_new_id()}-{stem}{ext}"
    out.write_bytes(data)
    # By when each came, not by name: two in the same second sort by the
    # random half of their ids.
    olds = sorted(inbox_dir().iterdir(), key=_age)
    for old in olds[:-INBOX_KEEP] if len(olds) > INBOX_KEEP else []:
        try:
            old.unlink()
        except OSError:
            pass
    return str(out)


def attachable(path: str) -> tuple[str, str]:
    """(the picture's full path, "") when `path` is one a message can carry,
    or ("", what is wrong) in words."""
    p = Path(os.path.expanduser(str(path or "").strip())).resolve() if str(path or "").strip() else None
    if p is None:
        return "", "give the picture's path"
    if not p.is_file():
        return "", f"no such file: {p}"
    if p.suffix.lower() not in MEDIA or not _is_image(p) or p.suffix.lower() == ".svg":
        return "", f"{p.name} is not a PNG, JPEG, GIF or WebP picture"
    if p.stat().st_size > MAX_IMAGE:
        return "", f"{p.name} is over {MAX_IMAGE // (1024 * 1024)} MB"
    return str(p), ""


def _sized(path: str) -> tuple[bytes, str]:
    """The picture's bytes and type as a model is sent them: made smaller
    when its longest edge is over MODEL_EDGE or it is over MODEL_BYTES —
    with Pillow, or ImageMagick, whichever is here — and as it is otherwise."""
    p = Path(path)
    media = MEDIA.get(p.suffix.lower(), "image/png")
    data = p.read_bytes()
    w, h = dims(p)
    if max(w, h) <= MODEL_EDGE and len(data) <= MODEL_BYTES:
        return data, media
    small = p.with_name(p.stem + ".fit.jpg")
    if small.is_file():
        return small.read_bytes(), "image/jpeg"
    try:
        from PIL import Image
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((MODEL_EDGE, MODEL_EDGE))
            im.save(small, "JPEG", quality=85)
        return small.read_bytes(), "image/jpeg"
    except Exception:                               # noqa: BLE001
        pass
    tool = shutil.which("magick") or shutil.which("convert")
    if tool:
        try:
            subprocess.run([tool, f"{p}[0]", "-resize", f"{MODEL_EDGE}x{MODEL_EDGE}>",
                            "-quality", "85", str(small)], check=True, capture_output=True,
                           timeout=60)
            return small.read_bytes(), "image/jpeg"
        except (OSError, subprocess.SubprocessError):
            pass
    return data, media


def _b64(path: str) -> tuple[str, str]:
    import base64
    data, media = _sized(path)
    return base64.b64encode(data).decode(), media


def named(text: str, images: list) -> str:
    """The message's words, with the pictures it carries named under them."""
    if not images:
        return text
    lines = "\n".join(f"[Picture attached: {p}]" for p in images)
    return f"{text}\n\n{lines}" if (text or "").strip() else lines


def openai_messages(messages: list) -> list:
    """Messages for an OpenAI-style API (the cloud providers, ollama): a
    message with pictures becomes text and image parts; none keeps `images`."""
    out = []
    for m in messages:
        imgs = m.get("images")
        if not imgs:
            out.append({k: v for k, v in m.items() if k != "images"} if "images" in m else m)
            continue
        parts = [{"type": "text", "text": m.get("content") or ""}]
        for path in imgs:
            try:
                b, media = _b64(path)
            except OSError:
                continue
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media};base64,{b}"}})
        out.append({**{k: v for k, v in m.items() if k != "images"}, "content": parts})
    return out


def anthropic_blocks(text: str, images: list) -> list:
    """An Anthropic user turn's content: the pictures, then the words."""
    blocks = []
    for path in images:
        try:
            b, media = _b64(path)
        except OSError:
            continue
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": b}})
    blocks.append({"type": "text", "text": text or "(a picture)"})
    return blocks


def go_blind(messages: list) -> bool:
    """For a model that refused a picture: the same messages, changed in
    place (a retry finds its turn again by identity), as blind_messages()
    makes them. True when there was a picture to take out."""
    changed = False
    for m, b in zip(messages, blind_messages(messages)):
        if m.get("images"):
            m["content"] = b["content"]
            del m["images"]
            changed = True
    return changed


def blind_messages(messages: list) -> list:
    """Messages for a model that cannot see: the pictures dropped, and the
    message saying so (its text already names each file)."""
    out = []
    for m in messages:
        if not m.get("images"):
            out.append({k: v for k, v in m.items() if k != "images"} if "images" in m else m)
            continue
        n = len(m["images"])
        out.append({**{k: v for k, v in m.items() if k != "images"},
                    "content": (m.get("content") or "")
                    + f"\n\n[{'A picture was' if n == 1 else f'{n} pictures were'} sent with this, "
                      "but this model cannot see pictures: it has only the file's path. Say so.]"})
    return out


MAP = {"draw_chart": lambda args: draw_chart(**(args or {})),
       "show_image": lambda args: show_image(**{k: v for k, v in (args or {}).items()
                                                if k in ("path", "caption")})}
