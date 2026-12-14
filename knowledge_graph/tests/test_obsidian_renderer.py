"""Unit tests for Obsidian Vault configuration and bi-directional Markdown rendering."""

from pathlib import Path

from obsidian_sync.markdown_renderer import (
    KG_END_MARKER,
    KG_START_MARKER,
    NoteLink,
    NoteNode,
    extract_wikilinks,
    parse_note,
    render_note,
)
from obsidian_sync.vault_config import (
    VaultConfig,
    folder_for_label,
    format_wikilink,
    note_path_for_entity,
    sanitize_filename,
)


def test_sanitize_filename_and_wikilink_formatting():
    assert sanitize_filename("Obsidian Sync") == "Obsidian Sync"
    assert sanitize_filename("API: Auth / OAuth2?") == "API - Auth - OAuth2"
    assert sanitize_filename("   ") == "Untitled Entity"

    assert format_wikilink("Asinu") == "[[Asinu]]"
    assert format_wikilink("API: Auth / OAuth2?") == "[[API - Auth - OAuth2|API: Auth / OAuth2?]]"


def test_note_path_uses_label_folders():
    vault = Path("/tmp/test_vault")
    assert note_path_for_entity(vault, "Person", "Asinu Kumarage") == vault / "People" / "Asinu Kumarage.md"
    assert note_path_for_entity(vault, "Task", "Obsidian Sync") == vault / "Tasks" / "Obsidian Sync.md"
    assert note_path_for_entity(vault, "Issue", "CUDA: OOM") == vault / "Issues" / "CUDA - OOM.md"
    assert folder_for_label("UnknownCustomType") == "Concepts"


def test_render_note_frontmatter_and_bidirectional_wikilinks():
    node = NoteNode(
        key="obsidian sync",
        name="Obsidian Sync",
        label="Task",
        props={
            "status": "in progress",
            "priority": "high",
            "aliases": ["RP-28"],
            "description": "Bi-directional Markdown sync with Neo4j",
        },
        outgoing=[
            NoteLink(
                rel_type="ASSIGNED_TO",
                target_key="asinu",
                target_name="Asinu",
                target_type="Person",
                confidence=0.95,
            ),
            NoteLink(
                rel_type="BLOCKED_BY",
                target_key="neo4j migration",
                target_name="Neo4j Migration",
                target_type="Issue",
                confidence=0.88,
            ),
        ],
        incoming=[
            NoteLink(
                rel_type="DISCUSSED",
                target_key="sprint 15 sync",
                target_name="Sprint 15 Sync",
                target_type="Meeting",
            )
        ],
    )

    md = render_note(node, synced_at="2026-12-11T10:00:00Z")

    assert "kg_key: obsidian sync" in md
    assert "kg_type: Task" in md
    assert "kg_managed: true" in md
    assert "- RP-28" in md
    assert "- kg/task" in md
    assert "status: in progress" in md
    assert "sensitivity: normal" in md
    assert "# Obsidian Sync" in md
    assert KG_START_MARKER in md
    assert KG_END_MARKER in md
    assert "**ASSIGNED_TO** → [[Asinu]] *(Person)* *(conf: 0.95)*" in md
    assert "**BLOCKED_BY** → [[Neo4j Migration]] *(Issue)* *(conf: 0.88)*" in md
    assert "[[Sprint 15 Sync]] *(Meeting)* — **DISCUSSED** → Obsidian Sync" in md
    assert "## Personal Notes" in md


def test_render_note_preserves_user_personal_notes_across_resync():
    node_v1 = NoteNode(
        key="asinu",
        name="Asinu",
        label="Person",
        props={"title": "Researcher"},
        outgoing=[
            NoteLink(rel_type="WORKS_ON", target_key="kg", target_name="Knowledge Graph", target_type="Project")
        ],
    )
    initial_md = render_note(node_v1, synced_at="2026-12-11T10:00:00Z")

    # Simulate the user adding personal notes inside Obsidian
    user_edited_md = initial_md + "Remember to demo [[Obsidian Sync]] to the supervisor on Friday.\n- Bring benchmarks.\n"

    # Now Neo4j updates the entity with a new outgoing link and resyncs
    node_v2 = NoteNode(
        key="asinu",
        name="Asinu",
        label="Person",
        props={"title": "Lead Researcher"},
        outgoing=[
            NoteLink(rel_type="WORKS_ON", target_key="kg", target_name="Knowledge Graph", target_type="Project"),
            NoteLink(rel_type="WORKS_AT", target_key="innotech", target_name="InnoTech Labs", target_type="Organization"),
        ],
    )
    resynced_md = render_note(node_v2, existing_content=user_edited_md, synced_at="2026-12-11T10:05:00Z")

    # Graph updates applied
    assert "title: Lead Researcher" in resynced_md
    assert "[[InnoTech Labs]]" in resynced_md
    # User personal notes preserved intact
    assert "Remember to demo [[Obsidian Sync]] to the supervisor on Friday." in resynced_md
    assert "- Bring benchmarks." in resynced_md
    # No duplicate Personal Notes headers
    assert resynced_md.count("## Personal Notes") == 1


def test_parse_note_round_trip():
    node = NoteNode(
        key="knowledge graph",
        name="Knowledge Graph",
        label="Project",
        props={"status": "active"},
        outgoing=[NoteLink(rel_type="USES", target_key="neo4j", target_name="Neo4j", target_type="Tool")],
    )
    md = render_note(node, synced_at="2026-12-11T10:00:00Z")
    md += "Follow up with [[Sarah Chen|Sarah]] regarding [[GraphRAG]].\n"

    parsed = parse_note(md)
    assert parsed.frontmatter["kg_key"] == "knowledge graph"
    assert parsed.frontmatter["kg_type"] == "Project"
    assert parsed.title == "Knowledge Graph"
    assert parsed.kg_block is not None
    assert "Follow up with [[Sarah Chen|Sarah]] regarding [[GraphRAG]]." == parsed.personal_notes
    assert set(parsed.wikilinks) == {"Neo4j", "Sarah Chen", "GraphRAG"}
    assert extract_wikilinks("Link [[A]] and [[B|Alias]] and [[A]]") == ["A", "B"]


def test_vault_config_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    monkeypatch.setenv("OBSIDIAN_INCLUDE_PRIVATE", "true")
    monkeypatch.setenv("OBSIDIAN_AUTO_SYNC", "true")
    cfg = VaultConfig.from_env()
    assert cfg.vault_path == tmp_path.resolve()
    assert cfg.include_private is True
    assert cfg.auto_sync_on_ingest is True
