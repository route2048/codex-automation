# Agent Bootstrap

This document is for an AI agent that has pulled `codex-automation` and needs
to bring a target repository under automation.

## Required Order

1. If working from a source checkout, inspect this repository with
   `git status --short` and verify the Rust CLI with `cargo test --workspace`.
2. If installing as an end user, install the setup skill:
   `curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh`.
3. If developing from source, install or expose the binary:
   `cargo install --path crates/codex-automation-cli --locked`.
4. If the binary is not available, let the setup skill install it:
   `python3 <codex-automation-setup>/scripts/install_binary.py --json`.
   Use the `binary` path from the installer JSON when the install directory is
   not on `PATH`, or export `CODEX_AUTOMATION_BIN=<binary>`.
5. Confirm the binary:
   `codex-automation --version`.
   If an older release binary rejects `--version`, run `codex-automation
   --help` and continue with `doctor --json`; record the release/source
   contract mismatch.
6. Run these checks sequentially:
   `codex-automation doctor --json`.
   `codex-automation db doctor --json`.
   `codex-automation paths --json`.
   `paths --json` shows `control_workspace: null` until a workspace is supplied
   with `--workspace`; that is expected.
7. Inspect existing state:
   `codex-automation target list --json`.
   If the target is already registered, use the setup skill updater instead of
   running a fresh init.
8. Prefer the one-command bootstrap:
   `codex-automation init <target-path-or-git-url> --workspace <control-workspace> --profile balanced --json`.
   Add `--prompt-language en --final-response-language ja --result-summary-language ja`
   when operational prompts should stay compact in English while user-facing
   reports and result summaries use Japanese.
9. Preview before writing when needed:
   `codex-automation init <target-path-or-git-url> --workspace <control-workspace> --profile balanced --plan --json`.
   Use this before writing into a workspace path that already exists or may be a
   source checkout. The plan reports workspace collision status and target Git
   baseline.
10. If manual setup is required, pick or create a thin control workspace for Codex App:
   `codex-automation workspace init <control-workspace> --json`.
   Use a generic multi-target name such as `codex-automation-control`; do not
   include the initial target id in the workspace name unless the user explicitly
   wants a separate isolated automation instance. The workspace is initialized as
   its own Git root so Codex App should not attach control-plane threads to a
   parent workspace project.
11. Register the target repo without writing runtime state into it:
   `codex-automation target add <id> --repo <target-repo> --workspace <control-workspace> --json`.
12. Load the default runnable worker definitions:
   `codex-automation worker add <id> --from-file <control-workspace>/workers/repo-maintainer.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/ops-analyst.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/release-manager.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/security-auditor.toml --json`.
   Use the security auditor for explicit `security_scan`, `threat_model`,
   `attack_path_analysis`, or `security_review` workorders. The generated
   `[security]` policy builds security surfaces from scope metadata such as
   entrypoints, trust boundaries, sensitive data classes, and external side
   effects. Heartbeat may auto-create a read-only `threat_model` workorder when
   those surfaces are new or changed, and may auto-escalate security-sensitive
   discovery findings to a read-only `security_review` before a fix workorder
   is created. Prefer Codex Security plugin skills when available; otherwise
   record baseline local review coverage and store detailed reports under
   `<control-workspace>/reports/security/<id>/...`.
   Do not load `workers/deploy-manager.example.toml` unless the user explicitly
   wants deployment, push, or publish workorders for this target.
   This does not prohibit focused local edits under high-risk labels or
   generated security surfaces when the generated target autonomy allows
   `can_edit_local_high_risk_paths`; those labels are review context, not
   external side-effect authority.
13. Generate repository context with:
    `codex-automation target pack <id> --json`.
    Target packs include Git branch/head/dirty counts when available.
14. Start the first bounded control-plane heartbeat with:
    `codex-automation heartbeat run <id> --json`.
    `init` also runs this first heartbeat. It creates a Codex App handoff
    package and a shared Git worktree under OS app data; it must not launch
    detached or headless Codex processes.
    Check `target_git.before`, `target_git.after`, and `target_git.unchanged`
    in setup output before claiming whether setup changed the target checkout.
15. Build the small handoff payload:
    `codex-automation supervisor handoff <id> --workspace <control-workspace> --json`.
    Use this payload instead of searching through the full `init --json` output.
    Before creating a Codex App thread, inspect
    `control_plane_thread.saved_project` and `automations`. If the exact control
    workspace path is not available as a Codex App saved project, stop, ask the
    user to add that path as a project, and resume with
    `control_plane_thread.resume_command`. Never create the control-plane thread
    in a parent workspace project.
16. Start the control plane by creating a Codex App thread from the small
    handoff payload: use `control_plane_thread.codex_app_target` as the
    `create_thread` target and `control_plane_thread.initial_prompt` as the
    prompt. Then create or update the heartbeat from
    `control_plane_thread.supervisor_install.heartbeat_automation`, preserving
    the recommended `status`, and record it with `supervisor install`.
17. Inspect target registration:
   `codex-automation target status <id> --json`.
18. Inspect runner packages with:
    `codex-automation runner list <id> --json`.
19. After `codex-automation heartbeat run <id> --json`, inspect
    `handoff_queue.runners` first. It lists existing unstarted
    `handoff_ready` packages even when the heartbeat also dispatches new
    packages.
20. From the control-plane thread, launch every worker package that is safe for
    the heartbeat in the control workspace project. Read each package
    `command.json`. Read-only packages and packages with
    `command.worktree.mode = "per_runner"` may run in parallel up to the
    heartbeat dispatch limit and worker capacity; packages that edit a shared
    target worktree stay single-active. Send only
    `command.handoff.launch_message`, not the contents of `prompt.md`. If
    `worker_thread_session.action` is `reuse_existing_thread`, send that launch
    message to `codex_app_thread.thread_id`; otherwise create a new worker
    thread with that launch message. The worker opens the package
    `working_directory` and reads `prompt.md` itself.
    Immediately after send/create succeeds, record it with:
    `codex-automation runner mark-started <id> <runner-id> --thread-id <worker-thread-id> --json`.
    If the worker already submitted a result and this returns
    `completed_from_result`, treat it as a successful late thread-id backfill.
21. Record worker results through:
   `codex-automation result submit <id> ... --json`.
   If the command is not on `PATH`, use the `binary_path` printed by `init` or
   the absolute command recorded in runner `handoff.md`.
22. Create a Codex App handoff package:
    `codex-automation heartbeat run <id> --json`.
23. `codex-automation result submit` closes the result, workorder, runner, and
    reusable worker-thread session inline. Use
    `codex-automation runner import-results <id> --json` only when a worker
    could not run the CLI and a controller saved the final JSON to package
    `result.json`. Do not run `codex-automation runner refresh`; it is not part
    of the completion contract.
23. Use `result submit --from-file result.json` only when a worker has already
    produced a result artifact.
24. Use `codex-automation prompt render <id> --workorder-id <workorder> --worker <worker-id> --json`
    to verify custom instructions before execution.
25. To reset an installation, dry-run first:
    `codex-automation uninstall --workspace <control-workspace> --json`.
26. Remove generated runtime state only with explicit flags:
    `codex-automation uninstall --remove-app-state --remove-skills --remove-control-workspace --workspace <control-workspace> --yes --json`.
27. To update an existing install, refresh the setup skill and run the updater:
    `curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh`.
    `python3 ~/.codex/skills/codex-automation-setup/scripts/update.py --workspace <control-workspace> --target-id <id> --json`.

For a one-command bootstrap from a local path or Git URL:

```bash
codex-automation init <target-path-or-git-url> --workspace <control-workspace> --profile balanced --json
```

Use `--prompt-language`, `--final-response-language`, and
`--result-summary-language` to customize the split between compact operational
prompts and user-facing output.

## Handoff Boundary

The setup skill and CLI prepare a thin local control workspace plus app-managed
SQLite state, then the setup skill creates a dedicated Codex App control-plane
thread rooted at that workspace. Worker worktrees live under
`<control-workspace>/worktrees/`: read-only packages use
`<target-id>/`, and focused edit packages use
`<target-id>-runners/<runner-id>/`. Codex App worker threads can be created
from the control workspace project. SQLite state, logs, runner data, artifacts,
and backups belong in the OS app data directory, not in the target repository.

Do not write target-repository reports during setup unless target source files
were edited. Setup audit notes belong under the control workspace `reports/`
directory when the user asks for them.
