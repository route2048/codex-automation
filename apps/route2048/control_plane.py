#!/usr/bin/env python3
"""Small validators for the route2048 automation control plane."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


CONTROL_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = CONTROL_ROOT.parents[2]
AUTOMATION_ROOT = CONTROL_ROOT.parents[1]
PRODUCT_ROOT = AUTOMATION_ROOT / ".worktrees" / "route2048"
CANONICAL_PRODUCT_ROOT = WORKSPACE_ROOT / "apps" / "route2048"
STATE_PATH = CONTROL_ROOT / "state.json"
QUEUE_PATH = CONTROL_ROOT / "queue.jsonl"
WORKERS_PATH = CONTROL_ROOT / "workers" / "registry.json"
LEGACY_FINDINGS_ROOT = PRODUCT_ROOT / "reports" / "autonomous-audit" / "findings"
LEGACY_STATUS_ORDER = ("open", "done", "accepted", "rejected")
IMPORT_BUCKET_ORDER = (
    "approval_needed",
    "worker_revalidate_low",
    "worker_revalidate_medium",
    "worker_revalidate_other",
    "legacy_done_superseded",
)
APPROVAL_OWNER_TERMS = {
    "auth",
    "security",
    "payments",
    "payment",
    "billing",
    "deploy",
}
APPROVAL_TEXT_TERMS = (
    "auth",
    "security",
    "payment",
    "billing",
    "deploy",
    "provider",
    "provider state",
    "db schema",
    "migration",
    "secret",
    "dependency update",
    "dependency",
    "destructive",
    "broad refactor",
    "cross-service",
    "ambiguous",
    "user experience",
    "fly",
)
SERVICE_OWNER_AREAS = {
    "auth",
    "client",
    "deploy",
    "docs",
    "git",
    "main",
    "ops",
    "payments",
    "runtime",
    "security",
}


def read_json(path: Path) -> Any:
    """Read a JSON file."""

    return json.loads(path.read_text(encoding="utf-8"))


def read_queue() -> list[dict[str, Any]]:
    """Read queue items from JSON Lines."""

    items: list[dict[str, Any]] = []
    if not QUEUE_PATH.exists():
        return items
    for line_number, line in enumerate(QUEUE_PATH.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"invalid queue json on line {line_number}: {exc}") from exc
        if not isinstance(item, dict):
            raise SystemExit(f"queue line {line_number} must be a JSON object")
        items.append(item)
    return items


def clean_metadata_value(value: str) -> str:
    """Normalize a Markdown metadata value."""

    return value.strip().strip("`").strip()


def split_metadata_values(value: str) -> list[str]:
    """Split comma-separated Markdown metadata into lowercase values."""

    return [
        clean_metadata_value(part).lower()
        for part in value.replace("`", "").split(",")
        if clean_metadata_value(part)
    ]


def parse_finding(path: Path, legacy_status: str) -> dict[str, Any]:
    """Extract compact metadata from a legacy finding Markdown file."""

    metadata = {
        "title": "",
        "category": "",
        "priority": "",
        "severity": "",
        "confidence": "",
        "effort": "",
        "owner_area": "",
        "status": "",
    }
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# Finding:"):
            metadata["title"] = line.removeprefix("# Finding:").strip()
        elif line.startswith("- Category:"):
            metadata["category"] = line.removeprefix("- Category:").strip()
        elif line.startswith("- Priority:"):
            metadata["priority"] = line.removeprefix("- Priority:").strip()
        elif line.startswith("- Severity:"):
            metadata["severity"] = line.removeprefix("- Severity:").strip()
        elif line.startswith("- Confidence:"):
            metadata["confidence"] = line.removeprefix("- Confidence:").strip()
        elif line.startswith("- Effort:"):
            metadata["effort"] = line.removeprefix("- Effort:").strip()
        elif line.startswith("- Owner area:"):
            metadata["owner_area"] = line.removeprefix("- Owner area:").strip()
        elif line.startswith("- Status:"):
            metadata["status"] = line.removeprefix("- Status:").strip()

    relative_path = path.relative_to(WORKSPACE_ROOT)
    missing_fields = [
        field
        for field in ("title", "category", "priority", "severity", "effort", "owner_area")
        if not clean_metadata_value(metadata[field])
    ]
    if missing_fields:
        raise SystemExit(f"{relative_path} missing required finding metadata: {', '.join(missing_fields)}")

    stem = path.stem
    return {
        "legacy_status": legacy_status,
        "source_path": str(relative_path),
        "filename": path.name,
        "stem": stem,
        "title": metadata["title"],
        "category": metadata["category"],
        "categories": split_metadata_values(metadata["category"]),
        "priority": clean_metadata_value(metadata["priority"]),
        "severity": clean_metadata_value(metadata["severity"]).lower(),
        "confidence": clean_metadata_value(metadata["confidence"]).lower(),
        "effort": clean_metadata_value(metadata["effort"]).lower(),
        "owner_area": metadata["owner_area"],
        "owner_areas": split_metadata_values(metadata["owner_area"]),
        "inline_status": clean_metadata_value(metadata["status"]).lower(),
    }


def read_legacy_findings() -> list[dict[str, Any]]:
    """Read legacy finding metadata without mutating legacy files."""

    findings: list[dict[str, Any]] = []
    for legacy_status in LEGACY_STATUS_ORDER:
        status_dir = LEGACY_FINDINGS_ROOT / legacy_status
        if not status_dir.exists():
            continue
        for path in sorted(status_dir.glob("*.md")):
            findings.append(parse_finding(path, legacy_status))
    return findings


def is_cross_service_owner(owner_areas: list[str]) -> bool:
    """Return whether owner metadata spans multiple service-like areas."""

    service_areas = {area for area in owner_areas if area in SERVICE_OWNER_AREAS}
    return len(service_areas) > 1


def requires_approval(finding: dict[str, Any]) -> bool:
    """Classify findings that must stay approval-gated."""

    categories = set(finding["categories"])
    owner_areas = set(finding["owner_areas"])
    if finding["priority"].upper() == "P1":
        return True
    if finding["severity"] == "high":
        return True
    if "security_or_secret" in categories:
        return True
    if owner_areas & APPROVAL_OWNER_TERMS:
        return True
    if is_cross_service_owner(finding["owner_areas"]):
        return True
    if "refactor" in categories:
        return True

    searchable = " ".join(
        [
            finding["title"],
            finding["filename"],
            " ".join(finding["categories"]),
            " ".join(finding["owner_areas"]),
        ]
    ).lower()
    return any(term in searchable for term in APPROVAL_TEXT_TERMS)


def import_bucket_for(finding: dict[str, Any]) -> str:
    """Choose the dry-run import bucket for one legacy finding."""

    if finding["legacy_status"] == "done":
        return "legacy_done_superseded"
    if finding["legacy_status"] != "open":
        return f"legacy_{finding['legacy_status']}"
    if requires_approval(finding):
        return "approval_needed"
    if finding["effort"] == "low":
        return "worker_revalidate_low"
    if finding["effort"] == "medium":
        return "worker_revalidate_medium"
    return "worker_revalidate_other"


def proposal_status(bucket: str) -> str:
    """Map an import bucket to a queue proposal status."""

    if bucket == "approval_needed":
        return "blocked"
    if bucket == "legacy_done_superseded":
        return "superseded"
    return "pending"


def build_legacy_import_proposals(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build deterministic queue-entry proposals from legacy findings."""

    proposals: list[dict[str, Any]] = []
    for finding in findings:
        bucket = import_bucket_for(finding)
        proposals.append(
            {
                "id": f"legacy-import-{bucket}-{finding['stem']}",
                "kind": "legacy_finding_import",
                "status": proposal_status(bucket),
                "bucket": bucket,
                "legacy_status": finding["legacy_status"],
                "source_path": finding["source_path"],
                "owner_area": finding["owner_area"],
                "priority": finding["priority"],
                "severity": finding["severity"],
                "effort": finding["effort"],
                "title": finding["title"],
                "summary": f"Import legacy finding `{finding['filename']}` as `{bucket}`.",
            }
        )
    return proposals


def count_by_key(items: list[dict[str, Any]], key: str, ordered_keys: tuple[str, ...]) -> dict[str, int]:
    """Count dictionaries by a key while preserving a stable order."""

    counts = {item_key: 0 for item_key in ordered_keys}
    for item in items:
        item_key = str(item.get(key, ""))
        counts[item_key] = counts.get(item_key, 0) + 1
    return counts


def legacy_import_dry_run(compact: bool = False) -> dict[str, Any]:
    """Produce legacy finding import proposals without writing queue state."""

    findings = read_legacy_findings()
    proposals = build_legacy_import_proposals(findings)
    bucket_keys = tuple(dict.fromkeys((*IMPORT_BUCKET_ORDER, *(proposal["bucket"] for proposal in proposals))))
    payload: dict[str, Any] = {
        "ok": True,
        "mutated": False,
        "legacy_findings_root": str(LEGACY_FINDINGS_ROOT.relative_to(WORKSPACE_ROOT)),
        "legacy_status_counts": count_by_key(findings, "legacy_status", LEGACY_STATUS_ORDER),
        "import_bucket_counts": count_by_key(proposals, "bucket", bucket_keys),
        "proposal_count": len(proposals),
    }
    if compact:
        payload["proposals_omitted"] = True
        payload["proposals_hint"] = "rerun legacy-import --dry-run --json without --compact to emit proposals"
        return payload
    payload["proposals"] = proposals
    return payload


def validate_flag_combination(args: argparse.Namespace) -> None:
    """Fail fast for unsupported CLI flag combinations."""

    if args.command != "legacy-import" and args.dry_run:
        raise SystemExit("--dry-run is only valid with legacy-import")
    if args.command != "legacy-import" and args.compact:
        raise SystemExit("--compact is only valid with legacy-import --dry-run")
    if args.command == "legacy-import" and not args.dry_run:
        raise SystemExit("legacy-import currently supports --dry-run only")
    if args.compact and not args.dry_run:
        raise SystemExit("--compact requires legacy-import --dry-run")


def validate() -> dict[str, Any]:
    """Validate control-plane files and summarize current state."""

    required = {
        "control_root": CONTROL_ROOT,
        "product_root": PRODUCT_ROOT,
        "canonical_product_root": CANONICAL_PRODUCT_ROOT,
        "state": STATE_PATH,
        "queue": QUEUE_PATH,
        "workers": WORKERS_PATH,
    }
    missing = [name for name, path in required.items() if not path.exists()]
    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    workers = read_json(WORKERS_PATH) if WORKERS_PATH.exists() else {}
    queue = read_queue()
    if not isinstance(state, dict):
        raise SystemExit("state.json must be a JSON object")
    if not isinstance(workers, dict):
        raise SystemExit("workers/registry.json must be a JSON object")
    pending = [item for item in queue if item.get("status") == "pending"]
    active_workers = [item for item in workers.get("workers", []) if item.get("status") == "active"]
    return {
        "ok": not missing,
        "control_root": str(CONTROL_ROOT),
        "product_root": str(PRODUCT_ROOT),
        "canonical_product_root": str(CANONICAL_PRODUCT_ROOT),
        "missing": missing,
        "state_status": state.get("status"),
        "legacy_policy": state.get("legacy_policy"),
        "queue_items": len(queue),
        "pending_items": len(pending),
        "workers": len(workers.get("workers", [])),
        "active_workers": len(active_workers),
    }


def main() -> int:
    """Run the CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "validate", "legacy-import"])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    validate_flag_combination(args)
    if args.command == "legacy-import":
        payload = legacy_import_dry_run(compact=args.compact)
    else:
        payload = validate()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
