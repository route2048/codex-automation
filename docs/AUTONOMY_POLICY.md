# Autonomy Policy

Autonomy controls how much work the control plane may delegate without asking a
human first.

## Profiles

- `observe`: read-only discovery and reports.
- `suggest`: read-only discovery plus patch proposals.
- `balanced`: small docs, tests, and local bug fixes may be attempted in the
  assigned worker worktree.
- `active`: broader maintenance and refactors may be attempted in the shared
  or per-runner worktree within explicit policy limits.

Profiles are presets only. Target setup expands the selected profile into
explicit `[autonomy]`, `[approval_policy]`, and `[release_policy]` sections in
`targets/<id>.toml`; those booleans are the source of truth. `aggressive` and
`release` are intentionally not target profiles. Release work belongs to the
`release-manager` worker plus `[release_policy]`.

The Rust core records the selected profile on each registered target and writes
the explicit policy sections beside it.
Runner dispatch creates a Codex App handoff package for the control-plane thread
to give to a worker thread. It must not start headless Codex processes.
The target profile is an upper bound, not permission to skip explicit approval
gates.

## Implemented Today

- profile value is validated and stored with the target registration
- target setup writes explicit `[autonomy]`, `[approval_policy]`, and
  `[release_policy]` sections
- target pack and runner dispatch fail fast when required `[autonomy]` fields
  are missing or invalid
- target packs and runner prompts include the resolved `[autonomy]` policy
- runner dispatch blocks edit workorders when `[autonomy].can_edit_worktree`
  is false
- `[autonomy].can_edit_local_high_risk_paths` separates local high-risk path
  edits from external side effects; `balanced` and `active` may make focused
  local edits in paths matched by high-risk labels or generated security
  surfaces when no explicit approval gate is crossed
- worker definitions store sandbox, approval policy, autonomy profile, and
  allowed workorder kinds
- runner dispatch with `--worker` validates worker/workorder kind compatibility
- runner dispatch generates `prompt.md` and `command.json` under app-state
  artifacts
- runner dispatch creates handoff packages only
- result submit closes result, workorder, runner, and reusable worker-thread
  session inline
- runner import-results ingests fallback package `result.json` files
- runner refresh is not part of the completion contract
- worker results are validated before becoming durable state
- result statuses such as `approval_required` and `safe_fix_candidate` map to
  `needs_user` workorder state
- successful statuses map to `completed`
- failed or blocked statuses map to `failed`
- local integration for `balanced` and `active` targets classifies dirty
  canonical source changes into reversible checkpoint commits before worker
  integration
- unknown canonical source files are committed as a miscellaneous checkpoint,
  high-risk local files are committed separately, and secret-like or oversized
  files stop for operator handling
- high-risk path matches are review and commit-separation signals, not a
  blanket reason to return `safe_fix_candidate`

## Non-Negotiable Future Gates

Future loop, runner, approval, update, deploy, and commit commands may create
local reversible commits when the target integration policy allows it. They must
still require explicit approval for deploys, pushes, dependency updates, auth,
financial/provider-impacting changes, security-sensitive changes, database
schema changes, secret handling, and destructive commands.
