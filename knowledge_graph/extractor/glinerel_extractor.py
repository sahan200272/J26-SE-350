"""SauerkrautLM-GLiNEREL live extraction engine for Knowledge Graph construction.

Runs joint zero-shot Named Entity Recognition (NER), PII detection, and Relation
Extraction (RE) locally in a single encoder pass using `glinerel-fast`.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from extractor.schema_mapper import (
    DEFAULT_ENTITY_PROMPTS,
    DEFAULT_PII_PROMPTS,
    DEFAULT_RELATION_PROMPTS,
    ExtractionResult,
    map_glinerel_to_payload,
)

logger = logging.getLogger(__name__)

# Supported shorthand aliases for the VAGOsolutions SauerkrautLM-GLiNEREL family
MODEL_ALIASES: Dict[str, str] = {
    "314m": "VAGOsolutions/SauerkrautLM-GLiNEREL-314m",
    "128m": "VAGOsolutions/SauerkrautLM-GLiNEREL-128m",
    "72m": "VAGOsolutions/SauerkrautLM-GLiNEREL-72m",
}

DEFAULT_MODEL_ID = "VAGOsolutions/SauerkrautLM-GLiNEREL-314m"


def resolve_model_id(model_name: Optional[str]) -> str:
    """Resolve shorthand model alias (e.g. '314m', '128m', '72m') to full HF repo ID."""
    if not model_name:
        return DEFAULT_MODEL_ID
    cleaned = model_name.strip()
    return MODEL_ALIASES.get(cleaned.lower(), cleaned)


@dataclass
class ExtractorConfig:
    """Configuration for the local SauerkrautLM-GLiNEREL extractor."""

    model_name: str = DEFAULT_MODEL_ID
    device: Optional[str] = None  # None -> auto (CUDA > Apple MPS > CPU)
    precision: str = "fp32"  # fp32 | bf16 | fp16
    entity_threshold: float = 0.45
    relation_threshold: float = 0.30
    pii_threshold: float = 0.55
    enable_pii: bool = True
    max_chunk_chars: int = 1400
    chunk_overlap_sentences: int = 1

    @classmethod
    def from_env(cls) -> "ExtractorConfig":
        """Load extractor configuration from environment variables."""
        return cls(
            model_name=resolve_model_id(os.getenv("GLINEREL_MODEL", DEFAULT_MODEL_ID)),
            device=os.getenv("GLINEREL_DEVICE") or None,
            precision=os.getenv("GLINEREL_PRECISION", "fp32"),
            entity_threshold=float(os.getenv("GLINEREL_ENTITY_THRESHOLD", "0.45")),
            relation_threshold=float(os.getenv("GLINEREL_RELATION_THRESHOLD", "0.30")),
            pii_threshold=float(os.getenv("GLINEREL_PII_THRESHOLD", "0.55")),
            enable_pii=os.getenv("GLINEREL_ENABLE_PII", "true").lower() not in {"0", "false", "no"},
            max_chunk_chars=int(os.getenv("GLINEREL_MAX_CHUNK_CHARS", "1400")),
        )


_SENTENCE_RE = re.compile(r"[^\n.!?]+(?:[.!?]+(?:\s+|$)|\n+|$)")


def chunk_text(
    text: str,
    max_chars: int = 1400,
    overlap_sentences: int = 1,
) -> List[Tuple[int, str]]:
    """Split long transcripts into sentence-aligned chunks preserving character offsets.

    Returns a list of ``(char_offset, chunk_str)`` tuples where ``text[offset:offset+len(chunk)] == chunk``.
    """
    if not text or not text.strip():
        return []
    if len(text) <= max_chars:
        return [(0, text)]

    sentences: List[Tuple[int, int]] = [
        (m.start(), m.end()) for m in _SENTENCE_RE.finditer(text) if m.group(0).strip()
    ]
    if not sentences:
        return [(0, text)]

    chunks: List[Tuple[int, str]] = []
    idx = 0
    n = len(sentences)

    while idx < n:
        start_char = sentences[idx][0]
        end_idx = idx
        while end_idx < n and (sentences[end_idx][1] - start_char) <= max_chars:
            end_idx += 1

        if end_idx == idx:
            # Single sentence exceeds max_chars; emit a hard slice
            hard_end = min(start_char + max_chars, len(text))
            chunks.append((start_char, text[start_char:hard_end]))
            idx += 1
            continue

        end_char = sentences[end_idx - 1][1]
        chunks.append((start_char, text[start_char:end_char]))

        if end_idx >= n:
            break

        next_idx = max(idx + 1, end_idx - max(0, overlap_sentences))
        idx = next_idx

    return chunks


def _shift_chunk_output(raw_chunk: Dict[str, Any], offset: int) -> Dict[str, Any]:
    """Shift entity and relation character offsets from chunk-local to full-text coordinates."""
    if offset == 0:
        return raw_chunk

    shifted_entities: List[Dict[str, Any]] = []
    for ent in raw_chunk.get("entities") or []:
        ent_copy = dict(ent)
        if ent_copy.get("start") is not None:
            ent_copy["start"] = int(ent_copy["start"]) + offset
        if ent_copy.get("end") is not None:
            ent_copy["end"] = int(ent_copy["end"]) + offset
        shifted_entities.append(ent_copy)

    shifted_relations: List[Dict[str, Any]] = []
    for rel in raw_chunk.get("relations") or []:
        rel_copy = dict(rel)
        for side in ("head", "tail"):
            ep = rel_copy.get(side)
            if isinstance(ep, dict):
                ep_copy = dict(ep)
                if ep_copy.get("start") is not None:
                    ep_copy["start"] = int(ep_copy["start"]) + offset
                if ep_copy.get("end") is not None:
                    ep_copy["end"] = int(ep_copy["end"]) + offset
                rel_copy[side] = ep_copy
        shifted_relations.append(rel_copy)

    return {"entities": shifted_entities, "relations": shifted_relations}


class GLiNERelExtractor:
    """Lazy-loaded local SauerkrautLM-GLiNEREL extractor producing validated KG Payloads."""

    def __init__(
        self,
        config: Optional[ExtractorConfig] = None,
        model: Optional[Any] = None,
    ) -> None:
        self.config = config or ExtractorConfig.from_env()
        self.config.model_name = resolve_model_id(self.config.model_name)
        self._model: Optional[Any] = model

    @property
    def is_loaded(self) -> bool:
        """Whether the underlying GLiNERel model weights are loaded in memory."""
        return self._model is not None

    def load(self) -> Any:
        """Load the SauerkrautLM-GLiNEREL checkpoint if not already loaded."""
        if self._model is not None:
            return self._model

        from glinerel_fast import GLiNERel

        t0 = time.perf_counter()
        logger.info(
            "Loading SauerkrautLM-GLiNEREL model '%s' (device=%s, precision=%s)...",
            self.config.model_name,
            self.config.device or "auto",
            self.config.precision,
        )
        self._model = GLiNERel.from_pretrained(
            self.config.model_name,
            device=self.config.device,
            precision=self.config.precision,
        )
        load_ms = (time.perf_counter() - t0) * 1000.0
        logger.info(
            "Loaded %s on device=%s in %.1f ms",
            self.config.model_name,
            getattr(self._model, "device", "unknown"),
            load_ms,
        )
        return self._model

    def extract(
        self,
        text: str,
        source: str = "glinerel_text_extract",
        timestamp: Optional[str] = None,
        entity_prompts: Optional[Sequence[str]] = None,
        relation_prompts: Optional[Sequence[str]] = None,
        pii_prompts: Optional[Sequence[str]] = None,
        enable_pii: Optional[bool] = None,
        entity_threshold: Optional[float] = None,
        relation_threshold: Optional[float] = None,
        pii_threshold: Optional[float] = None,
        merge_mentions: bool = True,
    ) -> ExtractionResult:
        """Extract entities, relations, and PII from raw text into a KG ExtractionResult."""
        ent_thresh = self.config.entity_threshold if entity_threshold is None else entity_threshold
        rel_thresh = self.config.relation_threshold if relation_threshold is None else relation_threshold
        pii_thresh = self.config.pii_threshold if pii_threshold is None else pii_threshold
        use_pii = self.config.enable_pii if enable_pii is None else enable_pii

        chunks = chunk_text(
            text,
            max_chars=self.config.max_chunk_chars,
            overlap_sentences=self.config.chunk_overlap_sentences,
        )
        if not chunks:
            return map_glinerel_to_payload(
                {"entities": [], "relations": []},
                source=source,
                timestamp=timestamp,
                entity_threshold=ent_thresh,
                relation_threshold=rel_thresh,
                pii_threshold=pii_thresh,
                model_name=self.config.model_name,
                latency_ms=0.0,
            )

        # Build per-label threshold map so KG entities & PII run in ONE encoder pass
        ent_labels: Dict[str, float] = {
            lbl: ent_thresh for lbl in (entity_prompts or DEFAULT_ENTITY_PROMPTS)
        }
        if use_pii:
            for pii_lbl in (pii_prompts or DEFAULT_PII_PROMPTS):
                ent_labels.setdefault(pii_lbl, pii_thresh)

        rel_labels = list(relation_prompts) if relation_prompts is not None else list(DEFAULT_RELATION_PROMPTS)

        model = self.load()
        t0 = time.perf_counter()

        chunk_texts = [chunk_str for _, chunk_str in chunks]
        if len(chunk_texts) == 1:
            raw_outputs = [
                model.extract(
                    chunk_texts[0],
                    entities=ent_labels,
                    relations=rel_labels,
                    entity_threshold=ent_thresh,
                    relation_threshold=rel_thresh,
                    merge_mentions=merge_mentions,
                )
            ]
        else:
            raw_outputs = model.extract(
                chunk_texts,
                entities=ent_labels,
                relations=rel_labels,
                entity_threshold=ent_thresh,
                relation_threshold=rel_thresh,
                merge_mentions=merge_mentions,
            )

        latency_ms = (time.perf_counter() - t0) * 1000.0

        merged_entities: List[Dict[str, Any]] = []
        merged_relations: List[Dict[str, Any]] = []
        for (offset, _), chunk_out in zip(chunks, raw_outputs):
            shifted = _shift_chunk_output(chunk_out, offset)
            merged_entities.extend(shifted.get("entities") or [])
            merged_relations.extend(shifted.get("relations") or [])

        return map_glinerel_to_payload(
            {"entities": merged_entities, "relations": merged_relations},
            source=source,
            timestamp=timestamp,
            entity_threshold=ent_thresh,
            relation_threshold=rel_thresh,
            pii_threshold=pii_thresh,
            model_name=self.config.model_name,
            latency_ms=latency_ms,
        )

    def redact_pii(
        self,
        text: str,
        pii_prompts: Optional[Sequence[str]] = None,
        threshold: Optional[float] = None,
    ) -> str:
        """Return text with detected PII spans replaced by [LABEL] placeholders."""
        if not text or not text.strip():
            return text
        model = self.load()
        labels = list(pii_prompts) if pii_prompts is not None else list(DEFAULT_PII_PROMPTS)
        thresh = self.config.pii_threshold if threshold is None else threshold
        return model.redact(text, labels=labels, threshold=thresh)


_DEFAULT_EXTRACTOR: Optional[GLiNERelExtractor] = None


def get_extractor(reset: bool = False) -> GLiNERelExtractor:
    """Return the process-wide cached GLiNERelExtractor singleton."""
    global _DEFAULT_EXTRACTOR
    if reset or _DEFAULT_EXTRACTOR is None:
        _DEFAULT_EXTRACTOR = GLiNERelExtractor()
    return _DEFAULT_EXTRACTOR
