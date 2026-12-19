"""Model-based NER taggers behind one interface: ``tag(text) -> list[Span]``.

* :class:`SpacyTagger` - spaCy ``en_core_web_sm`` (a CNN pipeline, **not** a transformer),
  already installed in the c1-speech environment. OntoNotes labels are mapped to the
  component's types (PERSON; GPE/LOC/FAC -> LOCATION; DATE/TIME -> DATE_TIME; EVENT). It has
  no TASK label, so TASK spans come from the rule baseline (a hybrid). It gives no scores.
* :class:`GlinerTagger` - the transformer tagger of proposal Table 5 ("Transformer-based
  NER"): ``urchade/gliner_medium-v2.1`` (Apache-2.0) with the ``gliner`` package 0.2.30
  (Apache-2.0), installed 2026-12-19 with the developer's approval. GLiNER takes the label
  names at run time, so it covers TASK and EVENT directly. It loads only from the local cache
  (pinned revisions, sizes checked); a missing file is an error, never a download.
"""

from __future__ import annotations

import dataclasses
import importlib.metadata
import re
import time
from pathlib import Path

from hub_speech_pipeline.asr.models import ModelMissingError, hf_hub_cache
from hub_speech_pipeline.common.offline import enforce_offline

from .rules import RuleTagger
from .spans import DATE_TIME, EVENT, LOCATION, PERSON, TASK, Span, resolve_overlaps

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


@dataclasses.dataclass(frozen=True)
class CachedRepo:
    repo_id: str
    revision: str
    files: dict[str, int]  # file -> size in bytes
    license: str
    needs_ref: bool = False  # resolved by name (not by path), so refs/main must point at it

    def snapshot(self, cache: Path | None = None) -> Path:
        return (cache or hf_hub_cache()) / f"models--{self.repo_id.replace('/', '--')}" / "snapshots" / self.revision

    def missing(self, cache: Path | None = None) -> list[str]:
        out = []
        snap = self.snapshot(cache)
        for name, size in self.files.items():
            p = snap / name
            if not p.is_file():
                out.append(f"{self.repo_id}@{self.revision[:8]}: {name} (expected at {p})")
            elif p.stat().st_size != size:
                out.append(f"{self.repo_id}@{self.revision[:8]}: {name} has {p.stat().st_size} B, expected {size} B")
        # transformers resolves the tokenizer repo through refs/main when offline
        ref = snap.parent.parent / "refs" / "main"
        if self.needs_ref and (not ref.is_file() or ref.read_text().strip() != self.revision):
            out.append(f"{self.repo_id}: refs/main does not point at the pinned revision {self.revision[:8]}")
        return out


# Downloaded 2026-12-19 with the developer's approval (sizes from the Hugging Face API, checked locally).
GLINER_MODEL = CachedRepo("urchade/gliner_medium-v2.1", "40ec419335d09393f298636f471328b722c6da9e",
                          {"gliner_config.json": 476, "model.safetensors": 780735696}, "Apache-2.0")
# GLiNER builds its tokenizer from the backbone named in gliner_config.json (tokenizer files only,
# no backbone weights: the fine-tuned weights are all in model.safetensors).
GLINER_TOKENIZER = CachedRepo("microsoft/deberta-v3-base", "8ccc9b6f36199bec6961081d44eb72fb3f7353f3",
                              {"config.json": 579, "spm.model": 2464616, "tokenizer_config.json": 52}, "MIT", needs_ref=True)

# GLiNER marks bare pronouns ("I", "we") as persons with high scores. The component's PERSON
# type is a named or described person, so pronoun-only spans are dropped (fixed rule, set
# before any evaluation, not tuned).
PRONOUNS = {"i", "me", "my", "mine", "myself", "we", "us", "our", "ours", "ourselves", "you", "your", "yours",
            "he", "him", "his", "she", "her", "hers", "they", "them", "their", "theirs", "it", "its",
            "someone", "somebody", "everyone", "everybody", "anyone", "nobody"}

_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")


def text_windows(text: str, max_words: int = 200) -> list[tuple[int, str]]:
    """(offset, piece) windows of whole sentences, each at most ``max_words`` words where
    possible (GLiNER medium reads at most 384 tokens; longer text would be cut off silently).
    A single sentence longer than the limit is split at word boundaries."""
    pieces: list[tuple[int, str]] = []
    sentences, pos = [], 0
    for m in _SENTENCE_END.finditer(text):
        sentences.append((pos, text[pos:m.start()]))
        pos = m.end()
    if pos < len(text):
        sentences.append((pos, text[pos:]))
    cur_start, cur_end, cur_words = None, None, 0
    for start, sent in sentences:
        n = len(sent.split())
        if n > max_words:  # flush, then split the long sentence by words
            if cur_start is not None:
                pieces.append((cur_start, text[cur_start:cur_end]))
                cur_start, cur_words = None, 0
            words = list(re.finditer(r"\S+", sent))
            for i in range(0, len(words), max_words):
                a, b = words[i].start(), words[min(i + max_words, len(words)) - 1].end()
                pieces.append((start + a, sent[a:b]))
            continue
        if cur_start is not None and cur_words + n > max_words:
            pieces.append((cur_start, text[cur_start:cur_end]))
            cur_start, cur_words = None, 0
        if cur_start is None:
            cur_start = start
        cur_end, cur_words = start + len(sent), cur_words + n
    if cur_start is not None:
        pieces.append((cur_start, text[cur_start:cur_end]))
    return [(o, p) for o, p in pieces if p.strip()]


class GlinerTagger:
    """The proposed transformer NER (Table 5): GLiNER medium v2.1, labels given at run time."""

    def __init__(self, model_dir: Path | None = None, threshold: float = 0.5, device: str = "cpu",
                 max_words: int = 200, model=None):
        self.threshold, self.max_words = threshold, max_words
        if model is not None:  # tests inject a fake model
            self.model, self.name = model, "gliner/fake"
            self.info = {"ner_method": "gliner", "ner_model": self.name, "threshold": threshold}
            return
        enforce_offline()
        if model_dir is None:
            missing = GLINER_MODEL.missing() + GLINER_TOKENIZER.missing()
            if missing:
                raise ModelMissingError("GLiNER cannot run offline; missing from the local cache:\n  - "
                                        + "\n  - ".join(missing))
            model_dir = GLINER_MODEL.snapshot()
        model_dir = Path(model_dir)
        if not model_dir.is_dir():
            raise ModelMissingError(f"GLiNER model folder {model_dir} not found")
        from gliner import GLiNER  # after enforce_offline()

        start = time.perf_counter()
        self.model = GLiNER.from_pretrained(str(model_dir), local_files_only=True)
        self.model.to(device)
        self.model.eval()
        self.load_s = time.perf_counter() - start
        self.name = f"gliner/{GLINER_MODEL.repo_id.split('/')[-1]}" if model_dir == GLINER_MODEL.snapshot() \
            else f"gliner/{model_dir.name}"
        self.info = {"ner_method": "gliner", "ner_model": self.name, "revision": GLINER_MODEL.revision,
                     "license": GLINER_MODEL.license, "threshold": threshold, "device": device,
                     "labels": GLINER_LABELS, "max_words_per_window": max_words,
                     "gliner": importlib.metadata.version("gliner")}

    def tag(self, text: str) -> list[Span]:
        spans: list[Span] = []
        for offset, piece in text_windows(text, self.max_words):
            for e in self.model.predict_entities(piece, list(GLINER_LABELS), threshold=self.threshold):
                if e["label"] not in GLINER_LABELS:
                    continue
                s, t = offset + e["start"], offset + e["end"]
                if GLINER_LABELS[e["label"]] == PERSON and text[s:t].strip().lower() in PRONOUNS:
                    continue
                spans.append(Span(s, t, GLINER_LABELS[e["label"]], text[s:t], round(float(e["score"]), 4),
                                  f"{self.name}:{e['label']}"))
        return resolve_overlaps(spans)


class HybridTagger:
    """Ablation: GLiNER for PERSON, DATE_TIME, LOCATION and EVENT, the rule baseline for TASK
    (rules find whole commitment clauses; GLiNER tends to return short noun phrases)."""

    def __init__(self, gliner: GlinerTagger | None = None, **kwargs):
        self.gliner = gliner or GlinerTagger(**kwargs)
        self.rules = RuleTagger()
        self.name = f"{self.gliner.name}+rules(task)"
        self.info = dict(self.gliner.info) | {"ner_method": "gliner+rules(task)", "ner_model": self.name}

    def tag(self, text: str) -> list[Span]:
        spans = [s for s in self.gliner.tag(text) if s.type != TASK]
        spans += [s for s in self.rules.tag(text) if s.type == TASK]
        return sorted(spans, key=lambda s: (s.start, s.end))


def make_tagger(method: str, **kwargs):
    if method == "rules":
        return RuleTagger()
    if method == "spacy":
        return SpacyTagger(**kwargs)
    if method == "gliner":
        return GlinerTagger(**kwargs)
    if method == "gliner+rules":
        return HybridTagger(**kwargs)
    raise ValueError(f"unknown NER method {method!r}")
