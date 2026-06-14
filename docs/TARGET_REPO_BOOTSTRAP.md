# Target Repo Bootstrap

Bootstrap registers a target repository without writing runtime state into the
target repo.

## Shape

```text
~/workspace/codex-automation-control/       # thin Codex App control workspace
├── AGENTS.md
├── README.md
├── codex-automation.toml
├── workers/
│   ├── control-plane.toml
│   ├── repo-maintainer.toml
│   ├── ops-analyst.toml
│   ├── release-manager.toml
│   ├── security-auditor.toml
│   └── deploy-manager.example.toml
├── targets/
│   ├── my-app.toml
│   └── my-app.scopes.toml
├── worktrees/
│   ├── my-app/                    # shared read-only worker worktree
│   └── my-app-runners/<id>/       # per-runner edit worktrees
└── reports/

OS app data/codex-automation/
├── codex-automation.sqlite
├── logs/
├── artifacts/
└── backups/

~/workspace/target-repo/            # target repository
```

The source checkout is only needed by maintainers. End users install the binary
and can put the control workspace anywhere, for example
`~/project01/codex-automation-control`. The control workspace can supervise
multiple targets, so keep its name target-neutral unless intentionally creating
an isolated single-target automation instance. The setup skill creates a Codex
App control-plane thread rooted at that workspace after `init` succeeds.

The target repository is not modified by `workspace init` or `target add`.
Runner dispatch materializes Git worktrees under the control workspace and hands
the package `working_directory` to Codex workers. Read-only work uses the shared
worktree; focused edit work uses per-runner worktrees. The canonical target
repository remains the integration source and should not be edited directly by
workers. Dispatch requires the target to be a Git checkout with at least one
commit.

Read-only discovery can run in parallel on that shared worktree when target
`[discovery].allow_parallel_read_only` is enabled. Discovery scope definitions
come from `targets/my-app.scopes.toml`, which is generated at target
registration and intentionally human-editable. The CLI prefers enabled
`[[scopes]]` entries over fallback `[discovery].shards`, includes the selected
scope definition in every generated discovery workorder, and records dynamic
scope run state in SQLite `scope_states`.

Focused edit workorders can run in parallel through per-runner worktrees.
High-risk path labels and generated security surfaces are context signals for
local maintenance when `can_edit_local_high_risk_paths=true`, not deployment or
provider-state authority. Shared-worktree edit, deploy, push, publish,
provider-state, and destructive lanes remain single-active per target.

## Commands

Install the setup skill from GitHub Releases:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
```

The setup skill installs the released binary when `codex-automation` is not
already available on `PATH`.

Confirm the binary and inspect existing state before setup:

```bash
codex-automation --version
codex-automation doctor --json
codex-automation db doctor --json
codex-automation paths --json
codex-automation target list --json
```

If `paths --json` shows `control_workspace: null`, no workspace was supplied to
that command. Pass `--workspace <control-workspace>` when inspecting a chosen
control workspace.
If an older release binary rejects `--version`, continue with `--help` and
`doctor --json`, then update the binary.

Preview setup before writing:

```bash
codex-automation init ~/workspace/target-repo --workspace ~/workspace/codex-automation-control --profile balanced --plan --json
```

One-command setup:

```bash
codex-automation init ~/workspace/target-repo --workspace ~/workspace/codex-automation-control --profile balanced --json
```

Add `--prompt-language en --final-response-language ja --result-summary-language ja`
when the generated operational prompts should stay compact in English while
final reports and result summaries are Japanese.

Use one-command setup only for a new target registration. If `target list
--json` already shows the target, use the update flow instead. `init` creates
the first workorder and Codex App runner handoff package, but it does not launch
detached or headless Codex processes. It also prints
`handoff.control_plane_thread`, which the setup skill must use to create the
dedicated control-plane thread. Worker handoffs point Codex App at the shared
worktree, not the canonical target repository.
The handoff includes the resolved binary path for agents whose shell does not
have `codex-automation` on `PATH`.
For thread creation after init, prefer
`codex-automation supervisor handoff <id> --workspace <control-workspace> --json`
because it emits only the saved-project requirement, initial control-plane
prompt, supervisor install payload, and matching automation scan.

Manual setup:

```bash
codex-automation workspace init ~/workspace/codex-automation-control
codex-automation paths --workspace ~/workspace/codex-automation-control --json
codex-automation target add my-app --repo ~/workspace/target-repo --workspace ~/workspace/codex-automation-control
codex-automation target pack my-app --json
codex-automation worker add my-app --from-file ~/workspace/codex-automation-control/workers/repo-maintainer.toml
codex-automation worker add my-app --from-file ~/workspace/codex-automation-control/workers/ops-analyst.toml
codex-automation worker add my-app --from-file ~/workspace/codex-automation-control/workers/release-manager.toml
codex-automation worker add my-app --from-file ~/workspace/codex-automation-control/workers/security-auditor.toml
codex-automation db doctor --json
codex-automation target status my-app --json
codex-automation heartbeat run my-app --json
```

`workers/security-auditor.toml` is registered by default for explicit security
workorders, generated threat models, and automatic `[security]` policy
escalations. Target scope registries describe security surfaces as entrypoints,
trust boundaries, sensitive data classes, and external side effects. Heartbeat
can create a read-only `threat_model` workorder when those surfaces are new or
changed, and security-sensitive discovery findings can be routed to a read-only
`security_review` before a fix workorder is created. The worker prefers Codex
Security plugin skills when they exist and otherwise performs baseline local
review. Detailed threat models and security reports should be stored under
`reports/security/<target-id>/...` in the control workspace.

`workers/deploy-manager.example.toml` is generated but not registered by
default. Load it, or a target-specific copy, only when the target should run
deployment, push, or publish workorders. These workorders require an approved
approval record before runner dispatch.

Target packs include Git branch/head/dirty counts when the target is a Git
checkout. Treat dirty state as a context signal; setup still must not edit the
target repo. Worker worktrees are created from the committed target `HEAD`;
uncommitted target changes are reported as context but are not copied into those
worktrees.

Customize `workers/control-plane.toml`, runnable `workers/*.toml`, and
`targets/my-app.toml` before execution when the target needs local policy.
Customize `targets/my-app.scopes.toml` when discovery should follow particular
subsystems, packages, services, or risk boundaries. Keep scope ids stable when
you want Codex App worker threads to be reused for the same subsystem.
Preview the merged prompt with:

```bash
codex-automation prompt render my-app --workorder-id <id> --worker repo-maintainer --json
```

For a one-command setup from a local path or Git URL:

```bash
codex-automation init <target-path-or-git-url> --workspace ~/workspace/codex-automation-control --clone-dir ~/workspace/checkouts --profile balanced --json
```

## Result Submission

Worker results should be recorded through the CLI:

```bash
codex-automation result submit my-app \
  --workorder-id <id> \
  --status fixed \
  --summary "..." \
  --next-action no_action
```

The CLI validates required fields, known status values, target registration, and
records one SQLite transaction. JSON files remain useful as import/export
artifacts:

```bash
codex-automation result submit my-app --from-file result.json
```

Do not run `codex-automation runner refresh`; normal completion is inline
through `result submit`, and fallback package ingestion is explicit through
`codex-automation runner import-results`.

## Reset Or Uninstall

Preview removal:

```bash
codex-automation uninstall --workspace ~/workspace/codex-automation-control --json
```

Remove generated automation state and the setup skill:

```bash
codex-automation uninstall \
  --remove-app-state \
  --remove-skills \
  --remove-control-workspace \
  --workspace ~/workspace/codex-automation-control \
  --yes \
  --json
```

Target repositories are never removed by uninstall.

## Update

Refresh the setup skill, replace the binary, migrate the local database, and
dry-run the control loop:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
python3 ~/.codex/skills/codex-automation-setup/scripts/update.py \
  --workspace ~/workspace/codex-automation-control \
  --target-id my-app \
  --json
```

For validation without replacing the binary:

```bash
codex-automation update --workspace ~/workspace/codex-automation-control --target-id my-app --check --json
```
