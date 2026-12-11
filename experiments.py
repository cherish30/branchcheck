"""Replay fixed scripted checkpoints under three verification policies."""

import json
from pathlib import Path
import sys
import tempfile
import threading

from branchcheck import git, write_json
from demo import seed
from orchestrate import run


CHANGES = {
    "api": ("api.py", "def cursor():\n    return ''\n"),
    "client": ("client.py", "from api import cursor\n\ndef has_next():\n    return cursor() is not None\n"),
    "unrelated": ("unrelated.py", "VALUE = 2\n"),
}


class ScriptedWorker:
    supports_checkpoints = True

    def __init__(self):
        self.turn = [threading.Event() for _ in CHANGES]
        self.turn[0].set()
        self.index = {name: i for i, name in enumerate(CHANGES)}

    def __call__(self, directory, prompt, resume, on_checkpoint):
        name = directory.name
        position = self.index[name]
        if not self.turn[position].wait(30):
            raise RuntimeError("Checkpoint ordering timed out")
        path, source = CHANGES[name]
        (directory / path).write_text(source)
        git(directory, "add", path)
        git(directory, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", f"{name} checkpoint")
        on_checkpoint()
        if position + 1 < len(self.turn):
            self.turn[position + 1].set()
        return {"exit_code": 0, "scripted": True}


def main():
    with tempfile.TemporaryDirectory(prefix="branchcheck-policies-") as tmp:
        root = Path(tmp)
        repo = root / "project"
        repo.mkdir()
        seed(repo)
        spec = {"command": [sys.executable, "-B", "-m", "unittest", "discover", "-v"],
                "workers": [{"name": name, "steps": ["scripted checkpoint"]} for name in CHANGES]}
        rows = []
        for mode in ("final-only", "all-early", "early"):
            report = run(repo, "main", spec, root / mode, ScriptedWorker(),
                         mode=mode, repair_rounds=0, check_timeout=30)
            checks = [stage["check"] for stage in report["stages"]]
            alerts = [stage for stage in report["stages"] if any(
                pair.get("status") == "integration_regression" for pair in stage["check"]["pairs"])]
            rows.append({"mode": mode, "state": report["state"],
                         "first_alert_seconds": alerts[0]["check"].get("observed_seconds", report["seconds"])
                         if alerts else None,
                         "first_alert_phase": alerts[0]["stage"] if alerts else None,
                         "selected_pair_checks": sum(c["summary"]["selected"] for c in checks),
                         "snapshot_runs": sum(c["summary"]["snapshot_runs"] for c in checks),
                         "cache_hits": sum(c["summary"]["cache_hits"] for c in checks),
                         "elapsed_seconds": round(report["seconds"], 3),
                         "missed_known_regression": not bool(alerts)})
        result = {"kind": "fixed scripted commits; one pagination conflict; no model or repair",
                  "rows": rows}
        write_json("reports/three-policy-results.json", result)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
