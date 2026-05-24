# Worker Waiting Continuation

Date: 2026-05-24T18:53:02+09:00

## Goal

承認や質問が必要になった worker thread を、その workorder に紐づけたまま保持し、control-plane が同じ owner area の別件を誤って流さないようにする。

## Implementation Details

- `needs_user` の worker result を同期したとき、該当 worker を `waiting_for_user` にするようにした。
- `waiting_for_user` の worker は `running` / `needs_attention` と同じく、owner area 単位の dispatch 除外対象にした。
- worker が同じ workorder の更新済み result JSON を書き、queue status が `needs_user` ではなくなった場合は、次回 sync で `active` に戻るようにした。
- 既存 state の backfill は worker の最新 workorder だけに限定し、retired worker を復活させないようにした。
- `worker-list` と `validate/status` に waiting worker 数を追加した。
- 並列検証中に report filename が秒単位で衝突したため、control-plane report timestamp を microsecond まで拡張した。
- `CONTROL_PLANE.md` に、worker thread 上で質問・承認・継続実装した後は同じ deterministic result JSON を更新する運用を明記した。

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/185302-worker-waiting-continuation.md`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --workorder-id legacy-import-worker_revalidate_medium-20260521-llm-proxy-stream-buffers-full-response --json`
- `python3 apps/route2048/control_plane.py worker-sync --workorder-id legacy-import-worker_revalidate_medium-20260521-llm-proxy-stream-buffers-full-response --json`
- `python3 apps/route2048/control_plane.py worker-sync --workorder-id release-staging-358bc89a5dc3 --json`
- `python3 apps/route2048/control_plane.py worker-list --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json`
- In-memory helper check for `reconcile_worker_waiting_state`: active -> waiting, waiting -> active, retired stays retired.

## Observed Runtime State

- `client`, `main`, and `release` owner areas now have current `waiting_for_user` workers.
- Retired historical workers remain `retired`.
- `run-once --dry-run` no longer selects work for those waiting owner areas; it reports `approval_needed`.

## Open Issues

- A worker thread conversation is not itself a durable approval signal. The worker must write an updated result JSON for control-plane to observe completion.
- Several runtime files and old reports were already dirty before this change. They were not staged for this implementation commit unless explicitly part of the current code/doc/report change.

## Resume Instructions

1. Open the relevant worker thread in Codex App.
2. Ask or approve only within that workorder's scope.
3. Ensure the worker writes a fresh `codex-automation/apps/route2048/workorders/<workorder-id>.result.json`.
4. Run `python3 apps/route2048/control_plane.py worker-sync --workorder-id <workorder-id> --json`.
5. If the result no longer needs user input, confirm that `python3 apps/route2048/control_plane.py worker-list --json` shows that worker as `active`.
