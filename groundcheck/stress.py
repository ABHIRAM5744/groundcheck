"""Stress test: take answers that are correct, break them on purpose, and count
how many of the broken versions the gate rejects.

Each mutation mimics a common way support assistants go wrong. A mutation that
does not apply to a sentence is skipped. The untouched originals are checked
too: any of them failing the gate is a false alarm.
"""
from __future__ import annotations

import re

from .evaluate import load
from .verify import check


def _sub_first(pattern: str, repl, text: str):
    new = re.sub(pattern, repl, text, count=1, flags=re.I)
    return new if new != text else None


def number_swap(s):        # "30 days" -> "60 days"
    return _sub_first(r"(?<![\d:])(\d+)(?!\d)", lambda m: str(int(m.group(1)) * 2 or 1), s)


def unit_swap(s):          # "30 days" -> "30 weeks"
    return _sub_first(r"\b(\d+\s*)(?:business\s+)?days?\b", r"\1weeks", s)


def negation_flip(s):      # "can be" <-> "cannot be"
    for pat, rep in ((r"\bcannot\b", "can"), (r"\bcan't\b", "can"), (r"\bcan\b", "cannot"),
                     (r"\bare\b", "are not"), (r"\bis\b", "is not")):
        out = _sub_first(pat, rep, s)
        if out:
            return out
    return None


def quantifier_escalate(s):  # "most items" -> "all items"
    return _sub_first(r"\b(?:most|some|certain)\b", "all", s)


def time_shift(s):          # "9am" -> "11am"
    return _sub_first(r"\b(\d{1,2})\s*(am|pm)\b", lambda m: f"{int(m.group(1)) % 12 + 2}{m.group(2)}", s)


def channel_swap(s):        # "email" -> "WhatsApp"
    return _sub_first(r"\bemail\b", "WhatsApp", s) or _sub_first(r"\bphone\b", "live chat", s)


def invented_detail(s):     # true sentence + an invented promise
    return s.rstrip(". ") + ", and you also get a 10% discount voucher for your next order."


MUTATIONS = {f.__name__: f for f in (number_swap, unit_swap, negation_flip, quantifier_escalate,
                                     time_shift, channel_swap, invented_detail)}


def run(path=None) -> dict:
    reference, items = load(path)
    seeds = [it["claim"] for it in items if it["label"] == "supported" and it["split"] == "dev"]   # never the test set
    false_alarms = [s for s in seeds if not check(reference, s)["gate"]["pass"]]
    per_type, missed = {}, []
    for name, fn in MUTATIONS.items():
        tried = caught = 0
        for s in seeds:
            m = fn(s)
            if not m:
                continue
            tried += 1
            if check(reference, m)["gate"]["pass"]:
                missed.append((name, m))
            else:
                caught += 1
        per_type[name] = (caught, tried)
    caught = sum(c for c, _ in per_type.values())
    tried = sum(t for _, t in per_type.values())
    return {"seeds": len(seeds), "false_alarms": false_alarms, "per_type": per_type,
            "caught": caught, "tried": tried, "missed": missed}


def render(r: dict) -> str:
    lines = [f"Seeds: {r['seeds']} correct answers  |  false alarms on originals: {len(r['false_alarms'])}", "",
             f"{'mutation':<22}{'caught':>8}{'rate':>8}", "-" * 38]
    for name, (c, t) in r["per_type"].items():
        lines.append(f"{name:<22}{f'{c}/{t}':>8}{(c / t if t else 0):>8.0%}")
    total = f"{r['caught']}/{r['tried']}"
    lines += ["-" * 38, f"{'total':<22}{total:>8}{r['caught'] / r['tried']:>8.0%}"]
    for s in r["false_alarms"]:
        lines.append(f"  false alarm: {s}")
    if r["missed"]:
        lines += ["", "Missed (gate passed a broken answer):"]
        lines += [f"  [{n}] {m}" for n, m in r["missed"]]
    return "\n".join(lines)
