"""Environment doctor checks."""

from __future__ import annotations

import shutil
import sys
from typing import Any


def run_doctor() -> dict[str, Any]:
    """Run local environment checks required by the controller."""
    git_path = shutil.which("git")
    python_version = ".".join(str(part) for part in sys.version_info[:3])
    return {
        "status": "ok" if git_path else "failed",
        "python": python_version,
        "git": git_path,
        "checks": {
            "python_supported": sys.version_info >= (3, 11),
            "git_available": git_path is not None,
        },
    }
