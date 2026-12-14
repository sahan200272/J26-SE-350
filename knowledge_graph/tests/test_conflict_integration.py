"""End-to-end RP-29 integration tests using sample correction & cancellation payloads."""

import json
from pathlib import Path
from fastapi.testclient import TestClient
import pytest

from graph_schema.ingest import _ingest_payload_in_tx, ingest_payload
from graph_schema.models import Payload
from tests.test_ingest_conflicts import _FakeGraphTx
import main

PAYLOADS_DIR = Path(__file__).resolve().parent.parent / "sample_data" / "payloads"
client = TestClient(main.app)


def test_sample_correction_and_cancellation_payloads_end_to_end():
    """Replay real 02_personal_party -> 03_correction -> 04_cancellation fixtures."""
    tx = _FakeGraphTx()

    p_office = Payload(**json.loads((PAYLOADS_DIR / "01_office_meeting.json").read_text(encoding="utf-8")))
    p_party = Payload(**json.loads((PAYLOADS_DIR / "02_personal_party.json").read_text(encoding="utf-8")))
    p_corr = Payload(**json.loads((PAYLOADS_DIR / "03_correction.json").read_text(encoding="utf-8")))
    p_cancel = Payload(**json.loads((PAYLOADS_DIR / "04_cancellation.json").read_text(encoding="utf-8")))

    _ingest_payload_in_tx(tx, p_office)
    _ingest_payload_in_tx(tx, p_party)

    # Apply 03_correction.json: reschedules Event date, escalates Task priority, replaces DUE_ON deadline
    res_corr = _ingest_payload_in_tx(tx, p_corr, conflict_policy="hybrid")
    assert res_corr.conflicts_resolved >= 1
    assert tx.nodes[("Task", "order birthday cake")]["priority"] == "urgent"
    assert tx.nodes[("Event", "maya birthday celebration")]["date"] == "2026-10-25"
    assert ("Task", "order birthday cake", "DUE_ON", "Deadline", "2026-10-23") in tx.edges

    # Apply 04_cancellation.json: soft-tombstones Benchmark Ollama 8B latency & retracts DUE_ON
    res_cancel = _ingest_payload_in_tx(tx, p_cancel, conflict_policy="hybrid")
    assert res_cancel.nodes_retracted == 1
    assert tx.nodes[("Task", "benchmark ollama 8b latency")]["retracted"] is True
    assert tx.nodes[("Task", "benchmark ollama 8b latency")]["status"] == "cancelled"
    assert any(c["conflict_kind"] == "entity_retraction" for c in tx.changelogs)


def test_demo_ui_includes_conflict_audit_tab():
    resp = client.get("/demo")
    assert resp.status_code == 200
    html = resp.text
    assert "Conflict &amp; Change Log" in html
    assert "loadConflictHistory()" in html
    assert "restoreEntity(" in html


@pytest.mark.integration
def test_live_neo4j_conflict_and_retract_dry_run():
    """Verify live Neo4j executes correction & retraction dry-run without errors."""
    from graph_schema.schema import get_driver

    try:
        driver = get_driver()
        driver.verify_connectivity()
        driver.close()
    except Exception as exc:
        pytest.skip(f"Neo4j is not running locally: {exc}")

    p_corr = Payload(**json.loads((PAYLOADS_DIR / "03_correction.json").read_text(encoding="utf-8")))
    res = ingest_payload(p_corr, dry_run=True, conflict_policy="hybrid")
    assert res.nodes_created + res.nodes_merged >= 1
