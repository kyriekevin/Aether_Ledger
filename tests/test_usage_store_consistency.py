from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import usage_store


REPO_ROOT = Path(__file__).resolve().parents[1]
MODEL_TOKEN_KEYS = (
    "inputTokens", "outputTokens", "cacheReadTokens",
    "cacheCreationTokens", "totalTokens",
)


class DuplicateModelRowTests(unittest.TestCase):
    def test_a_day_has_no_two_models_with_identical_token_components(self):
        for path in sorted((REPO_ROOT / "data").glob("*/*.json")):
            store = json.loads(path.read_text(encoding="utf-8"))
            for day, entry in store.items():
                seen: dict[tuple[int, ...], str] = {}
                for name, payload in entry.get("models", {}).items():
                    if not isinstance(payload, dict):
                        continue
                    signature = tuple(payload.get(key, 0) for key in MODEL_TOKEN_KEYS)
                    if not any(signature):
                        continue
                    self.assertNotIn(
                        signature, seen,
                        f"{path.relative_to(REPO_ROOT)}: {day}: {name} duplicates {seen.get(signature)}",
                    )
                    seen[signature] = name


class RoutedAliasMergeTests(unittest.TestCase):
    def day(self, model: str) -> list[dict]:
        tokens = {"inputTokens": 70, "outputTokens": 10, "cacheReadTokens": 20,
                  "cacheCreationTokens": 0, "totalTokens": 100}
        return [{"date": "2026-07-12", "totalTokens": 100, "totalCost": 1.0,
                 "models": {model: tokens}, "costSource": "official"}]

    def test_a_reobserved_alias_does_not_duplicate_a_stored_row(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "codex.json"
            usage_store.merge_with_cumulative(self.day("gpt-5.5"), path)
            usage_store.merge_with_cumulative(self.day("gpt-5.4"), path)
            day = json.loads(path.read_text())["2026-07-12"]
            self.assertEqual(list(day["models"]), ["gpt-5.5"])
            self.assertEqual(day["totalTokens"], 100)


class CostCoverageTests(unittest.TestCase):
    def test_combined_model_history_does_not_claim_a_fully_priced_observation(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "codex.json"
            for tokens, cost, models in [
                (100, 1.0, {"model-a": {"totalTokens": 100}}),
                (120, 2.4, {"model-b": {"totalTokens": 120}}),
            ]:
                usage_store.merge_with_cumulative([{
                    "date": "2026-09-07", "totalTokens": tokens, "totalCost": cost,
                    "models": models, "costSource": "official",
                }], path)
            stored = json.loads(path.read_text())["2026-09-07"]
            self.assertEqual(stored["totalTokens"], 220)
            self.assertEqual(stored["totalCost"], 2.4)
            self.assertEqual(stored["costSource"], "unpriced")
            # A later complete read can repair the cost at the same token total.
            usage_store.merge_with_cumulative([{
                "date": "2026-09-07", "totalTokens": 220, "totalCost": 3.4,
                "models": stored["models"], "costSource": "official",
            }], path)
            self.assertEqual(json.loads(path.read_text())["2026-09-07"]["totalCost"], 3.4)
            self.assertEqual(json.loads(path.read_text())["2026-09-07"]["costSource"], "official")
