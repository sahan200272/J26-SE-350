"""Unit tests for Obsidian -> Neo4j reverse sync and autonomous [[WikiLink]] injection."""

from extractor.glinerel_extractor import GLiNERelExtractor
from graph_schema.ingest import IngestResult
from obsidian_sync.graph_to_obsidian import sync_nodes_to_vault
from obsidian_sync.markdown_renderer import NoteNode, parse_note
from obsidian_sync.obsidian_to_graph import (
    inject_wikilinks,
    sync_obsidian_to_graph,
)
from obsidian_sync.vault_config import VaultConfig


class _StubGLiNERelModel:
    def extract(self, texts, entities=None, relations=None, **kwargs):
        return {
            "entities": [
                {"label": "person", "text": "Sarah Chen", "start": 0, "end": 10, "score": 0.98},
                {"label": "issue", "text": "CUDA OOM", "start": 25, "end": 33, "score": 0.92},
            ],
            "relations": [
                {
                    "label": "raised",
                    "head": {"text": "Sarah Chen", "start": 0, "end": 10},
                    "tail": {"text": "CUDA OOM", "start": 25, "end": 33},
                    "score": 0.89,
                }
            ],
        }


def test_inject_wikilinks_wraps_plain_mentions_and_protects_code_and_existing_links():
    prose = (
        "Met with Asinu to review Obsidian Sync and [[Knowledge Graph]].\n"
        "Avoid touching `Asinu` inline code or [Asinu docs](https://example.com/Asinu).\n"
        "```\nAsinu inside fenced code\n```\n"
        "Remember Obsidian Sync depends on Neo4j."
    )
    updated, linked = inject_wikilinks(
        prose,
        entity_names=["Asinu", "Obsidian", "Obsidian Sync", "Knowledge Graph", "Neo4j"],
        self_name="Daily Standup",
    )

    # Longest match wins ("Obsidian Sync" not "Obsidian")
    assert "Met with [[Asinu]] to review [[Obsidian Sync]] and [[Knowledge Graph]]." in updated
    # Protected regions untouched
    assert "`Asinu`" in updated
    assert "[Asinu docs](https://example.com/Asinu)" in updated
    assert "```\nAsinu inside fenced code\n```" in updated
    assert "[[Neo4j]]" in updated
    assert set(linked) == {"Asinu", "Obsidian Sync", "Neo4j"}


def test_inject_wikilinks_skips_self_links():
    updated, linked = inject_wikilinks(
        "Asinu is leading the Knowledge Graph project.",
        entity_names=["Asinu", "Knowledge Graph"],
        self_name="Asinu",
    )
    assert "[[Asinu]]" not in updated
    assert "[[Knowledge Graph]]" in updated
    assert linked == ["Knowledge Graph"]


def test_reverse_sync_autolinks_and_ingests_with_glinerel(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path)
    # Seed vault with two existing KG-managed notes
    sync_nodes_to_vault(
        [
            NoteNode(key="asinu", name="Asinu", label="Person"),
            NoteNode(key="obsidian sync", name="Obsidian Sync", label="Task"),
        ],
        config=cfg,
        mode="full",
    )

    # User creates a manual personal note mentioning known + new entities
    manual_note = tmp_path / "Notes" / "Friday Standup.md"
    manual_note.parent.mkdir(parents=True, exist_ok=True)
    manual_note.write_text(
        "# Friday Standup\n\n"
        "Asinu discussed Obsidian Sync today. Sarah Chen raised the CUDA OOM blocker.\n",
        encoding="utf-8",
    )

    ingested_payloads = []
    refreshed_keys = []

    def _fake_ingest(payload, dry_run=False):
        ingested_payloads.append((payload, dry_run))
        touched = {(e.type, e.name.lower()) for e in payload.entities}
        return IngestResult(
            nodes_created=len(payload.entities),
            edges_created=len(payload.relationships),
            touched=touched,
        )

    def _fake_refresh(config=None, keys=None):
        refreshed_keys.extend(keys or [])

    stub_extractor = GLiNERelExtractor(model=_StubGLiNERelModel())

    summary = sync_obsidian_to_graph(
        config=cfg,
        use_glinerel=True,
        auto_link=True,
        dry_run=False,
        refresh_vault=True,
        extractor=stub_extractor,
        ingest_fn=_fake_ingest,
        refresh_fn=_fake_refresh,
    )

    assert summary.notes_processed == 1
    assert summary.notes_autolinked == 1
    assert summary.wikilinks_injected == 4  # Asinu, Obsidian Sync, Sarah Chen, CUDA OOM
    assert len(ingested_payloads) == 1

    # Verify autonomous [[WikiLinks]] were written back to the user's manual note
    updated_md = manual_note.read_text(encoding="utf-8")
    assert "[[Asinu]]" in updated_md
    assert "[[Obsidian Sync]]" in updated_md
    assert "[[Sarah Chen]]" in updated_md
    assert "[[CUDA OOM]]" in updated_md

    # Verify extracted payload contains both GLiNEREL typed edge and Note MENTIONS edges
    payload = ingested_payloads[0][0]
    rel_triples = {
        (r.from_entity.type, r.from_entity.name, r.type, r.to_entity.type, r.to_entity.name)
        for r in payload.relationships
    }
    assert ("Person", "Sarah Chen", "RAISED", "Issue", "CUDA OOM") in rel_triples
    assert ("Note", "Friday Standup", "MENTIONS", "Person", "Asinu") in rel_triples
    assert ("Note", "Friday Standup", "MENTIONS", "Task", "Obsidian Sync") in rel_triples

    # Incremental backlink refresh triggered for touched keys
    assert "asinu" in refreshed_keys
    assert "obsidian sync" in refreshed_keys


def test_reverse_sync_dry_run_does_not_modify_files(tmp_path):
    cfg = VaultConfig(vault_path=tmp_path)
    sync_nodes_to_vault([NoteNode(key="asinu", name="Asinu", label="Person")], config=cfg, mode="full")

    # Add Personal Notes to existing KG-managed note
    asinu_path = tmp_path / "People" / "Asinu.md"
    sync_nodes_to_vault([NoteNode(key="neo4j", name="Neo4j", label="Tool")], config=cfg, mode="incremental")
    original = asinu_path.read_text(encoding="utf-8") + "Working closely with Neo4j today.\n"
    asinu_path.write_text(original, encoding="utf-8")

    def _fake_ingest(payload, dry_run=False):
        assert dry_run is True
        return IngestResult(nodes_created=0, nodes_merged=len(payload.entities))

    summary = sync_obsidian_to_graph(
        config=cfg,
        use_glinerel=False,
        auto_link=True,
        dry_run=True,
        ingest_fn=_fake_ingest,
    )

    assert summary.dry_run is True
    assert summary.wikilinks_injected == 1
    assert summary.updated_files == []
    # File on disk remains completely unmodified during dry_run
    assert asinu_path.read_text(encoding="utf-8") == original
    assert "[[Neo4j]]" not in parse_note(asinu_path.read_text(encoding="utf-8")).personal_notes
