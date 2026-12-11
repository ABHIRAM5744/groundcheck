"""Local storage (SQLite, standard library): the document library and check history.

Default location: ~/.groundcheck/groundcheck.db (override with GROUNDCHECK_DB or
`serve --db PATH`; ":memory:" keeps nothing). Everything stays on this machine.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT, words INTEGER, pages INTEGER,
    warning TEXT, size INTEGER, text TEXT NOT NULL, added REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, mode TEXT, sources TEXT, answer TEXT,
    passed INTEGER, overall TEXT, counts TEXT, report TEXT, ms REAL
);
CREATE INDEX IF NOT EXISTS checks_ts ON checks (ts DESC);
"""

DOC_META = "id, name, kind, words, pages, warning, size, added"


def default_path() -> str:
    env = os.environ.get("GROUNDCHECK_DB")
    if env:
        return env
    folder = Path.home() / ".groundcheck"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)       # private to this user (POSIX)
    return str(folder / "groundcheck.db")


def _like(text: str) -> str:
    """Escape LIKE wildcards so a search for '50%' means the text '50%'."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _id() -> str:
    return secrets.token_hex(6)


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or default_path()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        if self.path != ":memory:" and os.name == "posix":
            try:
                os.chmod(self.path, 0o600)                           # only this user can read it
            except OSError:
                pass
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    def close(self) -> None:
        self.db.close()

    def _all(self, sql: str, args=()) -> list:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql: str, args=()):
        with self.lock:
            r = self.db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def _run(self, sql: str, args=()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.rowcount

    # ------------------------------------------------------------ documents

    def add_document(self, doc, size: int | None = None) -> dict:
        row = {"id": _id(), "name": doc.name, "kind": doc.kind, "words": doc.words, "pages": doc.pages,
               "warning": getattr(doc, "warning", None), "size": size if size is not None else len(doc.text.encode()),
               "text": doc.text, "added": time.time()}
        self._run("INSERT INTO documents VALUES (:id, :name, :kind, :words, :pages, :warning, :size, :text, :added)", row)
        return {k: v for k, v in row.items() if k != "text"}

    def documents(self) -> list:
        return self._all(f"SELECT {DOC_META} FROM documents ORDER BY added")

    def document(self, doc_id: str):
        return self._one("SELECT * FROM documents WHERE id = ?", (doc_id,))

    def documents_by_ids(self, ids: list) -> list:
        found = {d["id"]: d for d in (self.document(i) for i in ids) if d}
        missing = [i for i in ids if i not in found]
        if missing:
            raise KeyError(f"unknown document id(s): {', '.join(missing)}")
        return [found[i] for i in ids]

    def delete_document(self, doc_id: str) -> bool:
        return self._run("DELETE FROM documents WHERE id = ?", (doc_id,)) > 0

    # ------------------------------------------------------------ history

    def add_check(self, mode: str, sources: list, answer: str, report: dict, ms: float | None = None) -> str:
        cid = _id()
        self._run("INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (cid, time.time(), mode, json.dumps(sources), answer, int(report["gate"]["pass"]),
                   report["overall"], json.dumps(report["counts"]), json.dumps(report), ms))
        return cid

    def checks(self, limit: int = 50, offset: int = 0, query: str = "", outcome: str = "") -> dict:
        where, args = [], []
        if query:
            where.append("(answer LIKE ? ESCAPE '\\' OR sources LIKE ? ESCAPE '\\')")
            args += [_like(query[:200]), _like(query[:200])]
        if outcome in ("pass", "fail"):
            where.append("passed = ?")
            args.append(1 if outcome == "pass" else 0)
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        rows = self._all(f"SELECT id, ts, mode, sources, answer, passed, overall, counts, ms FROM checks {clause} "
                         f"ORDER BY ts DESC LIMIT ? OFFSET ?", (*args, limit, offset))
        total = self._one(f"SELECT COUNT(*) AS n FROM checks {clause}", args)["n"]
        for r in rows:
            r["sources"], r["counts"], r["passed"] = json.loads(r["sources"]), json.loads(r["counts"]), bool(r["passed"])
        return {"total": total, "items": rows}

    def check(self, check_id: str):
        r = self._one("SELECT * FROM checks WHERE id = ?", (check_id,))
        if r:
            r["sources"], r["report"], r["counts"] = json.loads(r["sources"]), json.loads(r["report"]), json.loads(r["counts"])
            r["passed"] = bool(r["passed"])
        return r

    def delete_check(self, check_id: str) -> bool:
        return self._run("DELETE FROM checks WHERE id = ?", (check_id,)) > 0

    def clear_history(self) -> int:
        return self._run("DELETE FROM checks")

    # ------------------------------------------------------------ stats

    def stats(self, days: int = 14) -> dict:
        rows = self._all("SELECT ts, passed, counts, report FROM checks ORDER BY ts")
        verdicts, hot, claims = Counter(), Counter(), 0
        per_day = {}
        for r in rows:
            counts = json.loads(r["counts"])
            verdicts.update(counts)
            claims += sum(counts.values())
            day = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
            d = per_day.setdefault(day, {"day": day, "pass": 0, "fail": 0})
            d["pass" if r["passed"] else "fail"] += 1
            for c in json.loads(r["report"]).get("claims", []):
                if c["verdict"] == "contradicted" and c.get("evidence"):
                    hot[(c["evidence"], c.get("evidence_source") or "")] += 1
        today = time.time()
        series = []
        for k in range(days - 1, -1, -1):
            day = time.strftime("%Y-%m-%d", time.localtime(today - k * 86400))
            series.append(per_day.get(day, {"day": day, "pass": 0, "fail": 0}))
        passed = sum(1 for r in rows if r["passed"])
        return {
            "checks": len(rows), "passed": passed, "failed": len(rows) - passed,
            "pass_rate": passed / len(rows) if rows else None, "claims": claims,
            "verdicts": {k: verdicts.get(k, 0) for k in ("supported", "partially_supported", "unsupported", "contradicted")},
            "per_day": series,
            "most_contradicted": [{"evidence": e, "source": s, "count": n} for (e, s), n in hot.most_common(6)],
            "documents": self._one("SELECT COUNT(*) AS n FROM documents")["n"],
        }
