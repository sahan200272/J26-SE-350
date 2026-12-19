"""Build (or rebuild) the C1->C2 record of sessions the watchdog has already transcribed.

    python -m hub_speech_pipeline.tools.structure_session --outputs <c1_outputs>/whisperx-small-int8 \
        --session 20261020T185139_c4c9 --c2-inbox <folder C2 reads> [--no-diarization] [--ner rules]

Reads the session transcript from ``--outputs`` and the chunk audio and manifest from the
read-only inbox; writes the record to ``<outputs>/<session>/c2/`` and delivers it like the
watchdog does. ``--verify-with-c2`` also parses each delivered Markdown with Component 2's own
parser (imported read-only from ``agentic_core``).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from hub_speech_pipeline.watchdog.__main__ import DEFAULT_INBOX


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--outputs", type=Path, required=True, help="the watchdog's model output folder")
    p.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    p.add_argument("--session", action="append", required=True)
    p.add_argument("--c2-inbox", type=Path)
    p.add_argument("--no-diarization", action="store_true")
    p.add_argument("--ner", default="rules", choices=["rules", "spacy", "gliner", "gliner+rules"])
    p.add_argument("--gliner-model", type=Path)
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"],
                   help="diarization and GLiNER: GPU when usable (auto), CPU, or GPU-or-fail (cuda)")
    p.add_argument("--min-speakers", type=int)
    p.add_argument("--max-speakers", type=int)
    p.add_argument("--verify-with-c2", action="store_true")
    args = p.parse_args(argv)

    from hub_speech_pipeline.common.offline import enforce_offline

    enforce_offline()
    import whisperx  # decoding only (ffmpeg); after enforce_offline()

    from hub_speech_pipeline.common.device import DeviceUnavailable, resolve_device
    from hub_speech_pipeline.common.resources import hardware_info
    from hub_speech_pipeline.delivery.handoff import Delivery
    from hub_speech_pipeline.ner.statistical import make_tagger
    from hub_speech_pipeline.structured.processor import SessionProcessor

    verify = None
    if args.verify_with_c2:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from agentic_core.segmentation.transcript import parse_transcript_file

        def verify(md, _json):
            t = parse_transcript_file(md)
            print(f"[c2 parser] {t.recording_id}: {len(t.turns)} turns, speakers={t.speakers}, started_at={t.started_at}")

    try:
        device = resolve_device(args.device, "torch")
    except DeviceUnavailable as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 4
    hardware = hardware_info()
    print(f"[hw] {hardware['cpu']}, {hardware['ram_total_gb']} GB RAM, "
          f"GPU: {', '.join(g['name'] for g in hardware['gpus']) or 'none'}; diarization/NER on {device}")
    diarizer = None
    if not args.no_diarization:
        from hub_speech_pipeline.diarization.engine import PyannoteDiarizer

        diarizer = PyannoteDiarizer(threads=args.threads, device=device)
    gliner_kw = {"model_dir": args.gliner_model, "device": device}
    tagger = make_tagger(args.ner, **(gliner_kw if args.ner.startswith("gliner") else {}))
    limits = {k: v for k, v in (("min_speakers", args.min_speakers), ("max_speakers", args.max_speakers)) if v}
    proc = SessionProcessor(tagger, Delivery(args.outputs, args.c2_inbox, verify=verify), diarizer=diarizer,
                            load_audio=lambda path: whisperx.load_audio(str(path)), speaker_limits=limits,
                            hardware=hardware)
    failed = 0
    for sid in args.session:
        doc = json.loads((args.outputs / sid / f"{sid}_transcript.json").read_text(encoding="utf-8"))
        manifest = json.loads((args.inbox / sid / f"{sid}_manifest.json").read_text(encoding="utf-8"))
        proc.asr_info = doc.get("model", {})
        paths = {c["seq"]: args.inbox / sid / c["audio_file"] for c in doc["chunks"]}
        rec = proc.process(doc, manifest, paths)
        status = proc.delivery.status(sid)
        print(f"{sid}: status {rec['status']}, delivery {status['status']}, warnings {rec['quality']['warnings']}")
        failed += status["status"] not in ("delivered",) and rec["status"] == "ok"
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
