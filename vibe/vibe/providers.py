"""providers.py — every backend vibe can talk to, and the one place they are listed.

⛔ ONE LIST. Before this file the names were written out in five places —
`vibe provider`, `serve.set_provider`, the window's Backend menu, the `cloud`
state record and the wake warning — and each copy is the one that goes stale
the day a provider is added. Everything that needs a name, a key, a model, a
context size or a price source asks here.

Kinds:

  local       synapd, ollama, llama_cpp. Nothing leaves the machine and
              nothing costs money, so the spend ledger never sees them.
  anthropic   Claude through the official SDK (cloud.anthropic_stream).
  compat      An OpenAI-style /chat/completions endpoint with a bearer key:
              OpenAI itself, OpenRouter, Groq, DeepSeek, Mistral, Grok, Kimi,
              Gemini. One code path (cloud.compat_stream), a base URL each.
  cli         Claude Code's `claude -p`, on the person's own Claude Code
              sign-in (cloud.claude_code_stream). No key of vibe's.

Where a cost comes from (`cost`):

  reported    the provider says what the request cost (OpenRouter's
              usage.cost, Claude Code's total_cost_usd).
  table       Anthropic's own published price table, in spend.py.
  priced      a price the person set with `vibe spend price`. Until they do,
              tokens are counted and the cost is unknown.

⚠ DEFAULT MODELS ARE CONVENIENCES, NOT FACTS. Provider model ids move every
few months (DeepSeek renamed its two models twice in 2026). Each default here
was checked against the provider's own model list on 2026-12-14 and prefers a
self-updating alias where the provider documents one. `vibe models <provider>`
asks the provider for its live list, and `vibe model <provider> <id>` sets one.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    name: str           # the word `vibe provider` takes
    label: str          # how a person names it
    kind: str           # local | anthropic | compat | cli
    key_env: str = ""   # the API key's environment variable ("" = no key)
    host: str = ""      # compat: the base URL that /chat/completions hangs off
    model: str = ""     # default model ("" = the provider's own default)
    ctx: int = 128000   # context window, for pruning and the usage bar
    cost: str = ""      # reported | table | priced ("" for local)
    note: str = ""      # one line of subtext wherever the provider is listed


# ⚠ THE ORDER IS THE MENU'S ORDER: local first, then the paid ones.
_ALL = (
    Provider("synapd", "synapd (the resident model)", "local", ctx=8192),
    Provider("ollama", "Ollama", "local", ctx=32768),
    Provider("llama_cpp", "llama.cpp", "local", ctx=32768),
    Provider("anthropic", "Anthropic (Claude)", "anthropic",
             key_env="ANTHROPIC_API_KEY", model="claude-opus-5-6",
             ctx=200000, cost="table"),
    # ⚠ THE FIGURE IS LIST PRICE, AND ON A PLAN IT IS NOT A BILL. Claude
    # Code reports total_cost_usd for every request whatever the sign-in is;
    # on a Claude plan that request is drawn from the plan's usage. The
    # limits count it anyway — a cap that ignored it would not cap a routine
    # running Opus all night — and the note says so wherever it is listed.
    Provider("claude_code", "Claude Code (your Claude sign-in)", "cli",
             ctx=200000, cost="reported",
             note="On a Claude plan this uses the plan's allowance and is not "
                  "billed. Spending limits still count it at the list price "
                  "Claude Code reports."),
    Provider("openai", "OpenAI", "compat", key_env="OPENAI_API_KEY",
             host="https://api.openai.com/v1", model="gpt-4o",
             ctx=128000, cost="priced"),
    # OpenRouter reaches most of the models below through one key and reports
    # the exact cost of every request — the provider a spending cap works best
    # with. `openrouter/auto` picks a model per request.
    Provider("openrouter", "OpenRouter", "compat", key_env="OPENROUTER_API_KEY",
             host="https://openrouter.ai/api/v1", model="openrouter/auto",
             ctx=128000, cost="reported"),
    Provider("groq", "Groq", "compat", key_env="GROQ_API_KEY",
             host="https://api.groq.com/openai/v1",
             model="openai/gpt-oss-120b", ctx=128000, cost="priced"),
    Provider("deepseek", "DeepSeek", "compat", key_env="DEEPSEEK_API_KEY",
             host="https://api.deepseek.com", model="deepseek-flash",
             ctx=128000, cost="priced"),
    Provider("mistral", "Mistral", "compat", key_env="MISTRAL_API_KEY",
             host="https://api.mistral.ai/v1", model="mistral-medium-latest",
             ctx=128000, cost="priced"),
    Provider("grok", "Grok (xAI)", "compat", key_env="XAI_API_KEY",
             host="https://api.x.ai/v1", model="grok-4.7",
             ctx=256000, cost="priced"),
    Provider("kimi", "Kimi (Moonshot)", "compat", key_env="MOONSHOT_API_KEY",
             host="https://api.moonshot.ai/v1", model="kimi-k3",
             ctx=128000, cost="priced"),
    Provider("gemini", "Gemini", "compat", key_env="GEMINI_API_KEY",
             host="https://generativelanguage.googleapis.com/v1beta/openai",
             model="gemini-flash-latest", ctx=1000000, cost="priced"),
)

PROVIDERS = {p.name: p for p in _ALL}
NAMES = tuple(p.name for p in _ALL)

# What people type that is not the canonical word. The launcher's reader only
# accepts [A-Za-z_] for VIBE_BACKEND, so a dash cannot be stored — it is
# normalised here, before anything is written.
_ALIASES = {"claude-code": "claude_code", "claudecode": "claude_code",
            "xai": "grok", "moonshot": "kimi", "google": "gemini",
            "llama-cpp": "llama_cpp", "llamacpp": "llama_cpp",
            "claude": "anthropic"}


def resolve(name: str) -> str:
    """The canonical provider name for what was typed, or "" if none."""
    n = (name or "").strip().lower()
    n = _ALIASES.get(n, n)
    return n if n in PROVIDERS else ""


def get(name: str) -> Provider | None:
    return PROVIDERS.get(resolve(name))


def kind(name: str) -> str:
    p = get(name)
    return p.kind if p else ""


def is_local(name: str) -> bool:
    return kind(name) == "local"


def is_remote(name: str) -> bool:
    """True when what is said to the assistant leaves this machine.

    ⚠ THIS IS THE DISCLOSURE QUESTION, not the billing one. The wake listener
    warns that the room goes to somebody else on any of these, Claude Code
    included — a sign-in that costs nothing extra still sends the words."""
    return bool(kind(name)) and not is_local(name)


def keyed() -> tuple:
    """The providers `vibe key` can store a key for."""
    return tuple(p.name for p in _ALL if p.key_env)


# ── Per-provider settings: environment, then vibe.env, then the default ──────
#
# VIBE_<NAME>_MODEL and VIBE_<NAME>_HOST. The environment wins for the same
# reason it does for VIBE_BACKEND: somebody typing `VIBE_GROQ_MODEL=x vibe`
# means it for this run.

_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/@+-]{1,200}$")
_HOST_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$")


def model_ok(model: str) -> bool:
    return bool(_MODEL_RE.match(model or ""))


def host_ok(url: str) -> bool:
    return bool(_HOST_RE.match(url or ""))


def _setting_key(name: str, what: str) -> str:
    return f"VIBE_{resolve(name).upper()}_{what}"


def model(name: str) -> str:
    """The model `name` will be asked for. "" means the provider's own default
    (Claude Code), or none chosen yet."""
    from vibe import config as cfg
    p = get(name)
    if p is None:
        return ""
    v = cfg.setting(_setting_key(p.name, "MODEL"))
    return v if v and model_ok(v) else p.model


def host(name: str) -> str:
    """The base URL for a compat provider, without a trailing slash.

    ⚠ VIBE_OPENAI_HOST KEEPS ITS OLD MEANING. Before this file it was the
    origin and the code appended /v1 itself, so a value with no path still
    gets /v1 added for OpenAI — anybody who pointed vibe at a proxy that way
    keeps working."""
    from vibe import config as cfg
    p = get(name)
    if p is None:
        return ""
    v = cfg.setting(_setting_key(p.name, "HOST"))
    if v and host_ok(v):
        v = v.rstrip("/")
        if p.name == "openai" and re.match(r"^https?://[^/]+$", v):
            v += "/v1"
        return v
    return p.host


def ctx(name: str) -> int:
    p = get(name)
    return p.ctx if p else 32768


def needs_key(name: str) -> bool:
    p = get(name)
    return bool(p and p.key_env)
