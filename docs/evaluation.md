# Evaluation, 2026-12-11

## External benchmark smoke probe

Two CooperBench Jinja gold-patch pairs were materialized as separate commits and tested in a disposable Docker container. Base, each feature with its own tests, and the clean merge with each feature's tests all passed. These are external negative examples; no Agent-generated patch, integration regression, early warning or repair was measured. The D-drive reports, environment notes and reproduction command are in [benchmark selection](benchmarks-2026.md).

## Checkpoint iteration

### Nonblocking verification

The FreeHand event reader now queues a commit hash without running tests. One verifier thread checks the current pair snapshot and discards a result when either head changes before completion. A check of the same head tuple is reused. The stage boundary still checks current heads before feedback. A JSONL timeline records observation, check start, regression detection, feedback readiness and delivery, worker start and finish. Delayed-check synchronization tests prove an unrelated worker can progress while verification is held, and an old failed snapshot cannot be delivered after a newer commit.

In a live controlled run using DeepSeek, scripted worker commits were observed at 5.86 and 5.88 seconds, validation began at 6.03 seconds, the first regression was recorded at 12.19 seconds, and repair feedback was delivered at 20.61 seconds. FreeHand committed the fix and the combined snapshot passed at 56.43 seconds. Both scripted worker turns had ended by 6.36 seconds in this particular run, so it does not demonstrate an alert before the agents finish their turns. The synchronization test establishes that the implementation can check while another worker is active. This run preceded the duplicate-head reuse change.

The FreeHand adapter now reads headless JSON events and checks committed HEADs after tool calls. An offline synchronization test proves that the A+B integration regression is recorded while the client worker remains active. The agent receives feedback after its current turn ends, because a second process must not edit the same checkout concurrently. The stage-end check still revalidates current heads, so a checkpoint alert does not substitute for final validation.

`python experiments.py` replays the same three scripted pagination commits under final-only, all-pairs early, and dependency-selected early policies. In one run the first alerts occurred at 11.454 s, 9.391 s, and 8.422 s respectively. Selected pair checks were 3, 9, and 5. Snapshot executions were 7, 9, and 9. Each policy found the one known regression. Timing is dominated by tiny local tests and scheduling noise. Early checks executed more snapshots than final-only in this case. The script saves raw rows to the ignored `reports/three-policy-results.json`; these values are a smoke comparison, not a speedup estimate.

A controlled live repair run used scripted A/B commits, then sent the failing combination to FreeHand with `meta/muse-ember-1.1:free`. FreeHand changed the client condition and its local test passed. OpenRouter returned HTTP 429 before FreeHand committed. A later manual session resume committed the fix, and a separate pair verification passed. This first run did not finish automatically.

With the user-selected `deepseek/deepseek-v4.1-flash-1017` and OpenRouter `reasoning.enabled=true`, the second controlled run completed automatically in 45.97 s. The two scripted worker commits produced an integration regression. FreeHand repaired `client.py`, committed `519141f`, and the coordinator's pair and final combined checks passed. The script-created initial conflict is part of the fixture, so this establishes a real model repair and verification path, not reliable end-to-end coding performance. The private run report is `.runs/live-repair-003/run/run.json`.

## Current iteration: conservative import handling and persistent reuse

Twelve regression tests and the demo passed. The eight synthetic selector scenarios ran twice each. All 14 regression occurrences were found, with zero observed misses. Selection checked 24 of 48 pairs and executed 74 instead of 112 snapshots (33.9% fewer executions). The earlier aliased `__import__` case is now conservatively selected by detecting references to dynamic-loading primitives, including references assigned to variables. This improves fixture recall at the cost of checking more pairs. Arbitrary indirect loading, hidden configuration and higher-order interactions remain outside the completeness guarantee.

Raw selector data is in `benchmark-v3-results.json`. One exhaustive run had an extreme 909.718-second wall-time outlier during a host/tool interruption. The cause of the full delay was not isolated. The timings are preserved for audit and must not be used as speedup evidence. Execution counts and asserted fixture verdicts are still available.

The checkpoint cache audit compares three fresh checks against three checks using an opt-in persistent cache. The middle checkpoint commits a change to one agent branch; the last repeats it. Fresh runs execute 4+4+4 snapshots. Cached runs execute 4+2+1 snapshots, with 0+2+3 cache hits. All pair verdicts match. Thus this fixture saves 5 of 12 executions (41.7%). The failing combined snapshot is re-executed each time. See `cache-audit.json` and reproduce with `python benchmark.py --cache-audit`.

Cache tests also cover command changes, environment-tag changes, new branch trees and corrupt files. Environment tags must be updated for external state and dependency changes; cached passes are unsuitable for flaky or time-dependent checks. No live-agent or real-history evaluation was added in this iteration.

## Previous iteration, retained for comparison

Synthetic fixture audit on Windows, Python 3.12.6. No live agents or real Git history were used.

Run `python benchmark.py --repeats 2` to reproduce. Full local evidence is in `reports/benchmark.json`; the compact measured data is in `docs/benchmark-results.json`.

| Metric | Dependency selection | Exhaustive pairs |
| --- | ---: | ---: |
| Selected pairs | 18 | 48 |
| Snapshot executions | 62 | 112 |
| Wall seconds including planning | 40.592 | 62.189 |

Eight scenarios were each repeated twice, alternating policy execution order. Exhaustive checking found 14 regression occurrences. Selection found 12 and missed 2, both repetitions of the intentionally unsupported aliased-runtime-import scenario. Fixture regression recall is 85.7%. The seven other scenario types have no observed misses. All failures are checked against predeclared fixture expectations so a broken fixture cannot silently count as a selector success.

Selected pairs decreased by 62.5%, snapshot executions by 44.6%, and measured wall time by 34.7%. These percentages describe this tiny synthetic suite only. Startup, filesystem and OS-cache noise affect the timings. No production speedup, statistical confidence, general recall guarantee, agent-token reduction or earlier-in-wall-time discovery claim follows from these numbers.

## Iteration

The original implementation selected 0 pairs in the shared-consumer scenario, missing a regression between separately changed sibling modules. The new implementation selects the interacting pair by reverse dependency reachability. This was compared directly against the previous committed implementation.

Reading a single archive per Git snapshot replaces per-file `git show` processes. This optimization has not been separately ablated; the table compares current selection policies, not old and new implementation speed.

Missing executables now produce execution errors. A failed base makes the CLI fail even when all pairs were skipped. Report writes use atomic replacement, and watch identity excludes timing metadata so polling does not rerun checks solely because planning took a different amount of time.

## Related system designs

- Gas Town uses isolated worker workspaces and verification gates in its merge queue. Branchcheck applies pair selection and verification to committed snapshots before integration. https://github.com/gastownhall/gastown
- Symphony specifies immutable task identity, state reconciliation and observable execution. Branchcheck keeps exact Git identities, separates execution failures from test failures and publishes completed reports atomically. https://github.com/openai/symphony/blob/main/SPEC.md

## Remaining evaluation

Real historical branch combinations, independent projects, higher-order interactions, actual agent runs, long-running checks, and repeated timing measurements on representative workloads remain unverified. All-pairs is an oracle only for pairwise failures detected by the supplied check command. It does not establish semantic correctness or detect failures absent from tests.
