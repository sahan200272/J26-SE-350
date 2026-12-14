"""Conflict detection and resolution policy engine for Knowledge Graph updates (RP-29)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import os
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

ConflictPolicy = Literal["hybrid", "recency_wins", "confidence_wins"]
ConflictKind = Literal[
    "property_conflict",
    "single_valued_edge",
    "semantic_contradiction",
    "entity_retraction",
    "relationship_retraction",
]
ResolutionAction = Literal["accepted_incoming", "kept_existing", "replaced", "retracted"]

DEFAULT_CONFLICT_POLICY: ConflictPolicy = "hybrid"
VALID_POLICIES: Set[str] = {"hybrid", "recency_wins", "confidence_wins"}

# Confidence gap above which a much higher-confidence existing value resists a noisy update
CONFIDENCE_GUARD_DELTA: float = 0.30

# Mutually exclusive relationship pairs between the same (from, to) entities
OPPOSING_RELATIONSHIPS: Dict[str, str] = {
    "ATTENDED": "ABSENT_FROM",
    "ABSENT_FROM": "ATTENDED",
    "LIKES": "DISLIKES",
    "DISLIKES": "LIKES",
    "AGREES_WITH": "DISAGREES_WITH",
    "DISAGREES_WITH": "AGREES_WITH",
}

# System/meta keys handled separately (not treated as domain property conflicts)
NON_CONFLICT_PROP_KEYS: Set[str] = {
    "key",
    "name",
    "created_at",
    "updated_at",
    "aliases",
    "confidence",
    "timestamp",
    "retracted",
    "retracted_at",
    "retracted_by",
    "restored_at",
}


def get_default_policy() -> ConflictPolicy:
    """Read default conflict resolution policy from environment (defaults to 'hybrid')."""
    raw = os.getenv("KG_CONFLICT_POLICY", DEFAULT_CONFLICT_POLICY).strip().lower()
    if raw in VALID_POLICIES:
        return raw  # type: ignore[return-value]
    return DEFAULT_CONFLICT_POLICY


def get_opposing_relationship(rel_type: str) -> Optional[str]:
    """Return the semantically contradictory relationship type if one exists."""
    return OPPOSING_RELATIONSHIPS.get(rel_type)


def parse_iso_timestamp(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 string or Neo4j/Python datetime into a UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if hasattr(value, "to_native"):
        try:
            native = value.to_native()
            if isinstance(native, datetime):
                return native if native.tzinfo is not None else native.replace(tzinfo=timezone.utc)
        except Exception:
            pass

    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass
class ConflictRecord:
    """Audit record describing a detected graph conflict or retraction decision."""

    conflict_kind: ConflictKind
    entity_label: str
    entity_key: str
    field_or_rel: str
    old_value: Any
    new_value: Any
    resolution: ResolutionAction
    policy: ConflictPolicy
    reason: str
    source: str = ""
    timestamp: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conflict_kind": self.conflict_kind,
            "entity_label": self.entity_label,
            "entity_key": self.entity_key,
            "field_or_rel": self.field_or_rel,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "resolution": self.resolution,
            "policy": self.policy,
            "reason": self.reason,
            "source": self.source,
            "timestamp": self.timestamp,
        }


@dataclass
class PropertyMergeOutcome:
    """Result of resolving property-level updates between existing and incoming entity props."""

    merged_props: Dict[str, Any] = field(default_factory=dict)
    conflicts: List[ConflictRecord] = field(default_factory=list)
    rejected_keys: List[str] = field(default_factory=list)


def _decide_winner(
    *,
    op: str,
    existing_ts: Optional[datetime],
    incoming_ts: Optional[datetime],
    existing_conf: float,
    incoming_conf: float,
    policy: ConflictPolicy,
) -> Tuple[bool, str]:
    """Core decision function: returns ``(incoming_wins, human_readable_reason)``."""
    if policy == "confidence_wins":
        if incoming_conf > existing_conf:
            return True, f"incoming confidence ({incoming_conf:.2f}) > existing ({existing_conf:.2f})"
        if incoming_conf < existing_conf:
            return False, f"existing confidence ({existing_conf:.2f}) > incoming ({incoming_conf:.2f})"
        if existing_ts and incoming_ts and incoming_ts < existing_ts:
            return False, "equal confidence; existing timestamp is newer"
        return True, "equal confidence; accepted incoming"

    if policy == "recency_wins":
        if existing_ts and incoming_ts:
            if incoming_ts > existing_ts:
                return True, "incoming timestamp is newer"
            if incoming_ts < existing_ts:
                return False, "existing timestamp is newer (stale incoming ignored)"
        if op == "update":
            return True, "explicit op='update' accepted"
        if incoming_conf < existing_conf:
            return False, f"tie timestamp; existing confidence ({existing_conf:.2f}) > incoming ({incoming_conf:.2f})"
        return True, "recency tie; accepted incoming"

    # Default: "hybrid" policy (explicit update + recency + confidence guard)
    if op == "update":
        if existing_ts and incoming_ts and incoming_ts < existing_ts and incoming_conf < existing_conf:
            return (
                False,
                "explicit update rejected: incoming is both older and lower confidence than existing",
            )
        return True, "explicit op='update' took precedence"

    if existing_ts and incoming_ts:
        if incoming_ts < existing_ts:
            return False, "stale incoming timestamp (< existing) rejected by hybrid policy"
        if incoming_ts > existing_ts:
            if (existing_conf - incoming_conf) >= CONFIDENCE_GUARD_DELTA:
                return (
                    False,
                    f"confidence guard blocked newer low-confidence value "
                    f"({incoming_conf:.2f} vs existing {existing_conf:.2f})",
                )
            return True, "newer timestamp accepted within confidence guard"

    # Equal or missing timestamps -> compare confidence
    if incoming_conf < existing_conf:
        return False, f"existing confidence ({existing_conf:.2f}) > incoming ({incoming_conf:.2f})"
    return True, f"incoming confidence ({incoming_conf:.2f}) >= existing ({existing_conf:.2f})"


def resolve_property_conflicts(
    existing_props: Dict[str, Any],
    incoming_props: Dict[str, Any],
    *,
    entity_label: str,
    entity_key: str,
    op: str = "add",
    existing_timestamp: Any = None,
    incoming_timestamp: Any = None,
    existing_confidence: Optional[float] = None,
    incoming_confidence: Optional[float] = None,
    source: str = "",
    policy: ConflictPolicy = DEFAULT_CONFLICT_POLICY,
) -> PropertyMergeOutcome:
    """Resolve property conflicts between an existing Neo4j node and an incoming Entity.

    - Non-conflicting / new properties are always accepted.
    - ``aliases`` are merged additively (preserving order, no duplicates).
    - Conflicting domain properties are resolved via ``policy`` and logged as ConflictRecords.
    """
    outcome = PropertyMergeOutcome()
    ex_ts = parse_iso_timestamp(existing_timestamp or existing_props.get("updated_at"))
    in_ts = parse_iso_timestamp(incoming_timestamp or incoming_props.get("timestamp"))

    ex_conf = float(
        existing_confidence
        if existing_confidence is not None
        else existing_props.get("confidence", 0.85)
    )
    in_conf = float(
        incoming_confidence
        if incoming_confidence is not None
        else incoming_props.get("confidence", 0.85)
    )
    ts_str = str(incoming_timestamp) if incoming_timestamp else None

    for prop_key, new_val in incoming_props.items():
        if new_val is None or new_val == "":
            continue

        # Merge aliases additively without overwriting existing aliases
        if prop_key == "aliases":
            existing_aliases = existing_props.get("aliases") or []
            merged_aliases: List[str] = (
                [str(a) for a in existing_aliases] if isinstance(existing_aliases, list) else []
            )
            incoming_list = new_val if isinstance(new_val, list) else [new_val]
            for alias in incoming_list:
                alias_str = str(alias).strip()
                if alias_str and alias_str not in merged_aliases:
                    merged_aliases.append(alias_str)
            outcome.merged_props["aliases"] = merged_aliases
            continue

        # Keep highest confidence score on the entity
        if prop_key == "confidence":
            outcome.merged_props["confidence"] = round(max(ex_conf, float(new_val)), 4)
            continue

        if prop_key in NON_CONFLICT_PROP_KEYS or prop_key not in existing_props:
            outcome.merged_props[prop_key] = new_val
            continue

        old_val = existing_props.get(prop_key)
        if old_val is None or old_val == "" or old_val == new_val:
            outcome.merged_props[prop_key] = new_val
            continue

        # Genuine property conflict detected
        incoming_wins, reason = _decide_winner(
            op=op,
            existing_ts=ex_ts,
            incoming_ts=in_ts,
            existing_conf=ex_conf,
            incoming_conf=in_conf,
            policy=policy,
        )

        if incoming_wins:
            outcome.merged_props[prop_key] = new_val
            action: ResolutionAction = "accepted_incoming"
        else:
            outcome.rejected_keys.append(prop_key)
            action = "kept_existing"

        outcome.conflicts.append(
            ConflictRecord(
                conflict_kind="property_conflict",
                entity_label=entity_label,
                entity_key=entity_key,
                field_or_rel=prop_key,
                old_value=old_val,
                new_value=new_val,
                resolution=action,
                policy=policy,
                reason=reason,
                source=source,
                timestamp=ts_str,
            )
        )

    return outcome


def resolve_edge_conflict(
    conflict_kind: Literal["single_valued_edge", "semantic_contradiction"],
    *,
    from_label: str,
    from_key: str,
    existing_rel_type: str,
    existing_target: str,
    incoming_rel_type: str,
    incoming_target: str,
    op: str = "add",
    existing_timestamp: Any = None,
    incoming_timestamp: Any = None,
    existing_confidence: Optional[float] = None,
    incoming_confidence: Optional[float] = None,
    source: str = "",
    policy: ConflictPolicy = DEFAULT_CONFLICT_POLICY,
) -> Tuple[bool, ConflictRecord]:
    """Decide whether an incoming edge should replace a conflicting existing edge."""
    ex_ts = parse_iso_timestamp(existing_timestamp)
    in_ts = parse_iso_timestamp(incoming_timestamp)
    ex_conf = float(existing_confidence if existing_confidence is not None else 0.85)
    in_conf = float(incoming_confidence if incoming_confidence is not None else 0.85)

    incoming_wins, reason = _decide_winner(
        op=op,
        existing_ts=ex_ts,
        incoming_ts=in_ts,
        existing_conf=ex_conf,
        incoming_conf=in_conf,
        policy=policy,
    )

    old_desc = f"{existing_rel_type} -> {existing_target}"
    new_desc = f"{incoming_rel_type} -> {incoming_target}"
    record = ConflictRecord(
        conflict_kind=conflict_kind,
        entity_label=from_label,
        entity_key=from_key,
        field_or_rel=incoming_rel_type,
        old_value=old_desc,
        new_value=new_desc,
        resolution="replaced" if incoming_wins else "kept_existing",
        policy=policy,
        reason=reason,
        source=source,
        timestamp=str(incoming_timestamp) if incoming_timestamp else None,
    )
    return incoming_wins, record
