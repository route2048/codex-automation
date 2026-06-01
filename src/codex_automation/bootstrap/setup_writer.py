"""Bootstrap writer for target-local automation state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.config import generate_config, load_config, write_config
from codex_automation.bootstrap.pack_generator import generate_pack
from codex_automation.control_plane.queue import append_queue_item
from codex_automation.control_plane.workers import ensure_worker_dirs
from codex_automation.control_plane.workorders import create_discovery_workorder
from codex_automation.json_io import write_json
from codex_automation.paths import (
    approval_packages_root,
    approvals_root,
    automation_root,
    generated_root,
    reports_root,
    results_root,
    state_path,
    worker_runs_root,
    workers_root,
    workorders_root,
)
from codex_automation.time import now_iso, stamp


def ensure_state_dirs(root: Path) -> None:
    """Create target-local automation directories."""
    for path in (
        automation_root(root),
        approvals_root(root),
        approval_packages_root(root),
        workorders_root(root),
        results_root(root),
        reports_root(root),
        generated_root(root),
        workers_root(root),
        worker_runs_root(root),
    ):
        path.mkdir(parents=True, exist_ok=True)
    ensure_worker_dirs(root)


def write_initial_state(root: Path, profile: str) -> None:
    """Write initial target-local state."""
    write_json(
        state_path(root),
        {
            "version": 1,
            "status": "initialized",
            "autonomy_profile": profile,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        },
    )


def write_control_plane_contract(root: Path, config: dict[str, Any], pack: dict[str, Any]) -> Path:
    """Write the target-local controller handoff prompt."""
    path = automation_root(root) / "CONTROL_PLANE.md"
    enabled_skills = ", ".join(config["skills"]["enabled"])
    test_commands = ", ".join(config["commands"]["test"])
    if test_commands == "":
        test_commands = "none detected"
    text = "\n".join(
        [
            "# codex-automation control plane",
            "",
            "You are the controller for this target repository.",
            "",
            "## Current Contract",
            "",
            f"- Project: `{config['project']['name']}`",
            f"- Repo kind: `{config['project']['repo_kind']}`",
            f"- Autonomy profile: `{config['autonomy']['profile']}`",
            f"- Enabled skills: {enabled_skills}",
            f"- Test commands: {test_commands}",
            f"- Generated pack: `{pack['summary_path']}`",
            f"- Generated lanes: `{pack['lanes_path']}`",
            f"- Generated policy: `{pack['policy_path']}`",
            f"- Config design prompt: `{pack['design_prompt_path']}`",
            "",
            "## First Loop",
            "",
            "1. Run one heartbeat with `codex-automation run-once <target> --progress-jsonl --operator-json --json`.",
            "2. Give the generated `.worker-prompt.md` to a worker agent.",
            "3. Optionally plan or start a detached Codex runner with `codex-automation dispatch-worker <target> --json`.",
            "4. Require the worker to write the exact result JSON path named in the workorder.",
            "5. Run another heartbeat to refresh runners and sync the result.",
            "6. Inspect `codex-automation approvals <target> --json` before treating any item as approved.",
            "7. After importing existing automation, use `plan-legacy`, `plan-release`, and `evaluate-parity`.",
            "8. Inspect `auto-commit <target> --dry-run --json` before enabling `run-once --allow-auto-commit`.",
            "",
            "## Boundaries",
            "",
            "- Do not edit target source files during bootstrap.",
            "- Do not push, deploy, delete, or run denied commands without approval.",
            "- Treat `config.yaml`, `queue.jsonl`, `workorders/`, `results/`, `workers/`, and `approvals/` as durable state.",
            "- Do not infer approval from silence, email, or generated summaries.",
            "- Distinguish live runner processes from planned/reusable worker records.",
            "",
        ]
    )
    path.write_text(text, encoding="utf-8")
    return path


def initialize_target(root: Path, *, profile: str, overwrite: bool) -> dict[str, Any]:
    """Initialize codex-automation state for a target repo."""
    ensure_state_dirs(root)
    config = generate_config(root, profile)
    write_config(root, config, overwrite=overwrite)
    write_initial_state(root, profile)
    pack = generate_pack(root, config)
    control_plane_path = write_control_plane_contract(root, config, pack)
    queue_item = create_discovery_workorder(root, config)
    append_queue_item(root, queue_item)
    return {
        "status": "initialized",
        "project": config["project"]["name"],
        "profile": profile,
        "workorder_id": queue_item["id"],
        "automation_root": str(automation_root(root).relative_to(root)),
        "control_plane_path": str(control_plane_path.relative_to(root)),
        "generated_pack": {
            "summary_path": pack["summary_path"],
            "design_prompt_path": pack["design_prompt_path"],
            "design_proposal_path": pack["design_proposal_path"],
            "lane_count": pack["lane_count"],
            "skill_paths": pack["skill_paths"],
        },
    }


def unique_state_backup_path(root: Path) -> Path:
    """Return a unique target-local state backup path."""
    candidate = automation_root(root) / f"state.backup-{stamp()}.json"
    if not candidate.exists():
        return candidate
    index = 1
    while True:
        indexed = automation_root(root) / f"{candidate.stem}-{index}.json"
        if not indexed.exists():
            return indexed
        index += 1


def update_target(root: Path) -> dict[str, Any]:
    """Update generated target-local automation artifacts without changing config."""
    ensure_state_dirs(root)
    config = load_config(root)
    backup_path = None
    current_state_path = state_path(root)
    if current_state_path.exists():
        backup_path = unique_state_backup_path(root)
        backup_path.write_text(current_state_path.read_text(encoding="utf-8"), encoding="utf-8")
    write_json(
        current_state_path,
        {
            "version": 1,
            "status": "updated",
            "autonomy_profile": config["autonomy"]["profile"],
            "updated_at": now_iso(),
            "state_backup_path": str(backup_path.relative_to(root)) if backup_path else None,
        },
    )
    pack = generate_pack(root, config)
    control_plane_path = write_control_plane_contract(root, config, pack)
    return {
        "status": "updated",
        "project": config["project"]["name"],
        "automation_root": str(automation_root(root).relative_to(root)),
        "control_plane_path": str(control_plane_path.relative_to(root)),
        "state_backup_path": str(backup_path.relative_to(root)) if backup_path else None,
        "generated_pack": {
            "summary_path": pack["summary_path"],
            "design_prompt_path": pack["design_prompt_path"],
            "design_proposal_path": pack["design_proposal_path"],
            "lane_count": pack["lane_count"],
            "skill_paths": pack["skill_paths"],
        },
    }
