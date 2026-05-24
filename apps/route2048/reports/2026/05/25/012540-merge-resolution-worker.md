# Route2048 Control-plane Merge Resolution Worker

Date: 2026-05-25T01:25:40+09:00

## 目的・背景

- `codex-automation/.worktrees/route2048` の worker commit を `apps/route2048` の `develop` に統合するとき、canonical dirty files と integration paths が重なるケースを単に blocked にせず、両方を読んで統合判断する専用 worker に落とせるようにする。
- control-plane は引き続き gatekeeper として振る舞い、worker は明示的な merge-resolution workorder の範囲だけで調査・安全な統合・承認要求を行う。

## 実装内容

- `git-merge-resolution` worker lane と `product_worktree_merge_resolution` workorder kind を追加した。
- `product_worktree_status()` が canonical dirty overlap と automation worktree dirty overlap を integration blockers として扱えるようにした。
- integration blocked または integration 実行中の rebase/overlap failure は `merge-resolution-*` queue item に変換され、`dispatch_merge_resolution` として worker に渡される。
- merge-resolution workorder には canonical checkout、automation product worktree、integration paths、dirty overlap、blocker list を入れるようにした。
- merge-resolution worker prompt は、両方の diff を読み、安全な場合だけ explicit pathspec で最小統合し、auth/security/payments/deploy/DB/secret/dependency などは自然文で承認待ちにするよう明記した。
- `merge_resolved` / `merge_blocked` result status を追加し、result sync が通常の queue lifecycle に載るようにした。
- control-plane report、Gmail subject、multi-action summary に merge-resolution worker 起動が自然に出るようにした。

## 変更ファイルと変更理由

- `apps/route2048/control_plane.py`: merge-resolution lane、workorder schema、prompt、dispatch、product sync integration blocked handling、result status validationを追加。
- `apps/route2048/CONTROL_PLANE.md`: overlapping dirty paths の扱いを、review-gated stop から dedicated merge-resolution worker へ更新。
- `apps/route2048/reports/2026/05/25/012540-merge-resolution-worker.md`: 本実装の引き継ぎレポート。

## 影響範囲

- 影響は `codex-automation` の route2048 control-plane runtime に限定。
- product source の `apps/route2048` と automation product worktree の既存差分は変更していない。
- 通常の safe auto-commit / product sync / release lane / discovery dispatch の順序は維持し、integration conflict のときだけ merge-resolution worker 経路へ分岐する。

## テスト

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- `python3 apps/route2048/control_plane.py validate --json` passed.
- `python3 apps/route2048/control_plane.py product-sync --dry-run --json` passed. 現在は automation product worktree が dirty かつ product ahead ではないため、既存通り `product_worktree_sync_blocked`。
- synthetic status で `product_sync_action()` が `product_worktree_merge_resolution` を返し、workorder schema と `merge_resolved` result normalization が通ることを確認した。
- `python3 apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --json` passed. 現在の最初の action は worker cleanup preview。
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md` passed.

## 未解決事項・既知の制約

- 現在の live state では product worktree が dirty だが product ahead ではないため、merge-resolution dispatch は実データではまだ起動対象になっていない。
- merge-resolution worker は安全な小規模統合のみ自律処理する。auth/security/payments/billing/deploy/provider/DB/migration/secret/dependency/destructive/broad-refactor/spec 判断は result JSON で承認待ちにする。
- 既存の runtime state、queue、worker registry、過去 reports/workorders はこの実装では整理していない。

## 次セッション引き継ぎ

- 実運用で product worktree に committed ahead が発生し、canonical/product dirty overlap がある状態になったら、`python3 apps/route2048/control_plane.py product-sync --dry-run --json` で `dispatch_merge_resolution` が選ばれるか確認する。
- 必要なら `run-once --json` で実際に merge-resolution worker が Codex App 上に表示されるか確認する。
- merge-resolution result JSON が `merge_resolved` で戻った場合は、次の heartbeat で通常の product integration loop に戻るかを確認する。

Resume prompt:

```text
codex-automation の route2048 control-plane で追加した product_worktree_merge_resolution 経路を確認してください。まず product-sync dry-run と queue/registry を見て、merge-resolution worker が必要な状態なら dispatch と result sync の挙動を検証してください。
```
