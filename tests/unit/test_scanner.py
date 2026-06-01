"""Tests for target repository scanning and generated packs."""

from __future__ import annotations

import shutil
from pathlib import Path

from codex_automation.bootstrap.project_scanner import scan_project
from codex_automation.bootstrap.setup_writer import initialize_target


def copy_fixture(tmp_path: Path, name: str) -> Path:
    """Copy a named fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / name
    target = tmp_path / name
    shutil.copytree(source, target)
    return target


def test_scans_node_package(tmp_path: Path) -> None:
    """Scanner detects a TypeScript package and npm test command."""
    target = copy_fixture(tmp_path, "node-package")
    scan = scan_project(target)

    assert "typescript" in scan["languages"]
    assert scan["test_commands"] == ["npm test"]


def test_scans_monorepo_markers_and_workflows(tmp_path: Path) -> None:
    """Scanner detects monorepo shape and GitHub workflows."""
    target = copy_fixture(tmp_path, "monorepo-lite")
    payload = initialize_target(target, profile="observe", overwrite=False)

    assert payload["generated_pack"]["lane_count"] >= 3
    assert (target / ".codex-automation" / "generated" / "policy.json").exists()
    assert (target / ".codex-automation" / "generated" / "skills" / "monorepo-lite-discovery" / "SKILL.md").exists()
