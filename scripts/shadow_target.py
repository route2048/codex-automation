#!/usr/bin/env python3
"""Run codex-automation against a shadow copy of a local target repository."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXCLUDES = {
    ".codex-automation",
    ".git",
    ".mypy_cache",
    ".next",
    ".pytest_cache",
    ".runtime",
    ".ruff_cache",
    ".turbo",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
}


def source_env() -> dict[str, str]:
    """Return an environment that can import local sources."""
    env = os.environ.copy()
    src = str(REPO_ROOT / "src")
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src if current is None else f"{src}{os.pathsep}{current}"
    return env


def ignore_names(_: str, names: list[str]) -> set[str]:
    """Ignore generated and dependency directories during shadow copy."""
    return {name for name in names if name in DEFAULT_EXCLUDES}


def run_json(argv: list[str], *, env: dict[str, str]) -> dict[str, Any]:
    """Run a command that prints JSON."""
    completed = subprocess.run(argv, check=True, capture_output=True, text=True, env=env)
    return json.loads(completed.stdout)


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="Local target repository to copy")
    parser.add_argument("--profile", default="observe", help="Autonomy profile")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Copy a target repo to temp space and run init plus one heartbeat."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    source = args.target.expanduser().resolve()
    if not source.exists() or not source.is_dir():
        raise NotADirectoryError(f"target is not a directory: {source}")
    with tempfile.TemporaryDirectory(prefix="codex-automation-shadow-") as raw_tmp:
        shadow = Path(raw_tmp) / f"{source.name}-shadow"
        shutil.copytree(source, shadow, ignore=ignore_names)
        env = source_env()
        init = run_json(
            [sys.executable, "-m", "codex_automation", "init", str(shadow), "--profile", args.profile, "--json"],
            env=env,
        )
        first = run_json([sys.executable, "-m", "codex_automation", "run-once", str(shadow), "--json"], env=env)
        runner = run_json([sys.executable, "-m", "codex_automation", "dispatch-worker", str(shadow), "--json"], env=env)
        status = run_json([sys.executable, "-m", "codex_automation", "status", str(shadow), "--json"], env=env)
        print(
            json.dumps(
                {
                    "source": str(source),
                    "shadow_name": shadow.name,
                    "init": init,
                    "run_once": first,
                    "dispatch_worker": runner,
                    "status": status,
                },
                indent=2,
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
