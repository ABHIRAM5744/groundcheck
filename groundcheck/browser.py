"""The web app's API, answered inside the browser (for the live demo on GitHub Pages).

site/backend.js runs this module with Pyodide (Python compiled to WebAssembly) and routes the
app's /api/* requests here instead of to a server. It is the same checker as `serve`; only the
storage differs: documents and history live in the visitor's browser (localStorage), so nothing
is ever uploaded anywhere.
"""
from __future__ import annotations

import base64
import json
import secrets
import time
from collections import Counter
from pathlib import Path

from . import __version__
from .batch import BatchError, parse_items, run_batch
from .loaders import Document, LoadError, _tidy, load_bytes, safe_name
from .stream import StreamingChecker, tokens
from .verify import check

DATA = Path(__file__).resolve().parent.parent / "data"
MAX_ANSWER = 200_000

_state = {"documents": [], "checks": []}
_streams: dict = {}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------ persistence (JS saves this blob)

def export_state() -> str:
    return json.dumps(_state)


def import_state(blob: str | None) -> None:
    try:
        data = json.loads(blob) if blob else None
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("documents"), list):
        _state["documents"] = data["documents"]
        _state["checks"] = data.get("checks", [])[-300:]
    if not _state["documents"]:
        text = (DATA / "policy.txt").read_text(encoding="utf-8")
        _add(Document("policy.txt", text, "txt"), len(text.encode()))


def _add(doc, size: int) -> dict:
    row = {"id": secrets.token_hex(6), "name": doc.name, "kind": doc.kind, "words": doc.words, "pages": doc.pages,
           "warning": getattr(doc, "warning", None), "size": size, "added": time.time(), "text": doc.text}
    _state["documents"].append(row)
    return {k: v for k, v in row.items() if k != "text"}


def _meta(d: dict) -> dict:
    return {k: v for k, v in d.items() if k != "text"}


def _sources(body: dict) -> list:
    ids = body.get("document_ids") or []
    if ids:
        found = {d["id"]: d for d in _state["documents"]}
        missing = [i for i in ids if i not in found]
        if missing:
            raise ApiError(404, f"unknown document id(s): {', '.join(missing)}")
        return [(found[i]["name"], found[i]["text"]) for i in ids]
    if str(body.get("reference") or "").strip():
        return [("reference", str(body["reference"]))]
    raise ApiError(400, "add at least one source document")


def _options(body: dict):
    required = [str(r)[:2000] for r in body.get("required") or [] if str(r).strip()][:50]
    gate = body.get("gate", "strict")
    if gate not in ("strict", "lenient"):
        raise ApiError(400, "gate must be 'strict' or 'lenient'")
    sp = body.get("speakers")
    if isinstance(sp, str):
        sp = [x for x in sp.replace(",", " ").split() if x]
    return required, gate, ([str(x)[:40] for x in sp][:50] if sp else None)


def _answer(body: dict) -> str:
    answer = str(body.get("answer", ""))
    if len(answer) > MAX_ANSWER:
        raise ApiError(413, f"the answer is longer than {MAX_ANSWER:,} characters")
    return answer


def _save_check(mode: str, sources: list, answer: str, report: dict) -> str:
    cid = secrets.token_hex(6)
    _state["checks"].append({"id": cid, "ts": time.time(), "mode": mode, "sources": [n for n, _ in sources],
                             "answer": answer, "passed": report["gate"]["pass"], "overall": report["overall"],
                             "counts": report["counts"], "report": report, "ms": report.get("ms")})
    _state["checks"] = _state["checks"][-300:]
    return cid


# ------------------------------------------------------------ endpoints

def health(_q, _b):
    return {"ok": True, "auth": False, "version": __version__, "signed_in": True, "tls": True, "browser": True}


def sample(_q, _b):
    return {"answer": (DATA / "sample_answer.txt").read_text(encoding="utf-8"),
            "required": ["Items must be unused and in their original packaging."],
            "transcript": (DATA / "sample_transcript.txt").read_text(encoding="utf-8"),
            "batch_csv": (DATA / "sample_batch.csv").read_text(encoding="utf-8")}


def documents(_q, _b):
    return {"documents": [_meta(d) for d in _state["documents"]]}


def add_documents(_q, body):
    out = []
    if body.get("text") is not None:
        text = _tidy(str(body["text"]))
        if not text:
            raise ApiError(400, "the pasted text is empty")
        out.append(_add(Document(safe_name(str(body.get("name") or "Pasted text")), text, "text"), len(text)))
    for f in (body.get("files") or [])[:50]:
        name = safe_name(str(f.get("name") or "file"))
        try:
            raw = base64.b64decode(str(f.get("data") or ""))
            out.append(_add(load_bytes(name, raw), len(raw)))
        except (LoadError, ValueError) as exc:
            out.append({"name": name, "error": str(exc)})
    return {"documents": out}


def document(_q, _b, doc_id):
    for d in _state["documents"]:
        if d["id"] == doc_id:
            return d
    raise ApiError(404, "document not found")


def delete_document(_q, _b, doc_id):
    before = len(_state["documents"])
    _state["documents"] = [d for d in _state["documents"] if d["id"] != doc_id]
    if len(_state["documents"]) == before:
        raise ApiError(404, "document not found")
    return {"deleted": doc_id}


def run_check(_q, body):
    sources = _sources(body)
    required, gate, speakers = _options(body)
    answer = _answer(body)
    t0 = time.perf_counter()
    if speakers:
        c = StreamingChecker(sources, required, gate=gate, speakers=speakers)
        events = c.feed(answer) + c.finish()
        report = {k: v for k, v in events[-1].items() if k != "type"}
        report["skipped"] = [e for e in events if e["type"] == "skipped"]
    else:
        report = check(sources, answer, required, gate=gate)
    report["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    if body.get("save") and report["claims"]:
        report["history_id"] = _save_check("check", sources, answer, report)
    return report


def stream_start(_q, body):
    """Begin a replayed stream; JS paces the tokens and calls stream_feed / stream_finish."""
    sources = _sources(body)
    required, gate, speakers = _options(body)
    answer = _answer(body)
    c = StreamingChecker(sources, required, gate=gate, speakers=speakers)
    sid = secrets.token_hex(6)
    _streams[sid] = {"checker": c, "sources": sources, "answer": answer, "save": body.get("save", True)}
    return {"id": sid, "tokens": tokens(answer),
            "ready": {"sentences": len(c.ref.units), "documents": [n for n, _ in sources], "index_ms": c.index_ms}}


def stream_feed(sid: str, text: str) -> list:
    return _streams[sid]["checker"].feed(text)


def stream_finish(sid: str) -> list:
    s = _streams.pop(sid)
    events = s["checker"].finish()
    summary = events[-1]
    if s["save"] and summary["claims"]:
        summary["history_id"] = _save_check("stream", s["sources"], s["answer"],
                                            {k: v for k, v in summary.items() if k != "type"})
    return events


def stream_cancel(sid: str) -> None:
    _streams.pop(sid, None)


def batch(_q, body):
    sources = _sources(body)
    required, gate, _ = _options(body)
    try:
        if body.get("file"):
            f = body["file"]
            items = parse_items(str(f.get("name") or "batch.txt"), base64.b64decode(str(f.get("data") or "")))
        else:
            items = [{"id": str(i.get("id") or n), "answer": str(i.get("answer") or "")}
                     for n, i in enumerate(body.get("items") or [], 1) if str(i.get("answer") or "").strip()]
            if not items:
                raise BatchError("no answers to check")
    except (BatchError, ValueError) as exc:
        raise ApiError(400, str(exc)) from exc
    result = run_batch(sources, items, required, gate)
    result["sources"] = [n for n, _ in sources]
    return result


def history(q, _b):
    items = list(reversed(_state["checks"]))
    text = (q.get("q") or "").lower()
    if text:
        items = [c for c in items if text in c["answer"].lower() or text in " ".join(c["sources"]).lower()]
    if q.get("outcome") in ("pass", "fail"):
        items = [c for c in items if c["passed"] == (q["outcome"] == "pass")]
    lim, off = min(int(q.get("limit", 50)), 500), int(q.get("offset", 0))
    return {"total": len(items), "items": [{k: v for k, v in c.items() if k != "report"} for c in items[off:off + lim]]}


def history_item(_q, _b, cid):
    for c in _state["checks"]:
        if c["id"] == cid:
            return c
    raise ApiError(404, "check not found")


def delete_history_item(_q, _b, cid):
    before = len(_state["checks"])
    _state["checks"] = [c for c in _state["checks"] if c["id"] != cid]
    if len(_state["checks"]) == before:
        raise ApiError(404, "check not found")
    return {"deleted": cid}


def clear_history(_q, _b):
    n = len(_state["checks"])
    _state["checks"] = []
    return {"deleted": n}


def stats(_q, _b, days: int = 14):
    rows = _state["checks"]
    verdicts, hot, per_day, claims = Counter(), Counter(), {}, 0
    for r in rows:
        verdicts.update(r["counts"])
        claims += sum(r["counts"].values())
        day = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
        d = per_day.setdefault(day, {"day": day, "pass": 0, "fail": 0})
        d["pass" if r["passed"] else "fail"] += 1
        for c in r["report"].get("claims", []):
            if c["verdict"] == "contradicted" and c.get("evidence"):
                hot[(c["evidence"], c.get("evidence_source") or "")] += 1
    now = time.time()
    series = [per_day.get(time.strftime("%Y-%m-%d", time.localtime(now - k * 86400)),
                          {"day": time.strftime("%Y-%m-%d", time.localtime(now - k * 86400)), "pass": 0, "fail": 0})
              for k in range(days - 1, -1, -1)]
    passed = sum(1 for r in rows if r["passed"])
    return {"checks": len(rows), "passed": passed, "failed": len(rows) - passed,
            "pass_rate": passed / len(rows) if rows else None, "claims": claims,
            "verdicts": {k: verdicts.get(k, 0) for k in ("supported", "partially_supported", "unsupported", "contradicted")},
            "per_day": series,
            "most_contradicted": [{"evidence": e, "source": s, "count": n} for (e, s), n in hot.most_common(6)],
            "documents": len(_state["documents"])}


def quality(_q, _b):
    from .evaluate import quality as q
    return q()


ROUTES = [
    ("GET", "/api/health", health), ("GET", "/api/sample", sample),
    ("GET", "/api/documents", documents), ("POST", "/api/documents", add_documents),
    ("GET", "/api/documents/{id}", document), ("DELETE", "/api/documents/{id}", delete_document),
    ("POST", "/api/check", run_check), ("POST", "/api/batch", batch),
    ("GET", "/api/history", history), ("DELETE", "/api/history", clear_history),
    ("GET", "/api/history/{id}", history_item), ("DELETE", "/api/history/{id}", delete_history_item),
    ("GET", "/api/stats", stats), ("GET", "/api/quality", quality),
]


def handle(method: str, path: str, query_json: str, body_json: str) -> str:
    """Entry point for JS: returns JSON {"status": int, "body": ...}."""
    query = json.loads(query_json or "{}")
    try:
        body = json.loads(body_json) if body_json else {}
    except ValueError:
        return json.dumps({"status": 400, "body": {"error": "invalid JSON"}})
    parts = path.strip("/").split("/")
    try:
        for verb, pattern, fn in ROUTES:
            pp = pattern.strip("/").split("/")
            if verb != method or len(pp) != len(parts):
                continue
            args = []
            if all(a == b or (a == "{id}" and b and args.append(b) is None) for a, b in zip(pp, parts)):
                return json.dumps({"status": 200, "body": fn(query, body, *args)})
        raise ApiError(404, "not found")
    except ApiError as exc:
        return json.dumps({"status": exc.status, "body": {"error": str(exc)}})
    except (KeyError, ValueError, TypeError) as exc:
        return json.dumps({"status": 400, "body": {"error": f"bad request: {str(exc)[:200]}"}})
