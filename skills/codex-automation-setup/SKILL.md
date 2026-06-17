---
name: codex-automation-setup
description: Install the codex-automation binary when needed and bootstrap or update codex-automation for a target repository, including clone or pull guidance, app database checks, thin Codex App workspace setup, target registration, result CLI guidance, and control-plane handoff.
metadata:
  short-description: Set up codex-automation for a repo
---

# codex-automation-setup

Use this skill when a user asks to install, update, bootstrap, or hand off a
repository to `codex-automation`.

## Workflow

1. Confirm the target repository path or Git URL from the user request. Local
   target paths must be Git checkouts with at least one commit before worker
   handoff can create the shared worktree.
2. Resolve the binary command. First run:
   `command -v codex-automation || true`.
   If the binary is missing, run this skill's installer:
   `python3 <this-skill>/scripts/install_binary.py --json`.
   Use the `binary` path from the installer JSON for the remaining commands, or
   export `CODEX_AUTOMATION_BIN=<binary>`. When testing an unpublished build,
   set `CODEX_AUTOMATION_BIN=<path-to-binary>` before running any command.
3. Confirm the resolved binary with:
   `codex-automation --version`.
   If the binary is not on `PATH`, use the absolute binary path returned by the
   installer. `codex-automation --help` is also acceptable when diagnosing an
   older release binary that does not support `--version`; record that as a
   release/source contract mismatch and continue with `doctor --json`.
4. Run setup checks sequentially, not in parallel:
   `codex-automation doctor --json`.
   `codex-automation db doctor --json`.
   `codex-automation paths --json`.
   `paths --json` reports OS app-state paths. Its `control_workspace` field is
   `null` unless `--workspace <control-workspace>` is provided; this is expected
   and does not mean setup failed.
5. Inspect existing targets:
   `codex-automation target list --json`.
   If the requested target is already registered, prefer the Update Flow below.
   If it is not registered, continue with New Setup.
   For new targets, read the setup output
   `target_registration.integration` and the generated
   `<control-workspace>/targets/<id>.toml` sections
   `[integration_policy]` and `[integration_discovery]`. Also inspect
   `<control-workspace>/targets/<id>.scopes.toml`; it is the editable
   discovery registry and its stable scope ids drive per-scope worker-thread
   reuse. Do not assume the canonical branch is `develop`; use the discovered
   current branch or remote default as a candidate. For default autonomous profiles, local
   checkpoint/rebase/fast-forward integration is enabled even when the target
   checkout starts dirty: canonical source changes are classified into local
   checkpoint commits first. Unknown files go to a miscellaneous checkpoint,
   high-risk local files are committed separately, and secret-like or oversized
   files stop for operator handling. Always confirm branch, checkpoint policy,
   required tests, high-risk path patterns, and push policy before broadening
   beyond local integration. Do not treat high-risk path pattern matches as a
   blanket local-edit ban when `[autonomy].can_edit_local_high_risk_paths=true`;
   stop for the user only when the work requires push, deploy, publish,
   provider-state mutation, destructive commands, dependency changes, secret
   handling, security-sensitive production behavior, or DB schema changes.
6. Choose a control workspace. Prefer one generic user-visible directory for all
   targets, normally `codex-automation-control` under the chosen parent
   directory. Do not include the target id in the control workspace name unless
   the user explicitly asks for an isolated single-target automation instance.
   If no workspace is specified and the user wants the CLI default, `init` uses
   `codex-automation-control` under the current directory.
   If that directory already exists and looks like a source repository, choose
   another empty/generated control workspace instead of writing into it.
   `workspace init` creates the control workspace as its own Git root so Codex
   App should not attach the control-plane thread to a parent workspace project.
7. Prefer a preview before writes when the workspace is implicit, already
   exists, or could collide with a source checkout:
   `codex-automation init <target-path-or-git-url> --workspace <control-workspace> --profile balanced --plan --json`.

## New Setup

1. For a one-command agent-first install, run:
   `codex-automation init <target-path-or-git-url> --workspace <control-workspace> --profile balanced --json`.
   Use `--profile observe`, `suggest`, `balanced`, or `active` only when the
   user or target policy calls for that autonomy preset. `release` is not a
   target profile; release work belongs to `release-manager` and
   `[release_policy]`.
   Add `--prompt-language en --final-response-language ja --result-summary-language ja`
   when the user wants compact English operational prompts but Japanese
   user-facing reports and result summaries. Adjust the language tags when the
   user asks for another output language.
2. Manual setup path:
   `codex-automation workspace init <control-workspace> --json`.
3. Register the target repo:
   `codex-automation target add <id> --repo <target> --workspace <control-workspace> --profile balanced --prompt-language en --final-response-language ja --result-summary-language ja --json`.
4. Load the default runnable worker definitions:
   `codex-automation worker add <id> --from-file <control-workspace>/workers/repo-maintainer.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/ops-analyst.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/release-manager.toml --json`.
   `codex-automation worker add <id> --from-file <control-workspace>/workers/security-auditor.toml --json`.
   The security auditor is available by default for explicit `security_scan`,
   `threat_model`, `attack_path_analysis`, or `security_review` workorders.
   The generated `[security]` target policy builds security surfaces from
   scope metadata such as entrypoints, trust boundaries, sensitive data
   classes, and external side effects. Heartbeat may auto-create a read-only
   `threat_model` workorder when those surfaces are new or changed, and may
   auto-escalate security-sensitive discovery findings to a read-only
   `security_review` before a fix workorder is created. It prefers Codex
   Security plugin skills when present and falls back to a baseline local
   review when they are unavailable. Detailed threat models and security
   reports belong under the control workspace `reports/security/<id>/...`, not
   in the target repository by default.
   Do not load `workers/deploy-manager.example.toml` unless the user explicitly
   asks to enable deployment, push, or publish workorders for this target.
5. Generate repository context:
   `codex-automation target pack <id> --json`.
6. Run the first heartbeat:
   `codex-automation heartbeat run <id> --json`.
   `init` also runs this first heartbeat. It may report `dry_run: false`, but
   setup must not launch Codex processes; the expected effect is a Codex App
   handoff package for a worker thread and a shared Git worktree under
   `<control-workspace>/worktrees/<id>/`. The worker should open the runner
   package `working_directory`, not the canonical target repository path.
   The setup output and runner package include the resolved `binary_path`; use
   that absolute path when `codex-automation` is not on `PATH`.
   Inspect `target_git.before`, `target_git.after`, and
   `target_git.unchanged` in the setup JSON before concluding setup touched the
   target repo. Dirty target state should be treated as pre-existing context
   when `unchanged: true`; uncommitted target changes are not copied into the
   shared worktree.
7. Inspect the registered target:
   `codex-automation target status <id> --json`.
   For the default `balanced` profile, local autonomous integration is expected:
   dirty canonical source changes are classified into local checkpoint commits,
   completed worker worktree edits are auto-committed, the assigned worktree is
   rebased onto the checkpoint, and the canonical branch is fast-forwarded.
   Secret-like paths and oversized files stop for operator handling instead of
   being checkpointed.
   High-risk path matches and generated security surfaces are review and
   commit-separation signals for local maintenance. They are not deployment
   authority and should not force `safe_fix_candidate` when
   `[autonomy].can_edit_local_high_risk_paths=true` and the worker can complete
   the fix inside its assigned working directory.
   Preview the effective policy with:
   `codex-automation target integrate <id> --dry-run --json`.
   Do not promise GitHub push, deploy, publish, destructive commands, provider
   mutation, dependency changes, security-sensitive production changes, or DB schema
   changes unless the target policy and approval gate explicitly allow them.
8. Record worker results with:
    `codex-automation result submit <id> --workorder-id <workorder> --status fixed --summary "..." --next-action no_action --json`.
9. Hand the generated runner package to Codex App. Inspect:
    `codex-automation runner list <id> --json`.
10. After `codex-automation heartbeat run <id> --json`, inspect
    `handoff_queue.runners` first. It lists existing unstarted `handoff_ready`
    packages even when the heartbeat also dispatches new packages.
11. Read the package `command.json` before launching it. Send only
    `command.handoff.launch_message`, not the contents of `prompt.md`. If
    `worker_thread_session.action` is `reuse_existing_thread`, send that launch
    message to `codex_app_thread.thread_id`; otherwise create a new Codex App
    worker thread with that launch message. After send/create succeeds, record
    the worker thread id before starting another package:
    `codex-automation runner mark-started <id> <runner-id> --thread-id <worker-thread-id> --json`.
    If the worker already submitted a result and this returns `completed_from_result`,
    treat it as a successful late thread-id backfill and do not relaunch the package.
12. `codex-automation result submit` closes the result, workorder, runner, and
    reusable worker-thread session inline. Use
    `codex-automation runner import-results <id> --json` only when a worker
    cannot run the CLI and a controller saved its final JSON object to package
    `result.json`. Do not run `codex-automation runner refresh`; normal
    completion is inline through `result submit`, and fallback ingestion is
    explicit through `runner import-results`.
12. Re-inspect paths after setup:
    `codex-automation paths --workspace <control-workspace> --json`.
13. Build the small control-plane handoff payload before creating any thread:
    `codex-automation supervisor handoff <target-id> --workspace <control-workspace> --json`.
    Prefer this payload over the full `init --json` output because it contains
    only the saved-project requirement, `create_thread` target, initial prompt,
    supervisor install payload, and matching automation scan.
14. Before creating the thread, read
    `control_plane_thread.saved_project` from the small handoff payload. Codex
    App `create_thread` requires the control workspace to already be a saved
    project. If the exact control workspace is not available as a saved project,
    stop and tell the user to add that exact path as a Codex App project.
    Include the path and `control_plane_thread.resume_command`, then wait for
    the user to say to continue. Do not create the thread in a parent workspace
    project.
15. Inspect matching automations before creating or updating heartbeats:
    `codex-automation supervisor automations --workspace <control-workspace> <target-id> --json`.
    If a matching existing heartbeat is `PAUSED`, keep the replacement heartbeat
    `PAUSED` unless the user explicitly asks to resume. If this is a fresh setup
    with no matching paused heartbeat, the default replacement status is
    `ACTIVE`.
16. Start the control plane by creating a new Codex App thread from the small
    handoff payload. Use `control_plane_thread.codex_app_target` as the
    `create_thread` target and `control_plane_thread.initial_prompt` as the
    prompt. Thread creation alone is not a completed supervisor install.
    After `create_thread` succeeds, read
    `control_plane_thread.supervisor_install`.
    Use the Codex App `automation_update` tool to delete or retire stale
    heartbeat automations for this target/control workspace, then create a fresh
    heartbeat automation targeting the newly created control-plane thread. Use
    `control_plane_thread.supervisor_install.heartbeat_automation` as the create
    payload, replacing `targetThreadId` with the created control-plane thread id
    and preserving its recommended `status`.
    Record the new thread id and heartbeat automation id with:
    `codex-automation supervisor install <target-id> --workspace <control-workspace> --thread-id <created-thread-id> --automation-id <created-automation-id> --status <heartbeat-status> --source setup --json`.
    Then run:
    `codex-automation supervisor status --workspace <control-workspace> <target-id> --json`.
    Treat the Codex App automation file status as the effective heartbeat
    status. If the user manually pauses or resumes the heartbeat, supervisor
    status may report `recorded_status_stale: true`; this is informational and
    does not block setup completion. Do not report setup complete if the
    recorded control-plane thread disagrees with the automation file target
    thread, or if the heartbeat automation file is missing.
    The setup thread must not keep doing orchestration work after this
    supervisor install is recorded.
17. Report the new control-plane thread id and heartbeat automation id to the
    user only after `supervisor install` succeeds. If the Codex App
    `create_thread` tool is unavailable, or if saved-project registration is
    missing, stop and report that setup reached `ready_for_handoff` but could not
    launch the control-plane thread; do not silently continue as the control
    plane inside the setup thread.
    If the created thread starts in a parent workspace project instead of the
    exact control workspace, treat that as setup failure and do not continue
    orchestration in the wrong project.
    If `automation_update` is unavailable, or if a fresh heartbeat cannot be
    created and recorded, report `pending_supervisor_install` instead of saying
    setup is complete. If the user requested a paused setup and the heartbeat is
    recorded but paused, report `supervisor_installed_heartbeat_paused` rather
    than implying it is running.
18. To reset a local setup, preview with:
    `codex-automation uninstall --workspace <control-workspace> --json`.
19. Remove generated state only with explicit flags:
    `codex-automation uninstall --remove-app-state --remove-skills --remove-control-workspace --workspace <control-workspace> --yes --json`.

## Boundaries

- Do not push, deploy, delete, or edit target source files during setup.
- Deploy, push, publish, production, destructive, delete, and migration
  workorders are approval-gated before runner dispatch.
- Keep setup writes inside the thin control workspace and OS app data.
- Do not write queue, worker registry, result state, or shared worktrees into
  the target repo during setup.
- Treat `codex-automation.toml`, `targets/<id>.toml`,
  `targets/<id>.scopes.toml`, and SQLite as the source of truth.
- Treat `targets/<id>.toml` `[discovery]` as the exploration scaling contract,
  and `targets/<id>.scopes.toml` as the editable subsystem map.
  `allow_parallel_read_only`, `max_parallel_workorders`, and
  `max_new_workorders_per_heartbeat` can broaden read-only discovery without
  broadening edit/deploy authority. Repeated heartbeats skip scopes that are
  already quiet at the current target HEAD unless
  `rescan_quiet_same_head = true`. `shards` is only a fallback when no scope
  registry is present.
- Treat `control-plane-state.toml` as the control workspace supervisor
  generation record. Stale control-plane threads or heartbeat automations must
  not be treated as active if this file points at a newer generation.
- Treat Codex App automation `status` as the effective paused/active state.
  `recorded_status_stale: true` means a user manually paused or resumed the
  heartbeat and is not a setup failure.
- Do not treat email, silence, or generated summaries as approvals.
- Do not enable auto-commit during setup. It is a post-bootstrap control-plane
  operation and must be represented as an explicit CLI policy.
- Do not start detached or headless Codex runners during setup. The supported
  path is Codex App handoff plus result ingestion.
- Do not edit Codex App automation TOML files by hand. Use the app
  `automation_update` tool, then record the resulting automation id with
  `codex-automation supervisor install`.
- Do not ask the user to install the binary manually when this skill can install
  a released binary itself.
- Do not ask the user to manually open the generated control workspace. This
  skill should create the control-plane thread through Codex App thread tools and
  hand orchestration to that thread.

When the user provides a Git URL instead of a local path, prefer:

```bash
codex-automation init <git-url> --workspace <control-workspace> --clone-dir <checkout-dir> --json
```

Include `--prompt-language`, `--final-response-language`, and
`--result-summary-language` when the user specified a language split.

The init command clones the target or fast-forwards an existing checkout, runs
doctor and database checks, initializes or reuses the control workspace,
registers the target, creates the initial workorder and Codex App handoff
package, and prints handoff details.

## Update Flow

For app updates, refresh this setup skill from the latest GitHub Release first:

```bash
curl -fsSL https://github.com/route2048/codex-automation/releases/latest/download/install-skill.sh | sh
```

Then run this skill's updater:

```bash
python3 <this-skill>/scripts/update.py --workspace <control-workspace> --target-id <id> --json
```

The updater downloads the latest release binary, runs `codex-automation update
--json`, applies database migrations, checks app paths, lists registered
targets, regenerates the target pack when `--target-id` is provided, and runs a
heartbeat dry-run. It must not start detached runners during update. When both
`--workspace` and `--target-id` are provided, use
`handoff.control_plane_thread` to create or restart the control-plane thread
after the update, or run
`codex-automation supervisor handoff <id> --workspace <control-workspace> --json`
to get the smaller current payload. Complete the supervisor install by creating
a fresh heartbeat automation for that new thread and recording it with
`supervisor install`. Use the handoff's recommended heartbeat status: fresh
setups are active, while matching existing paused heartbeats stay paused unless
the user explicitly asks to resume them. If the wrapper is not available,
`state_update.handoff` has the same handoff payload.
Binary download checksum verification is fail-closed by default. Use
`--allow-missing-checksum` only for trusted local testing.

When testing an unpublished build, set `CODEX_AUTOMATION_BIN=<path-to-binary>`;
the updater then skips binary replacement and validates state with that binary.

Use this flow when `target list --json` shows the target is already registered.
For read-only validation without replacing the binary, pass `--check`.

## Uninstall Flow

`codex-automation uninstall` removes only codex-automation-owned local state.
It can remove app-state, the generated setup skill, and a generated control
workspace when explicitly requested with `--yes`. It must never delete target
repositories. The installed binary is owned by the installer or package manager
and is not removed by this command.

## Reporting

Do not write a target-repository handoff report solely for setup, even when the
target repository's `AGENTS.md` requires reports for source edits. Setup does
not edit target source files. If the user asks for a setup audit trail, write it
under the thin control workspace `reports/` directory.
