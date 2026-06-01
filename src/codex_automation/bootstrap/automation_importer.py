"""Import summary from an existing codex-automation control plane."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any

from codex_automation.json_io import read_json, write_json
from codex_automation.paths import generated_root
from codex_automation.time import now_iso


TOP_VALUE_LIMIT = 12
SAMPLE_LIMIT = 8


def count_json_files(path: Path) -> int:
    """Count JSON files under a directory."""
    if not path.exists():
        return 0
    return sum(1 for child in path.glob("*.json") if child.is_file())


def count_jsonl_lines(path: Path) -> int:
    """Count non-empty JSONL lines in a file."""
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Read JSONL records from an existing automation file."""
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise ValueError(f"expected JSON object at {path}:{line_number}")
        records.append(payload)
    return records


def top_values(counter: Counter[str], *, limit: int = TOP_VALUE_LIMIT) -> dict[str, int]:
    """Return top counter values as a deterministic dict."""
    return {key: count for key, count in counter.most_common(limit)}


def count_field(records: list[dict[str, Any]], field: str) -> dict[str, int]:
    """Count string-ish values for a field."""
    counter: Counter[str] = Counter()
    for record in records:
        value = record.get(field)
        if value is None or value == "":
            continue
        counter[str(value)] += 1
    return top_values(counter)


def list_field_values(records: list[dict[str, Any]], field: str, *, limit: int = TOP_VALUE_LIMIT) -> list[str]:
    """Return frequent unique field values."""
    return list(count_field(records, field).keys())[:limit]


def queue_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize existing queue records."""
    decision_items = [record for record in records if record.get("needs_user") or record.get("status") == "needs_user"]
    active_items = [
        record
        for record in records
        if record.get("status") in {"queued", "pending", "dispatched", "running", "waiting_for_result", "reviewed"}
    ]
    return {
        "total": len(records),
        "by_status": count_field(records, "status"),
        "by_kind": count_field(records, "kind"),
        "by_bucket": count_field(records, "bucket"),
        "by_owner_area": count_field(records, "owner_area"),
        "by_worker_lane": count_field(records, "dispatch_worker_lane"),
        "by_result_status": count_field(records, "result_status"),
        "by_next_action": count_field(records, "next_action"),
        "by_recommendation": count_field(records, "recommendation"),
        "needs_user_count": len(decision_items),
        "active_count": len(active_items),
        "sample_active": sample_items(active_items),
        "sample_decisions": sample_items(decision_items),
    }


def sample_items(records: list[dict[str, Any]], *, limit: int = SAMPLE_LIMIT) -> list[dict[str, Any]]:
    """Return compact queue/workorder samples."""
    samples: list[dict[str, Any]] = []
    for record in records[:limit]:
        samples.append(
            {
                "id": record.get("id"),
                "title": record.get("title"),
                "kind": record.get("kind"),
                "status": record.get("status"),
                "owner_area": record.get("owner_area") or record.get("dispatch_owner_area"),
                "worker_lane": record.get("dispatch_worker_lane"),
                "next_action": record.get("next_action"),
                "recommendation": record.get("recommendation"),
            }
        )
    return samples


def workorder_records(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read workorder and result records from an existing automation root."""
    workorders_root = root / "workorders"
    workorders: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    if not workorders_root.exists():
        return workorders, results
    for path in sorted(workorders_root.glob("*.json")):
        payload = read_json(path)
        payload["_file_name"] = path.name
        if path.name.endswith(".result.json"):
            results.append(payload)
        else:
            workorders.append(payload)
    return workorders, results


def workorder_summary(workorders: list[dict[str, Any]], results: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize existing workorders and result files."""
    queue_items = [record.get("queue_item") for record in workorders if isinstance(record.get("queue_item"), dict)]
    compact_queue_items = [record for record in queue_items if isinstance(record, dict)]
    return {
        "total": len(workorders),
        "result_files": len(results),
        "by_kind": count_field(workorders, "kind"),
        "by_owner_area": count_field(workorders, "owner_area"),
        "by_skill": count_field(workorders, "skill"),
        "queue_item_by_status": count_field(compact_queue_items, "status"),
        "queue_item_by_lane": count_field(compact_queue_items, "dispatch_worker_lane"),
        "result_by_status": count_field(results, "status"),
        "result_by_next_action": count_field(results, "next_action"),
        "result_by_recommendation": count_field(results, "recommendation"),
        "with_allowed_paths_count": sum(1 for record in workorders if record.get("allowed_paths")),
        "sample_workorders": sample_items(workorders),
    }


def worker_summary(registry: dict[str, Any]) -> dict[str, Any]:
    """Summarize existing worker registry data."""
    workers = registry.get("workers")
    if not isinstance(workers, list):
        workers = []
    dispatches: list[dict[str, Any]] = []
    for worker in workers:
        if not isinstance(worker, dict):
            continue
        worker_dispatches = worker.get("dispatches")
        if isinstance(worker_dispatches, list):
            dispatches.extend(dispatch for dispatch in worker_dispatches if isinstance(dispatch, dict))
    return {
        "total": len(workers),
        "by_status": count_field(workers, "status"),
        "by_owner_area": count_field(workers, "owner_area"),
        "by_worker_kind": count_field(workers, "worker_kind"),
        "dispatches": len(dispatches),
        "dispatch_by_owner_area": count_field(dispatches, "owner_area"),
        "dispatch_by_mode": count_field(dispatches, "mode"),
        "dispatch_workorders": list_field_values(dispatches, "workorder_id"),
        "sample_workers": sample_items(workers),
    }


def approvals_summary(path: Path) -> dict[str, Any]:
    """Summarize approvals records."""
    if not path.exists():
        return {"present": False}
    payload = read_json(path)
    summary: dict[str, Any] = {
        "present": True,
        "top_level_keys": sorted(payload.keys()),
    }
    legacy = payload.get("legacy_readonly_revalidation")
    if isinstance(legacy, dict):
        paths = legacy.get("finding_paths")
        summary["legacy_readonly_revalidation"] = {
            "enabled": bool(legacy.get("enabled")),
            "finding_count": len(paths) if isinstance(paths, list) else 0,
            "finding_paths_sample": paths[:SAMPLE_LIMIT] if isinstance(paths, list) else [],
            "approved_at": legacy.get("approved_at"),
        }
    return summary


def read_excerpt(path: Path, *, limit: int = 4000) -> str:
    """Read a bounded text excerpt."""
    if not path.exists() or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")[:limit]


def imported_capabilities(
    queue: dict[str, Any],
    workorders: dict[str, Any],
    workers: dict[str, Any],
    approvals: dict[str, Any],
) -> list[str]:
    """Infer important capabilities from existing automation state."""
    capabilities: set[str] = set()
    queue_kinds = set(queue.get("by_kind", {}))
    queue_owners = set(queue.get("by_owner_area", {}))
    workorder_kinds = set(workorders.get("by_kind", {}))
    workorder_results = set(workorders.get("result_by_status", {}))
    if "discovery_scan" in queue_kinds or "discovery_scan" in workorder_kinds:
        capabilities.add("discovery")
    if "legacy_finding_import" in queue_kinds:
        capabilities.add("legacy_finding_revalidation")
    if "operator_approved_package" in queue_kinds or "approval_package" in workorder_kinds:
        capabilities.add("approval_packages")
    if "release" in queue_owners or "staging_deployed" in workorder_results:
        capabilities.add("release_lane")
    if "deploy" in queue_owners:
        capabilities.add("deploy_review")
    if workers.get("total", 0) > 0:
        capabilities.add("worker_registry")
    if workers.get("dispatches", 0) > 0:
        capabilities.add("worker_runner")
    if approvals.get("present"):
        capabilities.add("approval_state")
    if queue.get("needs_user_count", 0) > 0:
        capabilities.add("human_decision_inbox")
    if "safe_fix_candidate" in set(queue.get("by_result_status", {})) or "safe_fix_candidate" in workorder_results:
        capabilities.add("safe_fix_candidate")
    return sorted(capabilities)


def design_overlay(summary: dict[str, Any]) -> dict[str, Any]:
    """Return a compact overlay intended for config proposal refinement."""
    queue = summary.get("queue", {})
    workorders = summary.get("workorders", {})
    workers = summary.get("workers", {})
    approvals = summary.get("approvals", {})
    return {
        "imported_capabilities": summary["imported_capabilities"],
        "dominant_owner_areas": list(queue.get("by_owner_area", {}).keys())[:8],
        "dominant_worker_lanes": list(queue.get("by_worker_lane", {}).keys())[:8],
        "dominant_queue_statuses": list(queue.get("by_status", {}).keys())[:8],
        "dominant_result_statuses": list(workorders.get("result_by_status", {}).keys())[:8],
        "needs_user_count": queue.get("needs_user_count", 0),
        "active_count": queue.get("active_count", 0),
        "worker_count": workers.get("total", 0),
        "approval_keys": approvals.get("top_level_keys", []),
    }


def merge_import_into_design_proposal(root: Path, summary: dict[str, Any]) -> str | None:
    """Attach imported automation context to config.proposal.json when present."""
    proposal_path = generated_root(root) / "config.proposal.json"
    if not proposal_path.exists():
        return None
    proposal = read_json(proposal_path)
    proposal["existing_automation"] = design_overlay(summary)
    write_json(proposal_path, proposal)
    return str(proposal_path.relative_to(root))


def import_existing_automation(root: Path, existing_root: Path) -> dict[str, Any]:
    """Write a target-local summary of an existing automation control plane."""
    if not existing_root.exists() or not existing_root.is_dir():
        raise NotADirectoryError(f"existing automation root does not exist: {existing_root}")
    queue_records = read_jsonl(existing_root / "queue.jsonl")
    workorders, results = workorder_records(existing_root)
    registry_path = existing_root / "workers" / "registry.json"
    registry = read_json(registry_path) if registry_path.exists() else {}
    queue = queue_summary(queue_records)
    workorder_data = workorder_summary(workorders, results)
    workers = worker_summary(registry)
    approvals = approvals_summary(existing_root / "approvals.json")
    summary: dict[str, Any] = {
        "version": 1,
        "imported_at": now_iso(),
        "existing_root_name": existing_root.name,
        "has_control_plane": (existing_root / "CONTROL_PLANE.md").exists(),
        "queue_items": queue["total"],
        "workorder_files": count_json_files(existing_root / "workorders"),
        "worker_registry_present": (existing_root / "workers" / "registry.json").exists(),
        "control_plane_excerpt": read_excerpt(existing_root / "CONTROL_PLANE.md"),
        "queue": queue,
        "workorders": workorder_data,
        "workers": workers,
        "approvals": approvals,
    }
    summary["imported_capabilities"] = imported_capabilities(queue, workorder_data, workers, approvals)
    state_path = existing_root / "state.json"
    if state_path.exists():
        state = read_json(state_path)
        summary["state_keys"] = sorted(state.keys())
        summary["state_status"] = state.get("status")
    output_path = generated_root(root) / "existing_automation_import.json"
    write_json(output_path, summary)
    proposal_path = merge_import_into_design_proposal(root, summary)
    return {
        "status": "imported",
        "summary_path": str(output_path.relative_to(root)),
        "queue_items": summary["queue_items"],
        "workorder_files": summary["workorders"]["total"],
        "result_files": summary["workorders"]["result_files"],
        "imported_capabilities": summary["imported_capabilities"],
        "proposal_path": proposal_path,
    }
