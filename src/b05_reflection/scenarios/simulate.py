"""Run both strategy assignments on a directory of public-beacon scenarios."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from .beacon import MISSION_FIRST, REGION_FIRST, simulate_match
from .validate import load_scene


def simulate_directory(directory: Path) -> dict:
    files = sorted(
        path for path in directory.iterdir() if path.is_file() and path.suffix.lower() == ".json"
    )
    if not files:
        raise ValueError(f"{directory} contains no JSON files")

    cases = []
    seen: set[str] = set()
    for path in files:
        scene = load_scene(path)
        scenario_id = scene["scenario_id"]
        if scenario_id in seen:
            raise ValueError(f"{path}: duplicate scenario_id {scenario_id!r}")
        seen.add(scenario_id)
        try:
            first, second = scene["game"]["team_ids"]
            matches = [
                simulate_match(scene, {first: first_strategy, second: second_strategy})
                for first_strategy, second_strategy in ((REGION_FIRST, MISSION_FIRST), (MISSION_FIRST, REGION_FIRST))
            ]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ValueError(f"{path}: invalid beacon scene: {error}") from error
        cases.append({"file": path.name, "scenario_id": scenario_id, "matches": matches})
    return {"cases": cases}


def _write_report(output: Path, payload: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(payload)
        temporary_path.replace(output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Simulate the public-beacon scene JSON files in a directory.")
    parser.add_argument("directory", type=Path, help="Directory with the beacon scene JSON files")
    parser.add_argument("--output", type=Path, help="Write a JSON replay report to this file (default: stdout)")
    args = parser.parse_args(argv)
    if args.output is not None and args.output.resolve().is_relative_to(args.directory.resolve()):
        parser.error("--output must be outside the scene directory")
    try:
        report = simulate_directory(args.directory)
        payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output is not None:
            _write_report(args.output, payload)
            print(f"Simulated {len(report['cases'])} scenes with both strategy assignments. Report: {args.output}")
        else:
            print(payload, end="")
    except (OSError, ValueError) as error:
        parser.exit(1, f"ERROR: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
