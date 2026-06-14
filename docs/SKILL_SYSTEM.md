# Skill System

`codex-automation` treats skills as reusable worker operating manuals.

The setup entrypoint is `skills/codex-automation-setup/`. It is the only skill
normal users install. It bootstraps this tool, creates the Codex App
control-plane thread, and hands ongoing work to that thread plus the CLI control
surface.

The maintainer verification entrypoint is `skills/codex-automation-dev/`. It
runs release-readiness checks for this project itself. It is public so
contributors can reproduce verification, but it is not part of end-user setup.

The release operator skill is private maintainer infrastructure. It is not
included in this repository or installed by users because it can push public
branches, create tags, and verify GitHub Releases.

## Implemented

- `codex-automation-setup`: install, update, doctor, initialize a thin control
  workspace, register target repos, create the control-plane thread, create a
  fresh heartbeat automation for that thread using the recommended status,
  record the supervisor generation, and explain result submission.
- `codex-automation-dev`: verify Rust tests, clean local install, optional
  Docker install, release-packaged setup skill installation, and fixture
  dry-run smoke before publication.
- `control-plane`: orchestration instructions generated under
  `workers/control-plane.toml`.
- `repo-maintainer`: default runnable worker for discovery, focused fixes, and
  verification.
- `ops-analyst`: read-only diagnostics worker for logs, CI, incidents, and
  operational evidence.
- `release-manager`: read-only release-readiness worker with approval gates for
  publishing, deployment, and update decisions.
- `security-auditor`: optional security and threat-modeling worker. It is
  registered by default for explicit security workorders, generated threat
  models, and automatic `[security]` policy escalations from security-sensitive
  discovery findings. Codex Security plugin skills are preferred when
  available; baseline local review is still allowed when they are not.
- `deploy-manager.example`: disabled example worker generated for targets that
  explicitly opt into deployment, push, or publish workorders.

## Worker Model

Keep the default worker set small. Route most source work through
`repo-maintainer`, diagnostic evidence gathering through `ops-analyst`, and
release/update planning through `release-manager`. Target scope registries
describe security surfaces as entrypoints, trust boundaries, sensitive data
classes, and external side effects. Security scans, generated threat models,
and security-sensitive discovery escalations route through `security-auditor`
when a workorder asks for `security_scan`, `threat_model`,
`attack_path_analysis`, or `security_review`. Add more workers only when a
target repeatedly needs a distinct sandbox, approval policy, or expertise
boundary.

Security reports and threat models are private control-plane artifacts by
default. Store detailed output under
`reports/security/<target-id>/threat-models/` in the control workspace, and
export sanitized target-repository docs only when a user or target policy asks
for them.

Deployment workers are target-defined extensions, not default automation.
`workers/deploy-manager.example.toml` can be copied or loaded explicitly, but
high-risk deploy/push/publish/destructive workorders still require an approved
approval record before runner dispatch.

Skills are selected through worker definitions. Runner packages include only
the relevant skill names, worker boundaries, and the current workorder contract.
The setup skill creates the control-plane thread, discards stale heartbeat
automations, creates a fresh heartbeat for the new thread using the recommended
status from the matching automation scan, and records both ids with
`codex-automation supervisor install`. A setup that stops after thread creation
is `pending_supervisor_install`. The control-plane thread launches worker
packages by either reusing an idle worker thread recorded in `command.json` or
creating a new worker thread. Worker handoffs use the shared target worktree as
the working directory so source edits stay out of the canonical target checkout
until a merge/apply step handles them. After each package is sent or created,
the control plane records the handoff with `runner mark-started`; this prevents
later heartbeats from launching the same package again.

Target setup writes `[language_policy]`, `[autonomy]`, `[discovery]`,
`[approval_policy]`, `[release_policy]`, `[integration_policy]`, and
`[integration_discovery]` sections into `targets/<id>.toml`. Profiles are
presets only; worker prompts and target packs carry the resolved `[autonomy]`
booleans so skills do not infer permissions from profile names. Language policy
keeps generated operational prompts compact while controlling final user-facing
reports and result-summary language. Discovery policy controls read-only
parallel exploration shards without widening edit authority. Integration
discovery records the observed branch instead of assuming `develop`. For default
`balanced` and `active` targets, heartbeat can classify and checkpoint dirty
canonical source changes, auto-commit completed worker edits, rebase the
assigned worker worktree, and fast-forward the canonical checkout when all local
policy gates pass. Unknown files are checkpointed as miscellaneous work,
high-risk local files are separated, and secret-like or oversized files block
for operator handling. High-risk path labels are local review and
commit-separation signals when `can_edit_local_high_risk_paths=true`; push,
deploy, publish, and provider mutations stay separate approval-gated
capabilities.

Custom instructions live in the same TOML files that define the actor:
`workers/control-plane.toml`, runnable `workers/*.toml`, and
`targets/<id>.toml`. Use `codex-automation prompt render` to preview the
merged prompt before execution.

Bootstrap registers targets in SQLite and writes human-facing target config
under `targets/<id>.toml` in the thin control workspace. Future generated target
skills should be written to app-managed artifacts or explicitly exported into
the control workspace when a human wants to inspect them.

Generated runner prompts should ask workers to report through
`codex-automation result submit` when available. That command is the primary
completion API: it records the result and closes the workorder, runner, and
reusable worker-thread session inline. Result JSON is a fallback handoff path:
a worker can return a final JSON object with `workorder_id`, `status`,
`summary`, and `next_action`; the controller can save it to the runner package
`result.json`, and `runner import-results` ingests it into the same result
table. Do not run `runner refresh`; normal completion is inline through
`result submit`, and fallback ingestion is explicit through
`runner import-results`.
