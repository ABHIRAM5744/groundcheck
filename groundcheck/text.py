"""Turn a sentence into what the verifier compares.

A sentence becomes a `Unit`:
  concepts    content words, stemmed and mapped to shared concepts
              ("send back" -> return, "products" -> item)
  quantities  numbers with a kind, a normalised value and a comparator
              ("within two weeks" -> days, 14, <=)
  negated     whether the sentence is negated, after logic like
              "can't ... after 30 days" == "can ... within 30 days" is applied
  quantifier  "universal" (all / every / any) or "limited" (most / some)

Each step can be switched off through `Config`, which is how the evaluation
measures what every step is worth.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    synonyms: bool = True      # phrase + concept lexicon
    units: bool = True         # number words, unit conversion, clock times, money
    comparators: bool = True   # within/after/over + negation flipping
    quantifiers: bool = True   # all vs most
    windows: bool = True       # allow evidence spanning two adjacent sentences

    @classmethod
    def baseline(cls) -> "Config":
        return cls(False, False, False, False, False)


FULL = Config()

# ---------------------------------------------------------------- word lists

STOPWORDS = frozenset("""
a an the is are was were be been being am do does did done to of in on at by for
with from as and or but if then so that this these those it its we you your our
us they them their he she his her i me my can could will would shall should may
might must have has had having there here what which who whom when where why how
such into than too very just also about up down out more other only own same
both few new get gets got getting go goes going take takes took please thanks
thank hope help let know via per
customer customers client clients shopper shoppers buyer buyers user users
""".split())

NEGATIONS = frozenset({"not", "no", "never", "none", "nothing", "neither", "nor", "without", "non"})

UNIVERSAL = frozenset({"all", "every", "any", "always", "anything", "everything", "each",
                       "whatever", "everyone", "unlimited"})
LIMITED = frozenset({"most", "some", "many", "certain", "usually", "generally", "often",
                     "several", "select", "typically", "mostly", "sometimes"})

NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "eighteen": 18,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "ninety": 90, "hundred": 100,
}

# Phrase-level synonyms, applied before tokenising. (regex, replacement)
PHRASES = [
    (r"\b(?:send|sent|sends|sending|bring|brought|give|gave|take|took)\s+((?:\w+\s+){0,2})back\b", r"return \1"),
    (r"\b(?:(?:your|their|the)\s+)?money\s+back\b", "refund"),
    (r"\b(?:free of charge|at no (?:extra |additional )?(?:cost|charge)|no (?:extra |additional )?charge|"
     r"costs? nothing|for free|without charge)\b", "free"),
    (r"\b(?:customer (?:service|support|care)|help ?desk|support team|service team)\b", "support"),
    (r"\be-mail", "email"),
    (r"\b(?:telephone|call us)\b", "phone"),
    (r"\bworking (days?)\b", r"business \1"),
    (r"\b(?:mon(?:day)?\s*(?:-|to|through|thru)\s*fri(?:day)?)\b", "weekdays"),
]

# Stem -> shared concept. Keys are outputs of `stem`.
CONCEPTS = {
    "product": "item", "merchandis": "item", "article": "item",
    "purchas": "order",
    "delivery": "deliver",
    "dispatch": "ship", "postag": "ship",
    "swap": "exchang",
    "replac": "replacement",
    "reach": "contact", "call": "phon", "ring": "phon",
    "box": "packag", "packet": "packag",
    "defectiv": "faulty", "broken": "damag",
    "repay": "refund", "reimburs": "refund", "reimbursement": "refund",
    "process": "issu",
}

COMPARATOR_PHRASES = [
    (r"\b(?:no later than|no more than|not more than|at most|up to|less than|in under|"
     r"within|before|under|below|inside)\b", " cmple "),
    (r"\b(?:more than|later than|over|above|after|beyond|past)\b", " cmpgt "),
    (r"\b(?:at least|minimum of|a minimum of)\b", " cmpge "),
]
FLIP = {"le": "gt", "gt": "le", "ge": "le"}

QTY_RE = re.compile(
    r"(?:\b(?P<cmp>cmple|cmpgt|cmpge)\s+)?"
    r"(?:(?P<cur>rs\.?|inr|usd|aed|\$|£|€|₹)\s*)?"
    r"(?<![\w.])(?P<val>\d+(?:\.\d+)?)"
    r"(?:(?::(?P<min>\d{2}))?\s*(?P<ampm>am|pm)\b)?"
    r"(?:\s*(?P<unit>%|percent\b|business days?\b|calendar days?\b|days?\b|weeks?\b|fortnights?\b|"
    r"months?\b|years?\b|hours?\b|hrs?\b|minutes?\b|mins?\b|dollars?\b|rupees?\b|dirhams?\b|"
    r"aed\b|usd\b|inr\b))?"
)

DAYS_PER = {"day": 1, "week": 7, "fortnight": 14, "month": 30, "year": 365}


@dataclass
class Quantity:
    kind: str          # days, business_days, hours, clock, money, percent, count
    value: float
    op: str | None     # "le", "gt", "ge" or None
    text: str

    def describe(self) -> str:
        body = re.sub(r"^(cmple|cmpgt|cmpge)\s+", "", self.text.strip())
        return {"le": "within ", "gt": "over ", "ge": "at least "}.get(self.op or "", "") + body


@dataclass
class Unit:
    text: str
    start: int = 0
    end: int = 0
    concepts: set = field(default_factory=set)
    surface: dict = field(default_factory=dict)        # concept -> word as written
    quantities: list = field(default_factory=list)
    negated: bool = False
    quantifier: str | None = None
    quantifier_word: str | None = None
    source: str | None = None          # file the sentence came from
    days: frozenset | None = None      # days of the week the sentence talks about, if any
    words: tuple = ()                  # lower-case word tokens of the original text (for antonym checks)

    @property
    def empty(self) -> bool:
        return not self.concepts and not self.quantities


# ---------------------------------------------------------------- helpers

def stem(word: str) -> str:
    """Small, consistent suffix stripper (both sides only need to agree)."""
    word = re.sub(r"iz(e|ed|es|ing|ation)$", r"is\1", word)         # personalized -> personalised
    stripped = False
    for suffix, repl in (("ies", "y"), ("ied", "y"), ("able", ""), ("ing", ""),
                         ("ed", ""), ("ly", ""), ("s", "")):
        if suffix == "s" and (word.endswith("ss") or word.endswith("us")):
            continue
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)] + repl
            stripped = suffix in ("ing", "ed", "able")
            break
    if stripped and len(word) >= 4 and word[-1] == word[-2] and word[-1] not in "aeiouls":
        word = word[:-1]                                             # shipp -> ship
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]                                             # purchase -> purchas
    return word


def normalise(text: str, cfg: Config = FULL) -> str:
    t = text.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"\bcan't\b", "can not", t)
    t = re.sub(r"\bwon't\b", "will not", t)
    t = re.sub(r"n't\b", " not", t)
    t = re.sub(r"\bcannot\b", "can not", t)
    t = re.sub(r"\bnon-", "non ", t)
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)                        # 1,000 -> 1000
    t = re.sub(r"(?<=\d)-(?=[a-z])", " ", t)                          # 30-day -> 30 day
    if cfg.units:
        t = re.sub(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", lambda m: str(NUMBER_WORDS[m.group(1)]), t)
        t = re.sub(r"\b(?:a|an)\s+(day|week|fortnight|month|year|hour)\b", r"1 \1", t)
        t = re.sub(r"(?<!\d\s)\bfortnight\b", "14 days", t)
    if cfg.synonyms:
        for pattern, repl in PHRASES:
            t = re.sub(pattern, repl, t)
    if cfg.comparators:
        for pattern, repl in COMPARATOR_PHRASES:
            t = re.sub(pattern, repl, t)
    return re.sub(r"\s+", " ", t).strip()


def _quantity(m: re.Match, cfg: Config) -> Quantity:
    value = float(m.group("val"))
    op = {"cmple": "le", "cmpgt": "gt", "cmpge": "ge"}.get(m.group("cmp") or "")
    if not cfg.units:
        return Quantity("count", value, op, m.group(0))
    unit = (m.group("unit") or "").strip()
    if m.group("ampm"):
        hour = int(value) % 12 + (12 if m.group("ampm") == "pm" else 0)
        return Quantity("clock", hour * 60 + int(m.group("min") or 0), op, m.group(0))
    if m.group("cur") or unit.startswith(("dollar", "rupee", "dirham")) or unit in ("aed", "usd", "inr"):
        return Quantity("money", value, op, m.group(0))
    if unit in ("%", "percent"):
        return Quantity("percent", value, op, m.group(0))
    if unit.startswith("business"):
        return Quantity("business_days", value, op, m.group(0))
    base = unit.replace("calendar ", "").rstrip("s")
    if base in DAYS_PER:
        return Quantity("days", value * DAYS_PER[base], op, m.group(0))
    if base in ("hour", "hr"):
        return Quantity("hours", value, op, m.group(0))
    if base in ("minute", "min"):
        return Quantity("hours", round(value / 60, 4), op, m.group(0))
    return Quantity("count", value, op, m.group(0))


WEEKDAYS = frozenset({"mon", "tue", "wed", "thu", "fri"})
ALL_DAYS = WEEKDAYS | {"sat", "sun"}
_DAY_WORDS = [
    (r"\b24\s*/\s*7\b|\baround the clock\b|\bevery day\b|\bdaily\b|\b7 days a week\b|\bseven days a week\b", ALL_DAYS),
    (r"\bweekends?\b", frozenset({"sat", "sun"})),
    (r"\bweekdays?\b|\bmon(?:day)?\s*(?:-|to|through|thru)\s*fri(?:day)?\b", WEEKDAYS),
] + [(rf"\b{d}(?:day)?s?\b" if d != "wed" else r"\bwed(?:nesday)?s?\b", frozenset({d[:3]}))
     for d in ("mon", "tues", "wednes", "thurs", "fri", "satur", "sun")]


def _days(text: str):
    t, found = text.lower(), set()
    for pattern, days in _DAY_WORDS:
        if re.search(pattern, t):
            found |= days
            t = re.sub(pattern, " ", t)
    return frozenset(found) if found else None


SPEAKER = re.compile(r"^\s*(?:\[[\d:.]+\]\s*)?([A-Za-z][\w .'-]{0,24}):\s+")   # "Agent: ", "[00:12] Priya: "


def analyse(text: str, cfg: Config = FULL, start: int = 0, end: int | None = None) -> Unit:
    unit = Unit(text, start, len(text) if end is None else end)
    body = SPEAKER.sub("", text, count=1)
    unit.days = _days(body)
    unit.words = tuple(re.findall(r"[a-z]+", body.lower()))
    body = re.sub(r"\b24\s*/\s*7\b", " ", body)                     # counted as days above, not two numbers
    t = normalise(body, cfg)

    spans = []
    for m in QTY_RE.finditer(t):
        unit.quantities.append(_quantity(m, cfg))
        spans.append(m.span())
    for s, e in reversed(spans):                       # unit words are not content words
        t = t[:s] + " " + t[e:]

    for tok in re.findall(r"[a-z]+", t):
        if tok in NEGATIONS:
            unit.negated = True
        elif cfg.quantifiers and tok in UNIVERSAL:
            if unit.quantifier is None:
                unit.quantifier, unit.quantifier_word = "universal", tok
        elif cfg.quantifiers and tok in LIMITED:
            unit.quantifier, unit.quantifier_word = "limited", tok
        elif tok in ("cmple", "cmpgt", "cmpge") or tok in STOPWORDS or len(tok) < 2:
            continue
        elif cfg.quantifiers is False and (tok in UNIVERSAL or tok in LIMITED):
            continue
        else:
            s = stem(tok)
            if cfg.synonyms:
                s = CONCEPTS.get(s, s)
            unit.concepts.add(s)
            unit.surface.setdefault(s, tok)

    # "can't be returned after 30 days" == "can be returned within 30 days"
    if cfg.comparators and unit.negated and any(q.op for q in unit.quantities):
        for q in unit.quantities:
            if q.op:
                q.op = FLIP[q.op]
        unit.negated = False
    return unit


# ---------------------------------------------------------------- splitting

_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+|;\s*")
_CLAUSE = re.compile(r",\s+(?:and|but)\s+")


def _pieces(text: str, pattern: re.Pattern, offset: int = 0):
    pos = 0
    for m in pattern.finditer(text):
        yield text[pos:m.start()], offset + pos
        pos = m.end()
    yield text[pos:], offset + pos


def _trimmed(piece: str, at: int):
    lead = len(piece) - len(piece.lstrip())
    core = piece.strip()
    return (core, at + lead, at + lead + len(core)) if core else None


def split_sentences(text: str):
    """[(sentence, start, end)] with offsets into `text`."""
    return [t for t in (_trimmed(p, a) for p, a in _pieces(text, _BOUNDARY)) if t]


def split_claims(text: str):
    """Sentences, further split on ', and' / ', but' so each piece is one claim."""
    out = []
    for sentence, s, _ in split_sentences(text):
        out.extend(t for t in (_trimmed(p, a) for p, a in _pieces(sentence, _CLAUSE, s)) if t)
    return out
