"""Collect Antigravity usage through ccusage's own Antigravity adapter."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date, datetime
from pathlib import Path

import usage_schema
from pricing import (
    active_rate, ccusage_config_file, load_pricing, standard_cost,
)
from usage_ccusage import CCUSAGE_RUNNER, CCUSAGE_TIMEOUT_SECONDS

CCUSAGE_ANTIGRAVITY_CMD = [
    *CCUSAGE_RUNNER, "antigravity", "daily", "--json",
    "--timezone", "Asia/Shanghai",
]

# ccusage's adapter reads the conversation SQLite files, which identify a model
# by an internal placeholder until upstream adds it to its table. The pinned
# revision (20.0.35) predates Gemini 4, so these ids are mapped here; ccusage
# 20.1.2 resolves the same ids itself. Delete an entry once the pin moves past it.
PLACEHOLDER_MODELS = {
    "model_placeholder_m525": "gemini-4-hydrogen",
}

TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheCreationTokens", "cacheReadTokens")

# The same roots ccusage scans by default. They are resolved here only to drop
# roots that hold a copy of another root's conversations: account switchers and
# backup tools duplicate `conversations/*.db`, and ccusage dedupes paths, not
# conversation ids, so a copy would be counted twice.
DEFAULT_ROOTS = (
    Path.home() / ".gemini" / "antigravity",
    Path.home() / ".gemini" / "antigravity-cli",
    Path.home() / ".gemini" / "antigravity-ide",
    Path.home() / ".gemini" / "antigravity-backup",
    Path.home() / ".gemini" / "antigravity-acp",
    Path.home() / ".config" / "antigravity",
)


def unique_roots(roots=DEFAULT_ROOTS) -> list[Path]:
    """Drop roots whose conversation files overlap an already accepted root.

    A partial copy is skipped whole rather than merged: ccusage cannot be told to
    read some of a root's files, so keeping it would count the overlap twice.
    """
    accepted: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        conversations = root / "conversations"
        directory = conversations if conversations.is_dir() else root
        if not directory.is_dir():
            continue
        names = {path.name for path in directory.glob("*.db")}
        if not names or names & seen:
            continue
        accepted.append(root)
        seen |= names
    return accepted


def _model_name(raw: object) -> str:
    name = str(raw or "unknown")
    return PLACEHOLDER_MODELS.get(name) or usage_schema._normalise_model(name)


def fetch_daily_since(since: date) -> list[dict]:
    """Per-day Antigravity usage from ccusage's SQLite-backed adapter.

    ccusage reads both the Cortex step metadata and the generator metadata, so it
    sees subagent and summary calls that the per-conversation transcript omits.
    Its own cost is ignored: the pinned revision cannot price Gemini 4, and the
    adapter reports no speed or long-context tier, so the standard official rate
    is the applicable one.
    """
    config_day = datetime.now(usage_schema.SHANGHAI).date()
    pricing = load_pricing()
    roots = unique_roots()
    if not roots:
        return []
    env = {**os.environ, "ANTIGRAVITY_DATA_DIR": ",".join(str(root) for root in roots)}
    with ccusage_config_file(config_day) as config_path:
        out = subprocess.run(
            CCUSAGE_ANTIGRAVITY_CMD + [
                "--offline", "--config", str(config_path),
                "--since", since.strftime("%Y%m%d"),
            ],
            capture_output=True, text=True, check=True,
            timeout=CCUSAGE_TIMEOUT_SECONDS, env=env,
        )
    raw_rows = json.loads(out.stdout).get("daily", [])

    daily: list[dict] = []
    for row in raw_rows:
        day = date.fromisoformat(row["date"])
        models: dict[str, dict] = {}
        cost = 0.0
        fully_priced = True
        for breakdown in row.get("modelBreakdowns", []):
            model = _model_name(breakdown.get("modelName"))
            tokens = {
                name: usage_schema._token_value(breakdown.get(name, 0))
                for name in TOKEN_FIELDS
            }
            model_tokens = sum(tokens.values())
            if not model_tokens:
                continue
            bucket = models.setdefault(model, {"totalTokens": 0, **{k: 0 for k in TOKEN_FIELDS}})
            bucket["totalTokens"] += model_tokens
            for name, value in tokens.items():
                bucket[name] += value
            if active_rate(model, day, pricing) is None:
                fully_priced = False
            cost += standard_cost(model, day, tokens, pricing)
        if not models:
            continue
        # ccusage's row total can exceed the per-model sum when an event has no
        # resolvable model; the row total is its own authoritative aggregate.
        total_tokens = int(row.get("totalTokens") or sum(
            model["totalTokens"] for model in models.values()
        ))
        daily.append({
            "date": row["date"],
            "totalTokens": total_tokens,
            "totalCost": cost,
            "models": models,
            "costSource": "official" if fully_priced else "unpriced",
        })
    return daily
