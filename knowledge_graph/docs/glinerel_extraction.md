# Local Entity, Relation & PII Extraction (`SauerkrautLM-GLiNEREL`)

## Overview

Component 4 uses the **VAGOsolutions SauerkrautLM-GLiNEREL** encoder model family via `glinerel-fast` to perform **joint zero-shot Named Entity Recognition (NER), Relation Extraction (RE), and PII Detection** in a single local encoder pass.

Unlike heavy generative LLMs (7B–8B+), SauerkrautLM-GLiNEREL runs fully offline with sub-second latency (~500 ms on Apple Silicon MPS for the 314M model), strict schema adherence, and zero JSON hallucination.

## Pipeline Architecture

```
Raw Text / Speech Transcript / Personal Note
                    │
                    ▼
   [ GLiNERelExtractor (glinerel-fast) ]
   • Single forward pass for KG Entities + Relations + PII
   • Sentence-aligned chunking with offset preservation
   • Auto device selection: CUDA -> Apple MPS -> CPU
                    │
                    ▼
      [ Schema Mapper (schema_mapper.py) ]
   • Maps natural-language prompts -> KG NodeLabel / RelationshipType
   • Schema-guided endpoint type inference from ALLOWED_DIRECTIONS
   • Automatic direction repair (e.g. Person->Task flipped to Task->Person for ASSIGNED_TO)
   • PII Privacy Shield: strips raw PII from public nodes & tags nearby Person as sensitivity="private"
                    │
                    ▼
          [ Validated KG Payload ]
                    │
                    ▼
     [ POST /ingest -> ingest.py -> Neo4j ]
```

## Model Variants & Environment Variables

| Alias | Hugging Face Repository | Parameters | Recommended Use |
| :--- | :--- | :---: | :--- |
| `314m` *(default)* | `VAGOsolutions/SauerkrautLM-GLiNEREL-314m` | 314M | Highest accuracy (flagship) |
| `128m` | `VAGOsolutions/SauerkrautLM-GLiNEREL-128m` | 128M | Balanced speed & accuracy |
| `72m` | `VAGOsolutions/SauerkrautLM-GLiNEREL-72m` | 72M | Ultra-low-latency / CPU edge |

> **Requirement:** `glinerel-fast` requires **Python >= 3.10** (tested on Python 3.11.18, macOS Apple Silicon `arm64`).

Optional `.env` overrides:

```env
GLINEREL_MODEL=314m
GLINEREL_DEVICE=mps
GLINEREL_PRECISION=fp32
GLINEREL_ENTITY_THRESHOLD=0.45
GLINEREL_RELATION_THRESHOLD=0.30
GLINEREL_PII_THRESHOLD=0.55
GLINEREL_ENABLE_PII=true
GLINEREL_MAX_CHUNK_CHARS=1400
```

## Usage

### 1. CLI Extraction & Dry-Run Ingestion

```bash
cd knowledge_graph
./venv/bin/python -m extractor.extract_cli \
  --text "Asinu leads the Knowledge Graph project at InnoTech Labs. The Obsidian Sync task is assigned to Asinu and is blocked by the Neo4j Migration issue. Reach Asinu at asinu@innotech.lk."
```

To also ingest into Neo4j (`--dry-run` rolls back the transaction):

```bash
./venv/bin/python -m extractor.extract_cli --file transcript.txt --ingest --dry-run
```

### 2. FastAPI Endpoints (Localhost `127.0.0.1:8000` only)

- **`POST /extract/text`** — Preview extracted entities, relationships, redacted PII detections, latency, and validated `Payload` without writing to Neo4j.
- **`POST /ingest/text?dry_run=false`** — End-to-end raw text extraction and Neo4j ingestion.
- **`POST /extract/redact`** — Local PII redaction returning text with `[EMAIL_ADDRESS]`, `[PHONE_NUMBER]`, etc. placeholders.

### 3. Interactive Demo Dashboard

Open `http://127.0.0.1:8000/demo` and use **Panel 1 → Raw Text (GLiNEREL)** to paste any transcript or note, preview extracted triples and PII privacy tags, and ingest live into the Neo4j canvas.

## Testing

Run fast unit tests (mocked model, no weights loaded):

```bash
cd knowledge_graph
./venv/bin/pytest tests/test_extractor_mapper.py tests/test_glinerel_extractor.py tests/test_extractor_api.py -v
```

Run live SauerkrautLM-GLiNEREL integration tests:

```bash
./venv/bin/pytest -m glinerel -v
```
