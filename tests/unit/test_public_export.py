from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_public_export_uses_allowlist(tmp_path: Path) -> None:
    output = tmp_path / "export"
    completed = subprocess.run(
        [sys.executable, "scripts/build_public_export.py", "--output", str(output)],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(completed.stdout)

    assert payload["status"] == "exported"
    assert (output / "src" / "codex_automation").is_dir()
    assert (output / "skills" / "codex-automation-setup" / "SKILL.md").is_file()
    assert not (output / "apps").exists()
    assert not (output / ".worktrees").exists()
