# route2048 Automation Control Plane

This directory is the local control plane for route2048 Codex automations.
It is intentionally outside `workspace/apps/route2048` so automation state,
worker routing, and run logs do not pollute the product checkout.

This control plane was soft-reset on `2026-05-22T18:04:32+09:00`. Previous
queue, workorder, report, and bytecode files were moved under
`codex-automation/.archive/20260522-180432/`.

## Roots

- Control root: `codex-automation/apps/route2048`
- Product worktree root: `codex-automation/.worktrees/route2048`
- Canonical product checkout / merge target: `apps/route2048`
- Legacy audit root: `codex-automation/.worktrees/route2048/reports/autonomous-audit`

Automation workers must edit the product worktree, not the canonical product
checkout. The canonical checkout is for human/manual work and explicit
promotion or merge tasks only.

## Operating Model

One central heartbeat owns scheduling, triage, worker routing, and notification.
Worker sessions do focused investigation or implementation in Codex CLI
sessions. The relationship between owner areas and worker sessions is tracked
in `workers/registry.json`.

Thread roles:

- Automation development thread: `019e49f1-d13d-72e0-93f7-2eda2e345376`
- Scheduled runtime thread: `019e53e5-688b-7003-8da3-5eee69a056bc`
- Scheduled runtime display name: `route2048 / control-plane`

Gmail is notification-only. Do not treat Gmail replies as approval or
instructions. Human decisions, questions, and approvals must happen in the
Codex or ChatGPT automation runtime thread.

Control-plane notifications use `notification_state.json` for dedupe. The
transport reuses the route2048 deploy/ops Gmail OAuth token and recipient
configuration. If the automation worktree does not contain ignored Gmail
runtime files, the control plane may read the operator-local Gmail config from
the canonical `apps/route2048/deploy/ops/.runtime/gmail/` directory. Notification
bodies must stay short enough to read from a phone and must point the user back
to Codex App for decisions.

## Central Heartbeat Duties

1. Read this file, `state.json`, `queue.jsonl`, and `workers/registry.json`.
2. Inspect legacy findings and reports only as input data.
3. Sync at most one unsynced worker result.
4. If a dispatched worker has not written its result JSON, resume that worker and request the missing result.
5. Before selecting new work, sync `codex-automation/.worktrees/route2048` to clean canonical `apps/route2048` `develop`.
6. If product worktree sync is blocked by dirty files, branch drift, or worktree-local commits, stop that run with a report instead of reading stale findings.
7. If no product sync action is pending, evaluate the staging release lane.
8. If a committed `develop` change is ready, dispatch at most one staging release worker.
9. If no release action is pending, choose at most one investigation or maintenance action.
10. Reuse an existing worker session when the owner area matches.
11. Create a new worker session only when there is no matching active worker.
12. Record every worker dispatch in `workorders/` and update `workers/registry.json`.
13. Send Gmail only as a concise status notification when there is something useful for the user.

Manual heartbeat-equivalent run:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --json
```

`run-once` first syncs at most one unsynced worker result. If no result file is
waiting but a dispatched worker has not written its result, it resumes that
worker and asks for the missing result JSON. If no worker result is pending, it
checks whether the automation product worktree is behind canonical clean
`develop`. A syncable worktree is fast-forwarded and the run stops there so the
next heartbeat evaluates current source. A blocked sync writes a report and
does not continue into stale findings. If the product worktree is current, the
control plane checks the release lane before new investigation work. A staging
release worker is created only when `apps/route2048` is on clean `develop`,
`develop` is ahead of `staging`, and `staging` is not ahead of `develop`. The
release worker fast-forwards the `staging` ref from `develop`, deploys `--ref
staging`, runs smoke checks, and writes a structured result JSON under
`codex-automation/apps/route2048/workorders/`. If no release is pending, the
control plane picks at most one safe legacy finding candidate, writes one
workorder, dispatches one product-read-only worker turn, updates `queue.jsonl`,
and writes a dated control-plane report. It does not start or modify the
scheduled heartbeat.

Manual product worktree sync/status run:

```bash
python3 apps/route2048/control_plane.py product-sync --dry-run --json
python3 apps/route2048/control_plane.py product-sync --json
```

`product-sync` only fast-forwards `codex-automation/.worktrees/route2048` when
the canonical checkout is clean `develop`, the automation worktree is clean on
`codex/automation-route2048`, and the automation branch has no commits ahead of
`develop`. It does not auto-commit canonical dirty files.

Approval-needed findings are item-level blocks, not a global stop condition.
They remain untouched while other safe result collection, investigation, and
fix candidates continue.

## Release Lane

The release lane is separate from audit/fix workers. Product workers do not
deploy. They produce committed changes on `develop`; the control plane decides
whether those commits are deploy candidates.

Staging can be automated when all gates pass:

- canonical checkout `apps/route2048` is on `develop`;
- canonical checkout has no uncommitted files;
- `develop` is ahead of `staging`;
- `staging` is not ahead of `develop`;
- the release target is `staging`, never `prod`.

The staging release worker may update the `staging` branch ref from `develop`
without switching the editor checkout away from `develop`. It then runs the
route2048 deploy contract through the workspace-deploy runner. The worker
thread belongs to the Codex App `codex-automation` project, but every deploy
command must explicitly target `/Users/takatoshi/workspace`.

```bash
git -C /Users/takatoshi/workspace/apps/route2048 branch -f staging develop
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging validate
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging state doctor
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release plan --ref staging
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release apply --ref staging --isolated --yes
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging test smoke --base-url https://staging.20020911.com
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging test live-smoke --base-url https://staging.20020911.com --api-url https://api.staging.20020911.com --payments-api-url https://api.payments.staging.20020911.com --orchestrator-url https://orchestrator.staging.20020911.com
```

Production release automation is approval-only. The control plane may report a
prod release candidate, but it must not fast-forward `master` or run prod
`release apply` without explicit human approval in this thread.

Gmail notification preview is included in the `run-once` JSON output. To send a
real notification, pass `--send-gmail`; use `--force-notify` only when a
deduped notification must be resent.

## Worker Dispatch

Workers are launched through the interactive Codex CLI, not `codex exec`.
This keeps worker transcripts as `source:"cli"` sessions so they can be resumed
like hand-started CLI conversations.

```bash
python3 apps/route2048/control_plane.py worker-dispatch --owner-area <area> --prompt <prompt>
python3 apps/route2048/control_plane.py worker-dispatch --owner-area <area> --prompt <prompt>
```

The second dispatch reuses an active worker when the owner area matches. The
control-plane helper wraps the worker prompt with safety boundaries and a
completion sentinel, starts `codex -C codex-automation ...` in a PTY with no
prompt argument, pastes the wrapped prompt into the TUI input like a manual
operator, waits for the sentinel, exits the TUI cleanly, and records the
resulting `codex resume <session_id>` in `workers/registry.json`.

After every successful dispatch, the helper also registers the worker's
`display_name` in Codex local thread metadata (`state_5.sqlite` and
`session_index.jsonl`) so Codex App can show a readable worker thread title
instead of the full first prompt body.

Worker prompts start with a human-readable title line such as:

```text
Thread title: route2048 / worker: client / Tauri generated project files are...
```

Codex CLI does not currently expose a direct `--name` option for new interactive
sessions. The title line gives the model context, while the post-dispatch local
metadata update gives Codex App the readable title. The same value is stored as
`display_name` in queue items, workorders, worker registry entries, run reports,
and Gmail notifications.

Worker dispatch history stores the prompt digest and redacted command only; the
full worker instruction lives in the Codex session transcript and the workorder.

## Worker Results

Workorders include a deterministic result path:

```text
codex-automation/apps/route2048/workorders/<workorder-id>.result.json
```

Workers must write exactly one JSON object there. The required fields are:

- `workorder_id`
- `session_id` if known; an empty string is allowed
- `status`: `still_valid`, `stale_or_invalid`, `safe_fix_candidate`, `approval_required`, `needs_more_investigation`, or `failed`
- `recommendation`: `fix_with_worker`, `safe_fix_candidate`, `ask_user`, `close_candidate`, `more_investigation`, `approval_required`, or `no_action`
- `summary`
- `changed_files`
- `verification.already_run`: strings or compact JSON evidence objects
- `verification.suggested_commands`: strings or compact JSON command objects
- `needs_user`
- `risk`: `low`, `medium`, `high`, or `unknown`
- `next_action`: `fix_with_worker`, `ask_user`, `close_candidate`, `requeue_investigation`, or `no_action`

The control plane ingests result files with:

```bash
python3 apps/route2048/control_plane.py worker-sync --json
python3 apps/route2048/control_plane.py worker-sync --workorder-id <workorder-id> --json
```

`worker-sync` validates the schema, attaches result metadata to the workorder,
and moves the matching queue item into `reviewed`, `close_candidate`,
`needs_user`, `needs_more_investigation`, or `failed`. It does not move legacy
finding files to done, accepted, or rejected; lifecycle closure remains
human-approved. Non-dry-run syncs only accept the deterministic result path for
the workorder; ad hoc `--result-file` paths are for dry-run validation.

Use the automation root as the Codex CLI working directory for worker sessions.
The worker prompt must keep all control-plane state and reports under
`codex-automation/apps/route2048`, and must keep product edits inside
`codex-automation/.worktrees/route2048` and within the workorder owner-area
boundary. Workers must not edit `apps/route2048` directly unless the workorder
is explicitly a promotion or merge task.

Always keep the Codex CLI `-C` target at `codex-automation` when resuming
workers. A smoke test on `2026-05-22` showed that resuming without an explicit
automation cwd can run commands from the caller cwd, which can point back at the
workspace root.

Historical worker-session observations:

- New session id: `019e4c6b-a2ab-7d51-906b-012a3a22b0c1`
- New-session result: `CODEX_WORKER_SMOKE_OK`
- Resume result: `CODEX_WORKER_RESUME_OK`
- Product-write worker root issue found on `2026-05-22`: sessions created with
  `-C codex-automation --add-dir apps/route2048` could read product files but
  product patches were rejected as outside the writable project.
- Product-write fix on `2026-05-22`: route2048 now has a git worktree at
  `codex-automation/.worktrees/route2048` on branch
  `codex/automation-route2048`, so workers launched from `codex-automation`
  can patch product files while staying in the Codex App automation project.
- Interactive CLI smoke on `2026-05-22`: `codex -C codex-automation ... <prompt>`
  created session `019e4f78-e91a-7200-8731-7b57b71d5219` with `source:"cli"`.

## Safety Boundaries

Workers must stop and report back to the control plane before touching:

- auth, security, payments, billing, deploy, provider state, DB schema, migrations, secrets, dependency updates;
- destructive cleanup;
- broad refactors;
- cross-service behavior;
- ambiguous product or UX specifications.

Workers must not deploy, run Docker, run migrations, destroy resources, change Auth0, change secrets, mutate provider state, stage, commit, or push.

Release workers are the only exception for staging deploys. They may run the
staging release procedure above after all release gates pass, and only via
`deployctl_runner.py --workspace /Users/takatoshi/workspace`. They still must
not run production release apply, migrations, Docker service startup, destroy,
Auth0 changes, secret changes, WAF blocking, provider destructive actions,
manual git stage, or push.

## Legacy Policy

The old autonomous-audit heartbeat and finding-fix heartbeat are retired. Their
reports and findings remain historical input until the control plane imports or
supersedes them. Gmail approval polling is retired.

Older queue entries may still point at `apps/route2048/...` source paths from
before the worktree migration. Treat those as historical evidence paths; resolve
new product investigation and edits against `codex-automation/.worktrees/route2048`.
