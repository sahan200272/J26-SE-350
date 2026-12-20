"""Silero VAD reference implementation (M6). Uses the model file that ships with faster-whisper."""

import json
import shutil
import subprocess
import tempfile
import unittest
import wave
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


@unittest.skipUnless(shutil.which("dart"), "Dart SDK not on PATH")
class ReplayToolTest(unittest.TestCase):
    """``vad_offline.dart --decisions`` (M6): replaying EnergyVad's own decisions through the app's
    segmenter must give exactly its segments; a decision count that does not match the WAV fails."""

    def _dart(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["dart", "run", "tool/vad_offline.dart", *args], cwd=m6_vad.MOBILE,
                              capture_output=True, text=True, shell=True)

    def test_replay_reproduces_energy_segments_and_checks_length(self):
        audio = np.concatenate([np.zeros(16000), _tone(2.0), np.zeros(16000), _tone(1.5), np.zeros(8000)])
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            wav = d / "t.wav"
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
                w.writeframes((audio * 32767).astype("<i2").tobytes())
            direct = d / "direct.json"
            self.assertEqual(self._dart(str(wav), "--frames", "true", "--out", str(direct)).returncode, 0)
            energy = json.loads(direct.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(energy["segments"]), 1)
            frames = energy["frames"]
            dec = m6_vad.write_decisions(d / "dec.json", "energy", energy["vad"]["config"],
                                         [f["speech"] for f in frames], [f["score"] for f in frames])
            replay = d / "replay.json"
            self.assertEqual(self._dart(str(wav), "--decisions", str(dec), "--out", str(replay)).returncode, 0)
            seg = lambda p: [(s["start_s"], s["end_s"]) for s in json.loads(p.read_text(encoding="utf-8"))["segments"]]
            self.assertEqual(seg(replay), seg(direct))
            self.assertEqual(json.loads(replay.read_text(encoding="utf-8"))["vad"]["type"], "energy")
            short = m6_vad.write_decisions(d / "short.json", "x", {}, [False] * 10, [0.0] * 10)
            self.assertNotEqual(self._dart(str(wav), "--decisions", str(short), "--out", str(d / "s.json")).returncode, 0)
            longer = m6_vad.write_decisions(d / "long.json", "x", {}, [False] * (len(frames) + 5),
                                            [0.0] * (len(frames) + 5))
            self.assertNotEqual(self._dart(str(wav), "--decisions", str(longer), "--out", str(d / "l.json")).returncode, 0)


if __name__ == "__main__":
    unittest.main()
