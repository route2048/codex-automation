"""Automation config generation and validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.bootstrap.project_scanner import scan_project
from codex_automation.json_io import read_json, write_json
from codex_automation.paths import config_path
from codex_automation.policy.autonomy import autonomy_policy

CONFIG_VERSION = 1
REQUIRED_TOP_LEVEL_KEYS = {"version", "project", "autonomy", "skills", "commands", "paths"}


def generate_config(root: Path, profile: str) -> dict[str, Any]:
    """Generate a target-specific automation config."""
    scan = scan_project(root)
    policy = autonomy_policy(profile)
    return {
        "version": CONFIG_VERSION,
        "project": {
            "name": scan["name"],
            "root": scan["root"],
            "markers": scan["markers"],
            "marker_paths": scan["marker_paths"],
            "languages": scan["languages"],
            "repo_kind": scan["repo_kind"],
            "workflows": scan["workflows"],
            "file_count": scan["file_count"],
        },
        "autonomy": policy,
        "control_loop": {
            "max_management_actions": 16,
            "max_worker_dispatches": 1,
            "max_discovery_dispatches": 1,
            "max_discovery_rounds_per_day": 2,
        },
        "skills": {
            "enabled": [
                "repo-discovery",
                "test-runner",
                "code-maintenance",
                "legacy-revalidation",
                "release-planning",
            ],
            "available": [
                "codex-automation-setup",
                "repo-discovery",
                "code-maintenance",
                "test-runner",
                "log-analysis",
                "legacy-revalidation",
                "release-planning",
                "deploy",
            ],
        },
        "commands": {
            "test": scan["test_commands"],
            "deny": ["docker compose up", "git push", "rm -rf", "terraform apply"],
        },
        "paths": {
            "automation": ".codex-automation",
            "source": scan["source_dirs"],
            "tests": scan["test_dirs"],
        },
    }


def validate_config(config: dict[str, Any]) -> None:
    """Validate the automation config structure."""
    missing = REQUIRED_TOP_LEVEL_KEYS.difference(config)
    if missing:
        raise ValueError(f"config missing required keys: {sorted(missing)}")
    if config["version"] != CONFIG_VERSION:
        raise ValueError(f"unsupported config version: {config['version']}")
    project = config["project"]
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        raise ValueError("config project.name must be a string")
    autonomy = config["autonomy"]
    if not isinstance(autonomy, dict) or not isinstance(autonomy.get("profile"), str):
        raise ValueError("config autonomy.profile must be a string")
    skills = config["skills"]
    if not isinstance(skills, dict) or not isinstance(skills.get("enabled"), list):
        raise ValueError("config skills.enabled must be a list")
    commands = config["commands"]
    if not isinstance(commands, dict) or not isinstance(commands.get("deny"), list):
        raise ValueError("config commands.deny must be a list")
    paths = config["paths"]
    if not isinstance(paths, dict) or paths.get("automation") != ".codex-automation":
        raise ValueError("config paths.automation must be .codex-automation")


def write_config(root: Path, config: dict[str, Any], *, overwrite: bool) -> None:
    """Write config.yaml using the strict JSON-compatible YAML subset."""
    path = config_path(root)
    if path.exists() and not overwrite:
        raise FileExistsError(f"automation config already exists: {path}")
    validate_config(config)
    write_json(path, config)


def load_config(root: Path) -> dict[str, Any]:
    """Load and validate a target automation config."""
    path = config_path(root)
    if not path.exists():
        raise FileNotFoundError(f"automation config does not exist: {path}")
    config = read_json(path)
    validate_config(config)
    return config
