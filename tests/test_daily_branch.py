from __future__ import annotations

import fcntl
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import usage_ccusage
import usage_git
import usage_schema
import sync_usage  # noqa: E402
import squash_usage_branch  # noqa: E402


def result(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


WORKTREE_LIST_WITHOUT_MAIN = (
    "worktree /writer\n"
    "HEAD 1111111111111111111111111111111111111111\n"
    "branch refs/heads/usage/2026-08-03\n\n"
)

WORKTREE_LIST_WITH_MAIN = WORKTREE_LIST_WITHOUT_MAIN + (
    "worktree /checkout\n"
    "HEAD 2222222222222222222222222222222222222222\n"
    "branch refs/heads/main\n\n"
)


class DailyBranchTests(unittest.TestCase):
    def test_defers_usage_fetch_after_switching_to_a_new_code_snapshot(self) -> None:
        with (
            patch.object(usage_git, "prepare_daily_branch", return_value=True),
            patch.object(
                usage_git,
                "_current_branch",
                side_effect=["usage/2026-08-09", "usage/2026-08-10"],
            ),
            patch.object(
                usage_ccusage,
                "fetch_daily_since",
                side_effect=AssertionError("old process must not fetch on the new branch"),
            ),
        ):
            self.assertEqual(sync_usage._sync("data/work", no_push=False), 0)

    @patch.object(sync_usage.subprocess, "run", return_value=result())
    def test_automated_commit_overrides_host_git_identity(self, run) -> None:
        with patch.dict(
            usage_git.os.environ,
            {
                "GIT_AUTHOR_NAME": "Private Author",
                "GIT_AUTHOR_EMAIL": "author@company.example",
                "GIT_COMMITTER_NAME": "Private Committer",
                "GIT_COMMITTER_EMAIL": "committer@company.example",
            },
        ):
            usage_git.git_commit("chore(data): sync personal usage")

        env = run.call_args.kwargs["env"]
        self.assertEqual(env["GIT_AUTHOR_NAME"], "Aether Ledger")
        self.assertEqual(env["GIT_AUTHOR_EMAIL"], "noreply@github.com")
        self.assertEqual(env["GIT_COMMITTER_NAME"], "Aether Ledger")
        self.assertEqual(env["GIT_COMMITTER_EMAIL"], "noreply@github.com")

    def test_only_scheduled_durable_writers_are_rollover_watchdogs(self) -> None:
        self.assertEqual(usage_git.ROLLOVER_WATCHDOG_NODES, {"work", "personal"})
        self.assertNotIn("devbox", usage_git.ROLLOVER_WATCHDOG_NODES)

    def test_usage_commit_subject_is_conventional_and_stable(self) -> None:
        self.assertEqual(
            usage_git.usage_commit_message("data/devbox"),
            "chore(data): sync devbox usage",
        )
        self.assertEqual(
            usage_git.usage_commit_message("data/personal"),
            "chore(data): sync personal usage",
        )

    def test_rollover_uses_conventional_snapshot_subject(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        self.assertIn('git commit -m "chore(data): finalize $day snapshot"', workflow)

    def test_rollover_has_an_idempotent_retry_schedule(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        self.assertIn('cron: "11,41 0 * * *"', workflow)
        self.assertIn('timezone: "Asia/Shanghai"', workflow)

    def test_rollover_audits_squashed_data_before_commit(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        merge = workflow.index(
            'uv run --script scripts/squash_usage_branch.py "origin/$branch"'
        )
        audit = workflow.index("uv run --script scripts/audit_public.py", merge)
        commit = workflow.index('git commit -m "chore(data): finalize $day snapshot"')
        self.assertLess(merge, audit)
        self.assertLess(audit, commit)

    def test_rollover_runs_store_invariants_before_advancing_main(self) -> None:
        """A bad day branch must fail the job, not be published and break main.

        The first validation step reads the main the job started from, so it
        cannot see a day branch's stores. Only a run after the squash proves
        them publishable; without it duplicate model rows reached main and every
        later run failed at step one, stopping rollover for good.
        """
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        commit = workflow.index('git commit -m "chore(data): finalize $day snapshot"')
        suite = workflow.index(
            "uv run python -m unittest discover -s tests", commit
        )
        main = workflow.index("git push origin HEAD:main")
        self.assertLess(commit, suite)
        self.assertLess(suite, main)

    def test_rollover_publishes_required_check_before_advancing_main(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        candidate = workflow.index('git push origin HEAD:"refs/heads/$candidate_branch"')
        check = workflow.index('"repos/$GITHUB_REPOSITORY/check-runs"')
        main = workflow.index("git push origin HEAD:main")
        completed = workflow.index('git push origin --delete "$branch"')
        today = workflow.index('git push origin HEAD:"refs/heads/$today_branch"')
        pricing = workflow.index("scripts/update_pricing.py --require-observed-prices")
        self.assertIn("checks: write", workflow)
        self.assertLess(candidate, check)
        self.assertLess(check, main)
        self.assertLess(main, completed)
        self.assertLess(completed, today)
        self.assertLess(today, pricing)

    def test_rollover_authenticates_gh_and_cleans_up_failed_candidates(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "daily-rollover.yml"
        ).read_text()
        candidate = workflow.index('git push origin HEAD:"refs/heads/$candidate_branch"')
        check = workflow.index('gh api --method POST "repos/$GITHUB_REPOSITORY/check-runs"')
        self.assertIn("GH_TOKEN: ${{ github.token }}", workflow)
        self.assertIn("trap cleanup_candidate EXIT", workflow)
        self.assertIn('git push origin --delete "$candidate_branch" || true', workflow)
        self.assertLess(candidate, check)

    @patch.object(usage_git, "_branch_is_ahead", return_value=False)
    @patch.object(usage_git, "_current_branch", return_value="main")
    def test_waits_while_any_older_branch_still_exists(self, _current, _ahead) -> None:
        with (
            patch.object(usage_git, "_ref_exists", return_value=False),
            patch.object(usage_git, "_sync_local_main"),
            patch.object(usage_git, "_cleanup_completed_local_branches"),
            patch.object(
                usage_git,
                "_pending_daily_branches",
                return_value=["usage/2026-07-30"],
            ),
            patch.object(usage_git, "_git", side_effect=[result(), result()]) as git,
        ):
            self.assertFalse(usage_git.prepare_daily_branch(date(2026, 8, 1)))
        self.assertEqual(git.call_count, 2)  # clean-status check and fetch only

    @patch.object(usage_git, "_request_rollover_recovery", return_value=True)
    @patch.object(usage_git, "_branch_is_ahead", return_value=False)
    @patch.object(usage_git, "_current_branch", return_value="main")
    def test_external_writer_recovers_a_missed_rollover(
        self,
        _current,
        _ahead,
        request_recovery,
    ) -> None:
        pending = ["usage/2026-07-31"]
        with (
            patch.object(usage_git, "_ref_exists", return_value=False),
            patch.object(usage_git, "_sync_local_main"),
            patch.object(usage_git, "_cleanup_completed_local_branches"),
            patch.object(usage_git, "_pending_daily_branches", return_value=pending),
            patch.object(usage_git, "_git", side_effect=[result(), result()]),
        ):
            self.assertFalse(
                usage_git.prepare_daily_branch(
                    date(2026, 8, 1),
                    recover_missed_rollover=True,
                )
            )
        request_recovery.assert_called_once_with(pending)

    def test_lists_every_prior_date_branch_in_order(self) -> None:
        refs = "2026-07-31\nnot-a-date\n2026-07-29\n2026-08-01\n"
        with patch.object(usage_git, "_git", return_value=result(stdout=refs)):
            self.assertEqual(
                usage_git._pending_daily_branches(date(2026, 8, 1)),
                ["usage/2026-07-29", "usage/2026-07-31"],
            )

    @patch.object(usage_git, "_branch_is_ahead", return_value=False)
    @patch.object(usage_git, "_current_branch", return_value="main")
    def test_tracks_an_existing_today_branch(self, _current, _ahead) -> None:
        refs = {
            "refs/remotes/origin/usage/2026-08-01": True,
            "refs/heads/usage/2026-08-01": False,
        }
        with (
            patch.object(usage_git, "_ref_exists", side_effect=lambda ref: refs.get(ref, False)),
            patch.object(usage_git, "_sync_local_main"),
            patch.object(usage_git, "_cleanup_completed_local_branches"),
            patch.object(
                usage_git,
                "_git",
                side_effect=[result(), result(), result(), result()],
            ) as git,
        ):
            self.assertTrue(usage_git.prepare_daily_branch(date(2026, 8, 1)))
        commands = [call.args[0] for call in git.call_args_list]
        self.assertIn(
            ["switch", "--track", "-c", "usage/2026-08-01", "origin/usage/2026-08-01"],
            commands,
        )
        self.assertIn(
            ["branch", "--set-upstream-to", "origin/usage/2026-08-01", "usage/2026-08-01"],
            commands,
        )

    @patch.object(usage_git, "_branch_is_ahead", return_value=False)
    @patch.object(usage_git, "_current_branch", return_value="main")
    def test_bootstraps_today_only_after_yesterday_is_gone(self, _current, _ahead) -> None:
        with (
            patch.object(usage_git, "_ref_exists", return_value=False),
            patch.object(usage_git, "_sync_local_main"),
            patch.object(usage_git, "_cleanup_completed_local_branches"),
            patch.object(usage_git, "_pending_daily_branches", return_value=[]),
            patch.object(
                usage_git,
                "_git",
                side_effect=[result(), result(), result(), result()],
            ) as git,
        ):
            self.assertTrue(usage_git.prepare_daily_branch(date(2026, 8, 1)))
        commands = [call.args[0] for call in git.call_args_list]
        self.assertIn(["switch", "-c", "usage/2026-08-01", "origin/main"], commands)
        self.assertIn(["push", "-u", "origin", "usage/2026-08-01"], commands)

    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    @patch.object(usage_git, "_ref_exists", return_value=True)
    def test_fast_forwards_main_ref_while_usage_is_checked_out(self, _exists, _current) -> None:
        worktrees = result(stdout=WORKTREE_LIST_WITHOUT_MAIN)
        with patch.object(
            usage_git,
            "_git",
            side_effect=[result(), worktrees, result()],
        ) as git:
            usage_git._sync_local_main()
        self.assertEqual(
            [call.args[0] for call in git.call_args_list],
            [
                ["merge-base", "--is-ancestor", "main", "origin/main"],
                ["worktree", "list", "--porcelain"],
                ["branch", "-f", "main", "origin/main"],
            ],
        )

    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    @patch.object(usage_git, "_ref_exists", return_value=True)
    def test_leaves_main_to_the_worktree_holding_it(self, _exists, _current) -> None:
        worktrees = result(stdout=WORKTREE_LIST_WITH_MAIN)
        with (
            patch.object(usage_git, "_git", side_effect=[result(), worktrees]) as git,
            redirect_stderr(io.StringIO()) as err,
        ):
            usage_git._sync_local_main()
        self.assertEqual(
            [call.args[0] for call in git.call_args_list],
            [
                ["merge-base", "--is-ancestor", "main", "origin/main"],
                ["worktree", "list", "--porcelain"],
            ],
        )
        self.assertEqual(err.getvalue(), "")

    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    @patch.object(usage_git, "_ref_exists", return_value=True)
    def test_an_unreadable_worktree_listing_keeps_hands_off_main(self, _exists, _current) -> None:
        """Guessing "free" wrongly is the expensive mistake, so guess "held"."""
        failed = result(returncode=124, stderr="git timed out after 30s")
        with (
            patch.object(usage_git, "_git", side_effect=[result(), failed]) as git,
            redirect_stderr(io.StringIO()) as err,
        ):
            usage_git._sync_local_main()
        self.assertNotIn(["branch", "-f", "main", "origin/main"],
                         [call.args[0] for call in git.call_args_list])
        self.assertIn("leaving local main alone", err.getvalue())

    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    @patch.object(usage_git, "_ref_exists", return_value=True)
    def test_keeps_diverged_local_main(self, _exists, _current) -> None:
        with patch.object(usage_git, "_git", return_value=result(returncode=1)) as git:
            usage_git._sync_local_main()
        git.assert_called_once_with(["merge-base", "--is-ancestor", "main", "origin/main"])

    @patch.object(
        usage_git,
        "_completed_local_daily_branches",
        return_value=[(date(2026, 8, 2), "usage/2026-08-02")],
    )
    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    def test_deletes_completed_local_branch_matching_snapshot(self, _current, _completed) -> None:
        with patch.object(
            usage_git,
            "_git",
            side_effect=[
                result(stdout="snapshot\n"),  # locate the finalized snapshot
                result(),  # data matches that snapshot
                result(stdout="forkpoint\n"),  # locate the fork point
                result(),  # nothing of its own outside data/
                result(),  # delete
            ],
        ) as git:
            usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        commands = [call.args[0] for call in git.call_args_list]
        self.assertIn(
            ["diff", "--quiet", "snapshot", "usage/2026-08-02", "--", "data"],
            commands,
        )
        self.assertIn(
            [
                "diff",
                "--quiet",
                "forkpoint",
                "usage/2026-08-02",
                "--",
                ".",
                ":(exclude)data",
            ],
            commands,
        )
        self.assertIn(["branch", "-D", "usage/2026-08-02"], commands)

    @patch.object(
        usage_git,
        "_completed_local_daily_branches",
        return_value=[(date(2026, 8, 2), "usage/2026-08-02")],
    )
    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    def test_keeps_completed_local_branch_when_the_comparison_itself_fails(
        self,
        _current,
        _completed,
    ) -> None:
        """Exit codes above 1 are Git failures, not differences, and say so."""
        with patch.object(
            usage_git,
            "_git",
            side_effect=[
                result(stdout="snapshot\n"),
                result(returncode=128, stderr="fatal: bad object"),
            ],
        ) as git:
            usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn(
            ["branch", "-D", "usage/2026-08-02"],
            [call.args[0] for call in git.call_args_list],
        )

    @patch.object(
        usage_git,
        "_completed_local_daily_branches",
        return_value=[(date(2026, 8, 2), "usage/2026-08-02")],
    )
    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    def test_keeps_completed_local_branch_when_the_fork_comparison_fails(
        self,
        _current,
        _completed,
    ) -> None:
        """The second comparison must fail closed too, not only the first."""
        with patch.object(
            usage_git,
            "_git",
            side_effect=[
                result(stdout="snapshot\n"),
                result(),  # data matches
                result(stdout="forkpoint\n"),
                result(returncode=128, stderr="fatal: bad revision"),
            ],
        ) as git:
            usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn(
            ["branch", "-D", "usage/2026-08-02"],
            [call.args[0] for call in git.call_args_list],
        )

    @patch.object(
        usage_git,
        "_completed_local_daily_branches",
        return_value=[(date(2026, 8, 2), "usage/2026-08-02")],
    )
    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    def test_keeps_completed_local_branch_carrying_its_own_code(
        self,
        _current,
        _completed,
    ) -> None:
        with patch.object(
            usage_git,
            "_git",
            side_effect=[
                result(stdout="snapshot\n"),
                result(),  # data is published
                result(stdout="forkpoint\n"),
                result(returncode=1),  # but the branch changed something outside data/
            ],
        ) as git:
            usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn(
            ["branch", "-D", "usage/2026-08-02"],
            [call.args[0] for call in git.call_args_list],
        )

    @patch.object(usage_git, "_branch_data_covered_by_snapshot", return_value=False)
    @patch.object(
        usage_git,
        "_completed_local_daily_branches",
        return_value=[(date(2026, 8, 2), "usage/2026-08-02")],
    )
    @patch.object(usage_git, "_current_branch", return_value="usage/2026-08-03")
    def test_keeps_completed_local_branch_with_unfinalized_data(
        self, _current, _completed, _covered
    ) -> None:
        with patch.object(
            usage_git,
            "_git",
            side_effect=[result(stdout="snapshot\n"), result(returncode=1)],
        ) as git:
            usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn(
            ["branch", "-D", "usage/2026-08-02"],
            [call.args[0] for call in git.call_args_list],
        )


class SquashUsageBranchTests(unittest.TestCase):
    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.repo,
            check=True,
            capture_output=True,
            text=True,
        )

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.repo = Path(self.tempdir.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        (self.repo / "data/work").mkdir(parents=True)
        (self.repo / "data/work/codex.json").write_text('{"tokens": 0}\n')
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def commit_store(self, tokens: int, message: str) -> None:
        (self.repo / "data/work/codex.json").write_text(f'{{"tokens": {tokens}}}\n')
        self.git("add", "data/work/codex.json")
        self.git("commit", "-qm", message)

    def test_resolves_main_snapshot_already_present_in_usage_history(self) -> None:
        self.git("switch", "-qc", "usage/2026-08-07")
        self.commit_store(1, "partial snapshot")
        partial = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_store(2, "final snapshot")
        self.git("switch", "-q", "main")
        self.git("checkout", partial, "--", "data/work/codex.json")
        (self.repo / "feature.txt").write_text("feature\n")
        self.git("add", ".")
        self.git("commit", "-qm", "feature with partial snapshot")

        with patch.object(squash_usage_branch, "git") as mocked_git:
            mocked_git.side_effect = lambda *args, **kwargs: subprocess.run(
                ["git", *args], cwd=self.repo, check=False, text=True,
                capture_output=kwargs.get("capture", False),
            )
            self.assertTrue(squash_usage_branch.squash("usage/2026-08-07"))

        self.assertEqual(
            (self.repo / "data/work/codex.json").read_text(),
            '{"tokens": 2}\n',
        )
        self.assertEqual((self.repo / "feature.txt").read_text(), "feature\n")

    def test_refuses_unrelated_generated_store_conflict(self) -> None:
        self.git("switch", "-qc", "usage/2026-08-07")
        self.commit_store(2, "final snapshot")
        self.git("switch", "-q", "main")
        self.commit_store(99, "unrelated main data")

        with patch.object(squash_usage_branch, "git") as mocked_git:
            mocked_git.side_effect = lambda *args, **kwargs: subprocess.run(
                ["git", *args], cwd=self.repo, check=False, text=True,
                capture_output=kwargs.get("capture", False),
            )
            self.assertFalse(squash_usage_branch.squash("usage/2026-08-07"))

        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def test_refuses_blob_that_only_existed_before_the_daily_fork(self) -> None:
        self.commit_store(1, "old snapshot")
        old_snapshot = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_store(2, "daily branch base")
        self.git("switch", "-qc", "usage/2026-08-07")
        self.commit_store(3, "final snapshot")
        self.git("switch", "-q", "main")
        self.git("checkout", old_snapshot, "--", "data/work/codex.json")
        self.git("commit", "-qm", "intentional main reconciliation")

        with patch.object(squash_usage_branch, "git") as mocked_git:
            mocked_git.side_effect = lambda *args, **kwargs: subprocess.run(
                ["git", *args], cwd=self.repo, check=False, text=True,
                capture_output=kwargs.get("capture", False),
            )
            self.assertFalse(squash_usage_branch.squash("usage/2026-08-07"))

        self.assertEqual(self.git("status", "--porcelain").stdout, "")

    def squash(self) -> bool:
        with patch.object(squash_usage_branch, "git") as mocked_git:
            mocked_git.side_effect = lambda *args, **kwargs: subprocess.run(
                ["git", *args], cwd=self.repo, check=False, text=True,
                capture_output=kwargs.get("capture", False),
            )
            return squash_usage_branch.squash("usage/2026-08-07")

    def test_retired_store_modified_on_the_branch_stays_deleted(self) -> None:
        retired = self.repo / "data/work/dsh.json"
        retired.write_text("{}\n")
        self.git("add", ".")
        self.git("commit", "-qm", "retired store")
        self.git("switch", "-qc", "usage/2026-08-07")
        retired.write_text('{"tokens": 1}\n')
        self.git("add", "data/work/dsh.json")
        self.commit_store(2, "final snapshot")
        self.git("switch", "-q", "main")
        self.git("rm", "-q", "data/work/dsh.json")
        self.git("commit", "-qm", "retire dsh")

        self.assertTrue(self.squash())

        self.assertFalse(retired.exists())
        self.assertEqual(
            (self.repo / "data/work/codex.json").read_text(), '{"tokens": 2}\n'
        )
        self.assertNotIn("dsh", self.git("ls-files").stdout)

    def test_retired_store_created_on_the_branch_is_not_merged(self) -> None:
        self.git("switch", "-qc", "usage/2026-08-07")
        devbox = self.repo / "data/devbox"
        devbox.mkdir(parents=True)
        (devbox / "opencode.json").write_text("{}\n")
        (devbox / "codex.json").write_text("{}\n")
        self.git("add", ".")
        self.git("commit", "-qm", "old writer")
        self.git("switch", "-q", "main")

        self.assertTrue(self.squash())

        self.assertEqual(
            self.git("ls-files", "data/devbox").stdout,
            "data/devbox/codex.json\n",
        )


class RealRepositoryCleanupTests(unittest.TestCase):
    """Drive the deletion rule against a real repository instead of mocked git.

    The mocked tests above pin the command shape; these pin the actual Git
    semantics the rule depends on — merge-base against a squash-merged branch,
    and pathspec-scoped diffs — which no side_effect sequence can prove.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        # Ignore the developer's own Git configuration: a global template dir,
        # hooks path or alias must not decide whether these tests pass. The
        # patch covers sync_usage._git too, which inherits os.environ.
        env = patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        )
        env.start()
        self.addCleanup(env.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        patcher = patch.object(usage_schema, "DATA_REPO_DIR", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str) -> str:
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"git {' '.join(args)} failed: {r.stderr}")
        return r.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, subject: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def branches(self) -> list[str]:
        return self.git("branch", "--format=%(refname:short)").splitlines()

    def build_day_branch_that_main_outran(self) -> None:
        """A finished day branch, plus a code commit main took on after the fork."""
        self.write("data/work/claude.json", '{"2026-08-01": 1}\n')
        self.write("scripts/sync_usage.py", "# v1\n")
        self.commit("chore(data): finalize 2026-08-01 snapshot")

        self.git("branch", "usage/2026-08-02")
        self.git("switch", "-q", "usage/2026-08-02")
        self.write("data/work/claude.json", '{"2026-08-02": 2}\n')
        self.commit("chore(data): sync work usage")

        self.git("switch", "-q", "main")
        self.write("scripts/sync_usage.py", "# v2, merged while the day was open\n")
        self.commit("feat(automation): land a PR mid-day (#3)")
        self.write("data/work/claude.json", '{"2026-08-02": 2}\n')  # the squash
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.git("update-ref", "refs/remotes/origin/main", "main")

    def test_deletes_completed_branch_after_main_moved_on(self) -> None:
        self.build_day_branch_that_main_outran()
        snapshot = self.git("rev-parse", "main")
        whole_tree = subprocess.run(
            ["git", "diff", "--quiet", snapshot, "usage/2026-08-02"],
            cwd=self.repo,
        )
        # Guards the scenario itself: whole trees differ, so the rule this
        # replaced would have kept the branch here forever.
        self.assertEqual(whole_tree.returncode, 1)

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn("usage/2026-08-02", self.branches())

    def test_keeps_completed_branch_holding_its_own_code(self) -> None:
        self.build_day_branch_that_main_outran()
        self.git("switch", "-q", "usage/2026-08-02")
        self.write("scripts/hotfix.py", "# never reached main\n")
        self.commit("fix: something only this branch has")
        self.git("switch", "-q", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertIn("usage/2026-08-02", self.branches())

    def test_keeps_completed_branch_holding_unpublished_data(self) -> None:
        self.build_day_branch_that_main_outran()
        self.git("switch", "-q", "usage/2026-08-02")
        self.write("data/work/claude.json", '{"2026-08-02": 3}\n')
        self.commit("chore(data): sync work usage")
        self.git("switch", "-q", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertIn("usage/2026-08-02", self.branches())

    def test_deletes_completed_branch_when_snapshot_has_newer_other_machine_data(self) -> None:
        """Another machine pushed later on the same day, so the snapshot holds strictly more."""
        self.write(
            "data/personal/antigravity.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"gemini-4-neon": {"totalTokens": 100}}}}\n',
        )
        self.commit("chore(data): finalize 2026-08-01 snapshot")

        self.git("branch", "usage/2026-08-02")
        self.git("switch", "-q", "usage/2026-08-02")
        self.write(
            "data/personal/antigravity.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"gemini-4-neon": {"totalTokens": 100}}},\n'
            ' "2026-08-02": {"totalTokens": 500, "models": {"gemini-4-neon": {"totalTokens": 500}}}}\n',
        )
        self.commit("chore(data): sync personal usage")

        self.git("switch", "-q", "main")
        self.write(
            "data/personal/antigravity.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"gemini-4-neon": {"totalTokens": 100}}},\n'
            ' "2026-08-02": {"totalTokens": 900, "models": {"gemini-4-neon": {"totalTokens": 900}}}}\n',
        )
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.git("update-ref", "refs/remotes/origin/main", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertNotIn("usage/2026-08-02", self.branches())

    def test_keeps_completed_branch_when_local_store_has_higher_tokens_than_snapshot(self) -> None:
        self.write(
            "data/work/claude.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"claude-opus-5": {"totalTokens": 100}}}}\n',
        )
        self.commit("chore(data): finalize 2026-08-01 snapshot")

        self.git("branch", "usage/2026-08-02")
        self.git("switch", "-q", "usage/2026-08-02")
        self.write(
            "data/work/claude.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"claude-opus-5": {"totalTokens": 100}}},\n'
            ' "2026-08-02": {"totalTokens": 900, "models": {"claude-opus-5": {"totalTokens": 900}}}}\n',
        )
        self.commit("chore(data): sync work usage")

        self.git("switch", "-q", "main")
        self.write(
            "data/work/claude.json",
            '{"2026-08-01": {"totalTokens": 100, "models": {"claude-opus-5": {"totalTokens": 100}}},\n'
            ' "2026-08-02": {"totalTokens": 500, "models": {"claude-opus-5": {"totalTokens": 500}}}}\n',
        )
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.git("update-ref", "refs/remotes/origin/main", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertIn("usage/2026-08-02", self.branches())

    def test_keeps_completed_branch_when_non_canonical_data_differs(self) -> None:
        self.write("data/multica.json", '{"2026-08-02": {"tasks": {"work": {"codex": {"total": 1}}}}}\n')
        self.commit("chore(data): finalize 2026-08-01 snapshot")

        self.git("branch", "usage/2026-08-02")
        self.git("switch", "-q", "usage/2026-08-02")
        self.write("data/multica.json", '{"2026-08-02": {"tasks": {"work": {"codex": {"total": 5}}}}}\n')
        self.commit("chore(data): sync multica tasks")

        self.git("switch", "-q", "main")
        self.write("data/multica.json", '{"2026-08-02": {"tasks": {"work": {"codex": {"total": 2}}}}}\n')
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.git("update-ref", "refs/remotes/origin/main", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertIn("usage/2026-08-02", self.branches())

    def test_keeps_completed_branch_when_local_has_official_cost_missing_from_snapshot(self) -> None:
        self.write("data/work/claude.json", '{"2026-08-01": {"totalTokens": 100, "totalCost": 1.0, "costSource": "official"}}\n')
        self.commit("chore(data): finalize 2026-08-01 snapshot")

        self.git("branch", "usage/2026-08-02")
        self.git("switch", "-q", "usage/2026-08-02")
        self.write("data/work/claude.json", '{"2026-08-01": {"totalTokens": 100, "totalCost": 1.0, "costSource": "official"}, "2026-08-02": {"totalTokens": 500, "totalCost": 2.5, "costSource": "official"}}\n')
        self.commit("chore(data): sync work usage")

        self.git("switch", "-q", "main")
        self.write("data/work/claude.json", '{"2026-08-01": {"totalTokens": 100, "totalCost": 1.0, "costSource": "official"}, "2026-08-02": {"totalTokens": 500, "totalCost": 0.0, "costSource": "unpriced"}}\n')
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.git("update-ref", "refs/remotes/origin/main", "main")

        usage_git._cleanup_completed_local_branches(date(2026, 8, 3))
        self.assertIn("usage/2026-08-02", self.branches())

    def test_branch_coverage_fails_closed_on_git_show_timeout(self) -> None:
        with patch.object(
            usage_git,
            "_git",
            side_effect=[
                result(stdout="M\0data/work/claude.json\0"),
                result(returncode=124, stderr="git timed out"),
                result(stdout='{"2026-08-02": {"totalTokens": 100}}'),
            ],
        ):
            self.assertFalse(usage_git._branch_data_covered_by_snapshot("snap", "usage/2026-08-02"))


class RealRepositoryMainRefTests(unittest.TestCase):
    """Drive the local-main fast-forward against a real repository.

    Which command Git refuses, and when, is the whole point here, and no
    side_effect sequence can prove it: `git branch -f` on a branch another
    worktree holds is fatal even when the ref would not move at all, which is
    why skipping the update only when main already matches origin/main would
    have left the noise in place.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        env = patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        )
        env.start()
        self.addCleanup(env.stop)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.commit("seed")
        self.behind = self.git("rev-parse", "main")

        # The writer sits on the day branch, one snapshot behind origin/main.
        self.git("switch", "-q", "-c", "usage/2026-08-03")
        self.commit("chore(data): finalize 2026-08-02 snapshot")
        self.ahead = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.ahead)

        patcher = patch.object(usage_schema, "DATA_REPO_DIR", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str) -> str:
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, f"git {' '.join(args)} failed: {r.stderr}")
        return r.stdout.strip()

    def commit(self, subject: str) -> None:
        (self.repo / "seed").write_text(f"{subject}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def sync(self) -> str:
        with redirect_stderr(io.StringIO()) as err:
            usage_git._sync_local_main()
        return err.getvalue()

    def test_fast_forwards_main_when_no_worktree_holds_it(self) -> None:
        self.assertEqual(self.sync(), "")
        self.assertEqual(self.git("rev-parse", "main"), self.ahead)

    def test_leaves_main_alone_when_another_worktree_holds_it(self) -> None:
        self.git("worktree", "add", "-q", str(self.root / "checkout"), "main")
        # Guards the scenario itself: Git really does refuse this, and says so
        # fatally, which is the noise the run must not produce every 15 minutes.
        refused = subprocess.run(
            ["git", "branch", "-f", "main", "origin/main"],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertNotEqual(refused.returncode, 0)

        self.assertEqual(self.sync(), "")
        self.assertEqual(self.git("rev-parse", "main"), self.behind)

    def test_an_up_to_date_main_is_no_excuse_to_skip_the_check(self) -> None:
        """The refusal does not depend on the ref moving, so neither can the guard."""
        self.git("update-ref", "refs/remotes/origin/main", self.behind)
        self.git("worktree", "add", "-q", str(self.root / "checkout"), "main")
        refused = subprocess.run(
            ["git", "branch", "-f", "main", "origin/main"],
            cwd=self.repo, capture_output=True, text=True,
        )
        self.assertNotEqual(refused.returncode, 0)

        self.assertEqual(self.sync(), "")
        self.assertEqual(self.git("rev-parse", "main"), self.behind)


class GitLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = patch.object(
            usage_git, "GIT_LOCK_PATH", Path(self._tmp.name) / "nested" / "git.lock"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_acquires_and_releases_the_shared_lock(self) -> None:
        with usage_git.repo_git_lock(0) as acquired:
            self.assertTrue(acquired)
        # A second run must find it free again.
        with usage_git.repo_git_lock(0) as acquired:
            self.assertTrue(acquired)

    def test_reports_failure_when_another_process_holds_the_lock(self) -> None:
        usage_git.GIT_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(usage_git.GIT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with usage_git.repo_git_lock(wait_seconds=0) as acquired:
            self.assertFalse(acquired)

    @patch.object(usage_git, "resolve_machine", return_value="data/work")
    def test_run_is_skipped_rather_than_racing_a_lock_holder(self, _machine) -> None:
        with (
            patch.object(sync_usage, "_sync") as sync,
            patch.object(sync_usage.sys, "argv", ["sync_usage.py"]),
        ):
            usage_git.GIT_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(usage_git.GIT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o644)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(usage_git, "GIT_LOCK_WAIT_SECONDS", 0):
                self.assertEqual(sync_usage.main(), 0)
        sync.assert_not_called()


class GitCatchUpTests(unittest.TestCase):
    """Catching up must not depend on FETCH_HEAD.

    FETCH_HEAD is one file shared by every Git process in the checkout and
    rewritten in full by each fetch, so `git pull --rebase` can read a view with
    several merge heads and die. The advisory lock serializes the scheduled
    writers but cannot cover a terminal or a second worktree.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        env = patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        )
        env.start()
        self.addCleanup(env.stop)

        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)],
                       check=True)
        self.repo = root / "repo"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.repo)],
                       check=True)
        for k, v in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                     ("commit.gpgsign", "false")):
            self.git("config", k, v)
        self.write("seed", "0\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "seed")
        self.git("push", "-q", "-u", "origin", "main")

        patcher = patch.object(usage_schema, "DATA_REPO_DIR", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True)
        if check:
            self.assertEqual(r.returncode, 0, f"git {' '.join(args)}: {r.stderr}")
        return r.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        (self.repo / rel).write_text(text)

    def push_from_elsewhere(self, text: str) -> None:
        """Another machine advances the branch behind our back."""
        other = self.repo.parent / "other"
        if not other.exists():
            subprocess.run(["git", "clone", "-q", str(self.remote), str(other)],
                           check=True)
            for k, v in (("user.name", "Other"), ("user.email", "o@example.invalid"),
                         ("commit.gpgsign", "false")):
                subprocess.run(["git", "config", k, v], cwd=other, check=True)
        (other / "seed").write_text(text)
        for args in (["add", "-A"], ["commit", "-q", "-m", "elsewhere"], ["push", "-q"]):
            subprocess.run(["git", *args], cwd=other, check=True)

    def test_it_catches_up_with_the_upstream(self) -> None:
        self.push_from_elsewhere("1\n")
        self.assertTrue(usage_git.git_catch_up())
        self.assertEqual((self.repo / "seed").read_text(), "1\n")

    def test_it_replays_local_commits_on_top(self) -> None:
        self.write("mine", "local\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "mine")
        self.push_from_elsewhere("1\n")
        self.assertTrue(usage_git.git_catch_up())
        self.assertEqual((self.repo / "seed").read_text(), "1\n")
        self.assertEqual((self.repo / "mine").read_text(), "local\n")

    def test_it_rebases_onto_the_tracking_ref_and_never_pulls(self) -> None:
        """The regression guard: going back to `git pull` reopens the race."""
        calls: list[list[str]] = []
        real = usage_git._git

        def record(args, **kw):
            calls.append(args)
            return real(args, **kw)

        with patch.object(usage_git, "_git", record):
            usage_git.git_catch_up()
        verbs = [c[0] for c in calls]
        self.assertNotIn("pull", verbs)
        rebase = next(c for c in calls if c[0] == "rebase")
        self.assertIn("origin/main", rebase)

    def test_no_upstream_is_reported_not_crashed(self) -> None:
        self.git("checkout", "-q", "-b", "orphan")
        self.assertFalse(usage_git.git_catch_up())

    def test_uncommitted_work_survives_the_catch_up(self) -> None:
        """--autostash must give the dirt back; the writer's tree is live data."""
        self.push_from_elsewhere("1\n")
        self.write("seed", "0\nuncommitted\n")
        self.assertTrue(usage_git.git_catch_up())
        self.assertIn("uncommitted", (self.repo / "seed").read_text())

    def test_a_failed_rebase_parks_uncommitted_work_recoverably(self) -> None:
        """Not lost, just not in the tree — and the failure says where it went.

        The catch-up used to run `rebase --abort` here, which handed the
        autostash back. That was dropped: --abort cannot tell our rebase from a
        human's, so it could unwind someone else's conflict resolution. A failed
        rebase now stays parked until a human finishes or aborts it.

        Where the edit goes is counter-intuitive and worth pinning: an autostash
        held by a live rebase lives in the rebase state, NOT in `refs/stash`, so
        `git stash list` prints nothing and pointing a human there would send
        them to an empty list while their work sits somewhere else.
        """
        self.write("mine", "local\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "mine")
        self.write("seed", "conflicting\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "conflict")
        self.push_from_elsewhere("theirs\n")
        self.write("mine", "still editing\n")

        err = io.StringIO()
        with redirect_stderr(err):
            self.assertFalse(usage_git.git_catch_up())

        self.assertEqual((self.repo / "mine").read_text(), "local\n",
                         "autostash took the edit out of the tree")
        self.assertFalse(self.git("stash", "list"),
                         "a live rebase's autostash is not a stash-list entry")
        self.assertIn("git rebase --continue", err.getvalue(),
                      "the log has to name the recovery that actually works")

        # And that recovery really does hand the edit back.
        self.git("rebase", "--abort")
        self.assertEqual((self.repo / "mine").read_text(), "still editing\n")

    def test_it_fetches_once(self) -> None:
        fetches = self.count_verbs("fetch")
        self.assertEqual(fetches, 1)

    def test_a_caller_that_just_fetched_can_skip_the_round_trip(self) -> None:
        """Each fetch is a network round trip taken while holding the shared lock."""
        self.assertEqual(self.count_verbs("fetch", fetch=False), 0)

    def count_verbs(self, verb: str, **kw) -> int:
        seen: list[str] = []
        real = usage_git._git

        def record(args, **inner):
            seen.append(args[0])
            return real(args, **inner)

        with patch.object(usage_git, "_git", record):
            usage_git.git_catch_up(**kw)
        return seen.count(verb)

    def test_a_failure_before_the_rebase_prescribes_no_rebase_recovery(self) -> None:
        """Nothing started, so nothing is parked; sending a human to `git rebase
        --abort` here points them at a checkout that is merely behind.
        """
        self.git("checkout", "-q", "-b", "orphan")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertFalse(usage_git.git_catch_up())
        printed = err.getvalue()
        self.assertIn("no upstream", printed)
        self.assertNotIn("rebase --abort", printed)
        self.assertNotIn("rebase --continue", printed)


class TryPushAndResurrectionTests(unittest.TestCase):
    """Real-Git regression guards against resurrecting deleted daily branches.

    A machine that sleeps with an unpushed commit on `usage/YYYY-MM-DD` and
    wakes after rollover merged and deleted that remote branch must neither
    recreate the dead branch during `prepare_daily_branch` nor recreate it via
    `_try_push` if the remote disappeared mid-run.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        env = patch.dict(
            os.environ,
            {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
        )
        env.start()
        self.addCleanup(env.stop)

        self.remote = root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)],
                       check=True)
        self.repo = root / "repo"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.repo)],
                       check=True)
        for k, v in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                     ("commit.gpgsign", "false")):
            self.git("config", k, v)
        (self.repo / "seed").write_text("0\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "seed")
        self.git("push", "-q", "-u", "origin", "main")

        self.other = root / "other"
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.other)],
                       check=True)
        for k, v in (("user.name", "Other"), ("user.email", "o@example.invalid"),
                     ("commit.gpgsign", "false")):
            subprocess.run(["git", "config", k, v], cwd=self.other, check=True)

        patcher = patch.object(usage_schema, "DATA_REPO_DIR", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str, cwd: Path | None = None, check: bool = True) -> str:
        r = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            capture_output=True,
            text=True,
        )
        if check:
            self.assertEqual(r.returncode, 0, f"git {' '.join(args)}: {r.stderr}")
        return r.stdout.strip()

    def remote_has_branch(self, branch: str) -> bool:
        out = self.git("ls-remote", "--heads", "origin", branch)
        return bool(out.strip())

    def _start_daily_branch(self, branch: str) -> None:
        self.git("switch", "-q", "-c", branch)
        self.git("push", "-q", "-u", "origin", branch)

    def test_prepare_daily_branch_does_not_resurrect_deleted_old_branch(self) -> None:
        self._start_daily_branch("usage/2026-12-24")
        # Local machine commits while offline; commit stays unpushed.
        (self.repo / "personal.txt").write_text("offline\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore(data): sync personal usage")

        # Meanwhile rollover deletes usage/2026-12-24 and opens usage/2026-12-26.
        self.git("push", "-q", "origin", "--delete", "usage/2026-12-24", cwd=self.other)
        self.git("switch", "-q", "-c", "usage/2026-12-26", cwd=self.other)
        self.git("push", "-q", "-u", "origin", "usage/2026-12-26", cwd=self.other)

        with redirect_stderr(io.StringIO()):
            ready = usage_git.prepare_daily_branch(date(2026, 12, 26))

        self.assertTrue(ready)
        self.assertEqual(usage_git._current_branch(), "usage/2026-12-26")
        self.assertFalse(
            self.remote_has_branch("usage/2026-12-24"),
            "pruned old daily branch must never be pushed back to origin",
        )

    def test_prepare_daily_branch_pushes_unpushed_commit_while_old_branch_is_live(self) -> None:
        self._start_daily_branch("usage/2026-12-24")
        (self.repo / "personal.txt").write_text("late-night\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore(data): sync personal usage")
        local_head = self.git("rev-parse", "HEAD")

        with redirect_stderr(io.StringIO()):
            ready = usage_git.prepare_daily_branch(date(2026, 12, 25))

        self.assertFalse(ready, "must wait for rollover while yesterday still exists")
        self.assertEqual(
            self.git("ls-remote", "--heads", "origin", "usage/2026-12-24").split()[0],
            local_head,
        )

    def test_try_push_refuses_to_resurrect_branch_deleted_mid_run(self) -> None:
        self._start_daily_branch("usage/2026-12-24")
        (self.repo / "personal.txt").write_text("after-sleep\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore(data): sync personal usage")

        # Remote branch disappears without this checkout fetching yet.
        self.git("push", "-q", "origin", "--delete", "usage/2026-12-24", cwd=self.other)

        with redirect_stderr(io.StringIO()):
            pushed = usage_git._try_push()

        self.assertFalse(pushed)
        self.assertFalse(
            self.remote_has_branch("usage/2026-12-24"),
            "_try_push must atomically refuse to recreate a deleted remote branch",
        )

    def test_try_push_rebases_and_retries_when_remote_advanced(self) -> None:
        self._start_daily_branch("usage/2026-12-28")
        # Another machine advances usage/2026-12-28.
        self.git("fetch", "-q", "origin", cwd=self.other)
        self.git("switch", "-q", "--track", "-c", "usage/2026-12-28",
                 "origin/usage/2026-12-28", cwd=self.other)
        (self.other / "work.txt").write_text("from-work\n")
        self.git("add", "-A", cwd=self.other)
        self.git("commit", "-q", "-m", "chore(data): sync work usage", cwd=self.other)
        self.git("push", "-q", cwd=self.other)

        # Local machine commits a disjoint file and pushes.
        (self.repo / "personal.txt").write_text("from-personal\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore(data): sync personal usage")

        self.assertTrue(usage_git._try_push())
        self.assertEqual((self.repo / "work.txt").read_text(), "from-work\n")
        self.assertEqual((self.repo / "personal.txt").read_text(), "from-personal\n")

    def test_try_push_refuses_non_fast_forward_overwrite(self) -> None:
        self._start_daily_branch("usage/2026-12-28")
        (self.repo / "first.txt").write_text("v1\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "first")
        self.git("push", "-q")
        remote_before = self.git("rev-parse", "origin/usage/2026-12-28")

        # Rewrite local commit so HEAD is no longer a descendant of origin.
        (self.repo / "first.txt").write_text("rewritten\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--amend", "-m", "rewritten")

        # _push_existing_upstream alone must never force-overwrite a non-FF commit.
        res = usage_git._push_existing_upstream()
        self.assertIsNotNone(res)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(
            self.git("ls-remote", "--heads", "origin", "usage/2026-12-28").split()[0],
            remote_before,
        )

    def test_try_push_refuses_mismatched_upstream_branch(self) -> None:
        self.git("switch", "-q", "--track", "-c", "feat/accidental", "origin/main")
        (self.repo / "feat.txt").write_text("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "feat")
        main_before = self.git("rev-parse", "origin/main")

        with redirect_stderr(io.StringIO()):
            pushed = usage_git._try_push()

        self.assertFalse(pushed)
        self.assertEqual(
            self.git("ls-remote", "--heads", "origin", "main").split()[0],
            main_before,
        )


if __name__ == "__main__":
    unittest.main()
