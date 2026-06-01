"""Unit tests for bootstrap config generation."""

from __future__ import annotations

import shutil
from pathlib import Path

from codex_automation.bootstrap.setup_writer import initialize_target, update_target
from codex_automation.config import load_config
from codex_automation.control_plane.queue import read_queue


def copy_fixture(tmp_path: Path) -> Path:
    """Copy the simple-server fixture into a temp target."""
    source = Path(__file__).resolve().parents[1] / "fixtures" / "simple-server"
    target = tmp_path / "simple-server"
    shutil.copytree(source, target)
    return target


def test_initialize_target_creates_config_and_workorder(tmp_path: Path) -> None:
    """Bootstrap creates config, queue, and a discovery workorder."""
    target = copy_fixture(tmp_path)
    payload = initialize_target(target, profile="balanced", overwrite=False)
    config = load_config(target)
    queue = read_queue(target)

    assert payload["status"] == "initialized"
    assert config["project"]["name"] == "simple-server"
    assert config["autonomy"]["profile"] == "balanced"
    assert queue[0]["status"] == "queued"
    assert (target / queue[0]["workorder_path"]).exists()
    assert (target / payload["control_plane_path"]).exists()
    assert payload["generated_pack"]["lane_count"] >= 2
    assert (target / payload["generated_pack"]["summary_path"]).exists()
    assert (target / payload["generated_pack"]["design_prompt_path"]).exists()
    assert (target / payload["generated_pack"]["design_proposal_path"]).exists()
    assert (target / ".codex-automation" / "generated" / "lanes.json").exists()


def test_update_target_preserves_config_and_backs_up_state(tmp_path: Path) -> None:
    """Update regenerates artifacts and writes a state backup."""
    target = copy_fixture(tmp_path)
    initialize_target(target, profile="observe", overwrite=False)

    payload = update_target(target)
    second_payload = update_target(target)

    assert payload["status"] == "updated"
    assert payload["state_backup_path"] is not None
    assert (target / payload["state_backup_path"]).exists()
    assert second_payload["state_backup_path"] != payload["state_backup_path"]
    assert (target / second_payload["state_backup_path"]).exists()
    assert (target / payload["generated_pack"]["design_prompt_path"]).exists()
