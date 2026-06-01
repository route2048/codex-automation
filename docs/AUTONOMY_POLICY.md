# Autonomy Policy

Autonomy controls how much work the control plane may delegate without asking a
human first.

## Profiles

- `observe`: read-only discovery and reports.
- `suggest`: read-only discovery plus patch proposals.
- `balanced`: small docs, tests, and local bug fixes may be attempted.
- `aggressive`: broader edits and refactors may be attempted within configured limits.
- `release`: release preparation is allowed, but push and deploy still require approval.

The controller records the selected profile in config and uses it to decide
whether source-edit workorders may be generated. The first loop is read-only
discovery for every profile.

Implemented gate:

- `safe_fix_candidate` + `observe` stops as `needs_user`.
- `safe_fix_candidate` + non-editable profile creates an approval package.
- `approval_required` creates an approval package and human inbox item.
- `safe_fix_candidate` + editable profiles creates a `code_maintenance`
  follow-up workorder.
- `discovery_no_findings` + detected test command creates a `test_run`
  follow-up workorder.
- imported legacy findings become read-only revalidation workorders.
- staging release planning is approval-gated and never promotes production.
- `run-once --allow-auto-commit` may commit classified dirty files only under
  an editable profile, with generated/dependency state skipped and
  secret/runtime-looking files blocked.
- deploy, dependency, infrastructure, and migration paths may be committed as
  source bookkeeping, but their execution remains approval-gated.

Worker registry and result sync do not raise autonomy by themselves. They only
track dispatch/result truth and sanitize result evidence before it becomes
durable state.

`dispatch-worker --execute` starts a detached Codex CLI runner, but it does not
change what the worker is allowed to do. The workorder, config profile, and
approval ledger remain authoritative.

## Non-Negotiable Approval Gates

The generated policy must require approval for deploys, pushes, dependency
updates, auth, payments, security-sensitive changes, database schema changes,
secret handling, and destructive commands.
