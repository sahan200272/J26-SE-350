"""Neo4j -> Obsidian Vault synchronization engine (full & incremental bi-directional sync)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from neo4j import Driver

from graph_schema.schema import get_driver
from graphrag.retriever import _sanitize_prop_value
from obsidian_sync.markdown_renderer import (
    NoteLink,
    NoteNode,
    extract_wikilinks,
    parse_note,
    render_note,
)
from obsidian_sync.vault_config import (
    EXCLUDED_LABELS,
    VaultConfig,
    format_wikilink,
    note_path_for_entity,
)

logger = logging.getLogger(__name__)

_SYNCED_AT_LINE_RE = re.compile(r"^synced_at:.*$", re.MULTILINE)

# Default Obsidian Graph View color groups matching our Demo UI palette
DEFAULT_OBSIDIAN_GRAPH_CONFIG: Dict[str, Any] = {
    "colorGroups": [
        {"query": "tag:#kg/person", "color": {"a": 1, "rgb": 165063}},
        {"query": "tag:#kg/task", "color": {"a": 1, "rgb": 1483594}},
        {"query": "tag:#kg/issue", "color": {"a": 1, "rgb": 14427686}},
        {"query": "tag:#kg/decision", "color": {"a": 1, "rgb": 8141549}},
        {"query": "tag:#kg/project", "color": {"a": 1, "rgb": 2450411}},
        {"query": "tag:#kg/meeting", "color": {"a": 1, "rgb": 15357964}},
        {"query": "tag:#kg/deadline", "color": {"a": 1, "rgb": 15357964}},
    ],
    "showArrow": True,
    "showTags": False,
    "showOrphans": True,
}


@dataclass
class SyncSummary:
    """Operational telemetry returned after a Graph -> Obsidian sync run."""

    vault_path: str
    mode: str = "full"  # "full" | "incremental"
    notes_created: int = 0
    notes_updated: int = 0
    notes_unchanged: int = 0
    notes_pruned: int = 0
    private_skipped: int = 0
    wikilinks_generated: int = 0
    latency_ms: float = 0.0
    files_written: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "vault_path": self.vault_path,
            "mode": self.mode,
            "notes_created": self.notes_created,
            "notes_updated": self.notes_updated,
            "notes_unchanged": self.notes_unchanged,
            "notes_pruned": self.notes_pruned,
            "private_skipped": self.private_skipped,
            "wikilinks_generated": self.wikilinks_generated,
            "latency_ms": round(self.latency_ms, 2),
            "files_written": self.files_written,
            "warnings": self.warnings,
        }


def _strip_synced_at(content: str) -> str:
    """Remove volatile synced_at line so idempotent re-syncs detect real diffs only."""
    return _SYNCED_AT_LINE_RE.sub("", content).strip()


def _ensure_obsidian_metadata(vault_path: Path) -> None:
    """Initialize .obsidian/graph.json with KG tag colors if not already customized."""
    obsidian_dir = vault_path / ".obsidian"
    graph_cfg_path = obsidian_dir / "graph.json"
    if not graph_cfg_path.exists():
        obsidian_dir.mkdir(parents=True, exist_ok=True)
        graph_cfg_path.write_text(
            json.dumps(DEFAULT_OBSIDIAN_GRAPH_CONFIG, indent=2),
            encoding="utf-8",
        )


def _render_index_moc(nodes: Sequence[NoteNode], synced_at: str) -> str:
    """Render a top-level Map of Content (_KG_Index.md) grouping all synced notes."""
    by_label: Dict[str, List[NoteNode]] = {}
    for node in nodes:
        by_label.setdefault(node.label, []).append(node)

    lines: List[str] = [
        "---",
        "kg_managed: true",
        "kg_index: true",
        f"total_entities: {len(nodes)}",
        f"synced_at: {synced_at}",
        "---",
        "",
        "# Knowledge Graph Index",
        "",
        "Auto-generated Map of Content synchronized from the local Neo4j Knowledge Graph.",
        "",
    ]

    for label in sorted(by_label.keys()):
        group = sorted(by_label[label], key=lambda n: n.name.lower())
        lines.append(f"## {label} ({len(group)})")
        for node in group:
            link = format_wikilink(node.name)
            status = node.props.get("status")
            suffix = f" — `{status}`" if status else ""
            lines.append(f"- {link}{suffix}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def fetch_note_nodes(
    driver: Driver,
    include_private: bool = False,
    keys: Optional[Sequence[str]] = None,
) -> Tuple[List[NoteNode], int]:
    """Fetch Neo4j entities with both outgoing and incoming relationships for Obsidian sync.

    When ``keys`` is supplied (incremental mode), automatically includes 1-hop neighbors
    of those keys so bi-directional backlinks on neighboring notes stay consistent.

    Returns:
        ``(note_nodes, private_skipped_count)``
    """
    excluded = sorted(EXCLUDED_LABELS)
    clean_keys = sorted({k.strip().lower() for k in (keys or []) if k and k.strip()})

    with driver.session() as session:
        # Count skipped private nodes for transparency
        private_skipped = 0
        if not include_private:
            priv_rec = session.run(
                """
                MATCH (n)
                WHERE n.key IS NOT NULL
                  AND NOT any(l IN labels(n) WHERE l IN $excluded)
                  AND coalesce(n['sensitivity'], 'normal') = 'private'
                  AND ($use_keys = false OR toLower(n.key) IN $keys)
                RETURN count(n) AS cnt
                """,
                excluded=excluded,
                use_keys=bool(clean_keys),
                keys=clean_keys,
            ).single()
            if priv_rec:
                private_skipped = int(priv_rec["cnt"] or 0)

        if clean_keys:
            # Expand touched keys to include direct 1-hop neighbors for bi-directional backlinks
            node_query = """
            MATCH (seed)
            WHERE seed.key IS NOT NULL AND toLower(seed.key) IN $keys
            OPTIONAL MATCH (seed)-[]-(nbr)
            WHERE nbr.key IS NOT NULL AND NOT any(l IN labels(nbr) WHERE l IN $excluded)
            WITH collect(DISTINCT seed) + collect(DISTINCT nbr) AS raw_nodes
            UNWIND raw_nodes AS n
            WITH DISTINCT n
            WHERE n IS NOT NULL
              AND n.key IS NOT NULL
              AND NOT any(l IN labels(n) WHERE l IN $excluded)
              AND coalesce(n['retracted'], false) = false
              AND ($include_private OR coalesce(n['sensitivity'], 'normal') <> 'private')
            RETURN n.key AS key,
                   coalesce(n.name, n.key) AS name,
                   labels(n)[0] AS label,
                   properties(n) AS props
            """
        else:
            node_query = """
            MATCH (n)
            WHERE n.key IS NOT NULL
              AND NOT any(l IN labels(n) WHERE l IN $excluded)
              AND coalesce(n['retracted'], false) = false
              AND ($include_private OR coalesce(n['sensitivity'], 'normal') <> 'private')
            RETURN n.key AS key,
                   coalesce(n.name, n.key) AS name,
                   labels(n)[0] AS label,
                   properties(n) AS props
            """

        nodes_by_key: Dict[str, NoteNode] = {}
        for rec in session.run(
            node_query,
            excluded=excluded,
            include_private=include_private,
            keys=clean_keys,
        ):
            key = str(rec["key"])
            raw_props = dict(rec["props"] or {})
            clean_props = {
                str(k): _sanitize_prop_value(v)
                for k, v in raw_props.items()
                if k not in ("key", "name", "created_at", "updated_at")
            }
            nodes_by_key[key] = NoteNode(
                key=key,
                name=str(rec["name"]),
                label=str(rec["label"] or "Concept"),
                props=clean_props,
            )

        if not nodes_by_key:
            return [], private_skipped

        target_keys = list(nodes_by_key.keys())

        # Fetch outgoing relationships from our target nodes
        out_query = """
        MATCH (a)-[r]->(b)
        WHERE a.key IN $target_keys
          AND b.key IS NOT NULL
          AND NOT any(l IN labels(b) WHERE l IN $excluded)
          AND ($include_private OR coalesce(b['sensitivity'], 'normal') <> 'private')
        RETURN a.key AS from_key,
               type(r) AS rel_type,
               b.key AS to_key,
               coalesce(b.name, b.key) AS to_name,
               labels(b)[0] AS to_type,
               r['confidence'] AS confidence,
               r['label'] AS label_override
        """
        for rec in session.run(
            out_query,
            target_keys=target_keys,
            excluded=excluded,
            include_private=include_private,
        ):
            src = nodes_by_key.get(str(rec["from_key"]))
            if src is None:
                continue
            conf_raw = rec["confidence"]
            src.outgoing.append(
                NoteLink(
                    rel_type=str(rec["rel_type"]),
                    target_key=str(rec["to_key"]),
                    target_name=str(rec["to_name"]),
                    target_type=str(rec["to_type"] or "Concept"),
                    confidence=float(conf_raw) if conf_raw is not None else None,
                    label_override=str(rec["label_override"]) if rec["label_override"] else None,
                )
            )

        # Fetch incoming relationships into our target nodes (bi-directional backlinks)
        in_query = """
        MATCH (a)-[r]->(b)
        WHERE b.key IN $target_keys
          AND a.key IS NOT NULL
          AND NOT any(l IN labels(a) WHERE l IN $excluded)
          AND ($include_private OR coalesce(a['sensitivity'], 'normal') <> 'private')
        RETURN b.key AS to_key,
               type(r) AS rel_type,
               a.key AS from_key,
               coalesce(a.name, a.key) AS from_name,
               labels(a)[0] AS from_type,
               r['confidence'] AS confidence,
               r['label'] AS label_override
        """
        for rec in session.run(
            in_query,
            target_keys=target_keys,
            excluded=excluded,
            include_private=include_private,
        ):
            dst = nodes_by_key.get(str(rec["to_key"]))
            if dst is None:
                continue
            conf_raw = rec["confidence"]
            dst.incoming.append(
                NoteLink(
                    rel_type=str(rec["rel_type"]),
                    target_key=str(rec["from_key"]),
                    target_name=str(rec["from_name"]),
                    target_type=str(rec["from_type"] or "Concept"),
                    confidence=float(conf_raw) if conf_raw is not None else None,
                    label_override=str(rec["label_override"]) if rec["label_override"] else None,
                )
            )

    return list(nodes_by_key.values()), private_skipped


def sync_nodes_to_vault(
    nodes: Sequence[NoteNode],
    config: VaultConfig,
    mode: str = "full",
    prune_orphans: bool = False,
    private_skipped: int = 0,
    synced_at: Optional[str] = None,
) -> SyncSummary:
    """Write a sequence of NoteNodes to the local Obsidian vault non-destructively."""
    t0 = time.perf_counter()
    vault_path = Path(config.vault_path)
    vault_path.mkdir(parents=True, exist_ok=True)
    _ensure_obsidian_metadata(vault_path)

    ts = synced_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary = SyncSummary(
        vault_path=str(vault_path),
        mode=mode,
        private_skipped=private_skipped,
    )

    active_paths: Set[Path] = set()
    for node in nodes:
        if node.label in EXCLUDED_LABELS:
            continue
        if not config.include_private and str(node.props.get("sensitivity", "normal")).lower() == "private":
            summary.private_skipped += 1
            continue

        note_path = note_path_for_entity(vault_path, node.label, node.name)
        note_path.parent.mkdir(parents=True, exist_ok=True)
        active_paths.add(note_path.resolve())

        existing_content: Optional[str] = None
        if note_path.exists():
            existing_content = note_path.read_text(encoding="utf-8")

        rendered = render_note(node, existing_content=existing_content, synced_at=ts)
        summary.wikilinks_generated += len(extract_wikilinks(rendered))

        if existing_content is None:
            note_path.write_text(rendered, encoding="utf-8")
            summary.notes_created += 1
            summary.files_written.append(str(note_path.relative_to(vault_path)))
        elif _strip_synced_at(existing_content) != _strip_synced_at(rendered):
            note_path.write_text(rendered, encoding="utf-8")
            summary.notes_updated += 1
            summary.files_written.append(str(note_path.relative_to(vault_path)))
        else:
            summary.notes_unchanged += 1

    # Write Map of Content index on full sync
    if mode == "full":
        index_path = vault_path / "_KG_Index.md"
        filtered_nodes = [
            n
            for n in nodes
            if n.label not in EXCLUDED_LABELS
            and (config.include_private or str(n.props.get("sensitivity", "normal")).lower() != "private")
        ]
        index_md = _render_index_moc(filtered_nodes, synced_at=ts)
        active_paths.add(index_path.resolve())
        existing_idx = index_path.read_text(encoding="utf-8") if index_path.exists() else None
        if existing_idx is None or _strip_synced_at(existing_idx) != _strip_synced_at(index_md):
            index_path.write_text(index_md, encoding="utf-8")
            summary.files_written.append("_KG_Index.md")

        # Optional safe pruning: remove stale kg_managed notes ONLY when they contain NO Personal Notes
        if prune_orphans:
            for md_file in vault_path.rglob("*.md"):
                if md_file.resolve() in active_paths:
                    continue
                if any(part.startswith(".") for part in md_file.relative_to(vault_path).parts):
                    continue
                parsed = parse_note(md_file.read_text(encoding="utf-8"))
                if parsed.frontmatter.get("kg_managed") is True and not parsed.frontmatter.get("kg_index"):
                    if parsed.personal_notes:
                        summary.warnings.append(
                            f"Preserved orphaned note with user Personal Notes: {md_file.relative_to(vault_path)}"
                        )
                    else:
                        md_file.unlink()
                        summary.notes_pruned += 1

    summary.latency_ms = (time.perf_counter() - t0) * 1000.0
    return summary


def sync_graph_to_obsidian(
    config: Optional[VaultConfig] = None,
    keys: Optional[Sequence[str]] = None,
    include_private: Optional[bool] = None,
    prune_orphans: bool = False,
    driver: Optional[Driver] = None,
) -> SyncSummary:
    """Sync entities and bi-directional WikiLinks from Neo4j into the Obsidian vault."""
    cfg = config or VaultConfig.from_env()
    if include_private is not None:
        cfg = VaultConfig(
            vault_path=cfg.vault_path,
            include_private=include_private,
            auto_sync_on_ingest=cfg.auto_sync_on_ingest,
            enable_glinerel_reverse_sync=cfg.enable_glinerel_reverse_sync,
        )

    close_driver = False
    if driver is None:
        driver = get_driver()
        close_driver = True

    try:
        mode = "incremental" if keys else "full"
        nodes, priv_skipped = fetch_note_nodes(
            driver=driver,
            include_private=cfg.include_private,
            keys=keys,
        )
        return sync_nodes_to_vault(
            nodes=nodes,
            config=cfg,
            mode=mode,
            prune_orphans=prune_orphans and mode == "full",
            private_skipped=priv_skipped,
        )
    finally:
        if close_driver:
            driver.close()


def get_vault_status(config: Optional[VaultConfig] = None) -> Dict[str, Any]:
    """Inspect the local Obsidian vault and return note/link statistics."""
    cfg = config or VaultConfig.from_env()
    vault_path = Path(cfg.vault_path)
    if not vault_path.exists():
        return {
            "vault_path": str(vault_path),
            "exists": False,
            "total_notes": 0,
            "managed_notes": 0,
            "manual_notes": 0,
            "total_wikilinks": 0,
            "folders": {},
            "include_private": cfg.include_private,
            "auto_sync_on_ingest": cfg.auto_sync_on_ingest,
        }

    folders: Dict[str, int] = {}
    managed_notes = 0
    manual_notes = 0
    total_wikilinks = 0

    for md_file in vault_path.rglob("*.md"):
        rel_parts = md_file.relative_to(vault_path).parts
        if any(p.startswith(".") for p in rel_parts):
            continue
        if md_file.name == "_KG_Index.md":
            continue

        folder_name = rel_parts[0] if len(rel_parts) > 1 else "(root)"
        folders[folder_name] = folders.get(folder_name, 0) + 1

        content = md_file.read_text(encoding="utf-8")
        parsed = parse_note(content)
        if parsed.frontmatter.get("kg_managed") is True:
            managed_notes += 1
        else:
            manual_notes += 1
        total_wikilinks += len(parsed.wikilinks)

    return {
        "vault_path": str(vault_path),
        "exists": True,
        "total_notes": managed_notes + manual_notes,
        "managed_notes": managed_notes,
        "manual_notes": manual_notes,
        "total_wikilinks": total_wikilinks,
        "folders": dict(sorted(folders.items())),
        "include_private": cfg.include_private,
        "auto_sync_on_ingest": cfg.auto_sync_on_ingest,
    }
