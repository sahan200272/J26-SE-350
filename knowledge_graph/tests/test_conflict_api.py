"""Unit tests for RP-29 FastAPI conflict audit, restore, and policy query endpoints."""

from fastapi.testclient import TestClient

from graph_schema.ingest import IngestResult
import main

client = TestClient(main.app)


def test_conflict_history_endpoint(monkeypatch):
    def _fake_history(limit=50, entity_key=None, conflict_kind=None):
        return {
            "total_logged": 2,
            "by_kind": {"property_conflict": 1, "entity_retraction": 1},
            "by_resolution": {"accepted_incoming": 1, "retracted": 1},
            "records": [
                {
                    "id": "chg_001",
                    "conflict_kind": "property_conflict",
                    "entity_label": "Task",
                    "entity_key": "order birthday cake",
                    "field_or_rel": "priority",
                    "old_value": "medium",
                    "new_value": "urgent",
                    "resolution": "accepted_incoming",
                    "policy": "hybrid",
                    "reason": "explicit op='update' took precedence",
                    "source": "03_correction",
                }
            ],
        }

    monkeypatch.setattr(main, "get_conflict_history", _fake_history)

    resp = client.get("/conflicts/history", params={"limit": 20, "conflict_kind": "property_conflict"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_logged"] == 2
    assert len(body["records"]) == 1
    assert body["records"][0]["field_or_rel"] == "priority"


def test_retracted_entities_endpoint(monkeypatch):
    monkeypatch.setattr(
        main,
        "get_retracted_entities",
        lambda limit=50: [
            {
                "key": "benchmark ollama 8b",
                "name": "Benchmark Ollama 8B",
                "label": "Task",
                "status": "cancelled",
                "retracted_at": "2026-10-16T11:00:00Z",
                "retracted_by": "task_cancellation_20261016",
            }
        ],
    )

    resp = client.get("/conflicts/retracted")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["retracted_entities"][0]["key"] == "benchmark ollama 8b"


def test_restore_entity_endpoint_success_and_validation(monkeypatch):
    monkeypatch.setattr(
        main,
        "restore_retracted_entity",
        lambda label, key, new_status="open", reason="manual_restore": {
            "restored": True,
            "label": label,
            "key": key,
            "name": "Benchmark Ollama 8B",
            "status": new_status,
            "change_id": "chg_restore123",
        },
    )

    resp = client.post(
        "/conflicts/restore",
        json={
            "label": "Task",
            "key": "benchmark ollama 8b",
            "new_status": "in progress",
            "reason": "reopened by user",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["restored"] is True
    assert body["status"] == "in progress"


def test_restore_entity_rejects_invalid_label():
    resp = client.post(
        "/conflicts/restore",
        json={"label": "InvalidLabel", "key": "x", "new_status": "open"},
    )
    assert resp.status_code == 422


def test_ingest_passes_conflict_policy_query_param(monkeypatch):
    captured = {}

    def _fake_ingest(payload, dry_run=False, conflict_policy=None):
        captured["policy"] = conflict_policy
        return IngestResult(nodes_merged=1, conflicts_rejected=1)

    monkeypatch.setattr(main, "ingest_payload", _fake_ingest)

    resp = client.post(
        "/ingest?conflict_policy=confidence_wins",
        json={"source": "policy_test", "entities": [{"type": "Task", "name": "Demo"}], "relationships": []},
    )
    assert resp.status_code == 200
    assert captured["policy"] == "confidence_wins"
    assert resp.json()["conflicts_rejected"] == 1
