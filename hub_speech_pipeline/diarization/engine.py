"""Speaker diarization with pyannote ``speaker-diarization-community-1`` on CPU or GPU, offline.

The pipeline (pyannote.audio 4.x; segmentation + WeSpeaker embedding + PLDA/VBx clustering)
is read from the local Hugging Face cache only. :func:`enforce_offline` runs before pyannote
is imported (it would otherwise send telemetry to otel.pyannote.ai) and a missing model is a
:class:`DiarizationModelMissing` error, never a download.

Model: https://huggingface.co/pyannote/speaker-diarization-community-1 (CC-BY-4.0), cached
on this machine on 2026-10-14 at the revision pinned below.
"""

from __future__ import annotations

import dataclasses
import importlib.metadata
import time
from pathlib import Path

from hub_speech_pipeline.asr.models import ModelMissingError, hf_hub_cache
from hub_speech_pipeline.common.offline import enforce_offline

from .assign import SpeakerTurn

REPO_ID = "pyannote/speaker-diarization-community-1"
REVISION = "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee"
FILES = {  # path in the snapshot -> size in bytes (measured 2026-12-19)
    "config.yaml": None,
    "segmentation/pytorch_model.bin": 5906507,
    "embedding/pytorch_model.bin": 26646242,
    "plda/plda.npz": 133852,
    "plda/xvec_transform.npz": 134376,
}
LICENSE = "CC-BY-4.0"


class DiarizationModelMissing(ModelMissingError):
    pass


def snapshot_dir(cache: Path | None = None) -> Path:
    cache = cache or hf_hub_cache()
    return cache / f"models--{REPO_ID.replace('/', '--')}" / "snapshots" / REVISION


def missing_files(cache: Path | None = None) -> list[str]:
    snap = snapshot_dir(cache)
    missing = []
    for name, size in FILES.items():
        p = snap / name
        if not p.is_file():
            missing.append(f"{REPO_ID}@{REVISION[:8]}: {name} (expected at {p})")
        elif size is not None and p.stat().st_size != size:
            missing.append(f"{REPO_ID}@{REVISION[:8]}: {name} has {p.stat().st_size} B, expected {size} B")
    return missing


@dataclasses.dataclass
class DiarizationResult:
    turns: list[SpeakerTurn]  # may overlap (several speakers at once)
    exclusive_turns: list[SpeakerTurn]  # one speaker at a time: used for word assignment
    elapsed_ms: float
    audio_s: float

    @property
    def speakers(self) -> list[str]:
        return sorted({t.speaker for t in self.turns})


def _turns(annotation) -> list[SpeakerTurn]:
    return [SpeakerTurn(round(seg.start, 3), round(seg.end, 3), str(label))
            for seg, _, label in annotation.itertracks(yield_label=True)]


class PyannoteDiarizer:
    def __init__(self, threads: int | None = None, device: str = "cpu"):
        self.offline_env = enforce_offline()
        missing = missing_files()
        if missing:
            raise DiarizationModelMissing(
                "diarization model cannot run offline; missing from the local cache:\n  - "
                + "\n  - ".join(missing))
        import torch
        from pyannote.audio import Pipeline  # after enforce_offline()

        if threads:
            torch.set_num_threads(threads)
        self._torch = torch
        start = time.perf_counter()
        self.pipeline = Pipeline.from_pretrained(str(snapshot_dir()))
        self.pipeline.to(torch.device(device))
        self.load_s = time.perf_counter() - start
        self.info = {
            "diarization_model": REPO_ID,
            "revision": REVISION,
            "license": LICENSE,
            "device": device,
            "threads": torch.get_num_threads(),
            "pyannote_audio": importlib.metadata.version("pyannote.audio"),
            "strategy": "whole-session (chunks concatenated, one pass)",
        }

    def diarize(self, audio, sample_rate: int = 16000, num_speakers: int | None = None,
                min_speakers: int | None = None, max_speakers: int | None = None) -> DiarizationResult:
        """Diarize a 1-D float32 array (times in seconds from its start)."""
        torch = self._torch
        kwargs = {k: v for k, v in (("num_speakers", num_speakers), ("min_speakers", min_speakers),
                                    ("max_speakers", max_speakers)) if v is not None}
        start = time.perf_counter()
        waveform = torch.from_numpy(audio).float()[None]
        output = self.pipeline({"waveform": waveform, "sample_rate": sample_rate}, **kwargs)
        elapsed = (time.perf_counter() - start) * 1000
        regular = getattr(output, "speaker_diarization", output)
        exclusive = getattr(output, "exclusive_speaker_diarization", regular)
        return DiarizationResult(_turns(regular), _turns(exclusive), round(elapsed, 1),
                                 round(len(audio) / sample_rate, 3))
