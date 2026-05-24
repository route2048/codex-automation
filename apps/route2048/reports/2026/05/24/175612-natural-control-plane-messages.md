# Natural Control Plane Messages

Date: 2026-05-24T17:56:12+09:00

## Goal

Make route2048 control-plane explanations easier to understand by showing a
plain operator-facing message before internal action names, queue state, session
ids, or workorder details.

## Implementation Details

- Added `control_plane_operator_message()` to generate natural Japanese
  summaries for control-plane actions such as worker dispatch, result request,
  product worktree sync, auto-commit, release candidate, release blocker,
  approval-needed, and no-op.
- Updated control-plane run reports to include `## Operator Message` before the
  technical item/dispatch sections.
- Updated Gmail notification bodies to prefer the natural operator message for
  control-plane actions.
- Updated worker dispatch notification subjects from internal phrases like
  `worker継続` to action-oriented phrases such as `調査を継続依頼` and
  `調査を開始`.
- Documented the notification/report writing rule in `CONTROL_PLANE.md`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/175612-natural-control-plane-messages.md`

## Impact

Future control-plane notifications should read like:

`今回は global search ... を main 領域の既存 worker に任せました。worker は裏で進むので、control-plane は完了を待たずに終了します。次の heartbeat で結果を拾い...`

The underlying JSON fields, action names, queue states, session ids, and
workorder ids are still preserved in reports and state files for debugging.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- Import-level notification preview for `queue_and_dispatch` produced a natural
  Japanese body and an action-oriented subject.
- Import-level notification preview for `product_worktree_sync` produced a
  natural Japanese body.
- `python3 apps/route2048/control_plane.py run-once --dry-run --json` still
  selected the existing product worktree sync lane without mutating state.

## Open Issues

- Existing reports and already-sent Gmail notifications keep their old wording.
- Worker result notifications already use `user_message_ja`; this change only
  improves control-plane-authored explanations.

## Resume Instructions

Let the next heartbeat run normally. The next control-plane-authored report or
Gmail notification should include the new natural operator message first, with
technical details below it.
