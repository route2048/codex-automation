# Control Plane Discovery Throughput

## Goal

Fix the route2048 control-plane behavior where repeated heartbeats could report only state checks and stop launching new exploration or autonomous fixes after completed same-day discovery and stale waiting worker records accumulated.

## Implementation

- Changed same-day discovery gating so a lane is blocked only while a same-day discovery is still active.
- Added follow-up discovery ids using stable `-r2`, `-r3`, etc. suffixes when the first same-day lane scan has already completed.
- Added a fix-specific lane blocker that only treats live running workers as autonomous-fix blockers.
- Left release/integration edit blockers conservative.
- Updated `CONTROL_PLANE.md` to document repeated same-day discovery rounds and non-running waiting worker behavior.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/tests/test_worker_archive_sync.py`
- `apps/route2048/reports/2026/06/01/161356-control-plane-discovery-throughput.md`

## Impact

The digest now shows safe fix candidates as dispatchable again, and current-state discovery can produce a follow-up item such as `discovery-20260601-runtime-session-orchestration-r2` instead of returning no discovery candidate solely because the lane already ran once today.

Waiting or needs-attention workers still remain visible to the operator, but they no longer freeze unrelated autonomous safe-fix candidates when there is no live runner.

## Verification

- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_completed_same_day_discovery_allows_followup_round apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_active_same_day_discovery_still_blocks_duplicate_round apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_waiting_worker_does_not_block_autonomous_fix_candidate apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_running_worker_blocks_autonomous_fix_candidate_same_lane apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_discovery_planner_fallback_selects_multiple_candidates apps.route2048.tests.test_worker_archive_sync.WorkerArchiveSyncTests.test_new_discovery_gets_batch_slot_before_legacy_revalidation`
  - Result: passed, 6 tests.
- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync`
  - Result: passed, 45 tests.
- `python3 apps/route2048/control_plane.py digest --json`
  - Result: digest succeeded.
- Import check of `build_control_plane_digest()`
  - `safe_fix_candidates_unblocked`: `20`
  - `next_discovery`: `discovery-20260601-runtime-session-orchestration-r2`

## Open Issues

The current canonical route2048 checkout has unrelated dirty admin/deploy files that the next heartbeat will prioritize for auto-commit before worker dispatch. Gmail OAuth status was not part of this change.

## Resume Instructions

Run the normal heartbeat after reviewing the unrelated canonical dirty files:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --progress-jsonl --operator-json --json
```
