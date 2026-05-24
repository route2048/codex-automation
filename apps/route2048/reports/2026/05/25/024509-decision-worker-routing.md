# Route2048 Control Plane Decision Worker Routing

- Date: 2026-05-25
- Workspace: `/Users/takatoshi/workspace/codex-automation`
- Branch: `master`

## Goal

Make approval-gated legacy findings visible as Codex App worker threads instead
of leaving them as numeric `approval_needed` backlog. The operator should be
able to open the relevant worker thread, read a natural Japanese explanation,
and reply there with questions or approval.

## Implementation Details

- Added `legacy_finding_decision` as a read-only workorder kind.
- Added approval-gate reason extraction so decision workers can explain why a
  finding needs human judgment.
- Added queue selection for approval-gated legacy proposals that do not already
  have a queue/workorder thread.
- Added a per-heartbeat cap, `--max-decision-dispatches`, defaulting to one
  decision-thread dispatch per batch.
- Added decision workorder and prompt builders. These workers may read minimal
  evidence and write only their deterministic result JSON; they may not edit
  product files or infer approval from silence.
- Updated digest counts and notification text so decision-thread backlog is
  separated from already worker-confirmed judgment items.
- Updated `CONTROL_PLANE.md` to describe the decision-worker lane and tuning
  flag.

## Changed Files

- `apps/route2048/control_plane.py`: scheduler, queue, workorder, prompt,
  digest, notification, and CLI flag changes for decision worker routing.
- `apps/route2048/CONTROL_PLANE.md`: operating contract update for
  approval-gated legacy finding decision workorders.

## Impact

- Future approval-gated legacy findings will be converted into visible worker
  threads when they do not already have a queue/workorder record.
- Existing worker-confirmed judgment items are unchanged; current live digest
  shows `approval_needed_legacy=0`, `waiting_queue_items=25`.
- Decision workers are read-only and do not change product source, staging
  refs, provider state, secrets, Docker, migrations, or commits.

## Tests

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py legacy-import --dry-run --compact --json`
- `python3 apps/route2048/control_plane.py validate --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json`
- Synthetic in-process check: monkeypatched one `security_or_secret` legacy
  finding and verified it selects `queue_and_dispatch_decision`, builds a
  `legacy_finding_decision` workorder, and emits a read-only worker prompt.
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md`

## Open Issues

- The current live product worktree still has blocked dirty entries unrelated
  to this change.
- Current approval-gated legacy backlog is already zero, so the new dispatch
  path was verified with a synthetic proposal rather than a live queued
  approval-needed finding.
- Existing `waiting_for_user` worker threads still depend on the worker writing
  an updated result JSON after a human reply; the control plane intentionally
  does not infer approval from raw chat text.

## Resume Instructions

1. Run `python3 apps/route2048/control_plane.py validate --json` and confirm
   `digest_counts.approval_needed_legacy` and `decision_workorders`.
2. If a live approval-gated legacy finding appears, run
   `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json`
   and confirm the selected action can become `queue_and_dispatch_decision`
   once management lanes are clear.
3. Keep decision-thread behavior read-only unless the operator explicitly asks
   the worker thread to continue within the same workorder boundary.
