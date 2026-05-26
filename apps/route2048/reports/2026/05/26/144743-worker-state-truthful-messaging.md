# Worker State Truthful Messaging

Date: 2026-05-26T14:47:43+09:00

## Goal

Stop the route2048 control plane from making a detached worker reservation look like a confirmed worker start or successful task execution.

## Implementation Details

- Added worker runner failure phase classification:
  - `codex_update_prompt`
  - `failed_before_thread`
  - `failed_before_completion`
  - `runner_lost_before_result`
  - `worker_runner_failed`
- When a detached runner result is `failed` or `lost`, queue items now move to `worker_infra_failed` with `needs_user=false`, `next_action=retry_worker`, and a bounded error summary.
- Added a `worker_infra_failed` control-plane action so the next heartbeat surfaces failed runners before pretending more work is progressing.
- Added `worker_start_state` to dispatch records and queue items so operator reports can distinguish:
  - runner reserved,
  - thread known,
  - worker completed,
  - failed before thread/completion/result.
- Updated operator/Gmail wording from `worker を起動` to `worker runner を予約` for asynchronous dispatch.
- Updated multi-action summaries so infrastructure failures do not end with a misleading "long-running worker is progressing" sentence when no new worker was reserved.
- Adjusted the interactive Codex expect runner to skip the Codex CLI update prompt instead of selecting the default update action.
- Documented the state wording contract in `CONTROL_PLANE.md`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/26/144743-worker-state-truthful-messaging.md`

## Impact

Future heartbeat output should say what is confirmed, not just what was attempted. If Codex CLI or the detached runner fails before writing a result JSON, the operator will see an automation-runner failure instead of assuming route2048 investigation, fixing, or staging deploy actually started.

## Test Results

- Passed: `python3 -m py_compile /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py`
- Passed: `git -C /Users/takatoshi/workspace/codex-automation diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md`
- Passed: `python3 apps/route2048/control_plane.py run-once --dry-run --max-semantic-worker-cleanup 0 --max-result-update-requests 0 --json`
  - Detected the four previously failed detached runner reservations as `worker_infra_failed`.
  - Operator message now says `worker runner の作業前/完了前失敗を 4 件検出`.
  - It no longer says those workers were successfully started.

## Open Issues

- This was verified in dry-run. The next real heartbeat will mark the current failed queue items as reported.
- Retry scheduling is still conservative: failed runner queue items are classified for retry, but this change focuses on truthful status reporting rather than automatic retry policy.

## Resume Instructions

To preview the failure-facing operator message:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py run-once --dry-run --max-semantic-worker-cleanup 0 --max-result-update-requests 0 --json | jq -r '.operator_message'
```
