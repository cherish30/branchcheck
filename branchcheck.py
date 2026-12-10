"""Dependency-aware, snapshot-based integration checks. Python standard library only."""

import argparse
import ast
import hashlib
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=check
    )


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.decode().strip()


def files(repo, tree):
    return git(repo, "ls-tree", "-r", "--name-only", "-z", tree).stdout.decode().split("\0")[:-1]


def changed(repo, base, head):
    return set(git(repo, "diff", "--name-only", "-z", base, head).stdout.decode().split("\0")[:-1])


def module_name(path):
    parts = list(Path(path).with_suffix("").parts)
    if parts and parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def dependencies(repo, trees):
    """Union static import edges across all snapshots. Unsupported imports force checks."""
    graph = {}
    uncertain = set()
    for tree in sorted(set(trees)):
        archive = zipfile.ZipFile(io.BytesIO(git(repo, "archive", "--format=zip", tree).stdout))
        paths = [p for p in archive.namelist() if p.endswith(".py")]
        modules = {}
        for path in paths:
            modules.setdefault(module_name(path), set()).add(path)
        for path in paths:
            edges = graph.setdefault(path, set())
            source = archive.read(path)
            try:
                syntax = ast.parse(source)
            except (SyntaxError, ValueError):
                uncertain.add(path)
                continue
            package = module_name(path).split(".")
            if not path.endswith("/__init__.py"):
                package = package[:-1]
            for node in ast.walk(syntax):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    prefix = package[:len(package) - node.level + 1] if node.level else []
                    root = ".".join(prefix + ([node.module] if node.module else []))
                    names = [root] + [f"{root}.{a.name}".strip(".") for a in node.names]
                elif isinstance(node, ast.Name) and node.id in {"__import__", "eval", "exec"}:
                    uncertain.add(path)
                elif isinstance(node, ast.Attribute) and node.attr == "import_module":
                    uncertain.add(path)
                elif isinstance(node, ast.Call):
                    func = node.func
                    if (isinstance(func, ast.Name) and func.id in {"__import__", "eval", "exec"}) or (
                        isinstance(func, ast.Attribute) and func.attr == "import_module"
                    ):
                        uncertain.add(path)
                for name in names:
                    # Include parent package initializers as import dependencies.
                    parts = name.split(".")
                    for length in range(1, len(parts) + 1):
                        edges.update(modules.get(".".join(parts[:length]), set()))
        archive.close()
    return graph, uncertain


def reachable(graph, paths):
    seen = set(paths)
    pending = list(paths)
    while pending:
        for dependency in graph.get(pending.pop(), ()):
            if dependency not in seen:
                seen.add(dependency)
                pending.append(dependency)
    return seen


def make_plan(repo, base, refs, policy):
    started = time.monotonic()
    base = resolve(repo, base)
    heads = {ref: resolve(repo, ref) for ref in refs}
    if len(heads) < 2:
        raise ValueError("Provide at least two different refs")
    for head in heads.values():
        if git(repo, "merge-base", "--is-ancestor", base, head, check=False).returncode:
            raise ValueError("Base must be an ancestor of every ref")
    changes = {ref: changed(repo, base, head) for ref, head in heads.items()}
    graph, uncertain = dependencies(repo, [base, *heads.values()])
    consumers = {}
    for path, imports in graph.items():
        for dependency in imports:
            consumers.setdefault(dependency, set()).add(path)
    pairs = []
    for left, right in itertools.combinations(heads, 2):
        a, b = changes[left], changes[right]
        overlap = a & b
        imports = (reachable(graph, a) & b) | (reachable(graph, b) & a)
        shared = (reachable(consumers, a) & reachable(consumers, b)) - a - b
        non_python = {p for p in a | b if not p.endswith(".py")}
        reasons = []
        if policy == "all":
            reasons.append("all-pairs policy")
        if overlap:
            reasons.append("overlapping files: " + ", ".join(sorted(overlap)))
        if imports:
            reasons.append("import dependency: " + ", ".join(sorted(imports)))
        if shared:
            reasons.append("shared affected consumers: " + ", ".join(sorted(shared)))
        if non_python:
            reasons.append("conservative check for non-Python changes")
        if uncertain:
            reasons.append("conservative check for dynamic imports or unparsed Python")
        pairs.append({"left": left, "right": right, "selected": bool(reasons), "reasons": reasons})
    return {"base": base, "heads": heads, "policy": policy, "pairs": pairs,
            "planning_seconds": round(time.monotonic() - started, 4)}


def run_snapshot(repo, tree, command, timeout):
    start = time.monotonic()
    archive = git(repo, "archive", "--format=zip", tree).stdout
    with tempfile.TemporaryDirectory(prefix="branchcheck-") as directory:
        root = Path(directory).resolve()
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            for info in bundle.infolist():
                if not (root / info.filename).resolve().is_relative_to(root):
                    raise ValueError("Archive path escapes snapshot")
            bundle.extractall(root)
        try:
            process = subprocess.run(command, cwd=root, capture_output=True, timeout=timeout)
            code = process.returncode
            output = (process.stdout + process.stderr).decode(errors="replace")
            state = "passed" if code == 0 else "failed"
        except subprocess.TimeoutExpired as error:
            code = None
            output = ((error.stdout or b"") + (error.stderr or b"")).decode(errors="replace")
            state = "timeout"
        except OSError as error:
            code = None
            output = str(error)
            state = "execution_error"
    return {"state": state, "exit_code": code, "seconds": round(time.monotonic() - start, 4),
            "output": output[-16000:], "output_truncated": len(output) > 16000}


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        json.dump(value, output, indent=2)
        output.write("\n")
    try:
        os.replace(output.name, path)
    finally:
        Path(output.name).unlink(missing_ok=True)


def check_plan(repo, plan, command, timeout, cache=None, cache_tag=None):
    if cache is not None and not cache_tag:
        raise ValueError("Persistent cache requires a cache_tag identifying the check environment")
    started = time.monotonic()
    checks = {}
    environment = hashlib.sha256(json.dumps(dict(os.environ), sort_keys=True).encode()).hexdigest()
    implementation = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

    def check(tree):
        if tree in checks:
            return checks[tree]
        entry = None
        if cache is not None:
            identity = [str(Path(repo).resolve()),
                        git(repo, "rev-parse", f"{tree}^{{tree}}").stdout.decode().strip(),
                        command, timeout, cache_tag, environment, implementation, sys.version]
            key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            entry = Path(cache) / (key + ".json")
            try:
                saved = json.loads(entry.read_text(encoding="utf-8"))
                if (isinstance(saved, dict) and saved.get("state") == "passed"
                        and saved.get("exit_code") == 0 and isinstance(saved.get("output"), str)
                        and isinstance(saved.get("seconds"), (int, float))):
                    checks[tree] = {**saved, "cached": True, "source_seconds": saved["seconds"], "seconds": 0}
                    return checks[tree]
            except (OSError, ValueError):
                pass
        checks[tree] = {**run_snapshot(repo, tree, command, timeout), "cached": False}
        if entry is not None and checks[tree]["state"] == "passed":
            write_json(entry, checks[tree])
        return checks[tree]
    base = plan["base"]
    check(base)
    for pair in plan["pairs"]:
        if not pair["selected"]:
            pair["status"] = "skipped"
            continue
        left, right = (plan["heads"][pair[key]] for key in ("left", "right"))
        baseline = [check(base), check(left), check(right)]
        start = time.monotonic()
        merge = git(repo, "merge-tree", "--write-tree", f"--merge-base={base}", left, right, check=False)
        pair["merge_seconds"] = round(time.monotonic() - start, 4)
        if merge.returncode:
            pair["status"] = "merge_conflict" if merge.returncode == 1 else "merge_error"
            pair["feedback"] = (merge.stdout + merge.stderr).decode(errors="replace")[-16000:]
            continue
        tree = merge.stdout.decode().splitlines()[0]
        pair["tree"] = tree
        result = check(tree)
        if any(item["state"] != "passed" for item in baseline):
            pair["status"] = "inconclusive"
        elif result["state"] == "timeout":
            pair["status"] = "timeout"
        elif result["state"] == "execution_error":
            pair["status"] = "execution_error"
        else:
            pair["status"] = "passed" if result["state"] == "passed" else "integration_regression"
        pair["feedback"] = result["output"]
    return {**plan, "command": command, "checks": checks,
            "summary": {"pairs": len(plan["pairs"]),
                        "selected": sum(p["selected"] for p in plan["pairs"]),
                        "snapshot_runs": sum(not c["cached"] for c in checks.values()),
                        "cache_hits": sum(c["cached"] for c in checks.values()),
                        "baseline_state": checks[base]["state"],
                        "execution_seconds": round(time.monotonic() - started, 4),
                        "test_seconds": round(sum(c["seconds"] for c in checks.values()), 4)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "check", "watch"])
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--refs", nargs="+", required=True)
    parser.add_argument("--policy", choices=["dependency", "all"], default="dependency")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cache", type=Path, help="Opt-in persistent successful-check cache")
    parser.add_argument("--cache-tag", help="Environment/dependency identity; change when external state changes")
    parser.add_argument("--command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.timeout <= 0 or args.interval <= 0:
        parser.error("timeout and interval must be positive")
    if args.cache is not None and not args.cache_tag:
        parser.error("--cache requires --cache-tag")
    if args.action != "plan" and not args.command:
        parser.error("check/watch require --command followed by executable and arguments")
    previous = None
    try:
        while True:
            plan = make_plan(args.repo, args.base, args.refs, args.policy)
            identity = {key: value for key, value in plan.items() if key != "planning_seconds"}
            signature = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
            if signature != previous:
                report = plan if args.action == "plan" else check_plan(
                    args.repo, plan, args.command, args.timeout, args.cache, args.cache_tag)
                payload = json.dumps(report, indent=2)
                if args.output:
                    write_json(args.output, report)
                print(payload, flush=True)
                previous = signature
            if args.action != "watch":
                return int(args.action == "check" and (
                    report["summary"]["baseline_state"] != "passed" or any(
                        p.get("status") not in {"passed", "skipped"} for p in report["pairs"]
                    )))
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"branchcheck: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
