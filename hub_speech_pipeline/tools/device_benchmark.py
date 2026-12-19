"""Setup check and CPU/GPU benchmark of the speech pipeline's model stages.

Setup check (run this first on any new machine, e.g. the GPU laptop):

    python -m hub_speech_pipeline.tools.device_benchmark --check

prints the hardware, whether torch and ctranslate2 can use CUDA, and whether every model is in
the local cache (nothing is downloaded). Benchmark:

    python -m hub_speech_pipeline.tools.device_benchmark --audio <file> --device cuda \
        --model small --seconds 120 --repeats 3 --out <report.json>

runs WhisperX (transcribe + align), pyannote diarization and GLiNER on the same audio on one
device and records, per stage: model load time, wall time of every repeat, real-time factor,
and CPU / RAM / GPU utilisation / VRAM from :class:`ResourceMonitor`. The first repeat is
reported separately (warm-up: CUDA kernels, caches); summaries use the later repeats.
Everything runs offline; a missing model is an error.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
import time
from pathlib import Path


def check(args) -> dict:
    from hub_speech_pipeline.asr import models as asr_models
    from hub_speech_pipeline.common.device import ctranslate2_cuda_available, torch_cuda_available
    from hub_speech_pipeline.common.resources import hardware_info
    from hub_speech_pipeline.diarization import engine as diar
    from hub_speech_pipeline.ner.statistical import GLINER_MODEL, GLINER_TOKENIZER

    report = {
        "hardware": hardware_info(),
        "cuda": {"torch": torch_cuda_available(), "ctranslate2": ctranslate2_cuda_available()},
        "models_missing": {
            f"whisper-{args.model}+align-en": asr_models.missing_files(args.model, "en"),
            "pyannote-community-1": diar.missing_files(),
            "gliner_medium-v2.1": GLINER_MODEL.missing() + GLINER_TOKENIZER.missing(),
        },
    }
    report["ready"] = {"cpu": not any(report["models_missing"].values()),
                       "gpu": not any(report["models_missing"].values()) and all(report["cuda"].values())}
    return report


def _stats(values: list[float]) -> dict | None:
    if not values:
        return None
    return {"n": len(values), "mean": round(statistics.fmean(values), 1), "min": round(min(values), 1),
            "max": round(max(values), 1)}


def benchmark(args) -> dict:
    from hub_speech_pipeline.common.device import default_compute_type, resolve_device
    from hub_speech_pipeline.common.offline import blocked_attempts, enforce_offline
    from hub_speech_pipeline.common.resources import ResourceMonitor, hardware_info

    enforce_offline()
    from hub_speech_pipeline.asr.engine import WhisperXEngine
    from hub_speech_pipeline.diarization.engine import PyannoteDiarizer
    from hub_speech_pipeline.ner.statistical import GlinerTagger

    asr_device = resolve_device(args.device, "ctranslate2")
    torch_device = resolve_device(args.device, "torch")
    compute_type = args.compute_type or default_compute_type(asr_device)
    report = {"created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
              "hardware": hardware_info(), "audio_file": str(args.audio),
              "settings": {"device_requested": args.device, "asr_device": asr_device, "torch_device": torch_device,
                           "whisper_model": args.model, "compute_type": compute_type, "threads": args.threads,
                           "batch_size": args.batch_size, "repeats": args.repeats}}
    monitor = ResourceMonitor().start()
    loads = {}
    t = time.perf_counter()
    with monitor.stage("load_asr"):
        asr = WhisperXEngine(args.model, compute_type, "en", args.threads, args.batch_size, asr_device)
    loads["asr_s"] = round(time.perf_counter() - t, 2)
    audio = asr.load_audio(args.audio)
    if args.seconds:
        audio = audio[: int(args.seconds * 16000)]
    audio_s = len(audio) / 16000
    report["audio_s"] = round(audio_s, 2)
    stages = {"asr": [], "diarization": [], "ner": []}
    t = time.perf_counter()
    with monitor.stage("load_diarization"):
        diarizer = PyannoteDiarizer(threads=args.threads, device=torch_device)
    loads["diarization_s"] = round(time.perf_counter() - t, 2)
    t = time.perf_counter()
    with monitor.stage("load_ner"):
        tagger = GlinerTagger(device=torch_device)
    loads["ner_s"] = round(time.perf_counter() - t, 2)
    report["model_load"] = loads

    text, speakers, entities = "", 0, 0
    for i in range(args.repeats):
        label = "warmup" if i == 0 and args.repeats > 1 else "run"
        with monitor.stage(f"asr_{label}"):
            t = time.perf_counter()
            segments, _ = asr.transcribe_array(audio)
            if segments:
                asr._whisperx.align(segments, asr.align_model, asr.align_metadata, audio, asr_device,
                                    return_char_alignments=False)
            stages["asr"].append((time.perf_counter() - t) * 1000)
        text = " ".join(s["text"].strip() for s in segments)
        with monitor.stage(f"diarization_{label}"):
            t = time.perf_counter()
            result = diarizer.diarize(audio, 16000)
            stages["diarization"].append((time.perf_counter() - t) * 1000)
        speakers = len(result.speakers)
        with monitor.stage(f"ner_{label}"):
            t = time.perf_counter()
            entities = len(tagger.tag(text))
            stages["ner"].append((time.perf_counter() - t) * 1000)
        print(f"repeat {i + 1}/{args.repeats}: " + ", ".join(f"{k} {v[-1] / 1000:.1f} s" for k, v in stages.items()),
              flush=True)
    monitor.stop()

    skip = 1 if args.repeats > 1 else 0
    report["stages_ms"] = {k: {"warmup": round(v[0], 1) if skip else None, "runs": _stats(v[skip:]),
                               "rtf_mean": round(statistics.fmean(v[skip:]) / (audio_s * 1000), 4)}
                           for k, v in stages.items()}
    total = [sum(v[i] for v in stages.values()) for i in range(skip, args.repeats)]
    report["pipeline_ms"] = {"runs": _stats(total), "rtf_mean": round(statistics.fmean(total) / (audio_s * 1000), 4)}
    report["outputs"] = {"words": len(text.split()), "speakers": speakers, "entities": entities}
    report["resources"] = monitor.stage_summaries()
    report["network_attempts_blocked"] = blocked_attempts()
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="only check hardware, CUDA and the model cache")
    p.add_argument("--audio", type=Path, help="audio file to benchmark on (any format ffmpeg reads)")
    p.add_argument("--seconds", type=float, help="use only the first N seconds")
    p.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p.add_argument("--model", default="small", choices=["base", "small"])
    p.add_argument("--compute-type", help="default: int8 on CPU, float16 on GPU")
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--batch-size", type=int, default=8)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--out", type=Path, help="write the JSON report here")
    args = p.parse_args(argv)
    if not args.check and args.audio is None:
        p.error("give --check or --audio")

    from hub_speech_pipeline.common.device import DeviceUnavailable
    from hub_speech_pipeline.common.offline import enforce_offline

    enforce_offline()
    try:
        report = check(args) if args.check else benchmark(args)
    except DeviceUnavailable as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 4
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.check:
        return 0 if report["ready"]["cpu"] else 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
