"""GroundCheck web app and JSON API (standard library only; nothing leaves this machine).

Documents (the library, stored in SQLite)
  GET    /api/documents                       list
  POST   /api/documents   {"files": [{"name", "data": base64}]} | {"name", "text"}   add
  GET    /api/documents/<id>                  one, with text
  DELETE /api/documents/<id>
  POST   /api/extract     {"files": [...]}    read files without saving them

Checking. Sources are "document_ids": [...], or "documents": [{"name","text"}], or "reference": str
  POST /api/check     {..sources, "answer", "required", "gate", "speakers", "save"}  -> report
  POST /api/stream    same + "cps"   -> Server-Sent Events: ready, token, parsed, verdict, skipped, summary
  POST /api/batch     {..sources, "items": [{"id","answer"}] | "file": {"name","data"}}  -> results
  POST /api/sessions  {..sources, "required", "gate", "speakers"}  -> {"id"}
  POST /api/sessions/<id>/feed {"text", "final"}  -> events   (live transcripts from another system)
  DELETE /api/sessions/<id>

History and quality
  GET /api/history?limit&offset&q&outcome   GET|DELETE /api/history/<id>   DELETE /api/history
  GET /api/stats      GET /api/quality      GET /api/sample      GET /api/health

Access (only when an access key is required; see security.py)
  POST /api/login {"key"} -> session cookie      POST /api/logout
  API clients may send "Authorization: Bearer <key>" instead.

Every request passes the controls in security.py: host check, rate limit, access key,
same-origin JSON for state changes, size and time limits, and generic error replies.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import secrets
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .batch import BatchError, parse_items, run_batch
from .evaluate import quality
from .loaders import Document, LoadError, _tidy, load_bytes, load_path, safe_name
from .security import (BASE_HEADERS, SESSION_COOKIE, SESSION_TTL, RateLimiter, SecurityConfig, Sessions,
                       audit, check_token, host_allowed, parse_cookies, same_origin)
from .store import Store
from .stream import StreamingChecker, tokens
from .verify import check

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
STATIC_FILES = {p.name: p for p in STATIC.iterdir() if p.is_file() and p.suffix in (".html", ".css", ".js", ".svg", ".png")}
DATA = ROOT.parent / "data"
MAX_BODY = 4_000_000
MAX_UPLOAD_BODY = 80_000_000
LIVE_SESSION_TTL = 30 * 60
MAX_LIVE_SESSIONS = 200
MAX_ANSWER = 200_000          # characters
MAX_ITEMS = 50                # documents per request, required facts, speakers
MAX_STREAM_SECONDS = 600
WORKSPACE_COOKIE = "gc_ws"
PUBLIC_LIMITS = {"documents": 25, "chars": 5_000_000, "history": 200, "batch": 500}
IDLE_WORKSPACE = 24 * 3600            # public servers forget a workspace after a day without use
PUBLIC_PATHS = {"/login", "/login.js", "/app.css", "/api/login", "/api/health", "/favicon.ico"}
COSTS = {"/api/documents": 10, "/api/extract": 10, "/api/batch": 20, "/api/stream": 5, "/api/quality": 5}
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}

_sessions: dict = {}
_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _sweep_sessions() -> None:
    now = time.time()
    with _lock:
        for sid in [k for k, v in _sessions.items() if now - v["seen"] > LIVE_SESSION_TTL]:
            del _sessions[sid]


class Handler(BaseHTTPRequestHandler):
    server_version = "GroundCheck"          # no version numbers in headers
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30                            # seconds a client may take to send a request (slow-loris)

    @property
    def store(self) -> Store:
        return self.server.store

    @property
    def sec(self) -> SecurityConfig:
        return self.server.security

    @property
    def addr(self) -> str:
        if self.sec.behind_proxy and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[0].strip()[:64]
        return self.client_address[0] if self.client_address else "?"

    @property
    def https(self) -> bool:
        if self.sec.behind_proxy:
            return (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"
        return self.sec.tls

    def _workspace(self) -> str:
        """'local' on your own computer; on a public server, a private workspace per visitor (cookie)."""
        self._set_ws = None
        if not self.sec.public:
            return "local"
        ws = parse_cookies(self.headers.get("Cookie")).get(WORKSPACE_COOKIE, "")
        if re.fullmatch(r"[0-9a-f]{32}", ws):
            return ws
        ws = secrets.token_hex(16)
        self._set_ws = ws
        self.store.add_document(load_path(DATA / "policy.txt"), ws=ws)      # every new visitor starts with the sample
        now = time.time()
        if now - getattr(self.server, "last_sweep", 0) > 600:
            self.server.last_sweep = now
            self.store.forget_idle_workspaces(IDLE_WORKSPACE)
        return ws

    # ------------------------------------------------------------ plumbing

    def end_headers(self) -> None:
        for k, v in BASE_HEADERS.items():
            self.send_header(k, v)
        if self.https:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if getattr(self, "_set_ws", None):
            self.send_header("Set-Cookie", f"{WORKSPACE_COOKIE}={self._set_ws}; Path=/; HttpOnly; SameSite=Lax; "
                                           f"Max-Age={30 * 86400}" + ("; Secure" if self.https else ""))
            self._set_ws = None
        super().end_headers()

    def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, obj, headers: dict | None = None) -> None:
        self._send(status, json.dumps(obj).encode(), "application/json", headers)

    def _body(self, limit: int = MAX_BODY) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            self.close_connection = True
            raise ApiError(413, f"request too large (limit {limit // 1_000_000} MB)")
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as exc:
            raise ApiError(400, f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "body must be a JSON object")
        return data

    def log_message(self, fmt, *args) -> None:
        pass

    # ------------------------------------------------------------ security gate

    def _authorized(self) -> bool:
        if not self.sec.auth:
            return True
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and check_token(auth[7:].strip(), self.sec.token):
            return True
        return self.server.sessions.valid(parse_cookies(self.headers.get("Cookie")).get(SESSION_COOKIE))

    def _gate(self, method: str, path: str) -> bool:
        """Run every security control; reply and return False when the request is refused."""
        if path != "/api/health" and not host_allowed(self.sec, self.headers.get("Host")):   # health: for hosting probes
            audit("blocked unknown Host", self.addr, repr(self.headers.get("Host")))
            self._json(421, {"error": "unknown host name"})
            return False
        ok, wait = self.server.limiter.allow(self.addr, COSTS.get(path, 1))
        if not ok:
            audit("rate limited", self.addr, path)
            self._json(429, {"error": "too many requests, slow down"}, {"Retry-After": str(max(1, int(wait)))})
            return False
        if path not in PUBLIC_PATHS and not self._authorized():
            if path.startswith("/api/"):
                self._json(401, {"error": "sign in with the access key"})
            else:
                self._send(303, b"", "text/plain", {"Location": "/login"})
            return False
        if method in ("POST", "DELETE"):
            if not same_origin(self.sec, self.headers, self.https):
                audit("blocked cross-site request", self.addr, f"{method} {path} origin={self.headers.get('Origin')}")
                self._json(403, {"error": "cross-site requests are not allowed"})
                return False
            if method == "POST" and not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json(415, {"error": "send JSON (Content-Type: application/json)"})
                return False
        return True

    def _route(self, method: str) -> None:
        url = urlparse(self.path)
        self.query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        self._set_ws = None
        try:
            if not self._gate(method, url.path):
                return
            self.ws = self._workspace()
            for pattern, verb, fn in ROUTES:
                m = re.fullmatch(pattern, url.path)
                if m and verb == method:
                    return fn(self, *m.groups())
            if method == "GET" and not url.path.startswith("/api/"):
                return self._static(url.path)
            raise ApiError(404, "not found")
        except ApiError as exc:
            self._json(exc.status, {"error": str(exc)})
        except (KeyError, ValueError, TypeError) as exc:
            self._json(400, {"error": f"bad request: {str(exc)[:200]}"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:                                   # never leak internals to the client
            logging.getLogger("groundcheck").exception("unhandled error on %s %s", method, url.path)
            try:
                self._json(500, {"error": "internal error"})
            except OSError:
                pass

    def do_GET(self):
        self._route("GET")

    def do_HEAD(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")

    def do_OPTIONS(self):                       # no CORS: other sites get no permissions, just the allowed methods
        self.send_response(204)
        self.send_header("Allow", "GET, HEAD, POST, DELETE")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _not_allowed(self):
        self._json(405, {"error": f"method {self.command} not allowed"})

    do_PUT = do_PATCH = do_TRACE = do_CONNECT = _not_allowed

    def send_error(self, code, message=None, explain=None):
        """Malformed or unsupported requests get the same safe headers and a plain JSON body."""
        try:
            self.close_connection = True
            self._json(code, {"error": (message or "bad request")[:120]})
        except OSError:
            pass

    def _static(self, path: str) -> None:
        """Serve only files from a fixed list; a path is never looked up on disk (no traversal possible)."""
        name = {"/": "index.html", "": "index.html", "/login": "login.html"}.get(path, path.lstrip("/"))
        target = STATIC_FILES.get(name)
        if target is None:
            if "." in name.rsplit("/", 1)[-1]:
                raise ApiError(404, "not found")
            target = STATIC_FILES["index.html"]                 # client-side route -> app shell
        self._send(200, target.read_bytes(), TYPES.get(target.suffix, "application/octet-stream"))

    # ------------------------------------------------------------ helpers

    def _sources(self, body: dict) -> list:
        ids = body.get("document_ids")
        if ids and len(ids) > MAX_ITEMS:
            raise ApiError(400, f"at most {MAX_ITEMS} documents per request")
        if ids:
            try:
                return [(d["name"], d["text"]) for d in self.store.documents_by_ids([str(i) for i in ids], self.ws)]
            except KeyError as exc:
                raise ApiError(404, str(exc).strip("'\"")) from exc
        docs = body.get("documents")
        if docs and len(docs) > MAX_ITEMS:
            raise ApiError(400, f"at most {MAX_ITEMS} documents per request")
        if docs:
            out = [(str(d.get("name") or f"document {i + 1}"), str(d.get("text") or "")) for i, d in enumerate(docs)]
            out = [(n, t) for n, t in out if t.strip()]
            if out:
                return out
        if str(body.get("reference") or "").strip():
            return [("reference", str(body["reference"]))]
        raise ApiError(400, "add at least one source document")

    @staticmethod
    def _answer(body: dict) -> str:
        answer = str(body.get("answer", ""))
        if len(answer) > MAX_ANSWER:
            raise ApiError(413, f"the answer is longer than {MAX_ANSWER:,} characters")
        return answer

    @staticmethod
    def _options(body: dict):
        required = [str(r)[:2000] for r in body.get("required") or [] if str(r).strip()][:MAX_ITEMS]
        gate = body.get("gate", "strict")
        if gate not in ("strict", "lenient"):
            raise ApiError(400, "gate must be 'strict' or 'lenient'")
        sp = body.get("speakers")
        if isinstance(sp, str):
            sp = [x for x in re.split(r"[,\s]+", sp) if x]
        sp = [str(x)[:40] for x in (sp or [])][:MAX_ITEMS]
        return required, gate, (sp or None)

    @staticmethod
    def _files(body: dict):
        files = body.get("files") or []
        if len(files) > MAX_ITEMS:
            raise ApiError(400, f"at most {MAX_ITEMS} files at once")
        for f in files:
            name = safe_name(str(f.get("name") or "file"))
            try:
                raw = base64.b64decode(str(f.get("data") or ""), validate=False)
                yield name, raw, load_bytes(name, raw), None
            except (LoadError, binascii.Error, ValueError) as exc:
                yield name, b"", None, str(exc)

    # ------------------------------------------------------------ documents

    def get_documents(self):
        self._json(200, {"documents": self.store.documents(self.ws)})

    def _room(self, chars: int) -> None:
        """Public servers: each visitor's workspace has a size limit."""
        if not self.sec.public:
            return
        use = self.store.usage(self.ws)
        if use["documents"] >= PUBLIC_LIMITS["documents"]:
            raise ApiError(413, f"this demo keeps at most {PUBLIC_LIMITS['documents']} documents per visitor; delete some first")
        if use["chars"] + chars > PUBLIC_LIMITS["chars"]:
            raise ApiError(413, "this demo's storage for your documents is full; delete some first")

    def post_documents(self):
        body = self._body(MAX_UPLOAD_BODY)
        out = []
        if body.get("text") is not None:
            text = _tidy(str(body["text"]))
            if not text:
                raise ApiError(400, "the pasted text is empty")
            if len(text) > 5_000_000:
                raise ApiError(413, "the pasted text is too long")
            self._room(len(text))
            out.append(self.store.add_document(Document(safe_name(str(body.get("name") or "Pasted text")), text, "text"),
                                               ws=self.ws))
        for name, raw, doc, err in self._files(body):
            if err:
                out.append({"name": name, "error": err})
                continue
            try:
                self._room(len(doc.text))
                out.append(self.store.add_document(doc, len(raw), ws=self.ws))
            except ApiError as exc:
                out.append({"name": name, "error": str(exc)})
        self._json(201, {"documents": out})

    def get_document(self, doc_id):
        d = self.store.document(doc_id, self.ws)
        if not d:
            raise ApiError(404, "document not found")
        self._json(200, d)

    def delete_document(self, doc_id):
        if not self.store.delete_document(doc_id, self.ws):
            raise ApiError(404, "document not found")
        self._json(200, {"deleted": doc_id})

    def post_extract(self):
        out = []
        for name, _raw, doc, err in self._files(self._body(MAX_UPLOAD_BODY)):
            out.append({"name": name, "error": err} if err else
                       {"name": doc.name, "kind": doc.kind, "pages": doc.pages, "words": doc.words,
                        "warning": doc.warning, "text": doc.text})
        self._json(200, {"files": out})

    # ------------------------------------------------------------ checking

    def post_check(self):
        body = self._body()
        sources = self._sources(body)
        required, gate, speakers = self._options(body)
        answer = self._answer(body)
        t0 = time.perf_counter()
        if speakers:
            checker = StreamingChecker(sources, required, gate=gate, speakers=speakers)
            events = checker.feed(answer) + checker.finish()
            report = {k: v for k, v in events[-1].items() if k != "type"}
            report["skipped"] = [e for e in events if e["type"] == "skipped"]
        else:
            report = check(sources, answer, required, gate=gate)
        report["ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if body.get("save") and report["claims"]:
            report["history_id"] = self.store.add_check("check", [n for n, _ in sources], answer, report, report["ms"],
                                                        ws=self.ws, keep=self._keep)
        self._json(200, report)

    def post_stream(self):
        body = self._body()
        sources = self._sources(body)
        required, gate, speakers = self._options(body)
        answer = self._answer(body)
        cps = max(5.0, min(float(body.get("cps", 60)), 5000.0))
        cps = max(cps, len(answer) / MAX_STREAM_SECONDS)       # a stream never runs longer than 10 minutes
        checker = StreamingChecker(sources, required, gate=gate, speakers=speakers)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        def emit(kind: str, data: dict) -> None:
            self.wfile.write(f"event: {kind}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        emit("ready", {"sentences": len(checker.ref.units), "documents": [n for n, _ in sources],
                       "index_ms": checker.index_ms})
        t0 = time.perf_counter()
        for tok in tokens(answer):
            time.sleep(len(tok) / cps)
            emit("token", {"text": tok, "t": round(time.perf_counter() - t0, 3)})
            for ev in checker.feed(tok):
                emit(ev["type"], {**ev, "t": round(time.perf_counter() - t0, 3)})
        events = checker.finish()
        summary = events[-1]
        if body.get("save", True) and summary["claims"]:
            summary["history_id"] = self.store.add_check(
                "stream", [n for n, _ in sources], answer, {k: v for k, v in summary.items() if k != "type"},
                round((time.perf_counter() - t0) * 1000, 1), ws=self.ws, keep=self._keep)
        for ev in events:
            emit(ev["type"], {**ev, "t": round(time.perf_counter() - t0, 3)})

    @property
    def _keep(self):
        return PUBLIC_LIMITS["history"] if self.sec.public else None

    def post_batch(self):
        body = self._body(MAX_UPLOAD_BODY)
        sources = self._sources(body)
        required, gate, _ = self._options(body)
        try:
            if body.get("file"):
                f = body["file"]
                items = parse_items(str(f.get("name") or "batch.txt"), base64.b64decode(str(f.get("data") or "")))
            else:
                raw_items = body.get("items") or []
                if len(raw_items) > 5000:
                    raise BatchError("at most 5000 answers per batch")
                items = [{"id": str(i.get("id") or n)[:100], "answer": str(i.get("answer") or "")[:MAX_ANSWER]}
                         for n, i in enumerate(raw_items, 1)]
                items = [i for i in items if i["answer"].strip()]
                if not items:
                    raise BatchError("no answers to check")
        except (BatchError, binascii.Error) as exc:
            raise ApiError(400, str(exc)) from exc
        if self.sec.public and len(items) > PUBLIC_LIMITS["batch"]:
            raise ApiError(413, f"this demo checks at most {PUBLIC_LIMITS['batch']} answers per batch")
        result = run_batch(sources, items, required, gate)
        result["sources"] = [n for n, _ in sources]
        self._json(200, result)

    def post_sessions(self):
        _sweep_sessions()
        if len(_sessions) >= MAX_LIVE_SESSIONS:
            raise ApiError(503, "too many live sessions; finish or delete some first")
        body = self._body()
        required, gate, speakers = self._options(body)
        checker = StreamingChecker(self._sources(body), required, gate=gate, speakers=speakers)
        sid = secrets.token_urlsafe(9)
        with _lock:
            _sessions[sid] = {"checker": checker, "seen": time.time(), "lock": threading.Lock()}
        self._json(201, {"id": sid, "sentences": len(checker.ref.units)})

    def post_feed(self, sid):
        body = self._body()
        with _lock:
            s = _sessions.get(sid)
        if not s:
            raise ApiError(404, "unknown or expired session")
        with s["lock"]:
            s["seen"] = time.time()
            checker = s["checker"]
            if checker.finished:
                raise ApiError(409, "session already finished")
            text = str(body.get("text", ""))
            if len(checker.buffer) + len(text) > MAX_ANSWER:
                raise ApiError(413, "this live session is too long")
            events = checker.feed(text)
            if body.get("final"):
                events += checker.finish()
        self._json(200, {"events": events})

    def delete_session(self, sid):
        with _lock:
            existed = _sessions.pop(sid, None) is not None
        if not existed:
            raise ApiError(404, "unknown or expired session")
        self._json(200, {"deleted": sid})

    # ------------------------------------------------------------ history, stats, quality

    def get_history(self):
        q = self.query
        self._json(200, self.store.checks(limit=min(int(q.get("limit", 50)), 500), offset=int(q.get("offset", 0)),
                                          query=q.get("q", ""), outcome=q.get("outcome", ""), ws=self.ws))

    def get_history_item(self, cid):
        r = self.store.check(cid, self.ws)
        if not r:
            raise ApiError(404, "check not found")
        self._json(200, r)

    def delete_history_item(self, cid):
        if not self.store.delete_check(cid, self.ws):
            raise ApiError(404, "check not found")
        self._json(200, {"deleted": cid})

    def delete_history(self):
        self._json(200, {"deleted": self.store.clear_history(self.ws)})

    def get_stats(self):
        self._json(200, self.store.stats(ws=self.ws))

    def get_quality(self):
        self._json(200, quality())

    def get_sample(self):
        self._json(200, {
            "answer": (DATA / "sample_answer.txt").read_text(encoding="utf-8"),
            "required": ["Items must be unused and in their original packaging."],
            "transcript": (DATA / "sample_transcript.txt").read_text(encoding="utf-8"),
            "batch_csv": (DATA / "sample_batch.csv").read_text(encoding="utf-8"),
        })

    def get_health(self):
        out = {"ok": True, "auth": self.sec.auth}
        if self._authorized():
            out.update(version=__version__, signed_in=True, tls=self.https, public=self.sec.public)
        self._json(200, out)

    def post_login(self):
        if not self.sec.auth:
            return self._json(200, {"ok": True})
        if not self.server.sessions.login_allowed(self.addr):
            audit("login locked out", self.addr)
            raise ApiError(429, "too many wrong keys; wait 5 minutes")
        key = str(self._body(10_000).get("key", ""))
        if not check_token(key.strip(), self.sec.token):
            self.server.sessions.record_failure(self.addr)
            audit("failed login", self.addr)
            time.sleep(0.4)                                  # slows guessing further
            raise ApiError(401, "that access key is not right")
        cookie = (f"{SESSION_COOKIE}={self.server.sessions.create()}; Path=/; HttpOnly; SameSite=Strict; "
                  f"Max-Age={SESSION_TTL}" + ("; Secure" if self.https else ""))
        self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def post_logout(self):
        self.server.sessions.end(parse_cookies(self.headers.get("Cookie")).get(SESSION_COOKIE))
        self._json(200, {"ok": True}, {"Set-Cookie": f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"})


ROUTES = [
    (r"/api/health", "GET", Handler.get_health),
    (r"/api/login", "POST", Handler.post_login),
    (r"/api/logout", "POST", Handler.post_logout),
    (r"/api/sample", "GET", Handler.get_sample),
    (r"/api/documents", "GET", Handler.get_documents),
    (r"/api/documents", "POST", Handler.post_documents),
    (r"/api/documents/([\w-]+)", "GET", Handler.get_document),
    (r"/api/documents/([\w-]+)", "DELETE", Handler.delete_document),
    (r"/api/extract", "POST", Handler.post_extract),
    (r"/api/check", "POST", Handler.post_check),
    (r"/api/stream", "POST", Handler.post_stream),
    (r"/api/batch", "POST", Handler.post_batch),
    (r"/api/sessions", "POST", Handler.post_sessions),
    (r"/api/sessions/([\w-]+)/feed", "POST", Handler.post_feed),
    (r"/api/sessions/([\w-]+)", "DELETE", Handler.delete_session),
    (r"/api/history", "GET", Handler.get_history),
    (r"/api/history", "DELETE", Handler.delete_history),
    (r"/api/history/([\w-]+)", "GET", Handler.get_history_item),
    (r"/api/history/([\w-]+)", "DELETE", Handler.delete_history_item),
    (r"/api/stats", "GET", Handler.get_stats),
    (r"/api/quality", "GET", Handler.get_quality),
]


class Server(ThreadingHTTPServer):
    """Threaded server with a cap on requests in flight (extra ones get 503 at once)."""
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr, handler, security: SecurityConfig):
        self.security = security
        self.limiter = RateLimiter(security.rate, security.burst)
        self.sessions = Sessions(security.secret)
        self.slots = threading.BoundedSemaphore(security.max_inflight)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            finally:
                self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def make_server(port: int = 8080, host: str = "127.0.0.1", db: str | None = None, *, auth: bool | None = None,
                token: str | None = None, allowed_hosts=(), cert: str | None = None, key: str | None = None,
                rate: float = 40.0, burst: float = 200.0, public: bool = False, behind_proxy: bool = False) -> Server:
    cfg = SecurityConfig(bind_host=host, port=port, tls=bool(cert), auth=auth, token=token,
                         allowed_hosts={h for h in allowed_hosts if h}, rate=rate, burst=burst,
                         public=public, behind_proxy=behind_proxy)
    srv = Server((host, port), Handler, cfg)
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.store = Store(db)
    if not public and not srv.store.documents():        # first run: seed the library with the sample policy
        srv.store.add_document(load_path(DATA / "policy.txt"))
    return srv


def serve(port: int = 8080, host: str = "127.0.0.1", db: str | None = None, open_browser: bool = False,
          **security) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        srv = make_server(port, host, db, **security)
    except OSError as exc:
        if exc.errno in (98, 48, 10048) or "in use" in str(exc).lower():
            raise SystemExit(f"Port {port} is already in use (perhaps GroundCheck is already running, or another app "
                             f"such as Splunk). Open http://127.0.0.1:{port} or start on another port: "
                             f"python -m groundcheck serve --port {port + 10}")
        raise
    cfg = srv.security
    scheme = "https" if cfg.tls else "http"
    url = f"{scheme}://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{srv.server_address[1]}"
    print(f"GroundCheck {__version__} running at {url}")
    print(f"Library and history: {srv.store.path}")
    if cfg.public:
        print("Public mode: no access key; every visitor gets a private workspace (idle ones are deleted after a day).")
    if cfg.auth:
        print(f"Access key: {cfg.token}    (needed to sign in; set your own with --token or GROUNDCHECK_TOKEN)")
    if host not in ("127.0.0.1", "localhost", "::1") and not cfg.tls and not cfg.behind_proxy:
        print("Warning: reachable from your network without HTTPS. Use --cert and --key to encrypt traffic.",
              file=sys.stderr)
    print("Press Ctrl+C to stop.")
    if open_browser:
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        srv.store.close()
