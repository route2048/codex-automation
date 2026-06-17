# Control Plane Protocol

The control plane is coordinated by the CLI and SQLite database.

The setup skill is responsible for creating the Codex App control-plane thread
rooted at the generated control workspace. That control-plane thread supervises
heartbeats and launches worker handoff packages by either reusing recorded idle
worker threads or creating new worker threads; the setup thread should not
become the long-running supervisor.

Thread creation is not enough to complete setup. After creating the
control-plane thread, setup must discard stale heartbeat automations, create a
fresh heartbeat targeting the new thread, and record both ids. The normal setup
execution path creates the new heartbeat as `ACTIVE` for a fresh setup.
Matching existing `PAUSED` heartbeats stay `PAUSED` unless the user explicitly
asks to resume them:

```bash
codex-automation supervisor install <target-id> \
  --thread-id <created-control-plane-thread-id> \
  --automation-id <created-heartbeat-automation-id> \
  --status <heartbeat-status> \
  --source setup \
  --json
```

The Codex App automation file reports the effective run/paused status. If a
user manually pauses or resumes the heartbeat, `supervisor status` may report
`recorded_status_stale: true`; this is informational and does not require
reconciliation before making run/paused decisions. `supervisor sync` remains
available when a maintainer wants to persist the latest observed status:

```bash
codex-automation supervisor status --workspace <control-workspace> <target-id> --json
codex-automation supervisor sync <target-id> --workspace <control-workspace> --json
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

The default read-only worktree mode is `shared_per_target`.

```text
codex-automation-control/worktrees/<target-id>/
```

Runner dispatch creates this detached Git worktree from the target repository
`HEAD` when it is missing. Read-only workers inspect this shared worktree. Edit
workers receive isolated per-runner worktrees:

```text
codex-automation-control/worktrees/<target-id>-runners/<runner-id>/
```

Workers do not edit the canonical target repository path directly.

The control plane keeps edit concurrency simple while allowing broad
read-only discovery. Workorders such as `repo_discovery`, `repo_diagnostics`,
`log_analysis`, and `release_readiness` can run in parallel when the target
`[discovery]` policy allows it. Discovery scopes come from
`targets/<id>.scopes.toml` when present; the selected scope definition is copied
into generated discovery workorders, and SQLite `scope_states` records the
runtime history for each scope. Focused edit workorders such as
`maintenance_fix` and `test_repair` use per-runner worktrees and can also be
launched in parallel within dispatch and worker-capacity limits. Deploy, push,
publish, destructive, shared-worktree edit, and `needs_user` workorders remain
single-active per target.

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

The CLI writes `targets/<id>.toml` and `targets/<id>.scopes.toml` for humans
and records the target row in SQLite. `target pack` scans the canonical
repository and writes generated context under OS app data
`artifacts/targets/<id>/`. The target repo is not modified.

Target registration also expands the selected target profile into explicit
`[autonomy]`, `[approval_policy]`, and `[release_policy]` sections. Profiles are
presets only; the generated booleans are the source of truth for worker
handoffs. `release` is not a target profile.

Registration also records an integration discovery snapshot in
`targets/<id>.toml`: current branch, `origin/HEAD` when available, upstream,
dirty state, default high-risk path patterns, and setup questions for the
operator. The generated policy does not assume `develop`; it starts from the
observed current branch or remote default and stores that source explicitly.
For `balanced` and `active` profiles, local autonomous integration is enabled by
default even when the target checkout starts dirty. Dirty canonical source
changes are classified into local checkpoint commits first; unknown files are
checkpointed as miscellaneous work, high-risk local paths are separated, and
secret-like or oversized files block for operator handling. `observe` and
`suggest` profiles remain confirmation-first.
`[autonomy].can_edit_local_high_risk_paths` controls focused local edits in
paths that match high-risk labels or generated security surfaces. For
`balanced` and `active` it defaults to true, while push, deploy, publish,
provider-state mutation, destructive commands, dependency changes, secret
handling, and DB schema changes remain separate approval gates.

## Integration

Heartbeat evaluates source-repo integration after worker results have been
submitted through `codex-automation result submit`.
Only completed runner results with integratable statuses such as `fixed` or
`tests_passed` are eligible. The current supported automatic mode is
`fast_forward_only`.

For autonomous profiles, the generated policy starts as:

```toml
[integration_policy]
auto_merge = true
requires_user_confirmation = false # true when the target checkout is dirty at setup time
mode = "fast_forward_only"
canonical_dirty_policy = "checkpoint"
canonical_auto_commit = true
canonical_checkpoint_include_untracked = true
dirty_requires_user_confirmation = false
worktree_sync = "rebase_onto_canonical"
post_integrate_worktree_sync = true
```

The configured `canonical_branch` must match the canonical checkout branch, the
canonical checkout is checkpoint-committed when dirty, secret-like or oversized
paths must be absent, required tests must pass, and the worker worktree commit
must fast-forward the canonical HEAD after any rebase. High-risk path matches
are surfaced in the integration JSON and may be committed separately, but they
are not a local-edit stop condition when `can_edit_local_high_risk_paths=true`.
The lane never pushes; `push_policy` is recorded separately and must remain an
explicit higher-level approval gate.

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
- close the matching runner and reusable worker-thread session inline

JSON result files are import/export artifacts:

```bash
codex-automation result submit <target-id> --from-file result.json
```

Do not run `codex-automation runner refresh` after result submission. Normal
completion is already durable through `result submit`; fallback package
ingestion is explicit through `runner import-results`.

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
workers/security-auditor.toml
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

`workers/security-auditor.toml` is registered by default for explicit security
workorders, generated threat models, and automatic `[security]` policy
escalations. Target scope registries describe security surfaces as entrypoints,
trust boundaries, sensitive data classes, and external side effects. Heartbeat
creates a read-only `threat_model` workorder when those surfaces are new or
changed, and security-sensitive discovery findings can become read-only
`security_review` workorders before fix workorders are created. The worker
prefers Codex Security plugin skills when available and otherwise performs
baseline local review. Detailed threat models and security reports should stay
in the control workspace under `reports/security/<target-id>/...` unless the
target explicitly requests a sanitized repo-facing artifact.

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

The heartbeat refreshes runner state, regenerates the target pack, advances
the loop, selects compatible workers for ready work, materializes the shared
worktree, and creates runner handoff packages. Target `[autonomy]`
`max_dispatches_per_heartbeat` caps dispatch count. Target `[discovery]`
`max_new_workorders_per_heartbeat`, `max_parallel_workorders`, and
`allow_parallel_read_only` control broad read-only exploration. By default,
the loop skips a scope when its last result left it `quiet` at the same target
HEAD; set `[discovery].rescan_quiet_same_head = true` to force repeated scans
of unchanged quiet scopes. Enabled `[[scopes]]` in `targets/<id>.scopes.toml`
are preferred over fallback `shards`. Before the generic idle loop creates new
discovery workorders, it
converts worker results with `next_action=create_followup_workorder` into
concrete queued follow-up workorders. `discovery_findings` becomes a
`maintenance_fix` follow-up, while `needs_more_investigation` becomes another
`repo_discovery` follow-up. Per-runner edit workorders do not block read-only
discovery dispatch; the edit runs in an isolated runner worktree while discovery
continues against the shared target worktree. It does not launch Codex
processes.

Target `[language_policy]` is included in target packs and worker handoff
prompts. The default is compact English operational prompts with Japanese final
user-facing reports and Japanese `result submit --summary` text. Override the
split with `--prompt-language`, `--final-response-language`, and
`--result-summary-language` during `init` or `target add`.

The Codex App heartbeat automation must target the control-plane thread recorded
by `codex-automation supervisor status <target-id> --json`. Do not reuse a
heartbeat automation whose `target_thread_id` points at an older thread; retire
it and create a fresh heartbeat for the new supervisor generation. Creating and
recording the heartbeat is separate from starting it. `supervisor status`
reports both the recorded status and the local automation file status. The
automation file status is authoritative for PAUSED/ACTIVE, while thread or
automation-id drift is a supervisor install problem that should stop the control
plane until repaired.

## Runner

Runner dispatch creates a package for a Codex worker:

```bash
codex-automation runner dispatch <target-id> --workorder-id <workorder-id> --worker <worker-id> --json
codex-automation runner mark-started <target-id> <runner-id> --thread-id <worker-thread-id> --json
codex-automation runner import-results <target-id> --json
codex-automation runner list <target-id> --json
codex-automation runner status <target-id> <runner-id> --json
```

Dispatch materializes the worker worktree before writing runner state. The
package is stored under OS app data `artifacts/runners/` and contains:

- `prompt.md`: the worker prompt, working directory, boundaries, workorder
  payload, and result contract
- `handoff.md`: the short operator handoff for Codex App, including the worker
  working directory
- `result.json`: optional file where a worker or controller can save the final
  result JSON for ingestion
- `command.json`: the machine-readable runner metadata stored in SQLite

Runner packages are Codex App handoffs. `codex-automation` does not launch
headless Codex processes, manage PIDs, or capture worker stdout/stderr.
Every heartbeat output includes `handoff_queue.runners`, a bounded list of
existing unstarted `handoff_ready` packages. The control-plane thread inspects
that queue first so an interrupted send/mark-started boundary cannot hide an
older launchable package behind newly dispatched work. The control-plane thread
reads package `command.json` and sends only
`command.handoff.launch_message`, not the contents of `prompt.md`. If
`worker_thread_session.action` is `reuse_existing_thread`, it sends that launch
message to `codex_app_thread.thread_id`; otherwise it creates a new worker
thread in the same control workspace project with that launch message. The
worker opens `working_directory` under `worktrees/` and reads `prompt.md`
itself. After sending or creating each Codex App worker thread,
the control plane must immediately run `runner mark-started` with that worker
thread id before launching the next safe package. This records the handoff as
`handoff_started`, prevents duplicate launches on later heartbeats, and keeps
worker session accounting accurate. If a worker submits its result before the
control plane can record the start, `mark-started` returns
`completed_from_result` after backfilling the thread id; treat that as success
and do not relaunch the package. A single heartbeat may launch multiple safe
worker packages: read-only packages and packages whose `command.worktree.mode`
is `per_runner` may run in parallel up to dispatch limits and worker capacity;
packages that edit a shared target worktree remain single-active. Workers
should submit results with `codex-automation result submit` when that is
available; that single command closes the durable result, workorder, runner,
and reusable worker-thread session. If they instead return a final JSON object,
save it to the package `result.json`; `runner import-results` ingests it into
the normal result table as a recovery path. Do not run `runner refresh`; it is
not part of this CLI completion contract.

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
