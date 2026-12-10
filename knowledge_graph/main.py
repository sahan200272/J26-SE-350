"""FastAPI Ingestion Service for Knowledge Graph.

IMPORTANT PRIVACY NOTE:
This service processes conversation payloads that may contain sensitive entity
and interaction data. To ensure privacy, this service MUST ALWAYS be bound to
localhost (127.0.0.1) and NEVER to 0.0.0.0 or public network interfaces.

Run command:
    uvicorn main:app --host 127.0.0.1 --port 8000
"""

from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from extractor.glinerel_extractor import get_extractor
from extractor.schema_mapper import ExtractionResult
from graph_schema.adapters import triples_to_payload
from graph_schema.ingest import IngestResult, ingest_payload
from graph_schema.models import Payload
from graph_schema.schema import get_driver
from graphrag.baseline_keyword import compare_retrieval
from graphrag.context_builder import get_pending_items_context
from graphrag.demo_ui import DEMO_HTML, get_graph_snapshot
from graphrag.models import RetrievalRequest, RetrievalResult
from graphrag.retriever import retrieve_subgraph

app = FastAPI(
    title="Knowledge Graph & GraphRAG API",
    description="Automated graph construction (SauerkrautLM-GLiNEREL), entity ingestion, and multi-hop GraphRAG retrieval service bound strictly to 127.0.0.1.",
    version="1.2.0",
)


class TriplesRequest(BaseModel):
    source: str
    timestamp: Optional[str] = None
    triples: List[Any] = Field(default_factory=list)


class TextExtractRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Raw conversation transcript or personal note text.")
    source: str = Field(default="glinerel_api", description="Source identifier for provenance.")
    timestamp: Optional[str] = Field(default=None, description="Optional ISO-8601 timestamp.")
    entity_prompts: Optional[List[str]] = Field(default=None, description="Optional custom entity labels.")
    relation_prompts: Optional[List[str]] = Field(default=None, description="Optional custom relation labels.")
    enable_pii: bool = Field(default=True, description="Enable built-in PII detection & privacy tagging.")
    entity_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    relation_threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class RedactRequest(BaseModel):
    text: str = Field(..., min_length=1, description="Text to scan and redact PII spans from.")
    pii_prompts: Optional[List[str]] = Field(default=None, description="Optional custom PII label list.")
    threshold: Optional[float] = Field(default=None, ge=0.0, le=1.0)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
@app.get("/demo", response_class=HTMLResponse, tags=["Demo UI"])
def demo_dashboard() -> HTMLResponse:
    """Serve the interactive Knowledge Graph & Multi-Hop GraphRAG Demo Dashboard."""
    return HTMLResponse(content=DEMO_HTML)


@app.get("/graph/snapshot", tags=["Demo UI"])
def graph_snapshot_endpoint(
    limit: int = Query(default=120, ge=1, le=500),
    include_private: bool = Query(default=False, description="Include private nodes in snapshot"),
    keys: Optional[str] = Query(default=None, description="Comma-separated node keys to filter snapshot"),
) -> Dict[str, Any]:
    """Return a live snapshot of Neo4j nodes, edges, and label counts for 2D visualization."""
    try:
        key_list = [k.strip() for k in keys.split(",") if k.strip()] if keys else None
        return get_graph_snapshot(limit=limit, include_private=include_private, keys=key_list)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/health")
def health_check() -> Dict[str, Any]:
    """Check service health and Neo4j connectivity."""
    try:
        driver = get_driver()
        driver.verify_connectivity()
        driver.close()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        return {"status": "degraded", "database": str(exc)}


@app.post("/ingest")
def ingest_endpoint(
    payload: Payload,
    dry_run: bool = Query(default=False, description="Run ingestion in rolled-back transaction"),
) -> Dict[str, Any]:
    """Ingest a validated graph Payload."""
    try:
        result: IngestResult = ingest_payload(payload, dry_run=dry_run)
        return result.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/ingest/triples")
def ingest_triples_endpoint(
    req: TriplesRequest,
    dry_run: bool = Query(default=False, description="Run ingestion in rolled-back transaction"),
) -> Dict[str, Any]:
    """Convert triples to Payload and ingest."""
    try:
        payload = triples_to_payload(req.triples, source=req.source, timestamp=req.timestamp)
        result: IngestResult = ingest_payload(payload, dry_run=dry_run)
        return result.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/extract/text", response_model=ExtractionResult, tags=["GLiNEREL Extractor"])
def extract_text_endpoint(req: TextExtractRequest) -> ExtractionResult:
    """Run local SauerkrautLM-GLiNEREL extraction on raw text without mutating Neo4j."""
    if not req.text.strip():
        raise HTTPException(status_code=422, detail="text must not be blank")
    try:
        extractor = get_extractor()
        return extractor.extract(
            text=req.text,
            source=req.source,
            timestamp=req.timestamp,
            entity_prompts=req.entity_prompts,
            relation_prompts=req.relation_prompts,
            enable_pii=req.enable_pii,
            entity_threshold=req.entity_threshold,
            relation_threshold=req.relation_threshold,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/ingest/text", tags=["GLiNEREL Extractor"])
def ingest_text_endpoint(
    req: TextExtractRequest,
    dry_run: bool = Query(default=False, description="Run Neo4j ingestion in rolled-back transaction"),
) -> Dict[str, Any]:
    """End-to-end local pipeline: Raw Text -> SauerkrautLM-GLiNEREL -> Neo4j Knowledge Graph."""
    if not req.text.strip():
        raise HTTPException(status_code=422, detail="text must not be blank")
    try:
        extractor = get_extractor()
        extraction: ExtractionResult = extractor.extract(
            text=req.text,
            source=req.source,
            timestamp=req.timestamp,
            entity_prompts=req.entity_prompts,
            relation_prompts=req.relation_prompts,
            enable_pii=req.enable_pii,
            entity_threshold=req.entity_threshold,
            relation_threshold=req.relation_threshold,
        )
        ingestion: IngestResult = ingest_payload(extraction.payload, dry_run=dry_run)
        return {
            "dry_run": dry_run,
            "extraction": extraction.model_dump(by_alias=True),
            "ingestion": ingestion.to_dict(),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/extract/redact", tags=["GLiNEREL Extractor"])
def redact_pii_endpoint(req: RedactRequest) -> Dict[str, Any]:
    """Redact detected PII spans locally using SauerkrautLM-GLiNEREL."""
    if not req.text.strip():
        raise HTTPException(status_code=422, detail="text must not be blank")
    try:
        extractor = get_extractor()
        redacted = extractor.redact_pii(
            text=req.text,
            pii_prompts=req.pii_prompts,
            threshold=req.threshold,
        )
        return {"redacted_text": redacted}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/retrieve", response_model=RetrievalResult)
def retrieve_endpoint(request: RetrievalRequest) -> RetrievalResult:
    """Execute constrained multi-hop GraphRAG traversal with mathematical scoring."""
    try:
        return retrieve_subgraph(request)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/retrieve/compare")
def retrieve_compare_endpoint(request: RetrievalRequest) -> Dict[str, Any]:
    """Compare GraphRAG retrieval against flat keyword baseline to evaluate multi-hop gain."""
    try:
        return compare_retrieval(request)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/retrieve/pending")
def retrieve_pending_endpoint(
    include_private: bool = Query(default=False, description="Include private task/issue items"),
) -> Dict[str, Any]:
    """Retrieve actionable pending tasks, blockers, deadlines, and assignees for Component 4."""
    try:
        return get_pending_items_context(include_private=include_private)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/model/metrics", tags=["Trained ML Model"])
def model_metrics_endpoint() -> Dict[str, Any]:
    """Return evaluation metrics, per-class F1 scores, and 6x6 confusion matrix of the trained ML Intent Classifier."""
    try:
        from graphrag.intent_classifier import get_intent_classifier

        clf = get_intent_classifier()
        if not clf.metrics:
            clf.train_and_evaluate()
        return clf.metrics
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/model/train", tags=["Trained ML Model"])
def model_train_endpoint() -> Dict[str, Any]:
    """Re-train the supervised ML Intent Classifier and run 80/20 split + 5-Fold Stratified Cross-Validation."""
    try:
        from graphrag.intent_classifier import get_intent_classifier

        clf = get_intent_classifier()
        return clf.train_and_evaluate()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


if __name__ == "__main__":
    import uvicorn

    # Enforce localhost binding for privacy: NEVER bind to 0.0.0.0
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
