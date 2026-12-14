"""Unit tests for RP-29 conflict resolution, retractions, and ChangeLog persistence in ingest.py."""

import re
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from graph_schema.ingest import _ingest_payload_in_tx
from graph_schema.models import Entity, EntityRef, Payload, Relationship


class _FakeResult:
    def __init__(self, rows: Optional[List[Dict[str, Any]]] = None, counters: Optional[Dict[str, int]] = None):
        self._rows = rows or []
        c = counters or {}
        self._summary = SimpleNamespace(
            counters=SimpleNamespace(
                nodes_created=c.get("nodes_created", 0),
                relationships_created=c.get("relationships_created", 0),
                relationships_deleted=c.get("relationships_deleted", 0),
            )
        )

    def __iter__(self):
        return iter(self._rows)

    def single(self):
        return self._rows[0] if self._rows else None

    def consume(self):
        return self._summary


class _FakeGraphTx:
    """Minimal in-memory Neo4j transaction simulator for testing _ingest_payload_in_tx."""

    def __init__(self) -> None:
        self.nodes: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self.edges: Dict[Tuple[str, str, str, str, str], Dict[str, Any]] = {}
        self.changelogs: List[Dict[str, Any]] = []

    def run(self, query: str, **params: Any) -> _FakeResult:
        q = " ".join(query.split())

        # 1. ChangeLog creation
        if q.startswith("CREATE (cl:ChangeLog"):
            self.changelogs.append(dict(params))
            return _FakeResult()

        # 2. Load keys for label
        m_load = re.match(r"MATCH \(n:(\w+)\) RETURN n\.key AS key", q)
        if m_load:
            lbl = m_load.group(1)
            rows = [
                {"key": k, "name": p.get("name", k), "aliases": p.get("aliases", [])}
                for (l, k), p in self.nodes.items()
                if l == lbl
            ]
            return _FakeResult(rows)

        # 3. Fetch existing node props
        m_props = re.match(r"MATCH \(n:(\w+) \{key: \$key\}\) RETURN properties\(n\) AS props", q)
        if m_props:
            lbl = m_props.group(1)
            key = params["key"]
            if (lbl, key) in self.nodes:
                return _FakeResult([{"props": dict(self.nodes[(lbl, key)])}])
            return _FakeResult([])

        # 4. Soft tombstone entity retraction
        m_retract = re.match(r"MATCH \(n:(\w+) \{key: \$key\}\) SET n\.retracted = true", q)
        if m_retract:
            lbl = m_retract.group(1)
            key = params["key"]
            if (lbl, key) in self.nodes:
                self.nodes[(lbl, key)]["retracted"] = True
                self.nodes[(lbl, key)]["status"] = "cancelled"
                self.nodes[(lbl, key)]["retracted_by"] = params.get("source")
            return _FakeResult()

        # 5. MERGE node
        m_merge = re.match(r"MERGE \(n:(\w+) \{key: \$key\}\)", q)
        if m_merge:
            lbl = m_merge.group(1)
            key = params["key"]
            created = 0
            if (lbl, key) not in self.nodes:
                self.nodes[(lbl, key)] = {"key": key, "name": params.get("name", key)}
                created = 1
            if "props" in params and isinstance(params["props"], dict):
                self.nodes[(lbl, key)].update(params["props"])
            return _FakeResult(counters={"nodes_created": created})

        # 6. Single-valued edge conflict check
        m_sv = re.match(r"MATCH \(a:(\w+) \{key: \$from_key\}\)-\[r:(\w+)\]->\(c\) WHERE c\.key <> \$to_key", q)
        if m_sv:
            from_lbl, rel_type = m_sv.group(1), m_sv.group(2)
            from_key, to_key = params["from_key"], params["to_key"]
            rows = []
            for (fl, fk, rt, tl, tk), eprops in self.edges.items():
                if fl == from_lbl and fk == from_key and rt == rel_type and tk != to_key:
                    target_node = self.nodes.get((tl, tk), {})
                    rows.append({
                        "old_key": tk,
                        "old_name": target_node.get("name", tk),
                        "old_conf": eprops.get("confidence"),
                        "old_ts": eprops.get("event_timestamp"),
                    })
            return _FakeResult(rows)

        # 7. Delete single-valued old edge
        m_sv_del = re.match(r"MATCH \(a:(\w+) \{key: \$from_key\}\)-\[r:(\w+)\]->\(c \{key: \$old_key\}\) DELETE r", q)
        if m_sv_del:
            from_lbl, rel_type = m_sv_del.group(1), m_sv_del.group(2)
            from_key, old_key = params["from_key"], params["old_key"]
            to_del = [k for k in self.edges if k[0] == from_lbl and k[1] == from_key and k[2] == rel_type and k[4] == old_key]
            for k in to_del:
                del self.edges[k]
            return _FakeResult(counters={"relationships_deleted": len(to_del)})

        # 8. Semantic contradiction check
        m_opp = re.match(r"MATCH \(a:(\w+) \{key: \$from_key\}\)-\[r:(\w+)\]->\(b:(\w+) \{key: \$to_key\}\) RETURN r\.confidence", q)
        if m_opp:
            fl, rt, tl = m_opp.group(1), m_opp.group(2), m_opp.group(3)
            ekey = (fl, params["from_key"], rt, tl, params["to_key"])
            if ekey in self.edges:
                ep = self.edges[ekey]
                return _FakeResult([{"old_conf": ep.get("confidence"), "old_ts": ep.get("event_timestamp")}])
            return _FakeResult([])

        # 9. Delete specific relationship (retraction or semantic contradiction)
        m_del_rel = re.match(r"MATCH \(a:(\w+) \{key: \$from_key\}\)-\[r:(\w+)\]->\(b:(\w+) \{key: \$to_key\}\) DELETE r", q)
        if m_del_rel:
            fl, rt, tl = m_del_rel.group(1), m_del_rel.group(2), m_del_rel.group(3)
            ekey = (fl, params["from_key"], rt, tl, params["to_key"])
            deleted = 1 if ekey in self.edges else 0
            if deleted:
                del self.edges[ekey]
            return _FakeResult(counters={"relationships_deleted": deleted})

        # 10. Merge relationship edge (normal or provenance)
        m_rel = re.search(r"MERGE \(\w+\)-\[r:(\w+)\]->\(\w+\)", q)
        if m_rel:
            rt = m_rel.group(1)
            # Extract labels from MATCH clauses
            matches = re.findall(r"MATCH \(\w+:(\w+) \{key: \$(\w+)\}\)", q)
            if len(matches) == 2:
                (l1, p1), (l2, p2) = matches
                if rt == "MENTIONS" and l1 == "Conversation":
                    ekey = (l1, params[p1], rt, l2, params[p2])
                else:
                    ekey = (l1, params[p1], rt, l2, params[p2])
                created = 0 if ekey in self.edges else 1
                self.edges.setdefault(ekey, {}).update(params.get("props") or {})
                return _FakeResult(counters={"relationships_created": created})

        return _FakeResult()


def test_entity_and_relationship_retraction_creates_tombstone_and_changelog():
    tx = _FakeGraphTx()

    # Step 1: Ingest Task + DUE_ON Deadline
    p1 = Payload(
        source="convo_1",
        timestamp="2026-10-15T10:00:00Z",
        entities=[
            Entity(type="Task", name="Benchmark Ollama 8B", props={"status": "open", "priority": "high"}),
            Entity(type="Deadline", name="2026-10-21", props={"date": "2026-10-21"}),
        ],
        relationships=[
            Relationship(
                from_entity=EntityRef(type="Task", name="Benchmark Ollama 8B"),
                type="DUE_ON",
                to_entity=EntityRef(type="Deadline", name="2026-10-21"),
                props={"confidence": 0.95},
            )
        ],
    )
    _ingest_payload_in_tx(tx, p1)
    assert ("Task", "benchmark ollama 8b") in tx.nodes
    assert ("Task", "benchmark ollama 8b", "DUE_ON", "Deadline", "2026-10-21") in tx.edges

    # Step 2: Retract Task + DUE_ON edge (mirrors 04_cancellation.json)
    p2 = Payload(
        source="task_cancellation_20261016",
        timestamp="2026-10-16T11:00:00Z",
        entities=[Entity(type="Task", name="Benchmark Ollama 8B", op="retract")],
        relationships=[
            Relationship(
                from_entity=EntityRef(type="Task", name="Benchmark Ollama 8B"),
                type="DUE_ON",
                to_entity=EntityRef(type="Deadline", name="2026-10-21"),
                op="retract",
            )
        ],
    )
    res2 = _ingest_payload_in_tx(tx, p2)

    assert res2.nodes_retracted == 1
    assert res2.edges_retracted == 1
    assert tx.nodes[("Task", "benchmark ollama 8b")]["retracted"] is True
    assert tx.nodes[("Task", "benchmark ollama 8b")]["status"] == "cancelled"
    assert ("Task", "benchmark ollama 8b", "DUE_ON", "Deadline", "2026-10-21") not in tx.edges
    assert len(tx.changelogs) == 2
    assert {c["conflict_kind"] for c in tx.changelogs} == {"entity_retraction", "relationship_retraction"}


def test_property_conflict_and_stale_rejection_in_tx():
    tx = _FakeGraphTx()

    # High-confidence recent fact
    p1 = Payload(
        source="recent_sync",
        timestamp="2026-10-15T10:00:00Z",
        entities=[
            Entity(type="Task", name="Order birthday cake", props={"priority": "urgent", "confidence": 0.95}),
        ],
    )
    _ingest_payload_in_tx(tx, p1)

    # Stale out-of-order replay tries to set priority back to 'low'
    p_stale = Payload(
        source="stale_replay",
        timestamp="2026-10-12T10:00:00Z",
        entities=[
            Entity(type="Task", name="Order birthday cake", op="add", props={"priority": "low", "confidence": 0.85}),
        ],
    )
    res_stale = _ingest_payload_in_tx(tx, p_stale, conflict_policy="hybrid")

    assert res_stale.conflicts_rejected == 1
    assert tx.nodes[("Task", "order birthday cake")]["priority"] == "urgent"
    assert tx.changelogs[-1]["resolution"] == "kept_existing"


def test_semantic_contradiction_attended_vs_absent_from():
    tx = _FakeGraphTx()

    p1 = Payload(
        source="meeting_notes_v1",
        timestamp="2026-10-18T10:00:00Z",
        entities=[
            Entity(type="Person", name="David Miller"),
            Entity(type="Meeting", name="Sprint Sync", props={"date": "2026-10-18"}),
        ],
        relationships=[
            Relationship(
                from_entity=EntityRef(type="Person", name="David Miller"),
                type="ATTENDED",
                to_entity=EntityRef(type="Meeting", name="Sprint Sync"),
                props={"confidence": 0.85},
            )
        ],
    )
    _ingest_payload_in_tx(tx, p1)
    assert ("Person", "david miller", "ATTENDED", "Meeting", "sprint sync 2026-10-18") in tx.edges

    # Correction: David Miller was actually ABSENT_FROM Sprint Sync
    p2 = Payload(
        source="meeting_notes_v2",
        timestamp="2026-10-18T12:00:00Z",
        entities=[
            Entity(type="Person", name="David Miller"),
            Entity(type="Meeting", name="Sprint Sync", props={"date": "2026-10-18"}),
        ],
        relationships=[
            Relationship(
                from_entity=EntityRef(type="Person", name="David Miller"),
                type="ABSENT_FROM",
                to_entity=EntityRef(type="Meeting", name="Sprint Sync"),
                props={"confidence": 0.95},
            )
        ],
    )
    res2 = _ingest_payload_in_tx(tx, p2)

    assert res2.edges_replaced == 1
    assert res2.conflicts_resolved == 1
    assert ("Person", "david miller", "ATTENDED", "Meeting", "sprint sync 2026-10-18") not in tx.edges
    assert ("Person", "david miller", "ABSENT_FROM", "Meeting", "sprint sync 2026-10-18") in tx.edges
    assert any(c["conflict_kind"] == "semantic_contradiction" for c in tx.changelogs)
