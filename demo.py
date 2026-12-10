"""Build three agent branches and catch a merge-clean pagination regression."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from branchcheck import check_plan, make_plan


def seed(repo):
    def run(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args]).decode().strip()

    run("init", "-q", "-b", "main")
    run("config", "user.name", "Demo")
    run("config", "user.email", "demo@example.invalid")
    initial = {
        "api.py": "def cursor():\n    return None\n",
        "client.py": "from api import cursor\n\ndef has_next():\n    return bool(cursor())\n",
        "unrelated.py": "VALUE = 1\n",
        "test_contract.py": (
            "import unittest\nfrom client import has_next\n\n"
            "class PaginationContract(unittest.TestCase):\n"
            "    def test_last_page_stops(self):\n"
            "        self.assertFalse(has_next())\n"
        ),
    }
    for name, source in initial.items():
        (repo / name).write_text(source, encoding="utf-8")
    run("add", ".")
    run("commit", "-qm", "Pagination baseline")
    for branch, name, source in [
        ("agent-api", "api.py", "def cursor():\n    return ''\n"),
        ("agent-client", "client.py", "from api import cursor\n\ndef has_next():\n    return cursor() is not None\n"),
        ("agent-unrelated", "unrelated.py", "VALUE = 2\n"),
    ]:
        run("checkout", "-qb", branch, "main")
        (repo / name).write_text(source, encoding="utf-8")
        run("add", name)
        run("commit", "-qm", branch)
    run("checkout", "-q", "main")


def main():
    with tempfile.TemporaryDirectory(prefix="branchcheck-demo-") as directory:
        repo = Path(directory)
        seed(repo)
        refs = ["agent-api", "agent-client", "agent-unrelated"]
        command = [sys.executable, "-m", "unittest", "discover", "-v"]
        for policy in ("dependency", "all"):
            report = check_plan(repo, make_plan(repo, "main", refs, policy), command, 30)
            print(json.dumps(report, indent=2))
            regressions = [p for p in report["pairs"] if p.get("status") == "integration_regression"]
            if len(regressions) != 1:
                raise RuntimeError("Demo did not detect the expected integration regression")


if __name__ == "__main__":
    main()
