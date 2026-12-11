"""Synchronization tests for asynchronous checkpoint verification."""

import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import orchestrate
from branchcheck import git
from demo import seed


def commit(directory, file, source):
    (directory / file).write_text(source)
    git(directory, "add", file)
    git(directory, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "checkpoint")


class AsyncTests(unittest.TestCase):
    def test_unrelated_agent_progresses_while_check_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            seed(repo)
            checking = threading.Event()
            progressed = threading.Event()
            original = orchestrate.check_plan

            def slow_check(*args, **kwargs):
                if threading.current_thread().name == "branchcheck-verifier":
                    checking.set()
                    if not progressed.wait(10):
                        raise RuntimeError("Unrelated agent could not progress")
                return original(*args, **kwargs)

            class Worker:
                supports_checkpoints = True

                def __call__(self, directory, prompt, resume, checkpoint):
                    name = directory.name
                    if name == "unrelated":
                        if not checking.wait(10):
                            raise RuntimeError("No checkpoint check started")
                        progressed.set()
                    file, source = {
                        "api": ("api.py", "def cursor():\n    return ''\n"),
                        "client": ("client.py", "from api import cursor\n\ndef has_next():\n"
                                   "    return cursor() is not None\n"),
                        "unrelated": ("unrelated.py", "VALUE = 2\n"),
                    }[name]
                    commit(directory, file, source)
                    checkpoint()
                    return {"exit_code": 0}

            spec = {"command": [sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                    "workers": [{"name": n, "steps": ["change"]}
                                for n in ("api", "client", "unrelated")]}
            with patch("orchestrate.check_plan", side_effect=slow_check):
                result = orchestrate.run(repo, "main", spec, root / "run", Worker(), repair_rounds=0)
            self.assertTrue(progressed.is_set())
            self.assertEqual(result["state"], "repair_budget_exhausted")

    def test_stale_check_cannot_be_delivered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            seed(repo)
            checking = threading.Event()
            updated = threading.Event()
            original = orchestrate.check_plan

            def slow_check(*args, **kwargs):
                result = original(*args, **kwargs)
                if threading.current_thread().name == "branchcheck-verifier":
                    checking.set()
                    if not updated.wait(10):
                        raise RuntimeError("New commit did not arrive")
                return result

            class Worker:
                supports_checkpoints = True

                def __call__(self, directory, prompt, resume, checkpoint):
                    if directory.name == "api":
                        commit(directory, "api.py", "def cursor():\n    return ''\n")
                    else:
                        commit(directory, "client.py", "from api import cursor\n\ndef has_next():\n"
                               "    return cursor() is not None\n")
                    checkpoint()
                    if directory.name == "client":
                        if not checking.wait(10):
                            raise RuntimeError("No early check")
                        commit(directory, "client.py", "from api import cursor\n\ndef has_next():\n"
                               "    return bool(cursor())\n")
                        checkpoint()
                        updated.set()
                    return {"exit_code": 0}

            spec = {"command": [sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                    "workers": [{"name": n, "steps": ["change"]} for n in ("api", "client")]}
            with patch("orchestrate.check_plan", side_effect=slow_check):
                result = orchestrate.run(repo, "main", spec, root / "run", Worker(), repair_rounds=0)
            events = [json.loads(line) for line in (root / "run/events.jsonl").read_text().splitlines()]
            self.assertEqual(result["state"], "passed")
            self.assertIn("check_superseded", [event["kind"] for event in events])
            self.assertNotIn("feedback_delivered", [event["kind"] for event in events])


if __name__ == "__main__":
    unittest.main()
