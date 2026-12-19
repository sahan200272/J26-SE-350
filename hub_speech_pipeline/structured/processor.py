"""Session post-processing: transcript -> speakers -> entities -> C1->C2 record -> delivery.

Runs once per completed session, after the watchdog has written the per-chunk WhisperX
transcripts and the session transcript (which it leaves unchanged):

1. **Words** of every chunk on the session timeline (missing aligner times filled).
2. **Diarization** of the whole session (chunks concatenated, one pass, so speaker labels
   are consistent across chunks) - or, as the Table 5 baseline, no diarization (every word
   ``Speaker 1``).
3. **Speaker attribution**: words -> speakers -> speaker turns.
4. **NER** on each turn (rules baseline, spaCy, or GLiNER once approved).
5. **Record** ``c1-c2-transcript/1.0`` + C2 Markdown, both validated, then handed to
   :class:`~hub_speech_pipeline.delivery.handoff.Delivery`.

Each stage is timed (``stage_timing_ms``) for the stage-level latency analysis (FR12).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from hub_speech_pipeline.common.offline import blocked_attempts
from hub_speech_pipeline.common.resources import ResourceMonitor
from hub_speech_pipeline.contract import record as contract
from hub_speech_pipeline.diarization.assign import assign_speakers, build_turns, fill_word_times
from hub_speech_pipeline.diarization.session_audio import SessionAudio
from hub_speech_pipeline.ner.annotate import annotate_turns


def session_words(session_doc: dict) -> list[dict]:
    words = []
    for c in sorted(session_doc.get("chunks", []), key=lambda c: c["seq"]):
        for seg in c.get("segments", []):
            for w in seg.get("words", []):
                words.append(dict(w) | {"chunk_seq": c["seq"]})
    return fill_word_times(words)


class SessionProcessor:
    def __init__(self, tagger, delivery, diarizer=None, load_audio: Callable[[Path], object] | None = None,
                 asr_info: dict | None = None, speaker_limits: dict | None = None,
                 max_pause_s: float = 2.0, log: Callable[[str], None] = print, monitor=None,
                 hardware: dict | None = None):
        if diarizer is not None and load_audio is None:
            raise ValueError("diarization needs load_audio")
        self.tagger, self.delivery, self.diarizer, self.load_audio = tagger, delivery, diarizer, load_audio
        self.asr_info = asr_info or {}
        self.speaker_limits = speaker_limits or {}
        self.max_pause_s, self.log = max_pause_s, log
        self.monitor, self.hardware = monitor, hardware  # resource sampling, hardware description

    def process(self, session_doc: dict, manifest: dict, audio_paths: dict[int, Path]) -> dict:
        own = self.monitor is None
        monitor = ResourceMonitor().start() if own else self.monitor
        since = monitor.mark()
        try:
            return self._process(session_doc, manifest, audio_paths, monitor, since)
        finally:
            if own:
                monitor.stop()

    def _process(self, session_doc, manifest, audio_paths, monitor, since) -> dict:
        sid = session_doc["session_id"]
        timing: dict[str, float] = {
            "asr_total_ms": round(sum(c["timing"]["total_ms"] for c in session_doc.get("chunks", [])), 1)}
        warnings: list[str] = []
        t0 = time.perf_counter()
        words = session_words(session_doc)
        diar_turns, diar_info = [], {"diarization_model": None, "strategy": "none (baseline: single speaker)"}
        if self.diarizer is not None and words:
            t = time.perf_counter()
            pieces = [(c["chunk_start_ms"], self.load_audio(audio_paths[c["seq"]]))
                      for c in sorted(session_doc["chunks"], key=lambda c: c["seq"]) if c["seq"] in audio_paths]
            audio = SessionAudio(pieces)
            timing["diarization_decode_ms"] = round((time.perf_counter() - t) * 1000, 1)
            with monitor.stage("diarization"):
                result = self.diarizer.diarize(audio.audio, audio.sample_rate, **self.speaker_limits)
            timing["diarization_ms"] = result.elapsed_ms
            diar_turns = audio.map_turns(result.exclusive_turns)
            diar_info = dict(self.diarizer.info) | {"speakers_found": len(result.speakers),
                                                    "diarized_audio_s": result.audio_s}
            if not diar_turns:
                warnings.append("diarization found no speech; all words attributed to Speaker 1")
        t = time.perf_counter()
        assigned = assign_speakers(words, diar_turns) if diar_turns else [
            dict(w) | {"speaker_raw": None, "speaker_confidence": None} for w in words]
        turns = build_turns(assigned, self.max_pause_s)
        for i, turn in enumerate(turns, 1):
            turn["id"] = f"t{i:04d}"
        unattributed = sum(1 for w in assigned if diar_turns and w.get("speaker_raw") is None)
        if unattributed:
            warnings.append(f"{unattributed} words had no diarization turn nearby and inherited a speaker")
        estimated = sum(1 for w in words if w.get("time_estimated"))
        if estimated:
            warnings.append(f"{estimated} words had no aligner timestamp; times estimated from neighbours")
        timing["attribution_ms"] = round((time.perf_counter() - t) * 1000, 1)
        with monitor.stage("ner"):
            entities, timing["ner_ms"] = annotate_turns(turns, self.tagger)
        t = time.perf_counter()
        models = {"asr": self.asr_info, "diarization": diar_info, "ner": self.tagger.info}
        rec = contract.build_record(session_doc, manifest, turns, entities, models, timing, blocked_attempts(),
                                    diarized=bool(diar_turns), warnings=warnings)
        errors = contract.validate_record(rec)
        markdown = None
        if not errors and rec["status"] == "ok":
            markdown = contract.render_c2_markdown(rec)
            errors = contract.validate_markdown(markdown, rec)
        timing["contract_ms"] = round((time.perf_counter() - t) * 1000, 1)
        rec["processing"]["stage_timing_ms"] = timing
        rec["processing"]["postprocess_wall_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        rec["processing"]["resources"] = monitor.stage_summaries(since)
        if self.hardware is not None:
            rec["processing"]["hardware"] = self.hardware
        self.delivery.submit(rec, markdown, errors)
        self.log(f"[c1->c2] {sid}: {len(rec['speakers'])} speakers, {len(turns)} turns, {len(entities)} entities "
                 f"({', '.join(f'{k} {v:.0f} ms' for k, v in timing.items())})")
        return rec

    def tick(self) -> None:
        """Called on every watchdog poll: retries deliveries whose back-off has expired."""
        self.delivery.retry_due()
