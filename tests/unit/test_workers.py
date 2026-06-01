"""Tests for worker registry helpers."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.control_plane.heartbeat import run_once
from codex_automation.control_plane.runners import dispatch_waiting_worker, terminate_runner
from codex_automation.control_plane.workers import worker_registry_summary


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def test_worker_registry_summary_after_dispatch(tmp_path: Path) -> None:
    """Heartbeat dispatch records one waiting worker."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)

    run_once(target)
    summary = worker_registry_summary(target)

    assert summary["workers"] == 1
    assert summary["by_status"] == {"waiting_for_result": 1}
    assert summary["dispatches_by_status"] == {"waiting_for_result": 1}


def test_dispatch_waiting_worker_plans_codex_runner(tmp_path: Path) -> None:
    """Runner planning writes run metadata without starting Codex."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    run_once(target)

    run_record = dispatch_waiting_worker(
        target,
        workorder_id=None,
        sandbox="read-only",
        approval_policy="never",
        execute=False,
    )
    summary = worker_registry_summary(target)

    assert run_record["runner_status"] == "planned"
    assert run_record["execute"] is False
    assert (target / run_record["runner_run_path"]).exists()
    assert summary["by_status"] == {"planned": 1}


def test_dispatch_waiting_worker_can_start_fake_codex_runner(tmp_path: Path, monkeypatch) -> None:
    """Execute mode starts a detached Codex-compatible process without model overrides."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    run_once(target)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_codex = bin_dir / "codex"
    fake_codex.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
    fake_codex.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    run_record = dispatch_waiting_worker(
        target,
        workorder_id=None,
        sandbox="read-only",
        approval_policy="never",
        execute=True,
    )

    try:
        assert run_record["runner_status"] == "running"
        assert isinstance(run_record["runner_pid"], int)
        assert "--no-alt-screen" in run_record["command_argv_prefix"]
        assert "model" not in " ".join(run_record["command_argv_prefix"])
    finally:
        terminate_runner(run_record["runner_pid"])
