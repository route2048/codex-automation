"""Git worktree isolation helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from codex_automation.paths import automation_root


DEFAULT_WORKTREE_BRANCH = "codex/automation"


def run_git(root: Path, args: list[str]) -> str:
    """Run git in a target repository and return stdout."""
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def is_git_repo(root: Path) -> bool:
    """Return whether root is inside a Git work tree."""
    try:
        return run_git(root, ["rev-parse", "--is-inside-work-tree"]) == "true"
    except subprocess.CalledProcessError:
        return False


def worktree_path(root: Path, name: str = "default") -> Path:
    """Return the automation worktree path."""
    return automation_root(root) / "worktrees" / name


def prepare_worktree(root: Path, *, branch: str = DEFAULT_WORKTREE_BRANCH, name: str = "default") -> dict[str, Any]:
    """Create or reuse an isolated Git worktree for automation workers."""
    if not is_git_repo(root):
        raise ValueError(f"target is not a Git repository: {root}")
    path = worktree_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        head = run_git(path, ["rev-parse", "--short", "HEAD"])
        return {
            "status": "exists",
            "branch": branch,
            "path": str(path.relative_to(root)),
            "head": head,
        }
    run_git(root, ["worktree", "add", "-B", branch, str(path), "HEAD"])
    head = run_git(path, ["rev-parse", "--short", "HEAD"])
    return {
        "status": "created",
        "branch": branch,
        "path": str(path.relative_to(root)),
        "head": head,
    }
