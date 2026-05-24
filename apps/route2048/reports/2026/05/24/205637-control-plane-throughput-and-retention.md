# Control Plane Throughput And Retention

Date: 2026-05-24T20:56:37+09:00

## Goal

Improve the route2048 automation control plane so routine heartbeats make more visible progress: sync completed worker results in bulk, surface decision/fix state in the digest, allow safe discovery findings to flow into autonomous fix workers, and add a non-destructive runtime retention path.

## Implementation

- `control_plane.py` now detects all unsynced workorder result JSON files and syncs them in one heartbeat step instead of stopping after the first result.
- Worker-sync notifications now collapse multi-result syncs into one human-facing summary.
- The digest now includes unsynced worker result count and unblocked autonomous safe-fix candidate count.
- Discovery workers may now return `safe_fix_candidate` for small, local, low/medium-risk findings with focused verification and no approval-gated product decision.
- The autonomous fix selector now accepts reviewed `discovery_scan` safe-fix candidates as well as legacy finding imports.
- Added `retention` command. By default it is read-only; `--apply-retention` archives old generated reports and detached worker runner artifacts under `codex-automation/.archive/route2048-runtime-retention` instead of deleting them.
- Updated the active heartbeat prompt and `CONTROL_PLANE.md` to match the new behavior.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `/Users/takatoshi/.codex/automations/route2048-automation-control-plane-heartbeat/automation.toml`

## Verification

- `python3 -m py_compile /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --max-worker-dispatches 5 --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py retention --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --max-management-actions 1 --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py validate --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py digest --json`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --max-worker-dispatches 5 --json`

The real one-step control-plane run synced three completed discovery results in one worker-sync action and did not dispatch more workers because `--max-management-actions 1` was used.

## Current State

- Validation is `ok: true`.
- Canonical route2048 checkout is clean on `develop`.
- Automation product worktree is clean on `codex/automation-route2048` and up to date with `develop`.
- Unsynced worker results are now `0`.
- Current digest shows `19` worker-confirmed decision items, `18` legacy approval-needed items, `0` unblocked safe-fix candidates, and `0` running workers.

## Open Issues

- There are no currently unblocked safe-fix candidates. The new safe discovery-to-fix path will apply to future worker results that explicitly classify a finding as `safe_fix_candidate`.
- Decision backlog remains large. A separate improvement should generate a concise operator-facing decision queue that groups items by lane and recommended decision.
- Existing generated reports and workorders remain untracked runtime artifacts. The new retention command can archive old artifacts after their keep window, but it does not replace a repo policy for which runtime files should be committed.

## Resume Instructions

Run `python3 apps/route2048/control_plane.py validate --json` from `/Users/takatoshi/workspace/codex-automation` to confirm health. Then run `python3 apps/route2048/control_plane.py digest --json` to inspect the current decision queue. If the user wants the next operational step, run the normal heartbeat command without reducing `--max-management-actions`.
