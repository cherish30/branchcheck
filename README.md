# Branchcheck

Early integration checks for parallel coding agents. Catch branches that pass alone and fail together, before they reach the merge queue.

The verifier has no runtime dependencies and needs no model API. It watches committed snapshots, selects potentially interacting pairs, merges them into temporary snapshots, runs your checks, and returns JSON feedback. The optional FreeHand coordinator runs parallel workers from a local FreeHand source checkout and sends failures back for repair; that path requires FreeHand's dependencies and a model API.

## Parallel FreeHand prototype

See [source setup and OpenRouter configuration](docs/freehand.md). `branchcheck-run` assigns checkpoint tasks to isolated clones, runs FreeHand workers concurrently, checks their committed snapshots, and resumes a designated worker with failure evidence and peer diffs. Repair rounds are bounded. The final gate checks all pairs and the full combined snapshot. The source project is not modified or pushed.

Checkpoint checks run while other agents may still be active. Feedback reaches an agent after its current turn ends. Offline scripted-worker tests exercise feedback and repair; real FreeHand/OpenRouter repair quality, token cost and speed remain under evaluation. `--mode final-only` provides a deferred-validation comparison with the same task stages.

The coordinator can now observe a committed HEAD after each FreeHand tool event and start a pair check while other workers are active. A current-head check at the stage boundary determines what feedback to deliver after the worker turn ends. Use `--mode all-early` for an all-pairs checkpoint comparison, or `python experiments.py` for a fixed scripted three-policy smoke comparison. See `docs/evaluation.md` for outcomes and limits.
Checkpoint observation only queues work. A separate verifier runs checks and discards results if either branch advances before they finish. `events.jsonl` records relative times for observation, checking, detection and feedback. Repeated events for the same heads reuse one result.

## Try the demo

Requires Python 3.11+ and Git 2.38+ with `merge-tree --write-tree --merge-base` support.

```sh
python demo.py
python -m unittest -v
```

The demo creates a disposable repository with three branches. One changes an API's end-of-pagination value from `None` to an empty string. Another changes the client to check `is not None`. Both branches pass their own tests. Their clean Git merge fails the pagination contract. A third branch changes an unrelated module.

The demo runs dependency selection and all-pairs checking. Inspect `summary` for measured test time, selected pairs and snapshot runs. This fixture demonstrates the failure mechanism, not a benchmark claim about production savings.

## Use with existing agents

```sh
python -m pip install -e .

branchcheck plan --repo /path/to/project --base main --refs agent/api agent/client agent/docs

branchcheck check --repo /path/to/project --base main --refs agent/api agent/client --output reports/check.json --command python -m unittest discover -v

branchcheck watch --repo /path/to/project --base main --refs agent/api agent/client --interval 10 --output reports/latest.json --command python -m unittest discover -v
```

Put `--command` last. Everything after it is the executable and its arguments, passed without shell interpolation. For shell syntax, explicitly use your shell as the executable. The executable must be available on PATH or supplied as an absolute path.

Connect Pi, FreeHand, Claude Code or another worker by giving each a branch and asking it to commit meaningful checkpoints. `watch` polls the refs. Each result records the exact base/head hashes, merged tree, selection reasons, exit codes, timings and bounded command output. The verifier commands do not launch workers; the separate `branchcheck-run` command launches FreeHand from source.

## Selection and execution

1. Resolve every ref once per poll and require the base to be an ancestor of each head.
2. Build a union of Python import graphs from the base and branch snapshots.
3. Select pairs with overlapping files, transitive import dependencies, or shared affected consumers (including tests). Non-Python changes and recognized dynamic imports or parse failures conservatively select pairs. Import graphs are read from one archive per snapshot to avoid one Git process per file.
4. Run the base and individual branches, caching identical snapshots within that check.
5. Use Git's three-way merge against the explicit base, export its tree into a fresh directory, and execute the check there. The working checkout and branch pointers are untouched. Git may write merge objects to its object database.

`--policy all` selects every pair for comparison. Both policies execute the full supplied check command. This version selects branch pairs, not individual tests.

## Reading feedback

| Status | Meaning |
| --- | --- |
| `integration_regression` | Base and both individual branches passed, combined snapshot failed |
| `passed` | All four snapshots passed the supplied command |
| `inconclusive` | A prerequisite snapshot failed or timed out |
| `merge_conflict` | Git could not combine the branches |
| `merge_error` | Git could not execute the merge operation |
| `timeout` | Combined check exceeded its deadline |
| `execution_error` | Combined command could not be launched |
| `skipped` | Selector found no reason to check the pair |

`check` exits 0 when the base and all selected pairs pass, 1 for a failed base or any non-passing selected pair, and 2 for configuration/tool errors. A missing executable is recorded as an execution error, not a test failure. `watch` continues until interrupted and emits a JSON document on each observed plan change. Report files are atomically replaced with the latest completed report.

## Reuse successful checks across checkpoints

```sh
branchcheck watch --repo /path/to/project --base main --refs agent/api agent/client --cache /path/to/trusted-cache --cache-tag python312-lock-v1 --command python -m unittest discover -v
```

Persistent caching is opt-in. Only successful checks are saved. Failures and timeouts run again. Keys include repository path, exact Git tree, command, timeout, environment-variable digest, Python version, runner implementation and your environment tag. Unchanged snapshots can be reused when other branches advance. Reports distinguish `cache_hits` from actual `snapshot_runs`; cached checks contribute zero to current test time and retain `source_seconds`.

Change `--cache-tag` when installed dependencies, interpreter binaries, external services or other untracked inputs change. Use fresh execution for flaky tests or time-dependent checks. Environment values are hashed, not stored, but test output may contain sensitive content, so keep caches private and trusted. To force fresh checks, omit `--cache`. Corrupt entries are ignored and replaced after successful execution. Cache retention is caller-managed.

```sh
python benchmark.py --cache-audit --output reports/cache-audit.json
```

This compares fresh and cached validation over three checkpoints, including a real branch update. Every checkpoint must retain the same pair verdicts.

## Selector audit

```sh
python benchmark.py --repeats 2 --output reports/benchmark.json
```

Eight reproducible synthetic scenarios compare selection against exhaustive pair checking. They cover direct/transitive/relative imports, shared consumers, configuration changes, dynamic imports including aliases, and independent changes. Each case has three agent branches. Exhaustive checks establish the expected integration regressions, while selective checks measure misses, selected pairs, snapshot executions, and wall time including planning. Policy order alternates between repetitions. Full reports include immutable Git identities and command evidence.

The aliased dynamic-import case exposed a miss in the first selector audit and now triggers conservative checks. Passing this suite does not establish selector completeness. The audit uses no real repository history and no live coding agents. Two repetitions are a smoke evaluation, not statistically stable performance evidence. See `docs/evaluation.md` for measured results.

## Scope

This is an experimental pre-merge verifier. Static imports are an approximation. Plugins, reflection, shared databases, runtime wiring and three-way interactions can escape pair selection. A skipped pair has not been proven compatible. Full integration CI is still needed. The current graph assumes conventional Python modules, optionally under `src/`.

See [the 2026 related-system comparison](docs/landscape-2026.md) for overlap with Nerveplane/NP-Bench, Gas Town, Harness, FreeHand and Pi, and for the evaluation baselines this project still needs.

The [external benchmark notes](docs/benchmarks-2026.md) record a small CooperBench oracle probe and its limits. `scripts/cooperbench_probe.py` runs one Jinja feature pair in a disposable container; it does not measure Agent performance or Branchcheck's early warnings.

Only committed tracked files are exported. Submodules, Git LFS materialization, executable file modes, symlinks and external services are not recreated by the ZIP snapshot exporter. Check environments must already have dependencies installed. Test commands execute with your user permissions and network access; snapshots are workspace isolation, not a security sandbox. Use trusted repositories and an external container/VM when appropriate. A timeout stops the direct command; arbitrary child-process trees are not yet supervised.

Results and timing are experimental. No performance or novelty claim is made. The project borrows the small CLI surface of Pi, isolated execution and merge verification from Gas Town, and task orchestration concepts from Symphony.

## Files

- `branchcheck.py` — selection, immutable snapshot checks, CLI and polling
- `demo.py` — reproducible multi-branch pagination scenario
- `test_branchcheck.py` — regression, baseline, timeout, merge and CLI checks
- `benchmark.py` — synthetic recall and execution-cost comparison

MIT licensed.

`docs/ci.example.yml` is a GitHub Actions template for Linux and Windows. To enable it, copy it to `.github/workflows/ci.yml` using a credential with workflow write permission. Automated hosted CI is not enabled in this initial release.
