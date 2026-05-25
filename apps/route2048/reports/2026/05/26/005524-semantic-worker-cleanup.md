# Semantic Worker Cleanup

Date: 2026-05-26T00:55:24+09:00

## Goal

Reduce stale route2048 automation worker threads by reading worker conversation
history, detecting threads that are semantically complete, and avoiding global
stalls when queue/result metadata is stale.

## Implementation

- Added a read-only LLM semantic worker cleanup judge to
  `codex-automation/apps/route2048/control_plane.py`.
- The judge classifies worker threads as complete, integration-ready,
  result-update-needed, still waiting, still working, or unclear.
- Auto-archive remains gated by structured state: terminal queue/result state,
  committed fix/merge result, or a commit already reflected in canonical
  `develop`.
- Added a result-update path that resumes the same worker thread only to refresh
  stale result JSON when the conversation says implementation finished but the
  queue still shows an old `needs_user` state.
- Updated `CONTROL_PLANE.md` to document semantic cleanup, stale result refresh,
  and reflected-commit archival.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `worker-cleanup --dry-run --max-semantic-worker-cleanup 6 --json`
  identified stale result metadata without archiving unsafe threads.
- `run-once --dry-run --max-management-actions 1 --max-semantic-worker-cleanup 2 --json`
  selected `request_worker_result_update`.
- `run-once --max-management-actions 1 --max-semantic-worker-cleanup 2 --json`
  resumed worker `019e55ab-1985-74b2-be72-809bba58dd31`.
- The worker updated
  `workorders/legacy-import-worker_revalidate_medium-20260521-llm-proxy-stream-buffers-full-response.result.json`
  from stale `approval_required` to `fix_committed`.
- `worker-sync --result-file ... --json` moved that item to `commit_ready`.
- `worker-cleanup --apply-worker-cleanup --disable-semantic-worker-cleanup --json`
  closed and archived that thread because commit
  `61b3ef214d61bd5c19cd85dd4da4ae6c4f4b069e` is already contained in canonical
  `develop`.

## Impact

- The control plane can now distinguish "please implement -> implemented" stale
  worker conversations from true approval waits.
- It no longer blindly archives conversation-only completions; it first requests
  a result JSON refresh or waits for integration evidence.
- Repeated cleanup of already-recorded archived workers is suppressed using the
  worker registry `thread_archived_at` field.

## Open Issues

- Several older worker threads still need result JSON refresh; the next
  heartbeats can process them in bounded batches.
- `apps/route2048/reports/2026/05/26/001946-staging-access-log-audit.md` is
  currently an untracked canonical product report and may be auto-committed by a
  later control-plane auto-commit lane if it remains safe.

## Resume Instructions

Run:

```bash
cd /Users/takatoshi/workspace/codex-automation
python3 apps/route2048/control_plane.py worker-cleanup --dry-run --max-semantic-worker-cleanup 6 --json
python3 apps/route2048/control_plane.py run-once --max-management-actions 1 --max-semantic-worker-cleanup 6 --json
```

Expect semantic cleanup to request stale result updates first. Once those result
JSON files sync to `fix_committed` or another terminal state, worker cleanup can
archive reflected-complete threads.
