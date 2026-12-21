"""
Vibe Code — local AI coding assistant
REPL entry point with slash commands
"""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich import box

import vibe.config as cfg
from vibe import intents as _intents
from vibe import companion_cli
from vibe import providers, slashform, spend
from vibe.llm import VibeModel
from vibe.tools import execute_tool
from vibe.ui import (
    get_input,
    print_welcome,
    print_help,
    stream_response,
    print_error,
    print_info,
    print_tool_result,
    console,
)
from vibe.system import (
    sys_info,
    gpu_info,
    net_info,
    ps_list,
    kill_process,
    service_control,
    services_list,
    open_file_manager,
)


def _model_label() -> str:
    if cfg.BACKEND == "ollama":
        return f"ollama · {cfg.OLLAMA_MODEL}"
    if cfg.BACKEND == "synapd":
        target = cfg.SYNAPD_HOST or cfg.SYNAPD_SOCKET
        return f"synapd · {target}"
    from vibe import providers
    if providers.is_remote(cfg.BACKEND):
        return f"{cfg.BACKEND} · {providers.model(cfg.BACKEND) or 'default model'}"
    return f"llama-cpp · {cfg.MODEL_PATH.name}"


def _save_memory(model: VibeModel):
    """Ask the model to summarise the session into .vibe/memory.md."""
    vibe_dir = Path.cwd() / ".vibe"
    vibe_dir.mkdir(exist_ok=True)
    mem_path = vibe_dir / "memory.md"

    existing = ""
    if mem_path.exists():
        try:
            existing = mem_path.read_text(encoding="utf-8").strip()
        except Exception:
            pass

    summary_prompt = (
        "Summarise this session concisely for future context. "
        "Include: key decisions, file layout, current status, any bugs/blockers. "
        "Output ONLY the markdown summary — no preamble, no fences.\n"
    )
    if existing:
        summary_prompt += f"\nPrevious memory:\n{existing}\n\nMerge with new info."

    # Use tool-free summarization to prevent accidental file modifications
    print_info("Summarizing session...")
    tokens = []
    try:
        for tok in model.summarize(summary_prompt):
            tokens.append(tok)
    except Exception as e:
        print_error(f"Summarization failed: {e}")
        return

    summary = "".join(tokens).strip()
    # Strip thinking blocks if present
    import re
    summary = re.sub(r"<think>[\s\S]*?</think>", "", summary).strip()
    if summary:
        mem_path.write_text(summary + "\n", encoding="utf-8")
        print_info(f"Session saved to {mem_path}")
    else:
        print_error("Empty summary — nothing saved.")


def _show_memory():
    mem_path = Path.cwd() / ".vibe" / "memory.md"
    if mem_path.exists():
        content = mem_path.read_text(encoding="utf-8").strip()
        if content:
            console.print(Panel(content, title=".vibe/memory.md", border_style="dim", box=box.ROUNDED))
        else:
            print_info("Memory file is empty.")
    else:
        print_info("No memory file yet. Use /save to create one.")


def _show_tokens(model: VibeModel):
    used = model.token_count()
    limit = model.context_limit
    pct = min(used / limit, 1.0) if limit else 0
    bar_len = 30
    filled = int(bar_len * pct)
    bar = "█" * filled + "░" * (bar_len - filled)
    console.print(f"  [bold]Context:[/] [{bar}] {used:,} / {limit:,} tokens ({pct:.0%})")
    if pct > 0.8:
        console.print("  [yellow]Warning: context is getting full. Consider /reset or /save then /reset.[/]")


def _handle_offload(args: str, model: VibeModel):
    """Set GPU layer count and reload the model."""
    args = args.strip()
    if not args:
        # Show current state
        if cfg.BACKEND == "ollama":
            n = cfg.OLLAMA_NUM_GPU
        else:
            n = cfg.N_GPU_LAYERS
        label = "all" if n == -1 else ("CPU only" if n == 0 else f"{n} layers")
        print_info(f"GPU offload: {label}")
        print_info("Usage: /offload <n>  (-1 = all GPU, 0 = CPU only, N = N layers on GPU)")
        return

    try:
        n = int(args)
    except ValueError:
        print_error("Expected a number: -1 (all GPU), 0 (CPU only), or N (layers on GPU)")
        return

    if cfg.BACKEND == "ollama":
        cfg.OLLAMA_NUM_GPU = n
        label = "all" if n == -1 else ("CPU only" if n == 0 else f"{n} layers")
        print_info(f"Ollama GPU layers set to: {label}")
        print_info("Takes effect on next request (Ollama reloads the model automatically).")
    else:
        cfg.N_GPU_LAYERS = n
        label = "all" if n == -1 else ("CPU only" if n == 0 else f"{n} layers")
        print_info(f"Reloading model with GPU layers: {label} ...")
        try:
            model.reload()
            print_info("Model reloaded.")
        except Exception as e:
            print_error(f"Reload failed: {e}")



    parts = args.strip().split(None, 1)
    if len(parts) < 2:
        print_error("Usage: /set <param> <value>  (temp, tokens, top_p, top_k, repeat_penalty)")
        return
    param, val = parts[0].lower(), parts[1]
    try:
        if param == "temp":
            cfg.TEMPERATURE = max(0.0, min(2.0, float(val)))
            print_info(f"temperature = {cfg.TEMPERATURE}")
        elif param == "tokens":
            cfg.MAX_TOKENS = max(1, int(val))
            print_info(f"max_tokens = {cfg.MAX_TOKENS}")
        elif param == "top_p":
            cfg.TOP_P = max(0.0, min(1.0, float(val)))
            print_info(f"top_p = {cfg.TOP_P}")
        elif param == "top_k":
            cfg.TOP_K = max(1, int(val))
            print_info(f"top_k = {cfg.TOP_K}")
        elif param == "repeat_penalty":
            cfg.REPEAT_PENALTY = max(0.0, float(val))
            print_info(f"repeat_penalty = {cfg.REPEAT_PENALTY}")
        else:
            print_error(f"Unknown param '{param}'. Options: temp, tokens, top_p, top_k, repeat_penalty")
    except ValueError:
        print_error(f"Invalid value: {val}")


# ── Tool confirmation gate ──────────────────────────────────────────────────
# Destructive tools (bash / write_file / edit_file) pause for confirmation
# before running. Read-only tools never do. Disabled with --yolo or /trust, and
# 'a' at the prompt disables it for the rest of the session.
_gate_enabled = True


def _confirm_tool(name: str, args: dict) -> bool:
    """Interactive gate for a destructive tool. Returns True to run it."""
    global _gate_enabled
    if not _gate_enabled:
        return True
    # A crew member's ask carries its name (vibe/crew.py): said, not shown as
    # one more argument.
    who = args.get("crew", "")
    args = {k: v for k, v in args.items() if k != "crew"}
    if name == "bash":
        detail = args.get("command", "")
    elif "path" in args:                       # write_file / edit_file
        detail = args.get("path", "")
    else:
        # ⚠ desktop_action and desktop_setting name neither, and a gate that
        # showed a blank line would be asking the user to approve a verb
        # without saying which one — which is the same as not asking.
        detail = " ".join(f"{k}={v}" for k, v in args.items())
    by = f"[magenta]{who}[/] [yellow]is[/] " if who else ""
    console.print(f"  [yellow]⚠[/] {by}[yellow]about to run[/] [bold]{name}[/] [dim]{detail}[/]")
    try:
        ans = console.input(
            "  [Y]es / [n]o / [a]lways for this session: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("  [dim]skipped[/]")
        return False
    if ans in ("a", "always"):
        _gate_enabled = False
        console.print("  [dim]tool confirmations off for this session[/]")
        return True
    return ans in ("", "y", "yes")


# ── The verbs that are not the REPL ─────────────────────────────────────────
#
# ⚠ CHECKED BEFORE ANYTHING IS BUILT. `vibe serve` must not print a welcome
# banner down the pipe its window is parsing, and `vibe key` must work on a
# desktop whose backend cannot start — which is exactly the desktop somebody is
# on when they are writing their first key.
def _verb_serve(argv) -> int:
    from vibe.serve import main as serve_main
    return serve_main()


def _verb_gui(argv) -> int:
    """The chat window: quickshell, driving `vibe serve`."""
    import shutil
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        print_error("no display — `vibe gui` needs a graphical session "
                    "(plain `vibe` is the terminal assistant)")
        return 1
    if not shutil.which("quickshell"):
        print_error("quickshell is not installed — synpkg install quickshell")
        return 1

    # The window's Wayland app_id. Without it quickshell names every window
    # org.quickshell, which is the generic icon in the dock AND the reason the
    # dock cannot resolve a .desktop for it — see syn-edit's cmd_gui, where the
    # same omission merged two apps into one dock entry.
    os.environ["QS_APP_ID"] = "vibe"

    here = Path(__file__).resolve().parent
    for cand in (Path("/usr/share/vibe/vibe.qml"), here / "data" / "vibe.qml"):
        if cand.is_file():
            os.execvp("quickshell", ["quickshell", "-p", str(cand)])
    print_error("vibe.qml is missing — the package did not install its window")
    return 1


def _verb_provider(argv) -> int:
    from vibe.provider_cli import verb_provider
    return verb_provider(argv)


def _verb_model(argv) -> int:
    from vibe.provider_cli import verb_model
    return verb_model(argv)


def _verb_models(argv) -> int:
    from vibe.provider_cli import verb_models
    return verb_models(argv)


def _verb_spend(argv) -> int:
    from vibe.provider_cli import verb_spend
    return verb_spend(argv)


def _verb_run(argv) -> int:
    # The terminal's own yes/no, the REPL's — used only when a person is there.
    from vibe import routine_cli
    return routine_cli.verb_run(argv, confirm=_confirm_tool)


def _verb_routine(argv) -> int:
    from vibe import routine_cli
    return routine_cli.verb_routine(argv)


def _verb_jobs(argv) -> int:
    from vibe import routine_cli
    return routine_cli.verb_jobs(argv)


def _verb_crew(argv) -> int:
    from vibe import crew_cli
    return crew_cli.verb_crew(argv)


def _offer_rating(model, target: dict, task: str = "") -> list:
    """After a turn that did real work, remember it for /rate and say so in
    one dim line. A turn of talk is not rated (vibe/xp.py). Returns who did
    the work, [] for a turn of talk."""
    from vibe import xp
    try:
        agents = xp.participants(model.job, assistant=bool(getattr(model, "worked", False)))
    except Exception:                               # noqa: BLE001
        agents = []
    if not agents:
        return []
    target.clear()
    target.update(job=model.job, agents=agents, task=task,
                  tools=list(getattr(model, "ran", ()) or ()))
    console.print("[dim]  rate it: /rate up — nailed it · /rate down — missed[/]")
    return agents


def _learned(rc) -> None:
    """A lesson kept (vibe/learn.py), and how to take it back."""
    from vibe import learn
    if rc and rc.get("changed", True):
        console.print(f"[magenta]{learn.say(rc)}[/]  [dim](/learn undo {rc['id']})[/]")


def _briefer():
    """model.on_brief for the REPL: one dim line when a turn's lessons are not
    the ones the last shown turn used (serve._on_brief, the window's twin)."""
    last = {"ids": None}

    def on_brief(shown):
        ids = tuple(x["id"] for x in shown)
        if ids == last["ids"]:
            return
        last["ids"] = ids
        n = len(shown)
        console.print(f"[dim]◈ briefed with your feedback: "
                      f"{shown[0]['text'][:60]}" + (f" (+{n - 1} more, /learn)" if n > 1 else "")
                      + "[/]")
    on_brief.reset = lambda: last.update(ids=None)
    return on_brief


# The REPL's slash commands that run `vibe VERB` with the same words — the
# chain in main() below. slashform reads it to print `/crew add …` here rather
# than the shell's `vibe crew add …`, and to run a `vibe crew add …` typed at
# this prompt as `/crew add …` instead of handing it to the model.
# ⚠ /model is NOT one: here it shows the backend, where `vibe model` sets one.
# tests/crew_test.py checks every name against the chain.
_REPL_VERBS = frozenset({"host", "spend", "usage", "routine", "routines", "jobs", "crew", "rate",
                         "xp", "learn", "station", "flow", "flows", "mcp", "skill", "skills",
                         "channel", "hook", "hooks", "quest", "quests"})


def _repl_keeps(verb: str, words: list[str]) -> bool:
    """A command this prompt will not run keeps its shell form. The REPL has a
    terminal, so unlike the window it reads an MCP client secret itself."""
    return slashform.terminal_only(verb, words, secrets_at_prompt=True)


def _cli(fn, argv):
    """A CLI verb run from a slash command here, its hints in this prompt's form."""
    with slashform.rewriting(_REPL_VERBS, _repl_keeps):
        return fn(argv)


def _rate_here(argv, target: dict, follow=None) -> None:
    """`/rate up|down [--say WORDS]` rates the last turn here that did work;
    with a job id, or with no turn to rate, it is `vibe rate`."""
    from vibe import learn, xp
    words = " ".join(argv[2:]) if len(argv) >= 3 and argv[1] in ("--say", "-m") else ""
    if target and argv and argv[0].lower() in xp.VERDICTS and (len(argv) == 1 or words):
        try:
            out = xp.rate(target["job"], argv[0], agents=target["agents"], words=words,
                          task=target.get("task", ""), tools=target.get("tools"))
            print(xp.say(out))
            _learned(out.get("lesson"))
            if follow is not None:
                follow.rated_it(out["job"], out["verdict"], task=target.get("task", ""),
                                agents=out["agents"], tools=target.get("tools"))
            if out["verdict"] == xp.DOWN and not out["same"] and not words and learn.enabled():
                console.print("[dim]  say what it should have done, and it will remember[/]")
        except xp.XPError as e:
            print(f"vibe rate: {e}")
        return
    _verb_rate(argv)


def _verb_rate(argv) -> int:
    from vibe import xp_cli
    return xp_cli.verb_rate(argv)


def _verb_xp(argv) -> int:
    from vibe import xp_cli
    return xp_cli.verb_xp(argv)


def _verb_learn(argv) -> int:
    from vibe import learn_cli
    return learn_cli.verb_learn(argv)


def _quest_line() -> None:
    """A new conversation opens on the active quest (vibe/quests.py)."""
    try:
        from vibe import quests
        q = quests.active()
    except Exception:                               # noqa: BLE001
        return
    if q is not None:
        console.print(f"[bold]Quest:[/] {q['title']} [dim]({q['goal']}) — "
                      f"/quest play · /quest done · /quest next · {quests.score_line()}[/]",
                      highlight=False)


def _quest_here(model, rest: str) -> None:
    """/quest at the prompt: as `vibe quest`, except that `play` is a turn of
    THIS conversation, then the question whether it is done."""
    from vibe import quests
    try:
        argv = shlex.split(rest)
    except ValueError:
        argv = rest.split()
    if argv[:1] != ["play"]:
        _cli(quests.verb_quest, argv)
        return
    try:
        q = quests.get(int(argv[1].lstrip("#"))) if len(argv) > 1 else quests.active()
    except ValueError:
        q = None
    if q is None or q["completed"]:
        print_error("No open quest like that — /quest lists them.")
        return
    from vibe import halt
    if halt.held() is not None:
        print_info(halt.said_held("/resume"))
        return
    quests.played(q["id"])
    stream_response(model.chat(quests.task_text(q)))
    q = quests.get(q["id"])
    try:
        yes = input(f"{quests.ask_after(q)} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        yes = False
    if yes:
        q, nxt = quests.done(q["id"])
        print_info(f"Quest done. {quests.score_line()}."
                   + (f" Next: #{nxt['id']} {nxt['title']}" if nxt else ""))


def _verb_quest(argv) -> int:
    from vibe import quests
    return quests.verb_quest(argv, confirm=_confirm_tool)


def _verb_estop(argv) -> int:
    from vibe import halt
    return halt.verb_estop(argv)


def _verb_resume(argv) -> int:
    from vibe import halt
    return halt.verb_resume(argv)


def _verb_usage(argv) -> int:
    from vibe import usage
    return usage.verb_usage(argv)


def _verb_station(argv) -> int:
    from vibe import station
    return station.verb_station(argv)


def _verb_flow(argv) -> int:
    # `vibe flow run` is `vibe run --flow`: the terminal's yes/no when a
    # person is there.
    from vibe import flow_cli
    return flow_cli.verb_flow(argv, confirm=_confirm_tool)


def _verb_mcp(argv) -> int:
    from vibe import mcp_cli
    return mcp_cli.verb_mcp(argv)


def _verb_skill(argv) -> int:
    from vibe import skill_cli
    return skill_cli.verb_skill(argv)


def _verb_channel(argv) -> int:
    from vibe import channel_cli
    return channel_cli.verb_channel(argv)


def _verb_hook(argv) -> int:
    from vibe import hook_cli
    return hook_cli.verb_hook(argv)


def _verb_host(argv) -> int:
    """Which synapd answers: this machine's, or another box's over the LAN.

        vibe host                     where it goes now
        vibe host desktop.lan         that host's synapd-bridge.socket
        vibe host desktop.lan 11435   ... on a non-default port
        vibe host local               back to /run/synapd/synapd.sock

    A laptop with no GPU answers from CPU in tens of seconds; the desktop's
    daemon already holds the model, so pointing at it is the difference between
    an assistant somebody uses and one they stop opening. The wire is the same
    binary protocol either way — only the socket changes.

    ⚠ THE HOST MUST SURVIVE THE LAUNCHER'S READER. /usr/bin/vibe matches
    vibe.env with sed instead of sourcing it, so a name with a character that
    class does not cover would be written here, skipped there, and every answer
    would come from the local daemon with nothing saying why. Refused up front
    rather than written and ignored.
    """
    if not argv:
        print_info(f"synapd: {cfg.synapd_target()}")
        return 0

    name = argv[0].strip()
    if name in ("local", "localhost", "-"):
        err = cfg.env_set("VIBE_SYNAPD_HOST", "") or cfg.env_set("VIBE_SYNAPD_PORT", "")
        if err:
            print_error(err)
            return 1
        print_info(f"synapd is local again ({cfg.SYNAPD_SOCKET}) "
                   "— it applies to the next `vibe`")
        return 0

    if not cfg.host_ok(name):
        print_error(f"not a hostname vibe can store: {name}")
        return 1
    port = ""
    if len(argv) > 1:
        port = argv[1].strip()
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            print_error(f"not a port: {port}")
            return 1
    err = cfg.env_set("VIBE_SYNAPD_HOST", name) or cfg.env_set("VIBE_SYNAPD_PORT", port)
    if err:
        print_error(err)
        return 1

    # Say whether it can actually be reached, because the failure this setting
    # invites is a SILENT one: synapd-bridge.nft drops a host that is not on its
    # allowlist rather than refusing it, so a box nobody added there hangs until
    # the timeout instead of saying no.
    port_n = int(port) if port else cfg.SYNAPD_PORT
    print_info(f"synapd is {name}:{port_n} — it applies to the next `vibe`")
    from vibe import synapd_client
    try:
        synapd_client.ping(host=name, port=port_n, timeout=5.0)
        print_info("reached it just now")
    except synapd_client.SynapdError as e:
        print_error(f"{e}\n"
                    f"      a timeout here usually means {name} is not on that "
                    f"box's synapd-bridge allowlist — its guard drops, it does "
                    f"not refuse")
    return 0


def _verb_key(argv) -> int:
    """Store one provider's API key — in the keyring where there is one.

        vibe key                      where each key lives
        vibe key anthropic            prompt, not echoed
        vibe key anthropic -          read it from stdin (for a script)
        vibe key anthropic --forget   remove it from everywhere
    """
    from vibe import secrets, providers
    if not argv:
        for prov in providers.keyed():
            w = secrets.where(prov)
            detail = f"  ({cfg.key_path(prov)})" if w == "file" else ""
            print_info(f"{prov}: {w}{detail}")
        return 0
    prov = providers.resolve(argv[0])
    if prov not in providers.keyed():
        print_error(f"which provider? {', '.join(providers.keyed())}"
                    + ("  (claude_code uses your Claude Code sign-in, "
                       "not a key)" if prov == "claude_code" else ""))
        return 1

    arg = argv[1] if len(argv) > 1 else ""
    if arg == "--forget":
        secrets.clear(prov)
        print_info(f"{prov}: removed")
        return 0

    if arg == "-":
        # The scripting path, and the one that keeps the key out of `ps`.
        key = sys.stdin.readline().strip()
    elif arg:
        # ⚠ SAID OUT LOUD RATHER THAN REFUSED. A key given as an argument is in
        # the shell history and in the process table for as long as this runs,
        # and somebody who has just done it should be told while there is still
        # time to rotate it. Refusing outright would only push people to
        # `echo | vibe key … -`, which is the same exposure with more steps.
        print_error(f"warning: a key on the command line is in your shell "
                    f"history and was visible in `ps`. "
                    f"`vibe key {prov}` prompts instead, and "
                    f"`vibe key {prov} -` reads stdin.")
        key = arg
    else:
        import getpass
        key = getpass.getpass(f"{prov} API key (not echoed): ").strip()

    if not key:
        print_error("no key given")
        return 1
    try:
        where = secrets.put(prov, key)
    except OSError as e:
        print_error(f"cannot store the key: {e}")
        return 1
    if where == "keyring":
        print_info("stored in the keyring")
    else:
        print_info(f"stored in {cfg.key_path(prov)} (0600) \u2014 "
                   f"no keyring is running, so it is a file")
    return 0


def _toast(summary: str, body: str = "", replace: str = "",
           timeout: int = 5000) -> str:
    """Put a message on the desktop. The keybind has nowhere to print; see
    vibe/notify.py, which the hands-free listener uses too."""
    from vibe.notify import toast
    return toast(summary, body, replace=replace, timeout=timeout)


def _verb_voice(argv) -> int:
    """Speech in and out, on the command line.

    The same stack the chat window uses, so `syn-speak`, the screen reader and
    the assistant all say things in one voice rather than three."""
    from vibe.voice import shared
    v = shared()
    sub = argv[0] if argv else "status"
    if sub == "say":
        text = " ".join(argv[1:])
        if not text:
            print_error("say what?")
            return 1
        engine = v.speak(text)
        if not engine:
            print_error("nothing on this box can speak — synpkg install espeak-ng")
            return 3
        # ⛔ THE PROCESS MUST NOT EXIT WITH THE UTTERANCE STILL QUEUED. speak()
        # hands the text to a daemon worker thread and returns at once, which
        # is what the chat window wants and is silence here: `vibe voice say`
        # exited in milliseconds and the thread died before it synthesised a
        # sample. syn-speak drives every one of its surfaces through this verb,
        # so the Super+U selection key, the spoken "Speech is on" and the whole
        # syn-speak.service announcer said nothing at all and exited 0.
        #
        # The wait belongs HERE and not in Voice.speak(): serve.py speaks from
        # the window's own loop, where blocking on the audio would freeze it.
        v.wait()
        return 0
    if sub == "listen":
        text, err = v.listen()
        if err:
            print_error(err)
            return 3
        print(text)
        return 0
    if sub == "type":
        # Dictation into whatever has focus. This is the keybind's verb, so
        # everything it has to say goes to the desktop as well as the terminal.
        from vibe.voice import LISTEN_SECONDS
        if not shutil.which("wtype"):
            print_error("wtype is not installed — synpkg install wtype")
            _toast("Dictation unavailable", "wtype is not installed")
            return 3
        # ⚠ TWO PHASES, AND ONLY THE SECOND IS THE ONE TO SPEAK INTO. The model
        # loads before the microphone opens, so a single "speak now" raised at
        # the top of this would be a lie for however long that takes.
        nid = _toast("Dictation", "getting ready…", timeout=60000)
        if not v.prepare():
            print_error(v.why_deaf())
            _toast("Dictation unavailable", v.why_deaf(), replace=nid,
                   timeout=6000)
            return 3
        nid = _toast("Listening — speak now",
                     "%d seconds" % round(LISTEN_SECONDS), replace=nid,
                     timeout=int(LISTEN_SECONDS * 1000))
        text, err = v.listen()
        if err:
            print_error(err)
            _toast("Dictation", err, replace=nid, timeout=5000)
            return 3
        if not text:
            _toast("Dictation", "nothing to type", replace=nid, timeout=4000)
            return 0
        # ⚠ ONE wtype CALL for the whole string. Each invocation creates a
        # virtual keyboard and destroys it on exit, and on a seat whose only
        # keyboard is that one the client loses focus in between — so a second
        # call lands nowhere. It costs nothing here and it is the difference
        # between dictation working and dictation working once.
        subprocess.run(["wtype", "--", text])
        # ⚠ AFTER wtype, never before it. wtype builds a virtual keyboard and
        # tears it down again, and on a seat whose only keyboard is that one the
        # focused client can lose focus in between — so nothing gets to touch
        # the screen between the listen and the keystrokes. The toast is
        # confirmation of what was typed, which is only true once it has been.
        _toast("Dictated", text, replace=nid, timeout=4000)
        return 0
    if sub == "level":
        # How loud the microphone is, measured the way the assistant hears it.
        from vibe.voice import CLIP, dbfs, level_verdict
        try:
            secs = float(argv[1]) if len(argv) > 1 else 8.0
        except ValueError:
            print_error("vibe voice level [seconds]")
            return 2
        secs = max(1.0, min(secs, 120.0))
        tty = sys.stdout.isatty()
        st = {"loudest": 0.0, "speech": 0, "total": 0, "clipped": 0}
        width = 40
        lo = -60.0                  # the left edge of the bar, in dBFS

        def col(db):
            return max(0, min(width, round((db - lo) / -lo * width)))

        def report(peak, speech):
            st["total"] += 1
            st["loudest"] = max(st["loudest"], peak)
            st["speech"] += 1 if speech else 0
            st["clipped"] += 1 if peak >= CLIP else 0
            if not tty:
                return
            db = dbfs(peak)
            fill = col(db)
            # The bar is -60…0 dB; the tick at -6 is where loud starts.
            cells = ["█" if i < fill else ("│" if i == col(-6.0) else "·")
                     for i in range(width)]
            sys.stdout.write("\r  %s %6.1f dB  %s " % (
                "".join(cells), db, "speech " if speech else "       "))
            sys.stdout.flush()

        print(f"Speak normally for {secs:g} seconds…")
        err = v.meter(secs, report)
        if tty:
            sys.stdout.write("\n")
        if err:
            print_error(err)
            return 3
        ok, said = level_verdict(st["loudest"], st["speech"], st["total"],
                                 st["clipped"])
        print(f"loudest {dbfs(st['loudest']):.1f} dB · speech in "
              f"{st['speech']} of {st['total']} chunks · clipped {st['clipped']}")
        print(said)
        return 0 if ok else 1
    if sub == "stop":
        v.stop()
        return 0
    if sub == "status":
        for k, val in v.status().items():
            print(f"{k}\t{val}")
        return 0
    print_error(f"unknown: vibe voice {sub}  (say | listen | type | level | stop | status)")
    return 2


def _verb_wake(argv) -> int:
    """Answer to its name, with or without a window open.

    ⛔ THE LISTENER CANNOT LIVE ONLY IN THE CHAT WINDOW. "Answer to its name" is
    a thing you want when you are not at the machine — and `vibe serve` exists
    only while the window is open, so a wake switch that depended on it would be
    a hands-free assistant you had to be hands-on to start. So it is a user
    service, the same shape syn-rgb uses for the same reason.
    """
    import subprocess
    sub = argv[0] if argv else "status"
    unit = "vibe-wake.service"

    if sub == "run":
        # The service's own entry point: a server with no stdin, listening.
        import signal
        from vibe.serve import Server, Wire
        srv = Server(Wire(sys.stderr))   # no protocol consumer; records are log
        srv.speaking = True              # nobody is looking at a window
        srv.headless = True              # …so nothing can confirm, and it toasts
        # ⛔ SIGTERM IS HOW THIS STOPS (`vibe wake off` is systemctl stop), and
        # Python's default for it is to die on the spot: no `finally`, so the
        # bar and the control panel went on saying "listening" after the
        # microphone had closed. Raised as an interrupt, the cleanup runs.
        def _term(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, _term)
        try:
            srv.set_wake(True)
            if srv._wake is None or not srv._wake.running:
                print_error("could not start listening — see the log")
                return 3
            while srv._wake.running:
                srv._wake._thread.join(timeout=3600)
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            srv.set_wake(False)
            srv._retire_state()
        return 0

    if sub in ("on", "off"):
        act = "enable" if sub == "on" else "disable"
        r = subprocess.run(["systemctl", "--user", act, "--now", unit],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print_error(f"systemctl {act} {unit}: {r.stderr.strip()}")
            return 1
        if sub == "on":
            print_info("listening for its name. The bar shows a microphone "
                       "while it is on.")
        else:
            print_info("no longer listening")
        return 0

    if sub == "status":
        r = subprocess.run(["systemctl", "--user", "is-active", unit],
                           capture_output=True, text=True)
        print((r.stdout or "").strip() or "unknown")
        return 0

    print_error(f"unknown: vibe wake {sub}  (on | off | status)")
    return 2


def _verb_intents(argv) -> int:
    """`vibe intents [line]` — what the assistant does without a model.

    ⚠ THE CLI HALF OF A THING THE WINDOW DOES SILENTLY. A layer that decides
    whether a model is consulted at all has to be inspectable, or the only way
    to find out why a line was answered strangely is to read the source. With
    a line it reports the rule and the call and RUNS NOTHING; with no argument
    it lists what it knows.
    """
    from vibe import intents

    if not argv:
        console.print("[bold]Answered directly, with no model:[/]")
        for row in intents.describe():
            console.print(f"  {row}")
        console.print("\n[dim]vibe intents \"open my downloads\"  "
                      "— says what a line would do, and does nothing[/]")
        return 0

    line = " ".join(argv)
    hit = intents.match(line)
    if hit is None:
        console.print(f"[dim]no direct match — `{line}` goes to the model[/]")
        return 70
    if hit.answer:
        console.print(f"[bold]{hit.why}[/] → {hit.answer}")
        return 0
    gate = " (asks first)" if hit.confirm else ""
    console.print(f"[bold]{hit.why}[/] → {hit.tool}({hit.args}){gate}")
    return 0


# The companion verbs live in their own module — five families of
# subcommands would double this file, and the window half calls the same
# functions through vibe/serve.py.
_VERBS = {
    "persona": companion_cli.verb_persona,
    "todo": companion_cli.verb_todo,
    "habit": companion_cli.verb_habit,
    "goal": companion_cli.verb_goal,
    "pom": companion_cli.verb_pom,
    "quant": companion_cli.verb_quant,
    "serve": _verb_serve,
    "intents": _verb_intents,
    "wake": _verb_wake,
    "voice": _verb_voice,
    "gui": _verb_gui,
    "provider": _verb_provider,
    "model": _verb_model,
    "models": _verb_models,
    "spend": _verb_spend,
    "run": _verb_run,
    "routine": _verb_routine,
    "routines": _verb_routine,
    "jobs": _verb_jobs,
    "crew": _verb_crew,
    "flow": _verb_flow,
    "flows": _verb_flow,
    "rate": _verb_rate,
    "xp": _verb_xp,
    "learn": _verb_learn,
    "station": _verb_station,
    "usage": _verb_usage,
    "quest": _verb_quest,
    "quests": _verb_quest,
    "estop": _verb_estop,
    "resume": _verb_resume,
    "mcp": _verb_mcp,
    "skill": _verb_skill,
    "skills": _verb_skill,
    "channel": _verb_channel,
    "hook": _verb_hook,
    "hooks": _verb_hook,
    "host": _verb_host,
    "key": _verb_key,
}


def main():
    global _gate_enabled

    argv = sys.argv[1:]
    if argv and argv[0] in _VERBS:
        sys.exit(_VERBS[argv[0]](argv[1:]))

    verbose = "--verbose" in sys.argv
    if "--yolo" in sys.argv:
        _gate_enabled = False

    # Optional: set working directory from first positional arg
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        target = Path(args[0]).expanduser().resolve()
        if target.is_dir():
            os.chdir(target)
        else:
            print_error(f"Not a directory: {target}")
            sys.exit(1)

    try:
        model = VibeModel(verbose=verbose)
    except (FileNotFoundError, RuntimeError) as e:
        print_error(str(e))
        sys.exit(1)

    model.confirm_tool = _confirm_tool
    # The last turn here that did real work: what `/rate` rates.
    rate_target: dict = {}
    # What feedback taught (vibe/learn.py): the next line may correct the
    # last piece of work, or add words to the last rating.
    from vibe import learn as _learn
    follow = _learn.Followup()
    model.on_brief = _briefer()
    # Pictures for the next line (/attach): paths, vibe/pictures.py.
    from vibe import pictures
    attached: list[str] = []

    print_welcome(_model_label())
    _quest_line()

    while True:
        try:
            text = get_input(os.getcwd())
        except KeyboardInterrupt:
            console.print("\n[bold red]Interrupted.[/]")
            break

        if text is None:
            break
        if not text:
            continue

        # ── Slash commands ───────────────────────────────────────────
        # `vibe crew add …` typed here is `/crew add …` (see _REPL_VERBS).
        text = slashform.as_slash(text, _REPL_VERBS)
        # E-STOP: "stop everything" (or /estop) and, while held, "resume".
        from vibe import halt as _halt
        _ask = _halt.asked(text) or {"/estop": "estop", "/resume": "resume"}.get(text.strip().lower(), "")
        if _ask == "estop":
            console.print(_halt.said_estop(_halt.hold("the terminal"), "/resume"), markup=False)
            continue
        if _ask == "resume":
            print_info(_halt.said_resume(_halt.release()))
            continue
        if text.startswith("/"):
            cmd = text.split()[0].lower()
            rest = text[len(cmd):].strip()

            if cmd == "/exit":
                console.print("[dim]Goodbye![/]")
                break
            elif cmd == "/help":
                print_help()
            elif cmd == "/trust":
                _gate_enabled = not _gate_enabled
                state = "on" if _gate_enabled else "off"
                print_info(f"tool confirmations {state}")
            elif cmd == "/reset":
                model.reset()
                follow.forget()
                model.on_brief.reset()
                print_info("Conversation cleared.")
                _quest_line()
            elif cmd in ("/quest", "/quests"):
                _quest_here(model, rest)
            elif cmd == "/think":
                cfg.THINKING = True
                print_info("Thinking mode ON — chain-of-thought enabled.")
            elif cmd == "/nothink":
                cfg.THINKING = False
                print_info("Thinking mode OFF — faster responses.")
            elif cmd == "/model":
                console.print(f"  Backend: {cfg.BACKEND}")
                if cfg.BACKEND == "ollama":
                    console.print(f"  Model:   {cfg.OLLAMA_MODEL}")
                    console.print(f"  Host:    {cfg.OLLAMA_HOST}")
                    console.print(f"  Context: {cfg.OLLAMA_CTX:,}")
                    n = cfg.OLLAMA_NUM_GPU
                elif cfg.BACKEND == "synapd":
                    # ⚠ WHERE, not which file. The daemon owns the model and
                    # this backend never loads one, so the llama-cpp path below
                    # named a GGUF that has nothing to do with the answers —
                    # and on a laptop pointed at another box it named a local
                    # file while every reply came over the network.
                    console.print(f"  Model:   synapd's resident model")
                    console.print(f"  Host:    {cfg.synapd_target()}")
                    console.print(f"  Context: {cfg.SYNAPD_CTX:,}")
                    n = -1
                elif providers.is_remote(cfg.BACKEND):
                    console.print(f"  Model:   {providers.model(cfg.BACKEND) or 'the provider default'}")
                    console.print(f"  Context: {providers.ctx(cfg.BACKEND):,}")
                    console.print(f"  Spend:   {spend.summary_line()}")
                    n = -1
                else:
                    console.print(f"  Model:   {cfg.MODEL_PATH.name}")
                    console.print(f"  Context: {cfg.N_CTX:,}")
                    n = cfg.N_GPU_LAYERS
                gpu_label = "all" if n == -1 else ("CPU only" if n == 0 else f"{n} layers")
                console.print(f"  GPU:     {gpu_label}")
                console.print(f"  Temp:    {cfg.TEMPERATURE}")
                console.print(f"  Tokens:  {cfg.MAX_TOKENS:,}")
                console.print(f"  Think:   {'on' if cfg.THINKING else 'off'}")
            elif cmd == "/host":
                # The same verb the window's menu sends and `vibe host` runs —
                # one writer for the file, so the two surfaces cannot disagree
                # about what was stored.
                _cli(_verb_host, rest.split())
            elif cmd == "/spend":
                _cli(_verb_spend, rest.split())
            elif cmd in ("/routine", "/routines", "/jobs"):
                # ⚠ The window's variant: `/routine run` starts the routine's
                # unit, because a run in this process would swap out the
                # backend this conversation is using.
                from vibe import routine_cli
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                if cmd == "/jobs":
                    _cli(routine_cli.verb_jobs, argv)
                else:
                    _cli(routine_cli.verb_routine_window, argv)
            elif cmd == "/crew":
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                _cli(_verb_crew, argv)
            elif cmd == "/rate":
                _cli(lambda a: _rate_here(a, rate_target, follow), rest.split())
            elif cmd == "/learn":
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                _cli(_verb_learn, argv)
                model.on_brief.reset()
            elif cmd == "/attach":
                if rest.strip():
                    full, why = pictures.attachable(rest.strip())
                    if why:
                        print_error(f"Not attached: {why}.")
                    elif len(attached) >= 4 and full not in attached:
                        print_error("At most 4 pictures go with one message.")
                    elif full not in attached:
                        attached.append(full)
                if attached:
                    print_info("Attached: " + ", ".join(attached)
                               + " — they go with your next message.")
                else:
                    print_info("Nothing is attached. /attach PATH adds a picture.")
            elif cmd == "/detach":
                attached.clear()
                print_info("Nothing is attached.")
            elif cmd in ("/xp", "/station", "/usage"):
                _cli({"/xp": _verb_xp, "/station": _verb_station,
                      "/usage": _verb_usage}[cmd], rest.split())
            elif cmd in ("/flow", "/flows"):
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                if argv[:1] == ["run"] and len(argv) >= 3:
                    # A turn of its own: the steps show as they happen and
                    # ask here, at this terminal.
                    from vibe import flows
                    model.worked = False
                    stream_response(flows.direct(model, argv[1].lower(),
                                                 " ".join(argv[2:])))
                    _offer_rating(model, rate_target)
                else:
                    from vibe import flow_cli
                    _cli(flow_cli.verb_flow, argv)
            elif cmd in ("/mcp", "/skill", "/skills"):
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                _cli(_verb_mcp if cmd == "/mcp" else _verb_skill, argv)
            elif cmd == "/channel":
                # The window's variant: `serve` and `job` are processes of
                # their own, never this conversation's.
                from vibe import channel_cli
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                if argv[:1] and argv[0] in channel_cli.WINDOW_REFUSES:
                    _cli(channel_cli.verb_channel_window, argv)
                else:
                    _cli(channel_cli.verb_channel, argv)
            elif cmd in ("/hook", "/hooks"):
                # The window's variant, for the same reason as /channel.
                from vibe import hook_cli
                try:
                    argv = shlex.split(rest)
                except ValueError:
                    argv = rest.split()
                _cli(hook_cli.verb_hook_window, argv)
            elif cmd == "/tokens":
                _show_tokens(model)
            elif cmd == "/save":
                _save_memory(model)
            elif cmd == "/memory":
                _show_memory()
            elif cmd == "/sys":
                console.print(sys_info())
            elif cmd == "/gpu":
                console.print(gpu_info())
            elif cmd == "/net":
                console.print(net_info())
            elif cmd == "/ps":
                console.print(ps_list(rest or None))
            elif cmd == "/kill":
                if not rest:
                    print_error("Usage: /kill <pid|name>")
                else:
                    console.print(kill_process(rest))
            elif cmd == "/files":
                console.print(open_file_manager(rest or "."))
            elif cmd == "/service":
                parts = rest.split(None, 1)
                if not parts:
                    print_error("Usage: /service <name> [action]")
                else:
                    name = parts[0]
                    action = parts[1] if len(parts) > 1 else "status"
                    console.print(service_control(name, action))
            elif cmd == "/services":
                console.print(services_list(rest or None))
            elif cmd == "/offload":
                _handle_offload(rest, model)
            elif cmd == "/set":
                _handle_set(rest)
            else:
                print_error(f"Unknown command: {cmd}. Type /help for commands.")
            continue

        # ── A line that names who on the crew should do it ───────────
        #
        # The window's rule too (serve.py): "ask the researcher to …" is that
        # member's turn, with no model choosing whether to dispatch.
        from vibe import crew as _crew
        _to = _crew.addressed(text)
        if _to is not None:
            if _halt.held() is not None:
                print_info(_halt.said_held("/resume"))
                continue
            from vibe import pictures as _pictures
            images, attached[:] = list(attached), []
            model.worked = False
            stream_response(_crew.direct(model, _to[0], _pictures.named(_to[1], images)))
            _offer_rating(model, rate_target, text)
            continue

        # ── A plain desktop request is carried out, not described ────
        #
        # ⚠ THE SAME LAYER THE WINDOW USES, and it is here so that the two
        # cannot answer the same line differently. In the REPL the model is
        # already resident, so this buys accuracy rather than the cold-start
        # time it saves in the window — and accuracy was the reason: the local
        # model emitted the call for "open downloads" in 2 runs out of 8.
        # While held, no line reaches a model; the shortcuts below it still run.
        _hit = None if attached else _intents.match(text)
        if _hit is not None:
            if _hit.answer:
                console.print(_hit.answer)
            elif _hit.confirm and not _confirm_tool(_hit.tool, _hit.args):
                print_info("not done")
            else:
                print_tool_result(execute_tool(_hit.tool, dict(_hit.args)), _hit.tool)
            continue

        # ── Chat ─────────────────────────────────────────────────────
        # A line that corrects the last piece of work is kept first, so the
        # redo it asks for is briefed with it — and it is still answered.
        if _halt.held() is not None:
            print_info(_halt.said_held("/resume"))
            continue
        rc = follow.hear(text)
        _learned(rc)
        images, attached[:] = list(attached), []
        response = stream_response(model.chat(text, images=images or None))
        agents = _offer_rating(model, rate_target, text)
        if (response or "").strip():
            follow.did(model.job, text, agents or ["assistant"],
                       list(getattr(model, "ran", ()) or ()), corrected=rc is not None)

        # Context warning
        used = model.token_count()
        limit = cfg.OLLAMA_CTX if cfg.BACKEND == "ollama" else cfg.N_CTX
        if limit and used / limit > 0.85:
            console.print(
                f"\n[yellow]⚠ Context {used:,}/{limit:,} ({used/limit:.0%}) — "
                f"consider /save then /reset[/]"
            )


if __name__ == "__main__":
    main()
