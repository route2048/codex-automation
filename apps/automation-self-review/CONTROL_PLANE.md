# codex-automation セルフレビュー

この directory は `codex-automation` 自体を承認付きで見直す
セルフレビュー loop を管理します。automation health、繰り返し発生する
blocker、state file の肥大化、古い worker/session record、heartbeat 設定の
drift を確認します。

## 対象 Root

- Self-review root: `codex-automation/apps/automation-self-review`
- Review 対象 automation root: `codex-automation`
- Route2048 control-plane root: `codex-automation/apps/route2048`
- Canonical route2048 checkout: `apps/route2048`

## 運用モデル

この heartbeat は、product と automation behavior に対して default では
read-only です。この directory の state、notification dedupe file、
proposal file だけを書き込みます。Markdown report は runtime artifact としては
廃止済みで、operator 向けの要約は Codex App thread と Gmail 通知に出します。

承認なしで許可すること:

- git status、automation TOML、queue/workorder/worker state、
  route2048 control-plane status を読む。
- route2048 control-plane の `status`、`validate`、
  `run-once --dry-run` を実行する。
- `proposals/open/` に承認付き提案を書く。
- 短い Gmail 通知を送る。
- 人間が読む Codex App text、proposal text、Gmail notification text は日本語で
  書く。内部 JSON key、command name、id、status value は machine-readable な
  English のままでよい。

Codex/ChatGPT のセルフレビュースレッドで明示承認がない限り禁止すること:

- `codex-automation/apps/route2048/control_plane.py` を編集する。
- route2048 product source を編集する。
- `~/.codex/automations` を編集する。
- この self-review directory の外にある queue、worker registry、workorder、
  notification、state file を削除、archive、rewrite する。
- stage、commit、push、deploy、Docker 実行、migration 実行、secret 変更、
  provider state 変更、Auth0 変更。

## Heartbeat の役割

各 heartbeat は次を実行します:

```bash
python3 apps/automation-self-review/self_review.py run-once --send-gmail --json
```

run で行うこと:

1. codex-automation の git status を確認する。
2. `~/.codex/automations` 配下の active automation TOML を確認する。
3. `python3 apps/route2048/control_plane.py status --json` を実行する。
4. `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json` を実行する。
5. route2048 queue、workorders、worker registry、notification-state size を確認する。
6. 実際に意味のある issue について、小さな proposal file を作成または更新する。
7. open/new proposal、warning、または読む価値のある status 変化がある場合だけ Gmail を送る。

人間の承認は Codex/ChatGPT のセルフレビュースレッドでの自然文承認です。
Gmail 返信は通知専用であり、承認として扱いません。
