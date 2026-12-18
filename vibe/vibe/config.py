import os
import re
from pathlib import Path

# Backend: one of the names in vibe/providers.py (synapd, ollama, llama_cpp,
# anthropic, claude_code, openai, openrouter, groq, deepseek, mistral, grok,
# kimi, gemini).
# Env overrides let a packaged launcher pick the backend without patching this
# file (SynapseOS ships /usr/bin/vibe exporting VIBE_BACKEND=synapd); the plain
# upstream default stays neutral.
BACKEND = os.environ.get("VIBE_BACKEND") or "ollama"   # empty env → default

# synapd backend — SynapseOS's kernel-native AI daemon. Reuses the model
# already resident on the GPU (no second model, no extra VRAM). Local box uses
# the unix socket; leave SYNAPD_HOST empty for that. Set SYNAPD_HOST to reach
# the TCP bridge (synapd-bridge.socket) from another machine.
SYNAPD_SOCKET = os.environ.get("VIBE_SYNAPD_SOCKET", "/run/synapd/synapd.sock")
SYNAPD_HOST = os.environ.get("VIBE_SYNAPD_HOST", "")   # empty = local unix socket
SYNAPD_PORT = int(os.environ.get("VIBE_SYNAPD_PORT", "11435"))
SYNAPD_CTX = 8192           # synapd's context window (match synapd.conf)
SYNAPD_TIMEOUT = 600        # seconds — single-shot codegen can take a while
# synapd is single-shot with no streaming; MAX_TOKENS is clamped to the wire's
# 15-bit budget field (32767) and again to synapd's context window.

# ── The paid cloud backends ──────────────────────────────────────────────────
#
# ⛔ A KEY IS NEVER A CONFIG VALUE HERE. It lives in its own file, one provider
# per file, mode 0600, and is read at the moment it is used — so a config file
# that gets copied into a bug report, a dotfile repo or a screenshot carries no
# credential. The env vars are honoured because that is how a shell session
# hands one in, and they win over the file for the same reason.
#
#   ~/.config/synui/ai/<provider>.key    <PROVIDER>_API_KEY
#
# `vibe key <provider>` writes one; `vibe provider <name>` switches. The
# providers, their key variables, models and endpoints are listed once, in
# vibe/providers.py.
KEY_DIR = Path(
    os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
) / "synui" / "ai"

# Anthropic. The model is providers.model("anthropic"): VIBE_ANTHROPIC_MODEL,
# then `vibe model anthropic <id>`, then the default in providers.py.
ANTHROPIC_MAX_TOKENS = int(os.environ.get("VIBE_ANTHROPIC_MAX_TOKENS", "16000"))
ANTHROPIC_TIMEOUT = 600
# Adaptive thinking, summarised so the window has something to show while a hard
# question is being thought about. ⚠ `budget_tokens` is REJECTED on this model
# family — adaptive is the whole of the control, and `effort` is the dial.
ANTHROPIC_EFFORT = os.environ.get("VIBE_ANTHROPIC_EFFORT", "high")

# Every OpenAI-style provider (OpenAI, OpenRouter, Groq, DeepSeek, Mistral,
# Grok, Kimi, Gemini) shares one request timeout.
COMPAT_TIMEOUT = 600

# Claude Code's `claude -p`. One answer can take a while on a big model.
CLAUDE_CODE_BIN = os.environ.get("VIBE_CLAUDE_BIN", "claude")
CLAUDE_CODE_TIMEOUT = 600


# ── The launcher's env file ──────────────────────────────────────────────────
#
# /usr/bin/vibe reads this before exec'ing main.py, so it is where a choice that
# has to outlive the process goes: config.py itself lives under /usr/lib and is
# read-only at runtime, and a setting that needs root to change is not a
# setting. The launcher MATCHES this file with sed rather than sourcing it, so
# what is written here can never run.
ENV_FILE = KEY_DIR.parent / "vibe.env"      # ~/.config/synui/vibe.env

# What the launcher's reader will accept back for VIBE_SYNAPD_HOST. Kept beside
# the writer on purpose: a name this rejects is a name the launcher would skip
# in silence, leaving the daemon target on whatever it was and nothing said.
_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def host_ok(name: str) -> bool:
    return bool(_HOST_RE.match(name))


def env_set(key: str, value: str) -> str:
    """Set one key in ENV_FILE, keeping the rest. "" on success, else the error.

    ⛔ IT MERGES, AND THAT IS THE WHOLE FUNCTION. This file holds the backend
    AND the synapd target now. The first version of `vibe provider` wrote it
    with write_text(), so picking a backend deleted the host that pointed this
    machine at another box's daemon — the next answer came from the local
    model, correctly and from the wrong place, with nothing on screen saying
    the target had moved.
    """
    try:
        lines = []
        if ENV_FILE.is_file():
            lines = [ln for ln in ENV_FILE.read_text(encoding="utf-8").splitlines()
                     if ln.strip() and not ln.startswith(f"{key}=")]
        if value:
            lines.append(f"{key}={value}")
        ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        ENV_FILE.write_text("".join(f"{ln}\n" for ln in lines), encoding="utf-8")
    except OSError as e:
        return f"cannot write {ENV_FILE}: {e}"
    return ""


def env_file_get(key: str) -> str:
    """One key's value from ENV_FILE, or "". The last line for it wins, as in
    the launcher's reader. Never raises: a missing or unreadable file is the
    ordinary state of a desktop that has never changed a setting."""
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except OSError:
        return ""
    val = ""
    for ln in text.splitlines():
        if ln.startswith(f"{key}="):
            val = ln[len(key) + 1:].strip()
    return val


def setting(key: str, default: str = "") -> str:
    """The environment's value for `key`, else vibe.env's, else `default`.

    ⚠ FOR THE KEYS THE LAUNCHER DOES NOT READ. /usr/bin/vibe exports
    VIBE_BACKEND and the synapd target from vibe.env itself; the per-provider
    model and host and the spending limits are read here instead, so a new
    setting does not need a new hand-written sed in a shell script. Nothing here
    executes what the file says — it is matched, never sourced."""
    v = os.environ.get(key, "").strip()
    if v:
        return v
    return env_file_get(key) or default


def synapd_target() -> str:
    """Where synapd queries go, as one string fit to show a person."""
    return f"{SYNAPD_HOST}:{SYNAPD_PORT}" if SYNAPD_HOST else SYNAPD_SOCKET


def file_in(base: Path, name: str) -> Path:
    """`base/name`, or ValueError if `name` would land anywhere else.

    ⚠ SOME NAMES ARRIVE OFF THE NETWORK. vibe-hooks reads `hook-<name>.key`
    and `hooks/<name>.json` for the <name> in a request's URL. The callers
    check their names (hooks.NAME_RE); this is what still holds for a caller
    that does not, so a `../` or an absolute name never reads or writes a
    file outside `base`.

    Normalised and then compared as text, never resolved: a key file that is
    a symlink keeps working, and nothing on disk is touched to decide.
    """
    root = os.path.normpath(base)
    p = os.path.normpath(os.path.join(root, name))
    if not p.startswith(root + os.sep):
        raise ValueError(f"not a name inside {root}: {name!r}")
    return Path(p)


def key_path(provider: str) -> Path:
    return file_in(KEY_DIR, f"{provider}.key")


def api_key(provider: str) -> str:
    """The key for `provider`, or "" — environment, keyring, then the file.

    ⚠ Returns "" rather than raising. "no key" is an ordinary state on a
    desktop whose default backend is local, and the caller that needs one says
    so in its own words.

    ⚠ The lookup itself lives in vibe/secrets.py, and the import is INSIDE the
    function: config is imported by everything, secrets imports config, and at
    module scope that is a cycle."""
    from vibe import secrets
    return secrets.get(provider)


# Paths (llama_cpp backend)
ROOT_DIR = Path(__file__).parent.parent
MODEL_PATH = ROOT_DIR / "models" / "Qwen3-8B-Q8_0.gguf"

# Ollama backend
OLLAMA_HOST = "http://localhost:11434"
OLLAMA_MODEL = "qwen3:14b"
OLLAMA_CTX = 32768   # ollama defaults to 2048 — must set explicitly
OLLAMA_TIMEOUT = 600  # seconds — large codegen can take a while
OLLAMA_NUM_GPU = -1     # GPU layers for ollama (-1 = all, 0 = CPU only)

# Model settings
N_GPU_LAYERS = -1       # offload all layers to GPU (-1 = all, 0 = CPU only)
N_CTX = 32768           # context window
N_THREADS = 8
FLASH_ATTN = True
# Q8_0 KV cache: halves KV VRAM vs F16 default (~2.4GB vs ~4.8GB at 32k)
# Lets 32k context fit on 12GB alongside the 8B Q8_0 weights (~8.5GB)
KV_CACHE_TYPE = 8       # 8 = Q8_0

# Generation settings
TEMPERATURE = 0.6
TOP_P = 0.95
TOP_K = 20
MIN_P = 0.0
REPEAT_PENALTY = 1.1
MAX_TOKENS = 16384

# Qwen3 thinking mode: True = show CoT reasoning, False = /no_think
THINKING = False  # use /think to enable — thinking eats tokens before tool calls
