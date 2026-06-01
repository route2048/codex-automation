"""Tests for legacy revalidation planning."""

from __future__ import annotations

import shutil
from pathlib import Path

from codex_automation.bootstrap.automation_importer import import_existing_automation
from codex_automation.bootstrap.setup_writer import initialize_target
from codex_automation.config import load_config
from codex_automation.control_plane.legacy import plan_legacy_revalidations
from codex_automation.control_plane.queue import read_queue


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def test_plan_legacy_revalidations_from_imported_approvals(tmp_path: Path) -> None:
    """Imported approved legacy findings become read-only revalidation workorders."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    existing = tmp_path / "existing-automation"
    existing.mkdir()
    (existing / "queue.jsonl").write_text("", encoding="utf-8")
    (existing / "workorders").mkdir()
    (existing / "approvals.json").write_text(
        '{"legacy_readonly_revalidation":{"enabled":true,"finding_paths":["reports/findings/one.md"]}}\n',
        encoding="utf-8",
    )
    import_existing_automation(target, existing)

    created = plan_legacy_revalidations(target, load_config(target), limit=1)
    queue = read_queue(target)

    assert len(created) == 1
    assert created[0]["kind"] == "legacy_revalidation"
    assert queue[-1]["kind"] == "legacy_revalidation"
    assert queue[-1]["status"] == "queued"
