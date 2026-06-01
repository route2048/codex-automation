#!/usr/bin/env python3
"""Update an existing codex-automation target state."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse update wrapper arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Target repository path")
    return parser.parse_args(argv)


def source_env() -> dict[str, str]:
    """Return an environment that can import the local source tree."""
    repo_root = Path(__file__).resolve().parents[3]
    src_path = str(repo_root / "src")
    env = os.environ.copy()
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src_path if current is None else f"{src_path}{os.pathsep}{current}"
    return env


def main(argv: list[str] | None = None) -> int:
    """Validate an existing target and print its status."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    env = source_env()
    subprocess.run([sys.executable, "-m", "codex_automation", "doctor"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "update", args.target, "--json"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "refresh-runners", args.target, "--json"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "status", args.target, "--json"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "approvals", args.target, "--json"], check=True, env=env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
