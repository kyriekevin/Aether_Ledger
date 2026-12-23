from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import usage_deepseek  # noqa: E402


def line(stamp: str, provider: str, model: str, *, reported: str = "true",
         inp: int = 100, out: int = 50, read: int = 20, write: int = 0) -> str:
    return (
        f'assistant: {stamp} model_usage purpose="kb.topics" operation="" route=api '
        f'provider="{provider}" model="{model}" result=ok usage_reported={reported} '
        f"input_tokens={inp} output_tokens={out} cache_read_input_tokens={read} "
        f"cache_creation_input_tokens={write}\n"
    )


class DeepseekFetchTests(unittest.TestCase):
    def fetch(self, *lines: str, since: date = date(2026, 1, 1)) -> list[dict]:
        with tempfile.TemporaryDirectory() as raw:
            log = Path(raw) / "manager.log"
            log.write_text("".join(lines), encoding="utf-8")
            with patch.object(usage_deepseek, "_day", side_effect=lambda s: date.fromisoformat(s[:10].replace("/", "-"))):
                return usage_deepseek.fetch_daily_since(since, log)

    def test_only_deepseek_launcher_calls_are_counted(self) -> None:
        rows = self.fetch(
            line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash"),
            line("2026/12/02 09:00:01", "launcher.claude", "agy-cli/gemini-4-hydrogen[1m]"),
            "assistant: 2026/12/02 09:00:02 unrelated text\n",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["totalTokens"], 170)
        self.assertEqual(list(rows[0]["models"]), ["deepseek-v4.1-flash"])

    def test_calls_add_up_per_day_and_component(self) -> None:
        rows = self.fetch(
            line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash"),
            line("2026/12/02 10:00:00", "launcher.deepseek", "deepseek-flash", inp=10, out=5, read=1),
            line("2026/12/03 10:00:00", "launcher.deepseek", "deepseek-flash"),
        )
        first = rows[0]["models"]["deepseek-v4.1-flash"]
        self.assertEqual(
            (rows[0]["date"], first["inputTokens"], first["outputTokens"], first["cacheReadTokens"]),
            ("2026-12-02", 110, 55, 21),
        )
        self.assertEqual([row["date"] for row in rows], ["2026-12-02", "2026-12-03"])

    def test_unreported_usage_is_skipped(self) -> None:
        rows = self.fetch(line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash",
                               reported="false", inp=0, out=0, read=0))
        self.assertEqual(rows, [])

    def test_rereading_the_same_log_gives_the_same_totals(self) -> None:
        lines = [line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash")]
        self.assertEqual(self.fetch(*lines), self.fetch(*lines))

    def test_usage_is_priced_at_the_official_rate(self) -> None:
        row = self.fetch(line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash",
                              inp=1_000_000, out=1_000_000, read=1_000_000))[0]
        self.assertEqual(row["costSource"], "official")
        self.assertAlmostEqual(row["totalCost"], 0.3 + 1.2 + 0.006)

    def test_non_public_model_names_are_bucketed_as_unknown(self) -> None:
        rows = self.fetch(
            line("2026/12/02 09:00:00", "launcher.deepseek", "corp-gateway.internal/secret-model"),
            line("2026/12/02 09:00:01", "launcher.deepseek", "deepseek-flash"),
        )
        self.assertEqual(set(rows[0]["models"]), {"unknown", "deepseek-v4.1-flash"})
        self.assertEqual(rows[0]["totalTokens"], 340)

    def test_a_missing_log_reads_as_empty(self) -> None:
        self.assertEqual(usage_deepseek.fetch_daily_since(date(2026, 1, 1), Path("/nonexistent/log")), [])

    def test_days_before_since_are_dropped(self) -> None:
        rows = self.fetch(line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash"),
                          since=date(2026, 12, 3))
        self.assertEqual(rows, [])

    def test_rotated_sibling_logs_are_included_in_totals(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "manager.log.2").write_text(
                line("2026/12/02 08:00:00", "launcher.deepseek", "deepseek-flash", inp=100, out=50, read=0),
                encoding="utf-8",
            )
            (root / "manager.log.1").write_text(
                line("2026/12/02 09:00:00", "launcher.deepseek", "deepseek-flash", inp=200, out=50, read=0),
                encoding="utf-8",
            )
            log = root / "manager.log"
            log.write_text(
                line("2026/12/02 10:00:00", "launcher.deepseek", "deepseek-flash", inp=300, out=50, read=0),
                encoding="utf-8",
            )
            # Non-numeric and non-ASCII digit siblings must be ignored.
            (root / "manager.log.bak").write_text(
                line("2026/12/02 11:00:00", "launcher.deepseek", "deepseek-flash", inp=9999, out=0, read=0),
                encoding="utf-8",
            )
            (root / "manager.log.²").write_text(
                line("2026/12/02 11:01:00", "launcher.deepseek", "deepseek-flash", inp=9999, out=0, read=0),
                encoding="utf-8",
            )
            # A symlinked rotation pointing at the active log must not double-count.
            (root / "manager.log.3").symlink_to(log)
            with patch.object(usage_deepseek, "_day", side_effect=lambda s: date.fromisoformat(s[:10].replace("/", "-"))):
                rows = usage_deepseek.fetch_daily_since(date(2026, 1, 1), log)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["totalTokens"], 750)
        self.assertEqual(rows[0]["models"]["deepseek-v4.1-flash"]["inputTokens"], 600)


if __name__ == "__main__":
    unittest.main()
