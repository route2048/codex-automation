"""Path helpers for target-local automation state."""

from __future__ import annotations

from pathlib import Path

AUTOMATION_DIR = ".codex-automation"


def target_root(raw_target: str) -> Path:
    """Resolve and validate a target repository path."""
    root = Path(raw_target).expanduser().resolve()
    if not root.exists():
        raise FileNotFoundError(f"target repository does not exist: {raw_target}")
    if not root.is_dir():
        raise NotADirectoryError(f"target repository is not a directory: {raw_target}")
    return root


def automation_root(root: Path) -> Path:
    """Return the target-local automation root."""
    return root / AUTOMATION_DIR


def config_path(root: Path) -> Path:
    """Return the target-local config path."""
    return automation_root(root) / "config.yaml"


def state_path(root: Path) -> Path:
    """Return the target-local state path."""
    return automation_root(root) / "state.json"


def queue_path(root: Path) -> Path:
    """Return the target-local queue path."""
    return automation_root(root) / "queue.jsonl"


def workorders_root(root: Path) -> Path:
    """Return the target-local workorder directory."""
    return automation_root(root) / "workorders"


def results_root(root: Path) -> Path:
    """Return the target-local result directory."""
    return automation_root(root) / "results"


def approvals_root(root: Path) -> Path:
    """Return the target-local approval state directory."""
    return automation_root(root) / "approvals"


def approvals_path(root: Path) -> Path:
    """Return the target-local approval ledger path."""
    return approvals_root(root) / "approvals.json"


def approval_packages_root(root: Path) -> Path:
    """Return the target-local approval package directory."""
    return approvals_root(root) / "packages"


def reports_root(root: Path) -> Path:
    """Return the target-local reports directory."""
    return automation_root(root) / "reports"


def workers_root(root: Path) -> Path:
    """Return the target-local worker state directory."""
    return automation_root(root) / "workers"


def worker_registry_path(root: Path) -> Path:
    """Return the target-local worker registry path."""
    return workers_root(root) / "registry.json"


def worker_runs_root(root: Path) -> Path:
    """Return the target-local worker run artifact directory."""
    return workers_root(root) / "runs"


def generated_root(root: Path) -> Path:
    """Return the target-local generated pack directory."""
    return automation_root(root) / "generated"


def generated_skills_root(root: Path) -> Path:
    """Return the generated skills directory."""
    return generated_root(root) / "skills"
