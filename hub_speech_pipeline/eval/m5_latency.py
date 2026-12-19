"""M5: stage-level latency and RTF percentiles from a watchdog output folder.

    python -m hub_speech_pipeline.eval.m5_latency --outputs <watchdog model folder> [--out f.json]

Per chunk (from ``<session>/<session>_transcript.json``): decode, transcribe, align and total
ASR time and RTF. Per session (from the C1->C2 record in ``<session>/c2/``): diarization, NER,
contract and post-processing time, and the session-level RTF of ASR + post-processing.
Percentiles are nearest-rank p50/p90/p95 with min/max and n.

Phone-to-transcript latency needs a live run with a measured phone/PC clock offset; it is
reported only for chunks whose ``latency`` block has a clock offset, else left out.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path


def pct(values: list[float]) -> dict | None:
    v = sorted(x for x in values if x is not None)
    if not v:
        return None

    def rank(p):
        return v[max(0, math.ceil(p / 100 * len(v)) - 1)]
    return {"n": len(v), "min": round(v[0], 4), "p50": round(rank(50), 4), "p90": round(rank(90), 4),
            "p95": round(rank(95), 4), "max": round(v[-1], 4), "mean": round(sum(v) / len(v), 4)}


def collect(outputs: Path) -> dict:
    chunks, sessions, live = [], [], []
    for tr in sorted(outputs.glob("*/*_transcript.json")):
        doc = json.loads(tr.read_text(encoding="utf-8"))
        for c in doc.get("chunks", []):
            t = c["timing"]
            audio_s = (c["chunk_end_ms"] - c["chunk_start_ms"]) / 1000
            chunks.append({k: t.get(k) for k in ("decode_ms", "transcribe_ms", "align_ms", "total_ms", "rtf")}
                          | {"audio_s": audio_s})
            lat = c.get("latency") or {}
            if lat.get("clock_corrected") and lat.get("latency_ms") is not None:
                live.append(lat["latency_ms"])
        sid = doc.get("session_id")
        rec_path = tr.parent / "c2" / f"{sid}.c1.json"
        if rec_path.is_file():
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            if rec["status"] != "ok":
                continue
            tm, speech = rec["processing"]["stage_timing_ms"], rec["recording"]["speech_duration_s"]
            post = rec["processing"].get("postprocess_wall_ms")
            sessions.append({"speech_s": speech, "asr_ms": tm.get("asr_total_ms"),
                             "diarization_ms": tm.get("diarization_ms"), "ner_ms": tm.get("ner_ms"),
                             "contract_ms": tm.get("contract_ms"), "post_ms": post,
                             "rtf": (tm.get("asr_total_ms", 0) + (post or 0)) / 1000 / speech if speech else None})
    return {
        "chunks": len(chunks), "sessions": len(sessions),
        "chunk_asr_total_ms": pct([c["total_ms"] for c in chunks]),
        "chunk_asr_rtf": pct([c["rtf"] for c in chunks]),
        "chunk_transcribe_ms": pct([c["transcribe_ms"] for c in chunks]),
        "chunk_align_ms": pct([c["align_ms"] for c in chunks]),
        "chunk_audio_s": pct([c["audio_s"] for c in chunks]),
        "session_diarization_ms": pct([s["diarization_ms"] for s in sessions]),
        "session_ner_ms": pct([s["ner_ms"] for s in sessions]),
        "session_postprocess_ms": pct([s["post_ms"] for s in sessions]),
        "session_rtf_asr_plus_post": pct([s["rtf"] for s in sessions]),
        "live_end_to_transcript_ms": pct(live),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--outputs", type=Path, required=True)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    report = collect(args.outputs)
    text = json.dumps(report, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
