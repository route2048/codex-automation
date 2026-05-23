# Codex Automation

This directory is the local automation project for Codex-driven maintenance.

## Active Surface

- `apps/route2048/`: route2048 automation control-plane contract and small state files.
- `.worktrees/route2048/`: hidden git worktree used by automation workers for product edits.
- `.archive/`: hidden reset archive for old queues, workorders, reports, and generated files.

## Current State

- Heartbeat: `route2048-control-plane-heartbeat`
- Heartbeat status: active
- Runtime thread: `route2048 / control-plane` (`019e53e5-688b-7003-8da3-5eee69a056bc`)
- Product worktree branch: `codex/automation-route2048`
- Canonical product checkout: `apps/route2048`

Do not edit `apps/route2048` from automation workers unless a workorder explicitly says the task is a human-approved promotion or merge.

Manual control-plane smoke:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --json
```

This runs one heartbeat-equivalent step without starting the scheduled heartbeat.
It syncs one waiting worker result, requests a missing result from an already
dispatched worker, or dispatches new safe work. Add `--send-gmail` when the run
should deliver the phone-friendly notification.
Worker threads use `display_name` values such as
`route2048 / worker: client / Tauri generated project files are...` as their
first prompt line and registry label.

Worker result sync:

```bash
python3 apps/route2048/control_plane.py worker-sync --json
```

Workers keep product investigation read-only unless explicitly approved, but
they may write the single result JSON path named in their workorder. The control
plane syncs those result files back into `queue.jsonl` and the matching
workorder.
