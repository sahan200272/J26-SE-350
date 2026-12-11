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
from obsidian_sync.vault_config import VaultConfig


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync Neo4j Knowledge Graph entities into human-readable Obsidian Markdown notes."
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
