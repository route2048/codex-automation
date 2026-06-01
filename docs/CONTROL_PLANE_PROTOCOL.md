# Control Plane Protocol

The control plane coordinates work through files in `.codex-automation/`.

For source-editing workers, the controller should prepare an isolated Git
worktree under `.codex-automation/worktrees/default` before dispatching edit
work. The target canonical checkout remains the operator-facing checkout.

Worker dispatch state lives under `.codex-automation/workers/registry.json`.
The runner states are:

- `runner_reserved`: a worker prompt has been written and result is expected.
- `planned`: `dispatch-worker` wrote detached runner metadata but did not start Codex.
- `running`: a detached Codex CLI process was started.
- `runner_started_without_session`: the runner process exists but no Codex session id has been confirmed yet.
- `waiting_for_result`: queue and worker registry are waiting for result JSON.
- `completed`: a known dispatch wrote a valid result and was synced.
- `result_only_completed`: a valid result existed even though no dispatch was registered.
- `runner_lost_before_result`: a detached runner exited before writing result JSON.

Result JSON is the highest-priority completion signal. During sync, result text
is sanitized before it is written back to workorders or queue summaries.
`refresh-runners` mirrors process/result evidence into the runner metadata and
worker registry, while `sync_results` remains the only path that consumes result
JSON into queue/workorder state.

`run-once` is a bounded control loop, not a strict one-action state machine. It
may refresh runners, sync results, create follow-ups, perform an explicit
profile-gated auto-commit, and reserve worker prompts in the same heartbeat.
The loop stops before long-running worker execution and is governed by
`max_management_actions`, `max_worker_dispatches`, and
`max_discovery_dispatches`.

`--progress-jsonl` writes phase events to stderr. `--operator-json` adds a
human-oriented message and inbox summary while preserving machine-readable
queue, worker, approval, dirty, and release state.

Worker summaries distinguish live runner processes from reusable/stale worker
records. Operator surfaces should not describe a planned or reusable worker as
running unless `running_worker_processes` proves a live process.

Approval packages live under `.codex-automation/approvals/`. A worker result
with `approval_required`, or a `safe_fix_candidate` under a profile that cannot
edit source, creates a needs-user approval package and inbox queue item. The
controller may record an explicit decision with `record-approval`; silence,
email, and generated summaries are not approvals.

Imported legacy findings are converted into read-only `legacy_revalidation`
workorders by `plan-legacy` or a heartbeat after `import-automation`. These
workorders must not edit target source files.

Release planning is separate from product maintenance. `plan-release` creates
an approval-gated `release_staging` workorder only when Git evidence shows
`develop` can advance `staging`. Production release remains outside automatic
execution.

Dirty target files can be classified with `auto-commit --dry-run`. A real
auto-commit requires an editable autonomy profile or `run-once
--allow-auto-commit`, uses explicit pathspecs, skips generated/dependency
state, blocks secret/runtime-looking files, and records deploy/dependency/infra
paths as execution gates rather than execution approval.

Completed same-day discovery does not block another discovery round forever.
The controller may create bounded `r2`, `r3`, ... discovery workorders when no
same-day discovery is active and the configured daily round limit allows it.

When replacing an existing control plane, import it first and run parity
evaluation. Replacement is not ready while `evaluate-parity` reports missing
worker runner, worker registry, approval package, legacy revalidation, or
release lane capabilities that the target depends on.

## Queue Item

Queue items are JSONL records with:

- `id`
- `kind`
- `status`
- `title`
- `workorder_path`
- `result_path`
- `created_at`
- `updated_at`

## Workorder

Workorders are JSON files under `.codex-automation/workorders/`. A worker must
write exactly one result JSON to the path named in `result_path`.

## Result

Result files must include:

- `workorder_id`
- `status`
- `summary`
- `next_action`

The controller maps result statuses into queue states and records the synced result on
the matching workorder.

Current result statuses:

- `approval_required`
- `discovery_no_findings`
- `discovery_findings`
- `safe_fix_candidate`
- `tests_passed`
- `tests_failed`
- `fixed`
- `failed`
- `needs_more_investigation`
- `runner_lost_before_result`
- `staging_deploy_blocked`
- `staging_deployed`
- `stale_or_invalid`
