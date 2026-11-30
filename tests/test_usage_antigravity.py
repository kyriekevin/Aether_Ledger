from __future__ import annotations

import json
import subprocess
import tempfile
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import usage_antigravity  # noqa: E402


class AntigravityFetchTests(unittest.TestCase):
    def fetch(self, daily: list[dict]) -> list[dict]:
        completed = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"daily": daily}), stderr="",
        )
        with patch.object(usage_antigravity.subprocess, "run", return_value=completed), \
                patch.object(usage_antigravity, "unique_roots", return_value=[Path("/tmp/ag")]):
            return usage_antigravity.fetch_daily_since(date(2026, 1, 1))

    def test_a_copied_conversation_directory_is_scanned_once(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            live = root / "antigravity"
            backup = root / "antigravity-backup"
            for directory in (live, backup):
                conversations = directory / "conversations"
                conversations.mkdir(parents=True)
                (conversations / "cascade.db").write_bytes(b"")
            extra = root / "antigravity-ide"
            (extra / "conversations").mkdir(parents=True)
            (extra / "conversations" / "other.db").write_bytes(b"")

            self.assertEqual(
                usage_antigravity.unique_roots((live, backup, extra)),
                [live, extra],
            )

    def test_a_partially_copied_directory_is_skipped_whole(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            live = root / "antigravity"
            partial = root / "antigravity-backup"
            (live / "conversations").mkdir(parents=True)
            (live / "conversations" / "shared.db").write_bytes(b"")
            (partial / "conversations").mkdir(parents=True)
            (partial / "conversations" / "shared.db").write_bytes(b"")
            (partial / "conversations" / "extra.db").write_bytes(b"")

            self.assertEqual(usage_antigravity.unique_roots((live, partial)), [live])

    def test_no_conversations_means_no_ccusage_call(self) -> None:
        with tempfile.TemporaryDirectory() as raw, \
                patch.object(usage_antigravity, "unique_roots", return_value=[]), \
                patch.object(usage_antigravity.subprocess, "run") as run:
            self.assertEqual(usage_antigravity.fetch_daily_since(date(2026, 1, 1)), [])
        run.assert_not_called()

    def test_gemini_4_usage_is_priced_at_the_official_rate(self) -> None:
        out = self.fetch([{
            "date": "2026-11-30",
            "totalTokens": 3_000_000,
            "modelBreakdowns": [{
                "modelName": "gemini-4-hydrogen",
                "inputTokens": 1_000_000,
                "outputTokens": 100_000,
                "cacheReadTokens": 1_900_000,
                "cacheCreationTokens": 0,
            }],
        }])
        self.assertEqual(list(out[0]["models"]), ["gemini-4-hydrogen"])
        self.assertEqual(out[0]["costSource"], "official")
        # 1M input at $1.50, 100K output at $7.50, 1.9M cache read at $0.075.
        self.assertAlmostEqual(out[0]["totalCost"], 1.5 + 0.75 + 0.1425)

    def test_effort_suffixes_normalise_to_the_priced_base_model(self) -> None:
        out = self.fetch([{
            "date": "2026-11-30",
            "modelBreakdowns": [{
                "modelName": "gemini-4-hydrogen-high",
                "inputTokens": 1_000_000,
            }],
        }])
        self.assertEqual(list(out[0]["models"]), ["gemini-4-hydrogen"])
        self.assertEqual(out[0]["costSource"], "official")

    def test_an_unmapped_placeholder_stays_visible_and_unpriced(self) -> None:
        out = self.fetch([{
            "date": "2026-11-30",
            "modelBreakdowns": [{
                "modelName": "model_placeholder_m999",
                "inputTokens": 10,
                "outputTokens": 1,
            }],
        }])
        self.assertEqual(list(out[0]["models"]), ["model_placeholder_m999"])
        self.assertEqual(out[0]["costSource"], "unpriced")
        self.assertEqual(out[0]["totalCost"], 0.0)

    def test_the_row_total_wins_when_a_model_cannot_be_resolved(self) -> None:
        out = self.fetch([{
            "date": "2026-11-30",
            "totalTokens": 500,
            "modelBreakdowns": [{
                "modelName": "claude-opus-4-6",
                "inputTokens": 400,
                "outputTokens": 0,
            }],
        }])
        self.assertEqual(out[0]["totalTokens"], 500)
        self.assertEqual(out[0]["models"]["claude-opus-4-6"]["totalTokens"], 400)

    def test_a_day_without_breakdowns_is_skipped(self) -> None:
        self.assertEqual(self.fetch([{"date": "2026-11-30", "modelBreakdowns": []}]), [])


if __name__ == "__main__":
    unittest.main()
