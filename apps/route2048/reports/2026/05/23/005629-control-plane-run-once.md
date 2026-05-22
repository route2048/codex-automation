# Control Plane Run-Once Implementation

Date: 2026-05-23 00:56 JST

## Goal

Add a manual heartbeat-equivalent `run-once` path so the route2048 control plane can pick one safe finding candidate, create a workorder, dispatch one read-only interactive Codex CLI worker turn, and record state without starting the scheduled heartbeat.

## Implementation

- Added `run-once` to `apps/route2048/control_plane.py`.
- `run-once` imports at most one dispatchable legacy finding candidate at a time.
- Each run writes one workorder JSON under `apps/route2048/workorders/`.
- Each run dispatches one read-only worker through the existing interactive CLI worker path.
- Queue state is persisted in `apps/route2048/queue.jsonl`.
- Worker routing remains owner-area based, so matching owner areas resume the same session.
- Control-plane reports are written under `apps/route2048/reports/YYYY/MM/DD/`.
- The scheduled heartbeat remains paused; no automation definition was created or started.

## Changed Files

- `README.md`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/control_plane.py`
- `apps/route2048/state.json`
- `apps/route2048/queue.jsonl`
- `apps/route2048/workers/registry.json`
- `apps/route2048/workorders/*.json`
- `apps/route2048/reports/2026/05/23/*.md`

## Manual Runs

- Run 1 dispatched docs worker `019e505c-0551-7ab3-b265-67f58f305e9f`.
- Run 2 dispatched git worker `019e505e-90d2-7701-9491-4ab1411175a7`.
- Run 3 dispatched client worker `019e5061-3a8c-7ec3-a5c9-ba760680d91a`.
- Run 4 dispatched another client workorder and reused `019e5061-3a8c-7ec3-a5c9-ba760680d91a`.
- A follow-up dry-run returned `no_op`, confirming all currently dispatchable low/medium safe candidates were queued.

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py validate --json`: passed
- `python3 apps/route2048/control_plane.py worker-list --json`: passed, with 3 active workers
- Product worktree `codex-automation/.worktrees/route2048`: clean after read-only runs
- Session metadata for all three workers showed `source=cli` and cwd `codex-automation`

## Open Issues

- Gmail notification is still not wired into `run-once`.
- The scheduled heartbeat is intentionally still paused.
- Approval-needed findings are intentionally not dispatched by `run-once`.

## Resume Instructions

To run the control plane manually:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox read-only --json
```

To continue a worker manually, open the relevant Codex App worker thread or use the session id in `apps/route2048/workers/registry.json`.
