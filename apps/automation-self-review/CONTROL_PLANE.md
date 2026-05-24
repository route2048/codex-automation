# codex-automation Self Review

This directory owns the approval-gated self-review loop for
`codex-automation` itself. It watches automation health, recurring blocker
patterns, state-file growth, stale worker/session records, and heartbeat
configuration drift.

## Roots

- Self-review root: `codex-automation/apps/automation-self-review`
- Automation root under review: `codex-automation`
- Route2048 control-plane root: `codex-automation/apps/route2048`
- Canonical route2048 checkout: `apps/route2048`

## Operating Model

This heartbeat is read-only against product and automation behavior by default.
It may write only its own state, reports, notification dedupe file, and proposal
files under this directory.

Allowed without human approval:

- Read git status, automation TOMLs, queue/workorder/worker state, reports, and
  route2048 control-plane status.
- Run route2048 control-plane `status`, `validate`, and `run-once --dry-run`.
- Write self-review reports under `reports/`.
- Write approval-gated proposals under `proposals/open/`.
- Send concise Gmail notifications.

Not allowed without explicit approval in the Codex/ChatGPT self-review thread:

- Edit `codex-automation/apps/route2048/control_plane.py`.
- Edit route2048 product source.
- Edit `~/.codex/automations`.
- Delete, archive, or rewrite queue, worker registry, workorder, notification,
  report, or state files outside this self-review directory.
- Stage, commit, push, deploy, run Docker, run migrations, change secrets,
  mutate provider state, or change Auth0.

## Heartbeat Duties

Each heartbeat should run:

```bash
python3 apps/automation-self-review/self_review.py run-once --send-gmail --json
```

The run should:

1. Inspect codex-automation git status.
2. Inspect active automation TOML files under `~/.codex/automations`.
3. Run `python3 apps/route2048/control_plane.py status --json`.
4. Run `python3 apps/route2048/control_plane.py run-once --dry-run --allow-staging-deploy --json`.
5. Check route2048 queue, workorders, worker registry, and notification-state
   size.
6. Create or refresh at most a small set of proposal files for real issues.
7. Write one self-review report.
8. Send Gmail only when there are open/new proposals, warnings, or changed
   status worth reading.

Human approval is natural-language approval in the Codex/ChatGPT self-review
thread. Gmail replies are notification-only and must not be treated as approval.
