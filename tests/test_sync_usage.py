from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_usage
import usage_antigravity
import usage_deepseek
import usage_ccusage
import usage_git
import usage_schema


def row(tokens):
    return [{"date": "2026-09-07", "totalTokens": tokens, "totalCost": 0,
             "models": {"gpt-5.5": {"totalTokens": tokens}}, "costSource": "unpriced"}]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(usage_schema, "DATA_REPO_DIR", self.root))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.unified = self.stack.enter_context(patch.object(
            usage_ccusage, "fetch_daily_since", return_value=(row(11), row(22))))
        self.antigravity = self.stack.enter_context(patch.object(
            usage_antigravity, "fetch_daily_since", return_value=row(33)))
        self.deepseek = self.stack.enter_context(patch.object(
            usage_deepseek, "fetch_daily_since", return_value=row(44)))
        self.traex = self.stack.enter_context(patch.object(
            usage_ccusage, "fetch_codex_home_daily", return_value=row(55)))
        self.stack.enter_context(patch.object(usage_git, "_current_branch", return_value="usage/2026-09-07"))
        self.stack.enter_context(patch.object(usage_git, "prepare_daily_branch", return_value=True))
        self.stack.enter_context(patch.object(usage_git, "git_catch_up", return_value=True))
        self.push = self.stack.enter_context(patch.object(usage_git, "git_push"))

    def stored(self, name):
        path = self.root / "data/work" / usage_schema.AGENT_STORES[name]
        return json.loads(path.read_text())


    def test_each_reader_reaches_its_own_store(self):
        self.assertEqual(sync_usage._sync("data/work", no_push=True), 0)
        for name, tokens in {"antigravity": 33, "claude": 11, "codex": 22, "deepseek": 44, "traex": 55}.items():
            self.assertEqual(self.stored(name)["2026-09-07"]["totalTokens"], tokens)
        self.push.assert_not_called()

    def test_retired_stores_are_removed_from_the_machine_directory(self):
        machine_dir = self.root / "data/work"
        machine_dir.mkdir(parents=True)
        for filename in usage_schema.RETIRED_STORES:
            (machine_dir / filename).write_text("{}")
        self.assertEqual(sync_usage._sync("data/work", no_push=True), 0)
        self.assertEqual(
            {p.name for p in machine_dir.iterdir()},
            set(usage_schema.AGENT_STORES.values()),
        )

    def test_historical_multica_store_is_not_touched(self):
        machine_dir = self.root / "data/work"
        machine_dir.mkdir(parents=True)
        history = machine_dir / "codex-multica.json"
        history.write_text('{"2026-09-07": {"totalTokens": 7}}\n')
        before = history.read_text()

        self.assertEqual(sync_usage._sync("data/work", no_push=True), 0)
        self.assertEqual(history.read_text(), before)

    def test_old_schedule_flags_still_publish_only_token_stores(self):
        with patch.object(sys, "argv", ["sync_usage.py", "--include-statistics", "--include-multica-tasks"]), \
                patch.object(usage_git, "resolve_machine", return_value="data/work"), \
                patch.object(usage_git, "repo_git_lock") as lock:
            lock.return_value.__enter__.return_value = True
            self.assertEqual(sync_usage.main(), 0)
        self.push.assert_called_once_with("data/work")
        self.assertEqual(
            {p.name for p in (self.root / "data/work").iterdir()},
            set(usage_schema.AGENT_STORES.values()),
        )

    def test_failed_source_keeps_history_and_other_sources_publish(self):
        sync_usage._sync("data/work", no_push=True)
        self.traex.side_effect = OSError("private path must not enter diagnostics")
        self.unified.return_value = (row(12), row(23))
        self.assertEqual(sync_usage._sync("data/work", no_push=False), 1)
        self.assertEqual(self.stored("traex")["2026-09-07"]["totalTokens"], 55)
        self.assertEqual(self.stored("codex")["2026-09-07"]["totalTokens"], 23)
        self.push.assert_called_once_with("data/work")


    def test_failed_read_refuses_reconciliation_before_writing(self):
        sync_usage._sync("data/work", no_push=True)
        before = self.stored("codex")
        self.traex.side_effect = OSError()
        self.unified.return_value = (row(1), row(2))
        self.assertEqual(sync_usage._sync("data/work", no_push=True,
                                         reconcile_since=date(2026, 9, 7)), 1)
        self.assertEqual(self.stored("codex"), before)


    def test_failure_diagnostics_do_not_expose_paths_or_commands(self):
        output = io.StringIO()
        self.traex.side_effect = ValueError("secret-session-name")
        with redirect_stderr(output):
            sync_usage.collect_usage(date(2026, 9, 7))
        self.assertIn("traex: status=failed", output.getvalue())
        self.assertNotIn("secret-session-name", output.getvalue())
