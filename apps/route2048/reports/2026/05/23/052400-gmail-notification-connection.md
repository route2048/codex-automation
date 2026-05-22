# Gmail Notification Connection

Date: 2026-05-23 05:24 JST

## Goal

Connect Gmail notifications to the route2048 automation control plane while keeping Gmail notification-only and preserving Codex App as the place for decisions and approvals.

## Implementation

- Added control-plane Gmail notification rendering to `apps/route2048/control_plane.py`.
- `run-once` now includes a notification preview in its JSON output.
- Passing `--send-gmail` sends the notification through the existing route2048 deploy/ops Gmail OAuth transport.
- Passing `--force-notify` bypasses dedupe for a deliberate resend.
- `notification_state.json` records delivered notification fingerprints, subjects, report paths, and Gmail message/thread ids.
- The control plane reads operator-local Gmail runtime config from the product worktree first, then from canonical `apps/route2048/deploy/ops/.runtime/gmail/` when the worktree lacks ignored runtime files.
- Gmail replies remain ignored. Bodies explicitly tell the user to make decisions in Codex App.

## Changed Files

- `README.md`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/control_plane.py`
- `apps/route2048/state.json`
- `apps/route2048/notification_state.json`
- `apps/route2048/reports/2026/05/23/052321-control-plane-run.md`
- `apps/route2048/reports/2026/05/23/052400-gmail-notification-connection.md`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py validate --json`: passed
- `python3 apps/route2048/control_plane.py run-once --sandbox read-only --json`: produced a dry-run Gmail preview with recipient configured
- `python3 apps/route2048/control_plane.py run-once --sandbox read-only --send-gmail --json`: sent one Gmail notification
- Re-running the same `--send-gmail` command returned `deduped` and did not send another message
- Product worktree `codex-automation/.worktrees/route2048`: clean

## Delivery

- Subject: `[route2048自動化] 承認待ち: 9件 / 自動修正停止中`
- Message id: `19e515b5bafc09ec`
- Thread id: `19e515b5bafc09ec`

## Open Issues

- The scheduled heartbeat is still paused and not connected to `--send-gmail`.
- The next step is to update the heartbeat definition so it runs from `codex-automation` and calls `run-once --send-gmail`.

## Resume Instructions

Preview without sending:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox read-only --json
```

Send notification:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox read-only --send-gmail --json
```
