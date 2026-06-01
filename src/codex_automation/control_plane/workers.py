"""Worker registry and runner-state helpers."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from codex_automation.json_io import read_json, write_json
from codex_automation.paths import worker_registry_path, worker_runs_root, workers_root
from codex_automation.time import now_iso, stamp

WORKER_REGISTRY_VERSION = 1


def ensure_worker_dirs(root: Path) -> None:
    """Create worker state directories."""
    workers_root(root).mkdir(parents=True, exist_ok=True)
    worker_runs_root(root).mkdir(parents=True, exist_ok=True)


def empty_registry() -> dict[str, Any]:
    """Return an empty worker registry payload."""
    return {"version": WORKER_REGISTRY_VERSION, "workers": [], "updated_at": now_iso()}


def load_worker_registry(root: Path) -> dict[str, Any]:
    """Load the target-local worker registry."""
    path = worker_registry_path(root)
    if not path.exists():
        return empty_registry()
    registry = read_json(path)
    workers = registry.get("workers")
    if not isinstance(workers, list):
        raise ValueError("worker registry must contain workers list")
    return registry


def save_worker_registry(root: Path, registry: dict[str, Any]) -> None:
    """Persist the target-local worker registry."""
    registry["version"] = WORKER_REGISTRY_VERSION
    registry["updated_at"] = now_iso()
    write_json(worker_registry_path(root), registry)


def worker_id_for_workorder(workorder_id: str) -> str:
    """Return the deterministic worker id for a workorder."""
    return f"worker-{workorder_id}"


def find_worker(registry: dict[str, Any], worker_id: str) -> dict[str, Any] | None:
    """Find a worker by id in the registry."""
    for worker in registry["workers"]:
        if isinstance(worker, dict) and worker.get("id") == worker_id:
            return worker
    return None


def find_dispatch(registry: dict[str, Any], workorder_id: str) -> tuple[dict[str, Any], dict[str, Any]] | tuple[None, None]:
    """Find a worker dispatch by workorder id."""
    for worker in registry["workers"]:
        if not isinstance(worker, dict):
            continue
        dispatches = worker.get("dispatches")
        if not isinstance(dispatches, list):
            continue
        for dispatch in dispatches:
            if isinstance(dispatch, dict) and dispatch.get("workorder_id") == workorder_id:
                return worker, dispatch
    return None, None


def register_prompt_dispatch(
    root: Path,
    *,
    queue_item: dict[str, Any],
    workorder: dict[str, Any],
    prompt_path: Path,
) -> dict[str, Any]:
    """Register a prompt dispatch as a runner reservation."""
    ensure_worker_dirs(root)
    registry = load_worker_registry(root)
    workorder_id = str(workorder["id"])
    worker_id = worker_id_for_workorder(workorder_id)
    worker = find_worker(registry, worker_id)
    now = now_iso()
    if worker is None:
        worker = {
            "id": worker_id,
            "kind": "prompt_worker",
            "status": "waiting_for_result",
            "created_at": now,
            "updated_at": now,
            "last_workorder_id": workorder_id,
            "dispatches": [],
        }
        registry["workers"].append(worker)
    worker["status"] = "waiting_for_result"
    worker["updated_at"] = now
    worker["last_workorder_id"] = workorder_id
    dispatches = worker.get("dispatches")
    if not isinstance(dispatches, list):
        dispatches = []
        worker["dispatches"] = dispatches
    existing = [dispatch for dispatch in dispatches if isinstance(dispatch, dict) and dispatch.get("workorder_id") == workorder_id]
    if existing:
        dispatch = existing[0]
        dispatch["status"] = "waiting_for_result"
        dispatch["updated_at"] = now
    else:
        dispatch = {
            "id": f"run-{stamp()}-{workorder_id}",
            "status": "waiting_for_result",
            "runner_state": "runner_reserved",
            "workorder_id": workorder_id,
            "queue_item_id": queue_item["id"],
            "kind": queue_item["kind"],
            "skill": workorder.get("skill"),
            "prompt_path": str(prompt_path.relative_to(root)),
            "result_path": workorder["result_path"],
            "created_at": now,
            "updated_at": now,
        }
        dispatches.append(dispatch)
    save_worker_registry(root, registry)
    return dispatch


def mark_result_synced(root: Path, *, workorder_id: str, result_status: str) -> dict[str, Any]:
    """Mark the worker registry after syncing a result file."""
    ensure_worker_dirs(root)
    registry = load_worker_registry(root)
    worker, dispatch = find_dispatch(registry, workorder_id)
    now = now_iso()
    if worker is None or dispatch is None:
        worker = {
            "id": worker_id_for_workorder(workorder_id),
            "kind": "prompt_worker",
            "status": "result_only_completed",
            "created_at": now,
            "updated_at": now,
            "last_workorder_id": workorder_id,
            "dispatches": [
                {
                    "id": f"result-only-{stamp()}-{workorder_id}",
                    "status": "completed",
                    "runner_state": "result_only_completed",
                    "workorder_id": workorder_id,
                    "result_status": result_status,
                    "created_at": now,
                    "updated_at": now,
                    "completed_at": now,
                }
            ],
        }
        registry["workers"].append(worker)
    else:
        dispatch["status"] = "completed"
        dispatch["runner_state"] = "completed"
        dispatch["result_status"] = result_status
        dispatch["completed_at"] = now
        dispatch["updated_at"] = now
        worker["status"] = "completed"
        worker["updated_at"] = now
        worker["last_workorder_id"] = workorder_id
    save_worker_registry(root, registry)
    return {"workorder_id": workorder_id, "worker_status": worker["status"]}


def worker_registry_summary(root: Path) -> dict[str, Any]:
    """Return compact worker registry counts."""
    registry = load_worker_registry(root)
    counts: dict[str, int] = {}
    dispatch_counts: dict[str, int] = {}
    for worker in registry["workers"]:
        if not isinstance(worker, dict):
            continue
        status = str(worker.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
        dispatches = worker.get("dispatches")
        if not isinstance(dispatches, list):
            continue
        for dispatch in dispatches:
            if not isinstance(dispatch, dict):
                continue
            dispatch_status = str(dispatch.get("status", "unknown"))
            dispatch_counts[dispatch_status] = dispatch_counts.get(dispatch_status, 0) + 1
    return {
        "workers": len(registry["workers"]),
        "by_status": counts,
        "dispatches_by_status": dispatch_counts,
        "registry_path": str(worker_registry_path(root).relative_to(root)),
    }


def pid_is_running(pid: int) -> bool:
    """Return whether a process id appears alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def worker_runtime_truth_summary(root: Path) -> dict[str, int]:
    """Separate live runner processes from reusable or stale worker records."""
    registry = load_worker_registry(root)
    running_processes = 0
    stale_running_workers = 0
    reusable_worker_threads = 0
    waiting_workers = 0
    result_only_workers = 0
    needs_attention_workers = 0
    for worker in registry["workers"]:
        if not isinstance(worker, dict):
            continue
        status = str(worker.get("status", "unknown"))
        dispatches = worker.get("dispatches") if isinstance(worker.get("dispatches"), list) else []
        has_live_runner = False
        has_stale_runner = False
        for dispatch in dispatches:
            if not isinstance(dispatch, dict):
                continue
            if dispatch.get("runner_status") != "running":
                continue
            pid = dispatch.get("runner_pid")
            if isinstance(pid, int) and pid_is_running(pid):
                has_live_runner = True
            else:
                has_stale_runner = True
        if has_live_runner:
            running_processes += 1
        if has_stale_runner:
            stale_running_workers += 1
        if status in {"completed", "planned"}:
            reusable_worker_threads += 1
        if status in {"waiting_for_result", "runner_reserved", "runner_started_without_session"}:
            waiting_workers += 1
        if status == "result_only_completed":
            result_only_workers += 1
        if status in {"needs_user", "failed", "runner_lost_before_result"}:
            needs_attention_workers += 1
    return {
        "running_worker_processes": running_processes,
        "reusable_worker_threads": reusable_worker_threads,
        "stale_running_workers": stale_running_workers,
        "waiting_workers": waiting_workers,
        "result_only_workers": result_only_workers,
        "needs_attention_workers": needs_attention_workers,
    }
