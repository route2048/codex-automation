"""Target repository scanner for bootstrap config generation."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MARKER_FILES = (
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "Cargo.toml",
    ".github/workflows",
)

IGNORED_DIR_NAMES = {
    ".archive",
    ".codex-automation",
    ".git",
    ".mypy_cache",
    ".next",
    ".pytest_cache",
    ".ruff_cache",
    ".runtime",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "outputs",
    "reference",
    "reports",
    "target",
}


def existing_children(root: Path, names: tuple[str, ...]) -> list[str]:
    """Return child names that exist under root."""
    return [name for name in names if (root / name).exists()]


def iter_project_files(root: Path, *, max_files: int = 20000) -> list[Path]:
    """Return project files while skipping generated and dependency trees."""
    files: list[Path] = []
    for current_root, dir_names, file_names in os.walk(root):
        dir_names[:] = [name for name in dir_names if name not in IGNORED_DIR_NAMES]
        current = Path(current_root)
        for file_name in file_names:
            files.append(current / file_name)
            if len(files) >= max_files:
                return files
    return files


def marker_paths(files: list[Path], root: Path) -> list[str]:
    """Return important marker paths found in the scanned project files."""
    wanted = {"AGENTS.md", "README.md", "pyproject.toml", "package.json", "go.mod", "Cargo.toml"}
    markers = [str(path.relative_to(root)) for path in files if path.name in wanted]
    workflows_root = root / ".github" / "workflows"
    if workflows_root.exists():
        markers.extend(str(path.relative_to(root)) for path in workflows_root.glob("*") if path.is_file())
    return sorted(set(markers))


def has_suffix(files: list[Path], suffixes: tuple[str, ...]) -> bool:
    """Return whether any file has one of the suffixes."""
    return any(path.suffix in suffixes for path in files)


def detect_languages(root: Path) -> list[str]:
    """Detect likely project languages from marker files."""
    files = iter_project_files(root)
    file_names = {path.name for path in files}
    languages: list[str] = []
    if "pyproject.toml" in file_names or has_suffix(files, (".py",)):
        languages.append("python")
    if "package.json" in file_names or has_suffix(files, (".js", ".jsx", ".ts", ".tsx")):
        languages.append("typescript")
    if "go.mod" in file_names or has_suffix(files, (".go",)):
        languages.append("go")
    if "Cargo.toml" in file_names or has_suffix(files, (".rs",)):
        languages.append("rust")
    return languages


def detect_repo_kind(root: Path, languages: list[str]) -> str:
    """Detect a broad repository kind."""
    if (root / "client").exists() and (root / "container").exists():
        return "product_monorepo"
    if (root / "apps").exists() or (root / "packages").exists():
        return "monorepo"
    if "typescript" in languages and (root / "src" / "app").exists():
        return "web_app"
    if "python" in languages and (root / "src").exists():
        return "python_package"
    if languages:
        return "library_or_service"
    return "docs_or_unknown"


def detect_source_dirs(root: Path) -> list[str]:
    """Detect source directories in the target repository."""
    candidates = (
        "src",
        "app",
        "apps",
        "packages",
        "lib",
        "server",
        "client",
        "container",
        "services",
        "deploy",
        "docs",
        "specs",
        "tasks",
    )
    return existing_children(root, candidates)


def detect_test_dirs(root: Path) -> list[str]:
    """Detect test directories in the target repository."""
    candidates = ("tests", "test", "__tests__", "spec")
    return existing_children(root, candidates)


def detect_test_commands(root: Path, languages: list[str]) -> list[str]:
    """Detect likely test commands from project markers."""
    commands: list[str] = []
    if "python" in languages:
        commands.append("python3 -m pytest")
    if (root / "package.json").exists():
        package_json = json.loads((root / "package.json").read_text(encoding="utf-8"))
        scripts = package_json.get("scripts")
        if isinstance(scripts, dict) and "test" in scripts:
            commands.append("npm test")
    if (root / "go.mod").exists():
        commands.append("go test ./...")
    if (root / "Cargo.toml").exists():
        commands.append("cargo test")
    return commands


def detect_workflows(root: Path) -> list[str]:
    """Detect GitHub workflow files."""
    workflows_root = root / ".github" / "workflows"
    if not workflows_root.exists():
        return []
    return sorted(str(path.relative_to(root)) for path in workflows_root.glob("*") if path.is_file())


def read_snippet(path: Path, *, limit: int = 4000) -> str:
    """Read a bounded UTF-8 text snippet from a file."""
    if not path.exists() or not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:limit]


def detect_current_automation(root: Path) -> dict[str, Any]:
    """Detect existing target-local codex automation state."""
    automation = root / ".codex-automation"
    if not automation.exists():
        return {"present": False}
    return {
        "present": True,
        "has_config": (automation / "config.yaml").exists(),
        "has_queue": (automation / "queue.jsonl").exists(),
        "has_control_plane": (automation / "CONTROL_PLANE.md").exists(),
    }


def scan_project(root: Path) -> dict[str, Any]:
    """Scan target repository metadata for bootstrap."""
    files = iter_project_files(root)
    markers = existing_children(root, MARKER_FILES)
    languages = detect_languages(root)
    file_count = len(files)
    return {
        "name": root.name,
        "root": ".",
        "markers": markers,
        "languages": languages,
        "repo_kind": detect_repo_kind(root, languages),
        "marker_paths": marker_paths(files, root),
        "source_dirs": detect_source_dirs(root),
        "test_dirs": detect_test_dirs(root),
        "test_commands": detect_test_commands(root, languages),
        "workflows": detect_workflows(root),
        "file_count": file_count,
        "agents_excerpt": read_snippet(root / "AGENTS.md"),
        "readme_excerpt": read_snippet(root / "README.md"),
        "existing_automation": detect_current_automation(root),
    }
