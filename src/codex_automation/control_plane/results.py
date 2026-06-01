"""Worker result validation and queue sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.control_plane.queue import read_queue, write_queue
from codex_automation.control_plane.result_sanitizer import sanitize_result
from codex_automation.control_plane.workers import mark_result_synced
from codex_automation.json_io import read_json, write_json
from codex_automation.paths import results_root
from codex_automation.time import now_iso

RESULT_STATUS_TO_QUEUE_STATUS = {
    "approval_required": "needs_user",
    "discovery_no_findings": "completed",
    "discovery_findings": "needs_user",
    "safe_fix_candidate": "reviewed",
    "fixed": "completed",
    "failed": "failed",
    "needs_more_investigation": "needs_user",
    "runner_lost_before_result": "failed",
    "staging_deploy_blocked": "needs_user",
    "staging_deployed": "deployed",
    "stale_or_invalid": "needs_user",
    "tests_passed": "completed",
    "tests_failed": "needs_user",
}


def validate_result(result: dict[str, Any]) -> None:
    """Validate a worker result payload."""
    for key in ("workorder_id", "status", "summary", "next_action"):
        if key not in result:
            raise ValueError(f"result missing required key: {key}")
        if not isinstance(result[key], str):
            raise ValueError(f"result key must be a string: {key}")
    if result["status"] not in RESULT_STATUS_TO_QUEUE_STATUS:
        raise ValueError(f"unknown result status: {result['status']}")


def sync_results(root: Path) -> list[dict[str, Any]]:
    """Sync unsynced result files into queue and workorder state."""
    items = read_queue(root)
    synced: list[dict[str, Any]] = []
    result_files = sorted(results_root(root).glob("*.json"))
    for result_file in result_files:
        raw_result = read_json(result_file)
        result = sanitize_result(root, raw_result)
        validate_result(result)
        workorder_id = result["workorder_id"]
        matching_items = [item for item in items if item.get("id") == workorder_id]
        if len(matching_items) != 1:
            raise KeyError(f"result has no matching queue item: {workorder_id}")
        item = matching_items[0]
        if item.get("result_synced_at"):
            continue
        synced_at = now_iso()
        item["status"] = RESULT_STATUS_TO_QUEUE_STATUS[result["status"]]
        item["result_status"] = result["status"]
        item["result_summary"] = result["summary"]
        item["result_synced_at"] = synced_at
        item["updated_at"] = synced_at
        workorder_path = root / item["workorder_path"]
        workorder = read_json(workorder_path)
        workorder["result"] = result
        workorder["result_synced_at"] = synced_at
        write_json(workorder_path, workorder)
        if result != raw_result:
            write_json(result_file, result)
        worker_sync = mark_result_synced(root, workorder_id=workorder_id, result_status=result["status"])
        synced.append({"workorder_id": workorder_id, "status": result["status"]})
        synced[-1]["worker_status"] = worker_sync["worker_status"]
    if synced:
        write_queue(root, items)
    return synced
