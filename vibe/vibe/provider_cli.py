"""The command-line half of choosing a model and paying for it:
`vibe provider`, `vibe model`, `vibe models` and `vibe spend`.

⛔ THE WINDOW RUNS THESE SAME FUNCTIONS. `/spend` and `/model` in the chat
window go through serve.py to here with stdout captured, so these print plain
lines (no rich markup) and say what went wrong on stdout too — a message on
stderr would never reach the window.

SynapseOS Project
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import vibe.config as cfg
from vibe import providers, spend


def _key_state(p: providers.Provider) -> str:
    if p.kind == "local":
        return "local"
    if p.kind == "cli":
        return "your Claude Code sign-in"
    from vibe import secrets
    w = secrets.where(p.name)
    return "no key" if w == "not set" else f"key: {w}"


def verb_provider(argv: list[str]) -> int:
    """`vibe provider` lists them; `vibe provider <name>` picks one.

    Written to the launcher's own env file rather than into config.py: the
    package's config is read-only at runtime, and a setting that needs root to
    change is not a setting."""
    if not argv:
        for p in providers.PROVIDERS.values():
            mark = "*" if p.name == cfg.BACKEND else " "
            model = providers.model(p.name) or ("(Claude Code's default)"
                                                if p.kind == "cli" else "")
            print(f"{mark} {p.name:<12} {p.label:<36} {_key_state(p):<26} {model}")
            if p.note:
                print(f"    {'':<12} {p.note}")
        print("\n  vibe provider <name>  picks one; it applies to the next `vibe`")
        return 0
    name = providers.resolve(argv[0])
    if not name:
        print(f"no such backend: {argv[0]} (try {', '.join(providers.NAMES)})")
        return 1
    err = cfg.env_set("VIBE_BACKEND", name)
    if err:
        print(err)
        return 1
    p = providers.get(name)
    print(f"backend is {name} — it applies to the next `vibe`")
    if p.note:
        print(p.note)
    if p.key_env:
        from vibe import secrets
        if secrets.where(name) == "not set":
            print(f"there is no {p.label} key yet: `vibe key {name}` stores one")
    return 0


def verb_model(argv: list[str]) -> int:
    """Which model a provider is asked for.

        vibe model                        the current backend's
        vibe model <provider>             that provider's
        vibe model <provider> <id>        set it
        vibe model <provider> --default   back to the shipped default
    """
    name = cfg.BACKEND
    if argv and providers.resolve(argv[0]):
        name = providers.resolve(argv[0])
        argv = argv[1:]
    p = providers.get(name)
    if p is None:
        print(f"the backend is {name}, which vibe does not know")
        return 1
    if p.kind == "local":
        print(f"{p.label} is local — its model is whatever it has loaded "
              f"(synapd: `syn-model`, ollama: `ollama pull`)")
        return 0 if not argv else 1
    key = f"VIBE_{p.name.upper()}_MODEL"
    if not argv:
        cur = providers.model(p.name)
        print(f"{p.name}: {cur or '(Claude Code chooses)'}"
              + ("" if cur != p.model else "  (the default)"))
        return 0
    if argv[0] in ("--default", "default", "--reset"):
        err = cfg.env_set(key, "")
        if err:
            print(err)
            return 1
        print(f"{p.name}: back to {p.model or 'its own default'}")
        return 0
    mid = argv[0]
    if not providers.model_ok(mid):
        print(f"not a model id vibe can store: {mid}")
        return 1
    err = cfg.env_set(key, mid)
    if err:
        print(err)
        return 1
    print(f"{p.name} will be asked for {mid}")
    return 0


def verb_models(argv: list[str]) -> int:
    """`vibe models [provider]` — the provider's live list, asked just now."""
    from vibe import cloud
    name = providers.resolve(argv[0]) if argv else cfg.BACKEND
    if not name:
        print(f"no such provider: {argv[0]}")
        return 1
    try:
        ids = cloud.list_models(name)
    except cloud.CloudError as e:
        print(str(e))
        return 1
    cur = providers.model(name)
    for mid in ids:
        print(("* " if mid == cur else "  ") + mid)
    if not ids:
        print("(the provider listed none)")
    return 0


def _usd(v) -> str:
    return "unpriced" if v is None else f"${v:.4f}" if v < 0.01 else f"${v:.2f}"


def verb_spend(argv: list[str]) -> int:
    """What the paid backends have cost, and the limits on it.

        vibe spend                                today, by provider and model
        vibe spend log [n]                        the last n requests
        vibe spend limit                          the two limits
        vibe spend limit job|day <usd|off>        set one
        vibe spend price                          the prices you have set
        vibe spend price <provider> <model> <in> <out>
                                                  USD per million tokens
    """
    sub = argv[0] if argv else ""
    if sub in ("", "today"):
        rows = spend.by_provider()
        if not rows:
            print("nothing paid for today")
        for prov, model, n, tokens, usd in rows:
            print(f"  {prov:<12} {model or '-':<34} {n:>4} req "
                  f"{tokens or 0:>10,} tok  {_usd(usd)}")
        today, unpriced = spend.day_total()
        job_cap, day_cap = spend.limits()
        print(f"\n  today   ${today:.2f}"
              + (f" of ${day_cap:.2f}" if day_cap else " (no daily limit)"))
        print(f"  month   ${spend.month_total():.2f}")
        print(f"  per job " + (f"${job_cap:.2f}" if job_cap else "no limit"))
        if unpriced:
            print(f"\n  {unpriced:,} tokens today have no price, so they are not "
                  f"in the totals or the limits. `vibe spend price <provider> "
                  f"<model> <in> <out>` sets one (USD per million tokens).")
        if any(r[0] == "claude_code" for r in rows):
            print(f"\n  claude_code: {providers.get('claude_code').note}")
        return 0

    if sub == "log":
        n = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 20
        for at, prov, model, tin, tout, usd, basis in spend.recent(n):
            print(f"  {at}  {prov:<12} {model or '-':<30} "
                  f"{tin:>8,} in {tout:>7,} out  {_usd(usd)}"
                  + (f"  ({basis})" if basis else ""))
        return 0

    if sub == "limit":
        if len(argv) == 1:
            job_cap, day_cap = spend.limits()
            print(f"  per job  {'$%.2f' % job_cap if job_cap else 'off'}")
            print(f"  per day  {'$%.2f' % day_cap if day_cap else 'off'}")
            print(f"\n  claude_code: {providers.get('claude_code').note}")
            return 0
        if len(argv) != 3:
            print("vibe spend limit job|day <usd|off>")
            return 1
        err = spend.set_limit(argv[1], argv[2])
        if err:
            print(err)
            return 1
        job_cap, day_cap = spend.limits()
        cap = job_cap if argv[1] == "job" else day_cap
        print(f"  per {argv[1]}: {'$%.2f' % cap if cap else 'off'}")
        return 0

    if sub == "price":
        if len(argv) == 1:
            table = spend.user_prices()
            for (p, m), (i, o) in sorted(table.items()):
                print(f"  {p:<12} {m:<34} ${i:g} in  ${o:g} out  per million")
            if not table:
                print("  no prices set")
            print("\n  Anthropic's own prices are built in; OpenRouter and "
                  "Claude Code report each request's cost themselves.")
            return 0
        if len(argv) != 5:
            print("vibe spend price <provider> <model> <in> <out>  "
                  "(USD per million tokens)")
            return 1
        try:
            pin, pout = float(argv[3].lstrip("$")), float(argv[4].lstrip("$"))
        except ValueError:
            print("the two prices are numbers: USD per million tokens")
            return 1
        err = spend.set_price(argv[1], argv[2], pin, pout)
        if err:
            print(err)
            return 1
        print(f"  {providers.resolve(argv[1])} {argv[2]}: ${pin:g} in, "
              f"${pout:g} out per million tokens")
        return 0

    print(verb_spend.__doc__.split("\n\n", 1)[1].rstrip())
    return 1
