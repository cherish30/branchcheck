# FreeHand source integration

Branchcheck's coordinator executes `python -m freehand` with `PYTHONPATH` pointing to a local FreeHand checkout. This uses the real upstream agent loop, providers and session implementation, rather than a reimplementation. FreeHand is MIT licensed; retain its license and notices if redistributing its code. Pi is a design influence, not a dependency or code base.

Upstream: https://github.com/microsoft/FreeHand

Initial inspected revision: `c6cf586ae2cf9819b6ac9084a6e5b9c9339fef23`.
Local checkout: `D:/AI/cv/FreeHand`. The coordinator records its source revision in each run report. No FreeHand source modifications are currently required: our development is the coordination and verification layer around its existing CLI.

## Setup

FreeHand currently requires Linux, macOS or WSL2. Use Python 3.11+ for Branchcheck. Native Windows is rejected before any agent run. Do not mix Windows Python with Linux executables. Inside WSL2, the local Windows paths are normally `/mnt/d/AI/cv/FreeHand` and `/mnt/d/AI/cv/branchcheck`.

```sh
# Inside Linux/WSL2, with Python 3.11+ available:
cd /mnt/d/AI/cv/branchcheck
python3.11 -m venv ~/.venvs/branchcheck
. ~/.venvs/branchcheck/bin/activate
python -m pip install -e /mnt/d/AI/cv/FreeHand -e .
python -m freehand --help
cp .env.example .env
```

Fill `.env` locally:

On the current machine, the editable installs and CLI smoke checks are already complete in Ubuntu at `/home/nian/.venvs/branchcheck` (Python 3.12). Activate it with `. ~/.venvs/branchcheck/bin/activate`. The commands above are for recreating the environment; a fresh Ubuntu installation may need its matching `python3.x-venv` package.

```dotenv
OPENROUTER_API_KEY=your-local-key
OPENROUTER_MODEL=provider/model-id
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
```

Use an actual OpenRouter model ID with tool calling support. `.env` is ignored by Git and is read as literal assignments, without shell expansion. Its values are passed to worker subprocesses, never written into task specifications or command arguments. The coordinator does not export them to the verifier environment. FreeHand tools inherit the worker environment; this is not a secret isolation boundary. Event logs, model sessions, source patches and test output remain private under the run directory; do not publish them without review. Run only on trusted code with suitable process/container isolation.

The current local `.env` uses `deepseek/deepseek-v4.1-flash-1017`. Set `OPENROUTER_REASONING_ENABLED=true` to pass OpenRouter `reasoning.enabled=true` through FreeHand's chat provider. The coordinator does not impose a fixed output-token cap.

### Windows loopback proxy from WSL

This machine has an HTTP proxy on Windows `127.0.0.1:7897`. WSL2's `127.0.0.1` is separate and cannot reach that listener. The small TCP bridge in `scripts/wsl_proxy_bridge.py` binds only the Windows WSL vEthernet IPv4 address and forwards to Windows loopback port 7897. In PowerShell, find that address with `Get-NetIPAddress -AddressFamily IPv4`, then start the bridge in a hidden window:

```powershell
$bridgeAddress = '172.18.208.1' # replace after WSL networking changes
Start-Process -FilePath 'D:\Codes\PycharmProjects\pythonProject2\Scripts\python.exe' `
  -ArgumentList @('D:\AI\cv\branchcheck\scripts\wsl_proxy_bridge.py', '--listen', $bridgeAddress, '--port', '7898') `
  -WindowStyle Hidden
```

Add `HTTPS_PROXY`, `HTTP_PROXY` and `ALL_PROXY` with value `http://<windows-wsl-address>:7898` to the ignored `.env`. These variables are inherited by FreeHand. The bridge is a local forwarding process, not an authentication layer; bind it only to the WSL vEthernet interface. If Windows/WSL network addresses change, restart it with the new address. Stop it when finished if you do not need it running.

On 2026-12-11, direct WSL requests returned 502/403, while Windows and WSL requests via this bridge returned HTTP 200. A real FreeHand smoke task then created and committed the requested file in 12.6 seconds. A second live run had two FreeHand workers commit separate files concurrently; pair verification and final combined verification passed. The first two-worker attempt exposed an untracked `__pycache__` left by an agent's Python self-check; FreeHand workers now inherit `PYTHONDONTWRITEBYTECODE=1`, and the rerun passed. These small tasks verify the execution path, not early-warning performance or savings.

## Small initial run

Create a disposable pagination fixture (the included tasks are specific to this fixture):

```sh
python -c "from pathlib import Path; from demo import seed; p=Path('.runs/fixture'); p.mkdir(parents=True); seed(p)"
branchcheck-run --repo .runs/fixture --base main \
  --tasks examples/tasks.json --output .runs/early-001 \
  --freehand-source /mnt/d/AI/cv/FreeHand --env-file .env
```

The example has two workers, each with two checkpoint tasks. A model may implement compatible changes immediately; this live example is not guaranteed to produce the synthetic regression. Tests use scripted changes to guarantee the failure/repair scenario without API calls.

For another repository, provide a JSON task specification with `command` (argument list) and `workers` (unique `name` and ordered `steps`). Dependencies for the target repository must already be installed. Only committed files from `--base` are included. The source checkout stays untouched. Each run needs a new output directory.

## Execution and evidence

1. Verify the base before spending model calls.
2. Create a coordinator clone and isolated worker clones at that exact base.
3. Run one task step per active worker concurrently. Workers must leave committed, clean checkpoints.
4. Fetch immutable heads, select interacting pairs, and validate temporary merged snapshots.
5. Send regression/conflict evidence and both branch diffs to one designated owner (the right worker in task order). Resume that worker's isolated FreeHand session. Individual test failures go to their own worker. Infrastructure failures stop the run.
6. Recheck, up to `--repair-rounds` (default 2) per stage. Run subsequent task steps only after this stage clears.
7. At the final stage check every pair, then merge all branches in task order and test that complete snapshot. A higher-order conflict/failure is reported for inspection, not automatically repaired in this version.

`run.json` contains checkpoint hashes, validation evidence, timings, worker outcomes, source revision and final status. A successful integration commit is retained in the coordinator at `validated-integration`; it is never merged or pushed to your original project automatically. FreeHand events/sessions are retained beneath `workers/freehand-home/`. Stdout and stderr share the event log, so do not assume every line is JSON. Agent calls have a wall deadline and a bounded turn/retry configuration. Process timeouts are not strict API spending limits.

## Comparison and current limits

Run the identical spec with a fresh directory and `--mode final-only` to defer verification and repair until all task steps finish. This still uses the same checkpoint barriers; it is not a baseline with independently free-running agents. Compare repeated runs on matched tasks/model/settings and inspect task correctness, total wall time, snapshot executions and repair outcomes. Token/cost extraction from FreeHand events is still pending. No real-model savings are claimed.

Current implementation is a barrier-based prototype. It does not inspect uncommitted work or interrupt a worker mid-turn. Python dependency selection, pairwise approximation, snapshot-export limitations and trusted-code assumptions still apply. A passing test suite can miss task violations or weakened tests; human review and stronger held-out checks remain necessary. Source clones and run artifacts are kept for inspection and need manual cleanup. There is no crash-resume coordinator yet.
