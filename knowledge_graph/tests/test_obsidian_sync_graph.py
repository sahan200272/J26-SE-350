"""Unit tests for Neo4j -> Obsidian Vault synchronization engine (filesystem + mocked Neo4j)."""

import json

from obsidian_sync.graph_to_obsidian import (
    get_vault_status,
    sync_nodes_to_vault,
)
from obsidian_sync.markdown_renderer import NoteLink, NoteNode, parse_note
from obsidian_sync.vault_config import VaultConfig


def _sample_nodes():
    return [
        NoteNode(
            key="asinu",
            name="Asinu",
            label="Person",
            props={"title": "Researcher", "sensitivity": "normal"},
            outgoing=[
                NoteLink("LEADS", "knowledge graph", "Knowledge Graph", "Project", confidence=0.95),
            ],
            incoming=[
                NoteLink("ASSIGNED_TO", "obsidian sync", "Obsidian Sync", "Task", confidence=0.92),
            ],
        ),
        NoteNode(
            key="obsidian sync",
            name="Obsidian Sync",
            label="Task",
            props={"status": "in progress", "priority": "high"},
            outgoing=[
                NoteLink("ASSIGNED_TO", "asinu", "Asinu", "Person", confidence=0.92),
                NoteLink("PART_OF", "knowledge graph", "Knowledge Graph", "Project", confidence=0.90),
            ],
        ),
        NoteNode(
            key="knowledge graph",
            name="Knowledge Graph",
            label="Project",
            props={"status": "active"},
            incoming=[
                NoteLink("LEADS", "asinu", "Asinu", "Person", confidence=0.95),
                NoteLink("PART_OF", "obsidian sync", "Obsidian Sync", "Task", confidence=0.90),
            ],
        ),
        NoteNode(
            key="secret contact",
            name="Secret Contact",
            label="Person",
            props={"sensitivity": "private", "email": "secret@example.com"},
        ),
    ]


def test_full_sync_writes_bidirectional_notes_index_and_graph_config(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path, include_private=False)
    summary = sync_nodes_to_vault(_sample_nodes(), config=cfg, mode="full", synced_at="2026-12-11T11:00:00Z")

    assert summary.notes_created == 3
    assert summary.notes_updated == 0
    assert summary.private_skipped == 1
    assert summary.wikilinks_generated >= 4

    # Verify folder structure & bi-directional WikiLinks
    asinu_md = (tmp_path / "People" / "Asinu.md").read_text(encoding="utf-8")
    task_md = (tmp_path / "Tasks" / "Obsidian Sync.md").read_text(encoding="utf-8")
    proj_md = (tmp_path / "Projects" / "Knowledge Graph.md").read_text(encoding="utf-8")

    assert "[[Knowledge Graph]]" in asinu_md
    assert "[[Obsidian Sync]]" in asinu_md  # Incoming backlink
    assert "[[Asinu]]" in task_md           # Outgoing link
    assert "[[Obsidian Sync]]" in proj_md   # Incoming backlink

    # Private node must NOT be created
    assert not (tmp_path / "People" / "Secret Contact.md").exists()

    # Map of Content index and Obsidian graph color config created
    index_md = (tmp_path / "_KG_Index.md").read_text(encoding="utf-8")
    assert "[[Asinu]]" in index_md
    assert "[[Obsidian Sync]]" in index_md
    assert "Secret Contact" not in index_md

    graph_cfg = json.loads((tmp_path / ".obsidian" / "graph.json").read_text(encoding="utf-8"))
    assert len(graph_cfg["colorGroups"]) >= 5


def test_sync_is_idempotent_and_preserves_personal_notes(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path)
    nodes = _sample_nodes()[:3]

    first = sync_nodes_to_vault(nodes, config=cfg, mode="full", synced_at="2026-12-11T11:00:00Z")
    assert first.notes_created == 3

    # Re-run with a newer timestamp only -> 0 files rewritten
    second = sync_nodes_to_vault(nodes, config=cfg, mode="full", synced_at="2026-12-11T12:00:00Z")
    assert second.notes_created == 0
    assert second.notes_updated == 0
    assert second.notes_unchanged == 3

    # User adds manual notes to Asinu.md, then Neo4j updates Asinu's title
    asinu_path = tmp_path / "People" / "Asinu.md"
    asinu_path.write_text(
        asinu_path.read_text(encoding="utf-8") + "Personal reminder: check [[RP-28]] rubric.\n",
        encoding="utf-8",
    )
    nodes[0].props["title"] = "Lead AI Researcher"

    third = sync_nodes_to_vault(nodes, config=cfg, mode="full", synced_at="2026-12-11T13:00:00Z")
    assert third.notes_updated == 1
    assert third.notes_unchanged == 2

    parsed = parse_note(asinu_path.read_text(encoding="utf-8"))
    assert parsed.frontmatter["title"] == "Lead AI Researcher"
    assert "Personal reminder: check [[RP-28]] rubric." in parsed.personal_notes


def test_safe_orphan_pruning_preserves_notes_with_user_content(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path)
    nodes = _sample_nodes()[:3]
    sync_nodes_to_vault(nodes, config=cfg, mode="full")

    # Add user content to Projects/Knowledge Graph.md, leave Tasks/Obsidian Sync.md untouched
    proj_path = tmp_path / "Projects" / "Knowledge Graph.md"
    proj_path.write_text(
        proj_path.read_text(encoding="utf-8") + "Important thesis notes — do not delete!\n",
        encoding="utf-8",
    )

    # Full sync with only Asinu remaining + prune_orphans=True
    res = sync_nodes_to_vault([nodes[0]], config=cfg, mode="full", prune_orphans=True)

    # Empty orphaned Task note is pruned
    assert not (tmp_path / "Tasks" / "Obsidian Sync.md").exists()
    assert res.notes_pruned == 1

    # Orphaned Project note with user Personal Notes is safely preserved with a warning
    assert proj_path.exists()
    assert len(res.warnings) == 1


def test_get_vault_status_reports_managed_and_manual_notes(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path)
    sync_nodes_to_vault(_sample_nodes()[:3], config=cfg, mode="full")

    # Add a purely manual note created by the user in Obsidian
    manual_note = tmp_path / "Notes" / "Daily Scratchpad.md"
    manual_note.parent.mkdir(parents=True, exist_ok=True)
    manual_note.write_text("# Daily Scratchpad\nMet with [[Asinu]] today.\n", encoding="utf-8")

    status = get_vault_status(cfg)
    assert status["exists"] is True
    assert status["total_notes"] == 4
    assert status["managed_notes"] == 3
    assert status["manual_notes"] == 1
    assert status["folders"]["People"] == 1
    assert status["folders"]["Notes"] == 1
    assert status["total_wikilinks"] >= 5
