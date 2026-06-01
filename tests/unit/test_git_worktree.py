"""Tests for Git worktree isolation."""

from __future__ import annotations

import subprocess
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.git.worktree import prepare_worktree


def git(root: Path, *args: str) -> None:
    """Run git in a test repository."""
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def test_prepare_worktree_creates_isolated_checkout(tmp_path: Path) -> None:
    """prepare_worktree creates and then reuses an automation worktree."""
    target = tmp_path / "repo"
    target.mkdir()
    git(target, "init")
    (target / "README.md").write_text("# repo\n", encoding="utf-8")
    git(target, "add", "README.md")
    subprocess.run(
        ["git", "-C", str(target), "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "init"],
        check=True,
        capture_output=True,
        text=True,
    )
    initialize_target(target, profile="observe", overwrite=False)

    created = prepare_worktree(target)
    reused = prepare_worktree(target)

    assert created["status"] == "created"
    assert reused["status"] == "exists"
    assert (target / created["path"] / "README.md").exists()
