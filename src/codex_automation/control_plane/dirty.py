"""Generic dirty-worktree classification and optional auto-commit."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from codex_automation.time import now_iso

GENERATED_PATH_PARTS = {
    ".codex-automation",
    ".git",
    ".pytest_cache",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "target",
}
SECRET_PATH_PARTS = {".env", ".runtime", "secrets", "secret"}
SECRET_VALUE_RE = re.compile(r"(?i)\b[A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD|PRIVATE[_-]?KEY)\b\s*[:=]\s*['\"]?([^'\"\s#]+)")
PLACEHOLDER_VALUES = {"", "example", "changeme", "placeholder", "xxx", "your-key-here", "<redacted>", "redacted"}
EXECUTION_GATED_PARTS = {"deploy", "infra", "migrations", ".github"}
EXECUTION_GATED_NAMES = {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock"}


def git_output(root: Path, args: list[str]) -> str:
    """Run git and return stdout."""
    completed = subprocess.run(["git", *args], cwd=str(root), check=True, capture_output=True, text=True)
    return completed.stdout


def inside_git_repo(root: Path) -> bool:
    """Return whether root is inside a Git repository."""
    completed = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=str(root), capture_output=True, text=True)
    return completed.returncode == 0 and completed.stdout.strip() == "true"


def porcelain_records(root: Path) -> list[dict[str, str]]:
    """Parse short porcelain records."""
    if not inside_git_repo(root):
        return []
    raw = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=str(root),
        check=True,
        capture_output=True,
    ).stdout
    records: list[dict[str, str]] = []
    entries = [entry for entry in raw.split(b"\0") if entry]
    for entry in entries:
        text = entry.decode("utf-8", errors="replace")
        status = text[:2]
        path = text[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        records.append({"status": status, "path": path})
    return records


def path_parts(path: str) -> set[str]:
    """Return path parts for classification."""
    return set(Path(path).parts)


def is_generated_path(path: str) -> bool:
    """Return whether a path is generated or dependency output."""
    return bool(path_parts(path).intersection(GENERATED_PATH_PARTS))


def is_secret_path(path: str) -> bool:
    """Return whether a path name itself is secret/runtime-looking."""
    parts = {part.lower() for part in Path(path).parts}
    name = Path(path).name.lower()
    return bool(parts.intersection(SECRET_PATH_PARTS)) or name.endswith((".pem", ".p12", ".key"))


def secret_value_findings(root: Path, path: str) -> list[str]:
    """Return secret-looking assignments in a text file.

    Bare environment variable mentions such as OPENAI_API_KEY are allowed.
    """
    file_path = root / path
    if not file_path.exists() or not file_path.is_file():
        return []
    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [f"{path}: unreadable"]
    findings: list[str] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        match = SECRET_VALUE_RE.search(line)
        if not match:
            continue
        value = match.group(1).strip().strip("'\"")
        if value.lower() in PLACEHOLDER_VALUES or value.startswith("<") and value.endswith(">"):
            continue
        findings.append(f"{path}:{line_number}")
    return findings


def execution_gate_for(path: str) -> str | None:
    """Return an execution gate label for sensitive but commit-eligible paths."""
    parts = path_parts(path)
    name = Path(path).name
    if parts.intersection(EXECUTION_GATED_PARTS):
        return "execution_gated_path"
    if name in EXECUTION_GATED_NAMES:
        return "dependency_or_package_manifest"
    return None


def dirty_status(root: Path, config: dict[str, Any]) -> dict[str, Any]:
    """Classify dirty files for optional autonomous commit."""
    records = porcelain_records(root)
    blockers: list[dict[str, Any]] = []
    skipped_paths: list[dict[str, Any]] = []
    execution_gates: list[dict[str, str]] = []
    committable_paths: list[str] = []
    conflicts: list[str] = []
    allow_source_edits = bool(config["autonomy"]["changes"].get("allow_source_edits"))
    for record in records:
        status = record["status"]
        path = record["path"]
        if "U" in status or status in {"DD", "AA"}:
            conflicts.append(path)
            blockers.append({"path": path, "reason": "git_conflict"})
            continue
        if is_generated_path(path):
            skipped_paths.append({"path": path, "reason": "generated_or_dependency_path"})
            continue
        if is_secret_path(path):
            blockers.append({"path": path, "reason": "secret_or_runtime_path"})
            continue
        secret_findings = secret_value_findings(root, path)
        if secret_findings:
            blockers.append({"path": path, "reason": "secret_value_assignment", "evidence": secret_findings})
            continue
        gate = execution_gate_for(path)
        if gate is not None:
            execution_gates.append({"path": path, "gate": gate})
        committable_paths.append(path)
    return {
        "checked_at": now_iso(),
        "git_repo": inside_git_repo(root),
        "allow_source_edits": allow_source_edits,
        "dirty_files": records,
        "committable_paths": sorted(set(committable_paths)),
        "blockers": blockers,
        "skipped_paths": skipped_paths,
        "execution_gates": execution_gates,
        "conflicts": conflicts,
        "committable": bool(records) and allow_source_edits and not blockers and bool(committable_paths),
    }


def auto_commit(root: Path, config: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
    """Commit classified dirty files with explicit pathspecs."""
    status = dirty_status(root, config)
    if dry_run or not status["committable"]:
        return {"status": "dry_run" if dry_run else "blocked_or_current", "auto_commit": status, "commits": []}
    paths = status["committable_paths"]
    subprocess.run(["git", "add", "--", *paths], cwd=str(root), check=True, capture_output=True, text=True)
    check = subprocess.run(["git", "diff", "--cached", "--check"], cwd=str(root), capture_output=True, text=True)
    if check.returncode != 0:
        subprocess.run(["git", "reset", "--", *paths], cwd=str(root), check=True, capture_output=True, text=True)
        status["blockers"].append({"path": "(cached)", "reason": "git_diff_check_failed", "evidence": check.stdout + check.stderr})
        status["committable"] = False
        return {"status": "blocked_or_current", "auto_commit": status, "commits": []}
    message = "chore(automation): commit AI-maintained changes"
    subprocess.run(["git", "commit", "-m", message], cwd=str(root), check=True, capture_output=True, text=True)
    commit = git_output(root, ["rev-parse", "--short", "HEAD"]).strip()
    return {"status": "committed", "auto_commit": status, "commits": [commit], "message": message}
