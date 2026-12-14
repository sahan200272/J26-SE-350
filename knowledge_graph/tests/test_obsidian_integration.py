"""End-to-end bi-directional integration tests for Obsidian Vault Sync (RP-28)."""

import pytest

from graph_schema.ingest import IngestResult
from obsidian_sync.graph_to_obsidian import (
    get_vault_status,
    sync_graph_to_obsidian,
    sync_nodes_to_vault,
)
from obsidian_sync.markdown_renderer import NoteLink, NoteNode, parse_note
from obsidian_sync.obsidian_to_graph import sync_obsidian_to_graph
from obsidian_sync.vault_config import VaultConfig


def test_bidirectional_round_trip_filesystem_workflow(tmp_path):
    """Verify full bi-directional workflow without external Neo4j:
    1. Sync initial graph -> Obsidian creates bi-directional notes + index.
    2. User edits Personal Notes mentioning another entity in plain text.
    3. Reverse sync injects autonomous [[WikiLinks]] and ingests new edges.
    4. Graph resync refreshes backlinks while preserving user Personal Notes.
    """
    cfg = VaultConfig(vault_path=tmp_path)

    # Step 1: Initial Graph -> Obsidian sync
    initial_nodes = [
        NoteNode(
            key="asinu",
            name="Asinu",
            label="Person",
            props={"title": "Researcher"},
            outgoing=[NoteLink("LEADS", "knowledge graph", "Knowledge Graph", "Project", confidence=0.95)],
            incoming=[NoteLink("ASSIGNED_TO", "obsidian sync", "Obsidian Sync", "Task", confidence=0.92)],
        ),
        NoteNode(
            key="obsidian sync",
            name="Obsidian Sync",
            label="Task",
            props={"status": "in progress"},
            outgoing=[NoteLink("ASSIGNED_TO", "asinu", "Asinu", "Person", confidence=0.92)],
        ),
        NoteNode(
            key="knowledge graph",
            name="Knowledge Graph",
            label="Project",
            props={"status": "active"},
            incoming=[NoteLink("LEADS", "asinu", "Asinu", "Person", confidence=0.95)],
        ),
    ]
    sync1 = sync_nodes_to_vault(initial_nodes, config=cfg, mode="full")
    assert sync1.notes_created == 3

    # Step 2: User writes plain-text prose inside Obsidian Sync's Personal Notes
    task_path = tmp_path / "Tasks" / "Obsidian Sync.md"
    task_path.write_text(
        task_path.read_text(encoding="utf-8")
        + "Demo this module as part of Knowledge Graph with Asinu next week.\n",
        encoding="utf-8",
    )

    # Step 3: Reverse sync injects [[Knowledge Graph]] & [[Asinu]] and captures payload
    captured_payloads = []

    def _fake_ingest(payload, dry_run=False):
        captured_payloads.append(payload)
        return IngestResult(
            nodes_created=0,
            nodes_merged=len(payload.entities),
            edges_created=len(payload.relationships),
            touched={(e.type, e.name.lower()) for e in payload.entities},
        )

    def _fake_refresh(config=None, keys=None):
        # Simulate refreshed graph where Obsidian Sync is now linked to Knowledge Graph
        initial_nodes[1].outgoing.append(
            NoteLink("RELATED_TO", "knowledge graph", "Knowledge Graph", "Project", label_override="wikilinked_in_note")
        )
        initial_nodes[2].incoming.append(
            NoteLink("RELATED_TO", "obsidian sync", "Obsidian Sync", "Task", label_override="wikilinked_in_note")
        )
        sync_nodes_to_vault(initial_nodes, config=config, mode="incremental")

    rev = sync_obsidian_to_graph(
        config=cfg,
        use_glinerel=False,
        auto_link=True,
        dry_run=False,
        refresh_vault=True,
        ingest_fn=_fake_ingest,
        refresh_fn=_fake_refresh,
    )

    assert rev.notes_processed == 1
    assert rev.notes_autolinked == 1
    assert rev.wikilinks_injected == 2
    assert len(captured_payloads) == 1

    # Step 4: Verify user notes preserved with autonomous [[WikiLinks]] AND target got backlink
    parsed_task = parse_note(task_path.read_text(encoding="utf-8"))
    assert "[[Knowledge Graph]]" in parsed_task.personal_notes
    assert "[[Asinu]]" in parsed_task.personal_notes

    proj_md = (tmp_path / "Projects" / "Knowledge Graph.md").read_text(encoding="utf-8")
    assert "[[Obsidian Sync]]" in proj_md

    status = get_vault_status(cfg)
    assert status["total_notes"] == 3
    assert status["managed_notes"] == 3
    assert status["total_wikilinks"] >= 6


@pytest.mark.integration
def test_live_neo4j_to_obsidian_sync(tmp_path):
    """Integration test syncing real Neo4j entities into a temporary Obsidian vault."""
    from graph_schema.schema import get_driver

    try:
        driver = get_driver()
        driver.verify_connectivity()
        driver.close()
    except Exception as exc:
        pytest.skip(f"Neo4j is not running locally: {exc}")

    cfg = VaultConfig(vault_path=tmp_path, include_private=False)
    summary = sync_graph_to_obsidian(config=cfg)
    assert summary.vault_path == str(tmp_path)
    assert (tmp_path / "_KG_Index.md").exists()
    assert (tmp_path / ".obsidian" / "graph.json").exists()
