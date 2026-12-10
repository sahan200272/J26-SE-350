"""Schema mapping and normalization between SauerkrautLM-GLiNEREL outputs and KG Payload."""

import logging
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from pydantic import BaseModel, Field

from graph_schema.models import (
    ALLOWED_DIRECTIONS,
    ALLOWED_NODE_LABELS,
    ALLOWED_RELATIONSHIP_TYPES,
    Entity,
    EntityRef,
    Payload,
    Relationship,
    is_valid_direction,
    normalize_key,
)

logger = logging.getLogger(__name__)

# Natural-language GLiNEREL prompt labels -> Knowledge Graph NodeLabel
ENTITY_PROMPT_TO_LABEL: Dict[str, str] = {
    "person": "Person",
    "team": "Team",
    "organization": "Organization",
    "company": "Organization",
    "project": "Project",
    "task": "Task",
    "goal": "Goal",
    "meeting": "Meeting",
    "decision": "Decision",
    "issue": "Issue",
    "bug": "Issue",
    "blocker": "Issue",
    "question": "Question",
    "idea": "Idea",
    "document": "Document",
    "tool": "Tool",
    "software": "Tool",
    "metric": "Metric",
    "deadline": "Deadline",
    "due date": "Deadline",
    "event": "Event",
    "location": "Location",
    "place": "Location",
    "topic": "Topic",
    "concept": "Concept",
    "preference": "Preference",
    "note": "Note",
    "item": "Item",
}

# Natural-language GLiNEREL relation prompts -> Knowledge Graph RelationshipType
RELATION_PROMPT_TO_TYPE: Dict[str, str] = {
    # Work & Meeting Layer
    "member of": "MEMBER_OF",
    "leads": "LEADS",
    "manages": "LEADS",
    "reports to": "REPORTS_TO",
    "collaborates with": "COLLABORATES_WITH",
    "attended": "ATTENDED",
    "absent from": "ABSENT_FROM",
    "assigned to": "ASSIGNED_TO",
    "requested by": "REQUESTED_BY",
    "works on": "WORKS_ON",
    "part of": "PART_OF",
    "depends on": "DEPENDS_ON",
    "blocked by": "BLOCKED_BY",
    "follow up of": "FOLLOW_UP_OF",
    "supports": "SUPPORTS",
    "due on": "DUE_ON",
    "scheduled on": "SCHEDULED_ON",
    "located at": "LOCATED_AT",
    "discussed": "DISCUSSED",
    "decided": "DECIDED",
    "raised": "RAISED",
    "proposed": "PROPOSED",
    "has issue": "HAS_ISSUE",
    "resolves": "RESOLVES",
    "answers": "ANSWERS",
    "supersedes": "SUPERSEDES",
    "agrees with": "AGREES_WITH",
    "disagrees with": "DISAGREES_WITH",
    "references": "REFERENCES",
    "uses": "USES",
    "has metric": "HAS_METRIC",
    "about": "ABOUT",
    "prefers": "PREFERS",
    "mentions": "MENTIONS",
    "related to": "RELATED_TO",
    # Personal & Everyday Layer
    "family of": "FAMILY_OF",
    "partner of": "PARTNER_OF",
    "spouse": "PARTNER_OF",
    "friend of": "FRIEND_OF",
    "works at": "WORKS_AT",
    "works for": "WORKS_AT",
    "lives in": "LIVES_IN",
    "likes": "LIKES",
    "dislikes": "DISLIKES",
    "owns": "OWNS",
    "plans": "PLANS",
}

# PII prompt labels handled separately so sensitive credentials/identifiers are never
# created as public graph nodes.
PII_PROMPT_TO_CATEGORY: Dict[str, str] = {
    "email address": "email",
    "email": "email",
    "phone number": "phone",
    "phone": "phone",
    "date of birth": "birthday",
    "birthday": "birthday",
    "home address": "address",
    "credit card number": "financial",
    "bank account": "financial",
    "national id": "government_id",
    "passport number": "government_id",
    "password": "credential",
    "api key": "credential",
}

# Focused default prompt sets aligned with Tier 1 + core Tier 2 KG schema.
# Keeping default prompt lists compact improves zero-shot precision & encoder speed.
DEFAULT_ENTITY_PROMPTS: List[str] = [
    "person",
    "team",
    "organization",
    "project",
    "task",
    "meeting",
    "decision",
    "issue",
    "question",
    "deadline",
    "location",
    "document",
    "tool",
    "event",
    "goal",
]

DEFAULT_RELATION_PROMPTS: List[str] = [
    "assigned to",
    "works on",
    "works at",
    "member of",
    "leads",
    "part of",
    "blocked by",
    "depends on",
    "due on",
    "scheduled on",
    "attended",
    "located at",
    "lives in",
    "decided",
    "raised",
    "requested by",
    "uses",
    "discussed",
    "has issue",
    "resolves",
    "family of",
    "friend of",
    "partner of",
    "collaborates with",
    "owns",
    "plans",
]

DEFAULT_PII_PROMPTS: List[str] = [
    "email address",
    "phone number",
    "date of birth",
    "home address",
    "credit card number",
    "national id",
    "password",
]

# PII categories that can safely be linked as private metadata when explicitly allowed
SENSITIVE_PII_CATEGORIES: Set[str] = {"financial", "government_id", "credential", "address"}


class ExtractedEntitySpan(BaseModel):
    """Normalized raw entity span returned by GLiNEREL."""

    text: str
    raw_label: str
    kg_label: str
    score: float = Field(ge=0.0, le=1.0)
    start: Optional[int] = None
    end: Optional[int] = None


class ExtractedRelationSpan(BaseModel):
    """Normalized raw relation triple returned by GLiNEREL."""

    head: str
    head_type: str
    raw_label: str
    kg_type: str
    tail: str
    tail_type: str
    score: float = Field(ge=0.0, le=1.0)
    direction_flipped: bool = False


class PIIDetection(BaseModel):
    """Detected PII span with category and redacted preview."""

    category: str
    raw_label: str
    score: float = Field(ge=0.0, le=1.0)
    start: Optional[int] = None
    end: Optional[int] = None
    redacted_preview: str


class ExtractionResult(BaseModel):
    """Structured result of running GLiNEREL extraction and mapping to KG Payload."""

    model_name: str
    latency_ms: float = 0.0
    entities: List[ExtractedEntitySpan] = Field(default_factory=list)
    relations: List[ExtractedRelationSpan] = Field(default_factory=list)
    pii_detections: List[PIIDetection] = Field(default_factory=list)
    payload: Payload
    warnings: List[str] = Field(default_factory=list)


def _redact_text(text: str) -> str:
    """Create a safe redacted preview of a PII string for logs/API responses."""
    cleaned = text.strip()
    if len(cleaned) <= 4:
        return "***"
    return f"{cleaned[:2]}***{cleaned[-2:]}"


def resolve_entity_label(raw_label: str) -> Optional[str]:
    """Map a GLiNEREL entity prompt label to a Knowledge Graph NodeLabel.

    Returns None if the label is a PII category (handled separately).
    """
    normalized = raw_label.strip().lower()
    if normalized in PII_PROMPT_TO_CATEGORY:
        return None
    if normalized in ENTITY_PROMPT_TO_LABEL:
        return ENTITY_PROMPT_TO_LABEL[normalized]
    # Direct match against canonical KG labels (case-insensitive)
    for kg_label in ALLOWED_NODE_LABELS:
        if kg_label.lower() == normalized:
            return kg_label
    return "Concept"


def resolve_relation_type(raw_label: str) -> str:
    """Map a GLiNEREL relation prompt label to a Knowledge Graph RelationshipType."""
    normalized = raw_label.strip().lower().replace("_", " ")
    if normalized in RELATION_PROMPT_TO_TYPE:
        return RELATION_PROMPT_TO_TYPE[normalized]
    upper_candidate = raw_label.strip().upper().replace(" ", "_")
    if upper_candidate in ALLOWED_RELATIONSHIP_TYPES:
        return upper_candidate
    return "RELATED_TO"


def _extract_field(item: Any, *keys: str, default: Any = None) -> Any:
    """Safely read attribute or dict key across glinerel-fast / dict variants."""
    for key in keys:
        if isinstance(item, dict) and key in item and item[key] is not None:
            return item[key]
        if hasattr(item, key):
            val = getattr(item, key)
            if val is not None:
                return val
    return default


def _infer_missing_endpoint_types(
    rel_type: str,
    head_label: Optional[str],
    tail_label: Optional[str],
) -> Tuple[str, str]:
    """Infer missing (None) relation endpoint labels from ALLOWED_DIRECTIONS when unambiguous.

    Example: GLiNEREL predicts relation ('Obsidian Sync task', ASSIGNED_TO, 'Asinu')
    where 'Asinu' is known as Person, while 'Obsidian Sync task' was not emitted as an
    explicit entity span. Since ALLOWED_DIRECTIONS['ASSIGNED_TO'] = ({'Task'}, {'Person'}),
    we infer head_label = 'Task' instead of degrading to 'Concept' + 'RELATED_TO'.
    """
    if rel_type in ALLOWED_DIRECTIONS:
        from_rule, to_rule = ALLOWED_DIRECTIONS[rel_type]
        if head_label is None and isinstance(from_rule, set) and len(from_rule) == 1:
            head_label = next(iter(from_rule))
        if tail_label is None and isinstance(to_rule, set) and len(to_rule) == 1:
            tail_label = next(iter(to_rule))
        # Also check reversed orientation if one side matches the opposite rule uniquely
        if head_label is None and tail_label is not None:
            if isinstance(from_rule, set) and tail_label in from_rule and isinstance(to_rule, set) and len(to_rule) == 1:
                head_label = next(iter(to_rule))
        if tail_label is None and head_label is not None:
            if isinstance(to_rule, set) and head_label in to_rule and isinstance(from_rule, set) and len(from_rule) == 1:
                tail_label = next(iter(from_rule))
    return (head_label or "Concept", tail_label or "Concept")


def _extract_endpoint(rel: Any, side: str) -> Tuple[str, Optional[str], Optional[int], Optional[int]]:
    """Extract (entity_text, optional_type, start, end) from a GLiNEREL relation head or tail."""
    raw_val = _extract_field(rel, side, f"{side}_text", f"{side}_entity")
    raw_type = _extract_field(rel, f"{side}_type", f"{side}_label")

    if isinstance(raw_val, dict):
        text = str(raw_val.get("text") or raw_val.get("name") or "").strip()
        if not raw_type:
            raw_type = raw_val.get("label") or raw_val.get("type")
        start = raw_val.get("start")
        end = raw_val.get("end")
        return (
            text,
            str(raw_type).strip() if raw_type else None,
            int(start) if start is not None else None,
            int(end) if end is not None else None,
        )

    text = str(raw_val or "").strip()
    return text, str(raw_type).strip() if raw_type else None, None, None


def map_glinerel_to_payload(
    raw_output: Dict[str, Any],
    source: str,
    timestamp: Optional[str] = None,
    entity_threshold: float = 0.45,
    relation_threshold: float = 0.45,
    pii_threshold: float = 0.55,
    model_name: str = "VAGOsolutions/SauerkrautLM-GLiNEREL-314m",
    latency_ms: float = 0.0,
) -> ExtractionResult:
    """Convert raw SauerkrautLM-GLiNEREL output into a validated KG Payload.

    Features:
    - Filters entity, relation, and PII spans by confidence thresholds.
    - Separates PII detections from public entities and tags nearby/detected
      privacy-sensitive entities with sensitivity='private'.
    - Deduplicates entities by (kg_label, normalized_key), keeping highest score.
    - Auto-flips relation direction when GLiNEREL predicts (A, R, B) that violates
      ALLOWED_DIRECTIONS while (B, R, A) is schema-valid (e.g. Person->Task for ASSIGNED_TO).
    """
    raw_entities: Sequence[Any] = raw_output.get("entities") or []
    raw_relations: Sequence[Any] = raw_output.get("relations") or []

    extracted_entities: List[ExtractedEntitySpan] = []
    extracted_relations: List[ExtractedRelationSpan] = []
    pii_detections: List[PIIDetection] = []
    warnings: List[str] = []

    # Deduplicated KG entities: (kg_label, norm_key) -> (Entity, best_score)
    entity_registry: Dict[Tuple[str, str], Tuple[Entity, float]] = {}
    # Name lookup for resolving relation endpoint types when omitted: norm_key -> (kg_label, canonical_name)
    name_to_entity: Dict[str, Tuple[str, str]] = {}
    # Exact character-span lookup for glinerel-fast {"head": {"text", "start", "end"}} outputs
    span_to_entity: Dict[Tuple[int, int], Tuple[str, str]] = {}
    # Track PII character spans and normalized values so relations touching PII are skipped
    pii_span_offsets: Set[Tuple[int, int]] = set()
    pii_norm_texts: Set[str] = set()
    # Track PII positions so nearby Person entities can be flagged private
    pii_spans: List[Tuple[str, str, Optional[int], Optional[int]]] = []

    for raw_ent in raw_entities:
        text = str(_extract_field(raw_ent, "text", "span", "name", default="")).strip()
        raw_label = str(_extract_field(raw_ent, "label", "type", default="")).strip()
        score = float(_extract_field(raw_ent, "score", "confidence", default=1.0))
        start = _extract_field(raw_ent, "start", "start_idx")
        end = _extract_field(raw_ent, "end", "end_idx")

        if not text or not raw_label:
            continue

        norm_label = raw_label.lower()

        # Check PII category first
        if norm_label in PII_PROMPT_TO_CATEGORY:
            if score < pii_threshold:
                continue
            category = PII_PROMPT_TO_CATEGORY[norm_label]
            pii_detections.append(
                PIIDetection(
                    category=category,
                    raw_label=raw_label,
                    score=round(score, 4),
                    start=int(start) if start is not None else None,
                    end=int(end) if end is not None else None,
                    redacted_preview=_redact_text(text),
                )
            )
            pii_spans.append((category, text, start, end))
            pii_norm_texts.add(normalize_key(text))
            if start is not None and end is not None:
                pii_span_offsets.add((int(start), int(end)))
            continue

        if score < entity_threshold:
            continue

        kg_label = resolve_entity_label(raw_label) or "Concept"
        extracted_entities.append(
            ExtractedEntitySpan(
                text=text,
                raw_label=raw_label,
                kg_label=kg_label,
                score=round(score, 4),
                start=int(start) if start is not None else None,
                end=int(end) if end is not None else None,
            )
        )

        norm_key = normalize_key(text)
        reg_key = (kg_label, norm_key)
        props: Dict[str, Any] = {"confidence": round(score, 4)}
        if kg_label == "Concept" and norm_label != "concept":
            props["original_type"] = raw_label

        existing = entity_registry.get(reg_key)
        if existing is None or score > existing[1]:
            entity_registry[reg_key] = (
                Entity(type=kg_label, name=text, props=props, op="add"),
                score,
            )

        # Keep highest-confidence label mapping per normalized text and exact span
        if norm_key not in name_to_entity:
            name_to_entity[norm_key] = (kg_label, text)
        if start is not None and end is not None:
            span_to_entity[(int(start), int(end))] = (kg_label, text)

    # Privacy tagging: if PII was detected in the text, mark Person entities
    # closest to contact/sensitive PII as sensitivity='private'.
    if pii_spans:
        person_spans = [
            e for e in extracted_entities if e.kg_label == "Person"
        ]
        for category, raw_pii_text, pii_start, _pii_end in pii_spans:
            target_person_key: Optional[Tuple[str, str]] = None
            if person_spans and pii_start is not None:
                # Find nearest Person span in the text (within 120 characters)
                candidates = [
                    (abs((p.start or 0) - pii_start), p)
                    for p in person_spans
                    if p.start is not None and abs(p.start - pii_start) <= 120
                ]
                if candidates:
                    candidates.sort(key=lambda pair: pair[0])
                    nearest = candidates[0][1]
                    target_person_key = ("Person", normalize_key(nearest.text))
            elif len(person_spans) == 1:
                target_person_key = ("Person", normalize_key(person_spans[0].text))

            if target_person_key and target_person_key in entity_registry:
                person_ent, best_score = entity_registry[target_person_key]
                updated_props = dict(person_ent.props)
                updated_props["sensitivity"] = "private"
                if category in {"email", "phone", "birthday"}:
                    updated_props[category] = raw_pii_text
                entity_registry[target_person_key] = (
                    Entity(
                        type=person_ent.type,
                        name=person_ent.name,
                        props=updated_props,
                        op=person_ent.op,
                    ),
                    best_score,
                )

    # Map relationships with schema direction validation & smart reversal
    relationships: List[Relationship] = []
    seen_rels: Set[Tuple[str, str, str, str, str]] = set()

    for raw_rel in raw_relations:
        score = float(_extract_field(raw_rel, "score", "confidence", default=1.0))
        if score < relation_threshold:
            continue

        raw_rel_label = str(_extract_field(raw_rel, "label", "relation", "type", default="")).strip()
        if not raw_rel_label:
            continue

        head_text, head_raw_type, head_start, head_end = _extract_endpoint(raw_rel, "head")
        tail_text, tail_raw_type, tail_start, tail_end = _extract_endpoint(raw_rel, "tail")

        if not head_text or not tail_text:
            continue

        # Resolve endpoint KG labels
        head_norm = normalize_key(head_text)
        tail_norm = normalize_key(tail_text)

        # Skip relations involving raw PII spans (avoid creating public nodes for PII)
        if (head_raw_type and head_raw_type.lower() in PII_PROMPT_TO_CATEGORY) or (
            head_start is not None and head_end is not None and (head_start, head_end) in pii_span_offsets
        ) or (head_norm in pii_norm_texts and head_norm not in name_to_entity):
            continue
        if (tail_raw_type and tail_raw_type.lower() in PII_PROMPT_TO_CATEGORY) or (
            tail_start is not None and tail_end is not None and (tail_start, tail_end) in pii_span_offsets
        ) or (tail_norm in pii_norm_texts and tail_norm not in name_to_entity):
            continue

        if head_raw_type:
            head_resolved: Optional[str] = resolve_entity_label(head_raw_type) or "Concept"
        elif head_start is not None and head_end is not None and (head_start, head_end) in span_to_entity:
            head_resolved, head_text = span_to_entity[(head_start, head_end)]
        elif head_norm in name_to_entity:
            head_resolved, head_text = name_to_entity[head_norm]
        else:
            head_resolved = None

        if tail_raw_type:
            tail_resolved: Optional[str] = resolve_entity_label(tail_raw_type) or "Concept"
        elif tail_start is not None and tail_end is not None and (tail_start, tail_end) in span_to_entity:
            tail_resolved, tail_text = span_to_entity[(tail_start, tail_end)]
        elif tail_norm in name_to_entity:
            tail_resolved, tail_text = name_to_entity[tail_norm]
        else:
            tail_resolved = None

        kg_rel_type = resolve_relation_type(raw_rel_label)
        head_kg_label, tail_kg_label = _infer_missing_endpoint_types(
            kg_rel_type, head_resolved, tail_resolved
        )

        # Register newly inferred entity types so subsequent relations reuse the exact type
        if head_resolved is None and head_kg_label != "Concept" and head_norm not in name_to_entity:
            name_to_entity[head_norm] = (head_kg_label, head_text)
        if tail_resolved is None and tail_kg_label != "Concept" and tail_norm not in name_to_entity:
            name_to_entity[tail_norm] = (tail_kg_label, tail_text)

        direction_flipped = False

        # Smart direction repair: if (head -> tail) is invalid for kg_rel_type,
        # check whether flipping to (tail -> head) satisfies ALLOWED_DIRECTIONS.
        if kg_rel_type != "RELATED_TO" and not is_valid_direction(
            kg_rel_type, head_kg_label, tail_kg_label
        ):
            if is_valid_direction(kg_rel_type, tail_kg_label, head_kg_label):
                head_text, tail_text = tail_text, head_text
                head_kg_label, tail_kg_label = tail_kg_label, head_kg_label
                head_norm, tail_norm = tail_norm, head_norm
                direction_flipped = True
                warnings.append(
                    f"Auto-flipped '{kg_rel_type}' direction to "
                    f"{head_kg_label}({head_text}) -> {tail_kg_label}({tail_text})."
                )

        # Ensure both endpoints exist in entity_registry
        for lbl, txt, nkey in [
            (head_kg_label, head_text, head_norm),
            (tail_kg_label, tail_text, tail_norm),
        ]:
            if (lbl, nkey) not in entity_registry:
                entity_registry[(lbl, nkey)] = (
                    Entity(type=lbl, name=txt, props={"confidence": round(score, 4)}, op="add"),
                    score,
                )

        dedup_key = (head_kg_label, head_norm, kg_rel_type, tail_kg_label, tail_norm)
        if dedup_key in seen_rels:
            continue
        seen_rels.add(dedup_key)

        rel_props: Dict[str, Any] = {"confidence": round(score, 4)}
        if kg_rel_type == "RELATED_TO":
            rel_props["label"] = raw_rel_label

        rel_obj = Relationship(
            from_entity=EntityRef(type=head_kg_label, name=head_text),
            type=kg_rel_type,
            to_entity=EntityRef(type=tail_kg_label, name=tail_text),
            props=rel_props,
            op="add",
        )
        relationships.append(rel_obj)

        extracted_relations.append(
            ExtractedRelationSpan(
                head=head_text,
                head_type=head_kg_label,
                raw_label=raw_rel_label,
                kg_type=rel_obj.type,
                tail=tail_text,
                tail_type=tail_kg_label,
                score=round(score, 4),
                direction_flipped=direction_flipped,
            )
        )

    entities = [ent for ent, _ in entity_registry.values()]
    payload = Payload(
        source=source,
        timestamp=timestamp,
        entities=entities,
        relationships=relationships,
    )

    return ExtractionResult(
        model_name=model_name,
        latency_ms=round(latency_ms, 2),
        entities=extracted_entities,
        relations=extracted_relations,
        pii_detections=pii_detections,
        payload=payload,
        warnings=warnings,
    )
