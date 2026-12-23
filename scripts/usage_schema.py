"""Shared public store names, model aliases, and token vocabulary."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_REPO_DIR = Path(__file__).resolve().parents[1]

EPOCH = date(2024, 1, 1)

AGENT_STORES = {
    "antigravity": "antigravity.json",
    "claude": "claude.json",
    "codex": "codex.json",
    "deepseek": "deepseek.json",
    "traex": "traex.json",
}

# Multica collection is retired. Historical codex-multica.json stores stay
# tracked and still feed the dashboard, but no writer updates them.
HISTORICAL_STORES = {"codex-multica": "codex-multica.json"}
ALL_STORES = {**AGENT_STORES, **HISTORICAL_STORES}

# Stores of sources that are no longer collected. A writer deletes its own copy,
# so one an older writer recreated on a day branch is removed on the next run.
RETIRED_STORES = ("dsh.json", "dsh-multica.json", "opencode.json")

_ALIAS_PREFIXES = (
    ("openrouter-3o", "claude-opus-4-8"),
    ("openrouter-2o", "claude-opus-4-7"),
    ("openrouter-1o", "claude-opus-4-6"),
)

_MODEL_ALIASES = {
    "deepseek-flash": "deepseek-v4.1-flash",
    "gemini-3.1-pro": "gemini-3.1-pro-preview",
    "gemini-3-flash": "gemini-3-flash-preview",
}

_PUBLIC_MODEL_PREFIXES = (
    "claude-",
    "deepseek-",
    "gemini-",
    "gpt-",
    "kimi-",
    "minimax-",
    "openrouter-",
)


def _normalise_model(name: str) -> str:
    """Lowercase a session model name and resolve known opaque aliases.

    Lowercasing alone lets ccusage's case-sensitive lookup price every real-name
    model (GPT-5.x, Gemini, DeepSeek). Aliases in _ALIAS_PREFIXES carry no vendor
    root for the substring match to catch, so they are additionally rewritten to
    the real slug they front before the (already lowercased) name is returned.
    """
    lowered = name.lower()
    if "/" in lowered:
        route, _, rest = lowered.partition("/")
        tail = lowered.rsplit("/", 1)[-1]
        if tail.startswith(_PUBLIC_MODEL_PREFIXES):
            lowered = tail
        elif route in {"traex", "traex-cn", "traex-sg"} and rest:
            lowered = rest
    if lowered.startswith("gemini-4-"):
        for suffix in ("-high", "-medium", "-low"):
            if lowered.endswith(suffix):
                lowered = lowered[: -len(suffix)]
                break
    for prefix, real in _ALIAS_PREFIXES:
        if lowered.startswith(prefix):
            return real
    return _MODEL_ALIASES.get(lowered, lowered)


def _token_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


SHANGHAI = ZoneInfo("Asia/Shanghai")
