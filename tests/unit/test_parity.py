"""Tests for parity evaluation."""

from __future__ import annotations

import shutil
from pathlib import Path

from codex_automation.bootstrap.automation_importer import import_existing_automation
from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.parity import evaluate_parity


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def test_evaluate_parity_covers_imported_control_plane_capabilities(tmp_path: Path) -> None:
    """Parity evaluator covers imported runner, approval, legacy, and release capabilities."""
    target = copy_fixture(tmp_path)
    (target / "deploy").mkdir()
    (target / "deploy" / "README.md").write_text("# deploy\n", encoding="utf-8")
    initialize_target(target, profile="observe", overwrite=False)
    existing = tmp_path / "existing-automation"
    existing.mkdir()
    (existing / "CONTROL_PLANE.md").write_text("# control\n", encoding="utf-8")
    (existing / "queue.jsonl").write_text(
        "\n".join(
            [
                '{"id":"one","kind":"discovery_scan","status":"needs_user","owner_area":"deploy","needs_user":true}',
                '{"id":"two","kind":"legacy_finding_import","status":"queued","owner_area":"docs"}',
                '{"id":"three","kind":"operator_approved_package","status":"queued","owner_area":"release"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (existing / "workorders").mkdir()
    (existing / "workorders" / "one.json").write_text(
        '{"id":"one","kind":"discovery_scan","owner_area":"deploy"}\n',
        encoding="utf-8",
    )
    (existing / "workorders" / "two.result.json").write_text(
        '{"workorder_id":"two","status":"staging_deployed","summary":"deployed","next_action":"no_action"}\n',
        encoding="utf-8",
    )
    (existing / "workers").mkdir()
    (existing / "workers" / "registry.json").write_text(
        '{"workers":[{"id":"w1","status":"running","owner_area":"deploy","worker_kind":"interactive_cli","dispatches":[{"workorder_id":"one","owner_area":"deploy","mode":"new"}]}]}\n',
        encoding="utf-8",
    )
    (existing / "approvals.json").write_text('{"legacy_readonly_revalidation":{"enabled":true,"finding_paths":[]}}\n')
    import_existing_automation(target, existing)

    payload = evaluate_parity(target)

    assert payload["status"] == "evaluated"
    assert "discovery" in payload["covered"]
    assert "worker_registry" in payload["covered"]
    assert "worker_runner" in payload["covered"]
    assert "approval_packages" in payload["covered"]
    assert "legacy_finding_revalidation" in payload["covered"]
    assert "release_lane" in payload["covered"]
    assert payload["gaps"] == []
    assert payload["score"] == 1.0
