"""M5 evaluation logic: gold parsing, entity matching, reference turns, DER and cpWER."""

from __future__ import annotations

import unittest

from hub_speech_pipeline.diarization.assign import SpeakerTurn
from hub_speech_pipeline.eval import m5_entities as ent
from hub_speech_pipeline.eval import m5_speakers as spk
from hub_speech_pipeline.eval.ami import Word
from hub_speech_pipeline.ner.spans import Span


class GoldTest(unittest.TestCase):
    def test_parse(self):
        text, spans = ent.parse_gold("Hi [[PERSON|Nisal]], meet at [[LOCATION|Malabe]] [[DATE_TIME|on Friday]].")
        self.assertEqual(text, "Hi Nisal, meet at Malabe on Friday.")
        self.assertEqual([(text[a:b], t) for a, b, t in spans],
                         [("Nisal", "PERSON"), ("Malabe", "LOCATION"), ("on Friday", "DATE_TIME")])

    def test_bad_type_and_unbalanced(self):
        with self.assertRaises(ValueError):
            ent.parse_gold("[[ORG|SLIIT]]")
        with self.assertRaises(ValueError):
            ent.parse_gold("meet [[PERSON|Kasun")


class FakeTagger:
    def __init__(self, found):
        self.found = found  # word -> type

    def tag(self, text):
        out = []
        for word, etype in self.found.items():
            i = text.find(word)
            if i >= 0:
                out.append(Span(i, i + len(word), etype, word, None, "fake"))
        return out


class EvaluateTest(unittest.TestCase):
    def test_gold_and_asr_text(self):
        text, spans = ent.parse_gold("Call [[PERSON|Kasun Perera]] [[DATE_TIME|tomorrow]] at [[LOCATION|Malabe]].")
        sessions = [{"gold_text": text, "gold_spans": spans, "asr_text": "Call Kasun Pereira tomorrow at Malambe."}]
        tagger = FakeTagger({"Kasun": "PERSON", "Kasun Perera": "PERSON", "tomorrow": "DATE_TIME",
                             "Malabe": "LOCATION", "Malambe": "LOCATION", "Call": "EVENT"})
        # FakeTagger finds "Kasun" and "Kasun Perera" both; keep only the longer on gold text
        r = ent.evaluate(sessions, tagger)
        g = r["gold_text_exact"]
        self.assertEqual(g["PERSON"]["tp"], 1)
        self.assertEqual(g["DATE_TIME"]["f1"], 1.0)
        self.assertEqual(g["EVENT"]["precision"], 0.0)
        self.assertIsNone(g["TASK"]["f1"])
        a_exact, a_part = r["asr_text_exact"], r["asr_text_partial"]
        self.assertEqual(a_exact["LOCATION"]["tp"], 0, "ASR misspelt the place")
        self.assertEqual(a_part["PERSON"]["tp"], 1, "shares the token 'kasun'")
        self.assertEqual(a_exact["DATE_TIME"]["tp"], 1)

    def test_spans_inside_a_task_are_not_scored(self):
        spans = [Span(10, 40, "TASK", "x" * 30, None, "r"), Span(30, 36, "DATE_TIME", "Friday", None, "r"),
                 Span(50, 55, "PERSON", "Kasun", None, "r")]
        self.assertEqual([x.type for x in ent.flat(spans)], ["TASK", "PERSON"])

    def test_prf_edge_cases(self):
        self.assertEqual(ent._prf(0, 0, 0)["f1"], None)
        self.assertEqual(ent._prf(0, 2, 0)["recall"], 0.0)
        self.assertEqual(ent._prf(2, 4, 2)["f1"], round(2 * 1 * 0.5 / 1.5, 4))


class SpeakerScoringTest(unittest.TestCase):
    def test_reference_turns_merge_short_gaps(self):
        words = {"A": [Word("A", "1", 0.0, 0.5, "hi"), Word("A", "2", 0.6, 1.0, "there"),
                       Word("A", "3", 2.0, 2.5, "ok")],
                 "B": [Word("B", "4", 0.9, 1.5, "yes")]}
        turns = spk.reference_turns(words)
        self.assertEqual([(t.start, t.end, t.speaker) for t in turns],
                         [(0.0, 1.0, "A"), (0.9, 1.5, "B"), (2.0, 2.5, "A")])
        self.assertEqual(len(spk.reference_turns(words, gap=0.0)), 4, "no merging with gap 0")

    def test_der_perfect_and_single_speaker(self):
        ref = [SpeakerTurn(0, 2, "A"), SpeakerTurn(2, 4, "B")]
        perfect = spk.der(ref, [SpeakerTurn(0, 2, "x"), SpeakerTurn(2, 4, "y")], 4.0)
        self.assertEqual(perfect["strict"]["der"], 0.0)
        single = spk.der(ref, [SpeakerTurn(0, 4, "x")], 4.0)
        self.assertAlmostEqual(single["strict"]["der"], 0.5)
        self.assertAlmostEqual(single["strict"]["confusion"], 0.5)

    def test_cpwer_mapping(self):
        r = spk.cpwer({"A": "hello there", "B": "yes please"}, {"s1": "yes please", "s2": "hello where"})
        self.assertEqual((r["errors"], r["ref_words"]), (1, 4))
        single = spk.cpwer({"A": "hello there", "B": "yes please"}, {"s": "hello there yes please"})
        self.assertEqual(single["errors"], 4, "B's words are inserted into A and missing from B")


class PercentileTest(unittest.TestCase):
    def test_nearest_rank(self):
        from hub_speech_pipeline.eval.m5_latency import pct

        r = pct([float(x) for x in range(1, 21)] + [None])
        self.assertEqual((r["n"], r["p50"], r["p90"], r["p95"], r["max"]), (20, 10.0, 18.0, 19.0, 20.0))
        self.assertIsNone(pct([]))


if __name__ == "__main__":
    unittest.main()
