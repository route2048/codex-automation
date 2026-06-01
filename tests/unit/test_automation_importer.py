"""Tests for existing automation import summaries."""

from __future__ import annotations

import shutil
from pathlib import Path

from codex_automation.bootstrap.automation_importer import import_existing_automation
from codex_automation.bootstrap.setup_writer import initialize_target


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def test_import_existing_automation_summary(tmp_path: Path) -> None:
    """Importer writes summary for an existing automation root."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)
    existing = tmp_path / "existing-automation"
    existing.mkdir()
    (existing / "CONTROL_PLANE.md").write_text("# control\n", encoding="utf-8")
    (existing / "queue.jsonl").write_text('{"id":"one"}\n', encoding="utf-8")
    (existing / "workorders").mkdir()
    (existing / "workorders" / "one.json").write_text('{"id":"one"}\n', encoding="utf-8")

    payload = import_existing_automation(target, existing)

    assert payload["status"] == "imported"
    assert payload["queue_items"] == 1
    assert payload["workorder_files"] == 1
    assert (target / payload["summary_path"]).exists()
