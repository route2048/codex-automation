"""Tests for release-lane planning."""

from __future__ import annotations

import subprocess
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.config import load_config
from codex_automation.control_plane.queue import read_queue
from codex_automation.control_plane.release import plan_release_workorder, release_candidate


def git(root: Path, *args: str) -> None:
    """Run a Git command in a temp repository."""
    subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)


def test_plan_release_workorder_when_develop_ahead_of_staging(tmp_path: Path) -> None:
    """Develop ahead of staging creates an approval-gated release planning item."""
    target = tmp_path / "release-target"
    target.mkdir()
    (target / "README.md").write_text("# release target\n", encoding="utf-8")
    (target / "deploy").mkdir()
    (target / "deploy" / "README.md").write_text("# deploy\n", encoding="utf-8")
    git(target, "init")
    git(target, "config", "user.email", "test@example.com")
    git(target, "config", "user.name", "Test User")
    git(target, "add", "README.md", "deploy")
    git(target, "commit", "-m", "initial")
    git(target, "branch", "-m", "develop")
    git(target, "branch", "staging")
    (target / "README.md").write_text("# release target\n\nchange\n", encoding="utf-8")
    git(target, "add", "README.md")
    git(target, "commit", "-m", "develop change")
    initialize_target(target, profile="observe", overwrite=False)

    candidate = release_candidate(target)
    created = plan_release_workorder(target, load_config(target))
    queue = read_queue(target)

    assert candidate is not None
    assert candidate["develop_ahead"] == 1
    assert created is not None
    assert queue[-1]["kind"] == "release_staging"
    assert queue[-1]["status"] == "queued"
