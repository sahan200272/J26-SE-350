"""SauerkrautLM-GLiNEREL zero-shot entity, relation, and PII extraction package."""

from extractor.glinerel_extractor import (
    DEFAULT_MODEL_ID,
    MODEL_ALIASES,
    ExtractorConfig,
    GLiNERelExtractor,
    chunk_text,
    get_extractor,
    resolve_model_id,
)
from extractor.schema_mapper import (
    DEFAULT_ENTITY_PROMPTS,
    DEFAULT_PII_PROMPTS,
    DEFAULT_RELATION_PROMPTS,
    ENTITY_PROMPT_TO_LABEL,
    RELATION_PROMPT_TO_TYPE,
    ExtractedEntitySpan,
    ExtractedRelationSpan,
    ExtractionResult,
    PIIDetection,
    map_glinerel_to_payload,
)

__all__ = [
    "DEFAULT_ENTITY_PROMPTS",
    "DEFAULT_MODEL_ID",
    "DEFAULT_PII_PROMPTS",
    "DEFAULT_RELATION_PROMPTS",
    "ENTITY_PROMPT_TO_LABEL",
    "MODEL_ALIASES",
    "RELATION_PROMPT_TO_TYPE",
    "ExtractedEntitySpan",
    "ExtractedRelationSpan",
    "ExtractionResult",
    "ExtractorConfig",
    "GLiNERelExtractor",
    "PIIDetection",
    "chunk_text",
    "get_extractor",
    "map_glinerel_to_payload",
    "resolve_model_id",
]
