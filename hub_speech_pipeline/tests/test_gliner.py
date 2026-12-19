"""GLiNER tagger: windowing, offsets, label mapping (fake model); the real model only with
``C1_MODEL_TESTS=1`` (loads 781 MB, ~16 s on the i5 laptop)."""

from __future__ import annotations

import os
import re
import unittest

from hub_speech_pipeline.ner.spans import DATE_TIME, EVENT, PERSON, TASK
from hub_speech_pipeline.ner.statistical import GLINER_LABELS, GLINER_MODEL, GLINER_TOKENIZER, GlinerTagger, text_windows


class FakeGliner:
    """Finds capitalised words as 'person' and 'tomorrow' as 'date or time'; records inputs."""

    def __init__(self):
        self.calls = []

    def predict_entities(self, text, labels, threshold=0.5):
        self.calls.append(text)
        assert list(labels) == list(GLINER_LABELS)
        out = [{"start": m.start(), "end": m.end(), "text": m.group(), "label": "person", "score": 0.9}
               for m in re.finditer(r"\b[A-Z][a-z]+\b", text) if m.group() not in ("Then", "We")]
        out += [{"start": m.start(), "end": m.end(), "text": m.group(), "label": "date or time", "score": 0.8}
                for m in re.finditer(r"tomorrow", text)]
        out.append({"start": 0, "end": 1, "text": text[0], "label": "organisation", "score": 0.99})  # not ours
        return out


class WindowTest(unittest.TestCase):
    def test_sentences_grouped_up_to_the_limit(self):
        text = "One two. Three four five. Six."
        self.assertEqual(text_windows(text, 3), [(0, "One two."), (9, "Three four five."), (26, "Six.")])
        self.assertEqual(text_windows(text, 10), [(0, text)])

    def test_long_sentence_split_by_words(self):
        text = " ".join(f"w{i}" for i in range(7))
        wins = text_windows(text, 3)
        self.assertEqual([p for _, p in wins], ["w0 w1 w2", "w3 w4 w5", "w6"])
        for off, piece in wins:
            self.assertEqual(text[off:off + len(piece)], piece)

    def test_empty(self):
        self.assertEqual(text_windows("", 5), [])


class TaggerTest(unittest.TestCase):
    def test_offsets_are_relative_to_the_whole_text(self):
        fake = FakeGliner()
        tagger = GlinerTagger(model=fake, max_words=4)
        text = "We met Kasun today. Then Nimal comes tomorrow."
        spans = tagger.tag(text)
        self.assertEqual(len(fake.calls), 2, "two windows")
        for s in spans:
            self.assertEqual(text[s.start:s.end], s.text)
        self.assertEqual([(s.type, s.text) for s in spans],
                         [(PERSON, "Kasun"), (PERSON, "Nimal"), (DATE_TIME, "tomorrow")])
        self.assertEqual(spans[0].score, 0.9)

    def test_pronouns_are_not_persons(self):
        class Pronoun(FakeGliner):
            def predict_entities(self, text, labels, threshold=0.5):
                return [{"start": 0, "end": 1, "text": "I", "label": "person", "score": 0.98},
                        {"start": 6, "end": 11, "text": "Kasun", "label": "person", "score": 0.9}]
        spans = GlinerTagger(model=Pronoun()).tag("I met Kasun.")
        self.assertEqual([s.text for s in spans], ["Kasun"])

    def test_hybrid_takes_tasks_from_rules(self):
        from hub_speech_pipeline.ner.statistical import HybridTagger

        class TaskFake(FakeGliner):
            def predict_entities(self, text, labels, threshold=0.5):
                return [{"start": 10, "end": 16, "text": "report", "label": "task or action item", "score": 0.6},
                        {"start": 28, "end": 34, "text": "Friday", "label": "date or time", "score": 0.9}]
        spans = HybridTagger(gliner=GlinerTagger(model=TaskFake())).tag("I need to report results by Friday.")
        self.assertIn((TASK, "report results by Friday"), [(s.type, s.text) for s in spans])
        self.assertIn((DATE_TIME, "Friday"), [(s.type, s.text) for s in spans])
        self.assertNotIn((TASK, "report"), [(s.type, s.text) for s in spans])

    def test_labels_cover_the_five_types(self):
        self.assertEqual(set(GLINER_LABELS.values()), {PERSON, DATE_TIME, TASK, "LOCATION", EVENT})


@unittest.skipUnless(os.environ.get("C1_MODEL_TESTS") == "1", "set C1_MODEL_TESTS=1 to load the real model")
class RealModelTest(unittest.TestCase):
    def test_offline_load_and_tag(self):
        from hub_speech_pipeline.common.offline import blocked_attempts

        self.assertEqual(GLINER_MODEL.missing() + GLINER_TOKENIZER.missing(), [])
        tagger = GlinerTagger()
        text = "My name is Sahal Pereira. We have a meeting on October 24 at 10 am in Malabe."
        got = {(s.type, s.text) for s in tagger.tag(text)}
        self.assertIn((PERSON, "Sahal Pereira"), got)
        self.assertTrue(any(t == DATE_TIME for t, _ in got))
        self.assertEqual(blocked_attempts(), [])


if __name__ == "__main__":
    unittest.main()
