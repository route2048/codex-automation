"""Human-oriented operator summaries."""

from __future__ import annotations

from typing import Any


def operator_message(payload: dict[str, Any]) -> str:
    """Return a compact operator-facing message."""
    action = payload.get("action")
    project = payload.get("project", "target")
    counts = payload.get("counts", {})
    worker_truth = payload.get("worker_runtime_truth", {})
    if action == "idle":
        return f"{project}: control plane is idle. Queue counts: {counts}."
    if action == "worker_prompt_created":
        item = payload.get("item", {})
        return f"{project}: reserved one worker prompt for {item.get('id', 'unknown workorder')}."
    if action == "dispatch_batch":
        return f"{project}: reserved {len(payload.get('dispatched_items', []))} worker prompt(s)."
    if action == "multi_action":
        return f"{project}: completed {len(payload.get('actions', []))} control-plane action(s). Running processes: {worker_truth.get('running_worker_processes', 0)}."
    return f"{project}: completed action {action}. Queue counts: {counts}."


def attach_operator_view(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach operator-facing fields without dropping machine-readable details."""
    enriched = dict(payload)
    enriched["operator_message"] = operator_message(enriched)
    enriched["operator_inbox"] = {
        "needs_user_items": enriched.get("approval_summary", {}).get("needs_user_items", 0),
        "approval_packages": enriched.get("approval_summary", {}).get("packages_by_status", {}),
        "queue_counts": enriched.get("counts", {}),
    }
    return enriched
