"""Live SauerkrautLM-GLiNEREL integration tests.

Run explicitly with:
    ./venv/bin/pytest -m glinerel -v
"""

import pytest

from extractor.glinerel_extractor import ExtractorConfig, GLiNERelExtractor


@pytest.mark.glinerel
def test_live_glinerel_extracts_work_graph_and_pii():
    """Verify live SauerkrautLM-GLiNEREL-314m extracts entities, relations, and PII locally."""
    extractor = GLiNERelExtractor(config=ExtractorConfig(model_name="314m"))
    text = (
        "Asinu leads the Knowledge Graph project at InnoTech Labs. "
        "The Obsidian Sync task is assigned to Asinu and is blocked by the Neo4j Migration issue. "
        "Reach Asinu at asinu@innotech.lk."
    )

    result = extractor.extract(text=text, source="integration_glinerel_live")

    assert result.latency_ms > 0
    entity_names_by_type = {(e.type, e.name.lower()) for e in result.payload.entities}
    assert ("Person", "asinu") in entity_names_by_type
    assert ("Organization", "innotech labs") in entity_names_by_type

    rel_types = {r.type for r in result.payload.relationships}
    assert "WORKS_AT" in rel_types or "LEADS" in rel_types
    assert "ASSIGNED_TO" in rel_types
    assert "BLOCKED_BY" in rel_types

    # PII email must be detected & person tagged private
    assert any(p.category == "email" for p in result.pii_detections)
    asinu_ent = next(e for e in result.payload.entities if e.type == "Person" and e.name.lower() == "asinu")
    assert asinu_ent.props.get("sensitivity") == "private"


@pytest.mark.glinerel
def test_live_glinerel_redacts_pii():
    """Verify live PII redaction masks email addresses cleanly."""
    extractor = GLiNERelExtractor(config=ExtractorConfig(model_name="314m"))
    redacted = extractor.redact_pii("Please email asinu@innotech.lk for updates.")
    assert "asinu@innotech.lk" not in redacted
    assert "[" in redacted


@pytest.mark.glinerel
@pytest.mark.integration
def test_live_glinerel_to_neo4j_dry_run():
    """End-to-end test: Raw Text -> SauerkrautLM-GLiNEREL -> Neo4j dry-run transaction."""
    from graph_schema.ingest import ingest_payload
    from graph_schema.schema import get_driver

    try:
        driver = get_driver()
        driver.verify_connectivity()
        driver.close()
    except Exception as exc:
        pytest.skip(f"Neo4j is not running locally: {exc}")

    extractor = GLiNERelExtractor(config=ExtractorConfig(model_name="314m"))
    extraction = extractor.extract(
        text="Sarah Chen leads the Core AI project at InnoTech Labs.",
        source="integration_glinerel_neo4j_dry_run",
    )
    ingest_res = ingest_payload(extraction.payload, dry_run=True)
    assert ingest_res.nodes_created + ingest_res.nodes_merged >= 2
