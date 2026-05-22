# Codex Automation

This directory is the local automation project for Codex-driven maintenance.

## Active Surface

- `apps/route2048/`: route2048 automation control-plane contract and small state files.
- `.worktrees/route2048/`: hidden git worktree used by automation workers for product edits.
- `.archive/`: hidden reset archive for old queues, workorders, reports, and generated files.

## Current State

- Heartbeat: `route2048-automation-control-plane-heartbeat`
- Heartbeat status: paused
- Runtime thread: `019e4eff-0c96-7380-b5d0-ce1cbac9d74a`
- Product worktree branch: `codex/automation-route2048`
- Canonical product checkout: `/Users/takatoshi/workspace/apps/route2048`

Do not edit `/Users/takatoshi/workspace/apps/route2048` from automation workers unless a workorder explicitly says the task is a human-approved promotion or merge.
