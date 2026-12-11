"""The live demo's in-browser API (groundcheck/browser.py), exercised with plain Python."""
import base64
import json
import unittest

from groundcheck import browser as gb
from tests.fixtures import docx_bytes


def call(method, path, body=None, query=None):
    out = json.loads(gb.handle(method, path, json.dumps(query or {}), json.dumps(body) if body is not None else ""))
    return out["status"], out["body"]


class TestBrowserApi(unittest.TestCase):
    def setUp(self):
        gb._state.update(documents=[], checks=[])
        gb.import_state(None)                                    # seeds the sample policy

    def test_library_and_check(self):
        status, docs = call("GET", "/api/documents")
        self.assertEqual(docs["documents"][0]["name"], "policy.txt")
        status, added = call("POST", "/api/documents", {"files": [{"name": "a.docx", "data": base64.b64encode(docx_bytes()).decode()}]})
        self.assertEqual(added["documents"][0]["kind"], "docx")
        ids = [d["id"] for d in call("GET", "/api/documents")[1]["documents"]]
        status, r = call("POST", "/api/check", {"document_ids": ids, "answer": "Gift cards can be returned.", "save": True})
        self.assertEqual((status, r["claims"][0]["verdict"]), (200, "contradicted"))
        self.assertEqual(call("GET", "/api/history")[1]["total"], 1)
        self.assertEqual(call("GET", "/api/stats")[1]["verdicts"]["contradicted"], 1)

    def test_stream_matches_check(self):
        ids = [call("GET", "/api/documents")[1]["documents"][0]["id"]]
        answer = gb.sample({}, {})["answer"]
        start = gb.stream_start({}, {"document_ids": ids, "answer": answer})
        events = []
        for tok in start["tokens"]:
            events += gb.stream_feed(start["id"], tok)
        events += gb.stream_finish(start["id"])
        batch = call("POST", "/api/check", {"document_ids": ids, "answer": answer})[1]
        self.assertEqual([c["verdict"] for c in events[-1]["claims"]], [c["verdict"] for c in batch["claims"]])

    def test_state_round_trip_and_errors(self):
        blob = gb.export_state()
        gb._state.update(documents=[], checks=[])
        gb.import_state(blob)
        self.assertEqual(len(call("GET", "/api/documents")[1]["documents"]), 1)
        gb.import_state("not json")                             # corrupt storage must not break the app
        self.assertEqual(call("POST", "/api/check", {"document_ids": ["nope"], "answer": "x"})[0], 404)
        self.assertEqual(call("GET", "/api/nothing")[0], 404)
        self.assertEqual(call("POST", "/api/check", {"answer": "x"})[0], 400)

    def test_batch_and_quality(self):
        ids = [call("GET", "/api/documents")[1]["documents"][0]["id"]]
        csv = gb.sample({}, {})["batch_csv"].encode()
        r = call("POST", "/api/batch", {"document_ids": ids, "file": {"name": "s.csv", "data": base64.b64encode(csv).decode()}})[1]
        self.assertEqual(r["summary"]["answers"], 8)
        self.assertGreaterEqual(call("GET", "/api/quality")[1]["test"]["full"]["binary"]["recall"], 0.9)


if __name__ == "__main__":
    unittest.main()
