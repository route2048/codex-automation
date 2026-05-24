# Digest And Discovery Lane

Date: 2026-05-24T19:26:07+09:00

## Goal

control-plane の通知とレポートを「18件あります」だけで終わらせず、スレッド上で現在の問題が自然に見えるようにする。あわせて、既存 finding の再検証だけでなく、新規領域を read-only で探索する worker lane を追加する。

## Implementation Details

- `digest` CLI を追加し、queue、worker、legacy proposals、close candidates、次の discovery 候補を JSON と自然文で確認できるようにした。
- run report と multi-action report に `Current Digest` セクションを追加した。
- idle な `approval_needed` / `no_op` 通知では、worker確認済み判断待ち、legacy承認待ち、次の新規探索候補を Gmail 本文にも含めるようにした。
- 同じ idle digest の Gmail は、件数と対象 id に基づく stable fingerprint で dedupe されるようにした。
- `discovery_scan` queue/workorder/result status を追加した。
- discovery lane は `runtime`, `deploy`, `main`, `client`, `payments`, `docs` を日次で回し、`running` / `waiting_for_user` の owner area は避ける。
- discovery worker は read-only で、製品ファイル編集、stage、commit、deploy、Docker、migration、secret/provider 操作は禁止。新しい問題があれば `discovery_findings` と自然文 `user_message_ja` で返す。

## Changed Files

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/192607-digest-and-discovery-lane.md`

## Verification

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py digest --json`
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json`
- `python3 apps/route2048/control_plane.py status --json`

## Observed Dry Run

- `digest` shows `worker確認済みの判断待ち 10件`, `legacy承認待ち 18件`, `未投入の再検証候補 3件`.
- `run-once --dry-run` selects `dispatch_batch` with three `discovery_scan` items:
  - `discovery-20260524-runtime`
  - `discovery-20260524-deploy`
  - `discovery-20260524-payments`

## Open Issues

- This implementation does not start the discovery workers immediately. The next scheduled route2048 control-plane heartbeat can dispatch them.
- Older worker results that predate `user_message_ja` still have English titles. The digest now adds Japanese fallback context, while future discovery workers are instructed to write natural Japanese messages.

## Resume Instructions

1. Run `python3 apps/route2048/control_plane.py digest --json` to preview the operator-facing state.
2. Let the scheduled heartbeat run, or manually run `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --json` to start discovery workers without Gmail.
3. After discovery workers finish, run `python3 apps/route2048/control_plane.py worker-sync --json` or wait for the next heartbeat to ingest their result JSON.
