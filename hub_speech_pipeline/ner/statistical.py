"""Model-based NER taggers behind one interface: ``tag(text) -> list[Span]``.

* :class:`SpacyTagger` - spaCy ``en_core_web_sm`` (a CNN pipeline, **not** a transformer),
  already installed in the c1-speech environment. OntoNotes labels are mapped to the
  component's types (PERSON; GPE/LOC/FAC -> LOCATION; DATE/TIME -> DATE_TIME; EVENT). It has
  no TASK label, so TASK spans come from the rule baseline (a hybrid). It gives no scores.
* :class:`GlinerTagger` - the transformer tagger of proposal Table 5 ("Transformer-based
  NER"). GLiNER takes the label names at run time, so it covers TASK and EVENT directly.
  **Not installed yet**: the ``gliner`` package and its model need the developer's approval
  (hub rule 3). The class loads only from a local folder, offline.
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path

from hub_speech_pipeline.common.offline import enforce_offline

from .rules import RuleTagger
from .spans import DATE_TIME, EVENT, LOCATION, PERSON, TASK, Span

SPACY_MAP = {"PERSON": PERSON, "GPE": LOCATION, "LOC": LOCATION, "FAC": LOCATION,
             "DATE": DATE_TIME, "TIME": DATE_TIME, "EVENT": EVENT}


class SpacyTagger:
    def __init__(self, model: str = "en_core_web_sm", tasks_from_rules: bool = True):
        enforce_offline()
        import spacy

        self.nlp = spacy.load(model, disable=["lemmatizer"])
        self.rules = RuleTagger() if tasks_from_rules else None
        self.name = f"spacy/{model}-{self.nlp.meta.get('version')}"
        self.info = {"ner_method": "spacy+rules(task)" if tasks_from_rules else "spacy",
                     "ner_model": self.name, "spacy": importlib.metadata.version("spacy")}

    def tag(self, text: str) -> list[Span]:
        spans = [Span(e.start_char, e.end_char, SPACY_MAP[e.label_], e.text, None, f"{self.name}:{e.label_}")
                 for e in self.nlp(text).ents if e.label_ in SPACY_MAP]
        if self.rules:
            spans += [s for s in self.rules.tag(text) if s.type == TASK]
        return sorted(spans, key=lambda s: (s.start, s.end))


# Natural-language label prompts for GLiNER, one per component type.
GLINER_LABELS = {
    "person": PERSON,
    "date or time": DATE_TIME,
    "task or action item": TASK,
    "location": LOCATION,
    "event or meeting": EVENT,
}


class GlinerTagger:
    def __init__(self, model_dir: Path, threshold: float = 0.5):
        enforce_offline()
        model_dir = Path(model_dir)
        if not model_dir.is_dir():
            raise FileNotFoundError(f"GLiNER model folder {model_dir} not found (download needs approval)")
        from gliner import GLiNER  # not installed until approved

        self.model = GLiNER.from_pretrained(str(model_dir), local_files_only=True)
        self.threshold = threshold
        self.name = f"gliner/{model_dir.name}"
        self.info = {"ner_method": "gliner", "ner_model": self.name, "threshold": threshold,
                     "gliner": importlib.metadata.version("gliner")}

    def tag(self, text: str) -> list[Span]:
        found = self.model.predict_entities(text, list(GLINER_LABELS), threshold=self.threshold)
        return [Span(e["start"], e["end"], GLINER_LABELS[e["label"]], e["text"], round(float(e["score"]), 4),
                     f"{self.name}:{e['label']}") for e in found if e["label"] in GLINER_LABELS]


def make_tagger(method: str, **kwargs):
    if method == "rules":
        return RuleTagger()
    if method == "spacy":
        return SpacyTagger(**kwargs)
    if method == "gliner":
        return GlinerTagger(**kwargs)
    raise ValueError(f"unknown NER method {method!r}")
