"""FastAPI Ingestion Service for Knowledge Graph.

IMPORTANT PRIVACY NOTE:
This service processes conversation payloads that may contain sensitive entity
and interaction data. To ensure privacy, this service MUST ALWAYS be bound to
localhost (127.0.0.1) and NEVER to 0.0.0.0 or public network interfaces.

Run command:
    uvicorn main:app --host 127.0.0.1 --port 8000
"""

from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from extractor.glinerel_extractor import get_extractor
from extractor.schema_mapper import ExtractionResult
from graph_schema.adapters import triples_to_payload
from graph_schema.conflict_audit import (
    get_conflict_history,
    get_retracted_entities,
    restore_retracted_entity,
)
from graph_schema.conflict_resolver import ConflictPolicy
from graph_schema.ingest import IngestResult, ingest_payload
from graph_schema.models import Payload
from graph_schema.schema import get_driver
from graphrag.baseline_keyword import compare_retrieval
from graphrag.context_builder import get_pending_items_context
from graphrag.demo_ui import DEMO_HTML, get_graph_snapshot
from graphrag.models import RetrievalRequest, RetrievalResult
from graphrag.retriever import retrieve_subgraph
from obsidian_sync.graph_to_obsidian import get_vault_status, sync_graph_to_obsidian
from obsidian_sync.obsidian_to_graph import sync_obsidian_to_graph
from obsidian_sync.vault_config import VaultConfig

app = FastAPI(
    title="Knowledge Graph & GraphRAG API",
    description="Automated graph construction (SauerkrautLM-GLiNEREL), bi-directional Obsidian sync, entity ingestion, and multi-hop GraphRAG retrieval service bound strictly to 127.0.0.1.",
    version="1.3.0",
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


class ObsidianSyncRequest(BaseModel):
    vault_path: Optional[str] = Field(default=None, description="Optional override for Obsidian vault directory.")
    keys: Optional[List[str]] = Field(default=None, description="Optional entity keys for incremental sync.")
    include_private: Optional[bool] = Field(default=None, description="Include sensitivity='private' nodes.")
    prune_orphans: bool = Field(default=False, description="Remove empty orphaned kg_managed notes on full sync.")


class ObsidianReverseSyncRequest(BaseModel):
    vault_path: Optional[str] = Field(default=None, description="Optional override for Obsidian vault directory.")
    use_glinerel: Optional[bool] = Field(default=None, description="Run GLiNEREL extraction on user prose.")
    auto_link: bool = Field(default=True, description="Autonomously inject [[WikiLinks]] into note prose.")
    dry_run: bool = Field(default=False, description="Preview changes without mutating notes or Neo4j.")
    refresh_vault: bool = Field(default=True, description="Refresh touched backlinks after ingestion.")


class RestoreEntityRequest(BaseModel):
    label: str = Field(..., min_length=1, description="NodeLabel of the retracted entity (e.g. Task, Event).")
    key: str = Field(..., min_length=1, description="Normalized entity key or name.")
    new_status: str = Field(default="open", description="Status assigned after restoring the entity.")
    reason: str = Field(default="manual_restore", description="Audit reason recorded in :ChangeLog.")


def _resolve_vault_config(vault_path: Optional[str] = None, include_private: Optional[bool] = None) -> VaultConfig:
    cfg = VaultConfig.from_env()
    if vault_path and vault_path.strip():
        cfg.vault_path = Path(vault_path).expanduser().resolve()
    if include_private is not None:
        cfg.include_private = include_private
    return cfg


def _maybe_auto_sync_obsidian(
    ingest_res: IngestResult,
    dry_run: bool,
    sync_obsidian: bool,
) -> Optional[Dict[str, Any]]:
    """Run incremental Obsidian sync for touched keys when explicitly requested or env-enabled."""
    if dry_run or not ingest_res.touched:
        return None
    cfg = VaultConfig.from_env()
    if not sync_obsidian and not cfg.auto_sync_on_ingest:
        return None
    touched_keys = sorted({key for lbl, key in ingest_res.touched if lbl != "Conversation"})
    if not touched_keys:
        return None
    try:
        summary = sync_graph_to_obsidian(config=cfg, keys=touched_keys)
        return summary.to_dict()
    except Exception as exc:
        return {"error": str(exc)}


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


def _run_ingest(
    payload: Payload,
    dry_run: bool = False,
    conflict_policy: Optional[ConflictPolicy] = None,
) -> IngestResult:
    """Invoke ingest_payload while remaining backwards-compatible when conflict_policy is omitted."""
    if conflict_policy is not None:
        return ingest_payload(payload, dry_run=dry_run, conflict_policy=conflict_policy)
    return ingest_payload(payload, dry_run=dry_run)


@app.post("/ingest")
def ingest_endpoint(
    payload: Payload,
    dry_run: bool = Query(default=False, description="Run ingestion in rolled-back transaction"),
    sync_obsidian: bool = Query(default=False, description="Incrementally sync touched notes to Obsidian vault"),
    conflict_policy: Optional[ConflictPolicy] = Query(
        default=None,
        description="Conflict resolution policy: hybrid, recency_wins, or confidence_wins",
    ),
) -> Dict[str, Any]:
    """Ingest a validated graph Payload with RP-29 conflict resolution."""
    try:
        result: IngestResult = _run_ingest(
            payload,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
        )
        resp = result.to_dict()
        obs_sync = _maybe_auto_sync_obsidian(result, dry_run=dry_run, sync_obsidian=sync_obsidian)
        if obs_sync is not None:
            resp["obsidian_sync"] = obs_sync
        return resp
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/ingest/triples")
def ingest_triples_endpoint(
    req: TriplesRequest,
    dry_run: bool = Query(default=False, description="Run ingestion in rolled-back transaction"),
    sync_obsidian: bool = Query(default=False, description="Incrementally sync touched notes to Obsidian vault"),
    conflict_policy: Optional[ConflictPolicy] = Query(
        default=None,
        description="Conflict resolution policy: hybrid, recency_wins, or confidence_wins",
    ),
) -> Dict[str, Any]:
    """Convert triples to Payload and ingest."""
    try:
        payload = triples_to_payload(req.triples, source=req.source, timestamp=req.timestamp)
        result: IngestResult = _run_ingest(
            payload,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
        )
        resp = result.to_dict()
        obs_sync = _maybe_auto_sync_obsidian(result, dry_run=dry_run, sync_obsidian=sync_obsidian)
        if obs_sync is not None:
            resp["obsidian_sync"] = obs_sync
        return resp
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
    sync_obsidian: bool = Query(default=False, description="Incrementally sync touched notes to Obsidian vault"),
    conflict_policy: Optional[ConflictPolicy] = Query(
        default=None,
        description="Conflict resolution policy: hybrid, recency_wins, or confidence_wins",
    ),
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
        ingestion: IngestResult = _run_ingest(
            extraction.payload,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
        )
        resp: Dict[str, Any] = {
            "dry_run": dry_run,
            "extraction": extraction.model_dump(by_alias=True),
            "ingestion": ingestion.to_dict(),
        }
        obs_sync = _maybe_auto_sync_obsidian(ingestion, dry_run=dry_run, sync_obsidian=sync_obsidian)
        if obs_sync is not None:
            resp["obsidian_sync"] = obs_sync
        return resp
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/conflicts/history", tags=["Conflict Resolution"])
def conflict_history_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    entity_key: Optional[str] = Query(default=None, description="Filter history by entity key"),
    conflict_kind: Optional[str] = Query(default=None, description="Filter by conflict kind"),
) -> Dict[str, Any]:
    """Return recent :ChangeLog conflict resolution and retraction audit records."""
    try:
        return get_conflict_history(
            limit=limit,
            entity_key=entity_key,
            conflict_kind=conflict_kind,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/conflicts/retracted", tags=["Conflict Resolution"])
def retracted_entities_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
) -> Dict[str, Any]:
    """Return all soft-tombstoned entities currently marked retracted=true."""
    try:
        items = get_retracted_entities(limit=limit)
        return {"count": len(items), "retracted_entities": items}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/conflicts/restore", tags=["Conflict Resolution"])
def restore_entity_endpoint(req: RestoreEntityRequest) -> Dict[str, Any]:
    """Restore a soft-tombstoned entity back to active graph status and log the action."""
    try:
        return restore_retracted_entity(
            label=req.label,
            key=req.key,
            new_status=req.new_status,
            reason=req.reason,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/obsidian/status", tags=["Obsidian Sync"])
def obsidian_status_endpoint(
    vault_path: Optional[str] = Query(default=None, description="Optional override for Obsidian vault directory"),
) -> Dict[str, Any]:
    """Return local Obsidian vault note counts, folder breakdown, and WikiLink stats."""
    try:
        cfg = _resolve_vault_config(vault_path=vault_path)
        return get_vault_status(cfg)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/obsidian/sync", tags=["Obsidian Sync"])
def obsidian_sync_endpoint(req: ObsidianSyncRequest = ObsidianSyncRequest()) -> Dict[str, Any]:
    """Sync Neo4j Knowledge Graph entities and bi-directional [[WikiLinks]] into the Obsidian vault."""
    try:
        cfg = _resolve_vault_config(vault_path=req.vault_path, include_private=req.include_private)
        summary = sync_graph_to_obsidian(
            config=cfg,
            keys=req.keys,
            include_private=cfg.include_private,
            prune_orphans=req.prune_orphans,
        )
        return summary.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/obsidian/reverse-sync", tags=["Obsidian Sync"])
def obsidian_reverse_sync_endpoint(req: ObsidianReverseSyncRequest = ObsidianReverseSyncRequest()) -> Dict[str, Any]:
    """Scan Obsidian personal notes, autonomously inject [[WikiLinks]], and sync edits back to Neo4j."""
    try:
        cfg = _resolve_vault_config(vault_path=req.vault_path)
        summary = sync_obsidian_to_graph(
            config=cfg,
            use_glinerel=req.use_glinerel,
            auto_link=req.auto_link,
            dry_run=req.dry_run,
            refresh_vault=req.refresh_vault,
        )
        return summary.to_dict()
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
