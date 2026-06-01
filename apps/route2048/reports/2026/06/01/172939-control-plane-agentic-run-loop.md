# route2048 Control-Plane Agentic Run Loop

## Goal

Make `run-once` stop behaving like a one-action state machine. The heartbeat should drain short control-plane work in order, then reach release and worker dispatch in the same run when gates allow it.

## Implementation Details

- Added per-heartbeat lane memory so dry-run and real runs do not repeat the same preview-only lane forever.
- Let short lanes continue even when the current action is a dry-run preview or a partial/blocked auto-commit result.
- Changed dry-run from a single-step preview into a bounded multi-step preview using the same `max_management_actions` budget as real runs.
- Allowed product worktree dirty-only sync blockers to continue into read-only discovery instead of globally stopping the heartbeat.
- Added read-only dispatch mode so dirty worktree follow-up can skip autonomous fix and decision dispatch while still allowing discovery/revalidation work.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/tests/test_worker_archive_sync.py`

## Impact

Before this change, the operator could see a short heartbeat that only reported auto-commit or worker-sync and then stopped, even though Codex had enough runtime budget to continue. After the change, a single run can progress through worker result sync, canonical auto-commit, product worktree integration/sync, housekeeping, staging release dispatch, and worker batch dispatch.

Dirty automation worktree state still blocks risky fix/release integration, but no longer starves read-only discovery when the only blocker is uncommitted product worktree changes.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py apps/route2048/tests/test_worker_archive_sync.py`
- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync`
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --operator-json --json --dry-run --disable-discovery-planner`
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --progress-jsonl --operator-json --json`

The real run completed six actions in one heartbeat: worker result sync, canonical auto-commit, product worktree integration, worker cleanup, staging release dispatch, and six fix worker dispatches.

## Open Issues

- Gmail was not sent during the verification run because the command intentionally omitted `--send-gmail` to avoid OAuth token noise.
- The canonical route2048 checkout still has auth/admin-related dirty files that are not auto-committed by the safety classifier.
- Seven worker runners were active after the verification run and should be collected by the next heartbeat.

## Resume Instructions

1. Re-run `python3 apps/route2048/control_plane.py status --json` from `/Users/takatoshi/workspace/codex-automation`.
2. Confirm worker runner results are written and synced.
3. Run the normal heartbeat command with `--send-gmail` after the Gmail OAuth token is refreshed.
