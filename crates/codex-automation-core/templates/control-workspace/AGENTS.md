# AGENTS.md

This directory is the human-facing codex-automation control workspace.

- Keep SQLite, logs, runner artifacts, and backups out of this directory.
- Treat the Codex App thread rooted here as the control plane for registered targets.
- Treat `control-plane-state.toml` as the active supervisor generation record.
- This control workspace can supervise multiple targets; do not rename it after a single target unless intentionally isolating that target.
- The control-plane thread must run from this directory's Git root, not from a parent workspace project.
- Setup threads should create this control-plane thread, create a fresh heartbeat automation for it, keep that heartbeat paused unless the user explicitly asks to start it, record both ids with `codex-automation supervisor install`, and then stop doing orchestration work themselves.
- Use `codex-automation target list --json` before adding targets.
- Customize orchestration in `workers/control-plane.toml`.
- Customize runnable workers under `workers/` and load them with `codex-automation worker add`.
- Customize target-specific instructions and integration policy under `targets/*.toml`.
- Before enabling `integration_policy.auto_merge`, confirm the recorded branch, dirty-state policy, required tests, high-risk path patterns, and push policy with the user.
- Use `codex-automation heartbeat run <target-id> --json` for one bounded control-plane step; heartbeat refreshes runner results and evaluates the target integration policy.
- Use `codex-automation supervisor status <target-id> --json` to confirm which control-plane thread and heartbeat automation are active.
- Use `codex-automation target integrate <target-id> --dry-run --json` to preview source-repo integration before allowing automatic merge behavior.
- Use `codex-automation prompt render <target-id> --workorder-id <id> --worker <worker-id> --json` to preview the merged prompt.
- Use `codex-automation result submit` to record worker results.
- Worker execution belongs in Codex App worker threads created from this control workspace project; workers open runner package `working_directory` paths under `worktrees/<target-id>/`, not the canonical target repo.
- Do not edit app-managed SQLite, logs, artifacts, runner state, or generated worktrees by hand.
