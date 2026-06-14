# codex-automation

`codex-automation` is a local-first Rust CLI for setting up and supervising
Codex automation against one or more repositories.

This is an unofficial project. It is not affiliated with, endorsed by, or
sponsored by OpenAI.

The app keeps human-facing configuration in a thin Codex App workspace, while
durable runtime state lives in a local SQLite database under the OS application
data directory. Target repositories stay clean during setup.

## Install The Setup Skill

Most users start by installing the Codex setup skill. The skill can then
install the released binary, initialize the control workspace, register a
target repository, create the Codex App control-plane thread, and hand off to
that thread.

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
```

Restart or open a new Codex thread, then ask:

```text
Use $codex-automation-setup to enable codex-automation for this repository.
```

The setup skill installs the binary from GitHub Releases when
`codex-automation` is not already available on `PATH`.

Verify the installed binary with:

```bash
codex-automation --version
codex-automation doctor --json
codex-automation db doctor --json
codex-automation paths --json
```

`paths --json` reports `control_workspace: null` until a workspace is supplied
with `--workspace`; that is expected during first-run inspection.
If `--version` fails on an older release binary, run `codex-automation --help`
and `codex-automation doctor --json`, then update to a newer release.

Developers can install from source:

```bash
cargo install --path crates/codex-automation-cli --locked
```

During development, run it from the workspace:

```bash
cargo run --quiet -p codex-automation-cli --bin codex-automation -- doctor --json
```

## Layout

For normal use, keep the installed binary, control workspace, app state, and
target repos separate. The control workspace can live in any user-visible
directory; the setup skill creates the Codex App control-plane thread rooted
there:

```text
codex-automation-control/      # thin Codex App control workspace
  worktrees/<target-id>/       # shared read-only worker Git worktree
  worktrees/<target-id>-runners/<runner-id>/ # per-runner edit worktrees
target-repo/                   # canonical product or OSS repository
OS app data/codex-automation/  # SQLite, logs, artifacts, backups
```

Use one generic control workspace for multiple targets. Avoid target-specific
workspace names such as `codex-automation-my-app-control` unless intentionally
running a separate isolated automation instance.

Maintainers may also have a separate `codex-automation-src/` source checkout,
but end users do not need it after installing the binary.

The generated control workspace looks like this:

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

Generated workspace defaults are maintained as normal source files under
`crates/codex-automation-core/templates/control-workspace/` and embedded into
the binary at build time.

## Bootstrap

Initialize a control workspace and register a target in one command:

```bash
codex-automation init <target-path-or-git-url> --workspace ./codex-automation-control --profile balanced --json
```

Preview the same setup without writing files or cloning Git URLs:

```bash
codex-automation init <target-path-or-git-url> --workspace ./codex-automation-control --profile balanced --plan --json
```

The plan reports whether the chosen control workspace already exists, whether
it looks like a source checkout, and where app-state artifacts would be written.
`init` refuses to initialize a non-empty directory without
`codex-automation.toml` unless `--overwrite-workspace` is passed.

The init command clones or resolves the target, runs doctor checks,
initializes or reuses the thin control workspace, registers the target in
SQLite, loads the default runnable workers, generates a target pack, runs the
first heartbeat, creates a Codex App runner handoff package, and prints a
machine-readable control-plane thread handoff for the setup skill. The heartbeat
does not launch detached or headless Codex processes. The handoff includes the
resolved binary path, so agents can use an absolute command when
`codex-automation` is not on `PATH`. Setup output includes target Git state
before and after setup, plus an `unchanged` flag.

Creating the control-plane thread is only part of setup. The handoff also
includes a `supervisor_install` payload: agents should discard stale heartbeat
automations, create a fresh heartbeat targeting the new control-plane thread,
then record the pair with `codex-automation supervisor install`. The new
heartbeat is `ACTIVE` for a fresh setup, but a matching existing `PAUSED`
heartbeat stays `PAUSED` unless the user explicitly asks to resume it.
Until that record exists in `control-plane-state.toml`, the supervisor is
pending.

Target setup also expands `--profile` into explicit `[autonomy]`,
`[approval_policy]`, `[security]`, `[integration_policy]`, and
`[release_policy]` sections in `codex-automation-control/targets/<id>.toml`.
The profile is only a preset label; the generated policy booleans are the
source of truth. `release` is not a target profile; release work belongs to
`release-manager` and `[release_policy]`.

Target setup also writes `[language_policy]`. By default, generated operational
prompts stay compact in English while final user-facing reports and
`codex-automation result submit --summary` text are requested in Japanese. Use
`--prompt-language`, `--final-response-language`, and
`--result-summary-language` on `init` or `target add` to customize that split.

Target setup also writes `[discovery]` and
`targets/<id>.scopes.toml`. The target TOML keeps parallelism limits; the scope
registry is the editable discovery map. Setup generates route2048-like scopes
when matching app/service/deploy paths are present, otherwise it falls back to
generic source, test, build, docs, and ops scopes. Read-only exploration can run
in parallel on the shared worktree, and each enabled scope gets stable per-scope
worker thread reuse. Runtime state for scope runs, findings, and quiet streaks
lives in SQLite `scope_states`; do not edit it by hand. By default, repeated
heartbeats skip scopes that are already `quiet` at the current target HEAD. Set
`[discovery].rescan_quiet_same_head = true` only when you want every heartbeat
to rescan quiet unchanged scopes.

Focused edit workorders use per-runner worktrees so multiple safe fixes can be
launched from the same heartbeat without sharing a checkout. The defaults allow
up to four open discovery workorders per target and four new discovery
workorders per heartbeat.

The same target file records integration discovery. It captures the observed
current branch, `origin/HEAD` when available, upstream, dirty state, default
high-risk path patterns, and the policy that controls local autonomous source
integration. It does not assume `develop`. The default `balanced` and `active`
profiles enable local checkpoint/merge behavior; `observe` and `suggest` stay
confirmation-first. Dirty canonical source changes are classified and committed
locally before integration; unknown files go to a miscellaneous checkpoint,
high-risk local files are committed separately, and secret-like or oversized
files stop for operator handling. Push, deploy, publish, and provider mutations
remain outside this local integration lane.

Codex App control-plane thread creation requires the control workspace to be an
existing saved project. If it is not registered yet, the setup skill must stop,
ask the user to add the exact `codex-automation-control` path as a saved
project, and resume with the small handoff payload's
`control_plane_thread.resume_command`.
It must not create the control-plane thread in a parent workspace project.

Manual bootstrap uses the same primitives:

```bash
codex-automation workspace init ./codex-automation-control
codex-automation target add my-app --repo ./target-repo --workspace ./codex-automation-control --prompt-language en --final-response-language ja --result-summary-language ja
codex-automation worker add my-app --from-file ./codex-automation-control/workers/repo-maintainer.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/ops-analyst.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/release-manager.toml
codex-automation worker add my-app --from-file ./codex-automation-control/workers/security-auditor.toml
codex-automation target pack my-app --json
codex-automation heartbeat run my-app --json
codex-automation db doctor --json
codex-automation target status my-app --json
```

## Update

Refresh the setup skill from GitHub Releases, then let the skill update the
binary and validate local state:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
python3 ~/.codex/skills/codex-automation-setup/scripts/update.py \
  --workspace ./codex-automation-control \
  --target-id my-app \
  --json
```

The updater replaces the release binary, runs `codex-automation update --json`,
applies database migrations, checks registered targets, regenerates the target
pack for the selected target, and runs a heartbeat dry-run without starting
detached workers.

Use update when `codex-automation target list --json` shows the requested target
is already registered.

For state-only validation with the installed binary:

```bash
codex-automation update --workspace ./codex-automation-control --target-id my-app --check --json
```

## Uninstall

Preview removal first:

```bash
codex-automation uninstall --workspace ./codex-automation-control --json
```

Remove app-state, the setup skill, and a generated control workspace:

```bash
codex-automation uninstall \
  --remove-app-state \
  --remove-skills \
  --remove-control-workspace \
  --workspace ./codex-automation-control \
  --yes \
  --json
```

`uninstall` never deletes target repositories. It also does not remove the
binary because binary removal depends on the installer or package manager. For
`scripts/install.sh`, remove the installed file from `~/.local/bin` or the
directory passed with `--install-dir`.

## Result Recording

Workers should report through the CLI instead of writing control-plane state by
hand:

```bash
codex-automation result submit my-app \
  --workorder-id <id> \
  --status fixed \
  --summary "Applied the focused fix." \
  --next-action no_action
```

Existing JSON result artifacts can be imported:

```bash
codex-automation result submit my-app --from-file result.json
codex-automation result list my-app --json
```

## Control Loop

Register a worker definition from the control workspace:

```bash
codex-automation worker add my-app --from-file ./codex-automation-control/workers/repo-maintainer.toml
codex-automation worker list my-app --json
```

Worker TOML defines role, skills, allowed workorder kinds, sandbox, approval
policy, autonomy profile, concurrency, and `custom_instructions`. The
orchestration instructions live beside them in `workers/control-plane.toml`;
target-specific instructions live in `targets/<target-id>.toml`.

`workers/security-auditor.toml` is registered by default. It handles explicit
security workorders such as `security_scan`, `threat_model`,
`attack_path_analysis`, and `security_review`; the generated `[security]`
target policy also builds a security-surface model from scope metadata such as
entrypoints, trust boundaries, sensitive data classes, and external side
effects. Heartbeat creates or refreshes a read-only `threat_model` workorder
when that surface model changes, and can auto-escalate security-sensitive
discovery findings to a read-only `security_review` before a fix workorder is
created. It treats the target source as read-only and writes detailed threat
models or security reports to the control workspace under
`reports/security/<target-id>/...`. Codex Security plugin skills are preferred
when available; without them, the worker performs a baseline local security
review and records that plugin-backed coverage was not used.

Generated workspaces also include `workers/deploy-manager.example.toml`. Load
that example, or a target-specific copy of it, only when the target should be
allowed to run deployment, push, or publish workorders:

```bash
codex-automation worker add my-app --from-file ./codex-automation-control/workers/deploy-manager.example.toml
```

Create and inspect workorders:

```bash
codex-automation workorder create my-app \
  --id inspect-1 \
  --kind repo_discovery \
  --title "Inspect target repository" \
  --payload-json '{"scope":"read_only"}'
codex-automation workorder list my-app --json
codex-automation prompt render my-app --workorder-id inspect-1 --worker repo-maintainer --json
```

Run one control-plane step:

```bash
codex-automation target pack my-app --json
codex-automation heartbeat run my-app --json
```

Inspect control-plane thread handoff payloads and existing heartbeats without
re-reading the full setup output:

```bash
codex-automation supervisor automations --workspace ./codex-automation-control my-app --json
codex-automation supervisor handoff my-app --workspace ./codex-automation-control --json
```

Plan a Codex App runner handoff and record approvals:

```bash
codex-automation heartbeat run my-app --json
codex-automation runner list my-app --json
codex-automation runner status my-app <runner-id> --json
codex-automation runner mark-started my-app <runner-id> --thread-id <worker-thread-id> --json
codex-automation runner import-results my-app --json
codex-automation target integrate my-app --dry-run --json
codex-automation approval request my-app --workorder-id inspect-1 --reason "Needs operator decision" --json
codex-automation approval record my-app approval-inspect-1 --decision approved --message "Approved" --json
```

Deployment, push, publish, production, destructive, and migration workorders
are approval-gated before runner dispatch. Create an approval, record an
approved decision, and then dispatch the dedicated worker:

```bash
codex-automation workorder create my-app \
  --id deploy-staging-1 \
  --kind staging_deploy \
  --title "Deploy staging" \
  --payload-json '{"environment":"staging","authority":{"deploy":true},"rollback":"use previous image"}'
codex-automation approval request my-app --workorder-id deploy-staging-1 --reason "Approve staging deploy" --json
codex-automation approval record my-app approval-deploy-staging-1 --decision approved --message "Approved" --json
codex-automation runner dispatch my-app --workorder-id deploy-staging-1 --worker deploy-manager --json
```

Runner dispatch creates a target worktree and a handoff package for Codex App.
Read-only packages use the shared `worktrees/<target-id>/` checkout; focused
edit packages use isolated `worktrees/<target-id>-runners/<runner-id>/`
checkouts. `codex-automation` does not launch headless Codex processes. The
control-plane thread either creates a worker thread in the control workspace
project or reuses an idle worker thread recorded in `command.json` under
`worker_thread_session`. Workers open the package `working_directory` before
reading or editing source. Workers do not edit the canonical target repository
directly. After creating or reusing a worker thread, the control plane records
the launched package with `runner mark-started` so later heartbeats do not
duplicate the same handoff. Workers can record results through
`codex-automation result submit`; that command closes the result, workorder,
runner, and reusable worker-thread session inline. If a worker cannot run the
CLI, a controller can save the worker's final JSON object to the package
`result.json` and run `codex-automation runner import-results`.

Heartbeat creates runner handoff packages under the OS app-state artifacts
directory. Each package contains `prompt.md`, `handoff.md`, `result.json`, and
`command.json`. `runner import-results` is a fallback recovery path for package
`result.json` files, not part of the normal result-submission flow.

After result submission, heartbeat evaluates `[integration_policy]`. For default
`balanced` and `active` targets, local autonomous integration is enabled:
heartbeat classifies and checkpoint-commits dirty canonical source changes,
auto-commits completed worker worktree edits, rebases the assigned worker
worktree onto the canonical checkpoint, runs required tests, and fast-forwards
the configured canonical branch. Secret-like paths and oversized files block
local checkpointing for operator handling. The lane never pushes; pushing,
deployment, publishing, and provider mutation remain separate approval-gated
policies.

Target packs include Git branch, head, dirty status, staged/unstaged counts,
and untracked counts when the target is a Git checkout.

## Current Core

- Rust binary CLI with no Python runtime requirement for normal operation
- OS-specific app state directory with `CODEX_AUTOMATION_HOME` override
- SQLite schema for workspaces, targets, workers, workorders, results, events,
  loop runs, runner packages, and approvals
- thin Codex App control workspace generation
- target registration without modifying the target repo
- shared-per-target Git worktree materialization for worker handoffs
- workspace-local worker TOML definitions
- approval-gated custom workers for deploy, push, publish, and destructive
  workorders
- worker add/list/status
- workorder creation/list/status
- target pack generation
- sharded read-only discovery and heartbeat orchestration
- runner handoff package generation, refresh, list, and status
- approval request/list/record
- transactional result submission and listing
- safe uninstall planning/removal for app-state, setup skill, and generated
  control workspaces
- `paths --json` for inspecting control-workspace and app-state locations
- agent-first `init` command
- first-class `update` command for database migration, target validation,
  target-pack refresh, and heartbeat dry-run

Upcoming control-plane work should build on the SQLite boundary: richer
workorder generation should remain first-class CLI operations instead of
target-local files.

## Setup Skill

End users only install the setup skill:

```text
skills/codex-automation-setup/
```

Install the skill into `$CODEX_HOME/skills` from GitHub Releases, then restart
or open a new Codex thread:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
```

After restart, ask:

```text
Use codex-automation-setup for this repository.
```

To inspect where a setup wrote control and app-state files:

```bash
codex-automation paths --workspace ./codex-automation-control --json
```

Do not install `codex-automation-dev` or any maintainer release skill in normal
user environments. They are for project verification and publication work, not
for bootstrapping target repositories.

## Test

```bash
cargo fmt --all -- --check
cargo test --workspace
```

## Maintainer Verification

The developer verification skill is public for maintainers and contributors,
but it is not part of the end-user setup path:

```text
skills/codex-automation-dev/
```

Use it before publishing or release work:

```bash
python3 skills/codex-automation-dev/scripts/verify_clean_install.py --repo . --json
python3 skills/codex-automation-dev/scripts/verify_skill_install.py --repo . --install-setup-skill --install-dev-skill --overwrite --json
```

For disposable Linux install verification, run Docker explicitly:

```bash
bash skills/codex-automation-dev/scripts/verify_docker_install.sh .
```

The Docker verifier uses a temporary container and must not be confused with
target app service startup. It does not push, deploy, or run real workers.

The release operator skill is intentionally private and is not shipped in this
repository. It owns public export, push, tag, GitHub Actions monitoring, and
release-asset smoke checks for maintainers.
