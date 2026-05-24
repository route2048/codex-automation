# Worktree Commit Integration Loop

Date: 2026-05-24T23:43:48+09:00

## Goal

Make the single shared automation product worktree easier to drain frequently into canonical `apps/route2048` without creating many short-lived worker worktrees. The control plane should commit safe groups quickly, avoid partial commits for risky owner areas, and allow committed safe groups to integrate even when unrelated blocked leftovers remain dirty.

## Implementation Details

- Added JSON-aware `package.json` classification.
  - `package.json` remains blocked by default as a dependency manifest.
  - It is safe only when JSON comparison proves the top-level `scripts` object is the only semantic change.
  - Lockfiles and dependency, package manager, workspace, and engine changes remain blocked.
- Added a shared worktree commit-window guard.
  - Product worktree auto-commit is disabled while a running product-edit worker still owns the shared worktree.
- Added owner-group block propagation.
  - If one entry in an owner group is blocked, the rest of that owner group is held back too.
  - This prevents committing half of a DB/auth/deploy-shaped change while leaving the approval-gated part dirty.
- Relaxed product worktree integration.
  - Committed `codex/automation-route2048` changes can integrate into canonical `develop` when remaining dirty product worktree files are unrelated to the committed integration paths.
  - Dirty path overlap, required rebase with dirty state, and canonical dirty overlap still block integration.
- Updated `CONTROL_PLANE.md` with the new commit-window and integration rules.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/234348-worktree-commit-integration-loop.md`

## Impact

The control plane can keep using one shared automation worktree while draining safe completed work more frequently. It no longer blocks `client/package.json` when the diff is only a script addition, but it still blocks dependency or lockfile changes. It also avoids partial commits for owner areas that contain blocked entries.

Current dry-run classification showed:

- `client/package.json` is now committable because it only adds a script.
- Safe committable groups remain: `client`, `docs`, `misc`, `runtime`, and `tests`.
- `main` is held back because the same owner group contains a DB migration path.
- `deploy/shared-engine.env` remains blocked as a runtime/secret-looking path.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json`: passed
  - `client/package.json` appears in the committable `client` group
  - `main` group is held back due to the blocked Alembic migration
- `python3 apps/route2048/control_plane.py product-sync --dry-run --json`: passed
- `python3 apps/route2048/control_plane.py validate --json`: passed

## Open Issues

- This implementation does not auto-approve DB migrations, runtime env files, dependency updates, auth, payments, deploy provider state, or secrets.
- The current automation product worktree still has blocked leftovers, so only safe committed groups can be integrated automatically.
- A future improvement could add an explicit conflict-resolution worker for blocked owner groups after user approval.

## Resume Instructions

To preview what would be committed from the automation product worktree:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json
```

To let the heartbeat drain safe work, run:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --json
```
