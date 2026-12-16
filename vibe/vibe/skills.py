"""skills.py — skills: folders of instructions the model loads when a task
needs them, in the open Agent Skills format (agentskills.io).

A skill is a folder holding SKILL.md — YAML front matter with a `name` and a
`description` (what it does and when to use it), then Markdown instructions —
and anything else it needs: scripts/, references/, assets/. The same folder
works in Claude Code, Codex and the other agents that read the format.

  ~/.config/synui/ai/skills/<name>/   vibe's own: `vibe skill new|add` put
                                      them here, `vibe skill rm` removes them
  ~/.agents/skills/<name>/            the cross-agent place the format names;
                                      read, never written or deleted
  ~/.config/synui/ai/skills.json      which skills are switched off

PROGRESSIVE, AS THE FORMAT MEANS IT. The model is given each skill's name and
description — in the description of one tool, `use_skill`, so a turn with no
tools carries none of it — and loads a skill's instructions by calling that
tool with its name. What the instructions then point at (a script, a
reference) it reads or runs with its ordinary tools, by absolute path.

⛔ READ-ONLY, AND NEVER GATED. use_skill reads a file the person put there
themselves. Running a skill's script is `bash`, which asks first and runs
confined — tools._confine_argv grants the skill folders read-and-execute, and
nothing else of $HOME.

⛔ NOT FROM THE PROJECT. The format also describes <project>/.agents/skills,
but a repository can be anybody's, and its skills would be instructions to the
model that nobody here chose. Only the two folders above are read.

⚠ NO YAML LIBRARY. vibe does not depend on one, and the front matter is two
strings: `key: value` lines, quoted or not, and a `|` or `>` block. A mapping
(metadata:) is skipped. Lenient as the format's guide asks — a name that does
not match its folder is a warning; a missing description leaves the skill out.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
NAME_MAX = 64
DESC_MAX = 1024
CATALOG_DESC = 300          # characters of each description in the catalog
BODY_MAX = 40000            # characters of instructions use_skill hands over
RESOURCES_MAX = 60
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


class SkillError(Exception):
    """Something the person has to fix, said in words they can act on."""


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def own_dir() -> Path:
    return _config_home() / "synui" / "ai" / "skills"


def shared_dir() -> Path:
    return Path.home() / ".agents" / "skills"


def dirs() -> list[tuple[Path, str]]:
    """Where skills are read from, first one winning a name both have."""
    return [(own_dir(), "vibe"), (shared_dir(), "agents")]


def sandbox_dirs() -> list[str]:
    """The skill folders that exist — what bash's sandbox may read and run."""
    return [str(d) for d, _ in dirs() if d.is_dir()]


def state_path() -> Path:
    return _config_home() / "synui" / "ai" / "skills.json"


def _off() -> set:
    try:
        d = json.loads(state_path().read_text(encoding="utf-8"))
        return {str(n) for n in d.get("off", [])} if isinstance(d, dict) else set()
    except (OSError, ValueError):
        return set()


def _save_off(off: set) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps({"off": sorted(off)}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


# ── SKILL.md ────────────────────────────────────────────────────────────────

def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        inner = v[1:-1]
        return inner.replace("''", "'") if v[0] == "'" else \
            inner.replace('\\"', '"').replace("\\\\", "\\")
    return v


def front_matter(text: str) -> tuple[dict, str]:
    """({key: value}, body). Top-level scalars only; {} when there is none."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() in ("---", "..."))
    except StopIteration:
        return {}, text
    meta: dict[str, str] = {}
    i = 1
    while i < end:
        line = lines[i]
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        i += 1
        if not m or line[:1] in (" ", "\t"):
            continue
        key, val = m.group(1), m.group(2).rstrip()
        if val[:1] in ("|", ">"):
            block = []
            while i < end and (not lines[i].strip() or lines[i][:1] in (" ", "\t")):
                block.append(lines[i].strip())
                i += 1
            while block and not block[-1]:
                block.pop()
            meta[key] = ("\n" if val[0] == "|" else " ").join(block).strip()
        elif val == "":
            # A mapping or a list follows (metadata:, allowed-tools as a list):
            # not a string, so not read.
            while i < end and (not lines[i].strip() or lines[i][:1] in (" ", "\t", "-")):
                i += 1
        else:
            meta[key] = _unquote(val)
    return meta, "\n".join(lines[end + 1:]).lstrip("\n")


def read(folder: Path, source: str = "vibe") -> dict:
    """One skill folder: {name, description, path, source, body, problems,
    ok}. `ok` is False when it cannot be offered (no description)."""
    md = folder / "SKILL.md"
    try:
        text = md.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return {"name": folder.name, "description": "", "path": str(folder),
                "source": source, "body": "", "problems": [f"SKILL.md does not read: {e}"],
                "ok": False}
    meta, body = front_matter(text)
    problems = []
    name = str(meta.get("name") or "").strip() or folder.name
    if not meta.get("name"):
        problems.append("no name in its front matter — the folder's name is used")
    elif name != folder.name:
        problems.append(f"its name ({name}) is not its folder's ({folder.name})")
    if not NAME_RE.match(name) or len(name) > NAME_MAX:
        problems.append("a name is lowercase letters, digits and single hyphens, "
                        f"at most {NAME_MAX} characters")
    desc = " ".join(str(meta.get("description") or "").split())
    if not desc:
        problems.append("no description — it is not offered until it has one")
    elif len(desc) > DESC_MAX:
        problems.append(f"its description is over {DESC_MAX} characters")
    return {"name": name, "description": desc[:DESC_MAX], "path": str(folder),
            "source": source, "body": body, "problems": problems,
            "ok": bool(desc) and bool(NAME_RE.match(name))}


def all_skills() -> list[dict]:
    """Every skill found, sorted, each with `enabled` and, where another
    folder has the same name, `shadowed` on the one that loses."""
    off = _off()
    seen: dict[str, dict] = {}
    out = []
    for d, source in dirs():
        if not d.is_dir():
            continue
        try:
            subs = sorted(p for p in d.iterdir()
                          if p.is_dir() and p.name not in SKIP_DIRS and (p / "SKILL.md").is_file())
        except OSError:
            continue
        for sub in subs:
            s = read(sub, source)
            s["enabled"] = s["name"] not in off
            if s["name"] in seen:
                s["shadowed"] = seen[s["name"]]["path"]
            else:
                seen[s["name"]] = s
            out.append(s)
    return sorted(out, key=lambda s: (s["name"], s.get("shadowed", "")))


def catalog() -> list[dict]:
    """The skills the model is offered: readable, described, on, not shadowed."""
    return [s for s in all_skills() if s["ok"] and s["enabled"] and "shadowed" not in s]


def find(name: str) -> dict | None:
    return next((s for s in all_skills() if s["name"] == name and "shadowed" not in s), None)


# ── what the model sees ─────────────────────────────────────────────────────

def schema(names: list[str] | None = None) -> dict | None:
    """The use_skill tool, its description carrying the catalog — or None
    when there is nothing to offer. `names` narrows it (a crew member's)."""
    cat = catalog()
    if names is not None:
        cat = [s for s in cat if s["name"] in names]
    if not cat:
        return None
    lines = []
    for s in cat:
        d = s["description"]
        if len(d) > CATALOG_DESC:
            d = d[:CATALOG_DESC - 1] + "…"
        lines.append(f"- {s['name']}: {d}")
    return {"type": "function", "function": {
        "name": "use_skill",
        "description": (
            "Load a skill: instructions written for a kind of task. When the "
            "task matches one below, call this with its name BEFORE starting, "
            "then follow what it says. Skills:\n" + "\n".join(lines)),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": [s["name"] for s in cat],
                                    "description": "the skill's name"}},
            "required": ["name"]}}}


def _resources(folder: Path) -> list[str]:
    out = []
    for root, subdirs, files in os.walk(folder):
        subdirs[:] = sorted(d for d in subdirs if d not in SKIP_DIRS and not d.startswith("."))
        for f in sorted(files):
            rel = os.path.relpath(os.path.join(root, f), folder)
            if rel != "SKILL.md" and not f.startswith("."):
                out.append(rel)
            if len(out) >= RESOURCES_MAX:
                return out + ["…"]
    return out


def activate(name: str) -> str:
    """use_skill: the instructions, where the skill lives, and its files."""
    s = find(str(name or "").strip())
    if s is None or not s["enabled"]:
        avail = ", ".join(c["name"] for c in catalog()) or "none"
        return f"Error: no skill called {name!r}. Skills: {avail}."
    body = s["body"].strip()
    if len(body) > BODY_MAX:
        body = body[:BODY_MAX] + f"\n… ({len(body) - BODY_MAX:,} more characters in SKILL.md)"
    res = _resources(Path(s["path"]))
    return (f'<skill_content name="{s["name"]}">\n{body}\n\n'
            f"Skill directory: {s['path']}\n"
            "Relative paths in this skill are relative to the skill directory; "
            "use absolute paths in tool calls.\n"
            + ("<skill_resources>\n" + "\n".join(res) + "\n</skill_resources>\n" if res else "")
            + "</skill_content>")


# ── what the CLI changes ────────────────────────────────────────────────────

TEMPLATE = """---
name: {name}
description: {description}
---

# {title}

What to do, step by step, when a task calls for this skill.
"""


def check_name(name: str) -> None:
    if not NAME_RE.match(name or "") or len(name) > NAME_MAX:
        raise SkillError(f"a skill's name is lowercase letters, digits and single "
                         f"hyphens, at most {NAME_MAX} characters: {name!r}")


def new(name: str, description: str = "") -> Path:
    check_name(name)
    if find(name) is not None:
        raise SkillError(f"there is a skill called {name} already")
    folder = own_dir() / name
    folder.mkdir(parents=True)
    desc = " ".join(description.split()) or "What this skill does, and when to use it."
    (folder / "SKILL.md").write_text(TEMPLATE.format(
        name=name, description=desc.replace("\n", " "),
        title=name.replace("-", " ").capitalize()), encoding="utf-8")
    return folder


def add(src: str) -> dict:
    """Copy a skill folder (or the folder of a SKILL.md) into vibe's own."""
    p = Path(src).expanduser()
    if p.is_file() and p.name == "SKILL.md":
        p = p.parent
    if not (p / "SKILL.md").is_file():
        raise SkillError(f"no SKILL.md in {p}")
    s = read(p)
    if not s["ok"]:
        raise SkillError(f"{p}: " + "; ".join(s["problems"]))
    dest = own_dir() / s["name"]
    if dest.exists():
        raise SkillError(f"there is a skill called {s['name']} already — "
                         f"`vibe skill rm {s['name']}` first")
    own_dir().mkdir(parents=True, exist_ok=True)
    shutil.copytree(p, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(*SKIP_DIRS))
    out = read(dest)
    out["problems"] = [x for x in out["problems"] if "folder's" not in x]
    return out


def remove(name: str) -> Path:
    s = find(name)
    if s is None:
        raise SkillError(f"no skill called {name} — `vibe skill` lists them")
    if s["source"] != "vibe":
        raise SkillError(f"{name} is in {shared_dir()}, which other agents read too — "
                         f"delete it there, or `vibe skill off {name}`")
    shutil.rmtree(s["path"])
    off = _off()
    if name in off:
        off.discard(name)
        _save_off(off)
    return Path(s["path"])


def set_enabled(name: str, on: bool) -> None:
    if find(name) is None:
        raise SkillError(f"no skill called {name} — `vibe skill` lists them")
    off = _off()
    (off.discard if on else off.add)(name)
    _save_off(off)
