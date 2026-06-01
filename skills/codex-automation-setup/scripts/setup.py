#!/usr/bin/env python3
"""Initialize codex-automation for a target repository."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse setup wrapper arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Target repository path or Git URL")
    parser.add_argument("--profile", default="balanced", help="Autonomy profile")
    parser.add_argument("--workspace", default="targets", help="Clone workspace for Git URL targets")
    parser.add_argument("--execute-worker", action="store_true", help="Start the detached Codex CLI worker after planning")
    parser.add_argument("--force-new-target", action="store_true", help="Continue even when existing targets are detected")
    return parser.parse_args(argv)


def source_env() -> dict[str, str]:
    """Return an environment that can import the local source tree."""
    repo_root = Path(__file__).resolve().parents[3]
    src_path = str(repo_root / "src")
    env = os.environ.copy()
    current = env.get("PYTHONPATH")
    env["PYTHONPATH"] = src_path if current is None else f"{src_path}{os.pathsep}{current}"
    return env


def is_git_url(value: str) -> bool:
    """Return whether a target string looks like a Git URL."""
    return value.startswith("git@") or "://" in value


def repo_dir_name(url: str) -> str:
    """Return a deterministic checkout directory name for a Git URL."""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.git$", "", name)


def prepare_target(target: str, workspace: str) -> Path:
    """Clone, pull, or resolve the target repository."""
    if not is_git_url(target):
        return Path(target).expanduser().resolve()
    checkout = Path(workspace).expanduser().resolve() / repo_dir_name(target)
    checkout.parent.mkdir(parents=True, exist_ok=True)
    if checkout.exists():
        if not (checkout / ".git").exists():
            raise NotADirectoryError(f"existing checkout is not a Git repository: {checkout}")
        subprocess.run(["git", "-C", str(checkout), "pull", "--ff-only"], check=True)
        return checkout
    subprocess.run(["git", "clone", target, str(checkout)], check=True)
    return checkout


def main(argv: list[str] | None = None) -> int:
    """Run init and one control-plane step for the target repository."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    env = source_env()
    target = prepare_target(args.target, args.workspace)
    subprocess.run([sys.executable, "-m", "codex_automation", "doctor"], check=True, env=env)
    targets = subprocess.run(
        [sys.executable, "-m", "codex_automation", "targets", "--json"],
        check=True,
        env=env,
        capture_output=True,
        text=True,
    )
    print(targets.stdout, end="")
    target_payload = json.loads(targets.stdout)
    legacy_targets = target_payload.get("targets", {}).get("legacy", [])
    if legacy_targets and not args.force_new_target:
        print(
            "Existing codex-automation target(s) were found. "
            "Confirm the operator wants another target, then rerun with --force-new-target."
        )
        return 0
    subprocess.run(
        [sys.executable, "-m", "codex_automation", "init", str(target), "--profile", args.profile],
        check=True,
        env=env,
    )
    subprocess.run(
        [sys.executable, "-m", "codex_automation", "run-once", str(target), "--json"],
        check=True,
        env=env,
    )
    dispatch_command = [sys.executable, "-m", "codex_automation", "dispatch-worker", str(target), "--json"]
    if args.execute_worker:
        dispatch_command.append("--execute")
    subprocess.run(dispatch_command, check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "workers", str(target), "--json"], check=True, env=env)
    subprocess.run([sys.executable, "-m", "codex_automation", "approvals", str(target), "--json"], check=True, env=env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
