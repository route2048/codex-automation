# Multi-action Heartbeat

日時: 2026-05-24T18:32:20+09:00

## 目的

route2048 control-plane heartbeat が 1 回につき 1 action で止まっていたため、短い管理処理は 1 回の heartbeat 内で複数進め、長時間かかる worker は detached runner に任せて待たない形にする。あわせて route2048 control-plane heartbeat を 30分間隔、codex-automation self-review heartbeat を 1時間間隔に変更する。

## 実装内容

- 既存の単一 lane 実行を `control_run_one_step()` として残し、その上に multi-action driver の `control_run_once()` を追加した。
- 非 dry-run の `run-once` は最大 `--max-management-actions` 回まで短い lane を連続実行する。
- sub-action の Gmail は抑制し、最後に multi-action summary report とまとめ通知を 1 件作る。
- `release_already_queued` で止まらず、既存 release workorder がある場合も安全な worker batch へ進めるようにした。
- multi-action report と自然文 operator message を追加した。
- `--max-management-actions` を追加し、default を 8 にした。
- `CONTROL_PLANE.md` を multi-action heartbeat の運用に合わせて更新した。
- ローカル automation 定義を更新した。
  - `route2048-automation-control-plane-heartbeat`: `FREQ=MINUTELY;INTERVAL=30`
  - `codex-automation-self-review-heartbeat`: `FREQ=HOURLY;INTERVAL=1`

## 変更ファイル

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/24/183220-multi-action-heartbeat.md`
- `/Users/takatoshi/.codex/automations/route2048-automation-control-plane-heartbeat/automation.toml`
- `/Users/takatoshi/.codex/automations/codex-automation-self-review-heartbeat/automation.toml`

## 実行確認

- `python3 -m py_compile apps/route2048/control_plane.py` 成功。
- `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json` 成功。
- automation TOML を `tomllib` で parse し、interval と ACTIVE status を確認。
- `python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --json` を Gmail 送信なしで実行し、1 回の run で 2 action が進むことを確認。

## 実 run の結果

実 run は `multi_action` として完了した。

- `dispatch_release`: `release-staging-358bc89a5dc3` を release worker に投入。
- `dispatch_batch`: `legacy-import-worker_revalidate_medium-20260521-llm-proxy-stream-buffers-full-response` を main worker に投入。
- summary report: `apps/route2048/reports/2026/05/24/183138-control-plane-multi-action-run.md`
- sub-action report: `apps/route2048/reports/2026/05/24/183138-control-plane-run.md`

実行後、detached runner は意図どおり待たずに running のまま。

- release runner pid: `71072`
- main worker runner pid: `71108`

## 影響

次回以降の scheduled heartbeat は 30分ごとに動き、短い管理処理を最大 8 action までまとめて進める。worker や release のような長時間処理は detached runner に任せ、次回 heartbeat で result JSON を回収する。Gmail は sub-action ごとの連打ではなく、まとめ通知を 1 件送る。

## 未解決事項

- dry-run は安全のため single-step preview のまま。実 run の multi-action 動作は実行確認済み。
- 既存の判断待ち queue item は残っている。approval-needed item は引き続き global stop ではなく item-level block として扱う。
- 今回起動した release/main worker の完了結果は次回 heartbeat で回収される。

## 再開手順

次回 heartbeat を通常どおり待つか、手動で確認する場合は次を実行する。

```bash
python3 apps/route2048/control_plane.py worker-list --json
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --send-gmail --json
```
