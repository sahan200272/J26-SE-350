"""Obsidian -> Neo4j reverse sync & autonomous [[WikiLink]] injector (RP-28)."""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from graph_schema.ingest import IngestResult, ingest_payload
from graph_schema.models import (
    ALLOWED_NODE_LABELS,
    Entity,
    EntityRef,
    Payload,
    Relationship,
    normalize_key,
)
from obsidian_sync.graph_to_obsidian import sync_graph_to_obsidian
from obsidian_sync.markdown_renderer import (
    KG_END_MARKER,
    PERSONAL_NOTES_HEADER,
    extract_wikilinks,
    parse_note,
)
from obsidian_sync.vault_config import VaultConfig, format_wikilink, sanitize_filename

logger = logging.getLogger(__name__)

# Regions inside Markdown prose that must NEVER be modified by auto-linking:
# fenced code blocks, inline code, existing [[WikiLinks]], and Markdown [text](url) links.
_PROTECTED_SEGMENT_RE = re.compile(
    r"(```[\s\S]*?```|`[^`\n]+`|\[\[[^\]]+\]\]|\[[^\]]+\]\([^)]+\))"
)


@dataclass
class ReverseSyncSummary:
    """Summary returned by an Obsidian -> Neo4j reverse sync run."""

    vault_path: str
    dry_run: bool = False
    notes_scanned: int = 0
    notes_processed: int = 0
    notes_autolinked: int = 0
    wikilinks_injected: int = 0
    entities_extracted: int = 0
    relationships_extracted: int = 0
    nodes_created: int = 0
    nodes_merged: int = 0
    edges_created: int = 0
    edges_merged: int = 0
    latency_ms: float = 0.0
    updated_files: List[str] = field(default_factory=list)
    injected_links_by_file: Dict[str, List[str]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "vault_path": self.vault_path,
            "dry_run": self.dry_run,
            "notes_scanned": self.notes_scanned,
            "notes_processed": self.notes_processed,
            "notes_autolinked": self.notes_autolinked,
            "wikilinks_injected": self.wikilinks_injected,
            "entities_extracted": self.entities_extracted,
            "relationships_extracted": self.relationships_extracted,
            "nodes_created": self.nodes_created,
            "nodes_merged": self.nodes_merged,
            "edges_created": self.edges_created,
            "edges_merged": self.edges_merged,
            "latency_ms": round(self.latency_ms, 2),
            "updated_files": self.updated_files,
            "injected_links_by_file": self.injected_links_by_file,
            "warnings": self.warnings,
        }


def inject_wikilinks(
    text: str,
    entity_names: Sequence[str],
    self_name: Optional[str] = None,
) -> Tuple[str, List[str]]:
    """Autonomously wrap plain-text entity mentions in Obsidian [[WikiLinks]].

    Protects fenced code blocks, inline code, Markdown URLs, and existing [[WikiLinks]].
    Matches longest entity names first with word boundaries and skips self-links.

    Returns:
        ``(updated_text, newly_linked_entity_names)``
    """
    if not text or not entity_names:
        return text, []

    self_norm = normalize_key(self_name) if self_name else None
    self_stem = normalize_key(sanitize_filename(self_name)) if self_name else None

    # Deduplicate and sort longest-first so multi-word entities match before substrings
    candidates_map: Dict[str, str] = {}
    for raw_name in entity_names:
        cleaned = str(raw_name).strip()
        if len(cleaned) < 2:
            continue
        norm = normalize_key(cleaned)
        if norm in {self_norm, self_stem}:
            continue
        if norm not in candidates_map:
            candidates_map[norm] = cleaned

    if not candidates_map:
        return text, []

    sorted_names = sorted(candidates_map.values(), key=lambda s: (-len(s), s.lower()))
    pattern = re.compile(
        r"(?<!\w)(" + "|".join(re.escape(name) for name in sorted_names) + r")(?!\w)",
        flags=re.IGNORECASE,
    )

    newly_linked: List[str] = []
    seen_linked: Set[str] = set()

    # Split text into protected vs editable Markdown segments
    parts = _PROTECTED_SEGMENT_RE.split(text)
    out_parts: List[str] = []

    for idx, segment in enumerate(parts):
        # Odd indices are captured protected segments -> keep verbatim
        if idx % 2 == 1:
            out_parts.append(segment)
            continue

        def _replace(match: re.Match) -> str:
            matched_text = match.group(1)
            canonical = candidates_map.get(normalize_key(matched_text), matched_text)
            if canonical.lower() not in seen_linked:
                seen_linked.add(canonical.lower())
                newly_linked.append(canonical)
            return format_wikilink(canonical)

        out_parts.append(pattern.sub(_replace, segment))

    return "".join(out_parts), newly_linked


def _replace_personal_notes_in_markdown(full_markdown: str, new_personal_notes: str) -> str:
    """Replace only the user Personal Notes section while keeping frontmatter & KG block intact."""
    end_idx = full_markdown.find(KG_END_MARKER)
    if end_idx != -1:
        prefix = full_markdown[: end_idx + len(KG_END_MARKER)].rstrip()
        return f"{prefix}\n\n{PERSONAL_NOTES_HEADER}\n{new_personal_notes.rstrip()}\n"

    # Manual note without KG markers: keep frontmatter + optional H1 heading intact
    fm_match = re.match(r"\A(---\s*\n.*?\n---\s*\n?)?", full_markdown, flags=re.DOTALL)
    prefix_fm = fm_match.group(0) if fm_match else ""
    rest = full_markdown[len(prefix_fm) :]
    h1_match = re.match(r"\A(\s*#\s+[^\n]+\n+)", rest)
    prefix_h1 = h1_match.group(1) if h1_match else ""
    return f"{prefix_fm}{prefix_h1}{new_personal_notes.rstrip()}\n"


def build_vault_entity_index(vault_path: Path) -> Dict[str, Tuple[str, str]]:
    """Index all notes in the vault by normalized name, stem, and aliases -> (kg_label, display_name)."""
    index: Dict[str, Tuple[str, str]] = {}
    if not vault_path.exists():
        return index

    for md_file in vault_path.rglob("*.md"):
        rel_parts = md_file.relative_to(vault_path).parts
        if any(p.startswith(".") for p in rel_parts) or md_file.name == "_KG_Index.md":
            continue

        parsed = parse_note(md_file.read_text(encoding="utf-8"))
        display_name = parsed.title or md_file.stem
        kg_type = str(parsed.frontmatter.get("kg_type") or "Note")
        if kg_type not in ALLOWED_NODE_LABELS:
            kg_type = "Note"

        entry = (kg_type, display_name)
        for key_candidate in [
            display_name,
            md_file.stem,
            str(parsed.frontmatter.get("kg_key") or ""),
        ]:
            norm = normalize_key(key_candidate) if key_candidate.strip() else ""
            if norm:
                index[norm] = entry

        aliases = parsed.frontmatter.get("aliases") or []
        if isinstance(aliases, list):
            for alias in aliases:
                norm_alias = normalize_key(str(alias))
                if norm_alias and norm_alias not in index:
                    index[norm_alias] = entry

    return index


def process_obsidian_note(
    note_path: Path,
    vault_path: Path,
    known_entities: Dict[str, Tuple[str, str]],
    use_glinerel: bool = True,
    auto_link: bool = True,
    extractor: Optional[Any] = None,
) -> Tuple[Optional[Payload], List[str], Optional[str], List[str]]:
    """Parse one Obsidian note, extract entities/relations, and autonomously inject [[WikiLinks]].

    Returns:
        ``(payload_or_none, newly_injected_links, updated_markdown_or_none, warnings)``
    """
    raw_md = note_path.read_text(encoding="utf-8")
    parsed = parse_note(raw_md)
    warnings: List[str] = []

    if parsed.frontmatter.get("kg_index") is True:
        return None, [], None, warnings

    prose = parsed.personal_notes.strip()
    if not prose:
        return None, [], None, warnings

    note_title = parsed.title or note_path.stem
    note_label = str(parsed.frontmatter.get("kg_type") or "Note")
    if note_label not in ALLOWED_NODE_LABELS:
        note_label = "Note"
    rel_source = f"obsidian_note:{note_path.relative_to(vault_path).as_posix()}"

    entities_by_key: Dict[Tuple[str, str], Entity] = {}
    relationships: List[Relationship] = []
    seen_rels: Set[Tuple[str, str, str, str, str]] = set()

    # Ensure the note's own entity is represented
    note_norm = normalize_key(note_title)
    entities_by_key[(note_label, note_norm)] = Entity(
        type=note_label,
        name=note_title,
        props={"description": prose[:240]} if note_label == "Note" else {},
        op="add",
    )

    candidate_link_names: List[str] = [display for _, display in known_entities.values()]

    # 1. Optional SauerkrautLM-GLiNEREL extraction from user prose
    if use_glinerel:
        try:
            active_extractor = extractor
            if active_extractor is None:
                from extractor.glinerel_extractor import get_extractor

                active_extractor = get_extractor()

            # Strip existing [[...]] brackets before running GLiNEREL so spans stay clean
            clean_prose = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), prose)
            extraction = active_extractor.extract(text=clean_prose, source=rel_source)
            warnings.extend(extraction.warnings)

            for ent in extraction.payload.entities:
                ekey = (ent.type, normalize_key(ent.name))
                if ekey not in entities_by_key:
                    entities_by_key[ekey] = ent
                candidate_link_names.append(ent.name)

            for rel in extraction.payload.relationships:
                sig = (
                    rel.from_entity.type,
                    normalize_key(rel.from_entity.name),
                    rel.type,
                    rel.to_entity.type,
                    normalize_key(rel.to_entity.name),
                )
                if sig not in seen_rels:
                    seen_rels.add(sig)
                    relationships.append(rel)
        except Exception as exc:
            logger.warning("GLiNEREL extraction failed for %s: %s", note_path.name, exc)
            warnings.append(f"GLiNEREL skipped for {note_path.name}: {exc}")

    # 2. Autonomous [[WikiLink]] injection into user prose
    updated_md: Optional[str] = None
    newly_linked: List[str] = []
    prose_after_linking = prose
    if auto_link:
        prose_after_linking, newly_linked = inject_wikilinks(
            prose,
            entity_names=candidate_link_names,
            self_name=note_title,
        )
        if newly_linked and prose_after_linking != prose:
            updated_md = _replace_personal_notes_in_markdown(raw_md, prose_after_linking)

    # 3. Convert explicit & newly injected [[WikiLinks]] in prose into graph edges
    prose_links = extract_wikilinks(prose_after_linking)
    link_rel_type = "MENTIONS" if note_label == "Note" else "RELATED_TO"

    for target_stem in prose_links:
        target_norm = normalize_key(target_stem)
        if target_norm == note_norm:
            continue

        if target_norm in known_entities:
            target_label, target_name = known_entities[target_norm]
        else:
            # Check if GLiNEREL extracted this entity with a specific type
            matched_ent = next(
                (e for e in entities_by_key.values() if normalize_key(e.name) == target_norm),
                None,
            )
            if matched_ent is not None:
                target_label, target_name = matched_ent.type, matched_ent.name
            else:
                target_label, target_name = "Concept", target_stem

        if (target_label, target_norm) not in entities_by_key:
            entities_by_key[(target_label, target_norm)] = Entity(
                type=target_label,
                name=target_name,
                op="add",
            )

        sig = (note_label, note_norm, link_rel_type, target_label, target_norm)
        if sig not in seen_rels:
            seen_rels.add(sig)
            rel_props: Dict[str, Any] = {"confidence": 0.9}
            if link_rel_type == "RELATED_TO":
                rel_props["label"] = "wikilinked_in_note"
            relationships.append(
                Relationship(
                    from_entity=EntityRef(type=note_label, name=note_title),
                    type=link_rel_type,
                    to_entity=EntityRef(type=target_label, name=target_name),
                    props=rel_props,
                    op="add",
                )
            )

    if len(entities_by_key) <= 1 and not relationships:
        return None, newly_linked, updated_md, warnings

    payload = Payload(
        source=rel_source,
        entities=list(entities_by_key.values()),
        relationships=relationships,
    )
    return payload, newly_linked, updated_md, warnings


def sync_obsidian_to_graph(
    config: Optional[VaultConfig] = None,
    note_paths: Optional[Sequence[Path]] = None,
    use_glinerel: Optional[bool] = None,
    auto_link: bool = True,
    dry_run: bool = False,
    refresh_vault: bool = True,
    extractor: Optional[Any] = None,
    ingest_fn: Optional[Callable[..., IngestResult]] = None,
    refresh_fn: Optional[Callable[..., Any]] = None,
) -> ReverseSyncSummary:
    """Scan Obsidian notes for user edits, auto-inject [[WikiLinks]], and sync back to Neo4j."""
    t0 = time.perf_counter()
    cfg = config or VaultConfig.from_env()
    vault_path = Path(cfg.vault_path)
    run_glinerel = cfg.enable_glinerel_reverse_sync if use_glinerel is None else use_glinerel
    do_ingest = ingest_fn or ingest_payload
    do_refresh = refresh_fn or sync_graph_to_obsidian

    summary = ReverseSyncSummary(vault_path=str(vault_path), dry_run=dry_run)
    if not vault_path.exists():
        summary.warnings.append(f"Vault path does not exist: {vault_path}")
        summary.latency_ms = (time.perf_counter() - t0) * 1000.0
        return summary

    known_entities = build_vault_entity_index(vault_path)

    if note_paths is not None:
        targets = [Path(p) for p in note_paths if Path(p).exists()]
    else:
        targets = [
            p
            for p in sorted(vault_path.rglob("*.md"))
            if not any(part.startswith(".") for part in p.relative_to(vault_path).parts)
            and p.name != "_KG_Index.md"
        ]

    touched_keys: Set[str] = set()

    for md_file in targets:
        summary.notes_scanned += 1
        payload, newly_linked, updated_md, note_warnings = process_obsidian_note(
            note_path=md_file,
            vault_path=vault_path,
            known_entities=known_entities,
            use_glinerel=run_glinerel,
            auto_link=auto_link,
            extractor=extractor,
        )
        summary.warnings.extend(note_warnings)

        rel_str = str(md_file.relative_to(vault_path))
        if newly_linked:
            summary.notes_autolinked += 1
            summary.wikilinks_injected += len(newly_linked)
            summary.injected_links_by_file[rel_str] = newly_linked
            if updated_md is not None and not dry_run:
                md_file.write_text(updated_md, encoding="utf-8")
                summary.updated_files.append(rel_str)

        if payload is None:
            continue

        summary.notes_processed += 1
        summary.entities_extracted += len(payload.entities)
        summary.relationships_extracted += len(payload.relationships)

        ingest_res: IngestResult = do_ingest(payload, dry_run=dry_run)
        summary.nodes_created += ingest_res.nodes_created
        summary.nodes_merged += ingest_res.nodes_merged
        summary.edges_created += ingest_res.edges_created
        summary.edges_merged += ingest_res.edges_merged
        summary.warnings.extend(ingest_res.warnings)

        for lbl, key in ingest_res.touched:
            if lbl != "Conversation":
                touched_keys.add(key)

    # Refresh touched notes & 1-hop neighbors so bi-directional backlinks update immediately
    if refresh_vault and not dry_run and touched_keys:
        try:
            do_refresh(config=cfg, keys=sorted(touched_keys))
        except Exception as exc:
            summary.warnings.append(f"Post-reverse-sync vault refresh failed: {exc}")

    summary.latency_ms = (time.perf_counter() - t0) * 1000.0
    return summary
