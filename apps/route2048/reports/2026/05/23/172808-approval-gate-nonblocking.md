# Approval Gate Nonblocking

Date: 2026-05-23T17:28:08+09:00

## 目的・背景

承認待ち finding が残っているだけで control plane が `approval_needed` を返し、他の探索や worker result 回収が進まない挙動を修正した。

承認待ちは全体停止条件ではなく、その finding だけの item-level block として扱う。安全な result 回収、low/medium finding の再検証、修正候補の処理は継続する。

## 実装内容

- `run-once` の優先順位を更新した。
  1. 未同期 result を1件同期する。
  2. result 未提出の dispatched worker を1件再開し、missing result JSON を要求する。
  3. pending queue item を dispatch する。
  4. 新しい safe legacy finding proposal を queue/dispatch する。
  5. それでも安全作業がない場合だけ、判断待ち summary を通知する。
- `dispatched_without_result_item()` を追加し、`dispatched` / `result_requested` で result 未提出の queue item を拾うようにした。
- `worker_result_request_prompt()` を追加し、既存 worker に product/source edit なしで result JSON だけを書かせる指示にした。
- `verification.already_run` / `verification.suggested_commands` は文字列だけでなく compact JSON evidence object も受け付けるようにした。
- `needs_user: true` または `recommendation: approval_required|ask_user` の worker result は queue status `needs_user` へマップするようにした。
- Gmail 文面の「自動修正停止中」をやめ、判断待ちは個別保留で安全作業は継続する表現へ変更した。
- heartbeat prompt も「approval-needed は item-level block であり global stop ではない」と更新した。

## 実運用確認

- 変更前に scheduled heartbeat が `171702-control-plane-run.md` を作成し、`Action: approval_needed` で止まっていた。
- 変更後の dry-run では `approval_needed` ではなく `request_worker_result` が選ばれ、git worker の missing result 回収に進むことを確認した。
- 実 `run-once --sandbox workspace-write --send-gmail --json` を実行し、git worker `019e505e-90d2-7701-9491-4ab1411175a7` を再開した。
- git worker は `legacy-import-worker_revalidate_medium-20260520-git-hygiene-generated-playwright-artifacts.result.json` を書いた。
- result を同期し、queue status は `needs_user` になった。
- 同期後の次 dry-run は client worker の missing result 回収へ進み、承認待ちで全体停止しないことを確認した。

## 変更ファイルと変更理由

- `apps/route2048/control_plane.py`: nonblocking approval gate、missing result request、structured verification handling、needs_user status mapping を実装。
- `apps/route2048/CONTROL_PLANE.md`: heartbeat 優先順位と承認待ち item-level block 方針を更新。
- `README.md`: manual run の説明を result sync / missing result request / safe dispatch に更新。
- `apps/route2048/state.json`: approval gate policy update と直近 manual/Gmail timestamp を記録。
- `apps/route2048/workorders/*.json`: result schema の verification フィールド説明を構造化 evidence 対応へ更新。
- `apps/route2048/workers/registry.json`: git worker への result request dispatch を記録。
- `apps/route2048/queue.jsonl`: git finding を `needs_user` に更新。
- `apps/route2048/notification_state.json`: Gmail notification dedupe state を記録。
- `apps/route2048/reports/2026/05/23/171702-control-plane-run.md`: 変更前の approval_needed run 記録。
- `apps/route2048/reports/2026/05/23/172600-control-plane-run.md`: git worker result request run 記録。
- `apps/route2048/reports/2026/05/23/172753-worker-sync.md`: git worker result sync 記録。
- `apps/route2048/reports/2026/05/23/172808-approval-gate-nonblocking.md`: このレポート。

## 影響範囲

- control plane behavior と state のみ。
- product worktree `codex-automation/.worktrees/route2048` は編集していない。
- canonical product checkout `apps/route2048` は編集していない。
- approval-required finding は引き続き自動編集しない。

## テスト

- `python3 -m py_compile apps/route2048/control_plane.py`
  - 成功。
- `python3 apps/route2048/control_plane.py run-once --dry-run --json`
  - 変更前の停止条件を避け、`action: request_worker_result` を返すことを確認。
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --workorder-id legacy-import-worker_revalidate_medium-20260520-git-hygiene-generated-playwright-artifacts --json`
  - 成功。structured verification object を受け付け、`queue_status: needs_user` にマップ。
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --send-gmail --json`
  - 成功。git worker result request と Gmail 通知を実行。
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --send-gmail --json`
  - 成功。git worker result sync と Gmail 通知を実行。
- 同期後の `python3 apps/route2048/control_plane.py run-once --dry-run --json`
  - 成功。次の client worker missing result 回収へ進むことを確認。
- `python3 apps/route2048/control_plane.py validate --json`
  - 成功。`missing: []`, `state_status: active_control_plane_heartbeat`。
- `git diff --check`
  - 成功。
- product worktree `git status --short`
  - clean。

## 未解決事項・既知の制約

- git finding は `needs_user` になった。生成 Playwright artifact を cleanup するか、証跡として残すかの方針判断が必要。
- 次の自動実行は client worker の missing result 回収へ進む想定。
- `needs_user` item の承認/却下/質問フローはまだ queue lifecycle として完全実装していない。

## 次セッション引き継ぎ

1. 次回 heartbeat が client worker の missing result 回収へ進むか確認する。
2. `needs_user` になった generated Playwright artifacts finding について、cleanup policy をユーザーに確認する。
3. `needs_user` queue item の承認/却下/質問を state に反映する control-plane command を設計する。

Restart prompt:

```text
Continue route2048 control-plane operations from apps/route2048/reports/2026/05/23/172808-approval-gate-nonblocking.md. First verify that run-once dry-run advances to the next client worker result request instead of approval_needed.
```
