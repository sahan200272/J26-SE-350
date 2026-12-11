"""Markdown renderer and parser for bi-directional Obsidian Knowledge Graph notes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Set
import yaml

from obsidian_sync.vault_config import format_wikilink, sanitize_filename

KG_START_MARKER = "<!-- KG:START -->"
KG_END_MARKER = "<!-- KG:END -->"
PERSONAL_NOTES_HEADER = "## Personal Notes"

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|([^\]]+))?\]\]")

# Property keys surfaced in YAML frontmatter (ordered for human readability)
FRONTMATTER_PROP_ORDER = (
    "status",
    "priority",
    "severity",
    "progress",
    "date",
    "time",
    "duration",
    "recurrence",
    "title",
    "kind",
    "value",
    "unit",
    "sensitivity",
    "confidence",
    "email",
    "phone",
    "birthday",
)

# Prose properties rendered in the Overview section of the auto-managed KG block
PROSE_PROP_KEYS = ("description", "rationale", "quote")


@dataclass(frozen=True)
class NoteLink:
    """A single directed relationship attached to a Knowledge Graph entity note."""

    rel_type: str
    target_key: str
    target_name: str
    target_type: str
    confidence: Optional[float] = None
    label_override: Optional[str] = None


@dataclass
class NoteNode:
    """Complete Knowledge Graph entity snapshot used to render one Obsidian note."""

    key: str
    name: str
    label: str
    props: Dict[str, Any] = field(default_factory=dict)
    outgoing: List[NoteLink] = field(default_factory=list)
    incoming: List[NoteLink] = field(default_factory=list)


@dataclass
class ParsedNote:
    """Structured representation parsed from an existing Obsidian Markdown file."""

    frontmatter: Dict[str, Any] = field(default_factory=dict)
    title: Optional[str] = None
    kg_block: Optional[str] = None
    personal_notes: str = ""
    wikilinks: List[str] = field(default_factory=list)


def _format_rel_label(link: NoteLink) -> str:
    """Render relationship type (preserving custom label when RELATED_TO)."""
    if link.rel_type == "RELATED_TO" and link.label_override:
        return f"RELATED_TO ({link.label_override})"
    return link.rel_type


def _build_frontmatter(node: NoteNode, synced_at: str) -> Dict[str, Any]:
    """Build Obsidian-friendly YAML frontmatter preserving native aliases & tags."""
    fm: Dict[str, Any] = {
        "kg_key": node.key,
        "kg_type": node.label,
        "kg_managed": True,
    }

    # Obsidian natively resolves WikiLinks using the YAML `aliases` list
    aliases_raw = node.props.get("aliases")
    aliases: List[str] = []
    if isinstance(aliases_raw, (list, tuple, set)):
        aliases = [str(a).strip() for a in aliases_raw if str(a).strip()]
    elif isinstance(aliases_raw, str) and aliases_raw.strip():
        aliases = [aliases_raw.strip()]
    stem = sanitize_filename(node.name)
    if node.name.strip() and node.name.strip() != stem and node.name.strip() not in aliases:
        aliases.insert(0, node.name.strip())
    if aliases:
        fm["aliases"] = aliases

    fm["tags"] = [f"kg/{node.label.lower()}"]

    for prop_key in FRONTMATTER_PROP_ORDER:
        val = node.props.get(prop_key)
        if val is not None and val != "":
            fm[prop_key] = val

    if "sensitivity" not in fm:
        fm["sensitivity"] = "normal"

    fm["synced_at"] = synced_at
    return fm


def _render_kg_section(node: NoteNode) -> str:
    """Render the auto-managed Knowledge Graph block wrapped in KG markers."""
    lines: List[str] = [KG_START_MARKER]

    # Overview prose properties (description, rationale, quote)
    overview_lines: List[str] = []
    for k in PROSE_PROP_KEYS:
        val = node.props.get(k)
        if val is not None and str(val).strip():
            overview_lines.append(f"- **{k.capitalize()}:** {str(val).strip()}")
    if overview_lines:
        lines.append("## Overview")
        lines.extend(overview_lines)
        lines.append("")

    # Outgoing relationships -> [[Target]] WikiLinks
    lines.append("## Outgoing Links")
    if node.outgoing:
        sorted_out = sorted(
            node.outgoing,
            key=lambda l: (l.rel_type, l.target_type, l.target_name.lower()),
        )
        seen_out: Set[tuple] = set()
        for link in sorted_out:
            sig = (link.rel_type, link.target_key, link.label_override)
            if sig in seen_out:
                continue
            seen_out.add(sig)
            wiki = format_wikilink(link.target_name)
            rel_txt = _format_rel_label(link)
            conf_txt = f" *(conf: {link.confidence:.2f})*" if link.confidence is not None else ""
            lines.append(f"- **{rel_txt}** → {wiki} *({link.target_type})*{conf_txt}")
    else:
        lines.append("_No outgoing graph links yet._")
    lines.append("")

    # Incoming relationships -> Bi-directional backlinks [[Source]]
    lines.append("## Incoming Backlinks")
    if node.incoming:
        sorted_in = sorted(
            node.incoming,
            key=lambda l: (l.rel_type, l.target_type, l.target_name.lower()),
        )
        seen_in: Set[tuple] = set()
        for link in sorted_in:
            sig = (link.rel_type, link.target_key, link.label_override)
            if sig in seen_in:
                continue
            seen_in.add(sig)
            wiki = format_wikilink(link.target_name)
            rel_txt = _format_rel_label(link)
            lines.append(f"- {wiki} *({link.target_type})* — **{rel_txt}** → {node.name}")
    else:
        lines.append("_No incoming backlinks yet._")

    lines.append(KG_END_MARKER)
    return "\n".join(lines)


def extract_personal_notes(existing_content: Optional[str]) -> str:
    """Extract the user-authored portion after KG_END_MARKER (or non-managed body)."""
    if not existing_content:
        return ""

    end_idx = existing_content.find(KG_END_MARKER)
    if end_idx != -1:
        tail = existing_content[end_idx + len(KG_END_MARKER) :]
        return tail.strip()

    # If note existed before KG sync (no markers yet), preserve entire body after frontmatter
    body = _FRONTMATTER_RE.sub("", existing_content).strip()
    # Drop a duplicate top-level H1 if present
    body = re.sub(r"\A#\s+[^\n]+\n*", "", body).strip()
    return body


def render_note(
    node: NoteNode,
    existing_content: Optional[str] = None,
    synced_at: Optional[str] = None,
) -> str:
    """Render a complete Obsidian Markdown note while preserving user Personal Notes.

    Non-destructive contract:
    - Frontmatter and the block between ``<!-- KG:START -->`` and ``<!-- KG:END -->``
      are deterministically regenerated from Neo4j.
    - Any user text after ``<!-- KG:END -->`` (e.g. ``## Personal Notes``) is preserved verbatim.
    """
    ts = synced_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fm = _build_frontmatter(node, synced_at=ts)
    fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()

    kg_section = _render_kg_section(node)
    preserved_tail = extract_personal_notes(existing_content)

    if preserved_tail:
        if PERSONAL_NOTES_HEADER.lower() not in preserved_tail.lower():
            tail_block = f"{PERSONAL_NOTES_HEADER}\n{preserved_tail}"
        else:
            tail_block = preserved_tail
    else:
        tail_block = f"{PERSONAL_NOTES_HEADER}\n"

    return f"---\n{fm_yaml}\n---\n\n# {node.name}\n\n{kg_section}\n\n{tail_block.rstrip()}\n"


def extract_wikilinks(markdown_text: str) -> List[str]:
    """Extract unique Obsidian [[WikiLink]] target stems from Markdown text in order."""
    seen: Set[str] = set()
    targets: List[str] = []
    for match in _WIKILINK_RE.finditer(markdown_text or ""):
        target = match.group(1).strip()
        if target and target.lower() not in seen:
            seen.add(target.lower())
            targets.append(target)
    return targets


def parse_note(markdown_text: str) -> ParsedNote:
    """Parse an Obsidian Markdown note into frontmatter, KG block, personal notes, and WikiLinks."""
    frontmatter: Dict[str, Any] = {}
    body = markdown_text or ""

    fm_match = _FRONTMATTER_RE.match(body)
    if fm_match:
        loaded = yaml.safe_load(fm_match.group(1))
        if isinstance(loaded, dict):
            frontmatter = loaded
        body = body[fm_match.end() :]

    title: Optional[str] = None
    h1_match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
    if h1_match:
        title = h1_match.group(1).strip()

    kg_block: Optional[str] = None
    start_idx = markdown_text.find(KG_START_MARKER)
    end_idx = markdown_text.find(KG_END_MARKER)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        kg_block = markdown_text[start_idx : end_idx + len(KG_END_MARKER)]

    raw_tail = extract_personal_notes(markdown_text)
    # Strip the standard `## Personal Notes` heading so callers get clean user prose
    personal_notes = re.sub(
        r"\A##\s+Personal Notes\s*\n?",
        "",
        raw_tail,
        flags=re.IGNORECASE,
    ).strip()

    return ParsedNote(
        frontmatter=frontmatter,
        title=title,
        kg_block=kg_block,
        personal_notes=personal_notes,
        wikilinks=extract_wikilinks(markdown_text),
    )
