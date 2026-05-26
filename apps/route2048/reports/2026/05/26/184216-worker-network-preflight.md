# Worker Network Preflight

## Goal

Make route2048 control-plane workers safer to reuse after enabling `workspace-write` network access. The control plane should detect missing worker network readiness before dispatching deploy/release/provider-network tasks, and worker prompts should make in-worker network failures explicit.

## Implementation Details

- Added a host-side worker network preflight in `apps/route2048/control_plane.py`.
- The preflight verifies `sandbox_workspace_write.network_access = true` for `workspace-write` workers.
- The preflight resolves the route2048 AWS endpoints and, for deploy/release lanes, runs read-only AWS STS/S3 checks.
- Worker dispatch records the preflight evidence in the dispatch metadata.
- If a required network preflight fails, the worker is not started or reused; queue dispatch callers leave the item in `needs_user` with evidence instead of pretending a worker started.
- Worker prompts now include a startup network-preflight instruction and ask network-dependent result JSON files to include a compact `network_preflight` object.
- Updated `CONTROL_PLANE.md` to document the dispatch gate and worker prompt contract.

## Changed Files To Commit

- `apps/route2048/control_plane.py`
- `apps/route2048/CONTROL_PLANE.md`
- `apps/route2048/reports/2026/05/26/184216-worker-network-preflight.md`

## Local And Operational State

- `apps/route2048/workers/registry.json` was touched by verification side effects: two retired manual network-preflight workers. It is operational state and is intentionally left out of this commit.
- `~/.codex/config.toml` was updated locally with `sandbox_workspace_write.network_access = true`. It is machine-local Codex configuration and is intentionally not committed.

## Impact

New and resumed workers can still run with `workspace-write`, but deploy/release/provider-network tasks now fail fast before spending a worker turn when Codex worker networking is not configured or provider endpoints are unreachable. Existing idle worker threads do not need to be recreated; their next resume turn uses the current Codex config.

## Test Results

Passed:

- `python3 -m py_compile apps/route2048/control_plane.py`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area deploy --worker-lane deploy-release-contract --workorder-id manual-network-preflight-dry-run --display-name "route2048 / worker: deploy-release-contract / network preflight dry-run" --prompt "noop" --dry-run --json`
- `python3 apps/route2048/control_plane.py worker-dispatch --owner-area deploy --worker-lane deploy-release-contract --workorder-id manual-worker-network-preflight-after-code --display-name "route2048 / worker: deploy-release-contract / network preflight after code" --sandbox workspace-write --approval-policy never --no-reuse --wait-workers --timeout-seconds 900 --prompt "...network preflight..." --json`
- `python3 apps/route2048/control_plane.py worker-retire --session-id 019e63ad-f3f3-7622-a944-f8cdda120909 --json`
- `git diff --check -- apps/route2048/control_plane.py apps/route2048/CONTROL_PLANE.md apps/route2048/reports/2026/05/26/184216-worker-network-preflight.md`

The live worker session `019e63ad-f3f3-7622-a944-f8cdda120909` confirmed DNS, AWS STS, the staging deploy-state S3 bucket, and the staging deploy-state S3 object were all reachable from inside a `workspace-write` worker. The test worker wrote `/tmp/route2048-worker-network-preflight-after-code.json` with all checks true and was retired after verification.

## Open Issues

- The preflight currently uses route2048 staging AWS endpoints as the provider-network sentinel. If future workers need non-AWS provider checks as first-class gates, add lane-specific probes instead of broadening every worker.
- The final staging deploy execution lane is still separate work; this change only hardens worker networking.

## Resume Instructions

It is safe to re-run the route2048 control-plane heartbeat. If the dispatch gate fails, inspect the `network_preflight` object in the dispatch payload before changing worker or deploy logic.
