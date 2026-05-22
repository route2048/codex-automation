# Codex Automation

This directory is the local automation project for Codex-driven maintenance.

## Active Surface

- `apps/route2048/`: route2048 automation control-plane contract and small state files.
- `.worktrees/route2048/`: hidden git worktree used by automation workers for product edits.
- `.archive/`: hidden reset archive for old queues, workorders, reports, and generated files.

## Current State

- Heartbeat: `route2048-automation-control-plane-heartbeat`
- Heartbeat status: paused
- Runtime thread: paused; recreate/attach after the interactive CLI worker mode is accepted
- Product worktree branch: `codex/automation-route2048`
- Canonical product checkout: `apps/route2048`

Do not edit `apps/route2048` from automation workers unless a workorder explicitly says the task is a human-approved promotion or merge.
