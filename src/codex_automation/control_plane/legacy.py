"""Importer-backed legacy finding revalidation planning."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from codex_automation.control_plane.queue import append_queue_item, queue_has_item
from codex_automation.control_plane.workorders import create_followup_workorder
from codex_automation.json_io import read_json
from codex_automation.paths import generated_root


def imported_automation_summary(root: Path) -> dict[str, Any] | None:
    """Load imported automation summary when present."""
    path = generated_root(root) / "existing_automation_import.json"
    if not path.exists():
        return None
    return read_json(path)


def candidate_legacy_sources(imported: dict[str, Any], *, limit: int) -> list[dict[str, str]]:
    """Return bounded legacy revalidation candidates from an import summary."""
    candidates: list[dict[str, str]] = []
    approvals = imported.get("approvals")
    if isinstance(approvals, dict):
        legacy = approvals.get("legacy_readonly_revalidation")
        if isinstance(legacy, dict):
            for path in legacy.get("finding_paths_sample", []):
                if isinstance(path, str):
                    candidates.append({"kind": "approved_finding_path", "value": path, "title": Path(path).name})
    workorders = imported.get("workorders")
    if isinstance(workorders, dict):
        for sample in workorders.get("sample_workorders", []):
            if not isinstance(sample, dict):
                continue
            kind = str(sample.get("kind") or "")
            if "legacy" not in kind:
                continue
            identifier = str(sample.get("id") or sample.get("title") or kind)
            title = str(sample.get("title") or identifier)
            candidates.append({"kind": "legacy_workorder", "value": identifier, "title": title})
    deduped: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate["value"]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
        if len(deduped) >= limit:
            break
    return deduped


def legacy_source_id(value: str) -> str:
    """Return a stable source id for an imported legacy finding."""
    return f"legacy:{hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]}"


def plan_legacy_revalidations(root: Path, config: dict[str, Any], *, limit: int = 2) -> list[dict[str, Any]]:
    """Create read-only legacy revalidation workorders from imported state."""
    imported = imported_automation_summary(root)
    if imported is None:
        return []
    created: list[dict[str, Any]] = []
    for candidate in candidate_legacy_sources(imported, limit=limit):
        source_id = legacy_source_id(candidate["value"])
        if queue_has_item(root, kind="legacy_revalidation", source_workorder_id=source_id):
            continue
        item = create_followup_workorder(
            root,
            config,
            kind="legacy_revalidation",
            title=f"Revalidate legacy finding: {candidate['title']}",
            skill="legacy-revalidation",
            source_workorder_id=source_id,
            instructions=[
                "Treat the imported legacy finding as read-only input.",
                f"Imported source: {candidate['value']}",
                "Re-check whether the finding is still valid in the current target.",
                "Do not edit source files.",
                "Write one result JSON to the exact result_path.",
            ],
        )
        item["legacy_source"] = candidate
        append_queue_item(root, item)
        created.append(item)
    return created


def legacy_summary(root: Path) -> dict[str, Any]:
    """Return a compact legacy import summary."""
    imported = imported_automation_summary(root)
    if imported is None:
        return {"imported": False, "candidate_count": 0}
    candidates = candidate_legacy_sources(imported, limit=50)
    return {"imported": True, "candidate_count": len(candidates)}
