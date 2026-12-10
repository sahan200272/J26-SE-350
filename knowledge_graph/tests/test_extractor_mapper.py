"""Unit tests for SauerkrautLM-GLiNEREL -> Knowledge Graph schema mapper."""

import pytest

from extractor.schema_mapper import (
    DEFAULT_ENTITY_PROMPTS,
    DEFAULT_RELATION_PROMPTS,
    map_glinerel_to_payload,
    resolve_entity_label,
    resolve_relation_type,
)


def test_resolve_entity_label_mappings():
    assert resolve_entity_label("person") == "Person"
    assert resolve_entity_label("Task") == "Task"
    assert resolve_entity_label("company") == "Organization"
    assert resolve_entity_label("bug") == "Issue"
    assert resolve_entity_label("due date") == "Deadline"
    # PII labels return None so they are routed to PII handling
    assert resolve_entity_label("email address") is None
    assert resolve_entity_label("password") is None
    # Unknown types fall back to Concept
    assert resolve_entity_label("alien artifact") == "Concept"


def test_resolve_relation_type_mappings():
    assert resolve_relation_type("assigned to") == "ASSIGNED_TO"
    assert resolve_relation_type("works for") == "WORKS_AT"
    assert resolve_relation_type("blocked by") == "BLOCKED_BY"
    assert resolve_relation_type("spouse") == "PARTNER_OF"
    assert resolve_relation_type("WORKS_ON") == "WORKS_ON"
    assert resolve_relation_type("invented") == "RELATED_TO"


def test_map_glinerel_basic_work_graph():
    raw_output = {
        "entities": [
            {"text": "Asinu", "label": "person", "score": 0.96, "start": 0, "end": 5},
            {"text": "Obsidian Sync", "label": "task", "score": 0.92, "start": 20, "end": 33},
            {"text": "Neo4j Migration", "label": "issue", "score": 0.88, "start": 50, "end": 65},
            {"text": "low conf noise", "label": "concept", "score": 0.15, "start": 70, "end": 84},
        ],
        "relations": [
            {
                "head": "Obsidian Sync",
                "head_type": "task",
                "label": "assigned to",
                "tail": "Asinu",
                "tail_type": "person",
                "score": 0.91,
            },
            {
                "head": "Obsidian Sync",
                "head_type": "task",
                "label": "blocked by",
                "tail": "Neo4j Migration",
                "tail_type": "issue",
                "score": 0.85,
            },
            {
                "head": "Asinu",
                "head_type": "person",
                "label": "works on",
                "tail": "low conf noise",
                "tail_type": "project",
                "score": 0.20,
            },
        ],
    }

    result = map_glinerel_to_payload(
        raw_output,
        source="meeting_2026_12_04",
        timestamp="2026-12-04T14:00:00Z",
        entity_threshold=0.45,
        relation_threshold=0.45,
    )

    # Low-confidence noise filtered out
    entity_pairs = {(e.type, e.name) for e in result.payload.entities}
    assert entity_pairs == {
        ("Person", "Asinu"),
        ("Task", "Obsidian Sync"),
        ("Issue", "Neo4j Migration"),
    }

    assert len(result.payload.relationships) == 2
    rel_triples = [
        (r.from_entity.type, r.from_entity.name, r.type, r.to_entity.type, r.to_entity.name)
        for r in result.payload.relationships
    ]
    assert ("Task", "Obsidian Sync", "ASSIGNED_TO", "Person", "Asinu") in rel_triples
    assert ("Task", "Obsidian Sync", "BLOCKED_BY", "Issue", "Neo4j Migration") in rel_triples
    assert result.warnings == []


def test_map_glinerel_auto_flips_reversed_direction():
    """GLiNEREL often extracts (Person, 'assigned to', Task) whereas schema requires Task -> Person."""
    raw_output = {
        "entities": [
            {"text": "Sarah", "label": "person", "score": 0.95},
            {"text": "API Refactor", "label": "task", "score": 0.90},
        ],
        "relations": [
            {
                "head": "Sarah",
                "head_type": "person",
                "label": "assigned to",
                "tail": "API Refactor",
                "tail_type": "task",
                "score": 0.89,
            }
        ],
    }

    result = map_glinerel_to_payload(raw_output, source="test_flip")

    assert len(result.payload.relationships) == 1
    rel = result.payload.relationships[0]
    assert rel.type == "ASSIGNED_TO"
    assert rel.from_entity.type == "Task"
    assert rel.from_entity.name == "API Refactor"
    assert rel.to_entity.type == "Person"
    assert rel.to_entity.name == "Sarah"
    assert result.relations[0].direction_flipped is True
    assert len(result.warnings) == 1


def test_map_glinerel_pii_separation_and_private_tagging():
    raw_output = {
        "entities": [
            {"text": "Sarah Perera", "label": "person", "score": 0.97, "start": 0, "end": 12},
            {
                "text": "sarah@example.com",
                "label": "email address",
                "score": 0.99,
                "start": 25,
                "end": 42,
            },
            {
                "text": "MySuperSecret123!",
                "label": "password",
                "score": 0.95,
                "start": 60,
                "end": 77,
            },
        ],
        "relations": [],
    }

    result = map_glinerel_to_payload(raw_output, source="private_note")

    # PII strings must NOT become standalone graph entities
    assert len(result.payload.entities) == 1
    person = result.payload.entities[0]
    assert person.type == "Person"
    assert person.name == "Sarah Perera"
    assert person.props["sensitivity"] == "private"
    assert person.props["email"] == "sarah@example.com"
    # Credentials must NOT be attached to entity properties
    assert "password" not in person.props

    # PII detections are captured with redacted previews
    assert len(result.pii_detections) == 2
    categories = {p.category for p in result.pii_detections}
    assert categories == {"email", "credential"}
    for p in result.pii_detections:
        assert "MySuperSecret123!" not in p.redacted_preview
        assert "***" in p.redacted_preview


def test_map_glinerel_deduplicates_entities_keeping_highest_score():
    raw_output = {
        "entities": [
            {"text": "GraphRAG", "label": "project", "score": 0.60},
            {"text": "graphrag", "label": "project", "score": 0.94},
        ],
        "relations": [],
    }

    result = map_glinerel_to_payload(raw_output, source="dedup_test")
    assert len(result.payload.entities) == 1
    assert result.payload.entities[0].props["confidence"] == 0.94


def test_map_glinerel_empty_output():
    result = map_glinerel_to_payload({}, source="empty_test")
    assert result.payload.entities == []
    assert result.payload.relationships == []
    assert result.pii_detections == []
    assert len(DEFAULT_ENTITY_PROMPTS) > 0
    assert len(DEFAULT_RELATION_PROMPTS) > 0
