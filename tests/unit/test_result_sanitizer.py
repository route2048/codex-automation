"""Tests for worker result sanitization."""

from __future__ import annotations

from pathlib import Path

from codex_automation.control_plane.result_sanitizer import sanitize_result


def test_sanitize_result_rewrites_known_target_paths(tmp_path: Path) -> None:
    """Known target-local absolute paths become target-relative text."""
    target = tmp_path / "repo"
    target.mkdir()
    payload = {
        "workorder_id": "one",
        "status": "failed",
        "summary": f"See {target / 'README.md'}",
        "next_action": "ask_user",
    }

    result = sanitize_result(target, payload)

    assert result["summary"] == "See ./README.md"


def test_sanitize_result_redacts_unknown_absolute_paths(tmp_path: Path) -> None:
    """Unknown absolute local paths are redacted."""
    target = tmp_path / "repo"
    target.mkdir()
    payload = {
        "workorder_id": "one",
        "status": "failed",
        "summary": "Saw /Users/alice/.ssh/id_rsa",
        "next_action": "ask_user",
    }

    result = sanitize_result(target, payload)

    assert result["summary"] == "Saw <absolute-path-redacted>"
