# Control Plane Thread Retarget

Date: 2026-05-23T17:14:34+09:00

## 目的・背景

Codex App 上の runtime thread 名が `This is the route2048 automation runti...` のように見えていたため、`route2048 / control-plane` を先頭行にした新しい runtime thread を作成し、heartbeat の target を付け替えた。

ユーザー指定に合わせて、表示名から `automation control-plane` という表現を避け、`control-plane` を中心にした名前へ寄せた。

## 実施内容

- `codex -C codex-automation ...` で新しい CLI session を作成した。
- 新 runtime thread id: `019e53e5-688b-7003-8da3-5eee69a056bc`
- 新 runtime thread の最初の行: `route2048 / control-plane`
- 既存 heartbeat `route2048-automation-control-plane-heartbeat` の target を新 thread id に更新した。
- heartbeat 表示名を `route2048-control-plane-heartbeat` に更新した。
- heartbeat prompt 内の文言も `automation control-plane` ではなく `control-plane` へ寄せた。
- `state.json`, `CONTROL_PLANE.md`, `README.md` を新 thread に合わせて更新した。

## 変更ファイルと変更理由

- `README.md`: current state の heartbeat name/status/runtime thread を更新。
- `apps/route2048/CONTROL_PLANE.md`: scheduled runtime thread と表示名を更新。
- `apps/route2048/state.json`: runtime thread id/name と retarget timestamp を更新。
- `apps/route2048/reports/2026/05/23/171434-control-plane-thread-retarget.md`: この運用変更レポート。

## 影響範囲

- control-plane metadata のみ。
- product worktree `codex-automation/.worktrees/route2048` は変更なし。
- canonical product checkout `apps/route2048` は変更なし。
- old runtime thread `019e4f01-251d-7763-9207-b1c2777ea797` は削除していないが、heartbeat target ではなくなった。

## テスト

- heartbeat config readback
  - `status = "ACTIVE"`
  - `name = "route2048-control-plane-heartbeat"`
  - `target_thread_id = "019e53e5-688b-7003-8da3-5eee69a056bc"`
- `python3 apps/route2048/control_plane.py validate --json`
  - 成功。`state_status: active_control_plane_heartbeat`, `missing: []`, `active_workers: 3`。
- product worktree `git status --short`
  - clean。

## 未解決事項・既知の制約

- Codex App の thread title は明示的な rename API ではなく、初回 prompt の先頭行に依存している。新 thread は `route2048 / control-plane` を先頭行にして作成したため、App 側でもこの名前に寄る想定。
- 次回 scheduled heartbeat が新 thread に書き込まれるかは、次の30分周期で観測する。

## 次セッション引き継ぎ

1. Codex App の `codex-automation` project に `route2048 / control-plane` thread が見えるか確認する。
2. 次回 heartbeat が `019e53e5-688b-7003-8da3-5eee69a056bc` に投稿されるか確認する。
3. もし App 側タイトルがまだ期待どおりでなければ、明示 rename 機能の有無を調査する。

Restart prompt:

```text
Continue route2048 control-plane operations from apps/route2048/reports/2026/05/23/171434-control-plane-thread-retarget.md. First confirm the automation target thread and app-visible thread naming.
```
