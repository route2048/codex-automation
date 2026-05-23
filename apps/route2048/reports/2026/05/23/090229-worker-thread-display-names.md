# Worker Thread Display Names

Date: 2026-05-23 09:02 JST

## Goal

Make route2048 automation worker threads easier to recognize in Codex App, Gmail notifications, and control-plane state.

## Implementation

- Added display-name helpers to `apps/route2048/control_plane.py`.
- Worker prompts now start with `Thread title: <display name>`.
- `worker-dispatch` accepts `--display-name`.
- `run-once` passes a generated display name for each workorder.
- Queue items, workorders, worker registry entries, dispatch history, run reports, and Gmail notification text now carry display names.
- Existing worker registry, queue, and workorder metadata were backfilled with readable display names.

## Naming Pattern

```text
route2048 / worker: <owner area> / <short finding title>
```

Examples:

- `route2048 / worker: docs / historical report files are untracked`
- `route2048 / worker: git / generated Playwright artifacts are tracked`
- `route2048 / worker: client / Tauri generated project files are tracked des...`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py validate --json`: passed
- `python3 apps/route2048/control_plane.py worker-dispatch --dry-run --owner-area smoke-title --display-name 'route2048 / worker: smoke / thread title check' --prompt 'Smoke only. Do not run.' --sandbox read-only --json`: passed
- `python3 apps/route2048/control_plane.py worker-list --json`: showed display names on all active workers

## Open Issues

- Codex CLI still does not expose a direct `--name` option for interactive sessions.
- This implementation uses the first prompt line as the Codex App naming hint. Existing already-created threads may keep their old app-side generated title until the app refreshes or the thread is resumed.

## Resume Instructions

For manual worker dispatch with an explicit name:

```bash
python3 apps/route2048/control_plane.py worker-dispatch --owner-area client --display-name 'route2048 / worker: client / focused task' --prompt '<task>' --sandbox read-only --json
```
