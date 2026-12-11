import base64
import json
import threading
import unittest
import urllib.request
from urllib.error import HTTPError

from groundcheck.server import make_server
from tests.fixtures import docx_bytes, pdf_cid, xlsx_bytes


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server(port=0, db=":memory:")
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.srv.store.close()

    def req(self, path, body=None, method=None):
        r = urllib.request.Request(self.base + path, json.dumps(body).encode() if body is not None else None,
                                   {"Content-Type": "application/json"}, method=method)
        return urllib.request.urlopen(r)

    def call(self, path, body=None, method=None):
        with self.req(path, body, method) as r:
            return json.loads(r.read())

    def status(self, path, body=None, method=None):
        try:
            with self.req(path, body, method) as r:
                return r.status
        except HTTPError as e:
            return e.code


class TestPages(ServerCase):
    def test_app_shell_and_assets(self):
        for path, marker in (("/", b"GroundCheck"), ("/library", b"GroundCheck"), ("/app.js", b"viewCheck"), ("/app.css", b"--ok")):
            with urllib.request.urlopen(self.base + path) as r:
                self.assertIn(marker, r.read(), path)
        self.assertEqual(self.status("/nope.js"), 404)
        self.assertEqual(self.status("/../../etc/passwd.txt"), 404)

    def test_health_and_sample(self):
        self.assertTrue(self.call("/api/health")["ok"])
        s = self.call("/api/sample")
        self.assertIn("Agent:", s["transcript"])
        self.assertIn("bot_reply", s["batch_csv"])


class TestLibrary(ServerCase):
    def test_seeded_with_sample_policy(self):
        names = [d["name"] for d in self.call("/api/documents")["documents"]]
        self.assertIn("policy.txt", names)

    def test_upload_view_delete(self):
        files = [{"name": "a.docx", "data": base64.b64encode(docx_bytes()).decode()},
                 {"name": "b.pdf", "data": base64.b64encode(pdf_cid()).decode()},
                 {"name": "c.xlsx", "data": base64.b64encode(xlsx_bytes()).decode()},
                 {"name": "scan.png", "data": "iVBORw0KGgo="}]
        out = self.call("/api/documents", {"files": files})["documents"]
        self.assertEqual([d.get("kind") for d in out[:3]], ["docx", "pdf", "xlsx"])
        self.assertIn("image", out[3]["error"])
        doc = self.call(f"/api/documents/{out[1]['id']}")
        self.assertIn("Gift cards cannot be returned.", doc["text"])
        self.assertEqual(self.call(f"/api/documents/{out[1]['id']}", method="DELETE")["deleted"], out[1]["id"])
        self.assertEqual(self.status(f"/api/documents/{out[1]['id']}"), 404)

    def test_paste_text(self):
        d = self.call("/api/documents", {"name": "faq.txt", "text": "Gift cards cannot be returned."})["documents"][0]
        self.assertEqual(d["name"], "faq.txt")
        self.assertEqual(self.status("/api/documents", {"name": "x", "text": "   "}), 400)

    def test_extract_without_saving(self):
        before = len(self.call("/api/documents")["documents"])
        out = self.call("/api/extract", {"files": [{"name": "a.docx", "data": base64.b64encode(docx_bytes()).decode()}]})
        self.assertIn("Gift cards", out["files"][0]["text"])
        self.assertEqual(len(self.call("/api/documents")["documents"]), before)


class TestChecking(ServerCase):
    def doc_id(self, text, name="rules.md"):
        return self.call("/api/documents", {"name": name, "text": text})["documents"][0]["id"]

    def test_check_with_library_documents_and_history(self):
        did = self.doc_id("Gift cards cannot be returned.")
        d = self.call("/api/check", {"document_ids": [did], "answer": "Gift cards can be returned.", "save": True})
        self.assertEqual([(c["verdict"], c["evidence_source"]) for c in d["claims"]], [("contradicted", "rules.md")])
        self.assertEqual(d["claims"][0]["evidence_span"], [0, 30])
        h = self.call(f"/api/history/{d['history_id']}")
        self.assertFalse(h["passed"])
        self.assertIn(h["id"], [x["id"] for x in self.call("/api/history?outcome=fail")["items"]])
        self.assertGreaterEqual(self.call("/api/stats")["verdicts"]["contradicted"], 1)

    def test_unsaved_check_is_not_in_history(self):
        n = self.call("/api/history")["total"]
        self.call("/api/check", {"reference": "Gift cards cannot be returned.", "answer": "Gift cards cannot be returned."})
        self.assertEqual(self.call("/api/history")["total"], n)

    def test_speakers(self):
        d = self.call("/api/check", {"documents": [{"name": "r", "text": "Gift cards cannot be returned."}],
                                     "answer": "Customer: hello there friend.\nAgent: Gift cards can be returned.",
                                     "speakers": "Agent"})
        self.assertEqual(len(d["claims"]), 1)
        self.assertEqual(len(d["skipped"]), 1)

    def test_stream_events_and_saved(self):
        body = {"reference": "Gift cards cannot be returned. Shipping is free over $50.",
                "answer": "Gift cards can be returned. Shipping is free over $50.", "cps": 5000}
        kinds, verdicts, summary = [], [], None
        with self.req("/api/stream", body) as r:
            self.assertEqual(r.headers["Content-Type"], "text/event-stream")
            for block in r.read().decode().split("\n\n"):
                if block.startswith("event: "):
                    kind, data = block.split("\n", 1)
                    kinds.append(kind[7:])
                    if kind == "event: verdict":
                        verdicts.append(json.loads(data[6:])["verdict"])
                    if kind == "event: summary":
                        summary = json.loads(data[6:])
        self.assertEqual((kinds[0], kinds[-1]), ("ready", "summary"))
        self.assertEqual(verdicts, ["contradicted", "supported"])
        self.assertEqual(self.call(f"/api/history/{summary['history_id']}")["mode"], "stream")

    def test_batch_file_and_items(self):
        csv = "ticket,bot_reply\nT1,Gift cards can be returned.\nT2,Gift cards cannot be returned.\n"
        r = self.call("/api/batch", {"reference": "Gift cards cannot be returned.",
                                     "file": {"name": "x.csv", "data": base64.b64encode(csv.encode()).decode()}})
        self.assertEqual([(x["id"], x["pass"]) for x in r["results"]], [("T1", False), ("T2", True)])
        self.assertEqual(r["summary"]["pass_rate"], 0.5)
        r = self.call("/api/batch", {"reference": "Gift cards cannot be returned.", "items": [{"answer": "Gift cards cannot be returned."}]})
        self.assertTrue(r["results"][0]["pass"])
        self.assertEqual(self.status("/api/batch", {"reference": "x", "items": []}), 400)

    def test_live_session(self):
        sid = self.call("/api/sessions", {"reference": "Refunds are issued within 5 business days.", "speakers": ["agent"]})["id"]
        a = self.call(f"/api/sessions/{sid}/feed", {"text": "Agent: Refunds are issued within 9 busi"})
        self.assertEqual([e for e in a["events"] if e["type"] == "verdict"], [])
        b = self.call(f"/api/sessions/{sid}/feed", {"text": "ness days.\n", "final": True})
        self.assertEqual([e["verdict"] for e in b["events"] if e["type"] == "verdict"], ["contradicted"])
        self.assertEqual(self.status(f"/api/sessions/{sid}/feed", {"text": "more"}), 409)

    def test_quality(self):
        q = self.call("/api/quality")
        self.assertGreaterEqual(q["test"]["full"]["binary"]["recall"], 0.9)
        self.assertEqual(q["stress"]["tried"], sum(v["tried"] for v in q["stress"]["per_type"].values()))

    def test_bad_requests(self):
        for path, body, code in (("/api/check", {"answer": "no sources"}, 400),
                                 ("/api/check", {"reference": "x", "answer": "y", "gate": "nope"}, 400),
                                 ("/api/check", {"document_ids": ["missing"], "answer": "y"}, 404),
                                 ("/api/sessions/unknown/feed", {"text": "x"}, 404),
                                 ("/api/history/unknown", None, 404),
                                 ("/api/nothing", {}, 404)):
            self.assertEqual(self.status(path, body), code, path)


if __name__ == "__main__":
    unittest.main()
