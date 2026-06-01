from __future__ import annotations

import json
from pathlib import Path

from codex_automation.registry import targets_payload


def test_targets_payload_detects_legacy_app_control_plane(tmp_path: Path) -> None:
    app_root = tmp_path / "apps" / "demo"
    app_root.mkdir(parents=True)
    (app_root / "control_plane.py").write_text("print('demo')\n", encoding="utf-8")
    (app_root / "CONTROL_PLANE.md").write_text("# demo\n", encoding="utf-8")
    (app_root / "state.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    (app_root / "queue.jsonl").write_text('{"id":"one"}\n', encoding="utf-8")
    workers = app_root / "workers"
    workers.mkdir()
    (workers / "registry.json").write_text(json.dumps({"workers": [{"id": "w1"}]}), encoding="utf-8")

    payload = targets_payload(tmp_path)

    assert payload["status"] == "ok"
    assert payload["targets"]["generic"] == []
    assert payload["targets"]["legacy"][0]["id"] == "demo"
    assert payload["targets"]["legacy"][0]["setup_status"] == "active"
    assert "demo" in payload["operator_message"]
