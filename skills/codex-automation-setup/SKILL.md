---
name: codex-automation-setup
description: Bootstrap or update codex-automation for a target repository, including clone or pull guidance, local doctor checks, target scan, config generation, first workorder creation, and control-plane handoff.
metadata:
  short-description: Set up codex-automation for a repo
---

# codex-automation-setup

Use this skill when a user asks to install, update, bootstrap, or hand off a
repository to `codex-automation`.

## Workflow

1. Confirm the target repository path or Git URL from the user request.
2. Ensure the `codex-automation` source is present locally, cloning or pulling
   only when explicitly needed by the task.
3. Run the doctor command:
   `PYTHONPATH=src python3 -m codex_automation doctor --json`.
4. Run the target registry check:
   `PYTHONPATH=src python3 -m codex_automation targets --json`.
5. If `targets.legacy` contains an existing app such as `route2048`, tell the
   user that the checkout already has that working legacy control plane. Ask
   whether they want to add another target before running `init`.
6. Initialize a new target only after the user confirms the target:
   `PYTHONPATH=src python3 -m codex_automation init <target> --profile balanced`.
7. Run one control-plane step:
   `PYTHONPATH=src python3 -m codex_automation run-once <target> --json`.
8. If the target already has a bespoke automation root, run
   `PYTHONPATH=src python3 -m codex_automation import-automation <target> <existing-root> --json`.
9. After importing prior automation, run
   `PYTHONPATH=src python3 -m codex_automation evaluate-parity <target> --json`.
10. If edit workers are allowed, run
   `PYTHONPATH=src python3 -m codex_automation prepare-worktree <target> --json`.
11. Read the generated worker prompt and hand the next agent to that prompt.
12. Use `PYTHONPATH=src python3 -m codex_automation workers <target> --json`
    to inspect worker registry truth after dispatch or result sync.
13. Use `PYTHONPATH=src python3 -m codex_automation dispatch-worker <target> --json`
    to create a plan-only Codex runner record. Add `--execute` only when the
    supervising agent should start a detached Codex CLI worker.
14. Use `approvals`, `plan-legacy`, and `plan-release` for the human-decision
    inbox, imported legacy revalidation, and approval-gated release planning.
15. Use `run-once <target> --progress-jsonl --operator-json --json` for
    operator-facing heartbeat runs.
16. Use `auto-commit <target> --dry-run --json` before enabling
    `run-once --allow-auto-commit`.

## Boundaries

- Do not push, deploy, delete, or edit target source files during setup.
- Keep setup writes inside the target repo's `.codex-automation/`.
- If the target already has automation state, run `status` first and update
  existing config instead of overwriting it silently.
- Treat `config.yaml` as the source of truth for autonomy and skill selection.
- Do not treat email, silence, or generated summaries as approvals; approval
  package decisions must be explicit target-local records.
- Do not enable auto-commit during setup. It is a post-bootstrap control-plane
  operation and still requires an editable autonomy profile.
- Do not assume this skill is active merely because it exists in the repository.
  It must be installed under `$CODEX_HOME/skills/codex-automation-setup` and
  Codex must be restarted before the skill is discoverable.

When the user provides a Git URL instead of a local path, use
`scripts/setup.py <git-url> --workspace targets/`. The script clones the target
or fast-forwards an existing checkout, runs doctor/init/run-once, records a
plan-only worker runner, and prints worker plus approval summaries.

## Update Flow

For updates, pull the `codex-automation` repo, run `doctor`, then run
`PYTHONPATH=src python3 -m codex_automation update <target> --json`. The update
command preserves config, backs up state, regenerates generated pack artifacts,
and rewrites the controller handoff.
