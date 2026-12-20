"""Silero VAD v6 (neural baseline), streaming, one 32 ms frame at a time.

Same frame and interface as the app's ``Vad`` (``mobile_client/lib/vad/vad.dart``): 512 samples
at 16 kHz in, a speech decision and a score out, frames in order, ``reset()`` for a new session.
This Python version is the reference for the comparison against ``EnergyVad`` and for checking
a later on-device port frame by frame.

Model: ``silero_vad_v6.onnx`` as shipped inside faster-whisper (MIT, already installed with
WhisperX), Silero VAD by Silero Team (MIT). It is loaded only from that local file and pinned by
SHA-256, so a different or missing file is an error and nothing is ever downloaded.

Streaming: each call feeds the frame with the last 64 samples of the previous frame in front
(576 samples) and carries the LSTM state ``h``/``c``, which is exactly what faster-whisper's
batched call computes (checked in the tests).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from hub_speech_pipeline.asr.models import ModelMissingError

FRAME_SAMPLES = 512
CONTEXT_SAMPLES = 64
SAMPLE_RATE = 16000
MODEL_FILE = "silero_vad_v6.onnx"
MODEL_SHA256 = "4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2"
MODEL_BYTES = 1_245_151
MODEL_LICENSE = "MIT (Silero VAD; shipped in faster-whisper 1.2.1, MIT)"


def model_path() -> Path:
    import faster_whisper  # local package, no network

    return Path(os.path.dirname(faster_whisper.__file__)) / "assets" / MODEL_FILE


def check_model(path: Path | None = None) -> Path:
    path = path or model_path()
    if not path.is_file():
        raise ModelMissingError(f"Silero VAD model not found: {path}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != MODEL_SHA256:
        raise ModelMissingError(f"Silero VAD model {path} has SHA-256 {digest}, expected {MODEL_SHA256}")
    return path


@dataclass(frozen=True)
class VadDecision:
    is_speech: bool
    score: float  # speech probability, 0..1


class SileroVad:
    """``threshold``: a frame is speech when its probability is at least this (Silero default 0.5)."""

    type = "silero"

    def __init__(self, threshold: float = 0.5, model: Path | None = None):
        import onnxruntime

        if not 0.0 < threshold < 1.0:
            raise ValueError("threshold must be between 0 and 1")
        self.threshold = threshold
        self.model = check_model(model)
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self._session = onnxruntime.InferenceSession(str(self.model), providers=["CPUExecutionProvider"],
                                                     sess_options=opts)
        self.reset()

    @property
    def config(self) -> dict:
        return {"threshold": self.threshold, "model": MODEL_FILE, "model_sha256": MODEL_SHA256}

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)

    def probability(self, frame: np.ndarray) -> float:
        """``frame``: 512 float samples in [-1, 1] (a shorter last frame is zero-padded)."""
        frame = np.asarray(frame, dtype=np.float32)
        if frame.ndim != 1 or len(frame) > FRAME_SAMPLES:
            raise ValueError(f"expected at most {FRAME_SAMPLES} mono samples")
        if len(frame) < FRAME_SAMPLES:
            frame = np.pad(frame, (0, FRAME_SAMPLES - len(frame)))
        x = np.concatenate([self._context, frame])[None, :]
        prob, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._context = frame[-CONTEXT_SAMPLES:].copy()
        return float(np.asarray(prob).reshape(-1)[0])

    def classify(self, frame: np.ndarray) -> VadDecision:
        p = self.probability(frame)
        return VadDecision(p >= self.threshold, p)


def pcm16_to_float(samples: np.ndarray) -> np.ndarray:
    return np.asarray(samples, dtype=np.float32) / 32768.0
