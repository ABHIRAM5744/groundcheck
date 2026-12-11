import unittest

from groundcheck import check
from groundcheck.batch import BatchError, parse_items, run_batch
from groundcheck.loaders import Document
from groundcheck.store import Store
from tests.helpers import REFERENCE


class TestStore(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")

    def tearDown(self):
        self.s.close()

    def test_documents(self):
        d = self.s.add_document(Document("faq.md", "Gift cards cannot be returned.", "md"))
        self.assertEqual(self.s.documents()[0]["name"], "faq.md")
        self.assertNotIn("text", self.s.documents()[0])
        self.assertEqual(self.s.document(d["id"])["text"], "Gift cards cannot be returned.")
        with self.assertRaises(KeyError):
            self.s.documents_by_ids([d["id"], "nope"])
        self.assertTrue(self.s.delete_document(d["id"]))
        self.assertFalse(self.s.delete_document(d["id"]))

    def test_history_search_and_stats(self):
        bad = check(REFERENCE, "Gift cards can be returned.")
        good = check(REFERENCE, "Gift cards cannot be returned.")
        self.s.add_check("check", ["policy.txt"], "Gift cards can be returned.", bad)
        self.s.add_check("stream", ["policy.txt"], "Gift cards cannot be returned.", good)
        self.assertEqual(self.s.checks()["total"], 2)
        self.assertEqual(self.s.checks(outcome="fail")["items"][0]["answer"], "Gift cards can be returned.")
        self.assertEqual(self.s.checks(query="cannot")["total"], 1)
        st = self.s.stats()
        self.assertEqual((st["checks"], st["passed"], st["pass_rate"]), (2, 1, 0.5))
        self.assertEqual(st["most_contradicted"][0]["evidence"], "Gift cards and personalised items cannot be returned.")
        self.assertEqual(len(st["per_day"]), 14)
        self.assertEqual(self.s.clear_history(), 2)


class TestBatch(unittest.TestCase):
    def test_formats(self):
        csv = b"id;response\n1;Gift cards cannot be returned.\n2;Return shipping is free for orders over $30.\n"
        self.assertEqual([i["id"] for i in parse_items("a.csv", csv)], ["1", "2"])
        jl = b'{"ticket": "A", "answer": "x y z"}\n{"ticket": "B", "answer": "p q r"}\n'
        self.assertEqual([i["id"] for i in parse_items("a.jsonl", jl)], ["A", "B"])
        self.assertEqual(len(parse_items("a.json", b'["one answer", "another answer"]')), 2)
        self.assertEqual(len(parse_items("a.txt", b"First answer.\n\nSecond answer.\n")), 2)
        with self.assertRaises(BatchError):
            parse_items("a.jsonl", b'{"nothing": 1}')

    def test_run(self):
        items = [{"id": "1", "answer": "Gift cards cannot be returned."},
                 {"id": "2", "answer": "Return shipping is free for orders over $30."}]
        r = run_batch(REFERENCE, items)
        self.assertEqual([x["pass"] for x in r["results"]], [True, False])
        self.assertEqual(r["summary"]["most_contradicted"][0]["evidence"], "Return shipping is free for orders over $50.")


if __name__ == "__main__":
    unittest.main()
