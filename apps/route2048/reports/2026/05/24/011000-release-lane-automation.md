# Release Lane Automation

Date: 2026-05-24T01:10:00+09:00

## Goal

Extend the route2048 automation control plane so it can route committed `develop` changes into an automatic staging release lane, while keeping production approval-only.

## Implementation Details

- Added release-lane configuration for staging and prod to `control_plane.py`.
- Added `release-status` command for deploy readiness checks.
- Added staging release queue items and `staging_release` workorders.
- Added release worker prompts that:
  - require canonical `apps/route2048` to be clean and on `develop`;
  - require `develop` to be ahead of `staging`;
  - require `staging` not to be ahead of `develop`;
  - fast-forward the `staging` ref from `develop` without switching the editor checkout;
  - run route2048 `deployctl` validate, state doctor, release plan, release apply, smoke, and live-smoke.
- Added release result statuses:
  - `staging_deployed`
  - `staging_deploy_blocked`
- Added Gmail subject/body handling for staging release candidates, blocked releases, and deploy results.
- Updated the control-plane contract and state to document staging auto-deploy and prod approval-only policy.
- Updated the existing heartbeat automation prompt to call:
  `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --json`

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/state.json`
- `apps/route2048/reports/2026/05/24/011000-release-lane-automation.md`
- `$CODEX_HOME/automations/route2048-automation-control-plane-heartbeat/automation.toml`

## Impact

- The control plane can now detect committed staging deploy candidates.
- Staging deploy automation remains gated by clean `develop` and branch divergence checks.
- The editor checkout stays on `develop`; the release worker updates the `staging` ref directly.
- Production release apply remains blocked without explicit human approval.
- The heartbeat automation remains `PAUSED`; no live deploy was triggered by this implementation.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- `python3 -m json.tool apps/route2048/state.json` passed.
- `python3 -m json.tool apps/route2048/workers/registry.json` passed.
- `python3 apps/route2048/control_plane.py release-status --json` passed and reported the canonical checkout is blocked because it has uncommitted changes.
- `python3 apps/route2048/control_plane.py validate --json` passed.
- `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json` passed and returned `approval_needed` with no mutation.
- A synthetic in-process release workorder check passed: it built a `staging_release` workorder, included the staging release apply command in the prompt, and mapped `staging_deployed` to queue status `deployed`.

## Open Issues

- Current canonical `apps/route2048` is dirty, so release automation will not deploy until those changes are committed or cleaned up.
- The existing heartbeat automation is still paused. It must be resumed separately when the user wants the new release lane to run on schedule.
- Actual staging deploy execution was not run in this implementation turn.

## Resume Instructions

1. Review `python3 apps/route2048/control_plane.py release-status --json`.
2. Commit or clean the current `apps/route2048` working tree.
3. Ensure `develop` is ahead of `staging` and `staging` is not ahead of `develop`.
4. Run `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json`.
5. When ready, resume the heartbeat automation or run `run-once --allow-staging-deploy --send-gmail --json`.
