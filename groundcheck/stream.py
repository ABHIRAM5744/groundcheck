"""Real-time checking: feed text as it arrives, get a verdict the moment each
claim is complete.

Use it for an LLM answer streaming token by token, or a live call transcript.
A claim counts as complete when the text after it shows the sentence has ended
(". " / "! " / "? " / a new line) or a ", and" / ", but" clause break follows.
The final, unterminated piece is checked when `finish()` is called.

    checker = StreamingChecker(reference)
    for chunk in incoming:
        for event in checker.feed(chunk):
            ...            # {"type": "verdict", "verdict": "contradicted", ...}
    events = checker.finish()   # last claim + {"type": "summary", ...report}

The verdicts are identical to `check()` on the full text (tested).
"""
from __future__ import annotations

import re
import time
from dataclasses import asdict

from .text import FULL, SPEAKER, Config, analyse, split_claims
from .verify import as_reference, build_report, check_claim

_ENDED = re.compile(r"(?:[.!?][\"')\]]*\s+|\n\s*)$")


class StreamingChecker:
    def __init__(self, reference, required=None, cfg: Config = FULL, gate: str = "strict",
                 speakers=None):
        """speakers: only check lines from these speakers in a labelled transcript
        ("Agent: ..."), e.g. {"agent"}. Lines from anyone else are skipped."""
        t0 = time.perf_counter()
        self.speakers = {x.strip().lower() for x in speakers} if speakers else None
        self.ref = as_reference(reference, cfg)
        self.cfg, self.gate, self.required = cfg, gate, required or []
        self.buffer = ""
        self.cursor = 0            # buffer offset up to which claims have been checked
        self.claims, self.results = [], []
        self.finished = False
        self.index_ms = round((time.perf_counter() - t0) * 1000, 2)

    # ------------------------------------------------------------ public

    def feed(self, chunk: str) -> list:
        if self.finished:
            raise RuntimeError("checker already finished")
        self.buffer += chunk
        return self._drain(final=False)

    def finish(self) -> list:
        if self.finished:
            return []
        events = self._drain(final=True)
        self.finished = True
        report = build_report(self.results, self.claims, self.required, self.cfg, self.gate)
        events.append({"type": "summary", **report})
        return events

    @property
    def report(self) -> dict:
        return build_report(self.results, self.claims, self.required, self.cfg, self.gate)

    # ------------------------------------------------------------ internals

    def _drain(self, final: bool) -> list:
        pending = self.buffer[self.cursor:]
        pieces = split_claims(pending)
        if not pieces:
            return []
        if not final and not _ENDED.search(pending):
            pieces = pieces[:-1]                   # last piece may still be growing
        events = []
        for text, start, end in pieces:
            events.extend(self._check(text, self.cursor + start, self.cursor + end))
        if pieces:
            self.cursor += pieces[-1][2]
        return events

    def speaker_at(self, offset: int):
        line_start = self.buffer.rfind("\n", 0, offset) + 1
        m = SPEAKER.match(self.buffer[line_start:line_start + 60])
        return m.group(1).strip() if m else None

    def _check(self, text: str, start: int, end: int) -> list:
        speaker = self.speaker_at(start)
        if self.speakers is not None and (speaker or "").lower() not in self.speakers:
            return [{"type": "skipped", "claim": text, "start": start, "end": end, "speaker": speaker,
                     "reason": f"not checked: spoken by {speaker or 'unknown speaker'}", "ms": 0}]
        t0 = time.perf_counter()
        claim = analyse(text, self.cfg, start, end)
        parsed = {
            "type": "parsed", "claim": text, "start": start, "end": end, "speaker": speaker,
            "concepts": sorted(claim.concepts),
            "numbers": [q.describe() for q in claim.quantities],
            "negated": claim.negated, "quantifier": claim.quantifier_word,
        }
        result = check_claim(claim, self.ref)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        if result is None:
            return [parsed, {"type": "skipped", "claim": text, "start": start, "end": end,
                             "reason": "greeting or no checkable content", "ms": ms}]
        self.claims.append(claim)
        self.results.append(result)
        return [parsed, {"type": "verdict", **asdict(result), "speaker": speaker, "ms": ms}]


def tokens(text: str):
    """Split text into word-sized chunks (with their trailing space), like an LLM stream."""
    return re.findall(r"\S+\s*|\s+", text)
