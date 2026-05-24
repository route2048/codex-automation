# Worker Lane Routing

## Goal

Allow route2048 automation workers to be routed by validated worker lanes instead of one coarse thread per owner area. This lets `main` split into independent lanes such as quota, agent-runtime, chat/artifacts, and projects/sources while preserving serialization inside each lane.

## Implementation

- Added a catalog-backed worker lane model in `control_plane.py`.
- Added `dispatch_worker_lane`, `conflict_key`, `lane_label`, and `allowed_paths` enrichment for queue items and workorders.
- Changed worker reuse and blocking from broad `owner_area` to lane `conflict_key`.
- Added deterministic lane inference from known path prefixes and keywords, with allowlist validation for explicit `--worker-lane`.
- Split discovery lanes so `main` can run multiple read-only discovery workers independently.
- Added worker registry/run metadata for `worker_lane` and `conflict_key`.
- Updated `CONTROL_PLANE.md` to document lane routing and manual dispatch syntax.

## Changed Files

- `codex-automation/apps/route2048/control_plane.py`
- `codex-automation/apps/route2048/CONTROL_PLANE.md`
- `codex-automation/apps/route2048/reports/2026/05/24/195651-worker-lane-routing.md`

## Verification

- `python3 -m py_compile /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py validate --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py digest --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py worker-dispatch --dry-run --owner-area main --worker-lane main-quota-usage --prompt 'dry run lane routing check' --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py worker-dispatch --dry-run --owner-area main --worker-lane client-app-routes --prompt 'dry run invalid lane check' --json`
- Read-only selector probe confirmed the next batch can choose separate lanes: `main-projects-sources`, `main-agent-runtime`, `main-quota-usage`, `main-chat-artifacts`, and `client-native-shell`.

## Results

- Valid `main` lane dry-run produced `worker_lane=main-quota-usage` and `conflict_key=main/quota-usage`.
- Invalid cross-owner lane dry-run failed as expected: `client-app-routes` cannot be used for `main`.
- Existing legacy queue items now surface inferred worker lanes in digest output.

## Open Issues

- Existing queue and registry runtime files still contain old coarse owner-area entries. They are handled by fallback routing and were not rewritten in bulk.
- This does not launch live workers; it changes the scheduler so future heartbeat dispatches use lane conflict keys.

## Resume Instructions

Run `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --max-worker-dispatches 5 --json` from `codex-automation` after pending worker result syncs are ingested to preview real dispatch. Then run the heartbeat normally to let lane-based workers start asynchronously.
