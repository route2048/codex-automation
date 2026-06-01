"""Tests for dirty worktree classification and auto-commit."""

from __future__ import annotations

import subprocess
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.config import load_config
from codex_automation.control_plane.dirty import auto_commit, dirty_status


def git(root: Path, *args: str) -> str:
    """Run git in a test repo."""
    completed = subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def init_target(tmp_path: Path, *, profile: str = "balanced") -> Path:
    """Create a small initialized Git target."""
    target = tmp_path / "dirty-target"
    target.mkdir()
    (target / "README.md").write_text("# dirty target\n", encoding="utf-8")
    git(target, "init")
    git(target, "config", "user.email", "test@example.com")
    git(target, "config", "user.name", "Test User")
    git(target, "add", "README.md")
    git(target, "commit", "-m", "initial")
    initialize_target(target, profile=profile, overwrite=False)
    return target


def test_env_key_mention_is_not_secret_blocker(tmp_path: Path) -> None:
    """Bare env key names are allowed, while real assignments stay blocked."""
    target = init_target(tmp_path)
    (target / "README.md").write_text("# dirty target\n\nSet OPENAI_API_KEY in your shell.\n", encoding="utf-8")

    status = dirty_status(target, load_config(target))

    assert status["committable"] is True
    assert status["blockers"] == []


def test_secret_assignment_blocks_auto_commit(tmp_path: Path) -> None:
    """Secret-looking assignments block autonomous commit."""
    target = init_target(tmp_path)
    secret_value = "sk-" + "real-looking"
    (target / "README.md").write_text("# dirty target\n\n" + "OPENAI_API_KEY" + "=" + secret_value + "\n", encoding="utf-8")

    status = dirty_status(target, load_config(target))

    assert status["committable"] is False
    assert status["blockers"][0]["reason"] == "secret_value_assignment"


def test_auto_commit_commits_dirty_files_when_profile_allows(tmp_path: Path) -> None:
    """Balanced profile can commit classified dirty source changes."""
    target = init_target(tmp_path)
    (target / "README.md").write_text("# dirty target\n\nUpdated by automation.\n", encoding="utf-8")

    result = auto_commit(target, load_config(target), dry_run=False)

    assert result["status"] == "committed"
    assert len(result["commits"]) == 1
    assert git(target, "status", "--short") == "?? .codex-automation/"
