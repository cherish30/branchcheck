import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from branchcheck import git
from demo import seed
from orchestrate import FreeHand, load_env, run, validate_spec


class OrchestrationTests(unittest.TestCase):
    def test_literal_env_is_not_exported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text('OPENROUTER_API_KEY="test-only-secret"\nX=$(echo nope)\n', encoding="utf-8")
            before = dict(os.environ)
            env = load_env(path)
            self.assertEqual(env["OPENROUTER_API_KEY"], "test-only-secret")
            self.assertEqual(env["X"], "$(echo nope)")
            self.assertEqual(dict(os.environ), before)

    def test_bad_spec_rejected(self):
        with self.assertRaises(ValueError):
            validate_spec({"workers": [{"name": "../escape"}, {"name": "b"}]})

    def exercise(self, tmp, mode="early", repair_rounds=2, fail_worker=False):
        root = Path(tmp)
        repo = root / "project"
        repo.mkdir()
        seed(repo)
        before = git(repo, "show-ref").stdout
        calls = []

        def worker(directory, prompt, resume):
            name = directory.name
            repair = prompt.startswith("Repair this checkpoint")
            calls.append((name, resume, repair))
            if fail_worker:
                return {"exit_code": 1}
            if not resume:
                file = "api.py" if name == "api" else "client.py"
                content = "def cursor():\n    return ''\n" if name == "api" else (
                    "from api import cursor\n\ndef has_next():\n    return cursor() is not None\n")
                (directory / file).write_text(content, encoding="utf-8")
            elif repair:
                self.assertIn("integration_regression", prompt)
                self.assertIn("Peer diffs", prompt)
                self.assertIn("test_last_page_stops", prompt)
                (directory / "client.py").write_text(
                    "from api import cursor\n\ndef has_next():\n    return cursor() not in (None, '')\n", encoding="utf-8")
            git(directory, "add", ".")
            git(directory, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-qm", "Scripted checkpoint")
            return {"exit_code": 0}

        spec = {"command": [sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                "workers": [{"name": name, "steps": ["Implement", "Document"]} for name in ("api", "client")]}
        result = run(repo, "main", spec, root / "run", worker, mode=mode, repair_rounds=repair_rounds)
        self.assertEqual(before, git(repo, "show-ref").stdout)
        self.assertEqual(git(repo, "status", "--porcelain").stdout, b"")
        return result, calls

    def test_parallel_checkpoint_feedback_repair_and_final_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, calls = self.exercise(tmp)
            self.assertEqual(result["state"], "passed")
            self.assertEqual(result["stages"][0]["check"]["pairs"][0]["status"], "integration_regression")
            self.assertIn(("client", True, True), calls)
            self.assertEqual(result["final"]["state"], "passed")
            self.assertEqual(len(result["workers"]), 5)

    def test_checkpoint_detected_before_peer_finishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "project"
            repo.mkdir()
            seed(repo)
            both_committed = threading.Barrier(2)
            release = threading.Event()
            observed = []

            class Worker:
                supports_checkpoints = True

                def __call__(self, directory, prompt, resume, on_checkpoint):
                    name = directory.name
                    file = "api.py" if name == "api" else "client.py"
                    source = "def cursor():\n    return ''\n" if name == "api" else (
                        "from api import cursor\n\ndef has_next():\n    return cursor() is not None\n")
                    (directory / file).write_text(source)
                    git(directory, "add", file)
                    git(directory, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "checkpoint")
                    both_committed.wait(timeout=10)
                    on_checkpoint()
                    if name == "client":
                        release.wait(timeout=10)
                    return {"exit_code": 0}

            spec = {"command": [sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                    "workers": [{"name": n, "steps": ["change"]} for n in ("api", "client")]}

            def execute():
                try:
                    observed.append(run(repo, "main", spec, root / "run", Worker(), repair_rounds=0))
                finally:
                    release.set()

            thread = threading.Thread(target=execute)
            thread.start()
            try:
                deadline = __import__("time").monotonic() + 10
                while __import__("time").monotonic() < deadline:
                    report_path = root / "run/run.json"
                    if report_path.exists():
                        report = json.loads(report_path.read_text())
                        if any(s["stage"] == "checkpoint" for s in report.get("stages", [])):
                            self.assertTrue(thread.is_alive())
                            self.assertEqual(report["stages"][0]["check"]["pairs"][0]["status"],
                                             "integration_regression")
                            break
                    __import__("time").sleep(.05)
                else:
                    self.fail("No early checkpoint report")
            finally:
                release.set()
                thread.join(timeout=20)
            self.assertEqual(observed[0]["state"], "repair_budget_exhausted")

    def test_final_only_defers_feedback(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.exercise(tmp, mode="final-only")
            self.assertEqual(result["state"], "passed")
            self.assertTrue(all(s["stage"] == 1 for s in result["stages"]))

    def test_budget_exhaustion_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.exercise(tmp, repair_rounds=0)
            self.assertEqual(result["state"], "repair_budget_exhausted")

    def test_worker_failure_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                self.exercise(tmp, fail_worker=True)
            report = json.loads((Path(tmp) / "run/run.json").read_text())
            self.assertEqual(report["state"], "error")

    def test_final_gate_catches_three_way_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "project"
            repo.mkdir()
            git(repo, "init", "-q", "-b", "main")
            for name in ("a", "b", "c"):
                (repo / f"{name}.py").write_text("VALUE = 0\n")
            (repo / "check.py").write_text("import a, b, c\nassert a.VALUE + b.VALUE + c.VALUE <= 2\n")
            git(repo, "add", ".")
            git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

            def worker(directory, prompt, resume):
                (directory / f"{directory.name}.py").write_text("VALUE = 1\n")
                git(directory, "add", ".")
                git(directory, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "checkpoint")
                return {"exit_code": 0}

            spec = {"command": [sys.executable, "-B", "check.py"],
                    "workers": [{"name": n, "steps": ["change"]} for n in ("a", "b", "c")]}
            result = run(repo, "main", spec, Path(tmp) / "run", worker)
            self.assertTrue(all(p["status"] == "passed" for p in result["stages"][0]["check"]["pairs"]))
            self.assertEqual(result["state"], "final_validation_failed")

    def test_freehand_source_adapter_passes_key_only_via_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src/freehand").mkdir(parents=True)
            (root / "src/freehand/__main__.py").touch()
            git(root, "init", "-q")
            git(root, "add", ".")
            git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "Source fixture")
            directory = root / "worker"
            directory.mkdir()
            env = {"OPENROUTER_API_KEY": "test-only-secret", "OPENROUTER_MODEL": "test/model"}
            worker = FreeHand(root, env, 1)
            with patch("orchestrate.subprocess.Popen") as popen:
                popen.return_value.returncode = 0
                result = worker(directory, "task", True)
                args, kwargs = popen.call_args
                self.assertNotIn("test-only-secret", str(args))
                self.assertIn("-c", args[0])
                self.assertEqual(kwargs["env"]["OPENROUTER_API_KEY"], "test-only-secret")
                self.assertEqual(kwargs["env"]["PYTHONDONTWRITEBYTECODE"], "1")
                self.assertEqual(result["exit_code"], 0)

    def test_deepseek_reasoning_request_is_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src/freehand").mkdir(parents=True)
            (root / "src/freehand/__main__.py").touch()
            git(root, "init", "-q")
            git(root, "add", ".")
            git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "source")
            directory = root / "worker"
            directory.mkdir()
            env = {"OPENROUTER_API_KEY": "test-only-secret", "OPENROUTER_MODEL": "deepseek/test",
                   "OPENROUTER_REASONING_ENABLED": "true"}
            worker = FreeHand(root, env, 1)
            with patch("orchestrate.subprocess.Popen") as popen:
                popen.return_value.returncode = 0
                worker(directory, "task", False)
            config = json.loads((root / "freehand-home/worker/config.json").read_text())
            self.assertEqual(config["request_extra"], {"reasoning": {"enabled": True}})
            self.assertNotIn("max_output_tokens", config)


if __name__ == "__main__":
    unittest.main()
