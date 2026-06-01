#!/usr/bin/env python3
"""Build a sanitized public export tree from this private working checkout."""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]


def load_manifest() -> dict[str, Any]:
    """Load the public export manifest."""
    return json.loads((REPO_ROOT / "MANIFEST.public.json").read_text(encoding="utf-8"))


def should_skip(path: Path, manifest: dict[str, Any]) -> bool:
    """Return whether a path should be skipped during export."""
    if path.name in set(manifest.get("exclude_names", [])):
        return True
    return any(path.name.endswith(suffix) for suffix in manifest.get("exclude_suffixes", []))


def copy_entry(source: Path, destination: Path, manifest: dict[str, Any]) -> None:
    """Copy a manifest entry into the export directory."""
    if source.is_dir():
        for child in source.rglob("*"):
            if should_skip(child, manifest):
                continue
            relative = child.relative_to(source)
            target = destination / relative
            if child.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif child.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, target)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def build_export(output: Path, *, overwrite: bool) -> dict[str, Any]:
    """Build the public export tree."""
    manifest = load_manifest()
    output = output.expanduser().resolve()
    if output.exists():
        if not overwrite:
            raise FileExistsError(f"output already exists: {output}")
        shutil.rmtree(output)
    output.mkdir(parents=True)
    copied: list[str] = []
    for entry in manifest["include"]:
        source = REPO_ROOT / entry
        if not source.exists():
            raise FileNotFoundError(f"manifest entry does not exist: {entry}")
        copy_entry(source, output / entry, manifest)
        copied.append(entry)
    return {
        "status": "exported",
        "output": str(output),
        "copied": copied,
        "private_paths_excluded": manifest.get("private_paths", []),
    }


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Destination directory")
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing destination")
    return parser.parse_args()


def main() -> int:
    """Run the public export builder."""
    args = parse_args()
    print(json.dumps(build_export(args.output, overwrite=args.overwrite), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
