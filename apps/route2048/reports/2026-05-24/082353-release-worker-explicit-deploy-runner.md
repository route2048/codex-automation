# 実装引き継ぎレポート: route2048 release worker explicit deploy runner
- 生成日時: 2026-05-24 08:23:53
- ワークスペース: `/Users/takatoshi/workspace/codex-automation`
- ブランチ: `master`
- HEAD: `2143a3c`

## 1. 目的・背景
- Release worker threads should stay under the Codex App codex-automation project while every staging deploy command explicitly targets /Users/takatoshi/workspace through workspace-deploy's deployctl_runner.py.

## 2. 実装内容
- Added WORKSPACE_DEPLOYCTL_RUNNER and generated release commands through deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging.
- Changed release apply to require --ref staging --isolated --yes in generated worker instructions.
- Split the worker wrapper boundary so normal workers still cannot deploy while release workers may only run the gated staging release workorder.
- Added release workorder runtime metadata for worker project root, deploy workspace root, deploy runner, app, env, and isolated release apply.

## 3. 変更ファイルと変更理由
- `apps/route2048/control_plane.py`: makes release worker deploy commands explicit, removes wrapper contradiction, and blocks release when deployctl_runner.py is missing
- `apps/route2048/CONTROL_PLANE.md`: documents that release worker threads live in codex-automation while deploy commands target /Users/takatoshi/workspace through deployctl_runner.py

## 4. 影響範囲
- Release worker threads remain visible under codex-automation, but deploy execution no longer depends on the worker's current directory.
- Generic workers continue to receive deploy-prohibited instructions; only staging_release workorders get the staging deploy exception.

## 5. テスト
- python3 -m py_compile apps/route2048/control_plane.py
- Synthetic release prompt assertion: deployctl_runner.py --workspace /Users/takatoshi/workspace is present, --isolated release apply is present, repo-relative deployctl command is absent, and generic Do not deploy wrapper is absent.
- rg confirmed repo-relative deployctl command strings are absent from control_plane.py and CONTROL_PLANE.md.
- python3 apps/route2048/control_plane.py release-status --json ran and reported blocked only because canonical apps/route2048 has unrelated uncommitted changes.
- python3 apps/route2048/control_plane.py validate --json passed.

## 6. 未解決事項・既知の制約
- No real release worker was dispatched because canonical apps/route2048 currently has unrelated uncommitted changes and release-status is blocked.
- Product repo dirty state is outside this change and was not reverted.

## 7. 次セッション引き継ぎ
### 次にやること
- After product dirty changes are committed or cleaned, run run-once --dry-run --allow-staging-deploy to confirm the next action before allowing a release worker.

### 再開手順
- Start in /Users/takatoshi/workspace/codex-automation and run python3 apps/route2048/control_plane.py release-status --json.

### 再開用プロンプト
```text
Continue route2048 control-plane release worker hardening. Verify release-status, then dispatch a staging_release only if canonical apps/route2048 is clean develop and develop is ahead of staging.
```

## 8. リポジトリ状態スナップショット
### git status --short
```text
 M apps/route2048/CONTROL_PLANE.md
 M apps/route2048/control_plane.py
?? apps/route2048/reports/2026-05-24/082353-release-worker-explicit-deploy-runner.md
?? apps/route2048/reports/2026/05/23/194156-control-plane-run.md
?? apps/route2048/reports/2026/05/23/234152-control-plane-run.md
?? apps/route2048/reports/2026/05/24/011434-control-plane-run.md
```

### git diff --stat
```text
 apps/route2048/CONTROL_PLANE.md | 24 ++++++-----
 apps/route2048/control_plane.py | 95 +++++++++++++++++++++++++++++++++++------
 2 files changed, 95 insertions(+), 24 deletions(-)
```

### git diff --cached --stat
```text
(no output)
```
