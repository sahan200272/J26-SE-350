"""CLI utility to synchronize Neo4j Knowledge Graph entities to an Obsidian vault.

Usage:
    ./venv/bin/python -m obsidian_sync.sync_cli
    ./venv/bin/python -m obsidian_sync.sync_cli --vault ~/Documents/MyVault --prune
    ./venv/bin/python -m obsidian_sync.sync_cli --keys "asinu,obsidian sync"
    ./venv/bin/python -m obsidian_sync.sync_cli --status
"""

import argparse
import json
from pathlib import Path
import sys

from obsidian_sync.graph_to_obsidian import get_vault_status, sync_graph_to_obsidian
from obsidian_sync.obsidian_to_graph import sync_obsidian_to_graph
from obsidian_sync.vault_config import VaultConfig


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Bi-directional sync between Neo4j Knowledge Graph and an Obsidian vault."
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="Override Obsidian vault directory path (defaults to OBSIDIAN_VAULT_PATH or ./obsidian_vault).",
    )
    parser.add_argument(
        "--keys",
        default=None,
        help="Comma-separated entity keys for fast incremental sync (also updates 1-hop neighbors).",
    )
    parser.add_argument(
        "--include-private",
        action="store_true",
        help="Include nodes marked sensitivity='private' in the exported Obsidian vault.",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="On full sync, remove orphaned kg_managed notes that have no user Personal Notes.",
    )
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="Run Obsidian -> Neo4j reverse sync (auto-inject [[WikiLinks]] and ingest user notes).",
    )
    parser.add_argument(
        "--no-glinerel",
        action="store_true",
        help="When --reverse is set, skip GLiNEREL extraction and sync explicit/known WikiLinks only.",
    )
    parser.add_argument(
        "--no-auto-link",
        action="store_true",
        help="When --reverse is set, do not rewrite note prose with autonomous [[WikiLinks]].",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="When --reverse is set, preview extracted links and run Neo4j ingestion in dry-run mode.",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print current Obsidian vault statistics without connecting to Neo4j.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit output as formatted JSON.",
    )

    args = parser.parse_args()

    cfg = VaultConfig.from_env()
    if args.vault:
        cfg.vault_path = Path(args.vault).expanduser().resolve()
    if args.include_private:
        cfg.include_private = True

    if args.status:
        status = get_vault_status(cfg)
        if args.json:
            print(json.dumps(status, indent=2))
        else:
            print(f"Vault Path:    {status['vault_path']}")
            print(f"Exists:        {status['exists']}")
            print(f"Total Notes:   {status['total_notes']} (managed={status['managed_notes']}, manual={status['manual_notes']})")
            print(f"WikiLinks:     {status['total_wikilinks']}")
            if status["folders"]:
                print("Folders:")
                for folder, count in status["folders"].items():
                    print(f"  - {folder}/: {count}")
        return

    if args.reverse:
        rev = sync_obsidian_to_graph(
            config=cfg,
            use_glinerel=not args.no_glinerel,
            auto_link=not args.no_auto_link,
            dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(rev.to_dict(), indent=2))
        else:
            mode_lbl = "DRY RUN" if rev.dry_run else "LIVE"
            print(f"Obsidian Reverse Sync Complete ({mode_lbl}) in {rev.latency_ms:.1f} ms")
            print(f"Vault:          {rev.vault_path}")
            print(
                f"Notes:          scanned={rev.notes_scanned}, processed={rev.notes_processed}, "
                f"autolinked={rev.notes_autolinked}"
            )
            print(f"WikiLinks +:    {rev.wikilinks_injected}")
            print(
                f"Neo4j Ingest:   nodes_created={rev.nodes_created}, nodes_merged={rev.nodes_merged}, "
                f"edges_created={rev.edges_created}, edges_merged={rev.edges_merged}"
            )
            if rev.warnings:
                print("Warnings:")
                for w in rev.warnings:
                    print(f"  ! {w}")
        return

    keys = [k.strip() for k in args.keys.split(",") if k.strip()] if args.keys else None
    summary = sync_graph_to_obsidian(
        config=cfg,
        keys=keys,
        include_private=cfg.include_private,
        prune_orphans=args.prune,
    )

    if args.json:
        print(json.dumps(summary.to_dict(), indent=2))
    else:
        print(f"Obsidian Sync Complete ({summary.mode} mode) in {summary.latency_ms:.1f} ms")
        print(f"Vault:      {summary.vault_path}")
        print(
            f"Notes:      created={summary.notes_created}, updated={summary.notes_updated}, "
            f"unchanged={summary.notes_unchanged}, pruned={summary.notes_pruned}"
        )
        print(f"WikiLinks:  {summary.wikilinks_generated} | Private Skipped: {summary.private_skipped}")
        if summary.warnings:
            print("Warnings:")
            for w in summary.warnings:
                print(f"  ! {w}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
