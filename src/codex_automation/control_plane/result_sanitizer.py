"""Sanitize worker result payloads before syncing durable state."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


ABSOLUTE_FILESYSTEM_PATH_RE = re.compile(
    r"(?<![\w.:/-])(?:file://)?/(?:Users|private|var|tmp|opt|etc|Volumes|app)/[^\s`'\"),\]}]+"
)
FILE_URI_RE = re.compile(r"file://[^\s`'\"),\]}]+")


def replacement_roots(root: Path) -> list[tuple[str, str]]:
    """Return absolute path replacements for known target-local paths."""
    resolved = root.resolve()
    automation = resolved / ".codex-automation"
    pairs: list[tuple[str, str]] = []
    for before_root, after_root in ((automation, ".codex-automation"), (resolved, ".")):
        before = str(before_root)
        pairs.extend(
            [
                (f"file://{before}/", f"{after_root}/"),
                (f"{before}/", f"{after_root}/"),
                (f"file://{before}", after_root),
                (before, after_root),
            ]
        )
    return sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)


def sanitize_text(root: Path, value: str, *, redact_unknown_absolute: bool = True) -> str:
    """Rewrite known absolute paths and optionally redact unknown local paths."""
    text = value
    for before, after in replacement_roots(root):
        text = text.replace(before, after)
    if redact_unknown_absolute:
        text = ABSOLUTE_FILESYSTEM_PATH_RE.sub("<absolute-path-redacted>", text)
        text = FILE_URI_RE.sub("<file-uri-redacted>", text)
    return text


def sanitize_value(root: Path, value: Any) -> Any:
    """Recursively sanitize a JSON-compatible value."""
    if isinstance(value, str):
        return sanitize_text(root, value)
    if isinstance(value, list):
        return [sanitize_value(root, item) for item in value]
    if isinstance(value, dict):
        return {str(key): sanitize_value(root, item) for key, item in value.items()}
    return value


def sanitize_result(root: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Return a sanitized worker result payload."""
    sanitized = sanitize_value(root, result)
    if not isinstance(sanitized, dict):
        raise ValueError("sanitized worker result must remain an object")
    return sanitized
