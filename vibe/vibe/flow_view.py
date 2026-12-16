"""flow_view.py — a workflow as a picture, and the edits the window makes to it.

The window draws a flow and lets a person change it by pointing; this file
does the arithmetic for both, so the window draws boxes where it is told and
holds no idea of what a flow is.

  layout(tree)               nodes, frames and edges, placed, in pixels at
                             100% text size (the window scales them)
  edit(line, op)             one change to the line, checked: the new line,
                             its layout, what to select — or why not

⛔ A NODE'S ID IS THE PATH THE RUN REPORTS. flows.py names each step by where
it is as it walks the tree ("0.2.1.0": stage 2 of the line, its branch 1, that
branch's stage 0), and sends that path to the window as the step starts and
ends. The layout gives every box the same path, so lighting up the step that
is working is a lookup, never a guess — and tests/flows_test.py runs flows of
every shape and checks that each path a run reports is a box here.

  a line's stage i            P.i          (the line itself is "0")
  a branch b of each/parts/
    turns, its stage j        P.b.j        (the branch: P.b)
  a lane b of route           P.b (its label), its stage j P.b.j
  a loop's stage j            P.j          (no branch level: a loop has one body)

⚠ EVERY EDIT IS CHECKED BY PARSING ITS RESULT. An edit builds a new tree and
the line it writes is read back through flows.parse — the same check `vibe
flow add` makes — so the window cannot make a flow the command line would
refuse, and an edit that would is answered with flows.parse's own reason.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import copy

from vibe import flows
from vibe.flows import ASSISTANT, SPLITS, FlowError

BOX_W, BOX_H = 132, 44      # a step
GAP_X, GAP_Y = 40, 12       # between stages; between branches
PAD, HEAD = 10, 24          # a frame's padding; its title row
LANE_W, LANE_H = 104, 26    # a route's lane label
BACK_H = 22                 # the track a loop's return arrow runs along
PORT = 26                   # the in and out circles

KIND_LABEL = {"each": "copy to each", "parts": "split the job", "turns": "take turns",
              "route": "sort by its words", "loop": "draft and review"}
WRAPS = ("each", "parts", "turns", "route", "loop")


# ── the picture ─────────────────────────────────────────────────────────────

def _measure(t: dict) -> tuple[int, int]:
    k = t["kind"]
    if k in ("step", "handoff"):
        return BOX_W, BOX_H
    if k == "seq":
        ms = [_measure(s) for s in t["stages"]]
        return (sum(w for w, _ in ms) + GAP_X * (len(ms) - 1), max(h for _, h in ms))
    if k in SPLITS:
        ms = [_measure(b) for b in t["branches"]]
        return (max(w for w, _ in ms) + 2 * PAD,
                HEAD + sum(h for _, h in ms) + GAP_Y * (len(ms) - 1) + PAD)
    if k == "route":
        ms = [_measure(ln["then"]) for ln in t["lanes"]]
        return (LANE_W + GAP_X + max(w for w, _ in ms) + 2 * PAD,
                HEAD + sum(max(h, LANE_H) for _, h in ms) + GAP_Y * (len(ms) - 1) + PAD)
    if k == "loop":
        w, h = _measure(t["body"])
        return w + 2 * PAD, HEAD + h + BACK_H + PAD
    return BOX_W, BOX_H


def _lane_label(ln: dict) -> str:
    return ln.get("lane") or ", ".join(ln.get("words") or ())


class _Out:
    def __init__(self, members: dict | None):
        self.nodes: list[dict] = []
        self.frames: list[dict] = []
        self.edges: list[dict] = []
        self.members = members

    def node(self, **n) -> str:
        self.nodes.append(n)
        return n["id"]

    def join(self, outs: list[str], ins: list[str]) -> None:
        for a in outs:
            for b in ins:
                self.edges.append({"from": a, "to": b})


def _seq(t: dict, prefix: str, x: int, y: int, o: _Out) -> tuple[list, list]:
    """Place a line's stages left to right, each centred in the line's height.
    Returns the ids that edges come INTO and go OUT of."""
    _, h = _measure(t)
    ins: list[str] = []
    prev: list[str] = []
    cx = x
    for i, st in enumerate(t["stages"]):
        w, sh = _measure(st)
        a, b = _stage(st, f"{prefix}.{i}", cx, y + (h - sh) // 2, o)
        if i == 0:
            ins = a
        else:
            o.join(prev, a)
        prev = b
        cx += w + GAP_X
    return ins, prev


def _stage(st: dict, at: str, x: int, y: int, o: _Out) -> tuple[list, list]:
    k = st["kind"]
    if k == "step":
        who = st["who"]
        n = {"id": at, "kind": "step", "label": who, "who": who,
             "x": x, "y": y, "w": BOX_W, "h": BOX_H}
        if o.members is not None:
            m = o.members.get(who)
            n["missing"] = who != ASSISTANT and m is None
            n["role"] = (m or {}).get("role", "") if who != ASSISTANT else "the assistant"
            n["level"] = (m or {}).get("level", 1)
        o.node(**n)
        return [at], [at]
    if k == "handoff":
        o.node(id=at, kind="handoff", label="@" + st["flow"], flow=st["flow"],
               x=x, y=y, w=BOX_W, h=BOX_H)
        return [at], []
    w, h = _measure(st)
    frame = {"id": at, "kind": k, "label": KIND_LABEL.get(k, k),
             "x": x, "y": y, "w": w, "h": h}
    o.frames.append(frame)
    if k in SPLITS:
        ins, outs = [], []
        cy = y + HEAD
        for b, br in enumerate(st["branches"]):
            _, bh = _measure(br)
            a, z = _seq(br, f"{at}.{b}", x + PAD, cy, o)
            ins += a
            outs += z
            cy += bh + GAP_Y
        return ins, outs
    if k == "route":
        ins, outs = [], []
        cy = y + HEAD
        for b, ln in enumerate(st["lanes"]):
            _, bh = _measure(ln["then"])
            row = max(bh, LANE_H)
            lane = o.node(id=f"{at}.{b}", kind="lane", label=_lane_label(ln),
                          other=ln.get("lane") == "else",
                          x=x + PAD, y=cy + (row - LANE_H) // 2, w=LANE_W, h=LANE_H)
            a, z = _seq(ln["then"], f"{at}.{b}", x + PAD + LANE_W + GAP_X,
                        cy + (row - bh) // 2, o)
            o.join([lane], a)
            ins.append(lane)
            outs += z
            cy += row + GAP_Y
        return ins, outs
    if k == "loop":
        frame["passes"] = st["passes"]
        a, z = _seq(st["body"], at, x + PAD, y + HEAD, o)
        if a and z:
            o.edges.append({"from": z[-1], "to": a[0], "back": True,
                            "track": y + h - PAD - BACK_H // 2})
        return a, z
    return [], []


def _members() -> dict:
    """{name: {role, level}} for every member, and the assistant."""
    from vibe import crew
    try:
        from vibe import xp
        levels = {k: v.get("level", 1) for k, v in xp.table().items()}
    except Exception:                               # noqa: BLE001
        levels = {}
    out = {m["name"]: {"role": m.get("role", ""), "level": levels.get(m["name"], 1)}
           for m in crew.members()}
    out[ASSISTANT] = {"role": "the assistant", "level": levels.get(ASSISTANT, 1)}
    return out


def layout(tree: dict, members: dict | None = None) -> dict:
    """{"nodes", "frames", "edges", "w", "h"} — every box, every frame around
    branches, every arrow, placed. `members` ({name: {role, level}}) marks the
    names nobody on the crew has; None looks them up, {} leaves them out."""
    if members is None:
        members = _members()
    o = _Out(members or None)
    w, h = _measure(tree)
    H = max(h, PORT)
    o.node(id="in", kind="in", label="the task", x=0, y=(H - PORT) // 2, w=PORT, h=PORT)
    sx = PORT + GAP_X
    ins, outs = _seq(tree, "0", sx, (H - h) // 2, o)
    o.join(["in"], ins)
    W = sx + w
    if outs:                                    # no hand-off: the answer comes out
        o.node(id="out", kind="out", label="the answer", x=W + GAP_X,
               y=(H - PORT) // 2, w=PORT, h=PORT)
        o.join(outs, ["out"])
        W += GAP_X + PORT
    return {"nodes": o.nodes, "frames": o.frames, "edges": o.edges, "w": W, "h": H}


def ids(tree: dict) -> set:
    """Every id a box or a frame has — what a run's paths are checked against."""
    lay = layout(tree, {})
    return {n["id"] for n in lay["nodes"]} | {f["id"] for f in lay["frames"]}


# ── finding a place in the tree ─────────────────────────────────────────────

def _walk(tree: dict, at: str):
    """What `at` names: ("stage", seq, i, prefix) for a stage of a line, or
    ("branch", container, b, prefix) for a branch of each/parts/turns or a lane
    of a route. FlowError if it names nothing."""
    parts = (at or "").split(".")
    if not parts or parts[0] != "0":
        raise FlowError(f"nothing is at {at!r}")
    seq, prefix = tree, "0"
    rest = [int(p) for p in parts[1:] if p.isdigit()]
    if len(rest) != len(parts) - 1:
        raise FlowError(f"nothing is at {at!r}")
    if not rest:
        return ("line", tree, -1, "0")
    while True:
        i = rest.pop(0)
        if not 0 <= i < len(seq["stages"]):
            raise FlowError(f"nothing is at {at!r}")
        if not rest:
            return ("stage", seq, i, prefix)
        st = seq["stages"][i]
        here = f"{prefix}.{i}"
        if st["kind"] == "loop":
            seq, prefix = st["body"], here
            continue
        kids = (st.get("branches") if st["kind"] in SPLITS
                else [ln["then"] for ln in st["lanes"]] if st["kind"] == "route" else None)
        if kids is None:
            raise FlowError(f"nothing is at {at!r}")
        b = rest.pop(0)
        if not 0 <= b < len(kids):
            raise FlowError(f"nothing is at {at!r}")
        if not rest:
            return ("branch", st, b, here)
        seq, prefix = kids[b], f"{here}.{b}"


def _stage_at(tree: dict, at: str) -> tuple[dict, int, str]:
    what, seq, i, prefix = _walk(tree, at)
    if what != "stage":
        raise FlowError("choose a step or a box around steps")
    return seq, i, prefix


def _step(who: str) -> dict:
    who = (who or "").strip().lower()
    if not who:
        raise FlowError("which member? choose one from the crew, or assistant")
    if not flows._NAME_RE.match(who):
        raise FlowError(f"a member's name is a-z 0-9 _ -: {who!r}")
    return {"kind": "step", "who": who}


def _lane_key(words: str) -> dict:
    words = (words or "").strip()
    if not words:
        raise FlowError("a lane needs its words: one word, or several with commas")
    ws = [w.strip().lower() for w in words.split(",") if w.strip()]
    if any(w == "else" for w in ws):
        raise FlowError("else is the lane for what the others do not take — "
                        "there is one already")
    if len(ws) == 1 and flows._NAME_RE.match(ws[0]):
        return {"lane": ws[0]}
    return {"words": ws}


def _tidy(t: dict):
    """After a removal: a line with no stages, a branch with none, a split
    with one branch, a route with only else, a loop with nothing in it —
    each folded away. Returns the stage, a list of stages to splice into the
    line around it, or None."""
    k = t["kind"]
    if k == "seq":
        out = []
        for st in t["stages"]:
            r = _tidy(st)
            if isinstance(r, list):
                out += r
            elif r is not None:
                out.append(r)
        t["stages"] = out
        return t if out else None
    if k in SPLITS:
        t["branches"] = [b for b in (_tidy(b) for b in t["branches"]) if b is not None]
        if not t["branches"]:
            return None
        if len(t["branches"]) == 1:
            return t["branches"][0]["stages"]
        return t
    if k == "route":
        lanes = []
        for ln in t["lanes"]:
            then = _tidy(ln["then"])
            if then is not None:
                lanes.append({**ln, "then": then})
            elif ln.get("lane") == "else":
                raise FlowError("the else lane needs a step: it takes what the "
                                "other lanes do not")
        if not lanes:
            return None
        if len(lanes) == 1:
            return lanes[0]["then"]["stages"]
        t["lanes"] = lanes
        return t
    if k == "loop":
        body = _tidy(t["body"])
        if body is None:
            return None
        t["body"] = body
        return t
    return t


# ── the edits ───────────────────────────────────────────────────────────────

def _apply(tree: dict, op: dict) -> str:
    """Change `tree` in place by `op`; return the id to select after it."""
    k = op.get("op")
    at = str(op.get("at") or "")
    if k == "add":
        new = _step(op.get("who", ""))
        if at in ("", "0"):
            stages = tree["stages"]
            i = len(stages) - (1 if stages and stages[-1]["kind"] == "handoff" else 0)
            stages.insert(i, new)
            return f"0.{i}"
        what, node, i, prefix = _walk(tree, at)
        if what == "branch":
            seq = (node["branches"][i] if node["kind"] in SPLITS
                   else node["lanes"][i]["then"])
            seq["stages"].append(new)
            return f"{prefix}.{i}.{len(seq['stages']) - 1}"
        j = i + (0 if op.get("where") == "before" else 1)
        node["stages"].insert(j, new)
        return f"{prefix}.{j}"
    if k == "set":
        seq, i, _ = _stage_at(tree, at)
        st = seq["stages"][i]
        if st["kind"] == "step":
            seq["stages"][i] = _step(op.get("who", ""))
        elif st["kind"] == "handoff":
            flows.check_name(str(op.get("flow") or ""))
            st["flow"] = op["flow"]
        elif st["kind"] == "loop" and "passes" in op:
            st["passes"] = int(op["passes"])
        else:
            raise FlowError("choose a step to change who does it")
        return at
    if k == "passes":
        seq, i, _ = _stage_at(tree, at)
        st = seq["stages"][i]
        if st["kind"] != "loop":
            raise FlowError("only a loop has passes")
        try:
            st["passes"] = int(op.get("n"))
        except (TypeError, ValueError):
            raise FlowError("passes is a number, 1 to 5") from None
        return at
    if k == "wrap":
        how = op.get("how")
        if how not in WRAPS:
            raise FlowError("wrap it in each, parts, turns, route or loop")
        seq, i, _ = _stage_at(tree, at)
        st = seq["stages"][i]
        if st["kind"] == "handoff":
            raise FlowError("a hand-off goes at the end on its own")
        twin = copy.deepcopy(st)
        if how in SPLITS:
            new = {"kind": how, "branches": [{"kind": "seq", "stages": [st]},
                                             {"kind": "seq", "stages": [twin]}]}
        elif how == "route":
            new = {"kind": "route", "lanes": [
                {"lane": "code", "then": {"kind": "seq", "stages": [st]}},
                {"lane": "else", "then": {"kind": "seq", "stages": [twin]}}]}
        else:
            new = {"kind": "loop", "body": {"kind": "seq", "stages": [st]}, "passes": 3}
        seq["stages"][i] = new
        return at
    if k == "unwrap":
        seq, i, _ = _stage_at(tree, at)
        st = seq["stages"][i]
        if st["kind"] in SPLITS:
            inner = st["branches"][0]["stages"]
        elif st["kind"] == "route":
            inner = st["lanes"][0]["then"]["stages"]
        elif st["kind"] == "loop":
            inner = st["body"]["stages"]
        else:
            raise FlowError("choose a box around steps to take them out of it")
        seq["stages"][i:i + 1] = inner
        return at
    if k == "branch":
        seq, i, _ = _stage_at(tree, at)
        st = seq["stages"][i]
        new = {"kind": "seq", "stages": [_step(op.get("who") or ASSISTANT)]}
        if st["kind"] in SPLITS:
            st["branches"].append(new)
            return f"{at}.{len(st['branches']) - 1}.0"
        if st["kind"] == "route":
            used = {_lane_label(ln) for ln in st["lanes"]}
            words = op.get("words") or next(
                (w for w in ("research", "writing", "question", "lane") if w not in used), "")
            st["lanes"].insert(len(st["lanes"]) - 1, {**_lane_key(words), "then": new})
            return f"{at}.{len(st['lanes']) - 2}"
        raise FlowError("only each, parts, turns and route have branches")
    if k == "lane":
        what, node, b, _ = _walk(tree, at)
        if what != "branch" or node["kind"] != "route":
            raise FlowError("choose a lane of a route to change its words")
        ln = node["lanes"][b]
        if ln.get("lane") == "else":
            raise FlowError("the else lane takes what the others do not — its "
                            "words cannot change")
        node["lanes"][b] = {**_lane_key(op.get("words", "")), "then": ln["then"]}
        return at
    if k == "move":
        seq, i, prefix = _stage_at(tree, at)
        j = i + (1 if int(op.get("by") or 1) > 0 else -1)
        stages = seq["stages"]
        if not 0 <= j < len(stages) or "handoff" in (stages[i]["kind"], stages[j]["kind"]):
            raise FlowError("it cannot go further that way")
        stages[i], stages[j] = stages[j], stages[i]
        return f"{prefix}.{j}"
    if k == "remove":
        what, node, i, prefix = _walk(tree, at)
        if what == "line":
            raise FlowError("choose what to take out")
        if what == "branch":
            if node["kind"] == "route":
                if node["lanes"][i].get("lane") == "else":
                    raise FlowError("a route keeps its else lane: it takes what "
                                    "the other lanes do not")
                node["lanes"][i]["then"]["stages"] = []
            else:
                node["branches"][i]["stages"] = []
        else:
            node["stages"].pop(i)
        if _tidy(tree) is None:
            raise FlowError("a flow needs at least one step")
        return ""
    if k == "handoff":
        stages = tree["stages"]
        if stages and stages[-1]["kind"] == "handoff":
            stages.pop()
        target = str(op.get("flow") or "").strip().lower()
        if target:
            flows.check_name(target)
            stages.append({"kind": "handoff", "flow": target})
            return f"0.{len(stages) - 1}"
        return ""
    raise FlowError(f"no such change: {k!r}")


def edit(line: str, op: dict, members: dict | None = None) -> dict:
    """One change to `line`. Returns {"line", "layout", "select", "error"}: the
    new line when it reads, else the old one with the reason."""
    try:
        if op.get("op") == "line":
            tree = flows.parse(str(op.get("text") or ""))
            select = ""
        else:
            tree = flows.parse(line)
            select = _apply(tree, op)
            tree = flows.parse(flows.render(tree))
        return {"line": flows.render(tree), "layout": layout(tree, members),
                "select": select, "error": ""}
    except FlowError as e:
        try:
            tree = flows.parse(line)
            lay = layout(tree, members)
            line = flows.render(tree)
        except FlowError:
            lay = None
        return {"line": line, "layout": lay, "select": str(op.get("at") or ""),
                "error": str(e)}
