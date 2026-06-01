"""Progress JSONL and phase timing helpers."""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from typing import Any, TextIO

from codex_automation.time import now_iso


@dataclass
class ProgressToken:
    """In-memory phase token."""

    phase: str
    started_at: float
    metadata: dict[str, Any] = field(default_factory=dict)


class ProgressRecorder:
    """Record phase timings and optionally emit JSONL progress events."""

    def __init__(self, *, emit_jsonl: bool = False, stream: TextIO | None = None) -> None:
        """Initialize the progress recorder."""
        self.emit_jsonl = emit_jsonl
        self.stream = stream if stream is not None else sys.stderr
        self.events: list[dict[str, Any]] = []

    def emit(self, phase: str, event: str, **metadata: Any) -> None:
        """Record and optionally print one progress event."""
        payload = {"phase": phase, "event": event, "at": now_iso(), **metadata}
        self.events.append(payload)
        if self.emit_jsonl:
            self.stream.write(json.dumps(payload, sort_keys=True) + "\n")
            self.stream.flush()

    def start(self, phase: str, **metadata: Any) -> ProgressToken:
        """Start one timed phase."""
        token = ProgressToken(phase=phase, started_at=time.monotonic(), metadata=metadata)
        self.emit(phase, "start", **metadata)
        return token

    def end(self, token: ProgressToken, **metadata: Any) -> None:
        """End one timed phase."""
        elapsed = round(time.monotonic() - token.started_at, 3)
        self.emit(token.phase, "end", elapsed_seconds=elapsed, **token.metadata, **metadata)

    def fail(self, token: ProgressToken, exc: BaseException) -> None:
        """Record a failed phase."""
        elapsed = round(time.monotonic() - token.started_at, 3)
        self.emit(
            token.phase,
            "failed",
            elapsed_seconds=elapsed,
            error_type=type(exc).__name__,
            error=str(exc),
            **token.metadata,
        )

    def summary(self) -> dict[str, Any]:
        """Return compact phase timing counts."""
        totals: dict[str, float] = {}
        counts: dict[str, int] = {}
        for event in self.events:
            if event.get("event") != "end":
                continue
            phase = str(event["phase"])
            totals[phase] = round(totals.get(phase, 0.0) + float(event.get("elapsed_seconds", 0.0)), 3)
            counts[phase] = counts.get(phase, 0) + 1
        return {
            "phase_seconds": totals,
            "phase_counts": counts,
            "event_count": len(self.events),
        }
