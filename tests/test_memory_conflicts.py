"""Conflict detection, original evidence, and manual review checks."""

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
FIXTURES = TESTS / "fixtures" / "memory" / "conflicts"
SCENARIO = "public-beacon-conflict-fixture"
sys.path.insert(0, str(SRC))
from b05_reflection.memory.conflicts import query_conflicts
from b05_reflection.memory.graph import query_rounds
from b05_reflection.memory.ingest import ingest_replay


class MemoryConflictChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="b05-memory-conflict-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "graph.sqlite3"
        ingest_replay(FIXTURES / "reference.json", self.database)

    def test_opposite_conclusions_with_different_conditions_are_kept_separately(self):
        for fixture in ("different_budget.json", "different_stage.json", "different_history.json"):
            with self.subTest(fixture=fixture):
                result = ingest_replay(FIXTURES / fixture, self.database)
                self.assertGreater(result["inserted_claims"], 0)
                self.assertEqual(result["inserted_conflicts"], 0)
        self.assertEqual(query_conflicts(self.database), [])
        observations = query_rounds(self.database, scenario=SCENARIO, step=2, mission="demo-mission")
        self.assertEqual(len(observations), 4)

    def test_same_conditions_opposite_conclusions_preserve_both_sources_and_dedupe(self):
        opposite = FIXTURES / "same_context_opposite.json"
        self.assertEqual(ingest_replay(opposite, self.database)["inserted_conflicts"], 1)
        retry = ingest_replay(opposite, self.database)
        self.assertEqual((retry["inserted_claims"], retry["inserted_conflicts"], retry["total_conflicts"]), (0, 0, 1))
        conflict, = query_conflicts(self.database, status="pending", scenario=SCENARIO, mission="demo-mission")
        self.assertEqual(conflict["conditions"]["team_id"], "blue-team")
        self.assertEqual(conflict["conditions"]["before"]["completed_stages"], 1)
        self.assertEqual({side["outcome"] for side in conflict["sides"]}, {"advanced", "stalled"})
        for side in conflict["sides"]:
            evidence = side["round"]
            original = Path(evidence["source_path"])
            expected = "reference.json" if side["outcome"] == "advanced" else opposite.name
            self.assertEqual(original, (FIXTURES / expected).resolve())
            self.assertEqual(evidence["source_pointer"], "/cases/0/matches/0/rounds/1")
            records = json.loads(original.read_text(encoding="utf-8"))["cases"][0]["matches"][0]["rounds"]
            observation = side["observation"]
            self.assertEqual(observation["before"], records[0]["mission_progress"]["blue-team"]["demo-mission"])
            self.assertEqual(observation["after"], records[1]["mission_progress"]["blue-team"]["demo-mission"])

    def test_same_conclusion_and_missing_context_do_not_create_conflicts(self):
        same = json.loads((FIXTURES / "reference.json").read_text(encoding="utf-8"))
        same["fixture"] = "Independent report with the same conclusion."
        missing = json.loads((FIXTURES / "same_context_opposite.json").read_text(encoding="utf-8"))
        missing["cases"][0]["matches"][0]["rounds"][1].pop("plans")
        for name, document in (("same.json", same), ("missing.json", missing)):
            with self.subTest(name=name):
                replay = self.directory / name
                replay.write_text(json.dumps(document), encoding="utf-8")
                self.assertEqual(ingest_replay(replay, self.database)["inserted_conflicts"], 0)
        self.assertEqual(len(query_rounds(self.database, scenario=SCENARIO, step=2)), 3)

    def test_cli_review_retains_evidence_and_survives_reimport(self):
        opposite = FIXTURES / "same_context_opposite.json"
        ingest_replay(opposite, self.database)
        original, = query_conflicts(self.database)
        command = [sys.executable, "-B", "-X", "utf8", "-m", "b05_reflection.memory", "--db", str(self.database)]

        def invoke(arguments):
            result = subprocess.run(
                command + arguments, cwd=self.directory, env={**os.environ, "PYTHONPATH": str(SRC)},
                capture_output=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        conflict_id = str(original["id"])
        note = "Both original round records were checked."
        reviewed = invoke(["review", conflict_id, "confirmed", "--note", note])
        self.assertEqual(reviewed["status"], "confirmed")
        ingest_replay(opposite, self.database)
        listed = invoke(["conflicts", "--id", conflict_id, "--status", "confirmed"])
        record, = listed["conflicts"]
        self.assertEqual(record["review_note"], note)
        self.assertTrue(record["reviewed_at"].endswith("Z"))
        self.assertEqual(record["sides"], original["sides"])
        self.assertEqual(query_conflicts(self.database, status="pending"), [])


if __name__ == "__main__":
    unittest.main()
