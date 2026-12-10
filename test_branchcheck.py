import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import contextlib
import io
from pathlib import Path

from branchcheck import check_plan, git, main, make_plan, run_snapshot
from benchmark import cases, seed_case
from demo import seed


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.repo = Path(self.temporary.name)
        seed(self.repo)
        self.refs = ["agent-api", "agent-client", "agent-unrelated"]
        self.command = [sys.executable, "-m", "unittest", "discover", "-v"]

    def test_dependency_selection_and_regression_without_checkout(self):
        before = git(self.repo, "status", "--porcelain").stdout
        head = git(self.repo, "rev-parse", "HEAD").stdout
        plan = make_plan(self.repo, "main", self.refs, "dependency")
        self.assertEqual(sum(p["selected"] for p in plan["pairs"]), 1)
        report = check_plan(self.repo, plan, self.command, 20)
        selected = [p for p in report["pairs"] if p["selected"]][0]
        self.assertEqual(selected["status"], "integration_regression")
        self.assertIn("test_last_page_stops", selected["feedback"])
        self.assertEqual(before, git(self.repo, "status", "--porcelain").stdout)
        self.assertEqual(head, git(self.repo, "rev-parse", "HEAD").stdout)

    def test_all_pairs_reuses_snapshot_results(self):
        report = check_plan(self.repo, make_plan(self.repo, "main", self.refs, "all"), self.command, 20)
        self.assertEqual(report["summary"]["selected"], 3)
        self.assertEqual(report["summary"]["snapshot_runs"], 7)
        self.assertEqual(sum(p["status"] == "passed" for p in report["pairs"]), 2)

    def test_failed_baselines_are_inconclusive(self):
        plan = make_plan(self.repo, "main", self.refs, "dependency")
        report = check_plan(self.repo, plan, [sys.executable, "-c", "raise SystemExit(1)"], 20)
        self.assertIn("inconclusive", [p["status"] for p in report["pairs"]])

    def test_timeout_is_not_a_pass(self):
        result = run_snapshot(self.repo, "main", [sys.executable, "-c", "import time;time.sleep(2)"], .1)
        self.assertEqual(result["state"], "timeout")

    def test_merge_conflict_is_reported(self):
        git(self.repo, "checkout", "-qb", "agent-conflict", "main")
        (self.repo / "api.py").write_text("def cursor():\n    return 42\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Conflicting API")
        report = check_plan(self.repo, make_plan(self.repo, "main", ["agent-api", "agent-conflict"], "dependency"), self.command, 20)
        self.assertEqual(report["pairs"][0]["status"], "merge_conflict")

    def test_cli_normal_entry_point(self):
        script = Path(__file__).with_name("branchcheck.py")
        result = subprocess.run([sys.executable, str(script), "check", "--repo", str(self.repo),
                                 "--base", "main", "--refs", *self.refs, "--command", *self.command],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["summary"]["selected"], 1)

    def test_shared_consumer_regression(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            _, initial, a, b, _ = next(cases())
            seed_case(repo, initial, a, b)
            plan = make_plan(repo, "main", ["agent-a", "agent-b", "agent-c"], "dependency")
            self.assertEqual(sum(p["selected"] for p in plan["pairs"]), 1)
            self.assertTrue(any("shared affected consumers" in reason for reason in plan["pairs"][0]["reasons"]))
            report = check_plan(repo, plan, self.command, 20)
            self.assertEqual(report["pairs"][0]["status"], "integration_regression")

    def test_missing_executable_is_execution_error(self):
        result = run_snapshot(self.repo, "main", [str(self.repo / "missing-command")], 20)
        self.assertEqual(result["state"], "execution_error")

    def test_cache_reuses_only_passes_and_invalidates_environment(self):
        plan = make_plan(self.repo, "main", self.refs, "dependency")
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            first = check_plan(self.repo, plan, self.command, 20, cache, "env-1")
            second = check_plan(self.repo, plan, self.command, 20, cache, "env-1")
            self.assertEqual(first["summary"]["snapshot_runs"], 4)
            self.assertEqual(second["summary"]["cache_hits"], 3)
            self.assertEqual(second["summary"]["snapshot_runs"], 1)
            self.assertEqual(second["pairs"][0]["status"], "integration_regression")
            changed = check_plan(self.repo, plan, self.command, 20, cache, "env-2")
            self.assertEqual(changed["summary"]["cache_hits"], 0)
            for path in cache.glob("*.json"):
                path.write_text("broken", encoding="utf-8")
            repaired = check_plan(self.repo, plan, self.command, 20, cache, "env-2")
            self.assertEqual(repaired["summary"]["cache_hits"], 0)

    def test_cache_invalidates_command_and_head(self):
        plan = make_plan(self.repo, "main", self.refs, "dependency")
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            check_plan(self.repo, plan, self.command, 20, cache, "env")
            command = [sys.executable, "-c", "print('different command')"]
            changed = check_plan(self.repo, plan, command, 20, cache, "env")
            self.assertEqual(changed["summary"]["cache_hits"], 0)
            git(self.repo, "checkout", "agent-api")
            (self.repo / "api.py").write_text("def cursor():\n    return ''  # checkpoint\n", encoding="utf-8")
            git(self.repo, "add", "api.py")
            git(self.repo, "commit", "-qm", "New checkpoint")
            new_plan = make_plan(self.repo, "main", self.refs, "dependency")
            report = check_plan(self.repo, new_plan, self.command, 20, cache, "env")
            self.assertEqual(report["summary"]["cache_hits"], 2)
            self.assertEqual(report["summary"]["snapshot_runs"], 2)

    def test_watch_ignores_planning_time(self):
        plans = [{"base": "fixed", "heads": {}, "pairs": [], "planning_seconds": n} for n in (1, 2)]
        output = io.StringIO()
        with patch("branchcheck.make_plan", side_effect=plans), patch("branchcheck.check_plan", return_value={"completed": True}) as execute, patch("branchcheck.time.sleep", side_effect=[None, KeyboardInterrupt]), contextlib.redirect_stdout(output):
            code = main(["watch", "--base", "main", "--refs", "a", "b", "--command", "test"])
        self.assertEqual(code, 130)
        execute.assert_called_once()
        self.assertEqual(json.loads(output.getvalue()), {"completed": True})

    def test_failed_base_cannot_exit_success_when_pairs_are_skipped(self):
        plan = {"base": "fixed", "heads": {}, "pairs": []}
        report = {"summary": {"baseline_state": "failed"}, "pairs": [{"status": "skipped"}]}
        with patch("branchcheck.make_plan", return_value=plan), patch("branchcheck.check_plan", return_value=report), contextlib.redirect_stdout(io.StringIO()):
            code = main(["check", "--base", "main", "--refs", "a", "b", "--command", "test"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
