# Change-set Auto-commit Classifier

## Goal

Make route2048 control-plane auto-commit safer for full autonomous operation by preventing partial commits when one file in a larger intent/change-set is approval-gated.

## Implementation

- Added bounded path/diff based intent extraction for dirty entries in `apps/route2048/control_plane.py`.
- Changed auto-commit classification from owner-group-only blocking to blocked-anchor change-set blocking.
- Added deterministic block priority so DB migration anchors are evaluated before secret/runtime-looking anchors.
- Kept unrelated safe change-sets committable so one blocked decision does not stall the full loop.
- Updated `apps/route2048/CONTROL_PLANE.md` to document inferred change-set behavior.

## Impact

For the current automation product worktree dry-run, the blocked items are now grouped as:

- `main/llm-accounting-outbox`
- `deploy/shared-engine`

Related tests/docs/source files are held with those blockers, while unrelated safe groups such as native shell, search, runtime copilot, and smaller main groups remain committable.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py validate --json`
- `python3 apps/route2048/control_plane.py auto-commit --dry-run --json`
- `python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json`
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md apps/route2048/reports/2026/05/25/021230-change-set-auto-commit-classifier.md`

Validation passed. Canonical checkout dry-run is clean/current. Product worktree dry-run confirmed `blocked_count: 18`, blocked groups `deploy/shared-engine` and `main/llm-accounting-outbox`, and 18 remaining committable groups are still available.

## Open Issues

The repository already had unrelated dirty control-plane state, report deletions, and runtime files before this change. I did not clean or commit those unrelated changes in this implementation pass.

## Resume Instructions

Run:

```bash
python3 apps/route2048/control_plane.py validate --json
python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json
python3 apps/route2048/control_plane.py auto-commit --dry-run --json
```

If the dry-run grouping still looks correct, the normal heartbeat can continue the autonomous commit/integration loop.
