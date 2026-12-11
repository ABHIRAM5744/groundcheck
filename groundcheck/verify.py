"""Verify each claim of an answer against a reference document.

Pipeline per claim:
  1. retrieve  - rank reference sentences by concept coverage, then by shared
                 number kinds (days, money...), then BM25;
                 optionally merge two adjacent sentences when that clearly helps
  2. topic     - under 50% coverage the claim is unsupported (off topic under 20%
                 of the whole reference's vocabulary)
  3. polarity  - negated on one side only            -> contradicted
  4. scope     - "all" in the claim, "most" in the ref -> contradicted
  5. numbers   - same kind, different value / comparator -> contradicted;
                 the claim adds a figure the ref lacks -> partially supported
  6. coverage  - >= 75% -> supported, otherwise partially supported
"""
from __future__ import annotations

import heapq
import math
import re
from collections import Counter
from dataclasses import dataclass, field, asdict

from .text import FULL, SPEAKER, Config, Unit, analyse, split_claims, split_sentences

SUPPORTED = "supported"
PARTIAL = "partially_supported"
UNSUPPORTED = "unsupported"
CONTRADICTED = "contradicted"
VERDICTS = (SUPPORTED, PARTIAL, UNSUPPORTED, CONTRADICTED)
SEVERITY = {SUPPORTED: 0, PARTIAL: 1, UNSUPPORTED: 2, CONTRADICTED: 3}

SUPPORT_AT = 0.75     # coverage needed for "supported"
TOPIC_AT = 0.50       # below this the claim is not about the best passage
OFF_TOPIC_AT = 0.20   # below this (against the whole reference) it is off topic
WINDOW_GAIN = 0.30    # two-sentence evidence must beat one sentence by this much

# Conversational filler that is not a claim about the policy.
FILLER = re.compile(r"^\W*(?:hi|hello|hey|thanks?(?: you)?(?: for [\w\s]+)?|hope (?:this|that) helps|"
                    r"happy to help|glad to help|let (?:me|us) know[\w\s]*|feel free[\w\s]*|"
                    r"have a (?:great|good|nice) [\w\s]+|is there anything else[\w\s]*)\W*$", re.I)


@dataclass
class Verdict:
    claim: str
    start: int
    end: int
    verdict: str
    score: float
    reason: str
    evidence: str | None = None
    evidence_source: str | None = None
    evidence_span: list | None = None          # [start, end] of the evidence in its source text
    evidence_sentences: list = field(default_factory=list)
    off_topic: bool = False
    signals: dict = field(default_factory=dict)


def _merge(a: Unit, b: Unit) -> Unit:
    m = Unit(f"{a.text} {b.text}", a.start, b.end, source=a.source)
    m.concepts = a.concepts | b.concepts
    m.surface = {**b.surface, **a.surface}
    m.quantities = a.quantities + b.quantities
    m.negated = a.negated or b.negated
    m.days = (a.days or frozenset()) | (b.days or frozenset()) or None
    m.words = a.words + b.words
    if "limited" in (a.quantifier, b.quantifier):
        m.quantifier = "limited"
        m.quantifier_word = a.quantifier_word if a.quantifier == "limited" else b.quantifier_word
    else:
        m.quantifier = a.quantifier or b.quantifier
        m.quantifier_word = a.quantifier_word or b.quantifier_word
    return m


class Reference:
    """A reference document split into analysed sentences, with a BM25 index."""

    def __init__(self, units: list, cfg: Config = FULL):
        self.cfg = cfg
        self.units = [u for u in units if not u.empty]
        self.vocab = set().union(*(u.concepts for u in self.units)) if self.units else set()
        n = len(self.units)
        df = Counter(c for u in self.units for c in u.concepts)
        self.idf = {c: math.log(1 + (n - k + 0.5) / (k + 0.5)) for c, k in df.items()}
        self.avg_len = (sum(len(u.concepts) for u in self.units) / n) if n else 1.0
        # inverted indexes: a claim only needs the sentences that share a word or a number kind with it
        self.by_concept, self.by_kind = {}, {}
        for i, u in enumerate(self.units):
            for c in u.concepts:
                self.by_concept.setdefault(c, []).append(i)
            for k in {q.kind for q in u.quantities}:
                self.by_kind.setdefault(k, []).append(i)

    def candidates(self, claim: Unit, limit: int = 60) -> list:
        """Sentences sharing the most words with the claim (all ties at the top are kept)."""
        hits = Counter()
        for c in claim.concepts:
            hits.update(self.by_concept.get(c, ()))
        if not hits:
            for k in {q.kind for q in claim.quantities}:
                hits.update(self.by_kind.get(k, ()))
        if not hits:
            return [0]
        if len(hits) <= limit:
            return sorted(hits)
        kinds = {q.kind for q in claim.quantities}
        kind_hits = Counter()
        for k in kinds:
            kind_hits.update(self.by_kind.get(k, ()))
        best = heapq.nlargest(limit, hits, key=lambda i: (hits[i], kind_hits[i], -len(self.units[i].concepts)))
        return sorted(best)

    @classmethod
    def from_text(cls, text: str, cfg: Config = FULL) -> "Reference":
        return cls.from_documents([(None, text)], cfg)

    @classmethod
    def from_documents(cls, documents, cfg: Config = FULL) -> "Reference":
        """documents: [(name, text)] or objects with .name and .text"""
        units = []
        for doc in documents:
            name, text = (doc.name, doc.text) if hasattr(doc, "text") else doc
            for s, a, b in split_sentences(text):
                u = analyse(s, cfg, a, b)
                u.source = name
                units.append(u)
        return cls(units, cfg)

    def check(self, claim: Unit):
        return check_claim(claim, self)

    def bm25(self, claim: Unit, unit: Unit, k1: float = 1.2, b: float = 0.75) -> float:
        norm = k1 * (1 - b + b * len(unit.concepts) / (self.avg_len or 1))
        return sum(self.idf.get(c, 0) * (k1 + 1) / (1 + norm) for c in claim.concepts & unit.concepts)


def _coverage(claim: Unit, unit: Unit) -> float:
    if not claim.concepts:
        return 1.0 if claim.quantities else 0.0
    return len(claim.concepts & unit.concepts) / len(claim.concepts)


def _day_label(days) -> str:
    if days == frozenset({"mon", "tue", "wed", "thu", "fri"}):
        return "weekdays"
    if days == frozenset({"sat", "sun"}):
        return "weekends"
    return ", ".join(sorted(days))


def _conflict(a: str | None, b: str | None) -> bool:
    return bool(a and b) and ("le" in (a, b)) and (a != b)


def _satisfies(value: float, limit) -> bool:
    return {"le": value <= limit.value, "gt": value > limit.value, "ge": value >= limit.value}.get(limit.op, False)


def _compare_quantities(claim: Unit, ref: Unit):
    """-> (contradictions, unverified) as lists of human-readable strings."""
    contradictions, unverified = [], []
    for q in claim.quantities:
        same_kind = [r for r in ref.quantities if r.kind == q.kind]
        if not same_kind:
            unverified.append(q.describe())
            continue
        equal = [r for r in same_kind if r.value == q.value]
        if equal:
            r = equal[0]
            if _conflict(q.op, r.op):
                contradictions.append(f"'{q.describe()}' but the source says '{r.describe()}' (opposite limit)")
            continue
        # A concrete amount checked against a limit: "$75 order" vs "orders over $50"
        if q.op is None and q.kind in ("money", "count") and any(r.op and _satisfies(q.value, r) for r in same_kind):
            continue
        contradictions.append(f"'{q.describe()}' but the source says '{', '.join(r.describe() for r in same_kind)}'")
    return contradictions, unverified


_NEG_PREFIXES = ("un", "non", "in", "im", "dis")


def _antonym(claim: Unit, unit: Unit):
    """A word in the claim whose negated form is in the source (or the reverse): used / unused."""
    cw, uw = set(claim.words), set(unit.words)
    for w in cw:
        if len(w) < 4:
            continue
        for p in _NEG_PREFIXES:
            if p + w in uw and w not in uw:
                return w, p + w
            if w.startswith(p) and len(w) - len(p) >= 4 and w[len(p):] in uw and w not in uw:
                return w, w[len(p):]
    return None


def check_claim(claim: Unit, ref: Reference) -> Verdict | None:
    if claim.empty or not ref.units or FILLER.match(SPEAKER.sub("", claim.text, count=1)):
        return None

    kinds = {q.kind for q in claim.quantities}
    pool = ref.candidates(claim)
    ranked = sorted(pool,
                    key=lambda i: (_coverage(claim, ref.units[i]),
                                   len(kinds & {q.kind for q in ref.units[i].quantities}),
                                   ref.bm25(claim, ref.units[i])),
                    reverse=True)
    idx = [ranked[0]]
    best = ref.units[ranked[0]]
    cov = _coverage(claim, best)

    if ref.cfg.windows:
        best_kinds = len(kinds & {q.kind for q in best.quantities})
        pairs = sorted({i for j in pool for i in (j - 1, j) if 0 <= i < len(ref.units) - 1})
        for i in pairs:
            a, b = ref.units[i], ref.units[i + 1]
            if a.source != b.source or not claim.concepts:
                continue
            if len(claim.concepts & (a.concepts | b.concepts)) / len(claim.concepts) < cov + WINDOW_GAIN:
                continue                                    # cheap test before building the merged unit
            merged = _merge(a, b)
            if (_coverage(claim, merged) >= cov + WINDOW_GAIN
                    and claim.concepts & a.concepts and claim.concepts & b.concepts      # both halves help
                    and len(kinds & {q.kind for q in merged.quantities}) >= best_kinds):
                best, idx, cov = merged, [i, i + 1], _coverage(claim, merged)

    score = round(cov, 2)
    missing = sorted(claim.surface[c] for c in claim.concepts - best.concepts)
    signals = {"coverage": score, "missing_words": missing,
               "claim_negated": claim.negated, "evidence_negated": best.negated,
               "claim_numbers": [q.describe() for q in claim.quantities]}
    v = lambda verdict, reason, **kw: Verdict(claim.text, claim.start, claim.end, verdict, score, reason,
                                              signals=signals, **kw)
    evidence = dict(evidence=best.text, evidence_source=best.source, evidence_span=[best.start, best.end],
                    evidence_sentences=idx)

    # 2a. opposite words: "used items" vs "items must be unused"
    for j in pool:
        u = ref.units[j]
        pair = _antonym(claim, u)
        if pair and (claim.concepts & u.concepts):
            return v(CONTRADICTED, f"opposite words: the answer says '{pair[0]}', the source says '{pair[1]}'",
                     evidence=u.text, evidence_source=u.source, evidence_span=[u.start, u.end], evidence_sentences=[j])
    # 2b. a wrong figure in a loosely worded claim: one shared word plus the same kind of number
    if cov < TOPIC_AT and claim.quantities:
        for j in pool:
            u = ref.units[j]
            shared_kind = {q.kind for q in claim.quantities} & {q.kind for q in u.quantities} - {"count"}
            if shared_kind and claim.concepts & u.concepts:
                wrong, _ = _compare_quantities(claim, u)
                if wrong:
                    return v(CONTRADICTED, "different figure: " + "; ".join(wrong), evidence=u.text,
                             evidence_source=u.source, evidence_span=[u.start, u.end], evidence_sentences=[j])
    # 2. topic
    if cov < TOPIC_AT:
        doc = len(claim.concepts & ref.vocab) / len(claim.concepts) if claim.concepts else 0.0
        if doc < OFF_TOPIC_AT:
            return v(UNSUPPORTED, "off topic: the sources say nothing about this", off_topic=True)
        return v(UNSUPPORTED, f"the closest source sentence covers only {cov:.0%} of this "
                              f"(not found: {', '.join(missing)})", **evidence)
    # 3a. exceptions: "most items can be returned" + "gift cards cannot be returned".
    #     Another sentence covers the claim's specific subject with the opposite meaning.
    rest = claim.concepts - best.concepts
    if rest and len(idx) == 1:
        for j in pool:
            u = ref.units[j]
            # only prohibitions make exceptions: the specific sentence says "not", the answer doesn't
            if j == idx[0] or claim.negated or not u.negated or not (rest & u.concepts):
                continue
            if _coverage(claim, u) >= TOPIC_AT:
                low = claim.text.lower()
                words = " ".join(sorted((claim.surface[c] for c in rest & u.concepts), key=lambda w: low.find(w)))
                return v(CONTRADICTED, f"the source makes an exception for {words} and says the opposite",
                         evidence=u.text, evidence_source=u.source, evidence_span=[u.start, u.end],
                         evidence_sentences=[j])
    # 3. polarity
    if claim.negated != best.negated:
        side = "the answer" if claim.negated else "the source"
        return v(CONTRADICTED, f"opposite meaning: only {side} says not", **evidence)
    # 4. scope
    if claim.quantifier == "universal" and best.quantifier == "limited":
        return v(CONTRADICTED, f"overgeneralises: the answer says '{claim.quantifier_word}', "
                               f"the source says '{best.quantifier_word}'", **evidence)
    # 4b. days: "on Saturdays" / "24/7" when the source only covers weekdays
    if claim.days and best.days and claim.days - best.days:
        extra = sorted(claim.days - best.days, key=["mon", "tue", "wed", "thu", "fri", "sat", "sun"].index)
        return v(CONTRADICTED, f"the source only covers {_day_label(best.days)}, not {', '.join(extra)}", **evidence)
    # 4c. cost: the answer names a price where the source says it is free
    if "fre" not in claim.concepts and "fre" in best.concepts and \
            any(q.kind == "money" and q.op is None for q in claim.quantities):
        return v(CONTRADICTED, "the answer names a price, but the source says it is free", **evidence)
    # 5. numbers
    contradictions, unverified = _compare_quantities(claim, best)
    if contradictions:
        return v(CONTRADICTED, "different figure: " + "; ".join(contradictions), **evidence)
    if unverified:
        return v(PARTIAL, f"the source gives no figure for {', '.join(repr(u) for u in unverified)}", **evidence)
    # 6. coverage
    if cov >= SUPPORT_AT:
        extra = f" (extra words: {', '.join(missing)})" if missing else ""
        return v(SUPPORTED, "matches the source" + extra, **evidence)
    return v(PARTIAL, f"the main point matches, but the source doesn't mention: {', '.join(missing)}", **evidence)


def check(reference, answer: str, required: list | None = None,
          cfg: Config = FULL, gate: str = "strict") -> dict:
    """Check every claim in `answer` against `reference`.

    reference: a string, a list of (name, text) pairs / Documents, or a Reference.

    required: facts the answer must contain; any it does not support are listed
              under "missing_required".
    gate:     "strict"  - pass only if every claim is supported
              "lenient" - pass unless something is contradicted
    """
    ref = as_reference(reference, cfg)
    claims = [analyse(t, cfg, s, e) for t, s, e in split_claims(answer)]
    results = [r for r in (check_claim(c, ref) for c in claims) if r]
    return build_report(results, claims, required, cfg, gate)


def as_reference(reference, cfg: Config = FULL) -> Reference:
    if isinstance(reference, Reference):
        return reference
    if isinstance(reference, str):
        return Reference.from_text(reference, cfg)
    return Reference.from_documents(reference, cfg)


def build_report(results: list, claims: list, required: list | None = None,
                 cfg: Config = FULL, gate: str = "strict") -> dict:

    missing = []
    if required:
        answer_ref = Reference(claims, cfg)
        for fact in required:
            r = check_claim(analyse(fact, cfg), answer_ref)
            if r is None or r.verdict != SUPPORTED:
                missing.append(fact)

    counts = Counter(r.verdict for r in results)
    if not results:
        overall = "empty"
    elif counts[CONTRADICTED]:
        overall = "contradicts_reference"
    elif all(r.off_topic for r in results):
        overall = "off_topic"
    elif counts[SUPPORTED] == len(results):
        overall = "grounded"
    else:
        overall = "not_fully_grounded"

    def n(k, one, many):
        return f"{k} {one if k == 1 else many}"

    reasons = []
    if counts[CONTRADICTED]:
        reasons.append(n(counts[CONTRADICTED], "claim contradicts the sources", "claims contradict the sources"))
    if gate == "strict" and (counts[UNSUPPORTED] or counts[PARTIAL]):
        reasons.append(n(counts[UNSUPPORTED] + counts[PARTIAL], "claim is not fully supported", "claims are not fully supported"))
    if missing:
        reasons.append(n(len(missing), "required fact is missing", "required facts are missing"))
    if not results:
        reasons.append("no checkable claims")

    return {
        "overall": overall,
        "gate": {"policy": gate, "pass": not reasons, "reasons": reasons},
        "counts": {k: counts.get(k, 0) for k in VERDICTS},
        "claims": [asdict(r) for r in results],
        "missing_required": missing,
    }


def worst_verdict(report: dict) -> str:
    if not report["claims"]:
        return UNSUPPORTED
    return max((c["verdict"] for c in report["claims"]), key=SEVERITY.get)
