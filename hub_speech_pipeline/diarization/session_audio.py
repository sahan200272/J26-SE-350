"""Whole-session audio for diarization, built from the session's speech chunks.

The phone sends only speech chunks, each placed on the session timeline by its sidecar's
``start_ms``. Diarizing each chunk on its own gives labels that are not consistent across
chunks (SPEAKER_00 in chunk 3 need not be SPEAKER_00 in chunk 7). The hub therefore diarizes
the **whole session once**: the chunks are concatenated back to back (the silent gaps between
them carry no speaker information and would only cost time), diarized as one recording, and
the turns are mapped back to session time.

Pure numpy, no model imports.
"""

from __future__ import annotations

import bisect
import dataclasses

from .assign import SpeakerTurn


@dataclasses.dataclass(frozen=True)
class Piece:
    concat_start: float  # seconds in the concatenated audio
    concat_end: float
    session_start: float  # seconds on the session timeline


class SessionAudio:
    """Concatenated chunk audio plus the mapping back to the session timeline."""

    def __init__(self, chunks: list[tuple[float, "object"]], sample_rate: int = 16000):
        """``chunks``: (chunk start on the session timeline in ms, 1-D float32 array)."""
        import numpy as np

        self.sample_rate = sample_rate
        pieces, arrays, pos = [], [], 0
        for start_ms, audio in sorted(chunks, key=lambda c: c[0]):
            n = len(audio)
            if n == 0:
                continue
            pieces.append(Piece(pos / sample_rate, (pos + n) / sample_rate, start_ms / 1000.0))
            arrays.append(np.asarray(audio, dtype=np.float32))
            pos += n
        self.pieces = pieces
        self.audio = np.concatenate(arrays) if arrays else np.zeros(0, dtype=np.float32)
        self._starts = [p.concat_start for p in pieces]

    @property
    def duration_s(self) -> float:
        return len(self.audio) / self.sample_rate

    def to_session(self, t: float) -> float:
        """Concatenated time -> session time."""
        if not self.pieces:
            return t
        i = max(0, bisect.bisect_right(self._starts, t) - 1)
        p = self.pieces[i]
        return p.session_start + (t - p.concat_start)

    def map_turns(self, turns: list[SpeakerTurn]) -> list[SpeakerTurn]:
        """Turns in concatenated time -> session time, split at chunk boundaries (a turn
        never bridges the silent gap between two chunks)."""
        out = []
        for turn in turns:
            for p in self.pieces:
                s, e = max(turn.start, p.concat_start), min(turn.end, p.concat_end)
                if e > s:
                    out.append(SpeakerTurn(round(p.session_start + s - p.concat_start, 3),
                                           round(p.session_start + e - p.concat_start, 3), turn.speaker))
        return sorted(out, key=lambda t: (t.start, t.end))
