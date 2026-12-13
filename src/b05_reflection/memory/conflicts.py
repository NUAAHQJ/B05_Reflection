"""Compare recorded mission conditions and retain both sides of a conflict."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from .records import ReplayGraph


REVIEW_VERDICTS = ("confirmed", "dismissed")
CONFLICT_STATUSES = ("pending", *REVIEW_VERDICTS)

CONFLICT_SCHEMA = """
CREATE TABLE IF NOT EXISTS mission_claims (
    observation_id TEXT NOT NULL PRIMARY KEY REFERENCES nodes(id),
    round_id TEXT NOT NULL REFERENCES nodes(id),
    replay_id TEXT NOT NULL,
    condition_key TEXT NOT NULL,
    conditions TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('advanced', 'stalled'))
);
CREATE INDEX IF NOT EXISTS mission_claims_by_context ON mission_claims(condition_key, outcome);
CREATE INDEX IF NOT EXISTS mission_claims_by_replay ON mission_claims(replay_id);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY,
    first_claim TEXT NOT NULL REFERENCES mission_claims(observation_id),
    second_claim TEXT NOT NULL REFERENCES mission_claims(observation_id),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'dismissed')),
    review_note TEXT,
    reviewed_at TEXT,
    CHECK (first_claim < second_claim),
    UNIQUE (first_claim, second_claim)
);
"""


def comparable_round(record: dict, strategies: dict) -> bool:
    """Require the recorded inputs needed to compare task progress."""
    budgets = record.get("budgets")
    plans = record.get("plans")
    providers = record.get("region_providers")
    if not isinstance(budgets, dict) or not isinstance(plans, dict) or not isinstance(providers, dict):
        return False
    if not strategies or strategies.keys() != budgets.keys() or strategies.keys() != plans.keys():
        return False
    if not all(isinstance(strategy, str) and strategy for strategy in strategies.values()):
        return False
    for team_id, budget in budgets.items():
        plan = plans[team_id]
        if type(budget) is not int or budget < 0 or not isinstance(plan, dict):
            return False
        if not all(type(value) is int and value >= 0 for value in plan.values()):
            return False
        if plan.keys() - providers.keys() or sum(plan.values()) > budget:
            return False
    return all(provider is None or isinstance(provider, str) and provider in strategies for provider in providers.values())


def progress_outcome(before: dict, after: dict, step: int) -> str | None:
    """Classify a single observed transition from an active mission stage."""
    if before.get("status") != "active" or before.get("completed_round") is not None:
        return None
    status = after.get("status")
    if status not in ("active", "expired", "completed"):
        return None
    if after.get("completed_round") != (step if status == "completed" else None):
        return None
    previous_stage, current_stage = (state.get("completed_stages") for state in (before, after))
    previous_streak, current_streak = (state.get("consecutive_rounds") for state in (before, after))
    if any(type(value) is not int or value < 0 for value in (previous_stage, current_stage, previous_streak, current_streak)):
        return None
    if current_stage == previous_stage + 1 and current_streak == 0:
        return "advanced"
    if current_stage != previous_stage or status == "completed":
        return None
    if current_streak == previous_streak + 1:
        return "advanced"
    return "stalled" if current_streak == 0 else None


def _claim_rows(graph: ReplayGraph):
    for observation_id, claim in graph.claims.items():
        conditions = json.dumps(claim.conditions, sort_keys=True, separators=(",", ":"))
        condition_key = sha256(conditions.encode("utf-8")).hexdigest()
        yield observation_id, claim.round_id, graph.replay_id, condition_key, conditions, claim.outcome


def store_claims(connection: sqlite3.Connection, graph: ReplayGraph) -> tuple[int, int]:
    """Store claims and flag opposite conclusions under exactly equal conditions."""
    inserted_claims = connection.executemany(
        "INSERT INTO mission_claims VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (observation_id) DO NOTHING",
        _claim_rows(graph),
    ).rowcount
    inserted_conflicts = connection.execute(
        """
        INSERT INTO conflicts (first_claim, second_claim)
        SELECT min(a.observation_id, b.observation_id), max(a.observation_id, b.observation_id)
        FROM mission_claims AS a JOIN mission_claims AS b
          ON a.condition_key = b.condition_key AND a.conditions = b.conditions AND a.outcome <> b.outcome
        WHERE a.replay_id = ?
        ON CONFLICT (first_claim, second_claim) DO NOTHING
        """,
        (graph.replay_id,),
    ).rowcount
    return inserted_claims, inserted_conflicts


def query_conflicts(
    database: Path, *, conflict_id: int | None = None, status: str | None = None,
    scenario: str | None = None, mission: str | None = None, limit: int = 50,
) -> list[dict]:
    """List conflicts with the conditions and original round evidence on both sides."""
    if limit < 1:
        raise ValueError("limit must be a positive integer")
    parameters = {"id": conflict_id, "status": status, "scenario": scenario, "mission": mission, "limit": limit}
    database_uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection:
        rows = connection.execute(
            """
            SELECT c.id, c.status, c.review_note, c.reviewed_at, a.conditions,
                   a.outcome, ao.data, ar.data, b.outcome, bo.data, br.data
            FROM conflicts AS c
            JOIN mission_claims AS a ON a.observation_id = c.first_claim
            JOIN mission_claims AS b ON b.observation_id = c.second_claim
            JOIN nodes AS ao ON ao.id = a.observation_id
            JOIN nodes AS bo ON bo.id = b.observation_id
            JOIN nodes AS ar ON ar.id = a.round_id
            JOIN nodes AS br ON br.id = b.round_id
            WHERE (:id IS NULL OR c.id = :id) AND (:status IS NULL OR c.status = :status)
              AND (:scenario IS NULL OR json_extract(a.conditions, '$.scenario_id') = :scenario)
              AND (:mission IS NULL OR json_extract(a.conditions, '$.mission_id') = :mission)
            ORDER BY c.id LIMIT :limit
            """,
            parameters,
        )
        return [
            {
                "id": conflict_id,
                "status": state,
                "review_note": note,
                "reviewed_at": reviewed_at,
                "conditions": json.loads(conditions),
                "sides": [
                    {"outcome": outcome, "observation": json.loads(observation), "round": json.loads(round_data)}
                    for outcome, observation, round_data in ((outcome_a, observation_a, round_a), (outcome_b, observation_b, round_b))
                ],
            }
            for conflict_id, state, note, reviewed_at, conditions,
                outcome_a, observation_a, round_a, outcome_b, observation_b, round_b in rows
        ]


def review_conflict(database: Path, conflict_id: int, verdict: str, note: str) -> dict:
    """Set the current reviewer verdict while leaving both source claims intact."""
    if verdict not in REVIEW_VERDICTS or not note.strip():
        raise ValueError("review requires a verdict and a non-empty note")
    database_uri = database.resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection, connection:
        changed = connection.execute(
            "UPDATE conflicts SET status = ?, review_note = ?, reviewed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ?",
            (verdict, note.strip(), conflict_id),
        ).rowcount
        if not changed:
            raise ValueError(f"conflict {conflict_id} was not found")
    return {"id": conflict_id, "status": verdict, "review_note": note.strip()}
