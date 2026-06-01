"""Local target registry and legacy control-plane discovery."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def automation_repo_root() -> Path:
    """Return the codex-automation repository root."""
    return Path(__file__).resolve().parents[2]


def _relative(path: Path, root: Path) -> str:
    """Return a stable path relative to the automation repo when possible."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return os.path.relpath(path, root)


def _read_json(path: Path, default: Any) -> Any:
    """Read JSON if present, otherwise return a default value."""
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def _queue_count(path: Path) -> int:
    """Return the number of non-empty JSONL queue lines."""
    if not path.is_file():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _worker_count(path: Path) -> int:
    """Return worker registry size if available."""
    payload = _read_json(path, {"workers": []})
    workers = payload.get("workers", []) if isinstance(payload, dict) else []
    return len(workers) if isinstance(workers, list) else 0


def discover_legacy_targets(root: Path | None = None) -> list[dict[str, Any]]:
    """Discover app-local legacy control planes under apps/*."""
    repo = root or automation_repo_root()
    apps_root = repo / "apps"
    if not apps_root.is_dir():
        return []
    targets: list[dict[str, Any]] = []
    for app_root in sorted(path for path in apps_root.iterdir() if path.is_dir()):
        control_script = app_root / "control_plane.py"
        if not control_script.is_file():
            continue
        state = _read_json(app_root / "state.json", {})
        product_root = repo.parent / "apps" / app_root.name
        queue_items = _queue_count(app_root / "queue.jsonl")
        worker_count = _worker_count(app_root / "workers" / "registry.json")
        target = {
            "id": app_root.name,
            "kind": "legacy_app_control_plane",
            "control_root": _relative(app_root, repo),
            "control_script": _relative(control_script, repo),
            "control_contract": _relative(app_root / "CONTROL_PLANE.md", repo)
            if (app_root / "CONTROL_PLANE.md").is_file()
            else None,
            "product_root": _relative(product_root, repo) if product_root.exists() else None,
            "state_status": state.get("status", "unknown") if isinstance(state, dict) else "unknown",
            "queue_items": queue_items,
            "worker_records": worker_count,
            "setup_status": "active" if queue_items or worker_count or state else "configured",
            "recommended_status_command": f"python3 {control_script.relative_to(repo)} status --json",
            "recommended_heartbeat_command": (
                f"python3 {control_script.relative_to(repo)} run-once "
                "--progress-jsonl --operator-json --json"
            ),
        }
        targets.append(target)
    return targets


def load_registry(root: Path | None = None) -> dict[str, Any]:
    """Load optional public-core target registry config."""
    repo = root or automation_repo_root()
    registry_path = repo / "codex-automation.json"
    if not registry_path.is_file():
        return {"version": 1, "targets": []}
    payload = _read_json(registry_path, {"version": 1, "targets": []})
    if not isinstance(payload, dict):
        return {"version": 1, "targets": []}
    payload.setdefault("version", 1)
    payload.setdefault("targets", [])
    return payload


def targets_payload(root: Path | None = None) -> dict[str, Any]:
    """Return configured generic targets and discovered legacy targets."""
    repo = root or automation_repo_root()
    registry = load_registry(repo)
    legacy_targets = discover_legacy_targets(repo)
    generic_targets = registry.get("targets", []) if isinstance(registry.get("targets"), list) else []
    if legacy_targets:
        names = ", ".join(target["id"] for target in legacy_targets)
        message = (
            f"Existing legacy control-plane target(s) detected: {names}. "
            "Use their status command before adding another target."
        )
    elif generic_targets:
        names = ", ".join(str(target.get("id", "unknown")) for target in generic_targets)
        message = f"Generic codex-automation target(s) configured: {names}."
    else:
        message = "No targets are configured yet. Run the setup skill to register one."
    return {
        "status": "ok",
        "automation_repo": str(repo),
        "registry_path": str((repo / "codex-automation.json").relative_to(repo)),
        "targets": {
            "generic": generic_targets,
            "legacy": legacy_targets,
        },
        "operator_message": message,
        "next_prompt": "Ask whether the operator wants to add another target before initializing a new one.",
    }
