# Dual Dirty Reconciliation

Date: 2026-05-24T15:37:17+09:00

## Goal

Allow the route2048 automation control plane to handle dirty canonical checkout
state and dirty automation product worktree state without silently mixing edits
or blocking every safe autonomous lane.

## Implementation Details

- Generalized the existing canonical checkout auto-commit classifier so it can
  classify and commit safe dirty groups in any selected git worktree.
- Added an automation product worktree auto-commit lane for
  `codex-automation/.worktrees/route2048` on `codex/automation-route2048`.
- Added the `product-auto-commit` command for direct dry-run and real execution.
- Updated `run-once` so safe canonical dirty groups are committed first, safe
  automation product worktree dirty groups are committed next, and then normal
  sync/integration/release/worker selection continues on later runs.
- Relaxed product worktree integration so canonical dirty files no longer block
  integration when their paths are disjoint from the committed worker-change
  paths.
- Added path-overlap detection so integration still stops when canonical dirty
  files overlap the product worktree integration paths.
- Added Gmail subject/body handling for product worktree auto-commit events.
- Updated `CONTROL_PLANE.md` with the dual-dirty operating contract.

## Changed Files

- `apps/route2048/control_plane.py`
  - Added reusable dirty auto-commit helpers.
  - Added automation worktree auto-commit command and run-once lane.
  - Added disjoint canonical-dirty integration safety gate.
  - Added validation and notification support.
- `apps/route2048/CONTROL_PLANE.md`
  - Documented the product worktree dirty auto-commit lane and dual-dirty order.

## Impact

Safe automation worker leftovers no longer leave the product worktree in a
permanently blocked dirty state. Manual dirty files in the canonical checkout
can coexist with committed automation worktree integration when the touched
paths are disjoint. Overlapping dirty paths remain fail-closed.

## Tests

- `python3 -m py_compile codex-automation/apps/route2048/control_plane.py`
- `python3 codex-automation/apps/route2048/control_plane.py auto-commit --dry-run --json`
- `python3 codex-automation/apps/route2048/control_plane.py product-auto-commit --dry-run --json`
- `python3 codex-automation/apps/route2048/control_plane.py product-sync --dry-run --json`
- `python3 codex-automation/apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json`
- `python3 codex-automation/apps/route2048/control_plane.py validate --json`
- `git -C codex-automation diff --check`
- Synthetic temporary git worktree test:
  - product worktree safe dirty auto-commit succeeds.
  - product worktree committed changes integrate while canonical dirty paths are
    disjoint.
  - product worktree integration blocks when canonical dirty paths overlap the
    integration paths.

## Open Issues

- Overlapping dirty paths still stop with a report instead of launching a
  dedicated conflict-resolution worker. This is intentional for the first
  safety implementation.
- High-risk dirty paths remain approval-gated and are not auto-committed.

## Resume Instructions

If continuing this work, start by running:

```bash
python3 codex-automation/apps/route2048/control_plane.py validate --json
python3 codex-automation/apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json
```

Next useful enhancement: add a conflict-resolution workorder lane for overlap
cases so a worker can produce a concrete diff and approval request instead of
only reporting the blocked paths.
