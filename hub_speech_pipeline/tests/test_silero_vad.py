"""Silero VAD reference implementation (M6). Uses the model file that ships with faster-whisper."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from hub_speech_pipeline.asr.models import ModelMissingError
from hub_speech_pipeline.eval import m6_vad
from hub_speech_pipeline.vad import silero


def _tone(seconds: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * 16000)) / 16000
    # voiced-like: harmonics of a gliding 120-220 Hz pitch with amplitude modulation
    f0 = 120 + 100 * (0.5 + 0.5 * np.sin(2 * np.pi * 0.7 * t))
    phase = 2 * np.pi * np.cumsum(f0) / 16000
    x = sum(np.sin(k * phase) / k for k in range(1, 12)) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t))
    return (0.2 * x / np.max(np.abs(x)) + 0.001 * rng.standard_normal(len(t))).astype(np.float32)


class ModelCheckTest(unittest.TestCase):
    def test_pinned_model_present(self):
        path = silero.check_model()
        self.assertEqual(path.stat().st_size, silero.MODEL_BYTES)

    def test_missing_and_wrong_model_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ModelMissingError):
                silero.check_model(Path(d) / "none.onnx")
            bad = Path(d) / "bad.onnx"
            bad.write_bytes(b"not the model")
            with self.assertRaises(ModelMissingError):
                silero.check_model(bad)

    def test_threshold_validated(self):
        with self.assertRaises(ValueError):
            silero.SileroVad(threshold=1.0)


class StreamingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vad = silero.SileroVad()

    def test_frame_by_frame_equals_faster_whisper_batched(self):
        from faster_whisper.vad import SileroVADModel

        audio = np.concatenate([np.zeros(8000, np.float32), _tone(3.0), np.zeros(8192, np.float32)])
        audio = audio[: len(audio) // 512 * 512]
        self.vad.reset()
        stream = np.array([self.vad.probability(audio[i:i + 512]) for i in range(0, len(audio), 512)])
        batched = SileroVADModel(str(silero.model_path()))(audio).reshape(-1)
        # faster-whisper's batched call differs on the final frame only; all others match.
        np.testing.assert_allclose(stream[:-1], batched[:-1], atol=1e-4)

    def test_reset_restores_initial_state(self):
        audio = _tone(1.0)
        self.vad.reset()
        first = [self.vad.probability(audio[i:i + 512]) for i in range(0, 8192, 512)]
        self.vad.reset()
        again = [self.vad.probability(audio[i:i + 512]) for i in range(0, 8192, 512)]
        self.assertEqual(first, again)

    def test_digital_silence_is_not_speech(self):
        self.vad.reset()
        decisions = [self.vad.classify(np.zeros(512, np.float32)) for _ in range(30)]
        self.assertFalse(any(d.is_speech for d in decisions))
        self.assertTrue(all(0.0 <= d.score <= 1.0 for d in decisions))

    def test_short_last_frame_padded_and_long_frame_refused(self):
        self.vad.reset()
        self.assertGreaterEqual(self.vad.probability(np.zeros(100, np.float32)), 0.0)
        with self.assertRaises(ValueError):
            self.vad.probability(np.zeros(513, np.float32))

    def test_silero_frames_reports_timing(self):
        r = m6_vad.silero_frames((np.zeros(16000, np.int16)), self.vad)
        self.assertEqual(r["frames"], 32)  # 16000 / 512, last frame padded
        self.assertGreater(r["rtf"], 0)


if __name__ == "__main__":
    unittest.main()
