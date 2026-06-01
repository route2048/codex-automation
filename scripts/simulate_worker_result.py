#!/usr/bin/env python3
"""Write a deterministic worker result for the first waiting queue item."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="Target repository path")
    parser.add_argument("--status", default="discovery_no_findings", help="Result status")
    parser.add_argument("--summary", default="Simulated worker result.", help="Result summary")
    parser.add_argument("--next-action", default="continue", help="Result next_action")
    return parser.parse_args(argv)


def read_queue(target: Path) -> list[dict[str, object]]:
    """Read the target queue file."""
    queue_path = target / ".codex-automation" / "queue.jsonl"
    return [json.loads(line) for line in queue_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    """Write a result for the first waiting_for_result queue item."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    target = args.target.expanduser().resolve()
    queue = read_queue(target)
    waiting = [item for item in queue if item.get("status") == "waiting_for_result"]
    if not waiting:
        raise RuntimeError("no waiting_for_result queue item found")
    item = waiting[0]
    result_path_value = item.get("result_path")
    workorder_id = item.get("id")
    if not isinstance(result_path_value, str) or not isinstance(workorder_id, str):
        raise ValueError("queue item missing string id or result_path")
    result_path = target / result_path_value
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(
        json.dumps(
            {
                "workorder_id": workorder_id,
                "status": args.status,
                "summary": args.summary,
                "next_action": args.next_action,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"result_path": str(result_path.relative_to(target)), "workorder_id": workorder_id}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
