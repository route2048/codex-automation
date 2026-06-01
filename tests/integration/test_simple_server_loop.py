"""Integration tests for the control-plane loop."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.control_plane.heartbeat import run_once
from codex_automation.control_plane.progress import ProgressRecorder
from codex_automation.control_plane.queue import read_queue
from codex_automation.control_plane.workers import load_worker_registry


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def copy_named_fixture(tmp_path: Path, name: str) -> Path:
    """Copy one named fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / name
    target = tmp_path / name
    shutil.copytree(source, target)
    return target


def test_run_once_creates_prompt_and_syncs_result(tmp_path: Path) -> None:
    """Heartbeat creates a worker prompt and then syncs a result."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="balanced", overwrite=False)

    first = run_once(target)
    queue = read_queue(target)
    item = queue[0]
    prompt_path = target / item["worker_prompt_path"]
    result_path = target / item["result_path"]

    assert first["action"] == "worker_prompt_created"
    assert item["status"] == "waiting_for_result"
    assert prompt_path.exists()
    assert first["worker_registry"]["by_status"] == {"waiting_for_result": 1}

    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "discovery_no_findings",
                "summary": "Fixture inspected successfully.",
                "next_action": "no_action",
            }
        ),
        encoding="utf-8",
    )

    second = run_once(target)
    queue_after_sync = read_queue(target)

    assert second["action"] == "worker_prompt_created"
    assert second["synced_results"][0]["workorder_id"] == item["id"]
    assert second["synced_results"][0]["status"] == "discovery_no_findings"
    assert second["synced_results"][0]["worker_status"] == "completed"
    assert queue_after_sync[0]["status"] == "completed"
    assert queue_after_sync[1]["kind"] == "test_run"
    assert queue_after_sync[1]["status"] == "waiting_for_result"
    assert load_worker_registry(target)["workers"][0]["status"] == "completed"


def test_safe_fix_candidate_creates_maintenance_when_balanced(tmp_path: Path) -> None:
    """Balanced autonomy turns safe fix candidates into maintenance work."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="balanced", overwrite=False)
    run_once(target)
    item = read_queue(target)[0]
    result_path = target / item["result_path"]
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "safe_fix_candidate",
                "summary": "Small safe fix is available.",
                "next_action": "fix_with_worker",
            }
        ),
        encoding="utf-8",
    )

    run_once(target)
    queue_after_sync = read_queue(target)

    assert queue_after_sync[0]["status"] == "reviewed"
    assert queue_after_sync[1]["kind"] == "code_maintenance"
    assert queue_after_sync[1]["status"] == "waiting_for_result"


def test_safe_fix_candidate_stops_when_observe(tmp_path: Path) -> None:
    """Observe autonomy turns safe fix candidates into approval packages."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    run_once(target)
    item = read_queue(target)[0]
    result_path = target / item["result_path"]
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "safe_fix_candidate",
                "summary": "Small safe fix is available.",
                "next_action": "ask_user",
            }
        ),
        encoding="utf-8",
    )

    payload = run_once(target)
    queue_after_sync = read_queue(target)

    assert payload["action"] == "worker_prompt_created"
    assert queue_after_sync[0]["status"] == "needs_user"
    assert queue_after_sync[1]["kind"] == "approval_package"
    assert queue_after_sync[1]["status"] == "needs_user"
    assert queue_after_sync[2]["kind"] == "repo_discovery"
    assert queue_after_sync[2]["discovery_round_index"] == 2
    assert payload["approval_summary"]["packages_by_status"] == {"needs_user": 1}


def test_result_sync_sanitizes_absolute_paths(tmp_path: Path) -> None:
    """Result sync rewrites target-local absolute paths and redacts unknown paths."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    run_once(target)
    item = read_queue(target)[0]
    result_path = target / item["result_path"]
    target_file = target / "src" / "simple_server" / "main.py"
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "discovery_findings",
                "summary": f"Found issue at {target_file} and /Users/someone/secret.txt",
                "next_action": "ask_user",
                "evidence": [f"file://{target_file}"],
            }
        ),
        encoding="utf-8",
    )

    run_once(target)
    workorder = json.loads((target / item["workorder_path"]).read_text(encoding="utf-8"))

    assert "./src/simple_server/main.py" in workorder["result"]["summary"]
    assert "/Users/someone" not in workorder["result"]["summary"]
    assert workorder["result"]["evidence"] == ["./src/simple_server/main.py"]


def test_result_only_completion_creates_worker_record(tmp_path: Path) -> None:
    """A valid result file can complete a workorder even before prompt dispatch."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    item = read_queue(target)[0]
    result_path = target / item["result_path"]
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "discovery_findings",
                "summary": "Result exists before runner reservation.",
                "next_action": "ask_user",
            }
        ),
        encoding="utf-8",
    )

    payload = run_once(target)
    registry = load_worker_registry(target)

    assert payload["action"] == "worker_prompt_created"
    assert payload["synced_results"][0]["worker_status"] == "result_only_completed"
    assert registry["workers"][0]["status"] == "result_only_completed"


def test_completed_same_day_discovery_allows_bounded_followup_round(tmp_path: Path) -> None:
    """A completed same-day discovery can produce an r2 discovery round."""
    target = copy_named_fixture(tmp_path, "docs-repo")
    initialize_target(target, profile="observe", overwrite=False)
    run_once(target)
    item = read_queue(target)[0]
    result_path = target / item["result_path"]
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": item["id"],
                "status": "discovery_no_findings",
                "summary": "Docs fixture inspected successfully.",
                "next_action": "no_action",
            }
        ),
        encoding="utf-8",
    )

    payload = run_once(target)
    queue = read_queue(target)

    assert payload["action"] == "worker_prompt_created"
    assert queue[1]["kind"] == "repo_discovery"
    assert queue[1]["discovery_round_index"] == 2
    assert queue[1]["status"] == "waiting_for_result"


def test_run_once_operator_view_includes_phase_timings(tmp_path: Path) -> None:
    """Operator JSON separates human message from machine-readable details."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)

    payload = run_once(target, operator_json=True, progress=ProgressRecorder())

    assert payload["operator_message"].startswith("simple-server:")
    assert payload["operator_inbox"]["queue_counts"] == {"waiting_for_result": 1}
    assert payload["phase_timings"]["phase_counts"]["control_step"] == 1
