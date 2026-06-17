# {{workspace_name}}

This is a thin codex-automation control workspace for Codex App.

Human-facing config and worker worktrees live here. SQLite, logs, runner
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
codex-automation runner mark-started <target-id> <runner-id> --thread-id <worker-thread-id> --json
codex-automation runner import-results <target-id> --json
codex-automation supervisor status <target-id> --json
codex-automation target integrate <target-id> --dry-run --json
codex-automation prompt render <target-id> --workorder-id <workorder-id> --worker repo-maintainer --json
codex-automation result list <target-id> --json
```

If `codex-automation` is not on `PATH`, use the `binary_path` printed by
`codex-automation init` or the absolute command recorded in runner
`handoff.md`.

Customize the automation by editing `workers/control-plane.toml`,
`workers/*.toml`, `targets/*.toml`, and `targets/*.scopes.toml`. Reload changed
runnable workers with
`codex-automation worker add <target-id> --from-file workers/<worker>.toml`.
Do not register `workers/control-plane.toml` as a runnable worker; it is read by
the control-plane thread as orchestration policy.
`workers/security-auditor.toml` is loaded by default for explicit security
workorders, generated threat models, and automatic `[security]` policy
escalations. Target scope registries expose security surfaces as entrypoints,
trust boundaries, sensitive data classes, and external side effects; heartbeat
creates a read-only `threat_model` workorder when those surfaces are new or
changed. Security-sensitive discovery findings can become read-only
`security_review` workorders before fix workorders are created. It prefers
Codex Security plugin skills when available, falls back to baseline local
review when not, and stores detailed threat models or security reports under
`reports/security/<target-id>/...` in this control workspace.
`workers/deploy-manager.example.toml` is not loaded by default; load a
target-specific deploy worker only when deployment, push, or publish workorders
are explicitly desired and approval-gated.

Runner handoffs include a `working_directory` field. The control-plane thread
should inspect `heartbeat run` output `handoff_queue.runners` first; this queue
keeps existing unstarted `handoff_ready` packages visible even when the same
heartbeat also dispatches new packages. Then read each package `command.json`
and send only
`command.handoff.launch_message`, not the contents of `prompt.md`. If
`worker_thread_session.action` is `reuse_existing_thread`, send that launch
message to `codex_app_thread.thread_id`; otherwise create a new worker thread
in this control workspace project with that launch message. Workers open the
package `working_directory` under `worktrees/` before reading or editing source.
Workers must not edit the canonical target repository path directly. After
sending or creating each worker thread, record the handoff with
`codex-automation runner mark-started` before launching the next package. If the
worker already submitted its result and `mark-started` returns
`completed_from_result`, treat it as a successful late thread-id backfill
rather than relaunching the package. Within one heartbeat, launch every package
that is safe under dispatch limits and worker capacity: read-only packages and
packages whose `command.worktree.mode` is `per_runner` may run in parallel;
packages that edit a shared target worktree stay single-active. Worker
`codex-automation result submit` calls close the
durable result, workorder, runner, and reusable worker-thread session inline.
Use `runner import-results` only when a worker could not run the CLI and a
controller saved the final JSON into package `result.json`. Do not run
`runner refresh`; runner state reconciliation is either inline through
`result submit` or explicit through `runner import-results`.

Target configs include `[integration_policy]` and `[integration_discovery]`.
Setup records the observed branch, upstream, dirty state, default high-risk path
patterns, and the local integration policy. For default autonomous profiles,
heartbeat can checkpoint dirty canonical source changes, auto-commit completed
worker worktree edits, rebase the assigned worker worktree, and fast-forward the
configured canonical branch from completed worker results that pass the policy
gates. Dirty canonical source changes are classified into local checkpoint
commits first; unknown files go to a miscellaneous checkpoint, high-risk local
files are separated, and secret-like or oversized files stop for operator
handling. High-risk path matches are local review/commit-separation signals
when `can_edit_local_high_risk_paths=true`; push, deploy, publish, and provider
mutations remain separate approval-gated operations.

Target configs also include `[discovery]`, and each target has an editable
`targets/<id>.scopes.toml` registry. The registry defines the subsystem scopes
used for read-only exploration; stable scope ids also drive per-scope Codex App
worker thread reuse. The CLI stores runtime scope state in SQLite
`scope_states`, including last result, quiet streaks, and suggested next
actions. Use `max_parallel_workorders` and
`max_new_workorders_per_heartbeat` to broaden or narrow exploration. Edit/fix
workorders receive per-runner worktrees so multiple focused fixes can be
launched from the same heartbeat without colliding. Work that edits a shared
target worktree, deploys, pushes, publishes, or performs destructive operations
remains single-active per target.

`control-plane-state.toml` records the active supervisor generation for each
target. When a new control-plane thread is created, discard stale heartbeat
automations instead of reusing them, create a fresh heartbeat for the new
thread, and record it with the recommended status from
`codex-automation supervisor automations`. Fresh setups default to `ACTIVE`;
matching existing `PAUSED` heartbeats stay `PAUSED` unless the user explicitly
asks to resume them. Record it with:

```bash
codex-automation supervisor install <target-id> \
  --thread-id <created-control-plane-thread-id> \
  --automation-id <created-heartbeat-automation-id> \
  --status <heartbeat-status> \
  --source setup \
  --json
```
