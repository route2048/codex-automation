# route2048 Automation Control Plane

This directory is the local control plane for route2048 Codex automations.
It is intentionally outside `workspace/apps/route2048` so automation state,
worker routing, and runtime state do not pollute the product checkout.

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
sessions. The relationship between owner areas, worker lanes, conflict keys,
and worker sessions is tracked in `workers/registry.json`.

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
to Codex App for decisions. Notification JSON must expose explicit delivery
truth with `sent`, `delivery_status`, `message_id`, `thread_id`, and `sent_at`
so Codex App summaries do not infer delivery from a preview or dedupe field.
Control-plane notifications and Codex App output should start with natural
operator prose that says what happened and what happens next. Internal action
names, queue states, session ids, and workorder ids belong in JSON details, not
in the first human-facing paragraph. Routine Markdown reports are retired; the
durable state of record is `state.json`, `queue.jsonl`, `workorders/`, and
`workers/registry.json`.

## Central Heartbeat Duties

1. Read this file, `state.json`, `queue.jsonl`, and `workers/registry.json`.
2. Inspect legacy findings and reports only as input data.
3. Read `approvals.json` for explicit control-thread approvals. Current
   approval records may allow read-only revalidation of exact legacy findings,
   but they do not allow product edits, deploys, provider mutations, or
   autonomous fixes.
4. Refresh detached worker runner state from `workers/runs/`, then sync all
   pending worker result JSON files before any housekeeping, release work,
   integration, or new dispatch. Result JSON is the highest-priority source of
   truth; if a result exists, the queue must stop showing that item as merely
   running. A valid deterministic `workorders/<id>.result.json` is enough to
   complete a detached runner even if the Codex TUI never emitted the sentinel;
   after that result is observed, the control plane terminates the stale runner
   process and treats the result file as authoritative.
5. Normalize worker runner state. A detached worker without a known Codex
   session/thread is `runner_started_without_session`, not a normal confirmed
   worker. If it later writes a valid result but still has no session id, treat
   it as `result_only_completed`: consume the result, but do not reuse that
   worker as an active App-visible thread.
6. A heartbeat may take several short state-management steps in sequence
   instead of stopping after the first one.
7. Run worker lifecycle cleanup after result sync and source/worktree preflight
   gates. The control plane may retire
   and archive high-confidence finished worker threads when the worker is
   already retired, the queue item is closed or a close candidate, or a user
   explicitly said in a Codex thread that the worker/session/workorder is done.
   If those rule-based signals are absent, cleanup may ask a read-only LLM judge
   to classify the worker conversation as complete, integration-ready,
   result-update-needed, still waiting, still working, or unclear. Conversation
   completion alone is not enough: auto-archive still requires structured
   result/queue evidence that the item is terminal, or a committed
   fix/merge-result that can move to integration.
   If a worker conversation appears complete but its result JSON is stale,
   resume the same worker thread only to refresh the result JSON; do not start a
   new implementation in the cleanup lane.
   It should archive these clear cases aggressively within the per-run cap, but
   must not archive running, needs-attention, protected control-plane, or
   unresolved judgment-waiting threads.
8. If a dispatched worker has not written its result JSON and its detached
   runner is no longer running, resume that worker and request the missing
   result.
9. Classify dirty files in the canonical checkout. Dirty groups are presumed to be AI-agent commit leftovers and are auto-committed on `develop` unless Git conflict status, ignored/generated paths, or secret/runtime-looking paths make commit itself unsafe. Auth, payments, DB migration, dependency, deploy, and provider paths remain execution-gated after commit; deploy, provider mutation, Auth0 changes, dependency rollout, and migration execution still require their normal gates.
10. Classify dirty files in `codex-automation/.worktrees/route2048`. Worker leftovers are presumed to be commit leftovers and are auto-committed on `codex/automation-route2048` unless Git conflict status, ignored/generated paths, secret/runtime-looking paths, broken git metadata, or a running product-edit worker makes commit itself unsafe. Execution-gated surfaces remain gated after commit. If the automation product worktree is already at the canonical `develop` ref and has no committed worker changes to integrate, unrelated commit-unsafe leftovers do not globally stop the ref-based release lane.
11. Sync `codex-automation/.worktrees/route2048` to the canonical `develop` ref when it is behind before any new worker dispatch.
12. If the automation product worktree has committed worker changes ahead of `develop`, integrate them into canonical `develop` with fast-forward/rebase gates.
13. If no product sync or integration action is pending, evaluate the staging release lane.
14. If a committed `develop` change is ready, dispatch at most one staging release worker.
   Release dispatch requires a stable source snapshot. If the same heartbeat
   just auto-committed canonical files, auto-committed product-worktree files,
   synced the product worktree, or integrated product-worktree commits into
   canonical `develop`, stop after that source-changing action and let the next
   heartbeat evaluate release from the final ref.
15. Before dispatching a deploy/release/provider-network worker, run the
   control-plane worker network preflight. Network-dependent workers must get a
   single effective network contract: the runner adds the Codex CLI override
   `sandbox_workspace_write.network_access=true` for that worker, and the
   host-side preflight evaluates that effective setting instead of only the
   global config file. The host-side preflight must resolve the route2048 AWS
   endpoints and, for deploy/release lanes, pass read-only STS/S3 checks. If
   this fails, do not start or reuse a worker for the network-dependent task;
   leave the item in `needs_user` with the preflight evidence and say that the
   worker was not started.
16. If no blocking source-sync or release gate is pending, dispatch a small
   batch of independent workers and then stop; the control plane does not wait
   for worker completion.
17. If an approval-gated legacy finding has no visible queue/workorder thread,
   convert at most a small number of those items into read-only
   `legacy_finding_decision` workorders. A decision worker explains the issue in
   natural Japanese, writes a result JSON, and then waits in Codex App for the
   operator. It must not edit product files or infer approval from silence.
18. If no legacy revalidation, safe fix candidate, or decision-thread dispatch
   can run, dispatch a read-only `discovery_scan` worker for a non-blocked worker lane. Discovery
   workers look for new issues and write result JSON; they do not edit product
   files. A lane may run multiple same-day discovery rounds when the previous
   same-day round is no longer active; follow-up ids use stable `-r2`, `-r3`,
   etc. suffixes and carry prior lane titles as duplicate-avoidance context.
   If a discovery result is clearly small, local, low/medium risk, and has
   focused verification without product/security/auth/payments/deploy/DB/
   provider/dependency/secret/UX decisions, it may return `safe_fix_candidate`
   so the control plane can schedule an autonomous fix worker.
19. Reuse an existing idle worker session when the validated conflict key
   matches.
20. Create a new worker session only when there is no matching idle worker for
   that conflict key.
21. If a worker result needs human input, reserve that worker as
   `waiting_for_user` for the same workorder. Do not give it unrelated work
   while the human is deciding or continuing the thread. Waiting workers block
   reuse of that same worker thread and release/integration work in that lane,
   but they do not block unrelated read-only revalidation/discovery or a new
   autonomous safe-fix worker when there is no live runner and the product
   worktree is clean.
   If the operator manually archives that worker thread in Codex App, the next
   cleanup treats it as an explicit thread-retirement signal: the worker is
   retired, the archived thread is not reused, and the queue item stays in the
   control-plane `needs_user` backlog so the decision is still visible without
   spending tokens inside the worker thread.
22. Record every worker dispatch in `workorders/` and update `workers/registry.json`.
   The registry is normalized by `(session_id, worker_lane)` during refresh so
   one Codex App thread has one live worker record. Older release workorders for
   the same lane are marked `superseded` once `develop` moves to a newer release
   head, rather than continuing to look like active operator decisions.
23. Include a natural-language Codex App operator view in `run-once --operator-json --json`:
   `codex_app_message`, `operator_message`, `operator_inbox`, and
   `digest_counts`. The heartbeat should report `codex_app_message` first.
   Paths, ids, queue states, and result paths are detail, not the primary
   operator surface. `gmail_summary` is the authoritative Gmail delivery field
   for the run; nested action notifications are previews because sub-actions
   suppress Gmail and must not be used to say whether the heartbeat sent mail.
   The operator JSON output intentionally omits nested `actions[].notification`
   so the heartbeat cannot mistake a sub-action preview for the run-level Gmail
   delivery.
   Before creating the final operator JSON, re-read the current canonical
   checkout, automation product worktree, and `develop...staging` refs. Include
   that final snapshot in `current_state` and the human message so the App view
   is anchored to the latest observed state, not just the first selected action.
24. For heartbeat execution, pass `--progress-jsonl` together with
   `--operator-json`. Progress events are written as JSONL to stderr, while the
   final compact operator JSON remains on stdout. Operators and supervising LLMs
   should use these progress events instead of probing `ps` while a run is still
   active. The final operator JSON includes `phase_timings` so slow phases are
   visible after completion.
25. Interactive worker runners must suppress or skip Codex CLI update prompts
   before sending the work prompt. A worker is only considered started after the
   runner writes a result file with a session id or the next heartbeat refresh
   confirms the session.
26. Include a natural-language digest in useful Gmail notifications:
   worker-confirmed decision items, approval-gated legacy candidates,
   close-candidates, and the next discovery lane.
27. Send Gmail only as a concise status notification when there is something useful for the user.
28. Before returning a non-dry-run heartbeat result, refresh detached worker
   runner state one final time and mirror any completed/lost runner status into
   `queue.jsonl` and `workers/registry.json`. This keeps App output from saying a
   just-finished detached worker is still running until the next heartbeat.

Manual heartbeat-equivalent run:

```bash
python3 apps/route2048/control_plane.py run-once --sandbox workspace-write --allow-staging-deploy --progress-jsonl --operator-json --json
```

Manual digest preview:

```bash
python3 apps/route2048/control_plane.py digest --json
```

Manual runtime-retention preview:

```bash
python3 apps/route2048/control_plane.py retention --json
python3 apps/route2048/control_plane.py retention --apply-retention --json
```

Runtime Markdown reports are retired and no longer generated. Retention now
focuses on detached worker runner artifacts under `workers/runs/`; broad cleanup
still stays explicit.

Manual worker lifecycle cleanup preview/apply:

```bash
python3 apps/route2048/control_plane.py worker-cleanup --json
python3 apps/route2048/control_plane.py worker-cleanup --apply-worker-cleanup --json
```

Worker cleanup is intentionally conservative but aggressive enough to keep the
Codex App usable. The first command is a read-only preview; only
`--apply-worker-cleanup` writes queue/registry state or archives Codex App
threads. Cleanup reads the Codex App thread DB, worker registry, queue, workorder
result JSON, and recent thread text. It may archive a worker thread only when the
evidence is high confidence: the worker is already retired, the queue item is a
close candidate, a user explicitly said the worker/session/workorder is
complete, or the semantic cleanup judge determines that the conversation is
complete and the structured queue/result metadata is safe.

`run-once` treats cleanup as a housekeeping phase, not as the one selected
control-plane action. Cleanup must not run ahead of result sync or product
worktree synchronization, but `run-once` must re-check housekeeping after each
critical preflight action clears. The dedicated housekeeping pass must run with
worker cleanup enabled even though the normal one-step lane disables inline
cleanup to avoid duplicate cleanup selection. When no critical preflight is pending, a heartbeat can
archive up to `--max-worker-archives`, and can ask up to
`--max-result-update-requests` existing worker threads to refresh stale result
JSON. Those result-update requests reuse the same worker threads and do not stop
the heartbeat; after critical sync, integration, release, discovery, and fix
lanes still run. New discovery is therefore not paused just because old threads
need cleanup.

Operator messages must distinguish runner reservation from confirmed work. A
detached worker is only a runner reservation until a later heartbeat confirms
the Codex thread/session, completion sentinel, and result JSON. Use language
such as `worker runner を予約` for dispatch, not `worker を起動` or `作業完了`.
If a detached runner exits before producing a result JSON, classify the queue
item as `worker_infra_failed`, keep `needs_user=false`, and surface it as an
automation runner failure rather than a product/deploy failure. Common phases
are `codex_update_prompt`, `failed_before_thread`, `failed_before_completion`,
and `runner_lost_before_result`. If a runner writes a valid result but the
session id is still unknown, use `result_only_completed`: the result is
authoritative, but the worker must not be reused as an active thread.

If the worker appears to have finished implementation but the result JSON is
stale, cleanup keeps the thread and resumes that same worker with a narrow
result-update prompt instead of silently closing it. If the result is a committed
fix or merge result, cleanup may release the queue item to `commit_ready` so the
normal integration lane can move it into canonical `develop`. If that commit is
already contained in canonical `develop`, cleanup may close the queue item as
completed and archive the worker thread instead of leaving a stale `commit_ready`
item. It marks the worker retired and sets the Codex App `threads.archived` flag.
It does not archive the scheduled control-plane thread, the automation
development thread, self-review threads, running workers, needs-attention
workers, or unresolved judgment-waiting threads.

By default, worker dispatch is asynchronous and a run may take up to eight short
management actions before stopping. It may also start up to three independent
workers after management lanes are clear. Use `--max-management-actions <n>` to
tune short control-plane progress, `--max-worker-dispatches <n>` to tune worker
batch size, and `--wait-workers` only for manual debugging where blocking until
the sentinel is desired. Use `--progress-jsonl` during scheduled and manual
heartbeat-equivalent runs when a supervising LLM needs live visibility into
current phase and elapsed time. Every worker prompt includes an in-worker startup
network preflight instruction. Network-dependent result JSON files should record
a compact `network_preflight` object, and workers must stop before
network-dependent work if that preflight fails. Autonomous fix dispatch defaults to all available
worker slots; use `--max-fix-dispatches <n>` only to deliberately reduce the
product-editing fix lane for a run. Approval-gated legacy findings that have no
visible worker thread are converted into read-only decision workorders with
`--max-decision-dispatches <n>` controlling how many such threads may be started
in one heartbeat. The default is one, so judgment surfaces appear steadily
without starving discovery or safe fix work.

Manual canonical auto-commit status/run:

```bash
python3 apps/route2048/control_plane.py auto-commit --dry-run --json
python3 apps/route2048/control_plane.py auto-commit --json
```

`run-once` first syncs pending worker results through repeated short steps. If
no result file is waiting but a dispatched worker has not written its result, it
resumes that worker and asks for the missing result JSON. If no worker result is
pending, it classifies dirty files in canonical `apps/route2048`. Dirty groups are
committed on `develop` with explicit pathspecs and JSON state updates unless
commit itself is unsafe: conflicts, ignored/generated paths, or secret/runtime-looking
paths stay blocked. Auth, payments, DB migrations, dependency manifests, deploy
manifests, and provider state are no longer commit blockers; they are recorded as
execution-gated entries so migration execution, dependency rollout, deploy,
provider mutation, Auth0 changes, and secret changes still require their normal
gates. Dirty canonical files are not deployed directly. After a canonical auto-commit, the
heartbeat stops before release or worker dispatch so the next run starts from a
fresh, final source snapshot.

If the automation product worktree is behind `develop`, a syncable worktree is
fast-forwarded and then the heartbeat stops; release evaluation and new worker
dispatch happen on the next heartbeat. If the automation product worktree has committed worker changes ahead of
`develop`, the control plane rebases it onto current `develop` when needed, then
fast-forwards canonical `develop` and stops before release dispatch. Dirty canonical checkout files do not block
this integration when their paths are disjoint from the committed worker-change
paths. Dirty automation product worktree files also do not block integration
when they are only unrelated leftovers and do not overlap the committed
integration paths. Overlapping dirty paths or rebase conflicts stop with a
Codex App / JSON state item instead of silently resolving semantics.

If both the canonical checkout and automation product worktree are dirty, the
control plane handles them in deterministic lanes instead of mixing them. It
auto-commits canonical groups first, opens a short shared-worktree commit
window when no product-edit worker is still running, auto-commits
automation worktree groups next, then integrates committed worker changes even
if unrelated commit-unsafe leftovers remain dirty. It stops only when canonical or
product dirty paths overlap the integration paths. A
`package.json` script-only change carries no dependency execution gate; dependency,
package manager, workspace, engine, or lockfile changes are committed but marked
execution-gated until dependency install/test/deploy gates pass.
Paths matched by gitignore rules are also blocked from autonomous commit even
when they are already tracked. The control plane must not use `git add -f` for
generated or ignored paths such as `client/src-tauri/gen/`; those
source-of-truth decisions stay review-gated.
Each auto-commit group runs `git diff --cached --check` before commit. Harmless
extra blank lines at EOF may be normalized deterministically for the selected
paths and rechecked. Other whitespace, secret-scan, add, or commit failures are
recorded as skipped groups, the selected paths are unstaged back to the working
tree, and `run-once` must still return JSON/report state instead of crashing
before notification.
Auto-commit classification uses inferred change-sets, not only file owner
groups. The control plane extracts bounded path/diff terms such as
`llm-accounting-outbox`, `shared-engine`, `native-shell`, `search`, and
`copilot`; when a commit-unsafe anchor such as a secret/runtime-looking file,
ignored/generated path, or conflict exists, directly related files in the same
inferred change-set are held back with it. Execution-gated anchors such as DB
migrations, auth/payments/deploy/provider paths, or dependency manifests are
committed and recorded as execution gates instead of holding back the change-set.
Unrelated commit-safe change-sets may still be committed so one blocked decision does not stop the
whole automation loop.
High-risk executions remain review-gated; high-risk completed edits are not left
as dirty files merely because the path is sensitive. Overlapping dirty paths no longer remain a
silent dead end: the control plane creates a `git-merge-resolution` workorder
that asks a dedicated worker to read both `apps/route2048` and
`codex-automation/.worktrees/route2048`, compare the canonical dirty diff with
the automation commits waiting for `develop`, and either create the smallest
safe merged commit or explain the exact human decision needed. This worker may
only use explicit pathspecs, must stop for auth/security/payments/billing/deploy
provider/DB/migration/secret/dependency/destructive/broad-refactor/spec
decisions, and writes a result JSON like other workers. The control plane then
continues the normal commit/integration loop on the next heartbeat.

If the product worktree is current and the current heartbeat has not just
changed the source snapshot, the control plane checks the release lane before
new investigation work. A staging release worker is created when
`develop` is ahead of `staging`, `staging` is not ahead of `develop`, the visible
checkout is not currently on `staging`, the target is `staging`, and the
`staging..develop` diff does not include DB migration paths that would require
running migrations or destructive reset. Canonical dirty files are warnings, not
blockers, because release apply uses `--ref staging --isolated` and excludes
uncommitted files. The release worker
fast-forwards the `staging` ref from `develop`, deploys `--ref staging`, runs
smoke checks, and writes a structured result JSON under
`codex-automation/apps/route2048/workorders/`. If no release is pending, the
control plane dispatches as many reviewed safe fix candidates as the worker
batch and lane-conflict gates allow, then uses remaining slots for read-only
legacy revalidation or discovery.

Safe fix batching is lane-aware. Different `conflict_key` values may run in
parallel. The same lane remains serialized, but multiple lightweight findings
may be put into one fix workorder when they share the same worker lane and
focused verification fingerprint. Reviewed `legacy_finding_import` items and
read-only discovery results that explicitly return `safe_fix_candidate` can both
feed the autonomous fix lane.

Read-only investigation uses a softer lock than editing. Product edits, fixes,
release work, and product-worktree integration use the edit lock and are blocked
by `running`, `needs_attention`, and `waiting_for_user` workers in the same
conflict key. Read-only legacy revalidation and discovery use the read lock and
are blocked only by `running` or `needs_attention` workers in that lane. This
keeps judgment-heavy findings from freezing new exploration while still
preventing two live readers or a reader and editor from racing through the same
focused lane in a single heartbeat.

Manual product worktree sync/status run:

```bash
python3 apps/route2048/control_plane.py product-sync --dry-run --json
python3 apps/route2048/control_plane.py product-sync --json
python3 apps/route2048/control_plane.py product-auto-commit --dry-run --json
python3 apps/route2048/control_plane.py product-auto-commit --json
```

`product-sync` fast-forwards `codex-automation/.worktrees/route2048` when it is
behind `develop`, or integrates committed worker changes from
`codex/automation-route2048` into canonical `develop` when the automation
worktree is ahead. Canonical dirty files are handled by the auto-commit lane and
are not used as the sync source unless committed. If the automation product
worktree only has review-gated dirty leftovers while both refs are already
aligned, that state remains visible in status but does not block staging release
evaluation.

Approval-needed findings are item-level blocks, not a global stop condition.
They remain untouched while other safe result collection, investigation, and
fix candidates continue.

`approvals.json` can explicitly unblock exact legacy findings for read-only
revalidation. This only changes the import bucket from `approval_needed` to a
read-only `worker_revalidate_*` bucket. It does not grant fix permission. If a
worker later reports a safe fix candidate for one of these read-only approvals,
the control plane keeps it in `needs_user` until the operator gives a separate
fix approval in this thread.

When all safe legacy revalidation/fix lanes are exhausted or blocked by waiting
workers, the control plane may queue a read-only `discovery_scan`. Discovery
lanes currently rotate across `runtime-session-orchestration`,
`deploy-release-contract`, `main-agent-runtime`, `main-quota-usage`,
`main-chat-artifacts`, `client-app-routes`, `client-native-shell`,
`payments-plan-billing`, and `docs-operator-contract`. A discovery worker must
avoid duplicating known problem titles, inspect only the focused lane paths,
and write a result JSON. New credible problems are surfaced as natural Japanese
operator messages instead of hidden-only files.

## Worker Lanes

`owner_area` is a broad product area. It is not the worker reuse key anymore.
The scheduler derives a validated `dispatch_worker_lane` and catalog-backed
`conflict_key` for each queue item before dispatch. Workers are reused and
blocked by `conflict_key`, so separate `main` lanes can run in parallel while
the same lane stays serialized.

Current lane examples:

- `main-agent-runtime` -> `main/agent-runtime`
- `main-quota-usage` -> `main/quota-usage`
- `main-chat-artifacts` -> `main/chat-artifacts`
- `client-app-routes` -> `client/app-routes`
- `client-native-shell` -> `client/native-shell`
- `payments-plan-billing` -> `payments/plan-billing`

The LLM may suggest a lane through queue/workorder metadata, but the
control-plane only accepts lanes from its allowlist and only when the lane
belongs to the item owner area. If no lane is present, the control-plane
deterministically infers one from known path prefixes and keywords, then falls
back to the owner area's default lane.

## Release Lane

The release lane is separate from audit/fix workers. Product workers do not
deploy. They produce committed changes on `develop`; the control plane decides
whether those commits are deploy candidates.

Staging can be automated when all gates pass:

- `develop` is ahead of `staging`;
- `staging` is not ahead of `develop`;
- canonical checkout is not currently on `staging`;
- the release target is `staging`, never `prod`.

The staging release worker may update the `staging` branch ref from `develop`
without switching the editor checkout away from `develop`. It then runs the
route2048 deploy contract through the workspace-deploy runner. The worker
thread belongs to the Codex App `codex-automation` project, but every deploy
command must explicitly target `/Users/takatoshi/workspace`. Release workers
still start with `-C codex-automation`; only the release lane receives an extra
Codex writable root for `/Users/takatoshi/workspace/apps/route2048`, so staging
branch promotion and deploy evidence can touch the canonical product checkout
without moving the thread out of the automation project.

```bash
git -C /Users/takatoshi/workspace/apps/route2048 branch -f staging develop
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging validate
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging state doctor
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release plan --ref staging
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release diff-plan --ref staging
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging release apply --ref staging --test-base-ref <previous-staging-head> --isolated --yes
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging test smoke --base-url https://staging.20020911.com
python3 /Users/takatoshi/.codex/local-marketplaces/workspace-tools/plugins/workspace-deploy/scripts/deployctl_runner.py --workspace /Users/takatoshi/workspace --app route2048 --env staging test live-smoke --base-url https://staging.20020911.com --api-url https://api.staging.20020911.com --payments-api-url https://api.payments.staging.20020911.com --orchestrator-url https://orchestrator.staging.20020911.com
```

Production release automation is approval-only. The control plane may report a
prod release candidate, but it must not fast-forward `master` or run prod
`release apply` without explicit human approval in this thread.

Gmail notification preview is included in the full `run-once` JSON output. For
heartbeat/operator use, prefer `--operator-json` and read only
`gmail_status_line` / `gmail_summary`; do not inspect nested sub-action
notifications. To send a real notification, pass `--send-gmail`; use
`--force-notify` only when a deduped notification must be resent.
Gmail is notification-only: token refresh failures, revoked OAuth grants,
missing recipients, or provider send errors must be reported in
`gmail_summary.delivery_status=failed` and `gmail_status_line`, but they must
not prevent `run-once` from returning the final operator JSON.
The auto-commit lane may deterministically normalize UTF-8 text files selected
for that same safe commit group when `git diff --check` reports only trailing
whitespace or extra EOF blank lines. This keeps low-risk report/doc artifacts
from repeatedly blocking later product-worktree sync.

## Worker Dispatch

Workers are launched through the interactive Codex CLI, not `codex exec`.
This keeps worker transcripts as `source:"cli"` sessions so they can be resumed
like hand-started CLI conversations.

```bash
python3 apps/route2048/control_plane.py worker-dispatch --owner-area <area> --worker-lane <lane> --prompt <prompt>
python3 apps/route2048/control_plane.py worker-dispatch --owner-area <area> --worker-lane <lane> --prompt <prompt>
```

The second dispatch reuses an idle worker when the lane conflict key matches. The
control-plane helper wraps the worker prompt with safety boundaries and a
completion sentinel, starts a detached runner under `workers/runs/`, and then
stops without waiting for worker completion. The runner starts
`codex -C codex-automation ...` in a PTY with no prompt argument, pastes the
wrapped prompt into the TUI input like a manual operator, waits for the sentinel
inside the detached process, exits the TUI cleanly, and writes runner metadata
back under `workers/runs/`. The next heartbeat refreshes
`workers/registry.json`, syncs worker result JSON, and schedules follow-up work.

`workers/runs/` is ignored runtime state. The durable state remains the queue,
workorders, result JSON, and worker registry.

Release worker dispatches include `--add-dir /Users/takatoshi/workspace/apps/route2048`.
Investigation and fix workers do not receive that extra writable root; they keep
product edits in `codex-automation/.worktrees/route2048`.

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
`display_name` in queue items, workorders, worker registry entries, and Gmail
notifications.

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
- `user_message_ja`: natural Japanese prose for the operator. This is the
  human-facing explanation used by Codex App output and Gmail notifications;
  do not force headings, raw status words, workorder ids, or result paths into
  this prose unless they genuinely help the human decision.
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
human-approved. Human-readable worker result notifications prefer
`user_message_ja`; `summary` remains a compact machine-oriented fallback.
Non-dry-run syncs only accept the deterministic result path for the workorder;
ad hoc `--result-file` paths are for dry-run validation.

The control-plane does not create a human-facing `findings/` directory by
default. New problems found by workers are stored in machine-readable
`workorders/<id>.result.json` and synced into `queue.jsonl`; `run-once --json`
then exposes them as `operator_inbox.new_findings`,
`operator_inbox.safe_fix_candidates`, and `operator_inbox.operator_attention` so
the Codex App thread can be the operator surface.

When the queue status becomes `needs_user`, the matching worker is marked
`waiting_for_user` in `workers/registry.json`. That worker session stays tied to
the same workorder and is excluded from new dispatches for the owner area. The
operator may open that worker thread in Codex App, ask questions, approve a
bounded continuation, or ask the worker to implement the workorder-scoped fix.
The worker must then write a fresh result JSON at the same deterministic path.
On the next heartbeat, `worker-sync` ingests the changed result; if it no longer
needs human input, the worker is returned to `active` and can be reused for
future matching owner-area work. The control plane does not infer approval from
raw chat; it only trusts the durable result JSON written by the worker.

If the operator manually archives a `waiting_for_user` worker thread in Codex
App, the control plane keeps the queue item in `needs_user` and marks
`decision_surface=control_plane`. This means the issue remains visible in the
control-plane digest and Gmail summaries, but the archived worker thread is
retired and will not accumulate or be reused.

Use the automation root as the Codex CLI working directory for worker sessions.
The worker prompt must keep all control-plane state, queue, workorders, result JSON, and registry under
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

Investigation workers must not deploy, run Docker, run migrations, destroy
resources, change Auth0, change secrets, mutate provider state, stage, commit,
or push.

Fix workers are the exception for low/medium-risk reviewed findings. They may
edit only `codex-automation/.worktrees/route2048`, stage explicit paths, and
commit on `codex/automation-route2048`. They must stop and write a blocked
result before touching approval-gated boundaries. The control plane, not the
fix worker, owns integration into `develop`, staging promotion, and deploy.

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
