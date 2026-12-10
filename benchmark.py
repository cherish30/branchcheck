"""Reproducible synthetic selector audit against exhaustive pair checking."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from branchcheck import check_plan, make_plan


def cases():
    shared = {
        "left.py": "VALUE = 0\n", "right.py": "VALUE = 0\n",
        "service.py": "from left import VALUE as a\nfrom right import VALUE as b\ndef valid():\n    return a + b <= 1\n",
        "test_contract.py": "import unittest\nfrom service import valid\nclass Contract(unittest.TestCase):\n    def test_contract(self):\n        self.assertTrue(valid())\n",
    }
    yield "shared-consumer", shared, {"left.py": "VALUE = 1\n"}, {"right.py": "VALUE = 1\n"}, False
    direct = {
        "api.py": "def cursor():\n    return None\n",
        "client.py": "from api import cursor\ndef valid():\n    return not bool(cursor())\n",
        "test_contract.py": "import unittest\nfrom client import valid\nclass Contract(unittest.TestCase):\n    def test_contract(self):\n        self.assertTrue(valid())\n",
    }
    a = {"api.py": "def cursor():\n    return ''\n"}
    b = {"client.py": "from api import cursor\ndef valid():\n    return cursor() is None\n"}
    yield "direct-import", direct, a, b, False
    transitive = {**direct, "bridge.py": "from api import cursor\n"}
    transitive["client.py"] = direct["client.py"].replace("from api", "from bridge")
    yield "transitive-import", transitive, a, {"client.py": b["client.py"].replace("from api", "from bridge")}, False
    relative = {"pkg/__init__.py": ""}
    for name, source in shared.items():
        if name == "test_contract.py":
            relative[name] = source.replace("from service", "from pkg.service")
        else:
            relative["pkg/" + name] = source.replace("from left", "from .left").replace("from right", "from .right")
    yield "relative-import", relative, {"pkg/left.py": "VALUE = 1\n"}, {"pkg/right.py": "VALUE = 1\n"}, False
    dynamic = {**shared, "service.py": "import importlib\ndef valid():\n    return importlib.import_module('left').VALUE + importlib.import_module('right').VALUE <= 1\n"}
    yield "dynamic-import-fallback", dynamic, {"left.py": "VALUE = 1\n"}, {"right.py": "VALUE = 1\n"}, False
    config = {
        "limit.txt": "2", "service.py": "from pathlib import Path\nVALUE = 0\ndef valid():\n    return VALUE <= int(Path('limit.txt').read_text())\n",
        "test_contract.py": shared["test_contract.py"],
    }
    yield "config-fallback", config, {"limit.txt": "1"}, {"service.py": config["service.py"].replace("VALUE = 0", "VALUE = 2")}, False
    independent = {**shared, "service.py": "def valid():\n    return True\n"}
    yield "independent", independent, {"left.py": "VALUE = 1\n"}, {"right.py": "VALUE = 1\n"}, False
    opaque = {**shared, "service.py": "loader = __import__\ndef valid():\n    return loader('left').VALUE + loader('right').VALUE <= 1\n"}
    yield "aliased-runtime-import-known-limit", opaque, {"left.py": "VALUE = 1\n"}, {"right.py": "VALUE = 1\n"}, True


def seed_case(repo, initial, a, b):
    def run(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    def write(contents):
        for name, source in contents.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
        run("add", ".")
        run("commit", "-qm", "fixture")
    run("init", "-q", "-b", "main")
    run("config", "user.name", "Benchmark")
    run("config", "user.email", "benchmark@example.invalid")
    write({**initial, "unrelated.py": "VALUE = 0\n"})
    for ref, edits in [("agent-a", a), ("agent-b", b), ("agent-c", {"unrelated.py": "VALUE = 1\n"})]:
        run("checkout", "-qb", ref, "main")
        write(edits)
    run("checkout", "-q", "main")


def run_benchmark(repeats):
    rows = []
    for repeat in range(repeats):
        for name, initial, a, b, known_limit in cases():
            with tempfile.TemporaryDirectory(prefix="branchcheck-bench-") as directory:
                repo = Path(directory)
                seed_case(repo, initial, a, b)
                reports = {}
                # Alternate order to reduce systematic warm-up bias.
                for policy in (["dependency", "all"] if repeat % 2 == 0 else ["all", "dependency"]):
                    start = time.monotonic()
                    plan = make_plan(repo, "main", ["agent-a", "agent-b", "agent-c"], policy)
                    report = check_plan(repo, plan, [sys.executable, "-m", "unittest", "discover", "-v"], 30)
                    report["wall_seconds"] = round(time.monotonic() - start, 4)
                    reports[policy] = report
                def failures(report):
                    return {tuple((p["left"], p["right"])) for p in report["pairs"] if p.get("status") == "integration_regression"}
                exhaustive = failures(reports["all"])
                expected = set() if name == "independent" else {("agent-a", "agent-b")}
                if exhaustive != expected or any(p["status"] not in {"passed", "integration_regression"} for p in reports["all"]["pairs"]):
                    raise RuntimeError(f"Invalid benchmark oracle in {name}")
                misses = exhaustive - failures(reports["dependency"])
                if misses and not known_limit:
                    raise RuntimeError(f"Unexpected selector miss in {name}: {misses}")
                rows.append({"case": name, "repeat": repeat, "known_limit": known_limit,
                             "regressions": len(exhaustive), "missed": len(misses),
                             "dependency": {**reports["dependency"]["summary"], "wall_seconds": reports["dependency"]["wall_seconds"]},
                             "all": {**reports["all"]["summary"], "wall_seconds": reports["all"]["wall_seconds"]},
                             "reports": reports})
                print(f"{name}: misses={len(misses)} selected={reports['dependency']['summary']['selected']}/3", file=sys.stderr, flush=True)
    totals = {key: sum(row[key]["selected"] for row in rows) for key in ("dependency", "all")}
    return {"kind": "synthetic fixtures, not real repository history or live agents", "repeats": repeats,
            "totals": {"selected": totals, "regressions": sum(r["regressions"] for r in rows),
                       "missed": sum(r["missed"] for r in rows),
                       "snapshot_runs": {k: sum(r[k]["snapshot_runs"] for r in rows) for k in totals},
                       "wall_seconds": {k: round(sum(r[k]["wall_seconds"] for r in rows), 4) for k in totals}},
            "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path, default=Path("reports/benchmark.json"))
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    result = run_benchmark(args.repeats)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["totals"], indent=2))
