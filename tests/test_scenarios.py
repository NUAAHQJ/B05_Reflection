"""Scenario JSON loading and validation checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TESTS = Path(__file__).resolve().parent
SRC = TESTS.parent / "src"
SCENE_FIXTURES = TESTS / "fixtures" / "scenarios"
FIXTURE = SCENE_FIXTURES / "inventory_demo.json"
sys.path.insert(0, str(SRC))
from b05_reflection.scenarios import load_scene


class ScenarioChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="b05-scenario-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "scenario.json"
        self.scene = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def load_modified_scene(self):
        self.path.write_text(json.dumps(self.scene), encoding="utf-8")
        return load_scene(self.path)

    def test_loads_inventory_fixture(self):
        scene = load_scene(str(FIXTURE))
        self.assertEqual(scene["scenario_id"], "inventory-demo")
        self.assertEqual(scene["initial_state"]["notebook"]["quantity"], 12)
        self.assertEqual(scene["events"][0]["changes"]["quantity"], 10)

    def test_reports_filename_for_invalid_json(self):
        for contents in ('{"events": ]}', '{"value": NaN}'):
            with self.subTest(contents=contents):
                self.path.write_text(contents, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, r"scenario\.json: "):
                    load_scene(self.path)

    def test_requires_top_level_fields(self):
        for field in self.scene.copy():
            with self.subTest(field=field):
                value = self.scene.pop(field)
                try:
                    with self.assertRaisesRegex(ValueError, rf": {field} must be"):
                        self.load_modified_scene()
                finally:
                    self.scene[field] = value

    def test_rejects_wrong_type_or_unsupported_version(self):
        for field, value in (("schema_version", True), ("schema_version", 2), ("entities", {})):
            with self.subTest(field=field, value=value):
                original = self.scene[field]
                self.scene[field] = value
                try:
                    with self.assertRaisesRegex(ValueError, rf": {field} must be"):
                        self.load_modified_scene()
                finally:
                    self.scene[field] = original

    def test_rejects_duplicate_entity_id(self):
        self.scene["entities"].append({"id": "notebook"})
        with self.assertRaisesRegex(ValueError, r"entities\[1\]\.id duplicates entity ID 'notebook'"):
            self.load_modified_scene()

    def test_requires_initial_state_for_each_entity(self):
        self.scene["entities"].append({"id": "pen"})
        with self.assertRaisesRegex(ValueError, r"initial_state\['pen'\] is required"):
            self.load_modified_scene()

    def test_rejects_unknown_initial_state_entity(self):
        self.scene["initial_state"]["pen"] = {}
        with self.assertRaisesRegex(ValueError, r"initial_state\['pen'\] references an unknown entity"):
            self.load_modified_scene()

    def test_rejects_unknown_event_entity(self):
        self.scene["events"][0]["entity_id"] = "pen"
        with self.assertRaisesRegex(ValueError, r"events\[0\]\.entity_id references unknown entity 'pen'"):
            self.load_modified_scene()

    def test_rejects_empty_event_changes(self):
        self.scene["events"][0]["changes"] = {}
        with self.assertRaisesRegex(ValueError, r"events\[0\]\.changes must contain at least one field"):
            self.load_modified_scene()

    def test_allows_same_step_and_rejects_decreasing_steps(self):
        event = self.scene["events"][0]
        event["step"] = 2
        self.scene["events"].append(event.copy())
        self.assertEqual([event["step"] for event in self.load_modified_scene()["events"]], [2, 2])
        self.scene["events"][1]["step"] = 1
        with self.assertRaisesRegex(ValueError, r"events\[1\]\.step must be at least the previous step \(2\)"):
            self.load_modified_scene()


class ScenarioDirectoryChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="b05-scene-directory-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def invoke(self, directory: Path):
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "b05_reflection.scenarios", str(directory)],
            cwd=self.directory,
            env={**os.environ, "PYTHONPATH": str(SRC)},
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_accepts_fixture_directory(self):
        result = self.invoke(SCENE_FIXTURES)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0 failed", result.stdout)

    def test_checks_nested_json_and_reports_all_failures(self):
        nested = self.directory / "nested"
        nested.mkdir()
        sample = FIXTURE.read_text(encoding="utf-8")
        (self.directory / "base.json").write_text(sample, encoding="utf-8")
        (self.directory / "broken.json").write_text("{", encoding="utf-8")
        (self.directory / "notes.txt").write_text("Fixture notes", encoding="utf-8")
        (nested / "copy.JSON").write_text(sample, encoding="utf-8")

        scene = json.loads(sample)
        scene["scenario_id"] = "nested-valid"
        (nested / "valid.JSON").write_text(json.dumps(scene), encoding="utf-8")
        scene["events"][0]["entity_id"] = "missing"
        (nested / "wrong-reference.json").write_text(json.dumps(scene), encoding="utf-8")

        result = self.invoke(self.directory)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Checked 5 JSON files: 2 passed, 3 failed.", result.stdout)
        self.assertIn("broken.json", result.stderr)
        self.assertIn("copy.JSON: duplicate scenario_id 'inventory-demo' already used by", result.stderr)
        self.assertIn("base.json", result.stderr)
        self.assertIn("wrong-reference.json: events[0].entity_id", result.stderr)

    def test_rejects_directory_without_json(self):
        (self.directory / "notes.txt").touch()
        result = self.invoke(self.directory)
        self.assertEqual(result.returncode, 1)
        self.assertIn("contains no JSON files", result.stderr)

    def test_rejects_missing_directory_or_file_argument(self):
        for path in (self.directory / "missing", FIXTURE):
            with self.subTest(path=path):
                result = self.invoke(path)
                self.assertEqual(result.returncode, 2)
                self.assertIn("is not a directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
