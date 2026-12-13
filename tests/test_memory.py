"""Replay graph import, idempotence and evidence traceability checks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCENES = ROOT / "data" / "beacon_race" / "B05_方案" / "B05_Scene"
INTERRUPTION = "public-beacon-command-link-interruption"
sys.path.insert(0, str(SRC))
from b05_reflection.memory.graph import query_rounds
from b05_reflection.memory.ingest import ingest_replay
from b05_reflection.scenarios.simulate import simulate_directory


def resolve_pointer(document, pointer):
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        document = document[int(token)] if isinstance(document, list) else document[token]
    return document


class ReplayGraphChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = simulate_directory(SCENES)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="b05-memory-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "knowledge.sqlite3"
        self.replay = self.directory / "replay.json"
        self.replay.write_text(json.dumps(self.report, indent=2), encoding="utf-8")

    def test_complete_replay_is_idempotent_even_when_json_is_reformatted(self):
        first = ingest_replay(self.replay, self.database)
        self.assertEqual(first["rounds"], 64)
        self.assertGreater(first["inserted_nodes"], 64)
        self.assertGreater(first["inserted_edges"], 64)
        self.replay.write_text(json.dumps(self.report, sort_keys=True), encoding="utf-8")
        second = ingest_replay(self.replay, self.database)
        self.assertEqual(second["replay_id"], first["replay_id"])
        self.assertEqual(second["inserted_nodes"], 0)
        self.assertEqual(second["inserted_edges"], 0)
        self.assertEqual(second["total_nodes"], first["total_nodes"])
        self.assertEqual(second["total_edges"], first["total_edges"])
        self.assertEqual(len(query_rounds(self.database, limit=64)), 64)

    def test_query_filters_match_and_round_and_resolves_event_and_task_evidence(self):
        ingest_replay(self.replay, self.database)
        filters = {"scenario": INTERRUPTION, "match_index": 1, "entity": "relay-garden", "mission": "demo-mission"}
        self.assertEqual(query_rounds(self.database, step=2, **filters), [])
        record, = query_rounds(self.database, step=3, **filters)
        self.assertEqual(Path(record["source_path"]), self.replay.resolve())
        self.assertEqual(record["source_pointer"], "/cases/1/matches/0/rounds/2")
        self.assertEqual(record["strategies"]["blue-team"], "mission-first")
        event, = record["events"]
        self.assertEqual(event["changes"], {"available": False})
        self.assertEqual(resolve_pointer(self.report, event["source_pointer"])["changes"], event["changes"])
        observations = {item["team_id"]: item for item in record["mission_observations"]}
        blue = observations["blue-team"]
        self.assertEqual((blue["before"]["consecutive_rounds"], blue["after"]["consecutive_rounds"]), (1, 0))
        self.assertEqual(resolve_pointer(self.report, blue["before_source_pointer"]), blue["before"])
        self.assertEqual(resolve_pointer(self.report, blue["source_pointer"]), blue["after"])

    def test_identical_round_numbers_in_distinct_replays_remain_separate(self):
        first = ingest_replay(self.replay, self.database)
        second_report = deepcopy(self.report)
        second_report["cases"][1]["matches"][0]["rounds"][2]["cumulative_scores"]["blue-team"] = 40
        other = self.directory / "other.json"
        other.write_text(json.dumps(second_report), encoding="utf-8")
        second = ingest_replay(other, self.database)
        self.assertNotEqual(first["replay_id"], second["replay_id"])
        records = query_rounds(self.database, scenario=INTERRUPTION, match_index=1, step=3)
        self.assertEqual(len(records), 2)
        self.assertEqual({row["cumulative_scores"]["blue-team"] for row in records}, {8, 40})
        self.assertEqual({Path(row["source_path"]) for row in records}, {self.replay.resolve(), other.resolve()})

    def test_failure_late_in_the_replay_leaves_previous_import_intact(self):
        first = ingest_replay(self.replay, self.database)
        bad_report = deepcopy(self.report)
        bad_report["cases"][-1]["matches"][-1]["rounds"][-1]["mission_progress"] = []
        invalid = self.directory / "invalid.json"
        invalid.write_text(json.dumps(bad_report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"/cases/3/matches/1/rounds/7/mission_progress"):
            ingest_replay(invalid, self.database)
        after = ingest_replay(self.replay, self.database)
        self.assertEqual(after["total_nodes"], first["total_nodes"])
        self.assertEqual(after["total_edges"], first["total_edges"])

    def test_cli_can_import_and_query_the_same_database(self):
        command = [sys.executable, "-B", "-X", "utf8", "-m", "b05_reflection.memory", "--db", str(self.database)]
        for arguments, expected in (
            (["ingest", str(self.replay)], {"rounds": 64}),
            (["query", "--scenario", INTERRUPTION, "--match", "2", "--entity", "relay-garden"], {"count": 2}),
        ):
            with self.subTest(arguments=arguments):
                result = subprocess.run(
                    command + arguments,
                    cwd=self.directory,
                    env={**os.environ, "PYTHONPATH": str(SRC)},
                    capture_output=True,
                    encoding="utf-8",
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                for key, value in expected.items():
                    self.assertEqual(payload[key], value)
                if arguments[0] == "query":
                    self.assertEqual([record["step"] for record in payload["rounds"]], [3, 5])
                    self.assertEqual(payload["rounds"][0]["strategies"]["red-team"], "mission-first")


if __name__ == "__main__":
    unittest.main()
