"""Rule-based NER: the **baseline** of proposal Table 5 ("Rule-based extraction").

Hand-written patterns over ASR text (no model, no training data):

* DATE_TIME - weekdays, months with day numbers, relative days ("tomorrow", "next week"),
  clock times ("10 o'clock", "10:30", "at 10 in the morning");
* TASK      - an obligation or commitment cue ("I need to", "we have to", "I will",
  "please", "remind X to", "don't forget to") followed by its clause;
* PERSON    - an honorific plus capitalised name, "my name is X", and capitalised words after
  person cues ("with", "ask", "tell", "remind", "X and I");
* LOCATION  - capitalised words after a place preposition ("in", "at", "to", "from",
  "near") and a small gazetteer of Sri Lankan places;
* EVENT     - meeting-type nouns ("meeting", "presentation", "demo", "interview",
  "lecture", ...) with up to two modifiers before them.

The rules were written from the proposal's scenario descriptions, before any evaluation, and
are not tuned on any test set. Scores are ``None``: rules give no probability.
"""

from __future__ import annotations

import re

from .spans import DATE_TIME, EVENT, LOCATION, PERSON, TASK, Span, resolve_overlaps

SOURCE = "rules/1.0"

WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
MONTHS = ("january|february|march|april|may|june|july|august|september|october|november|december"
          "|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec")
ORD = r"\d{1,2}(?:st|nd|rd|th)?|first|second|third|fourth|fifth|tenth|twentieth|thirtieth"
NUMWORD = r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
CLOCK = rf"(?:\d{{1,2}}(?:[:\u2024]\d{{2}})?|{NUMWORD})(?:\s*(?:a\.?m\.?|p\.?m\.?|o'clock))?"
DAYPART = r"(?:in the (?:morning|afternoon|evening)|at night|tonight|noon|midnight)"

_DATE_PATTERNS = [
    rf"\b(?:(?:next|this|last|on|by|every)\s+)?(?:{WEEKDAYS})\b(?:,?\s+(?:the\s+)?(?:{ORD})(?:\s+of)?(?:\s+(?:{MONTHS}))?)?",
    rf"\b(?:the\s+)?(?:{ORD})\s+of\s+(?:{MONTHS})\b(?:,?\s+\d{{4}})?",
    rf"\b(?:{MONTHS})\s+(?:the\s+)?(?:{ORD})\b(?:,?\s+\d{{4}})?",
    rf"\b(?:{ORD})\s+(?:{MONTHS})\b(?:,?\s+\d{{4}})?",
    r"\b(?:today|tomorrow|yesterday|tonight|this (?:morning|afternoon|evening|week|month|year)"
    r"|next (?:week|month|year)|last (?:week|month|year)|the day after tomorrow)\b",
    rf"\b(?:at|by|before|after|around|from|until|till)\s+{CLOCK}(?:\s+{DAYPART})?",
    rf"\b\d{{1,2}}(?:[:\u2024]\d{{2}})\s*(?:a\.?m\.?|p\.?m\.?)?(?:\s+{DAYPART})?",
    rf"\b(?:\d{{1,2}}|{NUMWORD})\s*(?:a\.?m\.?|p\.?m\.?|o'clock)\b",
    r"\b(?:in|within)\s+(?:\d+|a|an|one|two|three|four|five|ten|twenty|thirty)\s+(?:minutes?|hours?|days?|weeks?)\b",
]
DATE_RE = re.compile("|".join(f"(?:{p})" for p in _DATE_PATTERNS), re.IGNORECASE)

TASK_CUE = (r"\b(?:(?:I|we|you|he|she|they)\s+(?:really\s+)?(?:(?:need|needs|have|has|am going|are going|is going|plan|want)\s+to|must|should|will|shall)\s+"
            r"|(?:I|we|you|they)'ll\s+|(?:don't|do not)\s+forget\s+to\s+|please\s+|remind\s+\w+\s+to\s+"
            r"|(?:my|our|the)\s+(?:task|job|action item)\s+is\s+to\s+)")
TASK_RE = re.compile(TASK_CUE + r"(?P<task>[a-z][^.?!;]{2,120}?)(?=[.?!;]|,\s*(?:and\s+)?(?:then|but)\b|$)",
                     re.IGNORECASE)
_TASK_VERB_STOP = {"be", "go", "have", "get", "start", "do", "talk", "say", "think", "see", "know", "like"}

EVENT_NOUNS = ("meeting|meetings|presentation|demo|demonstration|interview|lecture|workshop|seminar|"
               "conference|call|standup|stand-up|review|viva|exam|examination|deadline|party|wedding|"
               "appointment|session|class|webinar|discussion|evaluation|ceremony|match|trip")
NOT_EVENT_AFTER = r"(?!\s+(?:report|reports|document|documents|form|slides|features?|results?|criteria|section|notes))"
EVENT_RE = re.compile(
    rf"\b(?:(?:[A-Z][\w-]*|team|project|progress|weekly|daily|final|research|group|client|"
    rf"design|sprint|status|board|doctor's|dentist)\s+){{0,2}}(?:{EVENT_NOUNS})\b{NOT_EVENT_AFTER}")

HONORIFIC_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof|Professor|Sir|Madam)[.\u2024]?\s+(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
NAME_IS_RE = re.compile(r"\b(?:(?i:my name is)|I am|I'm)\s+(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
PERSON_CUE_RE = re.compile(r"\b(?:with|ask|tell|remind|call|email|meet|met|and|told|asked|from|to)\s+"
                           r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
NAME_AND_I_RE = re.compile(r"\b(?P<name>[A-Z][a-z]+)\s+and\s+I\b")

PLACE_RE = re.compile(r"\b(?:in|at|to|from|near|visit|visiting)\s+(?:the\s+)?"
                      r"(?P<place>[A-Z][a-z]+(?:\s+(?:of\s+)?[A-Z][a-z]+){0,3})")
GAZETTEER = ["Sri Lanka", "Colombo", "Kandy", "Galle", "Malabe", "Kaduwela", "Negombo", "Jaffna",
             "Matara", "Kurunegala", "Nugegoda", "Dehiwala", "Battaramulla", "Kottawa", "Maharagama",
             "SLIIT", "London", "India", "Singapore", "Australia", "America"]
GAZETTEER_RE = re.compile(r"\b(?:" + "|".join(re.escape(g) for g in GAZETTEER) + r")\b")

# Capitalised words that are not names or places in these patterns.
NOT_NAME = {
    "I", "The", "A", "An", "This", "That", "It", "We", "You", "He", "She", "They", "My", "Our",
    "Hello", "Hi", "Okay", "OK", "Yes", "No", "Thanks", "Thank", "Good", "Morning", "Then", "So",
    "And", "But", "Today", "Tomorrow", "Yesterday", "First", "Second", "Next", "Also", "Please",
    "Echo", "English", "Speaker", "Component", "Python", "Flutter", "Whisper", "WhisperX", "Agentic",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December", "Christmas",
    "Mr", "Mrs", "Ms", "Miss", "Dr", "Prof", "Professor", "Sir", "Madam", "St", "Test", "Recording",
}

# Periods that do not end a sentence: abbreviations ("Ms.", "St.") and decimals ("10.30").
_NON_FINAL_DOT = re.compile(r"(?<=\b(?:Mr|Ms|Dr|St|Jr|Sr|vs))\.|(?<=\bMrs)\.|(?<=\bProf)\.|(?<=\d)\.(?=\d)")


def _mask(text: str) -> str:
    """Same-length copy of ``text`` with non-final periods replaced, so clause and sentence
    boundaries are found correctly; spans are then cut from the original text."""
    return _NON_FINAL_DOT.sub("\u2024", text)


def _name_ok(name: str) -> bool:
    return name.split()[0] not in NOT_NAME


def _trim(name: str) -> str:
    """Drops trailing words that are in NOT_NAME ("Kasun Today" -> "Kasun")."""
    words = name.split()
    while len(words) > 1 and words[-1] in NOT_NAME:
        words.pop()
    return " ".join(words)


class RuleTagger:
    name = SOURCE
    info = {"ner_method": "rules", "ner_model": SOURCE}

    def tag(self, original: str) -> list[Span]:
        text = _mask(original)
        spans: list[Span] = []
        for m in DATE_RE.finditer(text):
            end = m.end() - 1 if m.group(0).endswith(".") else m.end()  # "10 am." -> "10 am"
            spans.append(Span(m.start(), end, DATE_TIME, text[m.start():end], None, SOURCE + ":date"))
        for m in TASK_RE.finditer(text):
            task = m.group("task").strip()
            first = task.split()[0].lower() if task.split() else ""
            if len(task.split()) >= 2 and first not in _TASK_VERB_STOP:
                s = m.start("task")
                spans.append(Span(s, s + len(task), TASK, task, None, SOURCE + ":task"))
        for m in EVENT_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), EVENT, m.group(0), None, SOURCE + ":event"))
        for rx, group in ((HONORIFIC_RE, "name"), (NAME_IS_RE, "name"), (PERSON_CUE_RE, "name"), (NAME_AND_I_RE, "name")):
            for m in rx.finditer(text):
                name = _trim(m.group(group))
                if _name_ok(name) and not GAZETTEER_RE.fullmatch(name):
                    s = m.start(group)
                    spans.append(Span(s, s + len(name), PERSON, name, None, SOURCE + ":person"))
        for m in GAZETTEER_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), LOCATION, m.group(0), None, SOURCE + ":gazetteer"))
        for m in PLACE_RE.finditer(text):
            place = _trim(m.group("place"))
            if _name_ok(place):
                s = m.start("place")
                spans.append(Span(s, s + len(place), LOCATION, place, None, SOURCE + ":place"))
        return [Span(x.start, x.end, x.type, original[x.start:x.end], x.score, x.source) for x in _prefer(spans)]


_PRIORITY = {DATE_TIME: 0, LOCATION: 1, PERSON: 2, EVENT: 3, TASK: 4}


def _prefer(spans: list[Span]) -> list[Span]:
    """Overlaps between rules: a TASK clause may contain dates, people and events, which are
    kept as their own entities; among the other types the more specific rule wins (a gazetteer
    place beats a capitalised word after "to"), then the longer span."""
    tasks = [s for s in spans if s.type == TASK]
    others = sorted((s for s in spans if s.type != TASK),
                    key=lambda s: (_PRIORITY[s.type], 0 if s.source.endswith("gazetteer") else 1, -(s.end - s.start)))
    kept: list[Span] = []
    for s in others:
        if all(s.end <= k.start or s.start >= k.end for k in kept):
            kept.append(s)
    kept += resolve_overlaps(tasks)
    return sorted(kept, key=lambda s: (s.start, s.end))
