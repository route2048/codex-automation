"""Autonomy profile definitions."""

from __future__ import annotations

from typing import Any

PROFILE_NAMES = {"observe", "suggest", "balanced", "aggressive", "release"}


def autonomy_policy(profile: str) -> dict[str, Any]:
    """Return the policy payload for an autonomy profile."""
    if profile not in PROFILE_NAMES:
        raise ValueError(f"unknown autonomy profile: {profile}")
    editable_profiles = {"balanced", "aggressive", "release"}
    return {
        "profile": profile,
        "exploration": {
            "allow_deep_search": profile in {"balanced", "aggressive", "release"},
            "allow_issue_generation": True,
            "max_files_per_run": 40 if profile in {"observe", "suggest"} else 100,
        },
        "changes": {
            "allow_source_edits": profile in editable_profiles,
            "allow_test_edits": profile in editable_profiles,
            "allow_docs_edits": profile != "observe",
            "max_files_changed_per_workorder": 2 if profile in {"observe", "suggest"} else 6,
        },
        "approvals": {
            "require_for": [
                "deploy",
                "push",
                "dependency_update",
                "security_sensitive",
                "auth",
                "payments",
                "database_schema",
                "secret_handling",
                "destructive_command",
            ],
            "auto_approve": ["docs", "tests", "local_refactor", "obvious_bugfix"]
            if profile in editable_profiles
            else [],
        },
    }
