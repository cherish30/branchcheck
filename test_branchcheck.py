import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from branchcheck import check_plan, git, make_plan, run_snapshot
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


if __name__ == "__main__":
    unittest.main()
