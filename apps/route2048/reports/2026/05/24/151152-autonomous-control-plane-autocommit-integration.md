# Autonomous Control Plane Auto-Commit And Integration

Date: 2026-05-24T15:11:52+09:00

## Goal

Make the route2048 automation control plane more autonomous across audit,
fix, commit, integration, and staging release preparation without deploying
uncommitted working tree changes.

## Implementation

- Added a canonical checkout auto-commit lane:
  - classifies dirty `apps/route2048` entries by owner group;
  - auto-commits safe groups on `develop` with explicit pathspecs;
  - blocks `.env`, secrets, auth, payments, DB migrations, dependency
    manifests, provider/runtime state, and conflicted files;
  - runs `git diff --cached --check` and added-line secret scans before each
    auto-commit.
- Changed product worktree sync semantics:
  - canonical dirty files are no longer a global sync blocker;
  - automation worktree commits ahead of `develop` become integration
    candidates;
  - integration rebases onto current `develop` when needed, then fast-forwards
    canonical `develop`;
  - conflicts stop with a report instead of silent resolution.
- Added autonomous fix-worker scaffolding:
  - reviewed safe candidates can become `legacy_finding_fix` workorders;
  - fix workers may edit and commit only inside
    `codex-automation/.worktrees/route2048`;
  - control-plane owns merge/integration, staging promotion, and deploy.
- Relaxed staging release dirty-check policy:
  - dirty canonical checkout is now a warning because `release apply --ref
    staging --isolated` excludes uncommitted files;
  - release still blocks production, target-branch checkout, and `staging`
    ahead of `develop`;
  - release worker prompt now includes `release diff-plan --ref staging` and
    `release apply --test-base-ref <previous-staging-head> --isolated --yes`.
- Added `auto-commit` CLI command for direct lane inspection/execution.
- Updated `CONTROL_PLANE.md` to match the new autonomous flow.

## Operational Observations

- Ran a real `run-once` product worktree sync:
  - before: `52526c409961`;
  - after: `b15db319069f`;
  - report: `codex-automation/apps/route2048/reports/2026/05/24/150016-control-plane-run.md`.
- Ran a real `run-once` worker dispatch:
  - reused main worker session `019e55ab-1985-74b2-be72-809bba58dd31`;
  - workorder: `legacy-import-worker_revalidate_medium-20260521-artifact-enrichment-direct-openai-unmetered`;
  - report: `codex-automation/apps/route2048/reports/2026/05/24/150505-control-plane-run.md`.
- Synced the worker result:
  - status: `approval_required`;
  - queue status: `needs_user`;
  - report: `codex-automation/apps/route2048/reports/2026/05/24/150527-worker-sync.md`.
- Refreshed product sync state after synthetic tests:
  - report: `codex-automation/apps/route2048/reports/2026/05/24/150939-control-plane-run.md`.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py auto-commit --dry-run --json`
- `python3 apps/route2048/control_plane.py validate --json`
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json`
- Synthetic temp-git test:
  - auto-commit commits `reports/` and leaves `.env.local` blocked;
  - product worktree integration fast-forwards `develop`;
  - release status treats dirty checkout as non-blocking warning.
- `python3 .../deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release diff-plan --ref staging --json`
  - blockers: none;
  - selected ref: `staging`;
  - resolved commit: `b15db319069fe1a2a397f466417f28e3bfbe5935`;
  - uncommitted changes included: false.
- `git diff --check`

## Impact

The control plane can now continue when the human checkout is dirty, commit
safe manual/automation changes, integrate worker commits back into `develop`,
and prepare staging deploy from committed refs. It still avoids deploying
uncommitted changes directly.

## Open Issues

- No staging deploy was executed in this session because `develop...staging`
  is currently `0 0`; there is no release candidate.
- Conflict handling now stops with a report after an attempted rebase. A later
  enhancement can dispatch a dedicated conflict-resolution worker that writes a
  proposed resolution plan for approval.
- High-risk manual changes are intentionally left uncommitted until the control
  thread approves them or a narrower policy is added.

## Resume Instructions

1. Run `python3 apps/route2048/control_plane.py validate --json`.
2. Run `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json`.
3. If the dry-run selects a safe action, run `python3 apps/route2048/control_plane.py run-once --allow-staging-deploy --json`.
4. Use `--send-gmail` only when a real notification should be delivered.
