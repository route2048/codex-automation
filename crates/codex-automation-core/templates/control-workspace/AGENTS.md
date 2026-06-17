# AGENTS.md

This directory is the human-facing codex-automation control workspace.

- Keep SQLite, logs, runner artifacts, and backups out of this directory.
- Treat the Codex App thread rooted here as the control plane for registered targets.
- Treat `control-plane-state.toml` as the active supervisor generation record.
- This control workspace can supervise multiple targets; do not rename it after a single target unless intentionally isolating that target.
- The control-plane thread must run from this directory's Git root, not from a parent workspace project.
- Setup threads should create this control-plane thread, create a fresh heartbeat automation for it using the status recommended by `codex-automation supervisor automations`, record both ids with `codex-automation supervisor install`, and then stop doing orchestration work themselves.
- Use `codex-automation target list --json` before adding targets.
- Customize orchestration in `workers/control-plane.toml`.
- Customize runnable workers under `workers/` and load them with `codex-automation worker add`.
- Do not load `workers/control-plane.toml` with `worker add`; it is the orchestration actor, not a runnable worker for target workorders.
- `workers/security-auditor.toml` is a default runnable worker for explicit `security_scan`, generated `threat_model`, `attack_path_analysis`, and `security_review` workorders. The generated `[security]` target policy builds security surfaces from scope metadata such as entrypoints, trust boundaries, sensitive data classes, and external side effects; heartbeat may create a read-only `threat_model` workorder when those surfaces are new or changed. Security-sensitive discovery findings may also become read-only `security_review` workorders before fix workorders are created. It may use Codex Security plugin skills when present; if they are unavailable, record baseline local review coverage. Keep detailed threat models and security reports under `reports/security/<target-id>/...` in this control workspace unless the target explicitly asks for sanitized repo-facing docs.
- Customize target-specific instructions, discovery parallelism, and integration policy under `targets/*.toml`.
- Customize read-only discovery boundaries and security surface hints under `targets/*.scopes.toml`; keep stable scope ids when you want the same subsystem to reuse the same Codex App worker thread.
- Read-only discovery and edit/fix workorders assigned a per-runner worktree can run in parallel within dispatch and worker-capacity limits; shared-worktree edit/deploy/push/publish/destructive work stays single-active.
- For default autonomous profiles, `integration_policy.auto_merge` is enabled for local checkpoint/rebase/fast-forward integration. Dirty canonical source changes are classified into local checkpoint commits; secret-like and oversized files stop for operator handling. High-risk path matches are local review/commit-separation signals when `can_edit_local_high_risk_paths=true`; they are not push, deploy, publish, or provider-state authority. Confirm recorded branch, checkpoint policy, required tests, high-risk path patterns, and push policy before broadening beyond local integration.
- Use `codex-automation heartbeat run <target-id> --json` for one bounded control-plane step; worker `result submit` closes runner state inline before later heartbeats evaluate target integration policy.
- Use `codex-automation supervisor status <target-id> --json` to confirm which control-plane thread and heartbeat automation are active.
- Use `codex-automation target status <target-id> --json` to inspect scope registry location and recorded scope states.
- Use `codex-automation target integrate <target-id> --dry-run --json` to preview the next local checkpoint/rebase/fast-forward integration step.
- Use `codex-automation prompt render <target-id> --workorder-id <id> --worker <worker-id> --json` to preview the merged prompt.
- Use `codex-automation result submit` to record worker results; it also closes the matching runner and reusable worker-thread session. Do not run `codex-automation runner refresh`; normal completion is inline and fallback ingestion is explicit.
- Worker execution belongs in Codex App worker threads launched from this control workspace project; workers open runner package `working_directory` paths under `worktrees/`, not the canonical target repo.
- After `heartbeat run`, inspect `handoff_queue.runners` first so an existing unstarted `handoff_ready` package is not hidden by newly dispatched packages. Read each runner package `command.json` before launch. Send only `command.handoff.launch_message`, not the contents of `prompt.md`. If `worker_thread_session.action` is `reuse_existing_thread`, send that launch message to `codex_app_thread.thread_id`; otherwise create a new worker thread with that launch message. Immediately run `codex-automation runner mark-started <target-id> <runner-id> --thread-id <worker-thread-id> --json`; if the worker already completed and the command returns `completed_from_result`, treat it as a successful late thread-id backfill. Launch every package that is safe for the current heartbeat: read-only packages and `command.worktree.mode = "per_runner"` packages may run in parallel up to dispatch and worker-capacity limits, while shared-worktree edit/deploy/push/publish/destructive packages remain single-active.
- Do not edit app-managed SQLite, logs, artifacts, runner state, or generated worktrees by hand.
