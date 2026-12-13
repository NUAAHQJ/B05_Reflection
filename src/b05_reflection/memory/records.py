"""Nodes and relations extracted from one replay."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Node:
    kind: str
    key: str
    data: dict[str, Any]


@dataclass(frozen=True)
class MissionClaim:
    round_id: str
    conditions: dict[str, Any]
    outcome: str


@dataclass
class ReplayGraph:
    replay_id: str
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: set[tuple[str, str, str]] = field(default_factory=set)
    claims: dict[str, MissionClaim] = field(default_factory=dict)

    def add_node(self, node_id: str, kind: str, key: str, **data: Any) -> str:
        self.nodes.setdefault(node_id, Node(kind, key, data))
        return node_id
