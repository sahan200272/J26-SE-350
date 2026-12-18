"""The C1 -> C2 output contract, version ``c1-c2-transcript/1.0`` (DRAFT until C2 agrees).

Two files per recording session:

``<recording_id>.c1.json``
    The structured record (proposal FR9, Table 8): recording metadata, speakers, speaker
    turns with word times and confidence, entities (type, span, speaker, times, confidence)
    and processing metadata. Schema: ``c1_c2_transcript.schema.json`` next to this file.

``<recording_id>.c2.md``
    The same turns in the Markdown format Component 2 already parses
    (``agentic_core/segmentation/transcript.py``): a ``---`` header with ``recording_id``,
    ``started_at`` and ``speakers`` (plus ``schema`` and ``structured_record``, which C2's
    parser accepts and ignores), then only ``[HH:MM:SS] Speaker N: text`` lines. C2's parser
    rejects any other line, so the Markdown carries no entity markup: entities stay in the
    JSON, linked to turns by ``turn_id`` and to the Markdown line by the turn's order.

Nothing here imports C2 code; the tests check the Markdown with C2's real parser.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from pathlib import Path

SCHEMA_VERSION = "c1-c2-transcript/1.0"
PIPELINE_VERSION = "c1-hub/0.3"
SCHEMA_PATH = Path(__file__).with_name("c1_c2_transcript.schema.json")


class ContractError(ValueError):
    """A record that does not satisfy the contract (never delivered)."""


def hhmmss(seconds: float) -> str:
    """Whole seconds, rounded down (so line times never run ahead of the speech)."""
    total = max(0, int(math.floor(seconds + 1e-6)))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


_LINE_BREAKS = re.compile(r"[\r\n\u2028\u2029]+")


def _one_line(text: str) -> str:
    return _LINE_BREAKS.sub(" ", text).strip()


def _r(x):
    return None if x is None else round(float(x), 3)


def build_record(session_doc: dict, manifest: dict, turns: list[dict], entities: list[dict],
                 models: dict, stage_timing_ms: dict, network_attempts: list[str],
                 diarized: bool, warnings: list[str] | None = None,
                 created_at: str | None = None) -> dict:
    """Assemble the record. ``session_doc`` is the hub's ``c1-transcript-session/0.1`` doc;
    ``turns`` come from ``build_turns`` (with ``id`` added) and ``entities`` from
    ``annotate_turns``."""
    sid = session_doc["session_id"]
    by_turn: dict[str, list[str]] = {}
    for e in entities:
        by_turn.setdefault(e["turn_id"], []).append(e["id"])
    chunks = session_doc.get("chunks", [])
    spans = [(c["seq"], c["chunk_start_ms"] / 1000, c["chunk_end_ms"] / 1000) for c in chunks]

    def seqs(t0, t1):
        return [seq for seq, s, e in spans if e > (t0 or 0) and s < (t1 or 0)]

    out_turns, speakers = [], {}
    for t in turns:
        words = [{"word": w["word"], "start_s": _r(w.get("session_start")), "end_s": _r(w.get("session_end")),
                  "char_start": w["char_start"], "char_end": w["char_end"], "score": w.get("score"),
                  "speaker_confidence": w.get("speaker_confidence")}
                 | ({"time_estimated": True} if w.get("time_estimated") else {}) for w in t["words"]]
        scores = [w["score"] for w in words if w["score"] is not None]
        sconf = [w["speaker_confidence"] for w in words if w["speaker_confidence"] is not None]
        out_turns.append({
            "id": t["id"], "speaker": t["speaker"], "start_s": _r(t["start_s"]), "end_s": _r(t["end_s"]),
            "text": _one_line(t["text"]), "chunk_seqs": seqs(t["start_s"], t["end_s"]),
            "confidence": {"asr_word_score_mean": round(sum(scores) / len(scores), 3) if scores else None,
                           "speaker_assignment_mean": round(sum(sconf) / len(sconf), 3) if sconf and diarized else None},
            "entity_ids": by_turn.get(t["id"], []),
            "words": words,
        })
        sp = speakers.setdefault(t["speaker"], {"diarization_label": t.get("speaker_raw"), "turn_count": 0,
                                                "word_count": 0, "speech_s": 0.0})
        sp["turn_count"] += 1
        sp["word_count"] += len(words)
        sp["speech_s"] += max(0.0, (t["end_s"] or 0) - (t["start_s"] or 0))
    speaker_list = [{"id": f"S{name.split()[-1]}", "label": name, "diarization_label": v["diarization_label"],
                     "turn_count": v["turn_count"], "word_count": v["word_count"], "speech_s": round(v["speech_s"], 3)}
                    for name, v in sorted(speakers.items(), key=lambda kv: int(kv[0].split()[-1]))]
    start_ms, end_ms = manifest.get("session_start_ms"), manifest.get("session_end_ms")
    timing = session_doc.get("timing_summary", {})
    audio = timing.get("session_audio_s") or 0
    total_ms = sum(v for v in stage_timing_ms.values() if isinstance(v, (int, float)))
    record = {
        "schema_version": SCHEMA_VERSION,
        "recording_id": sid,
        "status": "ok" if out_turns else "no_speech",
        "c2_markdown_file": f"{sid}.c2.md" if out_turns else None,
        "recording": {
            "started_at": manifest.get("session_start_wallclock"),
            "ended_at": manifest.get("session_end_wallclock"),
            "session_duration_s": _r((end_ms - start_ms) / 1000) if start_ms is not None and end_ms is not None else None,
            "speech_duration_s": round(audio, 3),
            "chunk_count": len(chunks),
            "chunks": [{"seq": c["seq"], "start_s": _r(c["chunk_start_ms"] / 1000), "end_s": _r(c["chunk_end_ms"] / 1000),
                        "audio_sha256": c["audio_sha256"]} for c in chunks],
            "failed_chunks": [f["seq"] for f in manifest.get("failed_chunks", [])],
            "pause_intervals": manifest.get("pause_intervals"),
            "sample_rate": manifest.get("sample_rate", 16000),
            "source": "echo-vault (Flutter) via Syncthing LAN",
            "app_version": manifest.get("app_version"),
        },
        "speakers": speaker_list,
        "turns": out_turns,
        "entities": entities,
        "processing": {
            "pipeline_version": PIPELINE_VERSION,
            "created_at": created_at or dt.datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "models": models,
            "stage_timing_ms": stage_timing_ms,
            "rtf": round(total_ms / (audio * 1000), 4) if audio else None,
            "offline": {"network_attempts_blocked": list(network_attempts)},
        },
        "quality": {"diarized": diarized, "warnings": list(warnings or [])},
    }
    return record


def render_c2_markdown(record: dict) -> str:
    """The C2-format Markdown for a record with ``status == "ok"``."""
    if record["status"] != "ok":
        raise ContractError(f"{record['recording_id']}: no speech, there is no Markdown to write")
    header = {
        "recording_id": record["recording_id"],
        "started_at": record["recording"].get("started_at") or "",
        "speakers": str(len(record["speakers"])),
        "schema": record["schema_version"],
        "structured_record": f"{record['recording_id']}.c1.json",
    }
    lines = ["---"] + [f"{k}: {v}" for k, v in header.items()] + ["---", ""]
    for t in record["turns"]:
        lines.append(f"[{hhmmss(t['start_s'])}] {t['speaker']}: {_one_line(t['text'])}")
    return "\n".join(lines) + "\n"


_TURN_LINE = re.compile(r"^\[(\d+):([0-5]\d):([0-5]\d)\]\s+([^:\]]+?):\s*(.*)$")


def validate_record(record: dict) -> list[str]:
    """Contract violations (empty list = valid): JSON Schema plus the cross-field rules the
    schema cannot express."""
    import jsonschema

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
              for e in jsonschema.Draft202012Validator(schema).iter_errors(record)]
    if errors:
        return errors
    turn_ids = {t["id"]: t for t in record["turns"]}
    labels = {s["label"] for s in record["speakers"]}
    previous = -1.0
    for t in record["turns"]:
        if t["speaker"] not in labels:
            errors.append(f"turn {t['id']}: speaker {t['speaker']} not in speakers")
        if t["start_s"] < previous - 1e-6:
            errors.append(f"turn {t['id']}: starts before the previous turn")
        previous = t["start_s"]
        if t["end_s"] < t["start_s"]:
            errors.append(f"turn {t['id']}: ends before it starts")
    for e in record["entities"]:
        t = turn_ids.get(e["turn_id"])
        if t is None:
            errors.append(f"entity {e['id']}: unknown turn {e['turn_id']}")
            continue
        if t["text"][e["char_start"]:e["char_end"]] != e["text"]:
            errors.append(f"entity {e['id']}: text does not match its span in turn {t['id']}")
        if e["speaker"] != t["speaker"]:
            errors.append(f"entity {e['id']}: speaker differs from its turn's speaker")
        if e["id"] not in t["entity_ids"]:
            errors.append(f"entity {e['id']}: not listed in turn {t['id']}")
    if (record["status"] == "ok") != bool(record["turns"]):
        errors.append("status must be 'ok' exactly when there are turns")
    return errors


def validate_markdown(markdown: str, record: dict) -> list[str]:
    """Checks the Markdown against the rules of C2's parser and against the record, without
    importing C2 (the integration test also runs C2's own parser)."""
    errors = []
    lines = markdown.splitlines()
    if not lines or lines[0] != "---":
        return ["missing header"]
    try:
        end = lines.index("---", 1)
    except ValueError:
        return ["header not closed"]
    body = [ln for ln in lines[end + 1:] if ln.strip()]
    if len(body) != len(record["turns"]):
        errors.append(f"{len(body)} turn lines for {len(record['turns'])} turns")
    previous = -1
    for ln, t in zip(body, record["turns"]):
        m = _TURN_LINE.match(ln)
        if not m:
            errors.append(f"not a C2 turn line: {ln[:60]!r}")
            continue
        h, mi, s, speaker, text = m.groups()
        start = int(h) * 3600 + int(mi) * 60 + int(s)
        if start < previous:
            errors.append(f"time goes backwards at {ln[:30]!r}")
        previous = start
        if speaker.strip() != t["speaker"] or not text.strip():
            errors.append(f"line does not match turn {t['id']}")
    return errors
