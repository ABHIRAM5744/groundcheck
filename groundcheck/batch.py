"""Check many answers at once (e.g. a day of support-bot replies exported to CSV).

Input files:
  .csv / .tsv   one row per answer; the answer column is the first of
                answer / response / reply / output / text / message / content
                (otherwise the last column); an id / ticket / conversation column is kept
  .jsonl        one JSON object (or string) per line, same field names
  .json         a list of objects or strings
  .txt          answers separated by blank lines
"""
from __future__ import annotations

import csv
import io
import json
import time
from collections import Counter

from .verify import as_reference, check

ANSWER_KEYS = ("answer", "response", "reply", "output", "text", "message", "content", "bot_reply")
ID_KEYS = ("id", "ticket", "ticket_id", "conversation", "conversation_id", "case", "case_id")
MAX_ITEMS = 5000


class BatchError(ValueError):
    pass


def _pick(obj: dict, keys) -> str | None:
    low = {str(k).strip().lower(): k for k in obj}
    for k in keys:
        if k in low:
            return low[k]
    return None


def _from_objects(objs: list) -> list:
    items = []
    for n, o in enumerate(objs, 1):
        if isinstance(o, str):
            items.append({"id": str(n), "answer": o})
        elif isinstance(o, dict):
            ak = _pick(o, ANSWER_KEYS)
            if ak is None:
                raise BatchError(f"item {n} has no answer field (use one of: {', '.join(ANSWER_KEYS)})")
            ik = _pick(o, ID_KEYS)
            items.append({"id": str(o[ik]) if ik else str(n), "answer": str(o[ak] or "")})
    return items


def parse_items(name: str, data: bytes) -> list:
    text = data.decode("utf-8-sig", "replace")
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else "txt"
    if ext in ("csv", "tsv"):
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel_tab if ext == "tsv" else csv.excel
        rows = list(csv.DictReader(io.StringIO(text), dialect=dialect))
        if not rows:
            raise BatchError(f"{name}: no rows found")
        ak = _pick(rows[0], ANSWER_KEYS) or list(rows[0])[-1]
        ik = _pick(rows[0], ID_KEYS)
        items = [{"id": str(r[ik]) if ik else str(n), "answer": r[ak] or ""} for n, r in enumerate(rows, 1)]
    elif ext == "jsonl":
        try:
            items = _from_objects([json.loads(l) for l in text.splitlines() if l.strip()])
        except json.JSONDecodeError as exc:
            raise BatchError(f"{name}: invalid JSON line: {exc}") from exc
    elif ext == "json":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise BatchError(f"{name}: invalid JSON: {exc}") from exc
        items = _from_objects(obj if isinstance(obj, list) else obj.get("items", []))
    else:
        items = [{"id": str(n), "answer": b.strip()}
                 for n, b in enumerate((b for b in text.replace("\r\n", "\n").split("\n\n") if b.strip()), 1)]
    items = [i for i in items if i["answer"].strip()]
    if not items:
        raise BatchError(f"{name}: no answers found")
    if len(items) > MAX_ITEMS:
        raise BatchError(f"{name}: {len(items)} answers; the limit is {MAX_ITEMS} per batch")
    return items


def run_batch(reference, items: list, required=None, gate: str = "strict") -> dict:
    t0 = time.perf_counter()
    ref = as_reference(reference)                 # index the documents once
    results, verdicts, hot = [], Counter(), Counter()
    for it in items:
        r = check(ref, it["answer"], required, gate=gate)
        verdicts.update(r["counts"])
        for c in r["claims"]:
            if c["verdict"] == "contradicted" and c.get("evidence"):
                hot[(c["evidence"], c.get("evidence_source") or "")] += 1
        results.append({"id": it["id"], "answer": it["answer"], "pass": r["gate"]["pass"],
                        "overall": r["overall"], "counts": r["counts"], "reasons": r["gate"]["reasons"],
                        "claims": r["claims"], "missing_required": r["missing_required"]})
    ms = (time.perf_counter() - t0) * 1000
    passed = sum(r["pass"] for r in results)
    return {
        "summary": {"answers": len(results), "passed": passed, "failed": len(results) - passed,
                    "pass_rate": passed / len(results) if results else None, "verdicts": dict(verdicts),
                    "ms": round(ms, 1), "ms_per_answer": round(ms / len(results), 2) if results else None,
                    "most_contradicted": [{"evidence": e, "source": s, "count": n} for (e, s), n in hot.most_common(5)]},
        "results": results,
    }
