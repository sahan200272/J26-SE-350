"""Entity annotation of speaker-attributed turns.

The tagger runs on each turn's text (so every entity belongs to exactly one turn and one
speaker). Character spans are mapped back to the turn's words (``char_start``/``char_end``
from :func:`hub_speech_pipeline.diarization.assign.build_turns`) to give each entity
session times, the speaker, the mean ASR word score and the mean speaker-assignment
confidence of its words.
"""

from __future__ import annotations

import statistics
import time


def _words_in(turn: dict, start: int, end: int) -> list[dict]:
    return [w for w in turn.get("words", []) if w["char_end"] > start and w["char_start"] < end]


def _mean(values) -> float | None:
    values = [v for v in values if v is not None]
    return round(statistics.fmean(values), 3) if values else None


def annotate_turns(turns: list[dict], tagger) -> tuple[list[dict], float]:
    """(entities, elapsed ms). ``turns`` must carry ``id``, ``speaker``, ``text``, ``words``."""
    entities: list[dict] = []
    t0 = time.perf_counter()
    for turn in turns:
        for span in tagger.tag(turn["text"]):
            words = _words_in(turn, span.start, span.end)
            entities.append({
                "id": f"e{len(entities) + 1:04d}",
                "type": span.type,
                "text": span.text,
                "turn_id": turn["id"],
                "speaker": turn["speaker"],
                "char_start": span.start,
                "char_end": span.end,
                "start_s": words[0]["session_start"] if words else turn.get("start_s"),
                "end_s": words[-1]["session_end"] if words else turn.get("end_s"),
                "confidence": {
                    "entity": span.score,
                    "asr_word_score_mean": _mean(w.get("score") for w in words),
                    "speaker_assignment_mean": _mean(w.get("speaker_confidence") for w in words),
                },
                "source": span.source,
            })
    return entities, round((time.perf_counter() - t0) * 1000, 1)
