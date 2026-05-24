# Worker Lifecycle Cleanup Implementation

Date: 2026-05-24T23:17:31+09:00

## Goal

Add automatic cleanup for route2048 automation worker threads so completed or user-closed workers do not accumulate in Codex App. The control plane should retire the worker, close the queue item when appropriate, and archive the Codex thread only for high-confidence archive candidates.

## Implementation Details

- Added `worker-cleanup` control-plane command with read-only preview by default.
- Added `--apply-worker-cleanup` to mutate queue/registry state and set the Codex App `threads.archived` flag.
- Integrated worker lifecycle cleanup into `run-once` immediately after worker result sync.
- Added conservative classification rules:
  - protected control-plane, automation development, and self-review threads are never archived;
  - `running` and `needs_attention` workers are kept;
  - explicit user closure signals in Codex conversations can retire and archive the named worker;
  - retired workers can be archived;
  - `close_candidate` queue items can be closed and archived;
  - already archived and retired workers are ignored on later runs.
- Updated rollout parsing to read user/assistant message events from Codex JSONL without depending on byte-tail position, so large tool outputs do not hide recent user decisions.
- Updated heartbeat contract text and the installed heartbeat prompt to include worker lifecycle cleanup.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `/Users/takatoshi/.codex/automations/route2048-automation-control-plane-heartbeat/automation.toml` (outside this git repo)
- `apps/route2048/reports/2026/05/24/231731-worker-lifecycle-cleanup-implementation.md`

## Runtime Action Applied

Applied cleanup for worker thread `019e5a2f-4e64-78d2-bace-548874b5b008` because the control-plane conversation contained an explicit user closure signal.

- Queue item: `legacy-import-worker_revalidate_low-20260520-deploy-doc-manifest-inventory-drift`
- Queue status after cleanup: `closed_by_user`
- Worker status after cleanup: `retired_by_user`
- Codex App thread archived: yes
- Cleanup report: `apps/route2048/reports/2026/05/24/231613114785-worker-lifecycle-cleanup.md`

## Impact

Future heartbeat runs can automatically retire/archive high-confidence finished workers instead of leaving them in `waiting_for_user` forever. This keeps the Codex App thread list smaller and prevents closed worker threads from blocking their worker lane.

## Test Results

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py worker-cleanup --json`: preview is read-only and did not mutate state
- `python3 apps/route2048/control_plane.py worker-cleanup --apply-worker-cleanup --json`: archived `019e5a2f-4e64-78d2-bace-548874b5b008`
- SQLite verification: `threads.archived = 1` for `019e5a2f-4e64-78d2-bace-548874b5b008`
- Registry/queue verification: worker is `retired_by_user`; queue item is `closed_by_user`
- Second `worker-cleanup --json`: candidate count returned to 0 for the applied worker
- `python3 apps/route2048/control_plane.py validate --json`: passed
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json`: passed and stopped at read-only `worker_sync` preview for remaining unsynced results

## Open Issues

- There are still unrelated dirty runtime state files and untracked reports/workorders under `apps/route2048/`; these pre-existed this implementation work or were produced by operational runs.
- The dry-run `run-once` still reports unsynced worker result files. That is normal current operational state and was not force-synced in this implementation pass.

## Resume Instructions

To inspect cleanup candidates:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py worker-cleanup --json
```

To apply cleanup:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py worker-cleanup --apply-worker-cleanup --json
```

The scheduled heartbeat will run the same cleanup stage automatically through `run-once`.
