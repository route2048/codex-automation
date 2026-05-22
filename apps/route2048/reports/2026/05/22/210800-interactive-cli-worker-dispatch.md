# Interactive CLI Worker Dispatch

Date: 2026-05-22 21:08 JST

## Goal

Implement the route2048 automation control-plane worker launcher so it starts normal interactive Codex CLI sessions from `codex-automation`, reuses a matching owner-area session, and keeps the scheduled heartbeat paused until the user explicitly attaches it.

## Implementation

- Added `worker-dispatch`, `worker-list`, and `worker-retire` commands to `apps/route2048/control_plane.py`.
- `worker-dispatch` starts `codex -C codex-automation ... <prompt>` through a PTY-backed Expect runner, not `codex exec`.
- Worker prompts are wrapped with control-plane boundaries and a completion sentinel.
- Matching active workers are reused by `owner_area`; different owner areas create separate CLI sessions.
- Registry writes use per-write temporary files to avoid local concurrent-write collisions.
- Registry command history redacts prompt bodies and stores only a short prompt digest.
- `CONTROL_PLANE.md`, `README.md`, and `state.json` now describe the paused interactive-CLI worker mode.

## Changed Files

- `README.md`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/control_plane.py`
- `apps/route2048/state.json`
- `apps/route2048/workers/registry.json`
- `apps/route2048/reports/2026/05/22/210800-interactive-cli-worker-dispatch.md`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`: passed
- `python3 apps/route2048/control_plane.py validate --json`: passed
- `python3 apps/route2048/control_plane.py worker-list --json`: passed with zero active workers
- `python3 apps/route2048/control_plane.py legacy-import --dry-run --compact --json`: passed
- New worker smoke: `smoke-cli-redacted-1` created session `019e4f94-ae34-7b21-9cd5-716d586f1c35`
- Reuse smoke: `smoke-cli-redacted-2` reused session `019e4f94-ae34-7b21-9cd5-716d586f1c35`
- Earlier multi-owner smoke also created a separate session for another owner area, proving owner-area separation.
- Session metadata check showed `source=cli` and cwd `codex-automation` for session `019e4f94-ae34-7b21-9cd5-716d586f1c35`.

## Open Issues

- The scheduled heartbeat remains paused by design. Do not recreate or attach the heartbeat until the user explicitly asks.
- Smoke worker entries were removed from `workers/registry.json` after verification so the runtime starts clean.
- Codex App visibility of CLI-created sessions depends on the app surfacing CLI session history; this implementation now produces normal `source=cli` sessions, matching manual CLI behavior as closely as the local CLI allows.

## Resume Instructions

To test another worker manually:

```bash
python3 apps/route2048/control_plane.py worker-dispatch --owner-area <area> --prompt '<task>' --sandbox read-only --json
```

To start actual maintenance later, first create or attach the paused heartbeat so it runs from `codex-automation`, then let it call `worker-dispatch` for bounded workorders.
