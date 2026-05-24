# codex-automation Self Review Heartbeat Implementation

Date: 2026-05-24T15:46:16+09:00

## Goal

Add an approval-gated heartbeat that reviews `codex-automation` itself, reports
automation health, and proposes improvements without automatically mutating the
control-plane implementation or automation definitions.

## Implementation Details

- Added `apps/automation-self-review/CONTROL_PLANE.md` as the operating
  contract for the self-review loop.
- Added `apps/automation-self-review/self_review.py` with:
  - codex-automation git status checks;
  - route2048 control-plane `status` and `run-once --dry-run` checks;
  - automation TOML inspection;
  - queue, worker, workorder, and notification-state summaries;
  - approval-gated proposal generation under `proposals/open/`;
  - dated run reports under `reports/`;
  - notification-only Gmail support through route2048 ops Gmail helpers.
- Added initial state and proposal/report directory placeholders.

## Changed Files

- `apps/automation-self-review/CONTROL_PLANE.md`
- `apps/automation-self-review/self_review.py`
- `apps/automation-self-review/state.json`
- `apps/automation-self-review/proposals/*/.gitkeep`
- `apps/automation-self-review/reports/.gitkeep`

## Impact

The self-review heartbeat can now run as a separate approval-gated monitor for
the automation system. It does not edit `apps/route2048`, route2048
control-plane code, automation TOMLs, provider state, secrets, deploy state, or
worker state. It only writes self-review reports, proposals, local state, and
notification dedupe records.

## Tests

- `python3 -m py_compile codex-automation/apps/automation-self-review/self_review.py`
- `python3 apps/automation-self-review/self_review.py run-once --dry-run --json`
- `python3 apps/automation-self-review/self_review.py status --json`

## Open Issues

- The self-review heartbeat is intentionally proposal-only. Implementing a
  proposal still requires explicit approval in the Codex/ChatGPT self-review
  thread.
- The first real run is expected to create proposals for current live hygiene
  issues such as untracked historical reports or paused heartbeat definitions.

## Resume Instructions

After this implementation is committed, create the heartbeat automation and run:

```bash
python3 apps/automation-self-review/self_review.py run-once --send-gmail --json
```

Then verify the report, proposal files, Gmail delivery, and automation status.
