"""Control-plane heartbeat."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.config import load_config
from codex_automation.control_plane.approvals import approval_summary, create_approval_package
from codex_automation.control_plane.dirty import auto_commit, dirty_status
from codex_automation.control_plane.legacy import legacy_summary, plan_legacy_revalidations
from codex_automation.control_plane.operator import attach_operator_view
from codex_automation.control_plane.progress import ProgressRecorder
from codex_automation.control_plane.queue import append_queue_item, queue_counts, queue_has_item, read_queue, update_queue_item
from codex_automation.control_plane.release import plan_release_workorder, release_summary
from codex_automation.control_plane.results import sync_results
from codex_automation.control_plane.runners import refresh_runner_states
from codex_automation.control_plane.workers import register_prompt_dispatch, worker_registry_summary, worker_runtime_truth_summary
from codex_automation.control_plane.workorders import (
    create_discovery_workorder,
    create_maintenance_workorder,
    create_test_workorder,
    read_workorder,
    write_worker_prompt,
)
from codex_automation.time import now_iso

TERMINAL_QUEUE_STATUSES = {"completed", "reviewed", "needs_user", "failed", "deployed", "close_candidate"}
ACTIVE_QUEUE_STATUSES = {"queued", "waiting_for_result"}


def source_item_for_synced_result(root: Path, workorder_id: str) -> dict[str, Any]:
    """Return the queue item for a synced workorder result."""
    for item in read_queue(root):
        if item.get("id") == workorder_id:
            return item
    raise KeyError(f"synced result has no queue item: {workorder_id}")


def plan_followups(root: Path, config: dict[str, Any], synced: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Create follow-up workorders from synced results."""
    created: list[dict[str, Any]] = []
    allow_edits = bool(config["autonomy"]["changes"]["allow_source_edits"])
    for result in synced:
        source_id = result["workorder_id"]
        source_item = source_item_for_synced_result(root, source_id)
        full_result = read_workorder(root, source_item["workorder_path"]).get("result", result)
        if result["status"] == "discovery_no_findings" and config["commands"]["test"]:
            if not queue_has_item(root, kind="test_run", source_workorder_id=source_id):
                item = create_test_workorder(root, config, source_workorder_id=source_id)
                append_queue_item(root, item)
                created.append(item)
        if result["status"] == "safe_fix_candidate" and allow_edits:
            if not queue_has_item(root, kind="code_maintenance", source_workorder_id=source_id):
                item = create_maintenance_workorder(root, config, source_workorder_id=source_id)
                append_queue_item(root, item)
                created.append(item)
        if result["status"] == "safe_fix_candidate" and not allow_edits:
            update_queue_item(root, source_item["id"], {"status": "needs_user"})
            package = create_approval_package(
                root,
                config,
                source_item=source_item,
                result=full_result,
                reason="safe fix candidate requires explicit approval under the current autonomy profile",
            )
            if package["created"]:
                created.append({"kind": "approval_package", "id": package["package"]["id"]})
        if result["status"] == "approval_required":
            package = create_approval_package(
                root,
                config,
                source_item=source_item,
                result=full_result,
                reason="worker result requested explicit approval",
            )
            if package["created"]:
                created.append({"kind": "approval_package", "id": package["package"]["id"]})
    return created


def discovery_rounds_today(items: list[dict[str, Any]], today_prefix: str) -> list[dict[str, Any]]:
    """Return today's repo discovery items."""
    return [
        item
        for item in items
        if item.get("kind") == "repo_discovery" and str(item.get("created_at", "")).startswith(today_prefix)
    ]


def active_discovery_exists(items: list[dict[str, Any]], today_prefix: str) -> bool:
    """Return whether today's discovery still has active work."""
    return any(item.get("status") in ACTIVE_QUEUE_STATUSES for item in discovery_rounds_today(items, today_prefix))


def plan_discovery_rounds(root: Path, config: dict[str, Any], *, max_new_rounds: int) -> list[dict[str, Any]]:
    """Create bounded same-day follow-up discovery rounds."""
    if max_new_rounds <= 0:
        return []
    items = read_queue(root)
    today_prefix = now_iso()[:10]
    today_items = discovery_rounds_today(items, today_prefix)
    if active_discovery_exists(items, today_prefix):
        return []
    max_rounds = int(config.get("control_loop", {}).get("max_discovery_rounds_per_day", 2))
    next_round_index = len(today_items) + 1
    if next_round_index > max_rounds:
        return []
    last_discovery = today_items[-1] if today_items else None
    created: list[dict[str, Any]] = []
    for offset in range(max_new_rounds):
        round_index = next_round_index + offset
        if round_index > max_rounds:
            break
        item = create_discovery_workorder(
            root,
            config,
            round_index=round_index,
            source_workorder_id=str(last_discovery["id"]) if last_discovery else None,
        )
        append_queue_item(root, item)
        created.append(item)
    return created


def dispatch_queued_workers(root: Path, config: dict[str, Any], *, max_dispatches: int, dry_run: bool) -> list[dict[str, Any]]:
    """Reserve worker prompts for queued items."""
    dispatched: list[dict[str, Any]] = []
    if max_dispatches <= 0:
        return dispatched
    for item in [queue_item for queue_item in read_queue(root) if queue_item.get("status") == "queued"][:max_dispatches]:
        workorder = read_workorder(root, item["workorder_path"])
        if dry_run:
            dispatched.append({"id": item["id"], "kind": item["kind"], "status": "dry_run"})
            continue
        prompt_path = write_worker_prompt(root, item, workorder)
        dispatch = register_prompt_dispatch(root, queue_item=item, workorder=workorder, prompt_path=prompt_path)
        updated = update_queue_item(
            root,
            item["id"],
            {
                "status": "waiting_for_result",
                "worker_prompt_path": str(prompt_path.relative_to(root)),
                "worker_dispatch_id": dispatch["id"],
                "runner_state": dispatch["runner_state"],
            },
        )
        dispatched.append(updated)
    return dispatched


def base_payload(
    root: Path,
    config: dict[str, Any],
    *,
    action: str,
    synced: list[dict[str, Any]],
    followups: list[dict[str, Any]],
    runner_refresh: dict[str, Any],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a heartbeat payload with current truth summaries."""
    items = read_queue(root)
    payload = {
        "action": action,
        "project": config["project"]["name"],
        "synced_results": synced,
        "created_followups": followups,
        "runner_refresh": runner_refresh,
        "worker_registry": worker_registry_summary(root),
        "worker_runtime_truth": worker_runtime_truth_summary(root),
        "approval_summary": approval_summary(root),
        "legacy_summary": legacy_summary(root),
        "release_summary": release_summary(root),
        "dirty_status": dirty_status(root, config),
        "counts": queue_counts(items),
        "ran_at": now_iso(),
    }
    if extra:
        payload.update(extra)
    return payload


def control_step(
    root: Path,
    config: dict[str, Any],
    *,
    max_worker_dispatches: int,
    max_discovery_dispatches: int,
    allow_auto_commit: bool,
    dry_run: bool,
) -> dict[str, Any]:
    """Run one bounded control step."""
    if dry_run:
        runner_refresh = {"checked": 0, "updated": 0, "lost": 0, "completed_from_result": 0, "dry_run": True}
        synced: list[dict[str, Any]] = []
        followups: list[dict[str, Any]] = []
        if allow_auto_commit:
            commit_result = auto_commit(root, config, dry_run=True)
            if commit_result["auto_commit"].get("committable"):
                return base_payload(
                    root,
                    config,
                    action="auto_commit",
                    synced=synced,
                    followups=followups,
                    runner_refresh=runner_refresh,
                    extra={"auto_commit": commit_result, "mutated": False, "dry_run": True},
                )
        dispatched = dispatch_queued_workers(root, config, max_dispatches=max_worker_dispatches, dry_run=True)
        if dispatched:
            action = "worker_prompt_created" if len(dispatched) == 1 else "dispatch_batch"
            return base_payload(
                root,
                config,
                action=action,
                synced=synced,
                followups=followups,
                runner_refresh=runner_refresh,
                extra={"item": dispatched[0], "dispatched_items": dispatched, "mutated": False, "dry_run": True},
            )
        return base_payload(root, config, action="idle", synced=synced, followups=followups, runner_refresh=runner_refresh, extra={"dry_run": True})
    runner_refresh = refresh_runner_states(root)
    synced = sync_results(root)
    followups = plan_followups(root, config, synced)
    followups.extend(plan_legacy_revalidations(root, config, limit=2))
    release_item = plan_release_workorder(root, config)
    if release_item is not None:
        followups.append(release_item)
    if allow_auto_commit:
        commit_result = auto_commit(root, config, dry_run=dry_run)
        if commit_result["status"] == "committed" or commit_result["auto_commit"].get("committable"):
            return base_payload(
                root,
                config,
                action="auto_commit",
                synced=synced,
                followups=followups,
                runner_refresh=runner_refresh,
                extra={"auto_commit": commit_result, "mutated": commit_result["status"] == "committed"},
            )
    if not any(item.get("status") == "queued" for item in read_queue(root)):
        discovery_items = plan_discovery_rounds(root, config, max_new_rounds=max_discovery_dispatches)
        followups.extend(discovery_items)
    dispatched = dispatch_queued_workers(root, config, max_dispatches=max_worker_dispatches, dry_run=dry_run)
    if dispatched:
        action = "worker_prompt_created" if len(dispatched) == 1 else "dispatch_batch"
        return base_payload(
            root,
            config,
            action=action,
            synced=synced,
            followups=followups,
            runner_refresh=runner_refresh,
            extra={"item": dispatched[0], "dispatched_items": dispatched, "mutated": not dry_run},
        )
    return base_payload(root, config, action="idle", synced=synced, followups=followups, runner_refresh=runner_refresh)


def control_step_should_continue(payload: dict[str, Any]) -> bool:
    """Return whether a heartbeat can take another short management step."""
    if payload.get("dry_run"):
        return False
    if payload.get("action") != "auto_commit":
        return False
    auto_commit_payload = payload.get("auto_commit")
    if not isinstance(auto_commit_payload, dict):
        return bool(payload.get("mutated"))
    status = auto_commit_payload.get("auto_commit")
    return bool(payload.get("mutated")) or bool(isinstance(status, dict) and status.get("committable"))


def run_once(
    root: Path,
    *,
    max_management_actions: int | None = None,
    max_worker_dispatches: int | None = None,
    max_discovery_dispatches: int | None = None,
    allow_auto_commit: bool = False,
    dry_run: bool = False,
    progress: ProgressRecorder | None = None,
    operator_json: bool = False,
) -> dict[str, Any]:
    """Run one bounded control-plane heartbeat."""
    config = load_config(root)
    loop_config = config.get("control_loop", {})
    management_budget = max_management_actions if max_management_actions is not None else int(loop_config.get("max_management_actions", 16))
    worker_budget = max_worker_dispatches if max_worker_dispatches is not None else int(loop_config.get("max_worker_dispatches", 1))
    discovery_budget = max_discovery_dispatches if max_discovery_dispatches is not None else int(loop_config.get("max_discovery_dispatches", 1))
    recorder = progress or ProgressRecorder()
    actions: list[dict[str, Any]] = []
    for index in range(max(1, management_budget)):
        token = recorder.start("control_step", step=index + 1)
        try:
            action = control_step(
                root,
                config,
                max_worker_dispatches=worker_budget,
                max_discovery_dispatches=discovery_budget,
                allow_auto_commit=allow_auto_commit,
                dry_run=dry_run,
            )
        except Exception as exc:
            recorder.fail(token, exc)
            raise
        recorder.end(token, action=action["action"], mutated=bool(action.get("mutated")))
        actions.append(action)
        if not control_step_should_continue(action):
            break
    payload = dict(actions[-1]) if actions else base_payload(
        root,
        config,
        action="idle",
        synced=[],
        followups=[],
        runner_refresh={"checked": 0, "updated": 0, "lost": 0, "completed_from_result": 0},
    )
    if len(actions) > 1:
        payload = dict(payload)
        payload["action"] = "multi_action"
    payload["actions"] = actions
    payload["phase_timings"] = recorder.summary()
    if operator_json:
        payload = attach_operator_view(payload)
    return payload
