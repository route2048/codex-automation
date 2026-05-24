# Async Worker Dispatch

Date: 2026-05-24T16:41:39+09:00

## Goal

Change the route2048 control plane so it schedules workers and then stops,
instead of waiting inside the heartbeat until each worker emits its completion
sentinel. This allows one heartbeat run to start multiple independent workers,
while later runs refresh runner state, sync result JSON, and schedule follow-up
actions.

## Implementation Details

- Added ignored runtime state under `apps/route2048/workers/runs/`.
- Added detached worker runner support via the internal `worker-runner` command.
- Changed `worker-dispatch` to start detached runners by default. The old
  blocking behavior remains available with `--wait-workers` for debugging.
- Worker registry entries now move to `running` while a detached runner is
  active, then return to `active` or `needs_attention` when the next control
  run refreshes runner result files.
- Queue items now track `worker_run_id` and `worker_run_status` so missing
  result recovery does not resume a worker while its runner is still active.
- `run-once` can dispatch a batch of independent workers with
  `--max-worker-dispatches`; product-editing fix workers are separately capped
  by `--max-fix-dispatches`.

## Changed Files

- `.gitignore`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/control_plane.py`
- `apps/route2048/reports/2026/05/24/164139-async-worker-dispatch.md`

## Impact

The control plane is now a scheduler/collector. It can start read-only
investigation workers in parallel by owner area, then exit quickly. Follow-up
heartbeats refresh detached runner status from `workers/runs/`, sync result
JSON when workers finish, and request missing results only after a runner is no
longer active.

Release workers remain one-at-a-time, and fix workers are capped separately to
avoid concurrent writes to the shared automation product worktree.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area smoke --prompt 'Write a short JSON-free smoke note only. Do not edit files.' --workorder-id smoke-detach-dry-run --dry-run --json` returned a detached-style dispatch payload with `runner_run_id`.
- `python3 apps/route2048/control_plane.py run-once --dry-run --json` still selected the pending worker-sync lane before any new dispatch.
- `python3 apps/route2048/control_plane.py worker-list --json` refreshed registry state successfully after the worker-list fix.

## Open Issues

- A newly created detached worker may not have a session id in the queue until
  the runner writes its result and the next heartbeat refreshes the registry.
  Existing worker resumes keep the session id immediately.
- Runtime files under `workers/runs/` are intentionally ignored and should be
  pruned by a future hygiene pass after a retention policy is chosen.

## Resume Instructions

Run the control plane once to sync the existing pending worker result, then run
it again to start the first asynchronous worker batch. Use `worker-list --json`
to refresh and inspect running worker state.
