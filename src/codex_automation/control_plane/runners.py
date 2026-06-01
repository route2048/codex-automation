"""Codex CLI runner planning and detached execution state."""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
from pathlib import Path
from typing import Any

from codex_automation.control_plane.queue import read_queue, write_queue
from codex_automation.control_plane.workers import find_dispatch, load_worker_registry, save_worker_registry
from codex_automation.json_io import read_json, write_json
from codex_automation.paths import worker_runs_root
from codex_automation.time import now_iso, stamp

RUNNER_VERSION = 1


def prompt_sha256_16(prompt_path: Path) -> str:
    """Return a short hash for a worker prompt."""
    return hashlib.sha256(prompt_path.read_bytes()).hexdigest()[:16]


def codex_cli_command(
    root: Path,
    *,
    prompt_path: Path,
    sandbox: str,
    approval_policy: str,
    resume_session_id: str | None = None,
) -> list[str]:
    """Build a Codex CLI command without model overrides."""
    prompt = prompt_path.read_text(encoding="utf-8")
    command = ["codex", "-C", ".", "-s", sandbox, "-a", approval_policy, "--no-alt-screen"]
    if resume_session_id:
        command.extend(["resume", resume_session_id])
    command.append(prompt)
    return command


def process_is_running(pid: int) -> bool:
    """Return whether a local process id appears to still be alive."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def run_path_for_id(root: Path, run_id: str) -> Path:
    """Return the runner metadata path for a run id."""
    return worker_runs_root(root) / f"{run_id}.json"


def attach_runner_to_registry(root: Path, *, workorder_id: str, run_record: dict[str, Any]) -> None:
    """Attach runner metadata to the matching worker dispatch."""
    registry = load_worker_registry(root)
    worker, dispatch = find_dispatch(registry, workorder_id)
    if worker is None or dispatch is None:
        raise KeyError(f"worker dispatch not found for runner: {workorder_id}")
    now = now_iso()
    runner_status = str(run_record["runner_status"])
    dispatch["runner_run_id"] = run_record["runner_run_id"]
    dispatch["runner_run_path"] = run_record["runner_run_path"]
    dispatch["runner_log_path"] = run_record["runner_log_path"]
    dispatch["status"] = runner_status
    dispatch["runner_status"] = runner_status
    dispatch["runner_state"] = runner_status
    dispatch["updated_at"] = now
    if "runner_pid" in run_record:
        dispatch["runner_pid"] = run_record["runner_pid"]
    worker["status"] = "runner_started_without_session" if runner_status == "running" else runner_status
    worker["updated_at"] = now
    save_worker_registry(root, registry)


def start_codex_runner(
    root: Path,
    *,
    queue_item: dict[str, Any],
    sandbox: str,
    approval_policy: str,
    execute: bool,
) -> dict[str, Any]:
    """Plan or start a detached Codex CLI runner for a waiting queue item."""
    prompt_rel = queue_item.get("worker_prompt_path")
    if not isinstance(prompt_rel, str):
        raise ValueError("queue item has no worker_prompt_path; run heartbeat first")
    prompt_path = root / prompt_rel
    if not prompt_path.exists():
        raise FileNotFoundError(f"worker prompt does not exist: {prompt_path}")
    workorder_id = str(queue_item["id"])
    run_id = f"{stamp()}-{hashlib.sha256(workorder_id.encode('utf-8')).hexdigest()[:16]}"
    run_path = run_path_for_id(root, run_id)
    log_path = worker_runs_root(root) / f"{run_id}.log"
    command = codex_cli_command(root, prompt_path=prompt_path, sandbox=sandbox, approval_policy=approval_policy)
    prompt_hash = prompt_sha256_16(prompt_path)
    command_display = " ".join(command[:-1] + [f"<prompt sha256_16={prompt_hash}>"])
    created_at = now_iso()
    run_record: dict[str, Any] = {
        "version": RUNNER_VERSION,
        "runner_run_id": run_id,
        "runner_status": "planned",
        "runner_run_path": str(run_path.relative_to(root)),
        "runner_log_path": str(log_path.relative_to(root)),
        "workorder_id": workorder_id,
        "queue_item_id": queue_item["id"],
        "cwd": ".",
        "prompt_path": str(prompt_path.relative_to(root)),
        "prompt_sha256_16": prompt_hash,
        "result_path": queue_item["result_path"],
        "command": command_display,
        "command_argv_prefix": command[:-1],
        "command_display": command_display,
        "execute": execute,
        "created_at": created_at,
        "updated_at": created_at,
    }
    if execute:
        executable = shutil.which(command[0])
        if executable is None:
            raise FileNotFoundError("codex CLI executable was not found on PATH")
        worker_runs_root(root).mkdir(parents=True, exist_ok=True)
        log_handle = log_path.open("ab")
        process = subprocess.Popen(
            command,
            cwd=str(root),
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log_handle.close()
        run_record["runner_status"] = "running"
        run_record["runner_pid"] = process.pid
        run_record["started_at"] = now_iso()
    write_json(run_path, run_record)
    attach_runner_to_registry(root, workorder_id=workorder_id, run_record=run_record)
    return run_record


def waiting_queue_item(root: Path, workorder_id: str | None = None) -> dict[str, Any]:
    """Return a waiting queue item that can be run."""
    for item in read_queue(root):
        if workorder_id is not None and item.get("id") != workorder_id:
            continue
        if item.get("status") == "waiting_for_result" and item.get("worker_prompt_path"):
            return item
    raise KeyError("no waiting queue item with a worker prompt was found")


def dispatch_waiting_worker(
    root: Path,
    *,
    workorder_id: str | None,
    sandbox: str,
    approval_policy: str,
    execute: bool,
) -> dict[str, Any]:
    """Plan or start the next waiting worker."""
    item = waiting_queue_item(root, workorder_id)
    return start_codex_runner(root, queue_item=item, sandbox=sandbox, approval_policy=approval_policy, execute=execute)


def mark_queue_runner_lost(root: Path, workorder_id: str, summary: str) -> None:
    """Reflect a lost runner into queue state when no result was produced."""
    items = read_queue(root)
    changed = False
    now = now_iso()
    for item in items:
        if item.get("id") != workorder_id:
            continue
        if item.get("result_synced_at"):
            continue
        item["status"] = "failed"
        item["result_status"] = "runner_lost_before_result"
        item["result_summary"] = summary
        item["updated_at"] = now
        changed = True
    if changed:
        write_queue(root, items)


def refresh_runner_states(root: Path) -> dict[str, Any]:
    """Refresh detached runner states from PID and result-file evidence."""
    runs_root = worker_runs_root(root)
    if not runs_root.exists():
        return {"checked": 0, "updated": 0, "lost": 0, "completed_from_result": 0}
    checked = 0
    updated = 0
    lost = 0
    completed = 0
    registry = load_worker_registry(root)
    for run_path in sorted(runs_root.glob("*.json")):
        record = read_json(run_path)
        if record.get("runner_status") != "running":
            continue
        checked += 1
        pid = record.get("runner_pid")
        if not isinstance(pid, int):
            continue
        result_path = root / str(record["result_path"])
        if result_path.exists():
            record["runner_status"] = "completed"
            record["runner_completed_from"] = "workorder_result"
            record["runner_finished_at"] = now_iso()
            completed += 1
        elif not process_is_running(pid):
            record["runner_status"] = "runner_lost_before_result"
            record["runner_finished_at"] = now_iso()
            mark_queue_runner_lost(root, str(record["workorder_id"]), "Detached Codex runner exited before writing result JSON.")
            lost += 1
        else:
            continue
        record["updated_at"] = now_iso()
        write_json(run_path, record)
        worker, dispatch = find_dispatch(registry, str(record["workorder_id"]))
        if worker is not None and dispatch is not None:
            dispatch["status"] = record["runner_status"]
            dispatch["runner_status"] = record["runner_status"]
            dispatch["runner_state"] = record["runner_status"]
            dispatch["updated_at"] = now_iso()
            worker["status"] = record["runner_status"]
            worker["updated_at"] = now_iso()
        updated += 1
    if updated:
        save_worker_registry(root, registry)
    return {"checked": checked, "updated": updated, "lost": lost, "completed_from_result": completed}


def terminate_runner(pid: int) -> None:
    """Terminate a detached runner process group."""
    os.killpg(pid, signal.SIGTERM)
