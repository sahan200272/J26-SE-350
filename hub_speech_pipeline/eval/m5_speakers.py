"""M5: speaker-attributed transcription on AMI - DER, WER, cpWER and error propagation.

    python -m hub_speech_pipeline.eval.m5_speakers run   --meeting ES2004a [--model small --device auto]
    python -m hub_speech_pipeline.eval.m5_speakers score --meeting ES2004a [--model small]

``run`` produces the system's outputs and caches them (so scoring can be repeated cheaply):

* **ASR words**: WhisperX (transcribe + wav2vec2 alignment) on the whole Mix-Headset file.
  WhisperX cuts the file itself (its bundled VAD, <= 30 s pieces). The live pipeline instead
  transcribes the phone's VAD chunks; the difference is noted in the report.
* **Diarization**: pyannote ``community-1`` on the whole file, exactly as the pipeline runs
  it on a session (``exclusive`` turns used for attribution).

``score`` compares them with the AMI manual annotations:

* **DER** (pyannote.metrics): reference = each speaker's word intervals joined across gaps
  < 0.3 s (NIST convention, see :mod:`eval.ami`). Two settings: the strict one (no collar,
  overlap scored) and the common forgiving one (0.25 s collar, overlap not scored).
* **WER**: speaker-agnostic, all words in time order, Whisper normaliser (as in E0).
* **cpWER** (meeteval): per-speaker word streams, best speaker mapping.
* **Error propagation** - the same ASR words attributed three ways:
  ``single`` (baseline, no diarization: everyone is one speaker), ``system`` (pyannote turns),
  ``reference_timing`` (each ASR word goes to the speaker whose *reference words* overlap it
  most). ``cpWER(system) - WER`` is the error that speaker attribution adds on top of ASR.
  ``reference_timing`` is **not** an upper bound: in overlapped speech, time alone cannot tell
  which of two simultaneous speakers said a recognised word (ties go to the longer overlap),
  while acoustic diarization follows the dominant voice. It is reported for transparency.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from hub_speech_pipeline.diarization.assign import SpeakerTurn, assign_speakers, fill_word_times
from hub_speech_pipeline.eval import ami

AMI_ROOT = Path(r"D:\SLIIT\Research\03 - My Component\05 - Datasets and Audio\AMI")
OUTPUTS = Path(__file__).resolve().parents[1] / "test_output" / "M5"
MERGE_GAP_S = ami.NIST_MERGE_GAP_S


def wav_path(root: Path, meeting: str) -> Path:
    return root / "amicorpus" / meeting / "audio" / f"{meeting}.Mix-Headset.wav"


def cache_path(outputs: Path, meeting: str, model: str) -> Path:
    return outputs / "runs" / f"{meeting}.{model}.json"


# --- run -----------------------------------------------------------------------------------
def run(meeting: str, model: str, device: str, root: Path, outputs: Path, threads: int = 4) -> dict:
    from hub_speech_pipeline.common.device import default_compute_type, resolve_device
    from hub_speech_pipeline.common.offline import blocked_attempts, enforce_offline
    from hub_speech_pipeline.common.resources import ResourceMonitor, hardware_info

    enforce_offline()
    from hub_speech_pipeline.asr.engine import WhisperXEngine
    from hub_speech_pipeline.diarization.engine import PyannoteDiarizer

    asr_device, torch_device = resolve_device(device, "ctranslate2"), resolve_device(device, "torch")
    wav = wav_path(root, meeting)
    monitor = ResourceMonitor().start()
    engine = WhisperXEngine(model, default_compute_type(asr_device), "en", threads, 8, asr_device)
    with monitor.stage("asr"):
        t = time.perf_counter()
        segments, stages = engine.transcribe(wav)
        asr_ms = (time.perf_counter() - t) * 1000
    words = [{"word": w["word"], "session_start": w.get("start"), "session_end": w.get("end"),
              "score": w.get("score")} for s in segments for w in s.get("words", [])]
    diarizer = PyannoteDiarizer(threads=threads, device=torch_device)
    audio = engine.load_audio(wav)
    with monitor.stage("diarization"):
        result = diarizer.diarize(audio, 16000)
    monitor.stop()
    doc = {"meeting": meeting, "audio_s": result.audio_s, "asr": engine.info, "diarization": diarizer.info,
           "hardware": hardware_info(),
           "timing_ms": {"asr": round(asr_ms, 1), "asr_stages": stages, "diarization": result.elapsed_ms},
           "resources": monitor.stage_summaries(), "network_attempts_blocked": blocked_attempts(),
           "words": words,
           "turns": [[t.start, t.end, t.speaker] for t in result.turns],
           "exclusive_turns": [[t.start, t.end, t.speaker] for t in result.exclusive_turns]}
    out = cache_path(outputs, meeting, model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return doc


# --- references ----------------------------------------------------------------------------
def reference_turns(words: dict[str, list[ami.Word]], gap: float = MERGE_GAP_S) -> list[SpeakerTurn]:
    turns = []
    for speaker, ws in words.items():
        for s, e in ami.merge_intervals([(w.start, w.end) for w in ws if not w.punc], gap):
            turns.append(SpeakerTurn(round(s, 3), round(e, 3), speaker))
    return sorted(turns, key=lambda t: (t.start, t.end))


def reference_streams(words: dict[str, list[ami.Word]]) -> dict[str, str]:
    return {spk: " ".join(ami.join_acronym(w.text) for w in sorted(ws, key=lambda w: (w.start, w.end))
                          if not w.punc and not w.trunc)
            for spk, ws in words.items()}


# --- scoring -------------------------------------------------------------------------------
def annotation(turns: list[SpeakerTurn]):
    from pyannote.core import Annotation, Segment

    ann = Annotation()
    for i, t in enumerate(turns):
        if t.end > t.start:
            ann[Segment(t.start, t.end), i] = t.speaker
    return ann


def der(ref: list[SpeakerTurn], hyp: list[SpeakerTurn], duration: float) -> dict:
    from pyannote.core import Segment, Timeline
    from pyannote.metrics.diarization import DiarizationErrorRate

    uem = Timeline([Segment(0, duration)])
    out = {}
    for name, kw in (("strict", {"collar": 0.0, "skip_overlap": False}),
                     ("forgiving", {"collar": 0.25, "skip_overlap": True})):
        metric = DiarizationErrorRate(**kw)
        d = metric(annotation(ref), annotation(hyp), uem=uem, detailed=True)
        total = d["total"]
        out[name] = {"der": round(d["diarization error rate"], 4), "total_s": round(total, 2),
                     "missed_s": round(d["missed detection"], 2), "false_alarm_s": round(d["false alarm"], 2),
                     "confusion_s": round(d["confusion"], 2),
                     "missed": round(d["missed detection"] / total, 4), "false_alarm": round(d["false alarm"] / total, 4),
                     "confusion": round(d["confusion"] / total, 4)}
    return out


def normalised(text: str) -> str:
    from hub_speech_pipeline.asr.wer import tokens

    return " ".join(tokens(text))


def hyp_streams(assigned: list[dict]) -> dict[str, str]:
    streams: dict[str, list[str]] = {}
    for w in assigned:
        streams.setdefault(w["speaker_raw"] or "unassigned", []).append(w["word"])
    return {k: " ".join(v) for k, v in streams.items()}


def cpwer(ref: dict[str, str], hyp: dict[str, str]) -> dict:
    from meeteval.wer import cp_word_error_rate

    r = cp_word_error_rate({k: normalised(v) for k, v in ref.items()},
                           {k: normalised(v) for k, v in hyp.items()})
    return {"cpwer": round(r.error_rate, 4), "errors": r.errors, "ref_words": r.length,
            "substitutions": r.substitutions, "insertions": r.insertions, "deletions": r.deletions,
            "missed_speaker": r.missed_speaker, "falarm_speaker": r.falarm_speaker,
            "assignment": [list(a) for a in r.assignment]}


def score(meeting: str, model: str, root: Path, outputs: Path) -> dict:
    from hub_speech_pipeline.asr.wer import word_error_rate

    doc = json.loads(cache_path(outputs, meeting, model).read_text(encoding="utf-8"))
    ref_words = ami.load_words(root / "annotations", meeting)
    ref_turns = reference_turns(ref_words)
    sys_turns = [SpeakerTurn(*t) for t in doc["turns"]]
    sys_excl = [SpeakerTurn(*t) for t in doc["exclusive_turns"]]
    duration = doc["audio_s"]
    words = fill_word_times(doc["words"])
    refs = reference_streams(ref_words)

    single_turns = [SpeakerTurn(t.start, t.end, "S") for t in sys_turns]
    report = {"meeting": meeting, "model": model, "audio_s": duration,
              "reference": {"speakers": len(ref_words), "turns": len(ref_turns),
                            "words": sum(len(v.split()) for v in refs.values())},
              "system": {"speakers": len({t.speaker for t in sys_turns}), "turns": len(sys_turns),
                         "asr_words": len(words)},
              "der": {"system": der(ref_turns, sys_turns, duration),
                      "single_speaker_baseline": der(ref_turns, single_turns, duration)}}
    hyp_text = " ".join(w["word"] for w in words)
    wer = word_error_rate(ami.reference_text(ref_words), hyp_text)
    report["wer"] = {"wer": round(wer.wer, 4), "ref_words": wer.reference_words, "substitutions": wer.substitutions,
                     "deletions": wer.deletions, "insertions": wer.insertions}
    attributions = {
        "single": [dict(w) | {"speaker_raw": "S"} for w in words],
        "system": assign_speakers(words, sys_excl),
        "reference_timing": assign_speakers(words, reference_turns(ref_words, gap=0.0)),
    }
    report["cpwer"] = {k: cpwer(refs, hyp_streams(v)) for k, v in attributions.items()}
    c = report["cpwer"]
    report["error_propagation"] = {
        "asr_wer": report["wer"]["wer"],
        "added_by_speaker_attribution": round(c["system"]["cpwer"] - report["wer"]["wer"], 4),
        "cpwer_system": c["system"]["cpwer"],
        "cpwer_without_diarization": c["single"]["cpwer"],
    }
    report["timing"] = doc["timing_ms"] | {
        "asr_rtf": round(doc["timing_ms"]["asr"] / 1000 / duration, 4),
        "diarization_rtf": round(doc["timing_ms"]["diarization"] / 1000 / duration, 4)}
    report["resources"] = doc["resources"]
    report["hardware"] = {k: doc["hardware"].get(k) for k in ("cpu", "ram_total_gb", "gpus", "torch")}
    report["network_attempts_blocked"] = doc["network_attempts_blocked"]
    out = outputs / f"{meeting}.{model}.score.json"
    out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=["run", "score", "both"])
    p.add_argument("--meeting", action="append", required=True)
    p.add_argument("--model", default="small", choices=["base", "small"])
    p.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--ami-root", type=Path, default=AMI_ROOT)
    p.add_argument("--outputs", type=Path, default=OUTPUTS)
    args = p.parse_args(argv)
    for meeting in args.meeting:
        if args.command in ("run", "both"):
            run(meeting, args.model, args.device, args.ami_root, args.outputs, args.threads)
        if args.command in ("score", "both"):
            r = score(meeting, args.model, args.ami_root, args.outputs)
            print(json.dumps({k: r[k] for k in ("meeting", "reference", "system", "der", "wer",
                                                "error_propagation", "timing")}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
