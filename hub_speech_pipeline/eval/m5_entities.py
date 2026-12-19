"""M5: entity P/R/F1 for the five proposal types, and how ASR errors affect NER.

Gold data: the developer's own recordings, hand-corrected and hand-labelled (no participant
data). One UTF-8 file per session, ``<gold>/<session_id>.txt``: the correct transcript, with
each entity written as ``[[TYPE|text]]`` (TYPE one of PERSON, DATE_TIME, TASK, LOCATION, EVENT)::

    Good morning [[PERSON|Nisal]]. Let's meet at [[LOCATION|Malabe]] [[DATE_TIME|on Friday]].

``template`` writes these files pre-filled with the ASR text only, *without* any model
entities (so the labels are not biased toward a model); the annotator corrects the words and
adds the tags.

``score`` runs each tagger twice:

* on the **gold text** - NER quality alone (no ASR errors);
* on the **ASR text** of the same session - the pipeline as deployed.

The difference is the share of NER errors caused by ASR errors (error propagation). The
same gold text also gives the **WER** of the ASR on real phone recordings.

Matching:

* On gold text, spans are compared by character offsets. **Exact**: same type, same span.
  **Partial**: same type, the spans overlap.
* On ASR text, offsets differ from the gold, so entities are compared by type and normalised
  text, one to one. **Exact**: identical normalised text. **Partial**: they share a token
  (ignoring stop words).

The gold has no nested tags (a TASK may contain a name or date, which is then not tagged
separately), so system spans inside a system TASK span are dropped before scoring
(:func:`flat`).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

from hub_speech_pipeline.ner.spans import ENTITY_TYPES

TAG = re.compile(r"\[\[([A-Z_]+)\|([^\]]+?)\]\]")
_WORD = re.compile(r"[a-z0-9]+")
STOP = {"the", "a", "an", "at", "on", "in", "by", "to", "of", "and", "my", "our", "is", "be", "for", "with"}


def parse_gold(text: str) -> tuple[str, list[tuple[int, int, str]]]:
    """(plain text, [(start, end, type)])."""
    plain, spans, pos = [], [], 0
    out_len = 0
    for m in TAG.finditer(text):
        before = text[pos:m.start()]
        plain.append(before)
        out_len += len(before)
        etype, etext = m.group(1), m.group(2)
        if etype not in ENTITY_TYPES:
            raise ValueError(f"unknown entity type {etype!r} in {m.group(0)!r}")
        spans.append((out_len, out_len + len(etext), etype))
        plain.append(etext)
        out_len += len(etext)
        pos = m.end()
    plain.append(text[pos:])
    if "[[" in text[pos:] or "]]" in text[pos:]:
        raise ValueError("unbalanced [[ ]] tag")
    return "".join(plain), spans


def norm_tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _prf(tp: int, n_gold: int, n_sys: int) -> dict:
    p = tp / n_sys if n_sys else None
    r = tp / n_gold if n_gold else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return {"tp": tp, "gold": n_gold, "system": n_sys,
            "precision": None if p is None else round(p, 4), "recall": None if r is None else round(r, 4),
            "f1": None if f is None else round(f, 4)}


def match_offsets(gold: list[tuple[int, int, str]], system: list[tuple[int, int, str]], partial: bool) -> int:
    used, tp = set(), 0
    for gs, ge, gt in gold:
        for i, (ss, se, st) in enumerate(system):
            if i in used or st != gt:
                continue
            ok = (ss, se) == (gs, ge) if not partial else (ss < ge and gs < se)
            if ok:
                used.add(i)
                tp += 1
                break
    return tp


def match_text(gold: list[tuple[str, str]], system: list[tuple[str, str]], partial: bool) -> int:
    used, tp = set(), 0
    for gt, gtext in gold:
        g = norm_tokens(gtext)
        for i, (st, stext) in enumerate(system):
            if i in used or st != gt:
                continue
            s = norm_tokens(stext)
            ok = g == s if not partial else bool((set(g) & set(s)) - STOP)
            if ok:
                used.add(i)
                tp += 1
                break
    return tp


def scores(pairs_by_type: dict[str, tuple[int, int, int]]) -> dict:
    out = {t: _prf(*pairs_by_type.get(t, (0, 0, 0))) for t in ENTITY_TYPES}
    tp = sum(v[0] for v in pairs_by_type.values())
    out["micro"] = _prf(tp, sum(v[1] for v in pairs_by_type.values()), sum(v[2] for v in pairs_by_type.values()))
    return out


def flat(spans: list) -> list:
    """System spans as the annotation guide labels them: no nesting, so a span inside a TASK
    span is dropped (the TASK covers it)."""
    tasks = [x for x in spans if x.type == "TASK"]
    return [x for x in spans if x.type == "TASK"
            or not any(t.start <= x.start and x.end <= t.end for t in tasks)]


def evaluate(sessions: list[dict], tagger) -> dict:
    """``sessions``: [{"gold_text", "gold_spans", "asr_text"}]. Scores per type and micro."""
    acc = {m: {} for m in ("gold_text_exact", "gold_text_partial", "asr_text_exact", "asr_text_partial")}
    for s in sessions:
        sys_gold = [(x.start, x.end, x.type) for x in flat(tagger.tag(s["gold_text"]))]
        sys_asr = [(x.type, x.text) for x in flat(tagger.tag(s["asr_text"]))]
        gold_text_items = [(t, s["gold_text"][a:b]) for a, b, t in s["gold_spans"]]
        for etype in ENTITY_TYPES:
            g = [x for x in s["gold_spans"] if x[2] == etype]
            sg = [x for x in sys_gold if x[2] == etype]
            gt = [x for x in gold_text_items if x[0] == etype]
            sa = [x for x in sys_asr if x[0] == etype]
            for mode, tp, ng, ns in (("gold_text_exact", match_offsets(g, sg, False), len(g), len(sg)),
                                     ("gold_text_partial", match_offsets(g, sg, True), len(g), len(sg)),
                                     ("asr_text_exact", match_text(gt, sa, False), len(gt), len(sa)),
                                     ("asr_text_partial", match_text(gt, sa, True), len(gt), len(sa))):
                a = acc[mode].get(etype, (0, 0, 0))
                acc[mode][etype] = (a[0] + tp, a[1] + ng, a[2] + ns)
    return {mode: scores(v) for mode, v in acc.items()}


def asr_text(record_or_transcript: dict) -> str:
    """The ASR text of a session from its C1->C2 record (turn texts) or hub transcript."""
    if "turns" in record_or_transcript:
        return " ".join(t["text"] for t in record_or_transcript["turns"])
    return " ".join(w["word"] for c in record_or_transcript["chunks"] for seg in c.get("segments", [])
                    for w in seg.get("words", []))


def template(records: Path, gold: Path) -> list[Path]:
    """One gold file per delivered session, pre-filled with the ASR text and no tags."""
    gold.mkdir(parents=True, exist_ok=True)
    written = []
    for f in sorted(records.glob("*.c1.json")):
        rec = json.loads(f.read_text(encoding="utf-8"))
        if rec["status"] != "ok":
            continue
        out = gold / f"{rec['recording_id']}.txt"
        if out.exists():
            continue  # never overwrite annotation work
        out.write_text(asr_text(rec) + "\n", encoding="utf-8")
        written.append(out)
    return written


def load_sessions(records: Path, gold: Path) -> list[dict]:
    sessions = []
    for g in sorted(gold.glob("*.txt")):
        rec_path = records / f"{g.stem}.c1.json"
        if not rec_path.is_file():
            raise FileNotFoundError(f"no record {rec_path} for gold file {g}")
        text, spans = parse_gold(g.read_text(encoding="utf-8").strip())
        rec = json.loads(rec_path.read_text(encoding="utf-8"))
        sessions.append({"session": g.stem, "gold_text": text, "gold_spans": spans, "asr_text": asr_text(rec)})
    return sessions


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=["template", "score"])
    p.add_argument("--records", type=Path, required=True, help="folder with <session>.c1.json records")
    p.add_argument("--gold", type=Path, required=True, help="folder with <session>.txt gold files")
    p.add_argument("--ner", action="append", choices=["rules", "spacy", "gliner", "gliner+rules"])
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    if args.command == "template":
        for path in template(args.records, args.gold):
            print(f"wrote {path}")
        return 0

    from hub_speech_pipeline.common.offline import blocked_attempts, enforce_offline

    enforce_offline()
    from hub_speech_pipeline.ner.statistical import make_tagger

    sessions = load_sessions(args.records, args.gold)
    gold_counts = Counter(t for s in sessions for _, _, t in s["gold_spans"])
    from hub_speech_pipeline.asr.wer import word_error_rate

    report = {"sessions": len(sessions), "gold_entities": dict(gold_counts), "taggers": {}}
    per = [word_error_rate(s["gold_text"], s["asr_text"]) for s in sessions]
    ref = sum(w.reference_words for w in per)
    report["asr_wer"] = {"wer": round(sum(w.errors for w in per) / ref, 4) if ref else None, "ref_words": ref,
                         "substitutions": sum(w.substitutions for w in per),
                         "deletions": sum(w.deletions for w in per), "insertions": sum(w.insertions for w in per),
                         "per_session": {s["session"]: round(w.wer, 4) for s, w in zip(sessions, per)}}
    for method in args.ner or ["rules", "gliner", "gliner+rules"]:
        report["taggers"][method] = evaluate(sessions, make_tagger(method))
    report["network_attempts_blocked"] = blocked_attempts()
    text = json.dumps(report, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    for method, r in report["taggers"].items():
        print(method, {mode: r[mode]["micro"]["f1"] for mode in r})
    return 0


if __name__ == "__main__":
    sys.exit(main())
