# {{workspace_name}}

This is a thin codex-automation control workspace for Codex App.

Human-facing config and shared worker worktrees live here. SQLite, logs, runner
data, artifacts, and backups live in the OS application data directory.

The setup skill should create a dedicated Codex App control-plane thread rooted
at this workspace, create a fresh heartbeat automation for that new thread, and
record both ids in `control-plane-state.toml`. Use that thread for
orchestration; setup threads should hand off here and then stop supervising the
target directly.

This workspace may supervise multiple targets. Keep the workspace name generic
and target-neutral. The directory is initialized as its own Git root so Codex App
can treat it as an independent project instead of attaching the control-plane
thread to a parent workspace.

Useful commands:

```bash
codex-automation db doctor --json
codex-automation target list --json
codex-automation worker list <target-id> --json
codex-automation target pack <target-id> --json
codex-automation heartbeat run <target-id> --json
codex-automation runner list <target-id> --json
codex-automation supervisor status <target-id> --json
codex-automation target integrate <target-id> --dry-run --json
codex-automation prompt render <target-id> --workorder-id <workorder-id> --worker repo-maintainer --json
codex-automation result list <target-id> --json
```

If `codex-automation` is not on `PATH`, use the `binary_path` printed by
`codex-automation init` or the absolute command recorded in runner
`handoff.md`.

Customize the automation by editing `workers/control-plane.toml`,
`workers/*.toml`, and `targets/*.toml`. Reload changed runnable workers with
`codex-automation worker add <target-id> --from-file workers/<worker>.toml`.
`workers/deploy-manager.example.toml` is not loaded by default; load a
target-specific deploy worker only when deployment, push, or publish workorders
are explicitly desired and approval-gated.

Runner handoffs include a `working_directory` field. The control-plane thread
should create worker threads in this control workspace project; workers open
the package `working_directory` under `worktrees/<target-id>/` before reading or
editing source. Workers must not edit the canonical target repository path
directly.

Target configs include `[integration_policy]` and `[integration_discovery]`.
Setup records the observed branch, upstream, dirty state, default high-risk path
patterns, and the questions that must be answered before automatic integration
is enabled. Automatic source-repo integration is disabled by default. When
`auto_merge = true` and `requires_user_confirmation = false`, heartbeat can
fast-forward the configured canonical branch from completed worker worktree
results that pass the policy gates.

`control-plane-state.toml` records the active supervisor generation for each
target. When a new control-plane thread is created, discard stale heartbeat
automations instead of reusing them, create a fresh heartbeat for the new
thread, keep it `PAUSED` unless the user explicitly asks to start it, then
record it with:

```bash
codex-automation supervisor install <target-id> \
  --thread-id <created-control-plane-thread-id> \
  --automation-id <created-heartbeat-automation-id> \
  --status <heartbeat-status> \
  --source setup \
  --json
```
