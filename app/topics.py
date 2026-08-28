"""Topic <-> Azure resource-type map and relevance scoring."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import yaml

from .inventory import CustomerInventory


class Relevance(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True)
class TopicMatch:
    relevance: Relevance
    matched_types: tuple[str, ...]


def load_topic_map(*paths: Path) -> dict[str, list[str]]:
    """Deep-merge one or more YAML topic maps. Later paths override earlier ones."""
    merged: dict[str, list[str]] = {}
    for p in paths:
        if not p or not p.exists():
            continue
        with p.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        for k, v in data.items():
            if not isinstance(v, list):
                continue
            merged[k] = [str(x).lower() for x in v]
    return merged


def score(update_title: str, topic_map: dict[str, list[str]], inv: CustomerInventory | None) -> TopicMatch:
    if inv is None:
        return TopicMatch(Relevance.MEDIUM, ())
    title_lower = update_title.lower()
    matched: list[str] = []
    for topic, types in topic_map.items():
        if topic.lower() in title_lower:
            for t in types:
                if any(t == rt.lower() or (t.endswith("/*") and rt.lower().startswith(t[:-1]))
                       for rt in inv.resource_types):
                    matched.append(t)
    if matched:
        return TopicMatch(Relevance.HIGH, tuple(sorted(set(matched))))
    # Adjacency: any topic keyword mentioned in title with no inventory match -> MEDIUM
    if any(topic.lower() in title_lower for topic in topic_map):
        return TopicMatch(Relevance.MEDIUM, ())
    return TopicMatch(Relevance.LOW, ())
