"""Generate target-specific automation packs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from codex_automation.bootstrap.config_designer import write_design_artifacts
from codex_automation.bootstrap.project_scanner import scan_project
from codex_automation.json_io import write_json
from codex_automation.paths import generated_root, generated_skills_root
from codex_automation.time import now_iso


def slugify(value: str) -> str:
    """Return a filesystem-safe lowercase slug."""
    lowered = value.lower().strip()
    lowered = re.sub(r"[^a-z0-9]+", "-", lowered)
    return re.sub(r"-{2,}", "-", lowered).strip("-") or "target"


def lane_catalog(scan: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate lane definitions from a project scan."""
    lanes: list[dict[str, Any]] = [
        {
            "id": "repo-discovery",
            "skill": "repo-discovery",
            "mode": "read_only",
            "paths": scan["source_dirs"] + scan["test_dirs"] + scan["workflows"],
            "purpose": "Find maintenance issues and safe follow-up work.",
        },
        {
            "id": "test-runner",
            "skill": "test-runner",
            "mode": "read_only_command",
            "commands": scan["test_commands"],
            "purpose": "Run target-local verification commands.",
        },
    ]
    if scan["source_dirs"]:
        lanes.append(
            {
                "id": "code-maintenance",
                "skill": "code-maintenance",
                "mode": "edit_candidate",
                "paths": scan["source_dirs"] + scan["test_dirs"],
                "purpose": "Apply small approved fixes when autonomy allows edits.",
            }
        )
    if scan["workflows"]:
        lanes.append(
            {
                "id": "ci-review",
                "skill": "log-analysis",
                "mode": "read_only",
                "paths": scan["workflows"],
                "purpose": "Inspect CI workflow shape and identify validation gaps.",
            }
        )
    lanes.append(
        {
            "id": "legacy-revalidation",
            "skill": "legacy-revalidation",
            "mode": "read_only",
            "paths": scan["source_dirs"] + scan["test_dirs"] + scan["marker_paths"],
            "purpose": "Revalidate imported legacy findings when an approval or import record exists.",
        }
    )
    release_paths = scan["workflows"] + [path for path in ("deploy", "infra") if path in scan["source_dirs"]]
    if release_paths:
        lanes.append(
            {
                "id": "release-staging",
                "skill": "release-planning",
                "mode": "approval_gated",
                "paths": release_paths,
                "purpose": "Plan staging release work without production deploys or provider mutations.",
            }
        )
    return lanes


def generated_policy(scan: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Generate a target-specific policy overlay."""
    risky_paths = [path for path in ("deploy", ".github/workflows", "infra", "migrations") if (Path(path).parts)]
    return {
        "generated_at": now_iso(),
        "project": scan["name"],
        "repo_kind": scan["repo_kind"],
        "autonomy_profile": config["autonomy"]["profile"],
        "approval_required_for": config["autonomy"]["approvals"]["require_for"],
        "always_read_first": [
            marker for marker in scan["marker_paths"] if marker.endswith("AGENTS.md") or marker.endswith("README.md")
        ],
        "risky_path_patterns": risky_paths,
        "allowed_test_commands": scan["test_commands"],
        "denied_commands": config["commands"]["deny"],
        "runtime_capabilities": [
            "approval_packages",
            "codex_session_execution",
            "legacy_finding_revalidation",
            "release_lane",
            "worker_registry",
            "prompt_runner",
            "result_only_completion",
            "result_sanitization",
        ],
    }


def skill_body(skill_name: str, scan: dict[str, Any], mode: str) -> str:
    """Render a generated SKILL.md body."""
    source_dirs = ", ".join(scan["source_dirs"]) or "none detected"
    test_dirs = ", ".join(scan["test_dirs"]) or "none detected"
    commands = ", ".join(scan["test_commands"]) or "none detected"
    return "\n".join(
        [
            "---",
            f"name: {skill_name}",
            f"description: Generated {mode} skill for the {scan['name']} repository.",
            "---",
            "",
            f"# {skill_name}",
            "",
            f"Repository kind: `{scan['repo_kind']}`",
            f"Languages: `{', '.join(scan['languages']) or 'unknown'}`",
            f"Source dirs: `{source_dirs}`",
            f"Test dirs: `{test_dirs}`",
            f"Test commands: `{commands}`",
            "",
            "## Workflow",
            "",
            "1. Read target `AGENTS.md` and `README.md` when present.",
            "2. Stay within the workorder scope and write the exact result JSON path.",
            "3. Prefer precise evidence and small follow-up actions over broad rewrites.",
            "4. Do not push, deploy, or run denied commands.",
            "",
        ]
    )


def write_generated_skill(root: Path, skill_name: str, scan: dict[str, Any], mode: str) -> str:
    """Write one generated target skill."""
    skill_root = generated_skills_root(root) / skill_name
    skill_root.mkdir(parents=True, exist_ok=True)
    skill_path = skill_root / "SKILL.md"
    skill_path.write_text(skill_body(skill_name, scan, mode), encoding="utf-8")
    return str(skill_path.relative_to(root))


def summary_markdown(scan: dict[str, Any], config: dict[str, Any], lanes: list[dict[str, Any]]) -> str:
    """Render a generated pack summary."""
    lane_lines = [f"- `{lane['id']}`: {lane['purpose']}" for lane in lanes]
    marker_lines = [f"- `{marker}`" for marker in scan["marker_paths"]]
    if not marker_lines:
        marker_lines = ["- none detected"]
    return "\n".join(
        [
            "# Generated codex-automation pack",
            "",
            f"- Project: `{scan['name']}`",
            f"- Repo kind: `{scan['repo_kind']}`",
            f"- Autonomy profile: `{config['autonomy']['profile']}`",
            f"- Generated at: `{now_iso()}`",
            "",
            "## Markers",
            "",
            *marker_lines,
            "",
            "## Lanes",
            "",
            *lane_lines,
            "",
            "## Next Controller Step",
            "",
            "Run `codex-automation run-once <target> --json`, hand the generated worker prompt to a worker, optionally record a detached runner with `dispatch-worker`, then sync the result.",
            "",
        ]
    )


def generate_pack(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    """Generate target-specific skills, lanes, policy, and summary."""
    scan = scan_project(root)
    generated_root(root).mkdir(parents=True, exist_ok=True)
    generated_skills_root(root).mkdir(parents=True, exist_ok=True)
    lanes = lane_catalog(scan)
    policy = generated_policy(scan, config)
    skill_slug = slugify(scan["name"])
    skill_paths = [
        write_generated_skill(root, f"{skill_slug}-discovery", scan, "discovery"),
        write_generated_skill(root, f"{skill_slug}-maintenance", scan, "maintenance"),
    ]
    lanes_path = generated_root(root) / "lanes.json"
    policy_path = generated_root(root) / "policy.json"
    summary_path = generated_root(root) / "PACK_SUMMARY.md"
    write_json(lanes_path, {"version": 1, "lanes": lanes, "generated_at": now_iso()})
    write_json(policy_path, policy)
    summary_path.write_text(summary_markdown(scan, config, lanes), encoding="utf-8")
    design = write_design_artifacts(root, scan, config)
    return {
        "scan": scan,
        "lanes_path": str(lanes_path.relative_to(root)),
        "policy_path": str(policy_path.relative_to(root)),
        "summary_path": str(summary_path.relative_to(root)),
        "design_prompt_path": design["prompt_path"],
        "design_proposal_path": design["proposal_path"],
        "skill_paths": skill_paths,
        "lane_count": len(lanes),
    }
