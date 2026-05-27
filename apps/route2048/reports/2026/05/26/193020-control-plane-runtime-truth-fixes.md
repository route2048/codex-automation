# Control Plane Runtime Truth Fixes

Date: 2026-05-26T19:30:20+09:00

## Goal

Fix three route2048 automation control-plane truth issues:

- Codex App output could report a nested sub-action Gmail dry-run even when the top-level heartbeat Gmail notification was sent.
- Staging release workers ran inside the `codex-automation` project without an explicit writable root for the canonical route2048 checkout they must promote and deploy from.
- Detached workers that finished during a heartbeat could remain displayed as running until the next heartbeat.

## Implementation

- Added top-level `gmail_summary` and `gmail_status_line` helpers. `codex_app_message` now uses the top-level notification result as the authoritative Gmail source.
- Kept sub-action Gmail behavior unchanged: sub-actions still suppress Gmail while the batch heartbeat sends one useful notification. Nested sub-action notifications are explicitly marked `scope=sub_action_preview`.
- Added release-only Codex CLI writable roots. Staging release workers now include `--add-dir /Users/takatoshi/workspace/apps/route2048` while staying in `-C codex-automation`.
- Clarified release worker prompt boundaries so only branch promotion and workspace-deploy evidence may use the canonical checkout.
- Added a final non-dry-run worker refresh at the end of `run-once`, mirroring completed/lost runner state into queue and worker registry before notification/output.
- Documented these contracts in `CONTROL_PLANE.md`.

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/26/193020-control-plane-runtime-truth-fixes.md`

## Impact

Heartbeat output should now say `Gmail: 送信済み message_id=...` when the top-level notification actually sent. Release workers remain visible under the `codex-automation` project while gaining the canonical checkout write access required for staging promotion/deploy. Recently completed detached workers are reflected before the heartbeat returns.

## Tests

- `python3 -m py_compile apps/route2048/control_plane.py`
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area release --worker-lane release-staging --workorder-id manual-release-add-dir-dry-run --display-name "route2048 / worker: release-staging / add-dir dry-run" --prompt "noop" --allow-staging-deploy --dry-run --json | jq '{ok, command:.dispatch.command, extra_writable_roots:.dispatch.extra_writable_roots, codex_cd:.dispatch.codex_cd, allow_staging_release:.dispatch.allow_staging_release, network_preflight:.dispatch.network_preflight}'`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area main --worker-lane main-agent-runtime --workorder-id manual-main-no-add-dir-dry-run --display-name "route2048 / worker: main / no add-dir dry-run" --prompt "noop" --dry-run --json | jq '{ok, command:.dispatch.command, extra_writable_roots:.dispatch.extra_writable_roots, allow_staging_release:.dispatch.allow_staging_release, network_preflight:.dispatch.network_preflight}'`
- Imported `control_plane.py` and verified `gmail_summary_from_notification` plus `attach_operator_view` render sent Gmail as `Gmail: 送信済み message_id=...`.

## Open Issues

- I did not run a live heartbeat or staging deploy from this implementation thread. That would mutate queue/registry and may send Gmail or dispatch workers.
- Existing unrelated reports/state/workorders in `codex-automation/apps/route2048` were left untouched.

## Resume Instructions

Run a real heartbeat when ready:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --json
```

Check `gmail_summary`, `gmail_status_line`, `final_refresh`, and any release worker dispatch command before relying on the operator prose.
