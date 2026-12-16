"""Skills — the Agent Skills format, read, offered, loaded and managed.

  1. SKILL.md front matter: plain, quoted and block values, a mapping skipped,
     CRLF, none at all.
  2. A skill folder: a name that is not its folder's, no description, a bad
     name; the two folders, the first winning a name both have; off.
  3. What the model is offered: nothing with no skills; use_skill with each
     name as an enum and each description in its own; a crew member's list.
  4. Loading one: the instructions, its folder, its files; an unknown or
     switched-off name is an error naming what there is.
  5. The turn: AGENT and PLAN get use_skill, ASK nothing; it never asks first;
     execute_tool runs it.
  6. bash's sandbox may read and run the skill folders and nothing else of
     $HOME — and, with syn-confine on this machine, a skill's script runs.
  7. new, add, on, off, rm — and rm refuses ~/.agents/skills.
  8. The CLI as a separate process, and the window's /skill.

Scratch everything: HOME and XDG_CONFIG_HOME point into a temporary folder.

Usage: skills_test.py            (from the vibe source tree)
"""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
# ⚠ NOT UNDER /tmp when there is anywhere else: bash's sandbox grants /tmp,
# so a scratch $HOME there is one the sandbox may read and write, and the
# checks that it cannot would be testing nothing.
SCRATCH = pathlib.Path(tempfile.mkdtemp(
    prefix="vibe-skills-test-",
    dir="/var/tmp" if os.access("/var/tmp", os.W_OK) else None))

for k in list(os.environ):
    if k.endswith("_API_KEY") or (k.startswith("VIBE_") and k != "VIBE_BACKEND"):
        del os.environ[k]
os.environ["HOME"] = str(SCRATCH / "home")
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["XDG_DATA_HOME"] = str(SCRATCH / "data")
os.environ["XDG_RUNTIME_DIR"] = str(SCRATCH / "run")
os.environ["VIBE_DB"] = str(SCRATCH / "companion.db")
os.environ["VIBE_SPEND_DB"] = str(SCRATCH / "spend.db")
os.environ["VIBE_JOBS_DB"] = str(SCRATCH / "jobs.db")
(SCRATCH / "home").mkdir()
(SCRATCH / "run").mkdir(mode=0o700)

sys.path.insert(0, str(ROOT))

os.environ["VIBE_DESKTOP_LOG"] = os.devnull   # ⛔ nothing reaches the live screen (desktop._dry)
from vibe import crew, modes, skills, skill_cli, tools   # noqa: E402
from vibe.llm import VibeModel                           # noqa: E402

npass = nfail = 0


def check(name, cond, detail=""):
    global npass, nfail
    print(("  ok    " if cond else "  FAIL  ") + name
          + (f"  [{str(detail)[:300]}]" if not cond and detail != "" else ""))
    if cond:
        npass += 1
    else:
        nfail += 1


def make(base: pathlib.Path, folder: str, text: str, files=()) -> pathlib.Path:
    d = base / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    for rel, body in files:
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    return d


def out_of(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a)
    return rc, buf.getvalue()


OWN = skills.own_dir()
SHARED = skills.shared_dir()

# ─────────────────────────────────────────────────────────────────────────────
print("1. SKILL.md front matter")
fm = skills.front_matter
m, body = fm("---\nname: pdf-tools\ndescription: Fill PDF forms.\n---\n# PDF\nsteps\n")
check("plain key: value lines", m == {"name": "pdf-tools", "description": "Fill PDF forms."}, m)
check("…and the body after it", body == "# PDF\nsteps\n", repr(body))
m, _ = fm('---\nname: "q-skill"\ndescription: \'It\'\'s: quoted, with a colon\'\n---\n')
check("quoted values, a doubled single quote, a colon inside",
      m == {"name": "q-skill", "description": "It's: quoted, with a colon"}, m)
m, _ = fm("---\nname: b\ndescription: >\n  Folded onto\n  one line.\nnotes: |\n  kept\n  apart\n---\n")
check("a > block folds, a | block keeps its lines",
      m.get("description") == "Folded onto one line." and m.get("notes") == "kept\napart", m)
m, _ = fm("---\nname: meta\nmetadata:\n  author: someone\n  version: \"1.0\"\n"
          "allowed-tools:\n  - Bash\ndescription: after the mapping\n---\n")
check("a mapping and a list are skipped, and what follows still reads",
      m == {"name": "meta", "description": "after the mapping"}, m)
m, body = fm("---\r\nname: crlf\r\ndescription: Windows line ends\r\n---\r\nbody\r\n")
check("CRLF", m.get("description") == "Windows line ends" and body.strip() == "body", (m, body))
m, body = fm("# just markdown\n")
check("no front matter: nothing, and the whole text is the body", m == {} and body == "# just markdown\n")
m, _ = fm("---\nname: unterminated\n")
check("an unterminated block is no front matter", m == {})

# ─────────────────────────────────────────────────────────────────────────────
print("2. skill folders")
check("no skills to begin with", skills.all_skills() == [] and skills.catalog() == [])
make(OWN, "release-notes",
     "---\nname: release-notes\ndescription: Write release notes from git log. "
     "Use when asked for a changelog or release notes.\n---\n"
     "# Release notes\n1. Run scripts/log.sh.\n2. Group by component.\n",
     files=[("scripts/log.sh", "#!/bin/sh\necho skill-script-ran\n"),
            ("references/style.md", "Short lines.\n"),
            (".hidden", "x")])
os.chmod(OWN / "release-notes" / "scripts" / "log.sh", 0o755)
make(SHARED, "triage", "---\nname: triage\ndescription: Sort bug reports by severity.\n---\nRead each report.\n")
make(SHARED, "release-notes", "---\nname: release-notes\ndescription: The other copy.\n---\nignored\n")
make(SHARED, "Wrong_Folder", "---\nname: renamed\ndescription: Name and folder differ.\n---\nx\n")
make(SHARED, "no-desc", "---\nname: no-desc\n---\nbody only\n")
make(SHARED, "bad-name", "---\nname: Bad--Name\ndescription: A name the format refuses.\n---\nx\n")
(SHARED / "not-a-skill").mkdir()

rows = {(s["name"], s["source"]): s for s in skills.all_skills()}
check("every SKILL.md folder is found, and a folder without one is not",
      sorted(rows) == sorted([("release-notes", "vibe"), ("release-notes", "agents"),
                              ("triage", "agents"), ("renamed", "agents"),
                              ("no-desc", "agents"), ("Bad--Name", "agents")]), sorted(rows))
check("vibe's own folder wins a name both have",
      "shadowed" not in rows[("release-notes", "vibe")]
      and rows[("release-notes", "agents")].get("shadowed") == str(OWN / "release-notes"))
r = rows[("renamed", "agents")]
check("a name that is not its folder's is a warning, not a refusal",
      r["ok"] and any("folder" in p for p in r["problems"]), r["problems"])
r = rows[("no-desc", "agents")]
check("no description: not offered, and it says why",
      not r["ok"] and any("description" in p for p in r["problems"]), r["problems"])
check("a name the format refuses is not offered", not rows[("Bad--Name", "agents")]["ok"])
check("the catalog: readable, described, not shadowed",
      [s["name"] for s in skills.catalog()] == ["release-notes", "renamed", "triage"],
      [s["name"] for s in skills.catalog()])
check("find() gives the winner", skills.find("release-notes")["source"] == "vibe")

# ─────────────────────────────────────────────────────────────────────────────
print("3. what the model is offered")
sch = skills.schema()
fn = sch["function"]
check("one tool, use_skill", fn["name"] == "use_skill")
check("its names are an enum of the catalog",
      fn["parameters"]["properties"]["name"]["enum"] == ["release-notes", "renamed", "triage"])
check("each description is in the tool's own",
      "Write release notes from git log" in fn["description"]
      and "Sort bug reports" in fn["description"]
      and "The other copy" not in fn["description"], fn["description"])
make(SHARED, "long-one", "---\nname: long-one\ndescription: " + "word " * 120 + "\n---\nx\n")
check("a long description is cut in the catalog",
      "…" in skills.schema()["function"]["description"]
      and len(skills.schema()["function"]["description"]) < 2000)
from vibe import synapd_client  # noqa: E402
proto = synapd_client.tool_protocol_text([skills.schema()])
check("the local model's prompt lists each skill under use_skill",
      "- use_skill(name*: string)" in proto and "    - triage: Sort bug reports by severity." in proto
      and "    - release-notes: Write release notes" in proto, proto[-600:])
check("narrowed to a list", skills.schema(["triage"])["function"]["parameters"]
      ["properties"]["name"]["enum"] == ["triage"])
check("narrowed to nothing it has: no tool", skills.schema(["nosuch"]) is None)

# ─────────────────────────────────────────────────────────────────────────────
print("4. loading one")
got = skills.activate("release-notes")
check("the instructions, wrapped", got.startswith('<skill_content name="release-notes">')
      and "Group by component." in got and got.rstrip().endswith("</skill_content>"), got[:200])
check("…its folder, absolute", f"Skill directory: {OWN / 'release-notes'}" in got)
check("…and its files, hidden ones left out",
      "scripts/log.sh" in got and "references/style.md" in got and ".hidden" not in got, got)
check("the front matter is not repeated", "description:" not in got)
bad = skills.activate("nosuch")
check("an unknown name is an error naming what there is",
      bad.startswith("Error") and "release-notes" in bad and "triage" in bad, bad)
big = make(OWN, "huge", "---\nname: huge\ndescription: big\n---\n" + "x" * (skills.BODY_MAX + 500))
check("a huge SKILL.md is cut, and says so", "more characters in SKILL.md" in skills.activate("huge"))
import shutil  # noqa: E402
shutil.rmtree(big)

# ─────────────────────────────────────────────────────────────────────────────
print("5. the turn")
model = VibeModel.__new__(VibeModel)
model.member = None
model.confirm_tool = None
for mode, want in ((modes.AGENT, True), (modes.PLAN, True), (modes.ASK, False)):
    model.active_mode = mode
    names = [t["function"]["name"] for t in (model._tools_for_turn() or [])]
    check(f"{mode}: use_skill {'offered' if want else 'not offered'}",
          ("use_skill" in names) == want, names)
model.active_mode = modes.PLAN
names = [t["function"]["name"] for t in model._tools_for_turn()]
check("PLAN still has no writing tool", "write_file" not in names and "bash" not in names)
asked = []
model.confirm_tool = lambda n, a: asked.append(n) or True
check("use_skill never asks first", model._gate("use_skill", {"name": "triage"}) and asked == [])
check("bash still does", model._gate("bash", {"command": "true"}) and asked == ["bash"])
check("execute_tool runs it", "Read each report." in tools.execute_tool("use_skill", {"name": "triage"}))
check("…and with no name, an error", tools.execute_tool("use_skill", {}).startswith("Error"))
plain = dict(crew.PRESETS["researcher"], name="r")
ext = [skills.schema()]
check("a crew member with a short list does not get it",
      "use_skill" not in [t["function"]["name"] for t in crew.tools_for(plain, modes.PLAN, tools.TOOL_SCHEMAS, ext)])
with_it = dict(plain, tools=plain["tools"] + ["use_skill"])
check("…one whose list names it does",
      "use_skill" in [t["function"]["name"] for t in crew.tools_for(with_it, modes.PLAN, tools.TOOL_SCHEMAS, ext)])
check("…and one with no list gets it",
      "use_skill" in [t["function"]["name"] for t in crew.tools_for({"name": "x"}, modes.AGENT, tools.TOOL_SCHEMAS, ext)])
saved = crew.save({"name": "writer", "role": "writes notes", "tools": "read_file,use_skill"})
check("crew add --tools takes use_skill", saved["tools"] == ["read_file", "use_skill"], saved)
crew.remove("writer")

# ─────────────────────────────────────────────────────────────────────────────
print("6. the sandbox")
work = SCRATCH / "work"
work.mkdir()
os.chdir(work)
argv = tools._confine_argv("true", False)
rx = [argv[i + 1] for i, a in enumerate(argv) if a == "--rx"]
check("bash's sandbox may read and run both skill folders",
      sorted(rx) == sorted([str(OWN), str(SHARED)]), argv)
check("…and is given nothing else of $HOME",
      not any(a.startswith(os.environ["HOME"]) and a not in rx for a in argv), argv)
if os.access(tools._SYN_CONFINE, os.X_OK) and not str(SCRATCH).startswith("/tmp/"):
    out = tools.bash(f"{OWN}/release-notes/scripts/log.sh")
    check("a skill's script runs in the sandbox", "skill-script-ran" in out, out)
    out = tools.bash(f"echo x > {OWN}/release-notes/scripts/new.sh")
    check("…and cannot write the skill folder", not (OWN / "release-notes/scripts/new.sh").exists(), out)
    (SCRATCH / "home" / "secret.txt").write_text("canary")
    out = tools.bash(f"cat {SCRATCH / 'home' / 'secret.txt'}")
    check("…nor read the rest of $HOME", "canary" not in out, out)
else:
    print("  skip  syn-confine is not installed, or the scratch folder is in /tmp: "
          "the script itself is not run")

# ─────────────────────────────────────────────────────────────────────────────
print("7. new, add, on, off, rm")
p = skills.new("weekly-report", "Summarise the week. Use on Fridays.")
s = skills.read(p)
check("new: a SKILL.md that reads, with the description given",
      s["ok"] and s["name"] == "weekly-report" and s["description"] == "Summarise the week. Use on Fridays.", s)
try:
    skills.new("weekly-report")
    check("new refuses a name that is taken", False)
except skills.SkillError:
    check("new refuses a name that is taken", True)
for bad in ("Has Caps", "-lead", "a--b", "x" * 65):
    try:
        skills.new(bad)
        check(f"new refuses {bad[:12]!r}", False)
    except skills.SkillError:
        check(f"new refuses {bad[:12]!r}", True)
src = make(SCRATCH / "elsewhere", "code-style",
           "---\nname: code-style\ndescription: House style for Python.\n---\nUse black.\n",
           files=[("node_modules/junk.js", "x"), ("refs/a.md", "a")])
got = skills.add(str(src / "SKILL.md"))
check("add: copied into vibe's own folder, by its SKILL.md too",
      got["name"] == "code-style" and (OWN / "code-style" / "refs" / "a.md").exists())
check("…without node_modules", not (OWN / "code-style" / "node_modules").exists())
try:
    skills.add(str(src))
    check("add refuses a name that is taken", False)
except skills.SkillError as e:
    check("add refuses a name that is taken", "rm code-style" in str(e), e)
try:
    skills.add(str(SHARED / "no-desc"))
    check("add refuses a skill with no description", False)
except skills.SkillError as e:
    check("add refuses a skill with no description", "description" in str(e), e)
skills.set_enabled("triage", False)
check("off: kept, listed, not offered",
      "triage" not in [s["name"] for s in skills.catalog()]
      and json.loads(skills.state_path().read_text())["off"] == ["triage"])
check("…and use_skill will not load it", skills.activate("triage").startswith("Error"))
skills.set_enabled("triage", True)
check("on again", "triage" in [s["name"] for s in skills.catalog()])
try:
    skills.remove("triage")
    check("rm refuses a skill in ~/.agents/skills", False)
except skills.SkillError as e:
    check("rm refuses a skill in ~/.agents/skills", "skill off" in str(e) and (SHARED / "triage").exists(), e)
skills.set_enabled("code-style", False)
skills.remove("code-style")
check("rm deletes one of vibe's own, and forgets it was off",
      not (OWN / "code-style").exists() and "code-style" not in skills._off())

# ─────────────────────────────────────────────────────────────────────────────
print("8. the CLI")
env = dict(os.environ, PYTHONPATH=str(ROOT))


def cli(*args):
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "skill", *args],
                       capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, r.stdout + r.stderr


rc, out = cli()
check("vibe skill lists them, with on, hidden and broken",
      rc == 0 and "release-notes" in out and "hidden" in out and "broken" in out
      and "weekly-report" in out, out)
rc, out = cli("show", "release-notes")
check("vibe skill show: its file, its files, its instructions",
      rc == 0 and "SKILL.md" in out and "scripts/log.sh" in out and "Group by component." in out, out)
rc, out = cli("show", "no-desc")
check("…and for a broken one, what to fix", rc == 0 and "⚠" in out and "description" in out, out)
rc, out = cli("new", "from-cli", "Does a thing. Use when asked.")
check("vibe skill new", rc == 0 and (OWN / "from-cli" / "SKILL.md").exists(), out)
rc, out = cli("off", "from-cli")
check("vibe skill off", rc == 0 and "from-cli" in skills._off(), out)
rc, out = cli("rm", "from-cli")
check("vibe skill rm", rc == 0 and not (OWN / "from-cli").exists(), out)
rc, out = cli("rm", "nosuch")
check("an unknown name: exit 1, and says how to list them", rc == 1 and "vibe skill" in out, out)
rc, out = cli("bogus", "x")
check("an unknown verb prints the usage", rc == 2 and "usage: vibe skill" in out, out)

rc, out = out_of(skill_cli.verb_skill, ["show", "triage"])
check("the window's /skill is the same function", rc == 0 and "Sort bug reports" in out)
from vibe import serve  # noqa: E402
check("…and is in the window's slash table",
      serve.Server._SLASH.get("skill") is skill_cli.verb_skill
      and "skill" in serve.Server._SHELL_SPLIT)

print(f"\n{npass} passed, {nfail} failed")
shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if nfail else 0)
