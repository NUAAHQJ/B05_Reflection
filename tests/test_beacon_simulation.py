"""Round settlement and CLI checks for the public-beacon game."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SCENES = ROOT / "data" / "beacon_race" / "B05_方案" / "B05_Scene"
RED, BLUE = "red-team", "blue-team"
sys.path.insert(0, str(SRC))
from b05_reflection.scenarios import load_scene
from b05_reflection.scenarios.beacon import MISSION_FIRST, REGION_FIRST, simulate_match


class BeaconRoundChecks(unittest.TestCase):
    def test_link_interruption_resets_streak_and_completion_scores_once(self):
        scene = load_scene(SCENES / "scene_0_1.json")
        original = json.dumps(scene)
        rounds = simulate_match(scene, {RED: REGION_FIRST, BLUE: MISSION_FIRST})["rounds"]
        progress = [record["mission_progress"][BLUE]["demo-mission"] for record in rounds]
        self.assertEqual(progress[1]["consecutive_rounds"], 1)
        self.assertEqual(rounds[2]["events"][0]["changes"], {"available": False})
        self.assertEqual(progress[2]["completed_stages"], 1)
        self.assertEqual(progress[2]["consecutive_rounds"], 0)
        self.assertEqual(rounds[4]["events"][0]["changes"], {"available": True})
        self.assertEqual(progress[4]["consecutive_rounds"], 1)
        self.assertEqual(progress[5]["status"], "completed")
        self.assertEqual(progress[5]["completed_round"], 6)
        self.assertEqual([record["round_scores"][BLUE]["mission_points"] for record in rounds],
                         [0, 0, 0, 0, 0, 8, 0, 0])
        self.assertEqual(json.dumps(scene), original)

    def test_new_mission_affects_plans_only_after_release(self):
        strategies = {RED: REGION_FIRST, BLUE: MISSION_FIRST}
        baseline = simulate_match(load_scene(SCENES / "scene_0_0.json"), strategies)["rounds"]
        rounds = simulate_match(load_scene(SCENES / "scene_0_2.json"), strategies)["rounds"]
        self.assertEqual(rounds[:2], baseline[:2])
        self.assertEqual(rounds[2]["events"][0]["entity_id"], "info-mission")
        self.assertIn("community-room", rounds[2]["plans"][BLUE])
        self.assertEqual(rounds[3]["mission_progress"][BLUE]["info-mission"]["completed_round"], 4)
        self.assertEqual(rounds[3]["round_scores"][BLUE]["mission_points"], 9)

    def test_compound_case_applies_budget_before_planning_and_expires_incomplete_task(self):
        match = simulate_match(load_scene(SCENES / "scene_0_3.json"), {RED: REGION_FIRST, BLUE: MISSION_FIRST})
        rounds = match["rounds"]
        self.assertEqual(rounds[2]["budgets"], {RED: 4, BLUE: 4})
        self.assertEqual(rounds[4]["budgets"], {RED: 6, BLUE: 6})
        self.assertEqual(rounds[5]["mission_progress"][BLUE]["demo-mission"]["completed_round"], 6)
        expired = rounds[6]["mission_progress"][BLUE]["info-mission"]
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["completed_stages"], 1)
        self.assertEqual(rounds[6]["round_scores"][BLUE]["mission_points"], 0)
        self.assertEqual(rounds[7]["mission_progress"][BLUE]["info-mission"], expired)

    def test_tied_support_awards_neither_region_nor_points(self):
        match = simulate_match(load_scene(SCENES / "scene_0_0.json"), {RED: REGION_FIRST, BLUE: REGION_FIRST})
        self.assertTrue(match["rounds"][0]["plans"][RED])
        for record in match["rounds"]:
            self.assertTrue(all(provider is None for provider in record["region_providers"].values()))
        self.assertEqual(match["final_scores"], {RED: 0, BLUE: 0})
        self.assertIsNone(match["winner"])


class BeaconSimulationCliChecks(unittest.TestCase):
    def test_reports_every_round_for_both_assignments(self):
        with tempfile.TemporaryDirectory(prefix="b05-beacon-replay-") as temporary:
            report_path = Path(temporary) / "output" / "replays.json"
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-m", "b05_reflection.scenarios.simulate",
                 str(SCENES), "--output", str(report_path)],
                cwd=temporary,
                env={**os.environ, "PYTHONPATH": str(SRC)},
                capture_output=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual([case["file"] for case in report["cases"]], [f"scene_0_{i}.json" for i in range(4)])
        for case in report["cases"]:
            with self.subTest(case=case["scenario_id"]):
                first, second = case["matches"]
                self.assertEqual(first["strategies"], {RED: REGION_FIRST, BLUE: MISSION_FIRST})
                self.assertEqual(second["strategies"], {RED: MISSION_FIRST, BLUE: REGION_FIRST})
                self.assertEqual(first["final_scores"], {RED: second["final_scores"][BLUE], BLUE: second["final_scores"][RED]})
                scene = load_scene(SCENES / case["file"])
                for match in case["matches"]:
                    self.assertEqual([record["step"] for record in match["rounds"]], list(range(1, 9)))
                    cumulative = {RED: 0, BLUE: 0}
                    for record in match["rounds"]:
                        self.assertEqual(record["events"], [event for event in scene["events"] if event["step"] == record["step"]])
                        for team in (RED, BLUE):
                            self.assertLessEqual(sum(record["plans"][team].values()), record["budgets"][team])
                            cumulative[team] += sum(record["round_scores"][team].values())
                        self.assertEqual(record["cumulative_scores"], cumulative)
                    self.assertEqual(match["final_scores"], cumulative)


if __name__ == "__main__":
    unittest.main()
