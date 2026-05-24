# Autonomous Fix Parallelism

## Goal

Make safe autonomous fixes progress at the same pace as exploration. The prior default allowed only one fix worker per heartbeat, so safe reviewed fixes could lag behind discovery and revalidation.

## Implementation

- Changed the default autonomous fix cap to use every available worker dispatch slot. `--max-fix-dispatches` is now optional and only reduces the fix lane when explicitly set.
- Changed worker batch selection so pending fix work and reviewed safe fix candidates are selected before pending read-only investigation, legacy revalidation, and discovery.
- Added conservative fix batching: multiple reviewed findings can be placed in one fix workorder when they share the same lane conflict key, risk, effort, and focused verification fingerprint.
- Added source-id tracking for batched fix workorders via `source_queue_ids`, `source_paths`, and `findings`.
- Updated fix worker prompts so a worker can handle a safe same-lane batch, but must fix only the safe subset and report the rest as blocked if the findings do not truly share a root cause.
- Strengthened lane path scoring so specific sub-lanes such as `main-quota-usage` beat broad fallback lanes such as `main-api-contracts`.
- Updated `CONTROL_PLANE.md` to describe the new fix-first, lane-aware parallelism behavior.

## Changed Files

- `codex-automation/apps/route2048/control_plane.py`
- `codex-automation/apps/route2048/CONTROL_PLANE.md`
- `codex-automation/apps/route2048/reports/2026/05/24/202351-autonomous-fix-parallelism.md`

## Verification

- `python3 -m py_compile /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py`
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py validate --json`
- Synthetic selector probe confirmed:
  - default effective fix cap follows `max_worker_dispatches`;
  - reviewed safe fixes are selected before a pending discovery item;
  - two same-lane, same-verification fixes are batched into one `legacy_finding_fix` workorder;
  - the specific `main-quota-usage` lane wins over broad `main-api-contracts`.
- `python3 /Users/takatoshi/workspace/codex-automation/apps/route2048/control_plane.py run-once --dry-run --sandbox workspace-write --allow-staging-deploy --max-worker-dispatches 4 --json`

## Results

The dry-run `run-once` is currently still at the worker-result sync stage because an existing discovery result is waiting to be ingested. That is expected and did not mutate state. The direct selector probe verified the new fix scheduling behavior independently of the current live queue backlog.

## Open Issues

- Existing runtime queue and worker registry files still contain live state from prior heartbeats and were not rewritten in bulk.
- The new batching is intentionally conservative. It only groups same-lane findings with matching verification fingerprints, so unrelated fixes will still be separate workers.

## Resume Instructions

Let the next heartbeat ingest pending worker results first. Once reviewed safe fix candidates are present, `run-once` will fill available worker slots with fix work before moving on to read-only revalidation or discovery. Use `--max-fix-dispatches <n>` only when intentionally throttling product-editing fixes.
