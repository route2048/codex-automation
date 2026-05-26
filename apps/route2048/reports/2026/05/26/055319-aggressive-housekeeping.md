# Aggressive Worker Housekeeping

Date: 2026-05-26T05:53:19+09:00

## Goal

Keep route2048 new discovery/fix work moving while reducing stale Codex App worker threads more aggressively. Cleanup should not compete with discovery as the single selected heartbeat action.

## Implementation Details

- Promoted worker cleanup into a `run-once` housekeeping phase that runs before normal lane selection.
- Added batch stale-result refresh requests with `--max-result-update-requests` and default `6`.
- Kept cleanup inside the existing route2048 control-plane heartbeat; no new heartbeat was introduced.
- Changed semantic cleanup so it can classify stale-result workers even when ordinary archive candidates also exist.
- Prevented the normal lane step from running a second cleanup pass after housekeeping.
- Updated operator summaries so multi-action runs count housekeeping archive and result-update work.
- Documented the new housekeeping behavior and tuning flags in `CONTROL_PLANE.md`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/26/055319-aggressive-housekeeping.md`

## Impact

Each heartbeat can now:

- run worker lifecycle cleanup first,
- archive high-confidence finished workers,
- ask multiple existing workers to refresh stale result JSON,
- continue into sync, integration, release, discovery, or fix dispatch in the same run.

This keeps new bug discovery active while making cleanup throughput higher than thread creation throughput.

## Test Results

- Passed: `python3 -m py_compile /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py`
- Passed: `git -C /Users/takatoshi/workspace/codex-automation diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md`
- Passed: `python3 apps/route2048/control_plane.py run-once --dry-run --max-semantic-worker-cleanup 0 --max-result-update-requests 0 --json`
  - Returned `multi_action` with `batch_mode=housekeeping_preview`.
  - With no cleanup candidates, the preview continued to the normal lane.
- Passed: `python3 apps/route2048/control_plane.py run-once --dry-run --max-semantic-worker-cleanup 1 --max-result-update-requests 1 --json`
  - Returned housekeeping plus the next normal lane.
  - Housekeeping selected 1 stale-result update candidate without stopping the run.

## Open Issues

- Semantic cleanup is still LLM-backed and can take roughly a minute even for a small batch.
- This implementation was verified in dry-run only; it did not archive threads or dispatch result-update prompts.
- The control-plane automation remains paused until explicitly activated.

## Resume Instructions

To preview active behavior without mutation:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py run-once --dry-run --max-semantic-worker-cleanup 2 --max-result-update-requests 2 --json
```

To run one actual heartbeat manually after approval:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --json
```
