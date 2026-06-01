"""Workorder creation and prompt generation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.json_io import read_json, write_json
from codex_automation.paths import results_root, workorders_root
from codex_automation.time import now_iso, stamp


def discovery_workorder_id(project_name: str, *, round_index: int = 1) -> str:
    """Build a discovery workorder id."""
    suffix = "" if round_index <= 1 else f"-r{round_index}"
    return f"discovery-{stamp()}-{project_name}{suffix}"


def create_discovery_workorder(
    root: Path,
    config: dict[str, Any],
    *,
    round_index: int = 1,
    source_workorder_id: str | None = None,
) -> dict[str, Any]:
    """Create the initial read-only discovery workorder and queue item."""
    project_name = config["project"]["name"]
    workorder_id = discovery_workorder_id(project_name, round_index=round_index)
    workorder_path = workorders_root(root) / f"{workorder_id}.json"
    result_path = results_root(root) / f"{workorder_id}.result.json"
    created_at = now_iso()
    workorder = {
        "id": workorder_id,
        "kind": "repo_discovery",
        "title": f"Read-only discovery for {project_name}" if round_index <= 1 else f"Read-only discovery round {round_index} for {project_name}",
        "skill": "repo-discovery",
        "target_root": ".",
        "autonomy_profile": config["autonomy"]["profile"],
        "discovery_round_index": round_index,
        "instructions": [
            "Inspect the repository structure and tests.",
            "Do not edit source files.",
            "Write one result JSON to the exact result_path.",
        ],
        "result_path": str(result_path.relative_to(root)),
        "created_at": created_at,
    }
    queue_item = {
        "id": workorder_id,
        "kind": "repo_discovery",
        "status": "queued",
        "title": workorder["title"],
        "workorder_path": str(workorder_path.relative_to(root)),
        "result_path": str(result_path.relative_to(root)),
        "discovery_round_index": round_index,
        "created_at": created_at,
        "updated_at": created_at,
    }
    if source_workorder_id is not None:
        workorder["source_workorder_id"] = source_workorder_id
        queue_item["source_workorder_id"] = source_workorder_id
    write_json(workorder_path, workorder)
    return queue_item


def create_followup_workorder(
    root: Path,
    config: dict[str, Any],
    *,
    kind: str,
    title: str,
    skill: str,
    instructions: list[str],
    source_workorder_id: str,
) -> dict[str, Any]:
    """Create a follow-up workorder and queue item."""
    project_name = config["project"]["name"]
    workorder_id = f"{kind}-{stamp()}-{project_name}"
    workorder_path = workorders_root(root) / f"{workorder_id}.json"
    result_path = results_root(root) / f"{workorder_id}.result.json"
    created_at = now_iso()
    workorder = {
        "id": workorder_id,
        "kind": kind,
        "title": title,
        "skill": skill,
        "target_root": ".",
        "autonomy_profile": config["autonomy"]["profile"],
        "source_workorder_id": source_workorder_id,
        "instructions": instructions,
        "result_path": str(result_path.relative_to(root)),
        "created_at": created_at,
    }
    queue_item = {
        "id": workorder_id,
        "kind": kind,
        "status": "queued",
        "title": title,
        "source_workorder_id": source_workorder_id,
        "workorder_path": str(workorder_path.relative_to(root)),
        "result_path": str(result_path.relative_to(root)),
        "created_at": created_at,
        "updated_at": created_at,
    }
    write_json(workorder_path, workorder)
    return queue_item


def create_test_workorder(root: Path, config: dict[str, Any], *, source_workorder_id: str) -> dict[str, Any]:
    """Create a test-run follow-up workorder."""
    commands = config["commands"]["test"]
    command_text = ", ".join(commands) if commands else "No test command was detected; inspect and report."
    return create_followup_workorder(
        root,
        config,
        kind="test_run",
        title=f"Run target verification for {config['project']['name']}",
        skill="test-runner",
        source_workorder_id=source_workorder_id,
        instructions=[
            f"Run or inspect these commands: {command_text}",
            "Do not edit source files.",
            "Write one result JSON to the exact result_path.",
        ],
    )


def create_maintenance_workorder(root: Path, config: dict[str, Any], *, source_workorder_id: str) -> dict[str, Any]:
    """Create a small code-maintenance follow-up workorder."""
    return create_followup_workorder(
        root,
        config,
        kind="code_maintenance",
        title=f"Apply a small safe fix for {config['project']['name']}",
        skill="code-maintenance",
        source_workorder_id=source_workorder_id,
        instructions=[
            "Read the source workorder result before editing.",
            "Only make a small focused fix allowed by the autonomy profile.",
            "Run focused verification.",
            "Write one result JSON to the exact result_path.",
        ],
    )


def read_workorder(root: Path, relative_path: str) -> dict[str, Any]:
    """Read a workorder by target-relative path."""
    return read_json(root / relative_path)


def write_worker_prompt(root: Path, queue_item: dict[str, Any], workorder: dict[str, Any]) -> Path:
    """Write a worker prompt next to a workorder."""
    prompt_path = (root / queue_item["workorder_path"]).with_suffix(".worker-prompt.md")
    prompt = "\n".join(
        [
            "# Codex Automation Worker",
            "",
            f"Workorder: `{workorder['id']}`",
            f"Skill: `{workorder['skill']}`",
            f"Autonomy profile: `{workorder['autonomy_profile']}`",
            "",
            "## Task",
            workorder["title"],
            "",
            "## Instructions",
            "",
            *[f"- {line}" for line in workorder["instructions"]],
            "",
            "## Result Contract",
            "",
            f"Write JSON to `{workorder['result_path']}` with:",
            "",
            "```json",
            '{ "workorder_id": "' + workorder["id"] + '", "status": "discovery_no_findings", "summary": "...", "next_action": "no_action" }',
            "```",
            "",
        ]
    )
    prompt_path.write_text(prompt, encoding="utf-8")
    return prompt_path
