# Self-review 日本語出力化

日時: 2026-05-24T18:09:15+09:00

## 目的

codex-automation self-review の提案ファイル、レポート、Gmail 通知 preview が英語中心になっていたため、人間が読む部分を日本語で出力するようにする。

## 実装内容

- self-review proposal の title、summary、recommendation を日本語化した。
- 既存の proposal id が変わらないよう、表示タイトルとは別に安定した id 生成用 title を保持した。
- proposal ファイルの見出しと approval 文を日本語化した。
- self-review report の見出し、概要、運用ルールを日本語化した。
- Gmail 通知 subject/body を `セルフレビュー` 表記の日本語にした。
- `CONTROL_PLANE.md` に、人間が読む report/proposal/Gmail text は日本語で書く方針を明記した。

## 変更ファイル

- `apps/automation-self-review/self_review.py`
- `apps/automation-self-review/CONTROL_PLANE.md`
- `apps/automation-self-review/proposals/open/repo-hygiene-5d57d1791dc226e6-untracked-codex-automation-files-need-owner-decision.md`
- `apps/automation-self-review/proposals/open/decision-backlog-35c79209955f53af-route2048-queue-has-multiple-user-decision-items.md`
- `apps/automation-self-review/reports/2026/05/24/180915-japanese-self-review-output.md`

## 影響

次回以降の self-review 出力は、日本語の提案タイトル、説明、推奨対応、承認案内を含む。内部 JSON key、proposal id、status value、command name は機械処理用として英語のまま残る。

## テスト結果

- `python3 -m py_compile apps/automation-self-review/self_review.py` 成功。
- `python3 apps/automation-self-review/self_review.py run-once --dry-run --json` で Gmail preview と proposal payload が日本語になることを確認。
- `python3 apps/automation-self-review/self_review.py run-once --json` を Gmail 送信なしで実行し、open proposal file と self-review report が日本語で更新されることを確認。

## 未解決事項

- 過去に作成済みの古い report や送信済み Gmail は英語表記のまま残る。
- CLI JSON の field name は互換性と機械処理のため英語のまま。

## 再開手順

次回 heartbeat を通常どおり実行すれば、日本語化された proposal/report/Gmail notification が生成される。Gmail 送信確認が必要な場合だけ `--send-gmail --force-notify` を明示して実行する。
