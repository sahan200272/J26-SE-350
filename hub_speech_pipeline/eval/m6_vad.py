"""M6: Silero VAD (neural) vs the app's EnergyVad (baseline), frame level, on AMI.

    python -m hub_speech_pipeline.eval.m6_vad run   --meeting ES2004a [--meeting ...]
    python -m hub_speech_pipeline.eval.m6_vad score --meeting ES2004a [--meeting ...]

``run`` produces, per meeting, the frame decisions of both VADs over the same 32 ms frames:

* EnergyVad: the app's own Dart code via ``mobile_client/tool/vad_offline.dart --frames true``
  (default config, also gives the app's VadSegmenter segments);
* Silero VAD v6: ``hub_speech_pipeline.vad.silero.SileroVad`` streaming, frame by frame, with
  the time each frame took on this CPU.

``score`` compares each against AMI's word-level speech regions (merged across gaps < 0.3 s, as
in E0) on 10 ms frames, with no collar and with a 0.25 s collar, per meeting and pooled, and
sweeps the Silero threshold. Frame-level only: the segmenter (onset, hangover, pre-/post-roll)
runs on top of either VAD in the app and is compared once Silero runs there.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

from hub_speech_pipeline.common.offline import enforce_offline
from hub_speech_pipeline.eval import ami, vad_score
from hub_speech_pipeline.eval.m5_speakers import AMI_ROOT
from hub_speech_pipeline.vad import silero

OUTPUTS = Path(__file__).resolve().parents[1] / "test_output" / "M6"
MOBILE = Path(__file__).resolve().parents[2] / "mobile_client"
FRAME_S = silero.FRAME_SAMPLES / silero.SAMPLE_RATE
THRESHOLDS = (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
COLLARS = {"no_collar": 0.0, "collar_0.25s": 0.25}


def wav_path(meeting: str) -> Path:
    return AMI_ROOT / "amicorpus" / meeting / "audio" / f"{meeting}.Mix-Headset.wav"


def read_pcm16(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit")
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")


def silero_frames(samples: np.ndarray, vad: silero.SileroVad | None = None) -> dict:
    vad = vad or silero.SileroVad()
    vad.reset()
    audio = silero.pcm16_to_float(samples)
    probs, times = [], []
    for i in range(0, len(audio), silero.FRAME_SAMPLES):
        t = time.perf_counter()
        probs.append(round(vad.probability(audio[i:i + silero.FRAME_SAMPLES]), 4))
        times.append(time.perf_counter() - t)
    ms = sorted(1000 * x for x in times)
    return {"probabilities": probs, "frames": len(probs),
            "frame_ms": {"mean": round(statistics.fmean(ms), 3), "p50": round(ms[len(ms) // 2], 3),
                         "p95": round(ms[int(0.95 * (len(ms) - 1))], 3), "max": round(ms[-1], 3)},
            "rtf": round(sum(times) / (len(audio) / silero.SAMPLE_RATE), 5)}


def energy_frames(meeting: str, out: Path) -> dict:
    cmd = ["dart", "run", "tool/vad_offline.dart", str(wav_path(meeting)), "--segmenter", "vad",
           "--frames", "true", "--out", str(out)]
    subprocess.run(cmd, cwd=MOBILE, check=True, capture_output=True, text=True, shell=True)
    return json.loads(out.read_text(encoding="utf-8"))


def run(meeting: str, outputs: Path = OUTPUTS) -> None:
    enforce_offline()
    outputs.mkdir(parents=True, exist_ok=True)
    energy_frames(meeting, outputs / f"{meeting}.energy.json")
    result = silero_frames(read_pcm16(wav_path(meeting)))
    result |= {"meeting": meeting, "vad": {"type": "silero", "model": silero.MODEL_FILE,
                                           "model_sha256": silero.MODEL_SHA256, "license": silero.MODEL_LICENSE}}
    (outputs / f"{meeting}.silero.json").write_text(json.dumps(result) + "\n", encoding="utf-8")


def _add(total: dict, s: dict) -> None:
    for k in ("tp", "fp", "fn", "tn"):
        total[k] = total.get(k, 0) + s[k]


def _prf(t: dict) -> dict:
    p = t["tp"] / (t["tp"] + t["fp"]) if t["tp"] + t["fp"] else 0.0
    r = t["tp"] / (t["tp"] + t["fn"]) if t["tp"] + t["fn"] else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    n = sum(t.values())
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4),
            "accuracy": round((t["tp"] + t["tn"]) / n, 4) if n else 0.0,
            "system_speech_fraction": round((t["tp"] + t["fp"]) / n, 4) if n else 0.0} | t


def score(meetings: list[str], outputs: Path = OUTPUTS) -> dict:
    report = {"meetings": {}, "pooled": {}}
    pooled: dict[str, dict] = {}
    for m in meetings:
        regions = ami.speech_regions(ami.load_words(AMI_ROOT / "annotations", m))
        energy = json.loads((outputs / f"{m}.energy.json").read_text(encoding="utf-8"))
        sil = json.loads((outputs / f"{m}.silero.json").read_text(encoding="utf-8"))
        count = vad_score.n_frames(energy["duration_s"])
        ref = vad_score.frames_from_regions(regions, count)
        systems = {"energy": vad_score.frames_from_decisions([f["speech"] for f in energy["frames"]], FRAME_S, count),
                   "energy+segmenter": vad_score.frames_from_regions(
                       [(s["start_s"], s["end_s"]) for s in energy["segments"]], count)}
        for th in THRESHOLDS:
            systems[f"silero@{th}"] = vad_score.frames_from_decisions(
                [p >= th for p in sil["probabilities"]], FRAME_S, count)
        rm = report["meetings"][m] = {"duration_s": energy["duration_s"],
                                      "reference_speech_fraction": round(sum(ref) / count, 4),
                                      "silero_cpu": {"frame_ms": sil["frame_ms"], "rtf": sil["rtf"]},
                                      "energy_config": energy["vad"], "segmenter_config": energy["segmenter"],
                                      "scores": {}}
        for cname, collar in COLLARS.items():
            mask = vad_score.collar_mask(regions, count, collar)
            for sname, hyp in systems.items():
                s = vad_score.score(ref, hyp, mask)
                rm["scores"][f"{sname} | {cname}"] = {k: s[k] for k in ("precision", "recall", "f1", "accuracy")}
                _add(pooled.setdefault(f"{sname} | {cname}", {}), s)
    report["pooled"] = {k: _prf(v) for k, v in pooled.items()}
    name = "pooled_" + "_".join(meetings) if len(meetings) > 1 else meetings[0]
    (outputs / f"{name}.scores.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["run", "score"])
    ap.add_argument("--meeting", action="append", required=True)
    args = ap.parse_args()
    if args.command == "run":
        for m in args.meeting:
            t = time.perf_counter()
            run(m)
            print(f"{m}: done in {time.perf_counter() - t:.0f} s", flush=True)
    else:
        r = score(args.meeting)
        for k, v in r["pooled"].items():
            if "silero@" not in k or "@0.5" in k:
                print(f"{k:38s} P {v['precision']:.3f} R {v['recall']:.3f} F1 {v['f1']:.3f} speech {v['system_speech_fraction']:.3f}")


if __name__ == "__main__":
    main()
