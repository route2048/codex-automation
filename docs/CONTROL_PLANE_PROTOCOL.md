# Control Plane Protocol

The control plane is coordinated by the CLI and SQLite database.

The setup skill is responsible for creating the Codex App control-plane thread
rooted at the generated control workspace. That control-plane thread supervises
heartbeats and creates worker threads from runner handoff packages; the setup
thread should not become the long-running supervisor.

Thread creation is not enough to complete setup. After creating the
control-plane thread, setup must discard stale heartbeat automations, create a
fresh heartbeat targeting the new thread, and record both ids. Keep the new
heartbeat `PAUSED` unless the user explicitly asks to start it:

```bash
codex-automation supervisor install <target-id> \
  --thread-id <created-control-plane-thread-id> \
  --automation-id <created-heartbeat-automation-id> \
  --status <heartbeat-status> \
  --source setup \
  --json
```

Until that record exists, the state is `pending_supervisor_install`.

Codex App project threads require a saved project. When the control workspace is
not yet registered as a saved project, setup must stop with the exact path and a
resume command instead of creating a thread in a parent workspace project.

## State Owners

- Thin control workspace: human-facing config and reports.
- Control workspace `control-plane-state.toml`: active supervisor thread and
  heartbeat automation generation per target.
- SQLite app database: workspaces, targets, workers, workorders, results,
  approvals, loop runs, runner package records, and events.
- Control workspace `worktrees/`: shared worker Git worktrees.
- OS app data: logs, artifacts, backups, and the SQLite database.
- Target repo: product source only.

Do not place queue state, worker registries, runner logs, or worktrees in the
target repo during normal operation.

## Worktree

The default worktree mode is `shared_per_target`.

```text
codex-automation-control/worktrees/<target-id>/
```

Runner dispatch creates this detached Git worktree from the target repository
`HEAD` when it is missing. Workers read and edit this shared worktree. They do
not edit the canonical target repository path directly.

The control plane keeps the initial concurrency model simple: one active
workorder per target. While a workorder is `ready_for_worker`, `handoff_ready`,
or `needs_user`, the loop does not mark another queued workorder ready, and
runner dispatch refuses a different active workorder. Per-workorder worktrees
can be added later as an explicit parallel mode.

## Workspace

Create the control workspace with:

```bash
codex-automation workspace init <control-workspace>
```

This writes `README.md`, `AGENTS.md`, `codex-automation.toml`, `workers/`,
`targets/`, and `reports/`. It also records the workspace in SQLite and
initializes the control workspace as its own Git root. The Git root is a Codex
App project boundary, not a product source repository; it prevents
control-plane threads from being attached to a parent workspace project.

## Target

Register a target with:

```bash
codex-automation target add <id> --repo <repo-path> --workspace <control-workspace>
codex-automation target pack <id> --json
```

The CLI writes `targets/<id>.toml` for humans and records the target row in
SQLite. `target pack` scans the canonical repository and writes generated
context under OS app data `artifacts/targets/<id>/`. The target repo is not
modified.

Target registration also records an integration discovery snapshot in
`targets/<id>.toml`: current branch, `origin/HEAD` when available, upstream,
dirty state, default high-risk path patterns, and setup questions for the
operator. The generated policy does not assume `develop`; it starts from the
observed current branch or remote default and stores that source explicitly.
Automatic integration is disabled by default with
`auto_merge = false` and `requires_user_confirmation = true`.

## Integration

Heartbeat evaluates source-repo integration immediately after runner refresh.
Only completed runner results with integratable statuses such as `fixed` or
`tests_passed` are eligible. The current supported automatic mode is
`fast_forward_only`.

Before a heartbeat can advance the canonical repository, the target config must
explicitly enable:

```toml
[integration_policy]
auto_merge = true
requires_user_confirmation = false
mode = "fast_forward_only"
```

The configured `canonical_branch` must match the canonical checkout branch, the
canonical checkout must satisfy `canonical_dirty_policy`, high-risk changed
paths must be absent, required tests must pass, and the worker worktree commit
must be a fast-forward descendant of the canonical HEAD. The lane never pushes;
`push_policy` is recorded separately and must remain an explicit higher-level
approval gate.

Use this command to preview the same policy without waiting for the scheduled
heartbeat:

```bash
codex-automation target integrate <target-id> --dry-run --json
```

## Result

Worker result submission is the primary completion signal:

```bash
codex-automation result submit <target-id> \
  --workorder-id <workorder-id> \
  --status fixed \
  --summary "..." \
  --next-action no_action
```

The CLI validates target existence, required fields, and known result statuses,
then records a single SQLite transaction:

- upsert the workorder summary state
- insert the result submission
- append an event

JSON result files are import/export artifacts:

```bash
codex-automation result submit <target-id> --from-file result.json
```

## Current Result Statuses

- `approval_required`
- `blocked`
- `discovery_no_findings`
- `discovery_findings`
- `safe_fix_candidate`
- `tests_passed`
- `tests_failed`
- `fixed`
- `failed`
- `needs_more_investigation`
- `staging_deploy_blocked`
- `staging_deployed`
- `stale_or_invalid`

Statuses that require human judgment map to `needs_user`. Successful statuses
map to `completed`. Everything else is retained as a submitted or failed
workorder state until the controller decides the next action.

## Worker

Workers are editable role definitions, not processes. Keep worker TOML in the
thin control workspace:

```text
workers/control-plane.toml
workers/repo-maintainer.toml
workers/ops-analyst.toml
workers/release-manager.toml
workers/deploy-manager.example.toml
```

Load or update a worker with:

```bash
codex-automation worker add <target-id> --from-file workers/repo-maintainer.toml
codex-automation worker list <target-id> --json
codex-automation worker status <target-id> repo-maintainer --json
```

Required fields live under `[worker]`: `id`, `name`, `description`, `skills`,
`allowed_workorder_kinds`, `sandbox`, `approval_policy`, `autonomy_profile`,
and `max_concurrency`. `custom_instructions` and `[config]` are optional
extension points.

`workers/control-plane.toml` is the orchestration actor definition. It lives in
the same directory for readability, but it is not a runnable worker selected by
runner dispatch. Target-specific instructions live under
`targets/<target-id>.toml`.

Runner dispatch with `--worker` validates that the worker allows the selected
workorder kind before creating a runner package.

`workers/deploy-manager.example.toml` is generated as a disabled example. It is
not registered by `init`; load it explicitly only for targets that should run
deployment, push, or publish workorders. Target-specific deploy workers should
use `approval_policy = "on-request"` and narrow `allowed_workorder_kinds`.

Preview the merged prompt without creating runner state:

```bash
codex-automation prompt render <target-id> --workorder-id <workorder-id> --worker repo-maintainer --json
```

## Workorder

Create workorders through the CLI:

```bash
codex-automation workorder create <target-id> \
  --id <workorder-id> \
  --kind repo_discovery \
  --title "Inspect target repository" \
  --payload-json '{"scope":"read_only"}'
```

Inspect workorders with:

```bash
codex-automation workorder list <target-id> --json
codex-automation workorder status <target-id> <workorder-id> --json
```

## Loop

`loop run` performs one bounded control-plane step:

```bash
codex-automation loop run <target-id> --json
```

If the target has no active workorder and a queued workorder exists, the queued
workorder is marked `ready_for_worker`. If the target is idle, the loop creates
a read-only `repo_discovery` workorder. Detached worker execution is not
started by this command.

## Heartbeat

`heartbeat run` is the normal orchestration entrypoint:

```bash
codex-automation heartbeat run <target-id> --json
```

The heartbeat refreshes runner state, regenerates the target pack, advances one
loop step, selects a compatible worker for ready work, materializes the shared
worktree, and creates one runner handoff package. It does not launch Codex
processes.

The Codex App heartbeat automation must target the control-plane thread recorded
by `codex-automation supervisor status <target-id> --json`. Do not reuse a
heartbeat automation whose `target_thread_id` points at an older thread; retire
it and create a fresh heartbeat for the new supervisor generation. Creating and
recording the heartbeat is separate from starting it.

## Runner

Runner dispatch creates a package for a Codex worker:

```bash
codex-automation runner dispatch <target-id> --workorder-id <workorder-id> --worker <worker-id> --json
codex-automation runner refresh <target-id> --json
codex-automation runner list <target-id> --json
codex-automation runner status <target-id> <runner-id> --json
```

Dispatch materializes the shared worktree before writing runner state. The
package is stored under OS app data `artifacts/runners/` and contains:

- `prompt.md`: the worker prompt, working directory, boundaries, workorder
  payload, and result contract
- `handoff.md`: the short operator handoff for Codex App, including the shared
  worktree path
- `result.json`: optional file where a worker or controller can save the final
  result JSON for ingestion
- `command.json`: the machine-readable runner metadata stored in SQLite

Runner packages are Codex App handoffs. `codex-automation` does not launch
headless Codex processes, manage PIDs, or capture worker stdout/stderr.
The control-plane thread creates worker threads in the same control workspace
project and sends the worker the package `prompt.md`. The prompt tells each
worker to open the package `working_directory` under `worktrees/<target-id>/`
before reading or editing target source. Workers should submit results with
`codex-automation result submit` when that is available. If they instead return
a final JSON object, save it to the package `result.json`; `runner refresh`
ingests it into the normal result table.

## Approval

Approval packages are recorded in SQLite:

```bash
codex-automation approval request <target-id> --workorder-id <workorder-id> --reason "..."
codex-automation approval list <target-id> --json
codex-automation approval record <target-id> <approval-id> --decision approved --message "..."
```

Runner dispatch requires an approved approval before creating a handoff for
high-risk workorders. The built-in high-risk detector covers deployment, push,
publish, production, destructive, delete, and migration workorder kinds, plus
payload grants such as `authority`, `authorities`, `grants`, or `permissions`.
Planning kinds such as `deploy_plan` and `release_readiness` are not gated
unless their payload explicitly grants high-risk authority.
