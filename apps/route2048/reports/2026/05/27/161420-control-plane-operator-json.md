# Control Plane Operator JSON

Date: 2026-05-27T16:14:20+09:00

## Goal

Prevent route2048 control-plane heartbeat summaries from mistaking sub-action Gmail preview state for the run-level Gmail delivery result.

## Implementation

- Added `--operator-json` for `digest` and `run-once`.
- The compact operator payload keeps `codex_app_message`, `operator_message`, `gmail_status_line`, `gmail_summary`, digest counts, final worker refresh status, and compact action summaries.
- The compact payload intentionally omits raw top-level `notification` and all nested `actions[].notification` objects.
- Updated the route2048 control-plane contract to make `run-once --operator-json --json` the heartbeat-facing command.
- Updated the existing route2048 control-plane heartbeat automation prompt to use the compact operator JSON and to read Gmail delivery only from `gmail_status_line` / `gmail_summary`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/26/193020-control-plane-runtime-truth-fixes.md`
- `apps/route2048/reports/2026/05/27/161420-control-plane-operator-json.md`

## Impact

Heartbeat output should no longer surface `actions[].notification.delivery_status=dry_run`. The run-level Gmail result remains available through the compact top-level fields, so a sent email should be reported as `Gmail: 送信済み message_id=...`.

The automation remains paused because it was paused before this change.

## Tests

- `python3 -m py_compile apps/route2048/control_plane.py`
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md`
- `python3 apps/route2048/control_plane.py run-once --dry-run --send-gmail --operator-json --json | jq '{keys: keys, has_raw_notification: has("notification"), has_actions: has("actions"), nested_notification_count: ([.. | objects | select(has("notification"))] | length), gmail_status_line, gmail_summary, action_count, actions}'`
- Imported `control_plane.py` and verified a payload with top-level sent Gmail plus nested sub-action dry-run renders `Gmail: 送信済み message_id=msg-123`, while compact actions contain no `notification`.

## Open Issues

- I did not run a live heartbeat with `--send-gmail`; the verification avoided sending another email or dispatching workers.
- The working tree still contains many unrelated runtime state changes and untracked workorder/report files that were not part of this implementation.

## Resume Instructions

When ready to test a live run, execute:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --operator-json --json
```

The expected operator-facing Gmail field is `gmail_status_line`. Do not use nested sub-action notification previews for delivery truth.
