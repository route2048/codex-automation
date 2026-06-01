#!/usr/bin/env python3
"""Run codex-automation setup doctor checks."""

from __future__ import annotations

import subprocess
import sys
import os
from pathlib import Path


def source_env() -> dict[str, str]:
    """Return an environment that can import the local source tree."""
    repo_root = Path(__file__).resolve().parents[3]
    src_path = str(repo_root / "src")
    env = os.environ.copy()
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src_path if current is None else f"{src_path}{os.pathsep}{current}"
    return env


def main() -> int:
    """Run the package doctor command from a checked-out source tree."""
    completed = subprocess.run(
        [sys.executable, "-m", "codex_automation", "doctor"],
        check=False,
        env=source_env(),
        text=True,
    )
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
