"""Configuration, folder layout, and safe filename/WikiLink helpers for Obsidian Sync."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Dict, Set

# Map Knowledge Graph NodeLabels to human-friendly Obsidian vault folders
LABEL_TO_FOLDER: Dict[str, str] = {
    "Person": "People",
    "Team": "Teams",
    "Organization": "Organizations",
    "Project": "Projects",
    "Task": "Tasks",
    "Goal": "Goals",
    "Meeting": "Meetings",
    "Decision": "Decisions",
    "Issue": "Issues",
    "Question": "Questions",
    "Idea": "Ideas",
    "Document": "Documents",
    "Tool": "Tools",
    "Metric": "Metrics",
    "Deadline": "Deadlines",
    "Event": "Events",
    "Location": "Locations",
    "Topic": "Topics",
    "Concept": "Concepts",
    "Preference": "Preferences",
    "Note": "Notes",
    "Item": "Items",
}

# Provenance & audit labels excluded from Obsidian note generation by default
EXCLUDED_LABELS: Set[str] = {"Conversation", "ChangeLog"}

# Characters forbidden in cross-platform filenames or Obsidian WikiLink targets
_ILLEGAL_FILENAME_RE = re.compile(r'[/\\:*?"<>|#\[\]^]+')
_WHITESPACE_RE = re.compile(r"\s+")

DEFAULT_VAULT_DIR = Path(__file__).resolve().parent.parent / "obsidian_vault"


@dataclass
class VaultConfig:
    """Runtime settings for the local Obsidian vault sync."""

    vault_path: Path = DEFAULT_VAULT_DIR
    include_private: bool = False
    auto_sync_on_ingest: bool = False
    enable_glinerel_reverse_sync: bool = True

    @classmethod
    def from_env(cls) -> "VaultConfig":
        """Load VaultConfig from environment variables with safe local defaults."""
        raw_path = os.getenv("OBSIDIAN_VAULT_PATH", "").strip()
        vault_path = Path(raw_path).expanduser().resolve() if raw_path else DEFAULT_VAULT_DIR
        return cls(
            vault_path=vault_path,
            include_private=os.getenv("OBSIDIAN_INCLUDE_PRIVATE", "false").lower() in {"1", "true", "yes"},
            auto_sync_on_ingest=os.getenv("OBSIDIAN_AUTO_SYNC", "false").lower() in {"1", "true", "yes"},
            enable_glinerel_reverse_sync=os.getenv("OBSIDIAN_REVERSE_GLINEREL", "true").lower()
            not in {"0", "false", "no"},
        )


def folder_for_label(label: str) -> str:
    """Return the Obsidian vault subfolder name for a KG NodeLabel."""
    return LABEL_TO_FOLDER.get(label, "Concepts")


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Sanitize an entity display name into a valid Obsidian note stem (without .md)."""
    cleaned = _ILLEGAL_FILENAME_RE.sub(" - ", name.strip())
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .-")
    if not cleaned:
        cleaned = "Untitled Entity"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .-")
    return cleaned


def note_path_for_entity(vault_path: Path, label: str, name: str) -> Path:
    """Return the target Markdown file path inside the Obsidian vault for a KG entity."""
    folder = folder_for_label(label)
    stem = sanitize_filename(name)
    return Path(vault_path) / folder / f"{stem}.md"


def format_wikilink(name: str, alias: str | None = None) -> str:
    """Format an Obsidian WikiLink [[Target]] or [[Target|Display]] safely."""
    stem = sanitize_filename(name)
    display = (alias or name).strip()
    # Replace pipe/brackets inside display text so WikiLink syntax stays valid
    display_safe = display.replace("|", "-").replace("[", "(").replace("]", ")")
    if display_safe and display_safe != stem:
        return f"[[{stem}|{display_safe}]]"
    return f"[[{stem}]]"
