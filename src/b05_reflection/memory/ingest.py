"""Extract an evidence graph from a simulation replay JSON file."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, TypeVar

from .conflicts import comparable_round, progress_outcome
from .graph import store_graph
from .records import MissionClaim, ReplayGraph


T = TypeVar("T")


def _require(value: Any, expected: type[T], location: str) -> T:
    if not isinstance(value, expected) or (expected is str and not value.strip()):
        raise ValueError(f"{location} must be a valid {expected.__name__}")
    return value


def _token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _extract_events(graph: ReplayGraph, record: dict, pointer: str, round_node: str, scenario_node: str) -> list[dict]:
    events = _require(record.get("events"), list, f"{pointer}/events")
    for index, value in enumerate(events):
        event_pointer = f"{pointer}/events/{index}"
        event = _require(value, dict, event_pointer)
        entity_id = _require(event.get("entity_id"), str, f"{event_pointer}/entity_id")
        changes = _require(event.get("changes"), dict, f"{event_pointer}/changes")
        event_node = graph.add_node(
            f"{graph.replay_id}{event_pointer}", "event", entity_id,
            entity_id=entity_id, changes=changes, source_pointer=event_pointer, event_index=index,
        )
        entity = graph.add_node(f"{scenario_node}/entity/{_token(entity_id)}", "entity", entity_id)
        graph.edges.add((round_node, "observed_event", event_node))
        graph.edges.add((event_node, "changes_entity", entity))
    return events


def _extract_progress(
    graph: ReplayGraph, record: dict, pointer: str, round_node: str, scenario_node: str,
    previous: dict[tuple[str, str], tuple[dict, str, int]], conditions: dict | None,
) -> None:
    step = record["step"]
    progress = _require(record.get("mission_progress"), dict, f"{pointer}/mission_progress")
    for team_id, team_progress in progress.items():
        team_pointer = f"{pointer}/mission_progress/{_token(team_id)}"
        for mission_id, current in _require(team_progress, dict, team_pointer).items():
            mission_pointer = f"{team_pointer}/{_token(mission_id)}"
            after = _require(current, dict, mission_pointer)
            before, before_pointer, before_step = previous.get((team_id, mission_id), (None, None, None))
            observation = graph.add_node(
                f"{graph.replay_id}{mission_pointer}", "mission_observation", mission_id,
                team_id=team_id, mission_id=mission_id, before=before, after=after,
                before_source_pointer=before_pointer, source_pointer=mission_pointer,
            )
            mission = graph.add_node(f"{scenario_node}/mission/{_token(mission_id)}", "mission", mission_id)
            graph.edges.add((round_node, "observed_mission", observation))
            graph.edges.add((observation, "observes_mission", mission))
            if before_pointer is not None:
                graph.edges.add((observation, "follows_observation", f"{graph.replay_id}{before_pointer}"))
            if conditions is not None and team_id in conditions["strategies"] and before_step == step - 1:
                outcome = progress_outcome(before, after, step)
                if outcome is not None:
                    graph.claims[observation] = MissionClaim(
                        round_node, dict(conditions, team_id=team_id, mission_id=mission_id, before=before), outcome,
                    )
            previous[team_id, mission_id] = (after, mission_pointer, step)


def _extract_match(
    graph: ReplayGraph, match: dict, pointer: str, replay: str, scenario: str, evidence: dict,
) -> None:
    strategies = _require(match.get("strategies"), dict, f"{pointer}/strategies")
    match_node = graph.add_node(f"{graph.replay_id}{pointer}", "match", str(evidence["match_index"]), strategies=strategies)
    graph.edges.add((replay, "records_match", match_node))
    graph.edges.add((scenario, "has_match", match_node))
    previous: dict[tuple[str, str], tuple[dict, str, int]] = {}
    previous_step = 0
    complete_history = True
    observed_events = []
    for index, value in enumerate(_require(match.get("rounds"), list, f"{pointer}/rounds")):
        round_pointer = f"{pointer}/rounds/{index}"
        record = _require(value, dict, round_pointer)
        step = record.get("step")
        if type(step) is not int or step <= previous_step:
            raise ValueError(f"{round_pointer}/step must be a positive, increasing integer")
        complete_history = complete_history and step == previous_step + 1
        previous_step = step
        round_node = graph.add_node(
            f"{graph.replay_id}{round_pointer}", "round", str(step),
            **evidence, step=step, strategies=strategies, source_pointer=round_pointer,
            round_scores=record.get("round_scores"), cumulative_scores=record.get("cumulative_scores"),
        )
        graph.edges.add((match_node, "has_round", round_node))
        events = _extract_events(graph, record, round_pointer, round_node, scenario)
        observed_events.extend(
            {"step": step, "entity_id": event["entity_id"], "changes": event["changes"]} for event in events
        )
        conditions = None
        if complete_history and comparable_round(record, strategies):
            conditions = {
                "scenario_id": evidence["scenario_id"], "scene_file": evidence["scene_file"], "step": step,
                "strategies": strategies, "budgets": record["budgets"], "plans": record["plans"],
                "region_providers": record["region_providers"], "events_through_round": observed_events.copy(),
            }
        _extract_progress(graph, record, round_pointer, round_node, scenario, previous, conditions)


def _extract_graph(document: dict, source: Path) -> ReplayGraph:
    normalized = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    replay_id = sha256(normalized.encode("utf-8")).hexdigest()
    graph = ReplayGraph(replay_id)
    replay = graph.add_node(f"replay:{replay_id}", "replay", replay_id, source_path=str(source))
    for case_index, value in enumerate(_require(document.get("cases"), list, "/cases")):
        case_pointer = f"/cases/{case_index}"
        case = _require(value, dict, case_pointer)
        scenario_id = _require(case.get("scenario_id"), str, f"{case_pointer}/scenario_id")
        scene_file = _require(case.get("file"), str, f"{case_pointer}/file")
        scenario = graph.add_node(f"scenario:{_token(scenario_id)}", "scenario", scenario_id)
        for index, value in enumerate(_require(case.get("matches"), list, f"{case_pointer}/matches")):
            pointer = f"{case_pointer}/matches/{index}"
            evidence = {
                "replay_id": replay_id,
                "source_path": str(source),
                "scenario_id": scenario_id,
                "scene_file": scene_file,
                "match_index": index + 1,
            }
            _extract_match(graph, _require(value, dict, pointer), pointer, replay, scenario, evidence)
    if not any(node.kind == "round" for node in graph.nodes.values()):
        raise ValueError("replay contains no rounds")
    return graph


def ingest_replay(source: Path, database: Path) -> dict:
    """Extract a replay, then commit the whole graph in one SQLite transaction."""
    source = source.resolve()
    if source == database.resolve():
        raise ValueError("database must be separate from the replay file")
    try:
        document = _require(json.loads(source.read_text(encoding="utf-8-sig")), dict, "replay")
        graph = _extract_graph(document, source)
    except ValueError as error:
        raise ValueError(f"{source}: {error}") from error
    return store_graph(database, graph)
