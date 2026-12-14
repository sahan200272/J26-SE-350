"""Conflict audit queries and tombstone restore operations for Neo4j (RP-29)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
import uuid

from neo4j import Driver

from graph_schema.models import ALLOWED_NODE_LABELS, ALLOWED_STATUSES, normalize_key
from graph_schema.schema import get_driver
from graphrag.retriever import _sanitize_prop_value


def get_conflict_history(
    limit: int = 50,
    entity_key: Optional[str] = None,
    conflict_kind: Optional[str] = None,
    driver: Optional[Driver] = None,
) -> Dict[str, Any]:
    """Return recent :ChangeLog conflict/retraction records plus summary counts."""
    close_driver = False
    if driver is None:
        driver = get_driver()
        close_driver = True

    clean_key = normalize_key(entity_key) if entity_key and entity_key.strip() else None
    clean_kind = conflict_kind.strip() if conflict_kind and conflict_kind.strip() else None

    query = """
    MATCH (cl:ChangeLog)
    WHERE ($entity_key IS NULL OR toLower(cl.entity_key) = $entity_key)
      AND ($conflict_kind IS NULL OR cl.conflict_kind = $conflict_kind)
    RETURN cl.id AS id,
           cl.conflict_kind AS conflict_kind,
           cl.entity_label AS entity_label,
           cl.entity_key AS entity_key,
           cl.field_or_rel AS field_or_rel,
           cl.old_value AS old_value,
           cl.new_value AS new_value,
           cl.resolution AS resolution,
           cl.policy AS policy,
           cl.reason AS reason,
           cl.source AS source,
           cl.event_timestamp AS event_timestamp,
           cl.recorded_at AS recorded_at
    ORDER BY cl.recorded_at DESC
    LIMIT $limit
    """

    summary_query = """
    MATCH (cl:ChangeLog)
    RETURN cl.conflict_kind AS kind, cl.resolution AS resolution, count(cl) AS cnt
    """

    records: List[Dict[str, Any]] = []
    by_kind: Dict[str, int] = {}
    by_resolution: Dict[str, int] = {}

    try:
        with driver.session() as session:
            for rec in session.run(
                query,
                entity_key=clean_key,
                conflict_kind=clean_kind,
                limit=limit,
            ):
                records.append({
                    "id": rec["id"],
                    "conflict_kind": rec["conflict_kind"],
                    "entity_label": rec["entity_label"],
                    "entity_key": rec["entity_key"],
                    "field_or_rel": rec["field_or_rel"],
                    "old_value": rec["old_value"],
                    "new_value": rec["new_value"],
                    "resolution": rec["resolution"],
                    "policy": rec["policy"],
                    "reason": rec["reason"],
                    "source": rec["source"],
                    "event_timestamp": _sanitize_prop_value(rec["event_timestamp"]),
                    "recorded_at": _sanitize_prop_value(rec["recorded_at"]),
                })

            for srec in session.run(summary_query):
                kind = str(srec["kind"] or "unknown")
                res = str(srec["resolution"] or "unknown")
                cnt = int(srec["cnt"] or 0)
                by_kind[kind] = by_kind.get(kind, 0) + cnt
                by_resolution[res] = by_resolution.get(res, 0) + cnt
    finally:
        if close_driver:
            driver.close()

    return {
        "total_logged": sum(by_kind.values()),
        "by_kind": by_kind,
        "by_resolution": by_resolution,
        "records": records,
    }


def get_retracted_entities(
    limit: int = 50,
    driver: Optional[Driver] = None,
) -> List[Dict[str, Any]]:
    """Return all soft-tombstoned entities currently marked retracted=true in Neo4j."""
    close_driver = False
    if driver is None:
        driver = get_driver()
        close_driver = True

    query = """
    MATCH (n)
    WHERE coalesce(n['retracted'], false) = true
      AND NOT n:ChangeLog
      AND NOT n:Conversation
    RETURN n.key AS key,
           coalesce(n.name, n.key) AS name,
           labels(n)[0] AS label,
           n.status AS status,
           n.retracted_at AS retracted_at,
           n.retracted_by AS retracted_by
    ORDER BY n.retracted_at DESC
    LIMIT $limit
    """

    items: List[Dict[str, Any]] = []
    try:
        with driver.session() as session:
            for rec in session.run(query, limit=limit):
                items.append({
                    "key": rec["key"],
                    "name": rec["name"],
                    "label": rec["label"],
                    "status": rec["status"],
                    "retracted_at": _sanitize_prop_value(rec["retracted_at"]),
                    "retracted_by": rec["retracted_by"],
                })
    finally:
        if close_driver:
            driver.close()

    return items


def restore_retracted_entity(
    label: str,
    key: str,
    new_status: str = "open",
    reason: str = "manual_restore",
    driver: Optional[Driver] = None,
) -> Dict[str, Any]:
    """Restore a soft-tombstoned entity back to active status and append a :ChangeLog entry."""
    if label not in ALLOWED_NODE_LABELS:
        raise ValueError(f"Invalid node label: {label}")
    clean_status = new_status.strip().lower()
    if clean_status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid status '{new_status}'. Allowed: {sorted(ALLOWED_STATUSES)}")

    norm_key = normalize_key(key)
    change_id = f"chg_{uuid.uuid4().hex[:12]}"

    close_driver = False
    if driver is None:
        driver = get_driver()
        close_driver = True

    restore_query = (
        f"MATCH (n:{label} {{key: $key}}) "
        f"WHERE coalesce(n['retracted'], false) = true "
        f"SET n.retracted = false, n.status = $status, n.restored_at = datetime(), n.updated_at = datetime() "
        f"WITH n "
        f"CREATE (cl:ChangeLog {{"
        f"  id: $change_id, conflict_kind: 'entity_retraction', entity_label: $label, "
        f"  entity_key: $key, field_or_rel: 'retracted', old_value: 'cancelled (tombstoned)', "
        f"  new_value: $status, resolution: 'accepted_incoming', policy: 'manual', "
        f"  reason: $reason, source: 'conflict_restore_api', recorded_at: datetime()"
        f"}})-[:AFFECTS]->(n) "
        f"RETURN n.key AS key, coalesce(n.name, n.key) AS name, n.status AS status"
    )

    try:
        with driver.session() as session:
            rec = session.run(
                restore_query,
                key=norm_key,
                status=clean_status,
                change_id=change_id,
                label=label,
                reason=reason,
            ).single()
            if not rec:
                return {
                    "restored": False,
                    "label": label,
                    "key": norm_key,
                    "message": f"No retracted {label} node found with key '{norm_key}'.",
                }
            return {
                "restored": True,
                "label": label,
                "key": rec["key"],
                "name": rec["name"],
                "status": rec["status"],
                "change_id": change_id,
            }
    finally:
        if close_driver:
            driver.close()
