"""Unit tests for the FastAPI GLiNEREL extraction and ingestion endpoints."""

from fastapi.testclient import TestClient

from extractor.glinerel_extractor import GLiNERelExtractor
from graph_schema.ingest import IngestResult
import main


class _StubModel:
    def extract(self, texts, entities=None, relations=None, **kwargs):
        return {
            "entities": [
                {"label": "person", "text": "Asinu", "start": 0, "end": 5, "score": 0.99},
                {"label": "project", "text": "Knowledge Graph", "start": 12, "end": 27, "score": 0.91},
                {"label": "email address", "text": "asinu@innotech.lk", "start": 40, "end": 57, "score": 0.98},
            ],
            "relations": [
                {
                    "label": "leads",
                    "head": {"text": "Asinu", "start": 0, "end": 5},
                    "tail": {"text": "Knowledge Graph", "start": 12, "end": 27},
                    "score": 0.87,
                }
            ],
        }

    def redact(self, text: str, labels=None, threshold: float = 0.5, **kwargs) -> str:
        return text.replace("asinu@innotech.lk", "[EMAIL_ADDRESS]")


client = TestClient(main.app)


def test_extract_text_endpoint(monkeypatch):
    stub_extractor = GLiNERelExtractor(model=_StubModel())
    monkeypatch.setattr(main, "get_extractor", lambda: stub_extractor)

    resp = client.post(
        "/extract/text",
        json={
            "text": "Asinu leads Knowledge Graph. Contact is asinu@innotech.lk.",
            "source": "api_test_extract",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["model_name"].endswith("SauerkrautLM-GLiNEREL-314m")
    assert len(body["payload"]["entities"]) == 2
    assert len(body["payload"]["relationships"]) == 1
    assert body["payload"]["relationships"][0]["type"] == "LEADS"
    assert len(body["pii_detections"]) == 1
    assert body["pii_detections"][0]["category"] == "email"


def test_ingest_text_endpoint(monkeypatch):
    stub_extractor = GLiNERelExtractor(model=_StubModel())
    monkeypatch.setattr(main, "get_extractor", lambda: stub_extractor)

    captured = {}

    def _fake_ingest(payload, dry_run=False):
        captured["payload"] = payload
        captured["dry_run"] = dry_run
        return IngestResult(
            nodes_created=len(payload.entities),
            edges_created=len(payload.relationships),
            touched={("Person", "asinu"), ("Project", "knowledge graph")},
        )

    monkeypatch.setattr(main, "ingest_payload", _fake_ingest)

    resp = client.post(
        "/ingest/text?dry_run=true",
        json={
            "text": "Asinu leads Knowledge Graph. Contact is asinu@innotech.lk.",
            "source": "api_test_ingest",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True
    assert captured["dry_run"] is True
    assert body["ingestion"]["nodes_created"] == 2
    assert body["ingestion"]["edges_created"] == 1
    assert len(body["extraction"]["payload"]["entities"]) == 2


def test_redact_pii_endpoint(monkeypatch):
    stub_extractor = GLiNERelExtractor(model=_StubModel())
    monkeypatch.setattr(main, "get_extractor", lambda: stub_extractor)

    resp = client.post(
        "/extract/redact",
        json={"text": "Reach Asinu at asinu@innotech.lk."},
    )
    assert resp.status_code == 200
    assert resp.json()["redacted_text"] == "Reach Asinu at [EMAIL_ADDRESS]."


def test_extract_text_rejects_blank_input():
    resp = client.post("/extract/text", json={"text": "   "})
    assert resp.status_code == 422

    resp2 = client.post("/ingest/text", json={"text": "   "})
    assert resp2.status_code == 422

    resp3 = client.post("/extract/redact", json={"text": "   "})
    assert resp3.status_code == 422


def test_demo_ui_includes_glinerel_panel():
    resp = client.get("/demo")
    assert resp.status_code == 200
    html = resp.text
    assert "SauerkrautLM-GLiNEREL" in html
    assert "rawTextInput" in html
    assert "runGlinerelExtract()" in html
    assert "runGlinerelIngest()" in html
