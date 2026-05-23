# Manual TUI Worker Dispatch

Date: 2026-05-23T19:20:14+09:00

## Goal

Make route2048 automation workers behave like manually opened Codex CLI
threads so worker conversations can appear under the `codex-automation`
project with readable names.

## Implementation Details

- Changed worker dispatch from `codex ... <prompt>` to opening the interactive
  TUI with no prompt argument, then sending the wrapped worker prompt via
  bracketed paste and Enter.
- Split the completion sentinel in the worker prompt so the exact sentinel does
  not appear in the echoed prompt body before the worker finishes.
- Added post-dispatch Codex thread title registration in local Codex metadata:
  `state_5.sqlite` and `session_index.jsonl`.
- Retired the old hidden worker sessions in `workers/registry.json` so future
  owner-area work starts with the new visible-session path.
- Preserved the active real client worker created by the new path:
  `019e5454-4851-7021-9371-77521c99ec74`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/state.json`
- `apps/route2048/workers/registry.json`
- `apps/route2048/queue.jsonl`
- `apps/route2048/workorders/*.json`
- `apps/route2048/workorders/*.result.json`
- `apps/route2048/notification_state.json`
- `apps/route2048/reports/2026/05/23/*.md`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py validate --json`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area visibility-smoke ... --dry-run --json`
- Real smoke worker created session `019e5453-9fa9-79d0-9edf-0b8ba89642b3`; verified:
  - session file under `~/.codex/sessions/2026/05/23/`
  - `session_index.jsonl` entry with title `route2048 / worker: visibility-smoke / manual TUI title check`
  - `state_5.sqlite` title updated to the same value
- Real control-plane run created client worker session
  `019e5454-4851-7021-9371-77521c99ec74`; verified:
  - `session_index.jsonl` title `route2048 / worker: client / generated native app icons drift from the sou...`
  - `state_5.sqlite` title matches the worker display name
  - result JSON was written and synced
- `python3 apps/route2048/control_plane.py run-once --dry-run --json` returns
  `approval_needed` with no pending result sync.

## Impact

Future workers are launched through the same practical path as a manual CLI
operator: open Codex TUI first, then submit the task. The control plane also
sets the local thread title metadata directly, so the App list no longer has to
derive names from the full first prompt.

## Open Issues

- Existing approval-needed findings remain intentionally blocked for human
  policy decisions.
- Three visibility-smoke sessions remain in local Codex history as verification
  evidence, but they were removed from the worker registry.

## Resume Instructions

Run:

```bash
cd codex-automation
python3 apps/route2048/control_plane.py worker-list --json
python3 apps/route2048/control_plane.py run-once --dry-run --json
```

Expected state: one active `client` worker with session
`019e5454-4851-7021-9371-77521c99ec74`, and `run-once --dry-run` reports
`approval_needed` until the user chooses a policy for the remaining findings.
