"""Simulate the public-beacon coordination game round by round."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from typing import Any


REGION_FIRST = "region-first"
MISSION_FIRST = "mission-first"


@dataclass
class MissionProgress:
    completed_stages: int = 0
    consecutive_rounds: int = 0
    completed_round: int | None = None

    def record(self, mission: dict[str, Any], step: int) -> dict[str, Any]:
        if self.completed_round is not None:
            status = "completed"
        elif not mission["active"]:
            status = "unreleased"
        elif step >= mission["deadline_round"]:
            status = "expired"
        else:
            status = "active"
        return {
            "status": status,
            "completed_stages": self.completed_stages,
            "consecutive_rounds": self.consecutive_rounds,
            "completed_round": self.completed_round,
        }


def _region_plan(regions: dict[str, dict], budget: int) -> dict[str, int]:
    priorities = sorted(
        regions,
        key=lambda region_id: (
            -regions[region_id]["round_points"], regions[region_id]["minimum_support"], region_id
        ),
    )
    plan = {}
    for region_id in priorities:
        cost = regions[region_id]["minimum_support"]
        if cost <= budget:
            plan[region_id] = cost
            budget -= cost
    return plan


def _mission_plan(
    regions: dict[str, dict],
    budget: int,
    active_missions: dict[str, dict],
    available_links: set[str],
    progress: dict[str, MissionProgress],
) -> dict[str, int]:
    priorities = sorted(
        active_missions,
        key=lambda mission_id: (
            active_missions[mission_id]["deadline_round"],
            -active_missions[mission_id]["completion_points"],
            mission_id,
        ),
    )
    for mission_id in priorities:
        current = progress[mission_id]
        if current.completed_round is not None:
            continue
        stage = active_missions[mission_id]["stages"][current.completed_stages]
        required = stage["required_regions"]
        if not set(required) <= regions.keys() or not set(stage["required_links"]) <= available_links:
            continue
        plan = {region_id: regions[region_id]["minimum_support"] for region_id in required}
        spare = budget - sum(plan.values())
        if spare < 0:
            continue
        # Give lower-cost required regions first claim on extra support.
        priority_regions = sorted(required, key=lambda region_id: (plan[region_id], region_id))
        for region_id in priority_regions[:spare]:
            plan[region_id] += 1
        return plan
    return _region_plan(regions, budget)


def _region_providers(
    regions: dict[str, dict], teams: tuple[str, str], plans: dict[str, dict[str, int]]
) -> dict[str, str | None]:
    red, blue = teams
    providers = {}
    for region_id, region in regions.items():
        red_support = plans[red].get(region_id, 0)
        blue_support = plans[blue].get(region_id, 0)
        provider = None
        if red_support != blue_support and max(red_support, blue_support) >= region["minimum_support"]:
            provider = red if red_support > blue_support else blue
        providers[region_id] = provider
    return providers


def _advance_mission(
    progress: MissionProgress, mission: dict, owned_regions: set[str], available_links: set[str], step: int
) -> int:
    if progress.completed_round is not None or step > mission["deadline_round"]:
        return 0
    if not mission["active"]:
        progress.consecutive_rounds = 0
        return 0
    stage = mission["stages"][progress.completed_stages]
    if not set(stage["required_regions"]) <= owned_regions or not set(stage["required_links"]) <= available_links:
        progress.consecutive_rounds = 0
        return 0

    progress.consecutive_rounds += 1
    if progress.consecutive_rounds < stage["consecutive_rounds"]:
        return 0
    progress.completed_stages += 1
    progress.consecutive_rounds = 0
    if progress.completed_stages == len(mission["stages"]):
        progress.completed_round = step
        return mission["completion_points"]
    return 0


def simulate_match(scene: dict[str, Any], strategies: dict[str, str]) -> dict[str, Any]:
    """Return a deterministic replay for two built-in strategies on a beacon scene."""
    first, second = scene["game"]["team_ids"]
    teams = (first, second)
    if first == second or strategies.keys() != set(teams):
        raise ValueError("strategies must assign a strategy to each of the two distinct teams")
    if set(strategies.values()) - {REGION_FIRST, MISSION_FIRST}:
        raise ValueError("unknown strategy")
    limit = scene["game"]["round_limit"]
    if type(limit) is not int or limit < 1:
        raise ValueError("game.round_limit must be a positive integer")

    state = deepcopy(scene["initial_state"])
    entities = defaultdict(list)
    for item in scene["entities"]:
        entities[item["kind"]].append(item["id"])
    events_by_step = defaultdict(list)
    for event in scene["events"]:
        if event["step"] > limit:
            raise ValueError(f"event step {event['step']} exceeds game.round_limit")
        events_by_step[event["step"]].append(event)

    progress = {team: {mission_id: MissionProgress() for mission_id in entities["mission"]} for team in teams}
    scores = {team: state[team]["score"] for team in teams}
    rounds = []
    for step in range(1, limit + 1):
        events = events_by_step.get(step, [])
        for event in events:
            state[event["entity_id"]].update(deepcopy(event["changes"]))
        regions = {region_id: state[region_id] for region_id in entities["region"] if state[region_id]["open"]}
        available_links = {link_id for link_id in entities["link"] if state[link_id]["available"]}
        missions = {mission_id: state[mission_id] for mission_id in entities["mission"]}
        active = {
            mission_id: mission
            for mission_id, mission in missions.items()
            if mission["active"] and step <= mission["deadline_round"]
        }
        budgets = {team: state[team]["round_budget"] for team in teams}
        plans = {}
        for team in teams:
            if strategies[team] == MISSION_FIRST:
                plans[team] = _mission_plan(regions, budgets[team], active, available_links, progress[team])
            else:
                plans[team] = _region_plan(regions, budgets[team])
        providers = _region_providers(regions, teams, plans)

        round_scores = {}
        mission_progress = {}
        for team in teams:
            owned = {region_id for region_id, provider in providers.items() if provider == team}
            region_points = sum(regions[region_id]["round_points"] for region_id in owned)
            mission_points = sum(
                _advance_mission(progress[team][mission_id], mission, owned, available_links, step)
                for mission_id, mission in missions.items()
            )
            round_scores[team] = {"region_points": region_points, "mission_points": mission_points}
            scores[team] += region_points + mission_points
            mission_progress[team] = {
                mission_id: progress[team][mission_id].record(mission, step)
                for mission_id, mission in missions.items()
            }
        rounds.append({
            "step": step,
            "events": events,
            "budgets": budgets,
            "plans": plans,
            "region_providers": providers,
            "mission_progress": mission_progress,
            "round_scores": round_scores,
            "cumulative_scores": scores.copy(),
        })

    return {
        "strategies": strategies.copy(),
        "rounds": rounds,
        "final_scores": scores,
        "winner": None if scores[first] == scores[second] else max(teams, key=scores.__getitem__),
    }
