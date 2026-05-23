# Worker Result Sync

Date: 2026-05-23T16:52:38+09:00

## 目的・背景

route2048 automation control plane で、worker が会話内で調査結果を返すだけでなく、決定済みの result JSON を書き、司令塔がその結果を queue/workorder state に同期できるようにした。

これにより、Codex App 上の worker 会話を維持しながら、次回 heartbeat が構造化された結果を読んで「継続調査」「修正候補」「承認待ち」「クローズ候補」を判断できる。

## 実装内容

- `worker-sync` CLI コマンドを追加し、worker が書いた `workorders/<workorder-id>.result.json` を検証して `queue.jsonl` と workorder JSON に反映できるようにした。
- result schema を workorder に埋め込み、worker prompt に result file path と必須フィールドを明記した。
- result status を queue status に変換する契約を追加した。
  - `safe_fix_candidate` / `still_valid` -> `reviewed`
  - `stale_or_invalid` -> `close_candidate`
  - `approval_required` -> `needs_user`
  - `needs_more_investigation` -> `needs_more_investigation`
  - `failed` -> `failed`
- non-dry-run の `worker-sync` は、workorder の決定済み result path だけを受け付けるようにした。`--result-file /tmp/...` のような ad hoc path は dry-run 検証専用。
- `run-once` の先頭で未同期 result を1件だけ優先同期するようにした。result がなければ従来どおり dispatchable finding を選ぶ。
- result sync の Gmail 通知文面を追加した。送信は既存どおり `--send-gmail` 指定時のみ。
- 既存 workorder 4件へ `result_path`, `result_schema`, `safety.allow_control_plane_result_write`, `safety.result_write_path` をバックフィルした。
- `CONTROL_PLANE.md` と `README.md` に worker result sync の運用手順を追記し、manual run 例を `--sandbox workspace-write` に更新した。

## 変更ファイルと変更理由

- `README.md`: 手動 smoke の sandbox と worker result sync の基本コマンドを更新。
- `apps/route2048/CONTROL_PLANE.md`: worker result schema、同期方法、lifecycle は人間承認のままという運用契約を追記。
- `apps/route2048/control_plane.py`: result schema 生成、worker prompt 更新、`worker-sync` 実装、`run-once` の result-first sync、result path 安全検証を追加。
- `apps/route2048/state.json`: worker result contract 更新時刻を記録。
- `apps/route2048/workorders/*.json`: 既存 workorder に result 書き込み契約をバックフィル。
- `apps/route2048/reports/2026/05/23/165238-worker-result-sync.md`: この引き継ぎレポート。

## 影響範囲

- control plane の状態管理と worker 指示文のみ。
- canonical product checkout の `apps/route2048` は編集していない。
- product worktree `codex-automation/.worktrees/route2048` も編集していない。
- legacy finding lifecycle は変更していない。done/accepted/rejected への移動は引き続き人間承認が必要。

## テスト

- `python3 -m py_compile apps/route2048/control_plane.py`
  - 成功。
- `python3 apps/route2048/control_plane.py validate --json`
  - 成功。`missing: []`, `queue_items: 4`, `active_workers: 3`。
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --json`
  - 成功。実 result file がないため `synced: []`, `missing: []`。
- `python3 apps/route2048/control_plane.py worker-sync --dry-run --result-file /tmp/route2048-worker-result-sync-test.json --json`
  - 成功。仮 result を `queue_status: reviewed` に dry-run mapping できることを確認。
- `python3 apps/route2048/control_plane.py worker-sync --result-file /tmp/route2048-worker-result-sync-test.json --json`
  - 期待通り拒否。non-dry-run は決定済み result path 以外から state mutation しない。
- `python3 apps/route2048/control_plane.py run-once --dry-run --json` with a temporary deterministic result file
  - 成功。`action: worker_sync` となり、heartbeat-equivalent run が dispatch より result sync を優先することを確認。
- `python3 apps/route2048/control_plane.py run-once --dry-run --json`
  - 成功。現状は dispatchable pending がなく `action: approval_needed`。
- `python3` JSON parse check for state, registry, workorders
  - 成功。`validated_json_files=6`。
- `git diff --check`
  - 成功。
- product worktree `codex-automation/.worktrees/route2048` の `git status --short`
  - clean。

## Git Snapshot

`git status --short` before final staging:

```text
 M README.md
 M apps/route2048/CONTROL_PLANE.md
 M apps/route2048/control_plane.py
 M apps/route2048/state.json
 M apps/route2048/workorders/legacy-import-worker_revalidate_low-20260520-git-hygiene-untracked-reports.json
 M apps/route2048/workorders/legacy-import-worker_revalidate_medium-20260520-git-hygiene-generated-playwright-artifacts.json
 M apps/route2048/workorders/legacy-import-worker_revalidate_medium-20260520-git-hygiene-tauri-gen-tracked.json
 M apps/route2048/workorders/legacy-import-worker_revalidate_medium-20260520-tauri-native-generated-icons-drift.json
?? apps/route2048/reports/2026/05/23/165238-worker-result-sync.md
```

`git diff --stat` before final staging:

```text
 README.md                                          |  16 +-
 apps/route2048/CONTROL_PLANE.md                    |  48 ++-
 apps/route2048/control_plane.py                    | 404 ++++++++++++++++++++-
 apps/route2048/state.json                          |   3 +-
 ...low-20260520-git-hygiene-untracked-reports.json |  20 +-
 ...git-hygiene-generated-playwright-artifacts.json |  20 +-
 ...ium-20260520-git-hygiene-tauri-gen-tracked.json |  20 +-
 ...0260520-tauri-native-generated-icons-drift.json |  20 +-
 8 files changed, 532 insertions(+), 19 deletions(-)
```

`git diff --cached --stat` before final staging:

```text
```

## 未解決事項・既知の制約

- 実 worker はまだ result JSON を書いていないため、今回の実 state sync は dry-run 検証まで。
- 実 result file が存在する場合、`run-once` は dispatch より先に1件だけ同期する。現状は実 result file がないため、通常 dry-run は `approval_needed` に戻る。
- `worker-sync` 単体コマンドは Gmail 通知を送らない。`run-once` 経由の result sync は `--send-gmail` 指定時のみ通知する。
- lifecycle closure はまだ自動化していない。`close_candidate` や `reviewed` は control-plane queue 上の候補状態であり、legacy finding file の移動ではない。

## 次セッション引き継ぎ

1. 実 worker に既存 workorder の `result_path` へ result JSON を書かせる。
2. `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --json` を実行して、実 result が queue/workorder に自動反映されることを確認する。
3. 必要に応じて `python3 apps/route2048/control_plane.py worker-sync --workorder-id <workorder-id> --json` で単体同期も確認する。
4. safe fix candidate を実装 worker へ渡す second-stage workorder 契約を決める。

Restart prompt:

```text
Continue route2048 codex-automation control-plane work from apps/route2048/reports/2026/05/23/165238-worker-result-sync.md. First verify current git status, then make one existing worker write its deterministic workorder result JSON and run worker-sync against it.
```
