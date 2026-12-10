"""CLI utility to test SauerkrautLM-GLiNEREL extraction on raw text or transcript files.

Usage:
    ./venv/bin/python -m extractor.extract_cli --text "Asinu leads the Knowledge Graph project. Obsidian Sync is assigned to Asinu."
    ./venv/bin/python -m extractor.extract_cli --file notes.txt --model 128m --json
    ./venv/bin/python -m extractor.extract_cli --text "..." --ingest --dry-run
"""

import argparse
import json
from pathlib import Path
import sys

from extractor.glinerel_extractor import ExtractorConfig, GLiNERelExtractor, resolve_model_id


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run local SauerkrautLM-GLiNEREL entity, relation, and PII extraction."
    )
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--text", help="Inline text or conversation transcript to extract.")
    input_group.add_argument("--file", help="Path to a UTF-8 text file to extract.")

    parser.add_argument(
        "--model",
        default=None,
        help="Model alias (314m, 128m, 72m) or HuggingFace repo ID (default: 314m).",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="Torch device override (mps, cuda, cpu). Defaults to auto-detection.",
    )
    parser.add_argument(
        "--source",
        default="cli_glinerel",
        help="Payload source identifier (default: cli_glinerel).",
    )
    parser.add_argument(
        "--entity-threshold",
        type=float,
        default=0.45,
        help="Entity confidence threshold (default: 0.45).",
    )
    parser.add_argument(
        "--relation-threshold",
        type=float,
        default=0.30,
        help="Relation confidence threshold (default: 0.30).",
    )
    parser.add_argument(
        "--no-pii",
        action="store_true",
        help="Disable PII detection pass.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print full ExtractionResult as formatted JSON.",
    )
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="Also ingest the extracted Payload into Neo4j.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="When --ingest is set, run inside a rolled-back Neo4j transaction.",
    )

    args = parser.parse_args()

    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    else:
        text = args.text

    config = ExtractorConfig.from_env()
    if args.model:
        config.model_name = resolve_model_id(args.model)
    if args.device:
        config.device = args.device
    config.entity_threshold = args.entity_threshold
    config.relation_threshold = args.relation_threshold
    config.enable_pii = not args.no_pii

    extractor = GLiNERelExtractor(config=config)
    result = extractor.extract(text=text, source=args.source)

    if args.json:
        print(json.dumps(result.model_dump(by_alias=True), indent=2))
    else:
        print(f"Model:   {result.model_name}")
        print(f"Latency: {result.latency_ms:.1f} ms")
        print(f"\nEntities ({len(result.payload.entities)}):")
        for ent in result.payload.entities:
            extra = f" props={ent.props}" if ent.props else ""
            print(f"  - [{ent.type}] {ent.name}{extra}")

        print(f"\nRelationships ({len(result.payload.relationships)}):")
        for rel in result.payload.relationships:
            conf = rel.props.get("confidence", "")
            print(
                f"  - ({rel.from_entity.type}: {rel.from_entity.name}) "
                f"-[:{rel.type} ({conf})]-> "
                f"({rel.to_entity.type}: {rel.to_entity.name})"
            )

        if result.pii_detections:
            print(f"\nPII Detected ({len(result.pii_detections)}):")
            for pii in result.pii_detections:
                print(
                    f"  - [{pii.category}] preview={pii.redacted_preview} (score={pii.score})"
                )

        if result.warnings:
            print("\nWarnings:")
            for w in result.warnings:
                print(f"  ! {w}")

    if args.ingest:
        from graph_schema.ingest import ingest_payload

        ingest_res = ingest_payload(result.payload, dry_run=args.dry_run)
        mode = "DRY RUN" if args.dry_run else "COMMITTED"
        print(f"\nNeo4j Ingestion ({mode}): {json.dumps(ingest_res.to_dict())}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
