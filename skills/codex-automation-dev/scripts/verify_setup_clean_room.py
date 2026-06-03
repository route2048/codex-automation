#!/usr/bin/env python3
"""Verify setup skill bootstrap from an empty app state, then reset and repeat."""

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


def run_command(argv: list[str], *, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """Run a command and return a JSON-friendly record."""
    completed = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    record: dict[str, Any] = {
        "argv": argv,
        "cwd": str(cwd),
        "returncode": completed.returncode,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
    }
    if completed.returncode != 0:
        raise RuntimeError(json.dumps(record, indent=2, sort_keys=True))
    return record


def run_json(argv: list[str], *, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """Run a JSON-producing command and parse stdout."""
    record = run_command(argv, cwd=cwd, env=env)
    try:
        return json.loads(str(record["stdout"]))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"command did not print JSON: {argv}\n{record['stdout']}") from exc


def resolve_repo(raw: str | None) -> Path:
    """Resolve the codex-automation source or public export checkout."""
    candidates: list[Path] = []
    if raw:
        candidates.append(Path(raw).expanduser())
    configured = os.environ.get("CODEX_AUTOMATION_REPO")
    if configured:
        candidates.append(Path(configured).expanduser())
    cwd = Path.cwd()
    candidates.extend([cwd, *cwd.parents])
    for candidate in candidates:
        resolved = candidate.resolve()
        if (resolved / "Cargo.toml").is_file() and (
            resolved / "crates" / "codex-automation-cli"
        ).is_dir():
            return resolved
    raise RuntimeError("codex-automation repo not found; pass --repo or set CODEX_AUTOMATION_REPO")


def copy_skill(repo: Path, codex_home: Path) -> Path:
    """Install the setup skill into a temporary CODEX_HOME."""
    source = repo / "skills" / "codex-automation-setup"
    destination = codex_home / "skills" / "codex-automation-setup"
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return destination


def install_binary(repo: Path, install_root: Path, cargo_target: Path) -> Path:
    """Install the CLI into a temporary bin directory."""
    run_command(
        [
            "cargo",
            "install",
            "--path",
            str(repo / "crates" / "codex-automation-cli"),
            "--locked",
            "--root",
            str(install_root),
        ],
        cwd=repo,
        env={**os.environ, "CARGO_TARGET_DIR": str(cargo_target)},
    )
    binary = install_root / "bin" / "codex-automation"
    if not binary.is_file():
        raise FileNotFoundError(f"installed binary missing: {binary}")
    return binary


def assert_status(payload: dict[str, Any], expected: str, label: str) -> None:
    """Assert a payload status value."""
    actual = payload.get("status")
    if actual != expected:
        raise AssertionError(f"{label} status is {actual!r}, expected {expected!r}")


def verify_cycle(
    *,
    repo: Path,
    binary: Path,
    temp_root: Path,
    fixture: Path,
    cycle: int,
    target_id: str,
    profile: str,
) -> dict[str, Any]:
    """Run one setup -> observe -> reset cycle."""
    cycle_root = temp_root / f"cycle-{cycle}"
    app_home = cycle_root / "state"
    codex_home = cycle_root / "codex-home"
    control = cycle_root / "control" / "codex-automation"
    clones = cycle_root / "targets"
    target = cycle_root / "fixture-target"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(fixture, target)
    setup_skill = copy_skill(repo, codex_home)
    env = {
        **os.environ,
        "PATH": f"{binary.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "CODEX_AUTOMATION_BIN": str(binary),
        "CODEX_AUTOMATION_HOME": str(app_home),
        "CODEX_AUTOMATION_REPO": str(repo),
        "CODEX_HOME": str(codex_home),
    }

    initial_reset = run_json(
        [
            str(binary),
            "state",
            "reset",
            "--yes",
            "--workspace",
            str(control),
            "--include-workspace",
            "--json",
        ],
        cwd=cycle_root,
        env=env,
    )
    assert_status(initial_reset, "reset", "initial reset")

    setup = run_json(
        [
            sys.executable,
            str(setup_skill / "scripts" / "setup.py"),
            str(target),
            "--workspace",
            str(control),
            "--clone-dir",
            str(clones),
            "--target-id",
            target_id,
            "--profile",
            profile,
        ],
        cwd=cycle_root,
        env=env,
    )
    assert_status(setup, "ready_for_handoff", "setup")

    paths = run_json(
        [str(binary), "paths", "--workspace", str(control), "--json"],
        cwd=cycle_root,
        env=env,
    )
    assert_status(paths, "ok", "paths")
    target_status = run_json(
        [str(binary), "target", "status", target_id, "--json"],
        cwd=cycle_root,
        env=env,
    )
    assert_status(target_status, "ok", "target status")
    heartbeat = run_json(
        [str(binary), "heartbeat", "run", target_id, "--dry-run", "--json"],
        cwd=cycle_root,
        env=env,
    )
    assert_status(heartbeat, "ok", "heartbeat")

    if not (control / "codex-automation.toml").is_file():
        raise AssertionError("control workspace config was not created")
    if not (app_home / "codex-automation.sqlite").is_file():
        raise AssertionError("app database was not created")
    if (target / ".codex-automation").exists():
        raise AssertionError("target repo was modified with .codex-automation")
    runner_packages = len(setup.get("heartbeat", {}).get("dispatched", [])) + len(
        heartbeat.get("dispatched", [])
    )
    if runner_packages < 1:
        raise AssertionError("setup/heartbeat did not produce a runner package")

    final_reset = run_json(
        [
            str(binary),
            "state",
            "reset",
            "--yes",
            "--workspace",
            str(control),
            "--include-workspace",
            "--json",
        ],
        cwd=cycle_root,
        env=env,
    )
    assert_status(final_reset, "reset", "final reset")
    if app_home.exists():
        raise AssertionError("app state still exists after reset")
    if control.exists():
        raise AssertionError("control workspace still exists after reset")
    if not target.exists():
        raise AssertionError("target repo was deleted by reset")

    return {
        "cycle": cycle,
        "setup": setup["status"],
        "paths": paths["status"],
        "target_status": target_status["status"],
        "heartbeat": heartbeat["status"],
        "initial_reset": initial_reset["status"],
        "final_reset": final_reset["status"],
        "control_workspace_removed": not control.exists(),
        "app_state_removed": not app_home.exists(),
        "target_clean": not (target / ".codex-automation").exists(),
        "runner_packages": runner_packages,
    }


def verify(args: argparse.Namespace) -> dict[str, Any]:
    """Run clean-room setup verification."""
    repo = resolve_repo(args.repo)
    fixture = Path(args.fixture)
    if not fixture.is_absolute():
        fixture = repo / fixture
    if not fixture.is_dir():
        raise NotADirectoryError(f"fixture target does not exist: {fixture}")

    temp_context = tempfile.TemporaryDirectory(prefix="codex-automation-setup-loop-")
    temp_root = Path(temp_context.name)
    if args.keep_temp:
        temp_context.cleanup()
        temp_root.mkdir(parents=True, exist_ok=True)
        cleanup = None
    else:
        cleanup = temp_context

    install_root = temp_root / "install"
    cargo_target = temp_root / "cargo-target"
    binary = install_binary(repo, install_root, cargo_target)
    cycles = [
        verify_cycle(
            repo=repo,
            binary=binary,
            temp_root=temp_root,
            fixture=fixture.resolve(),
            cycle=index,
            target_id=args.target_id,
            profile=args.profile,
        )
        for index in range(1, args.cycles + 1)
    ]
    payload = {
        "status": "ok",
        "repo": str(repo),
        "fixture": str(fixture.resolve()),
        "cycles": cycles,
        "temp_root": str(temp_root),
        "temp_kept": args.keep_temp,
        "installed_binary": str(binary),
    }
    if cleanup is not None:
        cleanup.cleanup()
    return payload


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="codex-automation source or public export checkout")
    parser.add_argument("--fixture", default="tests/fixtures/node-package", help="Fixture target path relative to repo")
    parser.add_argument("--target-id", default="clean-node", help="Temporary target id")
    parser.add_argument("--profile", default="observe", choices=["observe", "suggest", "balanced", "aggressive", "release"])
    parser.add_argument("--cycles", type=int, default=2, help="Number of setup/reset cycles to run")
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary files for inspection")
    parser.add_argument("--json", action="store_true", help="Print JSON output")
    return parser.parse_args()


def main() -> int:
    """Run the verifier."""
    args = parse_args()
    if args.cycles < 1:
        raise ValueError("--cycles must be at least 1")
    print(json.dumps(verify(args), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
