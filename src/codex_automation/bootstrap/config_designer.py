"""Generate AI-facing config design prompts and deterministic proposals."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.json_io import write_json
from codex_automation.paths import generated_root
from codex_automation.time import now_iso


def design_proposal(scan: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic proposal that an AI agent can refine."""
    lanes = ["repo-discovery", "test-runner", "code-maintenance", "legacy-revalidation"]
    if scan["workflows"]:
        lanes.append("ci-review")
    if scan["workflows"] or "deploy" in scan["source_dirs"] or "infra" in scan["source_dirs"]:
        lanes.append("release-staging")
    return {
        "version": 1,
        "generated_at": now_iso(),
        "project": scan["name"],
        "repo_kind": scan["repo_kind"],
        "current_profile": config["autonomy"]["profile"],
        "recommended_initial_profile": "observe" if scan["repo_kind"] in {"product_monorepo", "monorepo"} else "balanced",
        "recommended_lanes": lanes,
        "risk_notes": [
            "Start with read-only discovery for large or product monorepos.",
            "Require approval for deploy, push, dependency, auth, payments, security, DB, and secret changes.",
            "Promote to balanced only after test commands and source/test boundaries validate.",
        ],
        "detected": {
            "markers": scan["markers"],
            "marker_paths": scan["marker_paths"],
            "languages": scan["languages"],
            "source_dirs": scan["source_dirs"],
            "test_dirs": scan["test_dirs"],
            "test_commands": scan["test_commands"],
            "workflows": scan["workflows"],
            "file_count": scan["file_count"],
        },
    }


def design_prompt(scan: dict[str, Any], config: dict[str, Any], proposal_path: str) -> str:
    """Render a prompt for an AI agent to refine target automation config."""
    return "\n".join(
        [
            "# Config Designer Prompt",
            "",
            "You are designing target-specific codex-automation config.",
            "",
            "## Inputs",
            "",
            f"- Project: `{scan['name']}`",
            f"- Repo kind: `{scan['repo_kind']}`",
            f"- Languages: `{', '.join(scan['languages']) or 'unknown'}`",
            f"- Current autonomy profile: `{config['autonomy']['profile']}`",
            f"- Deterministic proposal: `{proposal_path}`",
            "",
            "## Task",
            "",
            "1. Read target AGENTS/README excerpts if present.",
            "2. Refine lanes, skills, risky paths, and approval gates.",
            "3. Decide whether approval packages, legacy revalidation, release planning, and detached runners need target-specific constraints.",
            "4. Keep bootstrap read-only unless the user requested a stronger autonomy profile.",
            "5. Validate the final config against the schema before writing.",
            "",
            "## Output",
            "",
            "Write an updated config proposal or explain why the deterministic proposal is already sufficient.",
            "",
        ]
    )


def write_design_artifacts(root: Path, scan: dict[str, Any], config: dict[str, Any]) -> dict[str, str]:
    """Write design proposal and AI prompt artifacts."""
    proposal_path = generated_root(root) / "config.proposal.json"
    prompt_path = generated_root(root) / "CONFIG_DESIGN_PROMPT.md"
    proposal = design_proposal(scan, config)
    write_json(proposal_path, proposal)
    prompt_path.write_text(
        design_prompt(scan, config, str(proposal_path.relative_to(root))),
        encoding="utf-8",
    )
    return {
        "proposal_path": str(proposal_path.relative_to(root)),
        "prompt_path": str(prompt_path.relative_to(root)),
    }
