"""Speaker attribution: diarization turns + ASR words -> speaker-attributed turns.

Pure Python (no model imports), so it is unit-tested without pyannote.

* Diarization gives speaker turns on the **session timeline** (seconds), ideally the
  *exclusive* turns (one speaker at a time), which suit word assignment.
* Every ASR word gets the speaker whose turns overlap it most. A word that overlaps no turn
  (diarization missed it) takes the nearest turn within ``max_gap_s``, else the previous
  word's speaker. ``speaker_confidence`` is the share of the word covered by its speaker's
  turns (0 for a word attributed by proximity or inheritance).
* Diarization labels (``SPEAKER_00``...) become ``Speaker 1``, ``Speaker 2``... in order of
  first appearance in the words, the label form Component 2's parser and resolver expect.
* Consecutive words of one speaker form a turn; a pause longer than ``max_pause_s`` also
  starts a new turn.
"""

from __future__ import annotations

import bisect
import dataclasses


@dataclasses.dataclass(frozen=True)
class SpeakerTurn:
    start: float
    end: float
    speaker: str


def fill_word_times(words: list[dict]) -> list[dict]:
    """Copies of ``words`` (``session_start``/``session_end`` in s) with missing times filled.

    WhisperX's aligner leaves some tokens (numbers, symbols) without times; such a word gets
    the previous word's end (or the next word's start) as a zero-length interval and
    ``time_estimated: True``.
    """
    out = [dict(w) for w in words]
    for i, w in enumerate(out):
        if w.get("session_start") is not None and w.get("session_end") is not None:
            continue
        prev_end = next((out[j]["session_end"] for j in range(i - 1, -1, -1)
                         if out[j].get("session_end") is not None), None)
        next_start = next((words[j]["session_start"] for j in range(i + 1, len(words))
                           if words[j].get("session_start") is not None), None)
        t = prev_end if prev_end is not None else next_start
        if t is None:
            continue
        w["session_start"] = w["session_end"] = t
        w["time_estimated"] = True
    return out


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def assign_speakers(words: list[dict], turns: list[SpeakerTurn], max_gap_s: float = 1.0) -> list[dict]:
    """Copies of ``words`` with ``speaker_raw`` (diarization label or None) and
    ``speaker_confidence``. Words must carry session times (see :func:`fill_word_times`)."""
    turns = sorted(turns, key=lambda t: (t.start, t.end))
    starts = [t.start for t in turns]
    out, previous = [], None
    for word in words:
        w = dict(word)
        s, e = w.get("session_start"), w.get("session_end")
        speaker, confidence = None, 0.0
        if s is not None and e is not None and turns:
            # turns that can overlap [s, e]: those starting before e
            hi = bisect.bisect_right(starts, e)
            by_speaker: dict[str, float] = {}
            for t in turns[:hi]:
                ov = _overlap(s, max(e, s + 1e-3), t.start, t.end)
                if ov > 0:
                    by_speaker[t.speaker] = by_speaker.get(t.speaker, 0.0) + ov
            if by_speaker:
                speaker = max(sorted(by_speaker), key=lambda k: by_speaker[k])
                confidence = min(1.0, by_speaker[speaker] / max(e - s, 1e-3))
            else:
                mid = (s + e) / 2
                gap, nearest = min(((max(t.start - mid, mid - t.end, 0.0), t.speaker) for t in turns))
                if gap <= max_gap_s:
                    speaker = nearest
        if speaker is None:
            speaker = previous
        w["speaker_raw"] = speaker
        w["speaker_confidence"] = round(confidence, 3)
        previous = speaker if speaker is not None else previous
        out.append(w)
    return out


def speaker_names(words: list[dict]) -> dict[str, str]:
    """Diarization label -> ``Speaker N`` in order of first appearance in the words."""
    names: dict[str, str] = {}
    for w in words:
        raw = w.get("speaker_raw")
        if raw is not None and raw not in names:
            names[raw] = f"Speaker {len(names) + 1}"
    return names


def build_turns(words: list[dict], max_pause_s: float = 2.0, default_speaker: str = "Speaker 1") -> list[dict]:
    """Speaker-attributed turns from assigned words (in time order).

    Each turn: ``speaker`` (``Speaker N``), ``speaker_raw``, ``start_s``, ``end_s``, ``text``
    and ``words`` (each with ``char_start``/``char_end`` inside the turn text, so entity
    spans can be mapped back to word times and speakers).
    """
    names = speaker_names(words)
    turns: list[dict] = []
    current: dict | None = None
    last_end = None
    for w in words:
        token = (w.get("word") or "").strip()
        if not token:
            continue
        raw = w.get("speaker_raw")
        name = names.get(raw, default_speaker) if raw is not None else (
            current["speaker"] if current else default_speaker)
        start = w.get("session_start")
        pause = (start - last_end) if (start is not None and last_end is not None) else 0.0
        if current is None or name != current["speaker"] or pause > max_pause_s:
            current = {"speaker": name, "speaker_raw": raw, "start_s": start, "end_s": w.get("session_end"),
                       "text": "", "words": []}
            turns.append(current)
        sep = " " if current["text"] else ""
        char_start = len(current["text"]) + len(sep)
        current["text"] += sep + token
        current["words"].append(w | {"word": token, "char_start": char_start, "char_end": char_start + len(token)})
        if current["start_s"] is None:
            current["start_s"] = start
        if w.get("session_end") is not None:
            current["end_s"] = w["session_end"]
            last_end = w["session_end"]
    return [t for t in turns if t["text"]]
