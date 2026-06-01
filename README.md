# codex-automation

Local-first control plane for Codex automation workflows.

`codex-automation` helps an AI agent register a repository as an automation
target, create target-local state, dispatch focused worker prompts, sync result
JSON, manage approval gates, and report progress through operator-friendly JSON.

The public core is target-agnostic. Project-specific automation lives in local
target configuration or private packs.

## Current Checkout

This working checkout also contains an existing private legacy target:

- `apps/route2048/`: live route2048 control-plane pack and state
- `.worktrees/route2048/`: ignored worker checkout used by that legacy pack

Before adding another target, ask Codex to inspect the current target registry:

```bash
PYTHONPATH=src python3 -m codex_automation targets --json
```

If `route2048` appears under `targets.legacy`, this checkout already has a
working route2048 automation surface. The next question should be whether the
operator wants to add another target.

## Public Core

- target-local state under `.codex-automation/`
- generated config, policy, lanes, skills, and controller handoff prompt
- read-only discovery, test-run, maintenance, legacy revalidation, and release
  planning workorders
- worker registry plus plan-only or detached Codex CLI runner state
- result JSON validation, sanitization, queue sync, and follow-up planning
- approval packages and a human decision inbox for risky or blocked work
- progress JSONL, compact operator JSON, and live runner truth summaries
- profile-gated dirty worktree classification and optional explicit auto-commit
- parity import/evaluation for replacing a bespoke automation control plane

## Setup Skill

The setup skill is distributed in this repository at:

```text
skills/codex-automation-setup/
```

Codex does not automatically load skills from a cloned repository. Install the
skill into `$CODEX_HOME/skills` with the built-in `skill-installer`, then
restart Codex:

```text
Install the codex-automation-setup skill from github.com/<owner>/codex-automation at skills/codex-automation-setup.
```

After restart, ask:

```text
Use codex-automation-setup for this repository.
```

The skill first runs `targets --json`. If an existing target such as route2048
is already active, it reports that and asks whether another target should be
enabled before it writes new setup state.

## Quick Smoke

```bash
python3 -m pytest
PYTHONPATH=src python3 -m codex_automation doctor --json
PYTHONPATH=src python3 -m codex_automation targets --json
PYTHONPATH=src python3 -m codex_automation init tests/fixtures/simple-server
PYTHONPATH=src python3 -m codex_automation run-once tests/fixtures/simple-server --json
PYTHONPATH=src python3 -m codex_automation status tests/fixtures/simple-server --json
```

Fixture smoke matrix:

```bash
python3 scripts/run_target_smoke.py \
  --fixture simple-server \
  --fixture node-package \
  --fixture docs-repo \
  --fixture monorepo-lite \
  --profile observe
```

## Publication Boundary

Do not publish live state or private packs directly. Public release artifacts
should include only the files listed in `MANIFEST.public.json`. In this checkout,
`apps/route2048/`, `.worktrees/`, `.archive/`, `.mirrors/`, notification state,
worker state, queue files, and real workorders are private runtime data.

Build a sanitized tree with:

```bash
python3 scripts/build_public_export.py --output .public-export/codex-automation
```

Review the export before creating a public GitHub repository.

## Local Commands

```bash
PYTHONPATH=src python3 -m codex_automation workers <target> --json
PYTHONPATH=src python3 -m codex_automation dispatch-worker <target> --json
PYTHONPATH=src python3 -m codex_automation refresh-runners <target> --json
PYTHONPATH=src python3 -m codex_automation approvals <target> --json
PYTHONPATH=src python3 -m codex_automation prepare-worktree <target> --json
PYTHONPATH=src python3 -m codex_automation import-automation <target> <existing-automation-root> --json
PYTHONPATH=src python3 -m codex_automation evaluate-parity <target> --json
PYTHONPATH=src python3 -m codex_automation plan-legacy <target> --json
PYTHONPATH=src python3 -m codex_automation plan-release <target> --json
PYTHONPATH=src python3 -m codex_automation auto-commit <target> --dry-run --json
PYTHONPATH=src python3 -m codex_automation run-once <target> --progress-jsonl --operator-json --json
```

`dispatch-worker` defaults to a safe plan-only mode. Add `--execute` only when
the supervising agent is ready to start a detached Codex CLI worker. The command
never passes model overrides; it uses the local Codex configuration.
