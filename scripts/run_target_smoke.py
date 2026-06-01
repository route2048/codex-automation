#!/usr/bin/env python3
"""Run codex-automation smoke tests against fixture or external targets."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]


def run(argv: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a command and return the completed process."""
    env = dict(**os_environ_with_pythonpath())
    return subprocess.run(argv, cwd=str(cwd or REPO_ROOT), env=env, check=True, capture_output=True, text=True)


def os_environ_with_pythonpath() -> dict[str, str]:
    """Return environment values with local src importable."""
    import os

    env = os.environ.copy()
    src_path = str(REPO_ROOT / "src")
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src_path if current is None else f"{src_path}{os.pathsep}{current}"
    return env


def copy_fixture(name: str, workspace: Path) -> Path:
    """Copy a fixture target into a temp workspace."""
    source = REPO_ROOT / "tests" / "fixtures" / name
    if not source.exists():
        raise FileNotFoundError(f"fixture does not exist: {name}")
    target = workspace / name
    shutil.copytree(source, target)
    return target


def clone_external(entry: dict[str, Any], workspace: Path) -> Path:
    """Clone an external target from a manifest entry."""
    target = workspace / entry["name"]
    subprocess.run(["git", "clone", "--depth", "1", entry["git_url"], str(target)], check=True)
    commit = entry.get("commit")
    if commit and commit != "main":
        subprocess.run(["git", "-C", str(target), "fetch", "--depth", "1", "origin", commit], check=True)
        subprocess.run(["git", "-C", str(target), "checkout", "FETCH_HEAD"], check=True)
    return target


def smoke_target(target: Path, profile: str) -> dict[str, Any]:
    """Run init, one heartbeat, and status for a target."""
    init = run([sys.executable, "-m", "codex_automation", "init", str(target), "--profile", profile, "--json"])
    first = run([sys.executable, "-m", "codex_automation", "run-once", str(target), "--json"])
    runner = run([sys.executable, "-m", "codex_automation", "dispatch-worker", str(target), "--json"])
    status = run([sys.executable, "-m", "codex_automation", "status", str(target), "--json"])
    approvals = run([sys.executable, "-m", "codex_automation", "approvals", str(target), "--json"])
    return {
        "target": target.name,
        "init": json.loads(init.stdout),
        "run_once": json.loads(first.stdout),
        "dispatch_worker": json.loads(runner.stdout),
        "status": json.loads(status.stdout),
        "approvals": json.loads(approvals.stdout),
    }


def fixture_smokes(names: list[str], profile: str) -> list[dict[str, Any]]:
    """Run smoke tests for fixture targets."""
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="codex-automation-fixtures-") as raw_tmp:
        workspace = Path(raw_tmp)
        for name in names:
            results.append(smoke_target(copy_fixture(name, workspace), profile))
    return results


def external_smokes(manifest_path: Path) -> list[dict[str, Any]]:
    """Run smoke tests for external manifest targets."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="codex-automation-external-") as raw_tmp:
        workspace = Path(raw_tmp)
        for entry in manifest["targets"]:
            target = clone_external(entry, workspace)
            results.append(smoke_target(target, entry.get("profile", "observe")))
    return results


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="append", default=[], help="Fixture target name")
    parser.add_argument("--profile", default="observe", help="Fixture autonomy profile")
    parser.add_argument("--external-manifest", type=Path, help="External target manifest")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run target smoke tests and print JSON."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    results: list[dict[str, Any]] = []
    if args.fixture:
        results.extend(fixture_smokes(args.fixture, args.profile))
    if args.external_manifest:
        results.extend(external_smokes(args.external_manifest))
    print(json.dumps({"results": results}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
