"""Generic release-lane planning."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from codex_automation.control_plane.queue import append_queue_item, queue_has_item
from codex_automation.control_plane.workorders import create_followup_workorder


def git_text(root: Path, args: list[str]) -> str | None:
    """Return git output, or None when the target is not a compatible Git repo."""
    completed = subprocess.run(
        ["git", *args],
        cwd=str(root),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def branch_exists(root: Path, branch: str) -> bool:
    """Return whether a local branch exists."""
    return git_text(root, ["rev-parse", "--verify", "--quiet", branch]) is not None


def ahead_count(root: Path, left: str, right: str) -> int | None:
    """Return commit count for left..right."""
    output = git_text(root, ["rev-list", "--count", f"{left}..{right}"])
    if output is None:
        return None
    return int(output)


def release_candidate(root: Path) -> dict[str, Any] | None:
    """Return a staging release candidate when develop can advance staging."""
    if git_text(root, ["rev-parse", "--is-inside-work-tree"]) != "true":
        return None
    if not branch_exists(root, "develop") or not branch_exists(root, "staging"):
        return None
    develop_ahead = ahead_count(root, "staging", "develop")
    staging_ahead = ahead_count(root, "develop", "staging")
    if develop_ahead is None or staging_ahead is None:
        return None
    if develop_ahead <= 0 or staging_ahead > 0:
        return None
    source_sha = git_text(root, ["rev-parse", "develop"])
    staging_sha = git_text(root, ["rev-parse", "staging"])
    return {
        "target": "staging",
        "source_branch": "develop",
        "target_branch": "staging",
        "source_sha": source_sha,
        "target_sha": staging_sha,
        "develop_ahead": develop_ahead,
        "staging_ahead": staging_ahead,
        "fingerprint": f"staging:{source_sha}",
    }


def plan_release_workorder(root: Path, config: dict[str, Any]) -> dict[str, Any] | None:
    """Create one approval-gated staging release planning workorder if needed."""
    candidate = release_candidate(root)
    if candidate is None:
        return None
    source_id = candidate["fingerprint"]
    if queue_has_item(root, kind="release_staging", source_workorder_id=source_id):
        return None
    item = create_followup_workorder(
        root,
        config,
        kind="release_staging",
        title=f"Plan staging release for {config['project']['name']}",
        skill="release-planning",
        source_workorder_id=source_id,
        instructions=[
            "Read the target deploy/release contract before taking action.",
            "Do not deploy production.",
            "Do not run provider mutations unless this workorder has explicit approval.",
            "Inspect the develop..staging delta and write release readiness evidence.",
            "Write one result JSON to the exact result_path.",
        ],
    )
    item["release_candidate"] = candidate
    append_queue_item(root, item)
    return item


def release_summary(root: Path) -> dict[str, Any]:
    """Return a compact release-lane summary."""
    candidate = release_candidate(root)
    return {
        "has_candidate": candidate is not None,
        "candidate": candidate,
        "mode": "approval_gated",
    }
