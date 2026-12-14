"""Unit tests for the RP-29 conflict detection and resolution policy engine."""

from graph_schema.conflict_resolver import (
    get_opposing_relationship,
    parse_iso_timestamp,
    resolve_edge_conflict,
    resolve_property_conflicts,
)


def test_opposing_relationship_lookup():
    assert get_opposing_relationship("ATTENDED") == "ABSENT_FROM"
    assert get_opposing_relationship("ABSENT_FROM") == "ATTENDED"
    assert get_opposing_relationship("LIKES") == "DISLIKES"
    assert get_opposing_relationship("DISLIKES") == "LIKES"
    assert get_opposing_relationship("AGREES_WITH") == "DISAGREES_WITH"
    assert get_opposing_relationship("WORKS_ON") is None


def test_parse_iso_timestamp_variants():
    dt1 = parse_iso_timestamp("2026-10-15T09:00:00Z")
    dt2 = parse_iso_timestamp("2026-10-16T09:00:00+00:00")
    assert dt1 is not None and dt2 is not None
    assert dt2 > dt1
    assert parse_iso_timestamp("not-a-date") is None


def test_hybrid_policy_explicit_update_wins():
    outcome = resolve_property_conflicts(
        existing_props={"priority": "medium", "status": "open", "confidence": 0.90},
        incoming_props={"priority": "urgent"},
        entity_label="Task",
        entity_key="order birthday cake",
        op="update",
        existing_timestamp="2026-10-14T10:00:00Z",
        incoming_timestamp="2026-10-15T09:00:00Z",
        source="03_correction",
        policy="hybrid",
    )

    assert outcome.merged_props["priority"] == "urgent"
    assert outcome.rejected_keys == []
    assert len(outcome.conflicts) == 1
    assert outcome.conflicts[0].resolution == "accepted_incoming"
    assert outcome.conflicts[0].old_value == "medium"
    assert outcome.conflicts[0].new_value == "urgent"


def test_hybrid_policy_blocks_stale_replay_overwrite():
    outcome = resolve_property_conflicts(
        existing_props={"date": "2026-10-25", "confidence": 0.90},
        incoming_props={"date": "2026-10-20"},
        entity_label="Event",
        entity_key="maya birthday celebration",
        op="add",
        existing_timestamp="2026-10-15T09:00:00Z",
        incoming_timestamp="2026-10-10T09:00:00Z",
        source="stale_replay",
        policy="hybrid",
    )

    assert "date" not in outcome.merged_props
    assert outcome.rejected_keys == ["date"]
    assert len(outcome.conflicts) == 1
    assert outcome.conflicts[0].resolution == "kept_existing"


def test_hybrid_policy_confidence_guard_blocks_noisy_overwrite():
    """A much lower-confidence incoming extraction (0.45) must not clobber a high-confidence fact (0.95)."""
    outcome = resolve_property_conflicts(
        existing_props={"status": "done", "confidence": 0.95},
        incoming_props={"status": "open", "confidence": 0.45},
        entity_label="Task",
        entity_key="obsidian sync",
        op="add",
        existing_timestamp="2026-10-14T10:00:00Z",
        incoming_timestamp="2026-10-15T10:00:00Z",
        policy="hybrid",
    )

    assert "status" not in outcome.merged_props
    assert outcome.rejected_keys == ["status"]
    assert outcome.conflicts[0].resolution == "kept_existing"
    assert "confidence guard" in outcome.conflicts[0].reason


def test_aliases_merge_additively_without_conflict():
    outcome = resolve_property_conflicts(
        existing_props={"aliases": ["Sarah", "Saza"], "title": "Engineer"},
        incoming_props={"aliases": ["Saza", "Sarah C."]},
        entity_label="Person",
        entity_key="sarah chen",
        op="add",
    )

    assert outcome.merged_props["aliases"] == ["Sarah", "Saza", "Sarah C."]
    assert outcome.conflicts == []


def test_confidence_wins_and_recency_wins_policies():
    # confidence_wins keeps higher confidence even when incoming is newer
    c_out = resolve_property_conflicts(
        existing_props={"priority": "high", "confidence": 0.95},
        incoming_props={"priority": "low", "confidence": 0.70},
        entity_label="Task",
        entity_key="task a",
        existing_timestamp="2026-10-10T10:00:00Z",
        incoming_timestamp="2026-10-15T10:00:00Z",
        policy="confidence_wins",
    )
    assert c_out.rejected_keys == ["priority"]

    # recency_wins accepts newer timestamp even when confidence is lower
    r_out = resolve_property_conflicts(
        existing_props={"priority": "high", "confidence": 0.95},
        incoming_props={"priority": "low", "confidence": 0.70},
        entity_label="Task",
        entity_key="task a",
        existing_timestamp="2026-10-10T10:00:00Z",
        incoming_timestamp="2026-10-15T10:00:00Z",
        policy="recency_wins",
    )
    assert r_out.merged_props["priority"] == "low"


def test_resolve_edge_conflict_semantic_contradiction_and_single_valued():
    # Newer semantic contradiction (ATTENDED -> ABSENT_FROM) replaces old edge
    should_replace, rec = resolve_edge_conflict(
        "semantic_contradiction",
        from_label="Person",
        from_key="david miller",
        existing_rel_type="ATTENDED",
        existing_target="Weekly Sync",
        incoming_rel_type="ABSENT_FROM",
        incoming_target="Weekly Sync",
        existing_timestamp="2026-10-10T09:00:00Z",
        incoming_timestamp="2026-10-11T09:00:00Z",
        existing_confidence=0.85,
        incoming_confidence=0.90,
        source="correction_convo",
        policy="hybrid",
    )
    assert should_replace is True
    assert rec.resolution == "replaced"
    assert rec.conflict_kind == "semantic_contradiction"

    # Stale single-valued edge (DUE_ON) is rejected
    should_replace_stale, rec_stale = resolve_edge_conflict(
        "single_valued_edge",
        from_label="Task",
        from_key="order birthday cake",
        existing_rel_type="DUE_ON",
        existing_target="2026-10-25",
        incoming_rel_type="DUE_ON",
        incoming_target="2026-10-20",
        existing_timestamp="2026-10-15T09:00:00Z",
        incoming_timestamp="2026-10-12T09:00:00Z",
        policy="hybrid",
    )
    assert should_replace_stale is False
    assert rec_stale.resolution == "kept_existing"
