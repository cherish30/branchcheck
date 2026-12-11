"""Small CooperBench oracle probe; not an official agent score.

Uses a pre-existing local image. Repositories and reports live on D:.
The disposable container is removed after each run; run directories remain for audit.
"""

import argparse
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
import uuid


IMAGE = "nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04"


def run(args, *, cwd=None, timeout=300, check=True):
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"{args[:3]} failed: {(result.stdout + result.stderr)[-1200:]}")
    return result


def git(repo, *args):
    return run(["git", "-C", str(repo), *args]).stdout.strip()


def copy_state(source, destination, ref):
    run(["git", "clone", "--quiet", "--local", str(source), str(destination)])
    git(destination, "checkout", "--quiet", ref)


def prepare(source, dataset, run_dir, task_id, features):
    task = dataset / "dataset" / "pallets_jinja_task" / f"task{task_id}"
    setup = (task / "setup.sh").read_text(encoding="utf-8")
    match = re.search(r'BASE_COMMIT="([0-9a-f]{40})"', setup)
    if not match:
        raise ValueError("No pinned base commit in task setup.sh")
    base = match.group(1)
    if git(source, "rev-parse", "HEAD") != base:
        raise ValueError(f"Source checkout must be at {base}")
    repo = run_dir / "repo"
    copy_state(source, repo, base)
    heads = {}
    for label, feature in zip(("a", "b"), features):
        git(repo, "checkout", "--quiet", "-B", label, base)
        run(["git", "-C", str(repo), "apply", str(task / f"feature{feature}" / "feature.patch")])
        git(repo, "add", ".")
        run(["git", "-C", str(repo), "-c", "user.name=Branchcheck Probe",
             "-c", "user.email=probe@example.invalid", "commit", "--quiet", "-m", f"gold feature {feature}"])
        heads[label] = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--quiet", "-B", "merged", heads["a"])
    merge = run(["git", "-C", str(repo), "-c", "user.name=Branchcheck Probe",
                 "-c", "user.email=probe@example.invalid", "merge", "--quiet", "--no-ff", "--no-edit", heads["b"]],
                check=False)
    heads["base"] = base
    heads["merged"] = git(repo, "rev-parse", "HEAD") if merge.returncode == 0 else None
    for label in ("base", "a", "b", "merged"):
        if heads[label]:
            copy_state(repo, run_dir / label, heads[label])
    return task, heads, merge


def test_case(container, run_dir, task, test_target, label, feature=None):
    name = f"{label}-upstream" if feature is None else f"{label}-feature{feature}"
    path = run_dir / name
    copy_state(run_dir / label, path, "HEAD")
    if feature is not None:
        patch = task / f"feature{feature}" / "tests.patch"
        run(["git", "-C", str(path), "apply", str(patch)])
    relative = path.relative_to(run_dir.parent).as_posix()
    command = (f"cd {shlex.quote('/eval/' + relative)} && PYTHONPATH=src python3 -m pytest "
               f"{shlex.quote(test_target)} -q --disable-warnings")
    started = time.monotonic()
    result = run(["docker", "exec", container, "bash", "-lc", command], timeout=180, check=False)
    return {"case": name, "exit_code": result.returncode,
            "seconds": round(time.monotonic() - started, 3),
            "output_tail": (result.stdout + result.stderr)[-3000:]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--task-id", type=int, default=1559)
    parser.add_argument("--features", type=int, nargs=2, default=[4, 8])
    parser.add_argument("--test-target", default="tests/test_ext.py")
    parser.add_argument("--max-run-dirs", type=int, default=10)
    parser.add_argument("--prepared-container", help="Use an already prepared disposable container")
    args = parser.parse_args()
    output = args.output.resolve()
    source = args.source.resolve()
    dataset = args.dataset.resolve()
    if output.drive.upper() != "D:" or output == Path("D:/"):
        parser.error("--output must be a directory under D:")
    if args.task_id <= 0 or args.features[0] == args.features[1] or args.max_run_dirs < 1:
        parser.error("invalid task ID, feature pair, or retention count")
    if not re.fullmatch(r"tests/[A-Za-z0-9_]+\.py", args.test_target):
        parser.error("--test-target must name one tests/*.py file")
    for drive, floor in (("C:\\", 15 << 30), ("D:\\", 5 << 30)):
        if shutil.disk_usage(drive).free < floor:
            parser.error(f"Less than {floor >> 30} GiB free on {drive}; refusing to run")
    run(["docker", "image", "inspect", IMAGE])
    output.mkdir(parents=True, exist_ok=True)
    existing_runs = [p for p in output.iterdir() if p.is_dir() and
                     re.fullmatch(r"task[0-9]+-[0-9a-f]{8}", p.name)]
    if len(existing_runs) >= args.max_run_dirs:
        parser.error(f"{len(existing_runs)} run directories already exist; no new run started")
    run_dir = output / (f"task{args.task_id}-" + uuid.uuid4().hex[:8])
    run_dir.mkdir()
    container = args.prepared_container or "branchcheck-cooper-" + uuid.uuid4().hex[:10]
    report_path = output / "reports" / (run_dir.name + ".json")
    report = {"dataset_commit": git(dataset, "rev-parse", "HEAD"),
              "image": IMAGE, "run_dir": str(run_dir), "container": container, "cases": []}
    try:
        task, heads, merge = prepare(source, dataset, run_dir, args.task_id, args.features)
        report["heads"] = heads
        report["source_commit"] = heads["base"]
        report["features"] = args.features
        report["test_target"] = args.test_target
        report["merge_exit_code"] = merge.returncode
        report["merge_output_tail"] = (merge.stdout + merge.stderr)[-1200:]
        if not args.prepared_container:
            run(["docker", "run", "--rm", "-d", "--name", container, "--memory", "2g",
                 "--pids-limit", "256", "-v", f"{output}:/eval", "--entrypoint", "bash",
                 "-e", "http_proxy=http://host.docker.internal:7897",
                 "-e", "https_proxy=http://host.docker.internal:7897", IMAGE,
                 "-lc", "sleep infinity"])
            run(["docker", "exec", container, "bash", "-lc",
                 "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "
                 "--no-install-recommends python3 python3-pip git >/dev/null && "
                 "python3 -m pip install -q --no-cache-dir 'pytest==6.2.5' 'MarkupSafe>=2.0,<3' 'Babel>=2.7,<3'"],
                timeout=600)
        run(["docker", "network", "disconnect", "bridge", container], check=False)
        for label, feature in (("base", None), ("a", args.features[0]), ("b", args.features[1])):
            row = test_case(container, run_dir, task, args.test_target, label, feature)
            report["cases"].append(row)
            print(f"{row['case']}: exit {row['exit_code']} in {row['seconds']}s", flush=True)
        if heads["merged"]:
            for feature in args.features:
                row = test_case(container, run_dir, task, args.test_target, "merged", feature)
                report["cases"].append(row)
                print(f"{row['case']}: exit {row['exit_code']} in {row['seconds']}s", flush=True)
        statuses = {row["case"]: row["exit_code"] for row in report["cases"]}
        if merge.returncode:
            report["classification"] = "merge_conflict"
        elif statuses.get("base-upstream"):
            report["classification"] = "invalid_baseline"
        elif statuses.get(f"a-feature{args.features[0]}") or statuses.get(f"b-feature{args.features[1]}"):
            report["classification"] = "individual_failure"
        elif any(statuses.get(f"merged-feature{feature}") for feature in args.features):
            report["classification"] = "candidate_integration_failure"
        else:
            report["classification"] = "no_observed_regression"
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        if not args.prepared_container:
            run(["docker", "stop", container], timeout=30, check=False)
        report["scratch_removed"] = False
        report_path.parent.mkdir(exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Report: {report_path}", flush=True)


if __name__ == "__main__":
    main()
