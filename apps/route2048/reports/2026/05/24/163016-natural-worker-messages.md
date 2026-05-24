# Natural Worker Messages

Date: 2026-05-24T16:30:16+09:00

## Goal

Make route2048 automation worker results easier to read by separating machine
state from human-facing prose. Worker result JSON now carries a
`user_message_ja` field for natural Japanese operator messages, while
`summary`, `status`, `recommendation`, and `next_action` remain structured
control-plane fields.

## Implementation Details

- Added `user_message_ja` to release, fix, and investigation workorder result
  schemas.
- Updated worker prompts so future workers write `user_message_ja` freely,
  without forced headings, internal status dumps, workorder ids, or result paths
  unless they genuinely help.
- Updated worker-sync normalization to preserve `user_message_ja` when present
  without changing digests for older result files that do not have the field.
- Updated worker-sync reports and Gmail notification bodies to prefer
  `user_message_ja` and fall back to `summary`.
- Updated notification dedupe for worker-sync to include the result digest.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/163016-natural-worker-messages.md`

## Impact

Future worker threads should end with a natural Japanese message for the user,
then the required completion sentinel on a separate line. Control-plane
notifications should show that natural message instead of raw
`status/queue/next/risk` blocks.

Existing result JSON files without `user_message_ja` still sync normally and
fall back to their current `summary`, so this change does not force old workers
to regenerate results.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- `python3 apps/route2048/control_plane.py worker-sync --workorder-id legacy-import-worker_revalidate_medium-20260521-chat-presets-api-unwired-and-untested --dry-run --json` returned `same result already synced`, confirming old synced results do not churn.
- `python3 apps/route2048/control_plane.py worker-sync --workorder-id legacy-import-worker_revalidate_medium-20260521-desktop-release-channel-unwired-to-tauri-updater --dry-run --json` parsed the pending old result successfully.
- A small import-level notification-body check confirmed `user_message_ja` is shown before the report link and decision note.

## Open Issues

- Already-written worker result files do not contain `user_message_ja`, so their
  first sync will still fall back to the older machine summary.
- The completion sentinel must remain visible in worker threads until the
  control-plane has another reliable completion detector.

## Resume Instructions

Next heartbeat can run normally. To verify the new behavior end to end, dispatch
a fresh low-risk revalidation worker and inspect its final worker message,
worker result JSON, worker-sync report, and Gmail preview/body.
