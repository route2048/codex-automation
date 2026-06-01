"""Time helpers for control-plane records."""

from __future__ import annotations

import datetime as dt


def now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def stamp() -> str:
    """Return a compact UTC timestamp for ids and filenames."""
    return dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S")
