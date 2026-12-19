"""Check what Component 1 delivered against the inbox and against Component 2's own code.

    python -m hub_speech_pipeline.tools.check_c2_inbox --inbox <c1_inbox> --outputs <model outputs> \
        --c2-inbox <folder C2 reads> [--out report.json]

For every session in the C1 inbox: is there a record, does it validate against the
``c1-c2-transcript/1.0`` schema, does C2's parser read the Markdown, do the Markdown turns match
the JSON turns, and what does C2's segmenter make of it. C2's code is imported read-only from
``agentic_core`` (not modified). Also reports the delivery ledger and any leftover temporary
(``.partial``) files.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

from hub_speech_pipeline.watchdog.__main__ import DEFAULT_INBOX


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--inbox", type=Path, default=DEFAULT_INBOX)
    p.add_argument("--outputs", type=Path, required=True)
    p.add_argument("--c2-inbox", type=Path, required=True)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from agentic_core.segmentation.segmenter import segment_transcript
    from agentic_core.segmentation.transcript import parse_transcript_file

    from hub_speech_pipeline.contract.record import validate_markdown, validate_record

    ledger_path = args.outputs / "c2_delivery.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))["records"] if ledger_path.is_file() else {}
    rows, problems = [], []
    for manifest in sorted(args.inbox.glob("*/*_manifest.json")):
        sid = manifest.parent.name
        row = {"session": sid, "delivery": ledger.get(sid, {}).get("status")}
        js = args.c2_inbox / f"{sid}.c1.json"
        md = args.c2_inbox / f"{sid}.c2.md"
        if row["delivery"] == "no_speech":  # by design: valid record kept in C1's outbox only
            js = args.outputs / sid / "c2" / f"{sid}.c1.json"
            row["record_location"] = "c1 outbox (no speech)"
            if md.exists() or (args.c2_inbox / f"{sid}.c1.json").exists():
                row["problem"] = "no-speech record was delivered to C2"
        if not js.is_file():
            row["problem"] = "no JSON record delivered"
            problems.append(sid)
            rows.append(row)
            continue
        rec = json.loads(js.read_text(encoding="utf-8"))
        errors = validate_record(rec)
        row |= {"status": rec["status"], "speech_s": rec["recording"]["speech_duration_s"],
                "chunks": rec["recording"]["chunk_count"], "speakers": len(rec["speakers"]),
                "turns": len(rec["turns"]), "entities": len(rec["entities"]),
                "entity_types": dict(collections.Counter(e["type"] for e in rec["entities"])),
                "warnings": rec["quality"]["warnings"], "schema_errors": errors,
                "stage_timing_ms": rec["processing"]["stage_timing_ms"],
                "network_attempts_blocked": rec["processing"]["offline"]["network_attempts_blocked"]}
        if rec["status"] == "ok":
            if not md.is_file():
                row["problem"] = "status ok but no Markdown"
            else:
                text = md.read_text(encoding="utf-8")
                errors += validate_markdown(text, rec)
                try:
                    t = parse_transcript_file(md)
                    segs = segment_transcript(t)
                    row["c2"] = {"turns": len(t.turns), "speakers": t.speakers, "segments": len(segs),
                                 "oversized_segments": sum(1 for s in segs if s.oversized)}
                    if len(t.turns) != len(rec["turns"]):
                        row["problem"] = f"C2 read {len(t.turns)} turns, JSON has {len(rec['turns'])}"
                except ValueError as e:
                    row["problem"] = f"C2 parser rejected the Markdown: {e}"
        elif md.exists() and "problem" not in row:
            row["problem"] = "no_speech record but a Markdown file exists"
        if errors and "problem" not in row:
            row["problem"] = f"{len(errors)} validation errors"
        if "problem" in row:
            problems.append(sid)
        rows.append(row)
    partials = [str(x) for x in args.c2_inbox.glob("*.partial")]
    report = {"sessions": len(rows), "delivered": sum(r.get("delivery") == "delivered" for r in rows),
              "ok": sum(r.get("status") == "ok" for r in rows),
              "no_speech": sum(r.get("status") == "no_speech" for r in rows),
              "c2_parsed": sum("c2" in r for r in rows), "problems": problems, "partial_files": partials,
              "rows": rows}
    text = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    for r in rows:
        c2 = r.get("c2", {})
        print(f"{r['session']}: {r.get('status', '-'):9s} delivery={r.get('delivery')} chunks={r.get('chunks')} "
              f"speakers={r.get('speakers')} turns={r.get('turns')} entities={r.get('entities')} "
              f"c2_turns={c2.get('turns')} c2_segments={c2.get('segments')}"
              + (f"  PROBLEM: {r['problem']}" if "problem" in r else ""))
    print(f"\n{report['sessions']} sessions, {report['delivered']} delivered, {report['ok']} ok, "
          f"{report['no_speech']} no_speech, {report['c2_parsed']} parsed by C2, problems: {problems or 'none'}, "
          f"partial files: {len(partials)}")
    return 1 if problems or partials else 0


if __name__ == "__main__":
    sys.exit(main())
