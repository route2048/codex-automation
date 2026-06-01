"""Approval package and human decision inbox helpers."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from codex_automation.control_plane.queue import append_queue_item, queue_has_item, read_queue
from codex_automation.json_io import read_json, write_json
from codex_automation.paths import approval_packages_root, approvals_path
from codex_automation.time import now_iso

APPROVALS_VERSION = 1


def ensure_approval_dirs(root: Path) -> None:
    """Create approval state directories."""
    approval_packages_root(root).mkdir(parents=True, exist_ok=True)


def empty_approvals() -> dict[str, Any]:
    """Return an empty approval ledger."""
    return {"version": APPROVALS_VERSION, "packages": [], "decisions": [], "updated_at": now_iso()}


def load_approvals(root: Path) -> dict[str, Any]:
    """Load the target-local approval ledger."""
    path = approvals_path(root)
    if not path.exists():
        return empty_approvals()
    payload = read_json(path)
    if not isinstance(payload.get("packages"), list):
        raise ValueError("approval ledger must contain packages list")
    if not isinstance(payload.get("decisions"), list):
        raise ValueError("approval ledger must contain decisions list")
    return payload


def save_approvals(root: Path, payload: dict[str, Any]) -> None:
    """Persist the target-local approval ledger."""
    ensure_approval_dirs(root)
    payload["version"] = APPROVALS_VERSION
    payload["updated_at"] = now_iso()
    write_json(approvals_path(root), payload)


def approval_package_id(source_workorder_id: str) -> str:
    """Return a deterministic package id for a source workorder."""
    digest = hashlib.sha256(source_workorder_id.encode("utf-8")).hexdigest()[:16]
    return f"approval-package-{digest}"


def existing_package(ledger: dict[str, Any], package_id: str) -> dict[str, Any] | None:
    """Find an approval package in a ledger."""
    for package in ledger["packages"]:
        if isinstance(package, dict) and package.get("id") == package_id:
            return package
    return None


def approval_queue_item(package: dict[str, Any]) -> dict[str, Any]:
    """Build a needs-user queue item for an approval package."""
    created_at = str(package["created_at"])
    return {
        "id": package["id"],
        "kind": "approval_package",
        "status": "needs_user",
        "title": package["title"],
        "source_workorder_id": package["source_workorder_id"],
        "package_path": package["package_path"],
        "created_at": created_at,
        "updated_at": created_at,
    }


def create_approval_package(
    root: Path,
    config: dict[str, Any],
    *,
    source_item: dict[str, Any],
    result: dict[str, Any],
    reason: str,
) -> dict[str, Any]:
    """Create or return an approval package for a result needing human input."""
    ensure_approval_dirs(root)
    source_workorder_id = str(source_item["id"])
    package_id = approval_package_id(source_workorder_id)
    ledger = load_approvals(root)
    existing = existing_package(ledger, package_id)
    if existing is not None:
        return {"created": False, "package": existing}
    created_at = now_iso()
    package_path = approval_packages_root(root) / f"{package_id}.json"
    package = {
        "id": package_id,
        "status": "needs_user",
        "title": f"Approval required for {source_item.get('title', source_workorder_id)}",
        "project": config["project"]["name"],
        "source_workorder_id": source_workorder_id,
        "source_queue_status": source_item.get("status"),
        "source_result_status": result.get("status"),
        "reason": reason,
        "question": "Approve this exact scoped follow-up, or leave it in the inbox for manual handling.",
        "scope": {
            "workorder_path": source_item.get("workorder_path"),
            "result_path": source_item.get("result_path"),
            "allowed_profile": config["autonomy"]["profile"],
            "approval_required_for": config["autonomy"]["approvals"]["require_for"],
        },
        "result_summary": result.get("summary"),
        "next_action": result.get("next_action"),
        "created_at": created_at,
        "updated_at": created_at,
        "package_path": str(package_path.relative_to(root)),
    }
    write_json(package_path, package)
    ledger["packages"].append(package)
    save_approvals(root, ledger)
    if not queue_has_item(root, kind="approval_package", source_workorder_id=source_workorder_id):
        append_queue_item(root, approval_queue_item(package))
    return {"created": True, "package": package}


def record_approval_decision(
    root: Path,
    *,
    package_id: str,
    decision: str,
    decided_by: str,
    message: str,
) -> dict[str, Any]:
    """Record an explicit operator decision for an approval package."""
    if decision not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")
    ledger = load_approvals(root)
    package = existing_package(ledger, package_id)
    if package is None:
        raise KeyError(f"approval package not found: {package_id}")
    decided_at = now_iso()
    package["status"] = decision
    package["decided_at"] = decided_at
    package["decided_by"] = decided_by
    package["decision_message"] = message
    decision_record = {
        "package_id": package_id,
        "decision": decision,
        "decided_by": decided_by,
        "message": message,
        "decided_at": decided_at,
    }
    ledger["decisions"].append(decision_record)
    package_path = root / package["package_path"]
    write_json(package_path, package)
    save_approvals(root, ledger)
    return decision_record


def approval_summary(root: Path) -> dict[str, Any]:
    """Return compact approval and inbox counts."""
    ledger = load_approvals(root)
    package_counts: dict[str, int] = {}
    for package in ledger["packages"]:
        if not isinstance(package, dict):
            continue
        status = str(package.get("status", "unknown"))
        package_counts[status] = package_counts.get(status, 0) + 1
    inbox_items = [item for item in read_queue(root) if item.get("status") == "needs_user"]
    return {
        "packages": len(ledger["packages"]),
        "packages_by_status": package_counts,
        "decisions": len(ledger["decisions"]),
        "needs_user_items": len(inbox_items),
        "approvals_path": str(approvals_path(root).relative_to(root)),
    }
