# Agent Bootstrap

This document is for an AI agent that has pulled `codex-automation` and
needs to bring a target repository under automation.

## Required Order

1. Inspect this repository with `git status --short` and `python3 -m pytest`.
2. Run `PYTHONPATH=src python3 -m codex_automation doctor --json`.
3. Run `PYTHONPATH=src python3 -m codex_automation targets --json`.
4. If the output lists `route2048` under `targets.legacy`, report that this
   checkout already has a working route2048 legacy control plane and ask
   whether another target should be enabled.
5. Pick a target repository only after the operator confirms a new target. For
   development, use `tests/fixtures/simple-server`.
6. Run `PYTHONPATH=src python3 -m codex_automation init <target>`.
7. Run `PYTHONPATH=src python3 -m codex_automation run-once <target> --json`.
8. Read the generated worker prompt under `.codex-automation/workorders/`.
9. Place a valid result JSON under `.codex-automation/results/` and run
   `run-once` again to verify queue sync.
10. Read `.codex-automation/generated/CONFIG_DESIGN_PROMPT.md` when the target
   needs a stronger custom policy or skill layout.
11. If source edits will be delegated, run `prepare-worktree` first so workers
   can use an isolated checkout.
12. If the target already has a bespoke automation system, run
   `import-automation` and incorporate the generated summary into the config
   design pass.
13. Run `evaluate-parity` after importing prior automation to identify which
   existing control-plane capabilities are covered or still missing.
14. Use `workers <target> --json` to inspect prompt dispatch and result sync
    state before deciding whether to resume or retire a worker.
15. Use `dispatch-worker <target> --json` for a plan-only Codex CLI runner
    record. Add `--execute` only after confirming the supervising agent should
    start a detached worker process.
16. Use `approvals <target> --json`, `plan-legacy <target> --json`, and
    `plan-release <target> --json` to inspect or materialize the human inbox,
    imported legacy revalidation, and approval-gated release lane.
17. For operator-facing runs, prefer
    `run-once <target> --progress-jsonl --operator-json --json` so phase truth
    is visible while stdout stays machine-readable.
18. Before enabling `run-once --allow-auto-commit`, inspect
    `auto-commit <target> --dry-run --json` and confirm the autonomy profile is
    editable.

## Handoff Boundary

The setup skill and CLI prepare the local control plane. Ongoing work is handed
to the generated control-plane prompt and workorder protocol. The agent should
not skip config validation, infer approvals from silence, or edit target source
files during bootstrap.
