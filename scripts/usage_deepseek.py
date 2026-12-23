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
    name = usage_schema._normalise_model(raw)
    return name if _PUBLIC_MODEL.match(name) else "unknown"


def _log_segments(path: Path) -> list[Path]:
    """Return rotated numeric siblings (oldest first) followed by *path* itself."""
    rotated: list[tuple[int, Path]] = []
    prefix = f"{path.name}."
    if path.parent.is_dir():
        for sibling in path.parent.iterdir():
            if not sibling.is_file() or not sibling.name.startswith(prefix):
                continue
            suffix = sibling.name[len(prefix):]
            if suffix.isascii() and suffix.isdigit():
                rotated.append((int(suffix), sibling))
    ordered = [item for _, item in sorted(rotated, reverse=True)]
    if path.is_file():
        ordered.append(path)
    segments: list[Path] = []
    seen_inodes: set[tuple[int, int]] = set()
    for candidate in ordered:
        try:
            stat = candidate.stat()
        except FileNotFoundError:
            continue
        inode = (stat.st_dev, stat.st_ino)
        if inode in seen_inodes:
            continue
        seen_inodes.add(inode)
        segments.append(candidate)
    return segments


def _day(stamp: str) -> date:
    """Persona stamps lines in the machine's local time; the ledger counts in Shanghai."""
    local = datetime.strptime(stamp, "%Y/%m/%d %H:%M:%S").astimezone()
    return local.astimezone(usage_schema.SHANGHAI).date()


def fetch_daily_since(since: date, log: Path | None = None) -> list[dict]:
    """Per-day DeepSeek usage reconstructed from the log and any rotated siblings.

    All segments are re-read in full on every run, so a day's total is a pure
    function of the logs; the cumulative store keeps the larger value if older
    rotations are deleted. Calls whose usage Persona could not report carry no
    token counts and are skipped.
    """
    path = MANAGER_LOG if log is None else log
    segments = _log_segments(path)
    if not segments:
        return []
    pricing = load_pricing()
    days: dict[date, dict[str, dict[str, int]]] = defaultdict(dict)
    for segment in segments:
        try:
            handle = segment.open(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        with handle:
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
