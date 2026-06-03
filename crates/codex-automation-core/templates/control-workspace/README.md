# {{workspace_name}}

This is a thin codex-automation control workspace for Codex App.

Human-facing config lives here. App-managed state, SQLite, worktrees, logs,
runner data, and artifacts live in the OS application data directory.

Useful commands:

```bash
codex-automation db doctor --json
codex-automation target list --json
codex-automation worker list <target-id> --json
codex-automation target pack <target-id> --json
codex-automation heartbeat run <target-id> --json
codex-automation result list <target-id> --json
```
