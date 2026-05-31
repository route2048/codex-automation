# Autonomous Commit Policy Root Fix

## Goal

Make route2048 control-plane treat dirty canonical checkout and automation product worktree changes as AI-agent commit leftovers by default, while keeping execution/deploy/provider/Auth0/DB/dependency/secret gates intact.

## Implementation

- Changed auto-commit blocking so auth, payments, DB/migration, dependency, deploy, and provider paths are commit-eligible but recorded as execution-gated entries.
- Kept commit blockers for conflict states, ignored/generated paths, and secret/runtime credential-looking content.
- Added execution-gate metadata to auto-commit status, reports, and public payloads.
- Relaxed false-positive OpenAI env-name secret detection while still blocking OpenAI secret-looking values.
- Updated operator text from "safe changes" to "uncommitted changes" so the UI no longer implies a deploy/execution approval.
- Made worker lifecycle cleanup read only recent rollout JSONL tails and skip conversation-log scans for already archived/retired/closed workers.
- Documented the policy in CONTROL_PLANE.md.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 -m unittest apps.route2048.tests.test_worker_archive_sync`
- `python3 apps/route2048/control_plane.py auto-commit --json`
- `python3 apps/route2048/control_plane.py product-auto-commit --json`
- `python3 apps/route2048/control_plane.py product-sync --json`
- `python3 apps/route2048/control_plane.py worker-cleanup --dry-run --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --operator-json --json --progress-jsonl --max-management-actions 1 --max-worker-dispatches 1 --max-discovery-dispatches 0 --max-fix-dispatches 0`
- `python3 apps/route2048/control_plane.py status --json`

## Observed Results

- canonical `/Users/takatoshi/workspace/apps/route2048`: develop `56e7ecf0`, clean.
- automation worktree `/Users/takatoshi/workspace/codex-automation/.worktrees/route2048`: `codex/automation-route2048` `56e7ecf0`, clean.
- product worktree and canonical are up to date with each other.
- housekeeping dry-run improved from about 243 seconds to under 1 second after lifecycle cleanup avoided full historical session scans.
- route2048 develop is 9 commits ahead of staging, so staging release remains the next deploy lane candidate.

## Open Issues

- Gmail OAuth is separate from this change and still depends on token refresh state.
- Staging deployment is still gated by the normal release worker lane; this change only ensures committed, clean source state before that lane runs.
- Test dependency failures inside product worker tasks should now be reported as verification environment failures rather than preventing commit of completed source changes.

## Resume

Next heartbeat should see no canonical/product dirty blockers, can dispatch the staging release candidate, and can continue discovery/fix work while keeping high-risk execution gates separate from commit bookkeeping.
