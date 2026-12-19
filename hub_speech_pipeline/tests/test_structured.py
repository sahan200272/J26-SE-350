"""Speaker attribution, session audio, NER rules, the C1->C2 contract, delivery and the
session processor (no models: fake diarizer and taggers)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from hub_speech_pipeline.contract import record as contract
from hub_speech_pipeline.delivery.handoff import CANCELLED, DELIVERED, NO_SPEECH, PENDING, REJECTED, Delivery
from hub_speech_pipeline.diarization.assign import (SpeakerTurn, assign_speakers, build_turns,
                                                    fill_word_times, speaker_names)
from hub_speech_pipeline.diarization.session_audio import SessionAudio
from hub_speech_pipeline.ner.annotate import annotate_turns
from hub_speech_pipeline.ner.rules import RuleTagger
from hub_speech_pipeline.ner.spans import DATE_TIME, EVENT, LOCATION, PERSON, TASK, Span, resolve_overlaps
from hub_speech_pipeline.structured.processor import SessionProcessor

SID = "20261020T105635_21e4"


def word(w, s, e, score=0.9):
    return {"word": w, "session_start": s, "session_end": e, "score": score}


class AssignTest(unittest.TestCase):
    def test_missing_times_are_filled_from_neighbours(self):
        words = fill_word_times([word("at", 1.0, 1.2), {"word": "10", "session_start": None, "session_end": None},
                                 word("am", 1.5, 1.7)])
        self.assertEqual((words[1]["session_start"], words[1]["session_end"]), (1.2, 1.2))
        self.assertTrue(words[1]["time_estimated"])
        first = fill_word_times([{"word": "2026", "session_start": None, "session_end": None}, word("is", 2.0, 2.2)])
        self.assertEqual(first[0]["session_start"], 2.0)

    def test_word_takes_speaker_with_most_overlap(self):
        turns = [SpeakerTurn(0.0, 1.05, "SPEAKER_01"), SpeakerTurn(1.05, 3.0, "SPEAKER_00")]
        out = assign_speakers([word("hello", 0.2, 0.6), word("there", 0.9, 1.4)], turns)
        self.assertEqual([w["speaker_raw"] for w in out], ["SPEAKER_01", "SPEAKER_00"])
        self.assertEqual(out[0]["speaker_confidence"], 1.0)
        self.assertAlmostEqual(out[1]["speaker_confidence"], 0.7, places=2)

    def test_word_outside_turns_uses_nearest_then_previous(self):
        turns = [SpeakerTurn(0.0, 1.0, "A"), SpeakerTurn(5.0, 6.0, "B")]
        out = assign_speakers([word("x", 0.2, 0.5), word("near", 1.3, 1.5), word("far", 3.0, 3.2)], turns)
        self.assertEqual([w["speaker_raw"] for w in out], ["A", "A", "A"])
        self.assertEqual([w["speaker_confidence"] for w in out], [1.0, 0.0, 0.0])

    def test_speakers_named_in_order_of_first_word(self):
        words = [{"speaker_raw": "SPEAKER_03"}, {"speaker_raw": "SPEAKER_00"}, {"speaker_raw": "SPEAKER_03"}]
        self.assertEqual(speaker_names(words), {"SPEAKER_03": "Speaker 1", "SPEAKER_00": "Speaker 2"})

    def test_turns_split_on_speaker_change_and_long_pause(self):
        words = [word("Hi", 0.0, 0.3) | {"speaker_raw": "B"}, word("Kasun.", 0.4, 0.8) | {"speaker_raw": "B"},
                 word("Hello.", 1.0, 1.3) | {"speaker_raw": "A"}, word("Again", 4.0, 4.3) | {"speaker_raw": "A"}]
        turns = build_turns(words, max_pause_s=2.0)
        self.assertEqual([(t["speaker"], t["text"]) for t in turns],
                         [("Speaker 1", "Hi Kasun."), ("Speaker 2", "Hello."), ("Speaker 2", "Again")])
        w = turns[0]["words"][1]
        self.assertEqual(turns[0]["text"][w["char_start"]:w["char_end"]], "Kasun.")
        self.assertEqual((turns[0]["start_s"], turns[0]["end_s"]), (0.0, 0.8))

    def test_undiarized_words_are_speaker_one(self):
        turns = build_turns([word("a", 0, 0.1) | {"speaker_raw": None}, word("b", 0.2, 0.3) | {"speaker_raw": None}])
        self.assertEqual([(t["speaker"], t["text"]) for t in turns], [("Speaker 1", "a b")])


class SessionAudioTest(unittest.TestCase):
    def test_concatenation_and_mapping_back(self):
        sr = 100
        audio = SessionAudio([(5000.0, np.ones(200, np.float32)), (1000.0, np.ones(100, np.float32))], sr)
        self.assertEqual(audio.duration_s, 3.0)
        self.assertEqual(audio.to_session(0.5), 1.5)  # first piece = the chunk at 1.0 s
        self.assertEqual(audio.to_session(1.5), 5.5)
        turns = audio.map_turns([SpeakerTurn(0.5, 2.0, "A")])  # bridges the two chunks: split
        self.assertEqual(turns, [SpeakerTurn(1.5, 2.0, "A"), SpeakerTurn(5.0, 6.0, "A")])

    def test_empty(self):
        self.assertEqual(SessionAudio([]).duration_s, 0)


class RulesTest(unittest.TestCase):
    def tag(self, text):
        return [(s.type, s.text) for s in RuleTagger().tag(text)]

    def test_five_types_on_a_meeting_sentence(self):
        got = self.tag("On Tuesday, the 20th of October, Kasun and I will attend the progress presentation in Colombo. "
                       "I need to send the evaluation report to Ms. Pereira by Friday.")
        self.assertIn((DATE_TIME, "On Tuesday, the 20th of October"), got)
        self.assertIn((PERSON, "Kasun"), got)
        self.assertIn((EVENT, "progress presentation"), got)
        self.assertIn((LOCATION, "Colombo"), got)
        self.assertIn((TASK, "send the evaluation report to Ms. Pereira by Friday"), got)
        self.assertIn((PERSON, "Pereira"), got)
        self.assertIn((DATE_TIME, "by Friday"), got)
        self.assertNotIn((EVENT, "evaluation"), got, "'evaluation report' is a document, not an event")

    def test_clock_times_and_names(self):
        got = self.tag("My name is Kasun Pereira. I met my supervisor on Monday at 10.30 in the morning.")
        self.assertIn((PERSON, "Kasun Pereira"), got)
        self.assertIn((DATE_TIME, "at 10.30 in the morning"), got)
        self.assertFalse([t for t in got if t[0] == TASK], "past tense 'met' is not a task")

    def test_spans_index_the_original_text(self):
        text = "Please call Dr. Silva tomorrow."
        for s in RuleTagger().tag(text):
            self.assertEqual(text[s.start:s.end], s.text)

    def test_span_validation_and_overlaps(self):
        with self.assertRaises(ValueError):
            Span(0, 3, "ORG", "abc")
        kept = resolve_overlaps([Span(0, 5, PERSON, "a", 0.9), Span(2, 8, LOCATION, "b", 0.6), Span(9, 10, TASK, "c")])
        self.assertEqual([s.type for s in kept], [PERSON, TASK])


def session_doc():
    """A two-chunk hub session transcript (c1-transcript-session/0.1 shape)."""
    def chunk(seq, start_ms, words):
        return {"seq": seq, "chunk_start_ms": start_ms, "chunk_end_ms": start_ms + 2000, "audio_sha256": f"{seq:064x}",
                "timing": {"total_ms": 500.0}, "segments": [{"words": words}]}
    return {"session_id": SID, "timing_summary": {"session_audio_s": 4.0}, "chunks": [
        chunk(0, 1000.0, [{"word": "Kasun,", "session_start": 1.1, "session_end": 1.5, "score": 0.8},
                          {"word": "please", "session_start": 1.6, "session_end": 1.9, "score": 0.9},
                          {"word": "book", "session_start": 2.0, "session_end": 2.2, "score": 0.9},
                          {"word": "the", "session_start": 2.2, "session_end": 2.3, "score": 0.9},
                          {"word": "room.", "session_start": 2.3, "session_end": 2.7, "score": 0.9}]),
        chunk(1, 4000.0, [{"word": "Okay,", "session_start": 4.1, "session_end": 4.4, "score": 0.7},
                          {"word": "tomorrow.", "session_start": 4.5, "session_end": 5.0, "score": None}]),
    ]}


MANIFEST = {"session_id": SID, "session_start_wallclock": "2026-10-20T10:56:35.352+05:30",
            "session_end_wallclock": "2026-10-20T10:57:06.042+05:30", "session_start_ms": 0.0,
            "session_end_ms": 30690.371, "sample_rate": 16000, "app_version": "1.0.0+1",
            "failed_chunks": [], "pause_intervals": []}


class FakeDiarizer:
    info = {"diarization_model": "fake"}

    def diarize(self, audio, sample_rate=16000, **kw):
        from hub_speech_pipeline.diarization.engine import DiarizationResult
        # concatenated audio: chunk 0 = 0-2 s, chunk 1 = 2-4 s; speaker change at the chunk edge
        turns = [SpeakerTurn(0.0, 2.0, "SPEAKER_00"), SpeakerTurn(2.0, 4.0, "SPEAKER_01")]
        return DiarizationResult(turns, turns, 12.0, len(audio) / sample_rate)


class Sink:
    def __init__(self):
        self.calls = []

    def submit(self, record, markdown, errors):
        self.calls.append((record, markdown, errors))

    def retry_due(self):
        return 0


def processed(diarize=True):
    sink = Sink()
    proc = SessionProcessor(RuleTagger(), sink, diarizer=FakeDiarizer() if diarize else None,
                            load_audio=lambda p: np.zeros(32000, np.float32), log=lambda m: None)
    rec = proc.process(session_doc(), MANIFEST, {0: Path("a.opus"), 1: Path("b.opus")})
    return rec, sink.calls[0]


class ContractTest(unittest.TestCase):
    def test_record_is_valid_and_speaker_attributed(self):
        rec, (_, markdown, errors) = processed()
        self.assertEqual(errors, [])
        self.assertEqual(contract.validate_record(rec), [])
        self.assertEqual([(t["speaker"], t["text"]) for t in rec["turns"]],
                         [("Speaker 1", "Kasun, please book the room."), ("Speaker 2", "Okay, tomorrow.")])
        self.assertEqual([s["diarization_label"] for s in rec["speakers"]], ["SPEAKER_00", "SPEAKER_01"])
        ents = {(e["type"], e["text"], e["speaker"]) for e in rec["entities"]}
        self.assertIn((TASK, "book the room", "Speaker 1"), ents)
        self.assertIn((DATE_TIME, "tomorrow", "Speaker 2"), ents)
        e = next(e for e in rec["entities"] if e["type"] == DATE_TIME)
        self.assertEqual((e["start_s"], e["end_s"]), (4.5, 5.0))
        self.assertEqual(rec["turns"][1]["chunk_seqs"], [1])
        self.assertTrue(rec["quality"]["diarized"])
        self.assertIn("diarization_ms", rec["processing"]["stage_timing_ms"])
        self.assertEqual(set(rec["processing"]["resources"]), {"diarization", "ner"})
        self.assertGreaterEqual(rec["processing"]["resources"]["ner"]["samples"], 1)

    def test_markdown_matches_c2_format(self):
        rec, (_, markdown, _) = processed()
        self.assertEqual(markdown.splitlines()[:7], [
            "---", f"recording_id: {SID}", "started_at: 2026-10-20T10:56:35.352+05:30", "speakers: 2",
            "schema: c1-c2-transcript/1.0", f"structured_record: {SID}.c1.json", "---"])
        self.assertIn("[00:00:01] Speaker 1: Kasun, please book the room.", markdown)
        self.assertIn("[00:00:04] Speaker 2: Okay, tomorrow.", markdown)
        self.assertEqual(contract.validate_markdown(markdown, rec), [])

    def test_markdown_is_parsed_by_component_2(self):
        """Integration check with C2's real parser (imported read-only, not modified)."""
        try:
            from agentic_core.segmentation.transcript import parse_transcript
        except ImportError:  # pragma: no cover - C2 code not on the path
            self.skipTest("agentic_core not importable")
        rec, (_, markdown, _) = processed()
        parsed = parse_transcript(markdown)
        self.assertEqual(parsed.recording_id, SID)
        self.assertEqual(parsed.started_at, rec["recording"]["started_at"])
        self.assertEqual(parsed.speakers, 2)
        self.assertEqual([(t.start_s, t.speaker, t.text) for t in parsed.turns],
                         [(1.0, "Speaker 1", "Kasun, please book the room."), (4.0, "Speaker 2", "Okay, tomorrow.")])

    def test_baseline_without_diarization(self):
        rec, (_, markdown, errors) = processed(diarize=False)
        self.assertEqual(errors, [])
        self.assertFalse(rec["quality"]["diarized"])
        self.assertEqual({t["speaker"] for t in rec["turns"]}, {"Speaker 1"})
        self.assertIn("speakers: 1", markdown)

    def test_invalid_records_are_detected(self):
        rec, _ = processed()
        bad = json.loads(json.dumps(rec))
        bad["entities"][0]["text"] = "something else"
        self.assertTrue(any("does not match its span" in e for e in contract.validate_record(bad)))
        bad = json.loads(json.dumps(rec))
        bad["turns"][1]["start_s"] = 0.5
        self.assertTrue(any("previous turn" in e for e in contract.validate_record(bad)))
        bad = json.loads(json.dumps(rec))
        bad["entities"][0]["type"] = "ORG"
        self.assertTrue(contract.validate_record(bad))
        self.assertTrue(contract.validate_markdown("no header", rec))

    def test_no_speech_session(self):
        doc = session_doc()
        for c in doc["chunks"]:
            c["segments"] = []
        sink = Sink()
        rec = SessionProcessor(RuleTagger(), sink, log=lambda m: None).process(doc, MANIFEST, {})
        self.assertEqual(rec["status"], "no_speech")
        self.assertIsNone(sink.calls[0][1])
        self.assertEqual(contract.validate_record(rec), [])
        with self.assertRaises(contract.ContractError):
            contract.render_c2_markdown(rec)

    def test_hhmmss_rounds_down(self):
        self.assertEqual(contract.hhmmss(3661.999), "01:01:01")
        self.assertEqual(contract.hhmmss(0.0), "00:00:00")

    def test_newlines_never_reach_markdown(self):
        rec, _ = processed()
        rec["turns"][0]["text"] = "line one\nline two"
        self.assertNotIn("one\nline", contract.render_c2_markdown(rec))


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.outputs, self.inbox = root / "out", root / "c2_inbox"
        self.now = [1.7e9]
        self.logs = []
        self.rec, (_, self.md, _) = processed()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, verify=None):
        return Delivery(self.outputs, self.inbox, verify=verify, base_delay_s=5, max_delay_s=20,
                        clock=lambda: self.now[0], log=self.logs.append)

    def test_delivered_when_inbox_exists(self):
        self.inbox.mkdir()
        d = self.make()
        entry = d.submit(self.rec, self.md, [])
        self.assertEqual(entry["status"], DELIVERED)
        self.assertEqual((self.inbox / f"{SID}.c2.md").read_text(encoding="utf-8"), self.md)
        self.assertEqual(json.loads((self.inbox / f"{SID}.c1.json").read_text(encoding="utf-8")), self.rec)
        self.assertTrue((self.outputs / SID / "c2" / f"{SID}.c1.json").is_file(), "local copy kept")
        self.assertFalse(list(self.inbox.glob(".*partial")))

    def test_retry_with_backoff_until_inbox_appears_and_survives_restart(self):
        d = self.make()
        self.assertEqual(d.submit(self.rec, self.md, [])["status"], PENDING)
        self.assertEqual(d.retry_due(), 0, "not due yet")
        self.now[0] += 5
        self.assertEqual(d.retry_due(), 0)  # attempt 2 fails, next in 10 s
        self.assertEqual(d.status(SID)["attempts"], 2)
        self.inbox.mkdir()
        d2 = self.make()  # restart: ledger reloaded
        self.assertEqual(d2.pending(), [SID])
        self.now[0] += 9
        self.assertEqual(d2.retry_due(), 0)
        self.now[0] += 1
        self.assertEqual(d2.retry_due(), 1)
        self.assertEqual(d2.status(SID)["status"], DELIVERED)
        self.assertEqual(d2.status(SID)["attempts"], 3)
        self.assertEqual(len(d2.status(SID)["errors"]), 2)

    def test_backoff_is_capped(self):
        d = self.make()
        d.submit(self.rec, self.md, [])
        for _ in range(6):
            self.now[0] += 100
            d.retry_due()
        e = d.status(SID)
        self.assertLessEqual(e["next_attempt_ts"] - self.now[0], 20)

    def test_failed_verification_is_retried(self):
        self.inbox.mkdir()
        calls = []

        def verify(md, js):
            calls.append(md)
            if len(calls) == 1:
                raise ValueError("C2 parser said no")
        d = self.make(verify)
        self.assertEqual(d.submit(self.rec, self.md, [])["status"], PENDING)
        self.now[0] += 5
        d.retry_due()
        self.assertEqual(d.status(SID)["status"], DELIVERED)

    def test_rejected_and_cancelled_records(self):
        self.inbox.mkdir()
        d = self.make()
        self.assertEqual(d.submit(self.rec, self.md, ["bad"])["status"], REJECTED)
        self.assertFalse((self.inbox / f"{SID}.c2.md").exists(), "invalid records are never delivered")
        self.assertTrue((self.outputs / SID / "c2" / f"{SID}.c1.json").is_file())
        self.inbox.rmdir()
        d.submit(self.rec, self.md, [])
        d.cancel(SID, "test")
        self.assertEqual(d.status(SID)["status"], CANCELLED)
        self.assertEqual(d.pending(), [])

    def test_no_speech_is_kept_in_the_outbox(self):
        self.inbox.mkdir()
        d = self.make()
        entry = d.submit(dict(self.rec, status="no_speech"), None, [])
        self.assertEqual((entry["status"], entry["files"]), (NO_SPEECH, [f"{SID}.c1.json"]))
        self.assertEqual(list(self.inbox.iterdir()), [], "nothing delivered")
        self.assertEqual(d.pending(), [])

    def test_c2_parser_as_verify_hook(self):
        try:
            from agentic_core.segmentation.transcript import parse_transcript_file
        except ImportError:  # pragma: no cover
            self.skipTest("agentic_core not importable")
        self.inbox.mkdir()
        d = self.make(lambda md, js: parse_transcript_file(md))
        self.assertEqual(d.submit(self.rec, self.md, [])["status"], DELIVERED)


class AnnotateTest(unittest.TestCase):
    def test_entity_links_to_words(self):
        turns = build_turns([word("Meet", 0, 0.2, 0.5) | {"speaker_raw": "A"},
                             word("Kasun", 0.3, 0.6, 0.7) | {"speaker_raw": "A", "speaker_confidence": 1.0},
                             word("tomorrow.", 0.7, 1.0, 0.9) | {"speaker_raw": "A", "speaker_confidence": 0.5}])
        turns[0]["id"] = "t0001"
        ents, _ = annotate_turns(turns, RuleTagger())
        date = next(e for e in ents if e["type"] == DATE_TIME)
        self.assertEqual((date["text"], date["start_s"], date["end_s"]), ("tomorrow", 0.7, 1.0))
        self.assertEqual(date["confidence"]["asr_word_score_mean"], 0.9)
        self.assertEqual(date["confidence"]["speaker_assignment_mean"], 0.5)
        self.assertIsNone(date["confidence"]["entity"])


if __name__ == "__main__":
    unittest.main()
