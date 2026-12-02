"""Collect DeepSeek API usage that Persona records in its manager log.

Persona writes one ``model_usage`` line per model call. Only calls routed to the
DeepSeek launcher are read: calls through the Claude launcher already reach the
Claude store through Claude Code's own session files, so reading them here would
count them twice. No prompt, session, or path data leaves the log: each line is
reduced to a day, a model, and token counts.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import usage_schema
from pricing import active_rate, load_pricing, standard_cost

MANAGER_LOG = Path.home() / ".persona" / "managers" / "assistant" / "manager.log"
PROVIDER = "launcher.deepseek"
TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheCreationTokens", "cacheReadTokens")

# Persona names the model by its official API name; the price table keys it by
# the versioned slug.
MODEL_ALIASES = {"deepseek-flash": "deepseek-v4.1-flash"}

_LINE = re.compile(
    r"^\S+ (?P<stamp>\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) model_usage "
    r'.*? provider="(?P<provider>[^"]*)" model="(?P<model>[^"]*)" '
    r"result=\S+ usage_reported=(?P<reported>\w+) "
    r"input_tokens=(?P<input>\d+) output_tokens=(?P<output>\d+) "
    r"cache_read_input_tokens=(?P<read>\d+) cache_creation_input_tokens=(?P<write>\d+)"
)


# Only public DeepSeek model slugs may become store keys: a gateway behind the
# launcher could report an internal identifier, and the store is published.
_PUBLIC_MODEL = re.compile(r"^deepseek-[a-z0-9][a-z0-9.\-]*$")


def _model_name(raw: str) -> str:
    lowered = raw.lower()
    name = usage_schema._normalise_model(MODEL_ALIASES.get(lowered, lowered))
    return name if _PUBLIC_MODEL.match(name) else "unknown"


def _day(stamp: str) -> date:
    """Persona stamps lines in the machine's local time; the ledger counts in Shanghai."""
    local = datetime.strptime(stamp, "%Y/%m/%d %H:%M:%S").astimezone()
    return local.astimezone(usage_schema.SHANGHAI).date()


def fetch_daily_since(since: date, log: Path | None = None) -> list[dict]:
    """Per-day DeepSeek usage reconstructed from the whole log.

    The log is re-read in full on every run, so a day's total is a pure function
    of the log; the cumulative store keeps the larger value if the log is ever cut.
    Calls whose usage Persona could not report carry no token counts and are skipped.
    """
    path = MANAGER_LOG if log is None else log
    if not path.is_file():
        return []
    pricing = load_pricing()
    days: dict[date, dict[str, dict[str, int]]] = defaultdict(dict)
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if "model_usage" not in line:
                continue
            match = _LINE.match(line)
            if not match or match["provider"] != PROVIDER or match["reported"] != "true":
                continue
            day = _day(match["stamp"])
            if day < since:
                continue
            bucket = days[day].setdefault(
                _model_name(match["model"]), {name: 0 for name in TOKEN_FIELDS},
            )
            bucket["inputTokens"] += int(match["input"])
            bucket["outputTokens"] += int(match["output"])
            bucket["cacheReadTokens"] += int(match["read"])
            bucket["cacheCreationTokens"] += int(match["write"])

    daily: list[dict] = []
    for day in sorted(days):
        models: dict[str, dict] = {}
        cost = 0.0
        fully_priced = True
        for model, tokens in days[day].items():
            total = sum(tokens.values())
            if not total:
                continue
            models[model] = {"totalTokens": total, **tokens}
            if active_rate(model, day, pricing) is None:
                fully_priced = False
            cost += standard_cost(model, day, tokens, pricing)
        if not models:
            continue
        daily.append({
            "date": day.isoformat(),
            "totalTokens": sum(model["totalTokens"] for model in models.values()),
            "totalCost": cost,
            "models": models,
            "costSource": "official" if fully_priced else "unpriced",
        })
    return daily
