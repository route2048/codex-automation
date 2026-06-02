#!/usr/bin/env python3
"""Delegate setup to the repository-level Rust CLI installer."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    """Run the repository setup script with pass-through arguments."""
    repo_root = Path(__file__).resolve().parents[3]
    args = sys.argv[1:] if argv is None else argv
    completed = subprocess.run([sys.executable, str(repo_root / "scripts" / "setup.py"), *args], check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
