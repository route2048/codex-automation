"""Evaluate generated public-core parity against imported control-plane state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.json_io import read_json
from codex_automation.paths import generated_root


CAPABILITY_CHECKS: dict[str, dict[str, Any]] = {
    "discovery": {
        "required_lane_ids": {"repo-discovery"},
        "required_policy_terms": set(),
        "description": "Read-only discovery scans are represented.",
    },
    "safe_fix_candidate": {
        "required_lane_ids": {"code-maintenance"},
        "required_policy_terms": set(),
        "description": "Safe fix candidates can become maintenance work.",
    },
    "deploy_review": {
        "required_lane_ids": set(),
        "required_policy_terms": {"deploy"},
        "description": "Deploy-related review exists and deploy stays approval-gated.",
    },
    "approval_state": {
        "required_lane_ids": set(),
        "required_policy_terms": {"deploy", "push", "dependency_update", "security_sensitive"},
        "description": "Approval-sensitive operations are represented in policy.",
    },
    "human_decision_inbox": {
        "required_lane_ids": set(),
        "required_policy_terms": set(),
        "description": "Human decision backlog exists in imported state.",
    },
    "worker_registry": {
        "required_lane_ids": set(),
        "required_policy_terms": {"worker_registry"},
        "description": "The public core has target-local worker registry state.",
    },
    "worker_runner": {
        "required_lane_ids": set(),
        "required_policy_terms": {"prompt_runner", "codex_session_execution"},
        "description": "The public core has worker runner state and Codex session execution.",
    },
    "approval_packages": {
        "required_lane_ids": set(),
        "required_policy_terms": {"approval_packages"},
        "description": "The public core has target-local approval packages and an explicit decision ledger.",
    },
    "legacy_finding_revalidation": {
        "required_lane_ids": {"legacy-revalidation"},
        "required_policy_terms": {"legacy_finding_revalidation"},
        "description": "The public core can convert imported legacy findings into read-only revalidation workorders.",
    },
    "release_lane": {
        "required_lane_ids": {"release-staging"},
        "required_policy_terms": {"release_lane", "deploy"},
        "description": "The public core has an approval-gated staging release planning lane.",
    },
}

INTENTIONALLY_MISSING: dict[str, str] = {}


def generated_lane_ids(lanes_payload: dict[str, Any]) -> set[str]:
    """Return lane ids from lanes.json."""
    lanes = lanes_payload.get("lanes")
    if not isinstance(lanes, list):
        raise ValueError("generated lanes payload must contain lanes list")
    ids: set[str] = set()
    for lane in lanes:
        if not isinstance(lane, dict) or not isinstance(lane.get("id"), str):
            raise ValueError("each generated lane must contain string id")
        ids.add(lane["id"])
    return ids


def policy_terms(policy: dict[str, Any]) -> set[str]:
    """Return approval and risky path policy terms."""
    terms: set[str] = set()
    for key in ("approval_required_for", "risky_path_patterns", "denied_commands", "runtime_capabilities"):
        values = policy.get(key)
        if isinstance(values, list):
            terms.update(str(value) for value in values)
    return terms


def evaluate_capability(capability: str, lane_ids: set[str], terms: set[str]) -> dict[str, Any]:
    """Evaluate one imported capability against generated artifacts."""
    if capability in INTENTIONALLY_MISSING:
        return {
            "capability": capability,
            "status": "missing",
            "reason": INTENTIONALLY_MISSING[capability],
        }
    check = CAPABILITY_CHECKS.get(capability)
    if check is None:
        return {
            "capability": capability,
            "status": "unknown",
            "reason": "No public-core parity rule has been defined for this imported capability.",
        }
    missing_lanes = sorted(check["required_lane_ids"].difference(lane_ids))
    missing_policy_terms = sorted(check["required_policy_terms"].difference(terms))
    if missing_lanes or missing_policy_terms:
        return {
            "capability": capability,
            "status": "partial",
            "description": check["description"],
            "missing_lanes": missing_lanes,
            "missing_policy_terms": missing_policy_terms,
        }
    return {
        "capability": capability,
        "status": "covered",
        "description": check["description"],
    }


def parity_score(evaluations: list[dict[str, Any]]) -> float:
    """Return a simple covered/total score for known imported capabilities."""
    scored = [item for item in evaluations if item["status"] in {"covered", "partial", "missing"}]
    if not scored:
        return 1.0
    points = 0.0
    for item in scored:
        if item["status"] == "covered":
            points += 1.0
        elif item["status"] == "partial":
            points += 0.5
    return round(points / len(scored), 3)


def evaluate_parity(root: Path) -> dict[str, Any]:
    """Evaluate generated public-core artifacts against imported existing automation state."""
    import_path = generated_root(root) / "existing_automation_import.json"
    lanes_path = generated_root(root) / "lanes.json"
    policy_path = generated_root(root) / "policy.json"
    if not import_path.exists():
        raise FileNotFoundError(f"existing automation import not found: {import_path}")
    imported = read_json(import_path)
    lanes = read_json(lanes_path)
    policy = read_json(policy_path)
    imported_capabilities = imported.get("imported_capabilities")
    if not isinstance(imported_capabilities, list):
        raise ValueError("existing automation import missing imported_capabilities list")
    lane_ids = generated_lane_ids(lanes)
    terms = policy_terms(policy)
    evaluations = [evaluate_capability(str(capability), lane_ids, terms) for capability in imported_capabilities]
    gaps = [item for item in evaluations if item["status"] in {"missing", "partial", "unknown"}]
    return {
        "status": "evaluated",
        "score": parity_score(evaluations),
        "generated_lanes": sorted(lane_ids),
        "imported_capabilities": imported_capabilities,
        "covered": [item["capability"] for item in evaluations if item["status"] == "covered"],
        "gaps": gaps,
        "evaluations": evaluations,
    }
