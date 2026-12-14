"""Unit tests for FastAPI Obsidian bi-directional sync endpoints and Demo UI controls."""

from fastapi.testclient import TestClient

from graph_schema.ingest import IngestResult
from obsidian_sync.graph_to_obsidian import SyncSummary
from obsidian_sync.obsidian_to_graph import ReverseSyncSummary
import main

client = TestClient(main.app)


def test_obsidian_status_endpoint(tmp_path):
    resp = client.get("/obsidian/status", params={"vault_path": str(tmp_path)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["total_notes"] == 0
    assert body["total_wikilinks"] == 0


def test_obsidian_sync_endpoint(monkeypatch, tmp_path):
    captured = {}

    def _fake_sync(config=None, keys=None, include_private=None, prune_orphans=False):
        captured["vault_path"] = str(config.vault_path)
        captured["keys"] = keys
        captured["include_private"] = include_private
        captured["prune_orphans"] = prune_orphans
        return SyncSummary(
            vault_path=str(config.vault_path),
            mode="incremental" if keys else "full",
            notes_created=2,
            wikilinks_generated=4,
        )

    monkeypatch.setattr(main, "sync_graph_to_obsidian", _fake_sync)

    resp = client.post(
        "/obsidian/sync",
        json={
            "vault_path": str(tmp_path),
            "keys": ["asinu", "obsidian sync"],
            "include_private": False,
            "prune_orphans": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "incremental"
    assert body["notes_created"] == 2
    assert body["wikilinks_generated"] == 4
    assert captured["keys"] == ["asinu", "obsidian sync"]


def test_obsidian_reverse_sync_endpoint(monkeypatch, tmp_path):
    def _fake_reverse(config=None, use_glinerel=None, auto_link=True, dry_run=False, refresh_vault=True):
        return ReverseSyncSummary(
            vault_path=str(config.vault_path),
            dry_run=dry_run,
            notes_scanned=3,
            notes_processed=1,
            notes_autolinked=1,
            wikilinks_injected=2,
            nodes_created=1,
            edges_created=2,
        )

    monkeypatch.setattr(main, "sync_obsidian_to_graph", _fake_reverse)

    resp = client.post(
        "/obsidian/reverse-sync",
        json={
            "vault_path": str(tmp_path),
            "use_glinerel": True,
            "auto_link": True,
            "dry_run": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["dry_run"] is True
    assert body["notes_autolinked"] == 1
    assert body["wikilinks_injected"] == 2


def test_ingest_auto_sync_obsidian_hook(monkeypatch):
    synced_keys = []

    def _fake_ingest(payload, dry_run=False):
        return IngestResult(
            nodes_created=1,
            touched={("Person", "asinu"), ("Conversation", "src_1")},
        )

    def _fake_sync(config=None, keys=None):
        synced_keys.extend(keys or [])
        return SyncSummary(vault_path="/tmp/vault", mode="incremental", notes_updated=1, wikilinks_generated=1)

    monkeypatch.setattr(main, "ingest_payload", _fake_ingest)
    monkeypatch.setattr(main, "sync_graph_to_obsidian", _fake_sync)

    resp = client.post(
        "/ingest?sync_obsidian=true",
        json={
            "source": "src_1",
            "entities": [{"type": "Person", "name": "Asinu"}],
            "relationships": [],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "obsidian_sync" in body
    assert body["obsidian_sync"]["mode"] == "incremental"
    # Conversation provenance nodes excluded from Obsidian sync keys
    assert synced_keys == ["asinu"]


def test_demo_ui_includes_obsidian_sync_controls():
    resp = client.get("/demo")
    assert resp.status_code == 200
    html = resp.text
    assert "Obsidian Vault Sync" in html
    assert "runObsidianSync()" in html
    assert "runObsidianReverseSync()" in html
    assert "loadObsidianStatus()" in html
