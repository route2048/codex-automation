# CLI App Architecture

`codex-automation` is a CLI-first local application.

## Directory Roles

```text
codex-automation-control/      # thin Codex App control workspace
  worktrees/<target-id>/       # shared read-only worker Git worktree
  worktrees/<target-id>-runners/<runner-id>/ # per-runner edit worktrees
target-repo/                   # product or OSS repository being automated
OS app data/codex-automation/  # SQLite, logs, artifacts, backups
```

The source checkout is a maintainer concern. Installed users only need the
binary, a control workspace, target repositories, and app-managed state.

The control workspace exists so a human and Codex App have a clean project to
open. It can supervise multiple targets and should keep a target-neutral name.
It is initialized as its own Git root so Codex App does not attach control-plane
threads to a parent workspace project. It contains human-facing config,
reports, and app-managed worker worktrees:

```text
codex-automation-control/
├── AGENTS.md
├── README.md
├── .git/
├── codex-automation.toml
├── workers/
│   ├── control-plane.toml
│   ├── repo-maintainer.toml
│   ├── ops-analyst.toml
│   ├── release-manager.toml
│   ├── security-auditor.toml
│   └── deploy-manager.example.toml
├── targets/
│   ├── <target-id>.toml
│   └── <target-id>.scopes.toml
├── worktrees/
│   └── <target-id>/
└── reports/
```

SQLite, logs, runner artifacts, backups, and event history do not belong there.
The `worktrees/` directory is generated and ignored by the control workspace
Git repository.

Default control-workspace files are stored as normal source templates under
`crates/codex-automation-core/templates/control-workspace/` and embedded into
the binary with `include_str!`. This keeps the distributed binary
self-contained while making worker definitions and generated workspace files
easy to review in the source tree.

## App State

Durable application state lives in the OS app data directory:

```text
macOS:   ~/Library/Application Support/codex-automation/
Linux:   $XDG_STATE_HOME/codex-automation/ or ~/.local/state/codex-automation/
Windows: %LOCALAPPDATA%/codex-automation/
```

The app state root contains:

```text
codex-automation.sqlite
logs/
artifacts/
backups/
```

`CODEX_AUTOMATION_HOME` overrides this location for tests and advanced local
development.

Use `codex-automation paths --json` to inspect the resolved app-state paths.
When a control workspace is available, include it to see both sides of the app:

```bash
codex-automation paths --workspace ~/workspace/codex-automation-control --json
```

## SQLite Boundary

SQLite is the source of truth for:

- registered control workspaces
- registered targets
- worker definitions
- workorders
- result submissions
- event history
- runner package records
- approval records
- loop runs

Worker result JSON is an import/export artifact. The primary operation is:

```bash
codex-automation result submit <target-id> ...
```

This lets the CLI validate required fields, status values, target existence,
and state transitions inside one transaction.

## Bootstrap

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
codex-automation init ~/workspace/target-repo --workspace ~/workspace/codex-automation-control --profile balanced --json
```

Use the optional language flags when the operator wants compact English
operational prompts but Japanese final reports and result summaries:
`--prompt-language en --final-response-language ja --result-summary-language ja`.

Manual bootstrap uses the same lower-level commands:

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
codex-automation heartbeat run my-app --json
codex-automation prompt render my-app --workorder-id demo --worker repo-maintainer --json
codex-automation result submit my-app --workorder-id demo --status fixed --summary "..." --next-action no_action
codex-automation runner import-results my-app --json
```

`runner import-results` is only for fallback package `result.json` ingestion.
Do not run `runner refresh`; `result submit` closes normal runner completion
inline.

The target repository is not modified during this bootstrap path. Runner
dispatch creates detached Git worktrees under the control workspace and points
Codex workers there. Read-only work uses the shared
`worktrees/<target-id>/` checkout. Focused edit work uses isolated
`worktrees/<target-id>-runners/<runner-id>/` checkouts. Runner packages are
created under the OS app-state `artifacts/runners/` directory. Runner logs live
under OS app-state `logs/runners/`.

Read-only discovery workorders are scoped through the editable
`targets/<id>.scopes.toml` registry and dispatched in parallel on the shared
worktree through target `[discovery]` limits. Stable scope ids drive per-scope
worker thread reuse; SQLite `scope_states` records dynamic run history and
finding signals. Focused edit workorders can be launched in parallel through
per-runner worktrees. High-risk path labels such as deploy, payments, auth, or
security are context signals for local worktree edits. Release, deploy, push,
publish, destructive, provider-state, and shared-worktree mutations stay
single-active per target and require their own approval gates.

## Update

The setup skill is the update entrypoint. It refreshes the release binary and
then delegates local state work to the CLI:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
python3 ~/.codex/skills/codex-automation-setup/scripts/update.py --workspace ~/workspace/codex-automation-control --target-id my-app --json
```

`codex-automation update --json` is the state update primitive: it applies DB
migrations, checks paths, lists targets, refreshes a target pack when a target
is selected, and performs a heartbeat dry-run. It never starts detached
runners.

## Install And Uninstall Boundary

Released users install the setup skill from GitHub Releases with
`scripts/install-skill.sh`. The skill installs the released binary when needed
and then initializes targets. `scripts/install.sh` remains a binary-only
installer for package-manager-style workflows.

`codex-automation uninstall` owns only codex-automation-created runtime files:

```bash
codex-automation uninstall --workspace ~/workspace/codex-automation-control --json
codex-automation uninstall \
  --remove-app-state \
  --remove-skills \
  --remove-control-workspace \
  --workspace ~/workspace/codex-automation-control \
  --yes \
  --json
```

It never removes target repositories. It does not remove the binary because
that belongs to the installer or package manager used to install it.
