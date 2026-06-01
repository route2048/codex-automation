# Control Plane Progress Truth

## Goal

Make the route2048 control-plane heartbeat easier to trust after a rerun by separating reusable worker threads from live runner processes and by letting short management lanes progress farther in one heartbeat.

## Implementation

- Added `DEFAULT_MAX_MANAGEMENT_ACTIONS = 16` and wired the CLI default to it, so one heartbeat has enough room for canonical auto-commit, product worktree sync/integration, release evaluation, and worker dispatch in the same run.
- Added `worker_runtime_truth_summary()` to count live runner processes separately from reusable worker threads, stale running records, waiting workers, result-only workers, and needs-attention workers.
- Updated `status`, `worker-list`, and digest counts to expose `running_worker_processes`, `reusable_worker_threads`, and `stale_running_workers` instead of making `active` look like currently running work.
- Updated Codex App digest text to show reusable thread count alongside real running runner count.
- Improved dry-run auto-commit summaries so previews say how many commit groups would be committed instead of reporting `0` committed changes.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/tests/test_worker_archive_sync.py`
- `apps/route2048/reports/2026/06/01/163955-control-plane-progress-truth.md`

## Verification

- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_short_snapshot_mutations_continue_multi_action apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_default_management_budget_allows_commit_sync_and_dispatch apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_worker_runtime_truth_separates_reusable_threads_from_running_processes`
- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync`
- `python3 apps/route2048/control_plane.py status --json`
- `python3 apps/route2048/control_plane.py worker-list --json`
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --operator-json --json --dry-run`

## Results

- Unit tests passed: 48 tests.
- `status --json` now reports `active_workers=0`, `running_worker_processes=0`, `reusable_worker_threads=2`, and `stale_running_workers=0` for the current registry.
- `run-once --dry-run` now reports that canonical checkout has 9 commit groups planned instead of saying 0 commits happened.

## Open Issues

- The canonical product checkout currently has uncommitted route2048 changes. This patch does not commit or discard those product changes.
- Gmail OAuth is still a separate credential issue and was not changed here.

## Resume Instructions

Run a real control-plane heartbeat when ready. The expected next behavior is canonical auto-commit first, followed by product worktree sync once the canonical checkout is clean enough for the configured gates.
