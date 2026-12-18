"""
cloud.py — the paid backends, behind the same stream the local ones speak.

⛔ THE REST OF VIBE MUST NOT LEARN THAT A BACKEND IS REMOTE. llm.py drives one
chunk shape — OpenAI's `{"choices": [{"delta": {...}}]}` — and every backend in
this tree fakes or forwards that shape, including synapd, which is a single-shot
unix socket with no streaming at all. So these two do the same: whatever the
provider's wire looks like, what comes back out of here is that chunk.

⚠ CLAUDE GOES THROUGH THE ANTHROPIC SDK, NOT THROUGH AN OPENAI-COMPATIBLE URL.
There are shims that will accept an Anthropic key at a /v1/chat/completions
path, and they drop exactly the things this assistant wants: adaptive thinking,
the tool-use content blocks, the refusal stop reason. The SDK is an optdepend
and the failure when it is missing is a sentence, not a traceback.

⚠ OpenAI needs no client of its own: its chat-completions endpoint IS the shape
llm.py already speaks to ollama, so it is the same code with a base URL and an
Authorization header. Reaching for a second SDK to send the same JSON would be
a dependency bought for nothing. The same is true of OpenRouter, Groq,
DeepSeek, Mistral, Grok, Kimi and Gemini, which all serve that endpoint — so
they are ONE function, compat_stream(), with a base URL each from providers.py.

⚠ EVERY STREAM CARRIES ITS USAGE. One chunk with a `vibe_usage` key (the shape
spend.usage() builds) comes out of each of these, and llm.py writes it to the
spend ledger. A chunk with an empty delta is harmless to every reader
of the stream, which is why it rides there rather than on a side channel.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import urllib.error
from pathlib import Path

import vibe.config as cfg
from vibe import providers
from vibe import spend


class CloudError(RuntimeError):
    pass


# ── Anthropic ───────────────────────────────────────────────────────────────

def _anthropic_client():
    """The SDK client, or a CloudError that says what to install.

    Imported HERE and not at module scope: vibe's default backend is local and
    a desktop that never touches the cloud must not need the package at all —
    the same rule the llama_cpp backend already follows."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        raise CloudError(
            "the anthropic package is not installed — "
            "synpkg install python-anthropic (AUR), or switch back with "
            "`vibe provider synapd`"
        )
    key = cfg.api_key("anthropic")
    if not key:
        raise CloudError(
            "no Anthropic key — write one with `vibe key anthropic` "
            f"(it is stored in {cfg.key_path('anthropic')}, mode 0600)"
        )
    import anthropic
    return anthropic.Anthropic(api_key=key, timeout=float(cfg.ANTHROPIC_TIMEOUT))


def anthropic_tools(schemas: list) -> list:
    """OpenAI tool schemas → Anthropic's shape.

    ⚠ The nesting differs and the key differs: OpenAI wraps a `function` object
    and calls the schema `parameters`; Anthropic is flat and calls it
    `input_schema`. One translation here rather than a second copy of the tool
    table, so a tool added to tools.py reaches both without being written twice.
    """
    out = []
    for s in schemas or []:
        fn = s.get("function") or {}
        if not fn.get("name"):
            continue
        out.append({
            "name": fn["name"],
            "description": fn.get("description", ""),
            "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
        })
    return out


def _anthropic_messages(messages: list) -> tuple:
    """(system, messages) in Anthropic's split.

    Anthropic takes the system prompt as its own parameter rather than as a
    message with role=system, and it rejects an empty content string — a tool
    result that came back blank has to become something."""
    system = ""
    out = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "system":
            system = content or ""
            continue
        if role == "tool":
            out.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id") or "",
                    "content": (content or "(no output)"),
                }],
            })
            continue
        if role == "assistant" and m.get("tool_calls"):
            blocks = []
            if content:
                blocks.append({"type": "text", "text": content})
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                blocks.append({
                    "type": "tool_use",
                    "id": tc.get("id") or "",
                    "name": fn.get("name") or "",
                    "input": args,
                })
            out.append({"role": "assistant", "content": blocks})
            continue
        if m.get("images"):
            from vibe import pictures
            out.append({"role": "user", "content": pictures.anthropic_blocks(content, m["images"])})
            continue
        out.append({"role": role or "user", "content": content or "(empty)"})
    return system, out


def anthropic_stream(messages: list, tools: list | None, model: str = ""):
    """Yield llm.py's chunk shape from an Anthropic streamed response.

    Streaming is not a nicety here: `max_tokens` is in the thousands and a
    non-streamed request that large is a request that can hit an HTTP timeout
    with the whole answer still on the wire.
    """
    client = _anthropic_client()
    system, msgs = _anthropic_messages(messages)

    kwargs = dict(
        model=model or providers.model("anthropic"),
        max_tokens=cfg.ANTHROPIC_MAX_TOKENS,
        messages=msgs,
        # ⚠ Adaptive, and SUMMARISED. The default on this model family is
        # `omitted`, which streams thinking blocks with empty text — on a chat
        # window that reads as a long pause before anything appears.
        thinking={"type": "adaptive", "display": "summarized"},
        output_config={"effort": cfg.ANTHROPIC_EFFORT},
    )
    if system:
        kwargs["system"] = system
    if tools:
        kwargs["tools"] = anthropic_tools(tools)

    idx = 0
    with client.messages.stream(**kwargs) as stream:
        for event in stream:
            if event.type == "text":
                yield {"choices": [{"delta": {"content": event.text},
                                    "finish_reason": None}]}
        final = stream.get_final_message()

    # What it cost, before anything else can return: a refusal is billed too.
    yield _usage_chunk(_anthropic_usage(final))

    # ⚠ A REFUSAL IS AN HTTP 200. `stop_reason` is the only thing that says so,
    # and reading `content` without checking it hands the user an empty answer
    # with no explanation.
    if getattr(final, "stop_reason", "") == "refusal":
        why = ""
        det = getattr(final, "stop_details", None)
        if det is not None:
            why = f" ({getattr(det, 'category', '') or 'no category'})"
        yield {"choices": [{"delta": {"content":
                f"\n[the model declined this request{why}]\n"},
                "finish_reason": "stop"}]}
        return

    # The tool calls, once, complete. The provider streams them as partial JSON
    # and llm.py is happy to take them whole — it accumulates by index either
    # way, and a single complete delta cannot be a half-parsed argument.
    for block in getattr(final, "content", []) or []:
        if getattr(block, "type", "") != "tool_use":
            continue
        yield {"choices": [{"delta": {"tool_calls": [{
            "index": idx,
            "id": block.id,
            "type": "function",
            "function": {"name": block.name,
                         "arguments": json.dumps(block.input or {})},
        }]}, "finish_reason": None}]}
        idx += 1
    if idx:
        yield {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}


def _anthropic_usage(final) -> dict:
    """spend.usage() from an Anthropic Message. ⚠ `input_tokens` there EXCLUDES
    cache reads and writes, which are their own two fields — so the three add
    up rather than overlap."""
    u = getattr(final, "usage", None)
    if u is None:
        return spend.usage()
    cw_1h = 0
    cc = getattr(u, "cache_creation", None)
    if cc is not None:
        cw_1h = getattr(cc, "ephemeral_1h_input_tokens", 0) or 0
    cw_all = getattr(u, "cache_creation_input_tokens", 0) or 0
    return spend.usage(
        tokens_in=getattr(u, "input_tokens", 0) or 0,
        tokens_out=getattr(u, "output_tokens", 0) or 0,
        cache_read=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_write=max(cw_all - cw_1h, 0),
        cache_write_1h=cw_1h,
        model=getattr(final, "model", "") or "",
    )


def _usage_chunk(u: dict) -> dict:
    return {"choices": [{"delta": {}, "finish_reason": None}], "vibe_usage": u}


# ── Every OpenAI-style provider ─────────────────────────────────────────────

def _key_or_raise(name: str) -> str:
    p = providers.get(name)
    key = cfg.api_key(p.name)
    if not key:
        raise CloudError(
            f"no {p.label} key — write one with `vibe key {p.name}` "
            f"(or set {p.key_env})"
        )
    return key


def _http_error(label: str, e: urllib.error.HTTPError) -> CloudError:
    detail = ""
    try:
        body = json.loads(e.read())
        err = body.get("error", body)
        detail = err.get("message", "") if isinstance(err, dict) else str(err)
    except Exception:
        pass
    return CloudError(f"{label} refused the request ({e.code}): {detail or e.reason}")


def compat_stream(name: str, messages: list, tools: list | None,
                  tool_choice: str = "auto", model: str = "",
                  temperature: float | None = None):
    """The same chat-completions call the ollama backend makes, with a key.

    Not streamed, and faked as one chunk, for the reason the ollama path is not:
    the tool-call loop wants whole arguments, and a chat window that renders a
    paragraph at a time is not what makes this feel slow — the model is.

    ⚠ NO max_tokens UNLESS ONE IS SET (VIBE_<NAME>_MAX_TOKENS), except for
    OpenAI, which has always sent one. Each provider caps a reply differently
    — some below 16k — and a value over a provider's cap is a 400 on every
    request, where leaving it out gets that provider's own default.
    """
    p = providers.get(name)
    key = _key_or_raise(p.name)
    model = model or providers.model(p.name)
    if not model:
        raise CloudError(f"no {p.label} model chosen — `vibe models {p.name}` "
                         f"lists them, `vibe model {p.name} <id>` picks one")
    from vibe import personas
    body = {
        "model": model,
        "messages": [m for m in messages],
        "stream": False,
        "temperature": (personas.temperature() if temperature is None
                        else temperature),
    }
    cap = cfg.setting(f"VIBE_{p.name.upper()}_MAX_TOKENS")
    if cap.isdigit():
        body["max_tokens"] = int(cap)
    elif p.name == "openai":
        body["max_tokens"] = cfg.MAX_TOKENS
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    req = urllib.request.Request(
        f"{providers.host(p.name)}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=cfg.COMPAT_TIMEOUT) as resp:
            result = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise _http_error(p.label, e)
    except Exception as e:
        raise CloudError(f"{p.label} is not reachable: {e}")

    # ⚠ ONLY A PROVIDER THAT IS KNOWN TO REPORT COST IS BELIEVED ABOUT IT.
    # OpenRouter's usage.cost is USD; a field of the same name from anybody
    # else is something nobody here has read the documentation for.
    raw = result.get("usage") or {}
    reported = raw.get("cost") if p.cost == "reported" else None
    yield _usage_chunk(spend.usage(
        tokens_in=raw.get("prompt_tokens", 0),
        tokens_out=raw.get("completion_tokens", 0),
        cost=reported if isinstance(reported, (int, float)) else None,
        model=result.get("model") or "",
    ))

    choice = (result.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    delta = {}
    if msg.get("content"):
        delta["content"] = msg["content"]
    if msg.get("tool_calls"):
        calls = []
        for i, tc in enumerate(msg["tool_calls"]):
            fn = tc.get("function") or {}
            calls.append({"index": i, "id": tc.get("id") or f"call_{i}",
                          "type": "function",
                          "function": {"name": fn.get("name") or "",
                                       "arguments": fn.get("arguments") or "{}"}})
        delta["tool_calls"] = calls
    yield {"choices": [{"delta": delta,
                        "finish_reason": choice.get("finish_reason")}]}


# ── Claude Code, on the person's own sign-in ────────────────────────────────
#
# `claude -p` answers one prompt and exits. vibe keeps the tool loop: the
# tools go into the system prompt as the same <tool_call> text protocol the
# local model reads, Claude Code's OWN tools are switched off (--tools ""), and
# llm.py's text parser picks the blocks out of the reply. So every tool call
# still passes vibe's confirm gate and syn-confine — Claude Code never touches
# the machine itself.
#
# ⛔ NOTHING OF THE PERSON'S CLAUDE CODE SETUP COMES ALONG. --setting-sources ""
# loads no settings file, so no hooks and no plugins run; --strict-mcp-config
# with no --mcp-config starts no MCP server; the cwd is an empty private
# directory, so no CLAUDE.md is found; --no-session-persistence leaves nothing
# in their session list. Measured: the whole request was the system prompt and
# the message (693 input tokens), with no memory, hook output or skill list.
#
# ⚠ --bare WOULD DO MOST OF THIS AND CANNOT BE USED: it reads only
# ANTHROPIC_API_KEY, never the sign-in, and the sign-in is the reason anybody
# picks this provider.

def _cli_prompt(messages: list, tools: list | None) -> tuple:
    """(system prompt, transcript) for one `claude -p` call."""
    from vibe import synapd_client
    system = ""
    rest = []
    for m in messages:
        if m.get("role") == "system":
            system = m.get("content") or ""
        else:
            rest.append(m)
    if tools:
        system = f"{system}\n\n{synapd_client.tool_protocol_text(tools)}".strip()
    # The plain-transcript form (no template): "User: …", "Assistant: …",
    # "Tool result: …", ending in "Assistant:". The trailing cue is dropped —
    # Claude answers the last user line without it.
    text = synapd_client.flatten_messages(rest, tools, "")
    if text.endswith("Assistant:"):
        text = text[: -len("Assistant:")].rstrip()
    return system, text


def _cli_workdir() -> Path:
    """An empty directory only this user can enter, for `claude -p` to run in."""
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    d = base / f"vibe-claude-{os.getuid()}"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def claude_code_stream(messages: list, tools: list | None, model: str = ""):
    exe = shutil.which(cfg.CLAUDE_CODE_BIN)
    if not exe:
        raise CloudError("Claude Code is not installed — `claude` is not on "
                         "PATH. Install it, sign in with `claude`, then try "
                         "again, or `vibe provider synapd` for the local model")
    system, transcript = _cli_prompt(messages, tools)
    argv = [exe, "-p", "--output-format", "json", "--no-session-persistence",
            "--setting-sources", "", "--tools", "", "--strict-mcp-config"]
    if system:
        argv += ["--system-prompt", system]
    model = model or providers.model("claude_code")
    if model:
        argv += ["--model", model]
    # ⚠ A vibe started from inside a Claude Code session inherits its markers,
    # and the child would take itself for part of that session.
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                        "CLAUDE_CODE_SSE_PORT")}
    try:
        r = subprocess.run(argv, input=transcript, capture_output=True,
                           text=True, timeout=cfg.CLAUDE_CODE_TIMEOUT,
                           cwd=str(_cli_workdir()), env=env)
    except subprocess.TimeoutExpired:
        raise CloudError(f"Claude Code gave no answer in "
                         f"{cfg.CLAUDE_CODE_TIMEOUT} s")
    except OSError as e:
        raise CloudError(f"Claude Code could not start: {e}")

    try:
        data = json.loads(r.stdout)
    except (json.JSONDecodeError, TypeError):
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-3:]
        raise CloudError("Claude Code failed: " + (" / ".join(tail) or
                                                   f"exit {r.returncode}"))

    cost = data.get("total_cost_usd")
    u = data.get("usage") or {}
    cc = u.get("cache_creation") or {}
    cw_1h = cc.get("ephemeral_1h_input_tokens", 0) or 0
    yield _usage_chunk(spend.usage(
        tokens_in=u.get("input_tokens", 0),
        tokens_out=u.get("output_tokens", 0),
        cache_read=u.get("cache_read_input_tokens", 0),
        cache_write=max((u.get("cache_creation_input_tokens", 0) or 0) - cw_1h, 0),
        cache_write_1h=cw_1h,
        cost=cost if isinstance(cost, (int, float)) else None,
        model=next(iter(data.get("modelUsage") or {}), ""),
    ))

    if data.get("is_error"):
        raise CloudError("Claude Code: " + str(data.get("result")
                                               or data.get("subtype") or "error"))
    if data.get("stop_reason") == "refusal":
        yield {"choices": [{"delta": {"content":
                "\n[the model declined this request]\n"},
                "finish_reason": "stop"}]}
        return
    text = data.get("result") or ""
    # Small chunks so the window animates, as the synapd path does.
    for i in range(0, len(text), 40):
        yield {"choices": [{"delta": {"content": text[i:i + 40]},
                            "finish_reason": None}]}


# ── What a provider can be asked for ────────────────────────────────────────

def list_models(name: str) -> list:
    """The provider's live model ids. Raises CloudError with the reason."""
    p = providers.get(name)
    if p is None:
        raise CloudError(f"no such provider: {name}")
    if p.kind == "anthropic":
        client = _anthropic_client()
        return [m.id for m in client.models.list()]
    if p.kind == "cli":
        # Claude Code takes an alias for the newest of each family, or a full
        # model id; it publishes no list of its own.
        return ["fable", "opus", "sonnet", "haiku"]
    if p.kind != "compat":
        raise CloudError(f"{p.label} is local — its models are whatever "
                         f"it has loaded")
    key = _key_or_raise(p.name)
    req = urllib.request.Request(f"{providers.host(p.name)}/models",
                                 headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise _http_error(p.label, e)
    except Exception as e:
        raise CloudError(f"{p.label} is not reachable: {e}")
    ids = []
    for m in body.get("data") or body.get("models") or []:
        mid = m.get("id") if isinstance(m, dict) else None
        if mid:
            # Gemini's OpenAI-style list names them "models/gemini-…"; the
            # chat endpoint takes the bare id.
            ids.append(mid[len("models/"):] if mid.startswith("models/") else mid)
    return sorted(ids)
