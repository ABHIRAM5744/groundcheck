"""Score the checker on a hand-labelled set and measure what each step is worth.

Two views of the same predictions:
  4-way      supported / partially_supported / unsupported / contradicted
  binary     "is something wrong with this claim?" (anything not supported).
             This is the question a pass/fail gate answers, so its recall
             (hallucinations caught) and precision (false alarms avoided)
             matter most.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from .text import FULL, Config
from .verify import SUPPORTED, VERDICTS, check, worst_verdict

DATA = Path(__file__).resolve().parent.parent / "data"

ABLATIONS = {
    "full": FULL,
    "- synonyms": replace(FULL, synonyms=False),
    "- units": replace(FULL, units=False),
    "- comparators": replace(FULL, comparators=False),
    "- quantifiers": replace(FULL, quantifiers=False),
    "- windows": replace(FULL, windows=False),
    "baseline (words only)": Config.baseline(),
}


def load(path: Path | None = None):
    path = path or DATA / "labelled.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    reference = (path.parent / data["reference_file"]).read_text(encoding="utf-8")
    return reference, data["items"]


def predict(reference: str, items: list, cfg: Config = FULL) -> list:
    return [worst_verdict(check(reference, it["claim"], cfg=cfg)) for it in items]


def _prf(tp: int, fp: int, fn: int):
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def metrics(gold: list, pred: list) -> dict:
    n = len(gold)
    per_class = {}
    for c in VERDICTS:
        tp = sum(g == c and p == c for g, p in zip(gold, pred))
        fp = sum(g != c and p == c for g, p in zip(gold, pred))
        fn = sum(g == c and p != c for g, p in zip(gold, pred))
        per_class[c] = dict(zip(("precision", "recall", "f1"), _prf(tp, fp, fn)), support=tp + fn)
    present = [c for c in VERDICTS if per_class[c]["support"]]
    bg = [g != SUPPORTED for g in gold]
    bp = [p != SUPPORTED for p in pred]
    bp_, br, bf = _prf(sum(g and p for g, p in zip(bg, bp)),
                       sum(p and not g for g, p in zip(bg, bp)),
                       sum(g and not p for g, p in zip(bg, bp)))
    return {
        "n": n,
        "accuracy": sum(g == p for g, p in zip(gold, pred)) / n if n else 0.0,
        "macro_f1": sum(per_class[c]["f1"] for c in present) / len(present) if present else 0.0,
        "per_class": per_class,
        "binary": {"precision": bp_, "recall": br, "f1": bf},
        "confusion": {g: {p: sum(a == g and b == p for a, b in zip(gold, pred)) for p in VERDICTS}
                      for g in VERDICTS},
    }


def evaluate(split: str = "all", path: Path | None = None) -> dict:
    reference, items = load(path)
    items = [it for it in items if split == "all" or it["split"] == split]
    gold = [it["label"] for it in items]
    out = {"split": split, "ablation": {}}
    for name, cfg in ABLATIONS.items():
        pred = predict(reference, items, cfg)
        out["ablation"][name] = metrics(gold, pred)
        if name == "full":
            out["full"] = out["ablation"][name]
            out["errors"] = [dict(id=it["id"], claim=it["claim"], gold=g, predicted=p, category=it["category"])
                             for it, g, p in zip(items, gold, pred) if g != p]
    return out


SHORT = {"supported": "sup", "partially_supported": "part", "unsupported": "unsup", "contradicted": "contra"}


def render(result: dict) -> str:
    full = result["full"]
    lines = [f"Split: {result['split']}  ({full['n']} claims)", "",
             f"{'config':<24}{'accuracy':>9}{'macro-F1':>10}{'catch rate':>12}{'precision':>11}",
             "-" * 66]
    for name, m in result["ablation"].items():
        b = m["binary"]
        lines.append(f"{name:<24}{m['accuracy']:>9.0%}{m['macro_f1']:>10.2f}{b['recall']:>12.0%}{b['precision']:>11.0%}")
    lines += ["", "catch rate = share of wrong claims flagged (binary recall); "
                  "precision = share of flags that were right", "",
              "Confusion matrix (rows = gold, columns = predicted):",
              " " * 8 + "".join(f"{SHORT[c]:>8}" for c in VERDICTS)]
    for g in VERDICTS:
        lines.append(f"{SHORT[g]:<8}" + "".join(f"{full['confusion'][g][p]:>8}" for p in VERDICTS))
    if result["errors"]:
        lines += ["", "Errors:"]
        for e in result["errors"]:
            lines.append(f"  {e['id']} [{e['category']}] gold={e['gold']} got={e['predicted']}: {e['claim']}")
    return "\n".join(lines)


_QUALITY_CACHE: dict = {}


def quality() -> dict:
    """Compact quality report for the web app (computed once per process)."""
    if not _QUALITY_CACHE:
        from . import stress
        out = {}
        for split in ("test", "dev"):
            r = evaluate(split)
            out[split] = {"n": r["full"]["n"], "full": r["full"],
                          "ablation": {k: {"accuracy": m["accuracy"], "macro_f1": m["macro_f1"],
                                           "recall": m["binary"]["recall"], "precision": m["binary"]["precision"]}
                                       for k, m in r["ablation"].items()},
                          "errors": r["errors"]}
        s = stress.run()
        out["stress"] = {"seeds": s["seeds"], "caught": s["caught"], "tried": s["tried"],
                         "per_type": {k: {"caught": c, "tried": t} for k, (c, t) in s["per_type"].items()},
                         "false_alarms": s["false_alarms"], "missed": [{"mutation": n, "text": m} for n, m in s["missed"]]}
        _QUALITY_CACHE.update(out)
    return _QUALITY_CACHE
