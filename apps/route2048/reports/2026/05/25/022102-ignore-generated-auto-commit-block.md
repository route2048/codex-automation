# Route2048 Control-plane Ignored Generated Auto-commit Block

Date: 2026-05-25T02:21:02+09:00

## 目的・背景

- heartbeat が `product_worktree_auto_commit` 中に `client/src-tauri/gen` を `git add` しようとして失敗した。
- `client/src-tauri/gen/` は `client/.gitignore` で ignored になっているため、control-plane が安全な auto-commit 対象に入れるべきではない。
- `git add -f` で押し切らず、generated / ignored path は source-of-truth 判断待ちとして blocked に回す。

## 実装内容

- `path_is_git_ignored()` を追加し、`git check-ignore --no-index --quiet` で tracked / untracked に関係なく gitignore match を検出するようにした。
- `auto_commit_block_reason()` が ignored path を `ignored/generated path` として blocked entry に分類するようにした。
- blocked priority に `ignored/generated path` を追加し、generated path を anchor として同じ change-set の `client/package.json`、native validation script、`tauri.conf.json` も一緒に保留できるようにした。
- `CONTROL_PLANE.md` に、generated / ignored path は `git add -f` せず review-gated にする方針を明記した。

## 変更ファイルと変更理由

- `apps/route2048/control_plane.py`: ignored path を auto-commit の blocked entry として分類し、heartbeat の `git add` 失敗を予防。
- `apps/route2048/CONTROL_PLANE.md`: `client/src-tauri/gen/` のような ignored generated path を自動 commit しない運用契約を追加。
- `apps/route2048/reports/2026/05/25/022102-ignore-generated-auto-commit-block.md`: 本修正の引き継ぎレポート。

## 影響範囲

- 影響は `codex-automation` の route2048 control-plane auto-commit 分類のみ。
- `apps/route2048` と `codex-automation/.worktrees/route2048` の product source は変更していない。
- 次回 heartbeat は `client/src-tauri/gen` を committable に入れず、判断待ち dirty group として扱う。

## テスト

- `python3 -m py_compile apps/route2048/control_plane.py` passed.
- `python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json` passed. `client/src-tauri/gen/...` は `ignored/generated path` として blocked に移った。
- `python3 apps/route2048/control_plane.py validate --json` passed.
- `git -C codex-automation/.worktrees/route2048 check-ignore --no-index -v client/src-tauri/gen ...` で `client/.gitignore:11:src-tauri/gen/` に match することを確認した。
- `git -C codex-automation/.worktrees/route2048 add -n -A -- client/src-tauri/gen/...` が ignored path として失敗することを再現した。

## 未解決事項・既知の制約

- 現在の product worktree には `deploy/shared-engine.env`、Alembic migration、LLM accounting outbox、native shell generated files など、承認ゲート対象の dirty group が残っている。
- ignored/generated path を追跡対象に戻すか generated 扱いに戻すかは product 方針判断が必要。
- safe committable group はまだ残っているため、次回の実 heartbeat はそれらを auto-commit する可能性がある。

## 次セッション引き継ぎ

- 次回 heartbeat が `client/src-tauri/gen` の `git add` で落ちないことを実 run で確認する。
- native shell の source-of-truth 方針が決まったら、`client/src-tauri/gen` の tracking / ignore policy を product 側で整理する。
- 高リスク dirty group は control-plane thread 上で承認または却下を判断する。

Resume prompt:

```text
route2048 control-plane の ignored/generated auto-commit block 修正を確認してください。product-auto-commit dry-run で client/src-tauri/gen が blocked に入ることを再確認し、必要なら heartbeat 実行で run-once が git add 失敗せず進むか検証してください。
```
