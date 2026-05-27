# Control Plane Progress And Runner Hardening

Date: 2026-05-27T16:46:45+09:00

## Goal

Make route2048 control-plane heartbeats easier for the supervising LLM to observe while they are running, and reduce detached worker failures caused by Codex CLI update prompts.

## Implementation Details

- Added optional `--progress-jsonl` for `run-once`. Progress events are written to stderr as JSONL, leaving the final `--json` stdout payload parseable.
- Added `phase_timings` to compact operator JSON so slow phases remain visible after completion.
- Wrapped `run-once` management phases with timing events for critical preflight, housekeeping, control steps, final worker refresh, report writing, and Gmail notification.
- Hardened interactive worker runner startup by passing update-check disabling config overrides and environment hints, and by waiting for the full update prompt before choosing the Skip option.
- Made invalid worker result JSON a reportable automation infrastructure failure instead of allowing schema validation to crash `run-once` before operator JSON is returned.
- Updated `CONTROL_PLANE.md` and the paused heartbeat automation prompt to use `--progress-jsonl`.

## Changed Files

- `apps/route2048/control_plane.py`: progress recorder, operator timing output, worker update-prompt hardening, invalid result JSON handling.
- `apps/route2048/CONTROL_PLANE.md`: heartbeat/operator contract updated for progress JSONL and worker startup truth.
- `apps/route2048/reports/2026/05/27/164645-control-plane-progress-runner.md`: this handoff report.
- Codex automation `route2048-automation-control-plane-heartbeat`: prompt updated through the automation API; status preserved as `PAUSED`.

## Impact

Future heartbeat runs can show live phase progress without process probing. If a worker writes a malformed result JSON, the control plane now surfaces it as `worker_infra_failed` and continues producing compact operator JSON. Worker dispatch commands now include update-check suppression, and the TUI automation skips update prompts more deliberately.

## Tests

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area client --worker-lane client-native-shell --prompt 'dry run prompt' --dry-run --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --send-gmail --progress-jsonl --operator-json --json > /tmp/route2048-operator-json.out 2> /tmp/route2048-progress-jsonl.err`
  - stdout parsed as JSON.
  - stderr contained progress JSONL.
  - compact operator JSON contained `phase_timings`.
  - current malformed worker result was reported as `worker_infra_failed` instead of crashing.

## Open Issues

- This did not run a live heartbeat with Gmail send because the automation remains paused.
- Existing runtime state still contains unrelated dirty and untracked queue/workorder/report files.
- Update prompt suppression is verified at command/config level and by dry-run dispatch output; the next live detached worker run should confirm no `codex_update_prompt` failures recur.

## Resume Instructions

Run one live heartbeat after review:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --progress-jsonl --operator-json --json
```

Confirm that progress JSONL appears before final JSON, `gmail_status_line` reports the real Gmail state, and newly dispatched workers do not fail with `codex_update_prompt`.
