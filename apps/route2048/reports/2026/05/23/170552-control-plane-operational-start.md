# Control Plane Operational Start

Date: 2026-05-23T17:05:52+09:00

## 目的・背景

route2048 automation control plane を、実 worker result の生成、heartbeat-equivalent sync、Gmail 通知、heartbeat ACTIVE 化まで確認し、手動検証段階から運用開始段階へ進めた。

## 実施内容

- 既存 docs worker session `019e505c-0551-7ab3-b265-67f58f305e9f` を `workspace-write` で再開した。
- worker に `legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports` の workorder を再検証させ、決定済み result path に JSON を書かせた。
- `run-once --sandbox workspace-write --send-gmail --json` を実行し、未同期 result を優先同期した。
- Gmail 通知の実送信を確認した。
- `route2048-automation-control-plane-heartbeat` を `ACTIVE` に更新し、30分間隔の heartbeat として `run-once --sandbox workspace-write --send-gmail --json` を実行する契約へ更新した。
- `state.json` を運用状態へ更新した。

## 結果

- workorder: `legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports`
- result status: `stale_or_invalid`
- queue status: `close_candidate`
- next action: `close_candidate`
- risk: `low`
- synced report: `codex-automation/apps/route2048/reports/2026/05/23/170449-worker-sync.md`
- Gmail subject: `[route2048自動化] worker結果: route2048 / worker: docs / historical report files are untracked`
- Gmail delivery: `ok`
- Gmail message id: `19e53dd8e81529bb`

## 変更ファイルと変更理由

- `apps/route2048/workers/registry.json`: docs worker の再開 dispatch を記録。
- `apps/route2048/workorders/legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports.result.json`: worker が書いた構造化 result。
- `apps/route2048/workorders/legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports.json`: synced result metadata を添付。
- `apps/route2048/queue.jsonl`: finding queue item を `close_candidate` に更新。
- `apps/route2048/notification_state.json`: Gmail notification dedupe state を記録。
- `apps/route2048/state.json`: heartbeat runtime id/status と operational e2e timestamp を更新。
- `apps/route2048/reports/2026/05/23/170449-worker-sync.md`: worker-sync 実行レポート。
- `apps/route2048/reports/2026/05/23/170552-control-plane-operational-start.md`: この運用開始レポート。

## 影響範囲

- control plane state のみ。
- canonical product checkout `apps/route2048` は編集していない。
- product worktree `codex-automation/.worktrees/route2048` は編集していない。
- legacy finding file は移動していない。`close_candidate` は control-plane queue 上の状態であり、done/accepted/rejected への lifecycle 移動は未実施。

## テスト

- `python3 apps/route2048/control_plane.py validate --json`
  - 成功。`state_status: active_control_plane_heartbeat`, `missing: []`, `queue_items: 4`, `active_workers: 3`。
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --workorder-id legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports --json`
  - 成功。result は `stale_or_invalid -> close_candidate` として検証できた。
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --send-gmail --json`
  - 成功。`action: worker_sync`, `mutated: true`, Gmail `delivery.ok: true`。
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --json`
  - 成功。同期済み result は `same result already synced` と判定。
- product worktree `codex-automation/.worktrees/route2048` の `git status --short`
  - clean。

## 未解決事項・既知の制約

- `close_candidate` になった finding の lifecycle 移動はまだ行っていない。人間承認後に done/accepted/rejected へ動かす必要がある。
- heartbeat は ACTIVE になったが、次回の実 scheduled wake はまだこのレポート時点では未観測。
- 今回の operational E2E は docs owner の stale finding 1件のみ。git/client worker result も同じ契約で順次回収する必要がある。
- safe fix candidate から修正 worker、検証、commit へ進む second-stage workorder 契約はまだ未実装。

## 次セッション引き継ぎ

1. 次回 scheduled heartbeat が `route2048-automation-control-plane-heartbeat` として走るか確認する。
2. Gmail 通知が重複せず、有用な status のときだけ届くか確認する。
3. `close_candidate` item の人間承認フローを作るか、この thread で明示承認を受けて lifecycle を移動する。
4. 残り dispatched worker に result JSON を書かせ、`run-once` で1件ずつ回収する。

Restart prompt:

```text
Continue route2048 automation control-plane operations from apps/route2048/reports/2026/05/23/170552-control-plane-operational-start.md. First verify the heartbeat status and current queue, then observe or run the next control-plane step.
```
