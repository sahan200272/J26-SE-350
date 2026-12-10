"""Unit tests for the SauerkrautLM-GLiNEREL extractor engine (fast, mocked model)."""

from typing import Any, Dict, List

from extractor.glinerel_extractor import (
    DEFAULT_MODEL_ID,
    ExtractorConfig,
    GLiNERelExtractor,
    chunk_text,
    resolve_model_id,
)


class _StubGLiNERelModel:
    """Minimal stub matching the exact glinerel_fast.GLiNERel return schema."""

    def __init__(self, responses: List[Dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: List[Dict[str, Any]] = []

    def extract(self, texts, entities=None, relations=None, **kwargs):
        self.calls.append({"texts": texts, "entities": entities, "relations": relations, **kwargs})
        if isinstance(texts, str):
            return self.responses[0]
        return self.responses[: len(texts)]

    def redact(self, text: str, labels=None, threshold: float = 0.5, **kwargs) -> str:
        return text.replace("asinu@example.com", "[EMAIL_ADDRESS]")


def test_resolve_model_id_aliases():
    assert resolve_model_id(None) == DEFAULT_MODEL_ID
    assert resolve_model_id("314m") == "VAGOsolutions/SauerkrautLM-GLiNEREL-314m"
    assert resolve_model_id("128M") == "VAGOsolutions/SauerkrautLM-GLiNEREL-128m"
    assert resolve_model_id("72m") == "VAGOsolutions/SauerkrautLM-GLiNEREL-72m"
    assert resolve_model_id("/local/path/model") == "/local/path/model"


def test_chunk_text_short_and_long_preserves_offsets():
    short = "Asinu works on GraphRAG."
    assert chunk_text(short, max_chars=200) == [(0, short)]
    assert chunk_text("   ") == []

    long_text = (
        "Sentence one introduces Asinu and the Knowledge Graph project. "
        "Sentence two mentions Obsidian Sync is due on Friday. "
        "Sentence three explains Neo4j schema constraints."
    )
    chunks = chunk_text(long_text, max_chars=80, overlap_sentences=1)
    assert len(chunks) >= 2
    for offset, chunk_str in chunks:
        assert long_text[offset : offset + len(chunk_str)] == chunk_str


def test_extractor_handles_glinerel_fast_span_dict_format():
    """Verify exact glinerel-fast output shape: head/tail are {text, start, end} dicts."""
    stub_output = {
        "entities": [
            {"label": "person", "text": "Asinu", "start": 0, "end": 5, "score": 0.97},
            {"label": "task", "text": "Obsidian Sync", "start": 18, "end": 31, "score": 0.93},
            {"label": "email address", "text": "asinu@example.com", "start": 45, "end": 62, "score": 0.98},
        ],
        "relations": [
            {
                "label": "assigned to",
                "head": {"text": "Asinu", "start": 0, "end": 5},
                "tail": {"text": "Obsidian Sync", "start": 18, "end": 31},
                "score": 0.88,
            }
        ],
    }
    stub = _StubGLiNERelModel([stub_output])
    extractor = GLiNERelExtractor(config=ExtractorConfig(model_name="314m"), model=stub)

    res = extractor.extract(
        "Asinu is handling Obsidian Sync. Contact is asinu@example.com.",
        source="unit_test_span",
    )

    # Single-pass dict includes both KG entity labels and PII labels with separate thresholds
    passed_entities = stub.calls[0]["entities"]
    assert isinstance(passed_entities, dict)
    assert passed_entities["person"] == 0.45
    assert passed_entities["email address"] == 0.55

    # Entity + relation direction repaired to Task -> Person
    assert len(res.payload.relationships) == 1
    rel = res.payload.relationships[0]
    assert rel.type == "ASSIGNED_TO"
    assert rel.from_entity.type == "Task"
    assert rel.from_entity.name == "Obsidian Sync"
    assert rel.to_entity.type == "Person"
    assert rel.to_entity.name == "Asinu"

    # PII separated & person marked private
    assert len(res.pii_detections) == 1
    person = next(e for e in res.payload.entities if e.type == "Person")
    assert person.props["sensitivity"] == "private"
    assert person.props["email"] == "asinu@example.com"


def test_extractor_multi_chunk_shifts_offsets():
    text = (
        "Sarah leads Core AI. "
        "Meanwhile, Nimal works on Mobile Client."
    )
    chunk_responses = [
        {
            "entities": [
                {"label": "person", "text": "Sarah", "start": 0, "end": 5, "score": 0.95},
                {"label": "project", "text": "Core AI", "start": 12, "end": 19, "score": 0.92},
            ],
            "relations": [
                {
                    "label": "leads",
                    "head": {"text": "Sarah", "start": 0, "end": 5},
                    "tail": {"text": "Core AI", "start": 12, "end": 19},
                    "score": 0.90,
                }
            ],
        },
        {
            "entities": [
                {"label": "person", "text": "Nimal", "start": 11, "end": 16, "score": 0.94},
                {"label": "project", "text": "Mobile Client", "start": 26, "end": 39, "score": 0.91},
            ],
            "relations": [
                {
                    "label": "works on",
                    "head": {"text": "Nimal", "start": 11, "end": 16},
                    "tail": {"text": "Mobile Client", "start": 26, "end": 39},
                    "score": 0.89,
                }
            ],
        },
    ]
    stub = _StubGLiNERelModel(chunk_responses)
    cfg = ExtractorConfig(max_chunk_chars=30, chunk_overlap_sentences=0)
    extractor = GLiNERelExtractor(config=cfg, model=stub)

    res = extractor.extract(text, source="multi_chunk_test")
    assert len(res.payload.entities) == 4
    assert len(res.payload.relationships) == 2

    # Second chunk spans should have been shifted into full-text coordinates
    nimal_span = next(s for s in res.entities if s.text == "Nimal")
    assert nimal_span.start is not None and nimal_span.start > 20
    assert text[nimal_span.start : nimal_span.end] == "Nimal"


def test_extractor_redact_pii():
    stub = _StubGLiNERelModel([])
    extractor = GLiNERelExtractor(model=stub)
    redacted = extractor.redact_pii("Email me at asinu@example.com")
    assert redacted == "Email me at [EMAIL_ADDRESS]"


def test_extractor_infers_missing_entity_type_from_relation_schema():
    """If GLiNEREL predicts relation ('Obsidian Sync task', 'assigned to', 'Asinu')
    without emitting an entity span for 'Obsidian Sync task', schema inference promotes
    it to Task so ASSIGNED_TO and subsequent BLOCKED_BY stay schema-valid."""
    stub_output = {
        "entities": [
            {"label": "person", "text": "Asinu", "start": 40, "end": 45, "score": 0.99},
            {"label": "issue", "text": "Neo4j Migration", "start": 65, "end": 80, "score": 0.85},
        ],
        "relations": [
            {
                "label": "assigned to",
                "head": {"text": "Obsidian Sync task", "start": 0, "end": 18},
                "tail": {"text": "Asinu", "start": 40, "end": 45},
                "score": 0.78,
            },
            {
                "label": "blocked by",
                "head": {"text": "Obsidian Sync task", "start": 0, "end": 18},
                "tail": {"text": "Neo4j Migration", "start": 65, "end": 80},
                "score": 0.72,
            },
        ],
    }
    extractor = GLiNERelExtractor(model=_StubGLiNERelModel([stub_output]))
    res = extractor.extract("Obsidian Sync task is assigned to Asinu and blocked by Neo4j Migration.")

    rel_triples = {
        (r.from_entity.type, r.from_entity.name, r.type, r.to_entity.type, r.to_entity.name)
        for r in res.payload.relationships
    }
    assert ("Task", "Obsidian Sync task", "ASSIGNED_TO", "Person", "Asinu") in rel_triples
    assert ("Task", "Obsidian Sync task", "BLOCKED_BY", "Issue", "Neo4j Migration") in rel_triples
