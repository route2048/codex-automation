"""Queue state helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codex_automation.json_io import read_jsonl, write_jsonl
from codex_automation.paths import queue_path
from codex_automation.time import now_iso


def read_queue(root: Path) -> list[dict[str, Any]]:
    """Read target queue items."""
    return read_jsonl(queue_path(root))


def write_queue(root: Path, items: list[dict[str, Any]]) -> None:
    """Write target queue items."""
    write_jsonl(queue_path(root), items)


def append_queue_item(root: Path, item: dict[str, Any]) -> None:
    """Append one item to the target queue."""
    items = read_queue(root)
    items.append(item)
    write_queue(root, items)


def queue_has_item(root: Path, *, kind: str, source_workorder_id: str | None = None) -> bool:
    """Return whether a queue item already exists for a kind and optional source."""
    for item in read_queue(root):
        if item.get("kind") != kind:
            continue
        if source_workorder_id is not None and item.get("source_workorder_id") != source_workorder_id:
            continue
        return True
    return False


def update_queue_item(root: Path, item_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    """Update and return one queue item."""
    items = read_queue(root)
    for item in items:
        if item.get("id") == item_id:
            item.update(updates)
            item["updated_at"] = now_iso()
            write_queue(root, items)
            return item
    raise KeyError(f"queue item not found: {item_id}")


def queue_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    """Count queue items by status."""
    counts: dict[str, int] = {}
    for item in items:
        status = item.get("status")
        if not isinstance(status, str):
            raise ValueError(f"queue item has invalid status: {item}")
        counts[status] = counts.get(status, 0) + 1
    return counts
