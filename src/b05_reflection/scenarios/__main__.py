"""Validate all scene JSON files in a directory from the command line."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .validate import load_scene


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Recursively validate a directory of scene JSON files.")
    parser.add_argument("directory", type=Path, help="Directory containing the scene JSON files")
    directory = parser.parse_args(argv).directory
    if not directory.is_dir():
        parser.error(f"{directory} is not a directory")

    directory_errors: list[OSError] = []
    files = sorted(
        Path(folder) / name
        for folder, _, names in os.walk(directory, onerror=directory_errors.append)
        for name in names
        if name.lower().endswith(".json")
    )
    for error in directory_errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if not files and not directory_errors:
        print(f"ERROR: {directory} contains no JSON files", file=sys.stderr)
        return 1

    seen: dict[str, Path] = {}
    failed = 0
    for path in files:
        try:
            scene_id = load_scene(path)["scenario_id"]
        except (ValueError, OSError) as error:
            print(f"ERROR: {error}", file=sys.stderr)
            failed += 1
            continue

        previous = seen.get(scene_id)
        if previous is not None:
            print(f"ERROR: {path}: duplicate scenario_id {scene_id!r} already used by {previous}", file=sys.stderr)
            failed += 1
            continue
        seen[scene_id] = path

    print(f"Checked {len(files)} JSON files: {len(seen)} passed, {failed} failed.")
    return 1 if failed or directory_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
