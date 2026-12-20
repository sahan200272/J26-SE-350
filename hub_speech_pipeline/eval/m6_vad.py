"""M6: Silero VAD (neural) vs the app's EnergyVad (baseline), frame level, on AMI.

    python -m hub_speech_pipeline.eval.m6_vad run   --meeting ES2004a [--meeting ...]
    python -m hub_speech_pipeline.eval.m6_vad segment --meeting ES2004a [--meeting ...]
    python -m hub_speech_pipeline.eval.m6_vad score --meeting ES2004a [--meeting ...]
    python -m hub_speech_pipeline.eval.m6_vad asr   --meeting ES2004a [--meeting ...] [--model small]

``run`` produces, per meeting, the frame decisions of both VADs over the same 32 ms frames:

* EnergyVad: the app's own Dart code via ``mobile_client/tool/vad_offline.dart --frames true``
  (default config, also gives the app's VadSegmenter segments);
* Silero VAD v6: ``hub_speech_pipeline.vad.silero.SileroVad`` streaming, frame by frame, with
  the time each frame took on this CPU.

``score`` compares each against AMI's word-level speech regions (merged across gaps < 0.3 s, as
in E0) on 10 ms frames, with no collar and with a 0.25 s collar, per meeting and pooled, and
sweeps the Silero threshold.

``segment`` runs Silero's decisions through **the app's own segmenter** (onset, hangover,
pre-/post-roll, minimum length, forced split), by replaying them with
``vad_offline.dart --decisions``, so both VADs are compared as complete segmentation stages. As
a check of the replay path, EnergyVad's own saved decisions are replayed too and must give
exactly the segments of the direct EnergyVad run.

``asr`` carries both segmentations (EnergyVad + segmenter, Silero @0.5 + segmenter) through the
next pipeline stage: WhisperX transcribes each segment on its own, as the hub does with each
phone chunk, and the meeting's WER and ASR time are compared. This is the downstream effect of
the VAD choice: missed speech shows as deletions, and kept non-speech costs ASR time (and can
produce hallucinated insertions).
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


def _dart(meeting: str, out: Path, *extra: str) -> dict:
    cmd = ["dart", "run", "tool/vad_offline.dart", str(wav_path(meeting)), "--segmenter", "vad",
           "--out", str(out), *extra]
    subprocess.run(cmd, cwd=MOBILE, check=True, capture_output=True, text=True, shell=True)
    return json.loads(out.read_text(encoding="utf-8"))


def energy_frames(meeting: str, out: Path) -> dict:
    return _dart(meeting, out, "--frames", "true")


def write_decisions(path: Path, vad_type: str, config: dict, speech: list[bool], scores: list[float]) -> Path:
    path.write_text(json.dumps({"type": vad_type, "config": config, "frame_samples": silero.FRAME_SAMPLES,
                                "speech": speech, "scores": scores}) + "\n", encoding="utf-8")
    return path


def segment(meeting: str, outputs: Path = OUTPUTS, thresholds=THRESHOLDS) -> dict:
    """Silero (each threshold) and replayed EnergyVad through the app's segmenter."""
    energy = json.loads((outputs / f"{meeting}.energy.json").read_text(encoding="utf-8"))
    sil = json.loads((outputs / f"{meeting}.silero.json").read_text(encoding="utf-8"))
    work = outputs / "segments"
    work.mkdir(parents=True, exist_ok=True)
    frames = energy["frames"]
    dec = write_decisions(work / f"{meeting}.energy.decisions.json", energy["vad"]["type"], energy["vad"]["config"],
                          [f["speech"] for f in frames], [f["score"] for f in frames])
    replay = _dart(meeting, work / f"{meeting}.energy_replay.json", "--decisions", str(dec))
    same = [(s["start_s"], s["end_s"]) for s in replay["segments"]] == \
           [(s["start_s"], s["end_s"]) for s in energy["segments"]]
    if not same:
        raise RuntimeError(f"{meeting}: replayed EnergyVad decisions did not reproduce its segments")
    if len(sil["probabilities"]) != len(frames):
        raise RuntimeError(f"{meeting}: {len(sil['probabilities'])} Silero frames vs {len(frames)} app frames")
    for th in thresholds:
        dec = write_decisions(work / f"{meeting}.silero{th}.decisions.json", "silero",
                              {"threshold": th, "model": silero.MODEL_FILE, "model_sha256": silero.MODEL_SHA256},
                              [p >= th for p in sil["probabilities"]], sil["probabilities"])
        _dart(meeting, work / f"{meeting}.silero{th}+segmenter.json", "--decisions", str(dec))
        dec.unlink()
    return {"meeting": meeting, "energy_replay_identical": same, "segments_energy": len(energy["segments"])}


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
        seg_counts = {"energy+segmenter": len(energy["segments"])}
        for th in THRESHOLDS:
            systems[f"silero@{th}"] = vad_score.frames_from_decisions(
                [p >= th for p in sil["probabilities"]], FRAME_S, count)
            seg_file = outputs / "segments" / f"{m}.silero{th}+segmenter.json"
            if seg_file.exists():
                segs = json.loads(seg_file.read_text(encoding="utf-8"))["segments"]
                systems[f"silero@{th}+segmenter"] = vad_score.frames_from_regions(
                    [(s["start_s"], s["end_s"]) for s in segs], count)
                seg_counts[f"silero@{th}+segmenter"] = len(segs)
        rm = report["meetings"][m] = {"duration_s": energy["duration_s"],
                                      "reference_speech_fraction": round(sum(ref) / count, 4),
                                      "silero_cpu": {"frame_ms": sil["frame_ms"], "rtf": sil["rtf"]},
                                      "energy_config": energy["vad"], "segmenter_config": energy["segmenter"],
                                      "segments": seg_counts, "scores": {}}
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


ASR_SYSTEMS = {"energy+segmenter": "{m}.energy.json", "silero@0.5+segmenter": "segments/{m}.silero0.5+segmenter.json"}


def run_asr(meetings: list[str], model: str = "small", outputs: Path = OUTPUTS, threads: int = 4) -> dict:
    from hub_speech_pipeline.asr.engine import WhisperXEngine
    from hub_speech_pipeline.asr.wer import align_words, tokens
    from hub_speech_pipeline.common.offline import blocked_attempts

    enforce_offline()
    engine = WhisperXEngine(model, "int8", "en", threads=threads)
    report: dict = {"model": engine.info, "meetings": {}, "pooled": {}}
    pooled: dict[str, dict] = {}
    for m in meetings:
        audio = engine.load_audio(wav_path(m))
        ref = tokens(ami.reference_text(ami.load_words(AMI_ROOT / "annotations", m)), "whisper")
        rm = report["meetings"][m] = {}
        for system, pattern in ASR_SYSTEMS.items():
            segs = json.loads((outputs / pattern.format(m=m)).read_text(encoding="utf-8"))["segments"]
            rows, total_ms = [], 0.0
            for seg in segs:
                a, b = seg["start_s"], seg["end_s"]
                out, ms = engine.transcribe_array(audio[int(round(a * 16000)):int(round(b * 16000))])
                total_ms += ms
                rows.append({"start": a, "end": b, "ms": round(ms, 1),
                             "text": " ".join(x["text"].strip() for x in out).strip()})
            hyp = tokens(" ".join(r["text"] for r in rows), "whisper")
            w = align_words(ref, hyp)
            audio_s = sum(r["end"] - r["start"] for r in rows)
            rm[system] = {"segments": len(rows), "audio_s": round(audio_s, 2), "transcribe_ms": round(total_ms),
                          "rtf_of_kept_audio": round(total_ms / 1000 / audio_s, 4) if audio_s else None,
                          "wer": round(w.wer, 4), "substitutions": w.substitutions, "deletions": w.deletions,
                          "insertions": w.insertions, "reference_words": w.reference_words}
            (outputs / "asr").mkdir(parents=True, exist_ok=True)
            (outputs / "asr" / f"{m}.{model}.{system.replace('@', '').replace('+', '_')}.json").write_text(
                json.dumps({"meeting": m, "system": system, "segments": rows}, indent=1, ensure_ascii=False) + "\n",
                encoding="utf-8")
            t = pooled.setdefault(system, {"errors": 0, "ref": 0, "s": 0, "d": 0, "i": 0, "ms": 0.0, "audio_s": 0.0,
                                           "segments": 0})
            t["errors"] += w.substitutions + w.deletions + w.insertions
            t["ref"] += w.reference_words
            t["s"] += w.substitutions; t["d"] += w.deletions; t["i"] += w.insertions
            t["ms"] += total_ms; t["audio_s"] += audio_s; t["segments"] += len(rows)
            print(f"{m} {system}: WER {w.wer:.4f}, {len(rows)} segments, {audio_s / 60:.1f} min kept, "
                  f"ASR {total_ms / 1000:.0f} s", flush=True)
    report["pooled"] = {k: {"wer": round(v["errors"] / v["ref"], 4), "substitutions": v["s"], "deletions": v["d"],
                            "insertions": v["i"], "reference_words": v["ref"], "segments": v["segments"],
                            "audio_kept_min": round(v["audio_s"] / 60, 2), "asr_s": round(v["ms"] / 1000, 1),
                            "rtf_of_kept_audio": round(v["ms"] / 1000 / v["audio_s"], 4)}
                        for k, v in pooled.items()}
    report["network_attempts_blocked"] = blocked_attempts()
    (outputs / f"asr_{model}_{'_'.join(meetings)}.json").write_text(json.dumps(report, indent=1) + "\n",
                                                                    encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["run", "segment", "score", "asr"])
    ap.add_argument("--meeting", action="append", required=True)
    ap.add_argument("--model", default="small")
    args = ap.parse_args()
    if args.command == "run":
        for m in args.meeting:
            t = time.perf_counter()
            run(m)
            print(f"{m}: done in {time.perf_counter() - t:.0f} s", flush=True)
    elif args.command == "asr":
        print(json.dumps(run_asr(args.meeting, args.model)["pooled"], indent=1))
    elif args.command == "segment":
        for m in args.meeting:
            print(segment(m), flush=True)
    else:
        r = score(args.meeting)
        for k, v in r["pooled"].items():
            if "silero@" not in k or "@0.5" in k or "@0.2" in k:
                print(f"{k:38s} P {v['precision']:.3f} R {v['recall']:.3f} F1 {v['f1']:.3f} speech {v['system_speech_fraction']:.3f}")


if __name__ == "__main__":
    main()
