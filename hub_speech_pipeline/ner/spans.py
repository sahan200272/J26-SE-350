"""Entity types of Component 1 (proposal SO4 / FR8) and the span record every tagger returns."""

from __future__ import annotations

import dataclasses

# Proposal SO4 and FR8: "people, dates or times, tasks, locations, and events".
PERSON = "PERSON"
DATE_TIME = "DATE_TIME"
TASK = "TASK"
LOCATION = "LOCATION"
EVENT = "EVENT"
ENTITY_TYPES = (PERSON, DATE_TIME, TASK, LOCATION, EVENT)


@dataclasses.dataclass(frozen=True)
class Span:
    """A typed mention inside one text (character offsets, end exclusive)."""

    start: int
    end: int
    type: str
    text: str
    score: float | None = None  # model probability when the tagger gives one, else None
    source: str = ""  # which tagger / rule produced it

    def __post_init__(self):
        if self.type not in ENTITY_TYPES:
            raise ValueError(f"unknown entity type {self.type!r}")
        if not 0 <= self.start < self.end:
            raise ValueError(f"bad span {self.start}:{self.end}")


def resolve_overlaps(spans: list[Span]) -> list[Span]:
    """Keeps non-overlapping spans: higher score first (None counts as 0.5), then longer."""
    ranked = sorted(spans, key=lambda s: (-(s.score if s.score is not None else 0.5), -(s.end - s.start), s.start))
    kept: list[Span] = []
    for s in ranked:
        if all(s.end <= k.start or s.start >= k.end for k in kept):
            kept.append(s)
    return sorted(kept, key=lambda s: s.start)
