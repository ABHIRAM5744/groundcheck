"""Public hosting mode (--public --behind-proxy), as used on Render: private workspace per visitor."""
import http.client
import json
import threading
import unittest
import unittest.mock

from groundcheck import server as srvmod
from groundcheck.server import make_server


class Client:
    """Keeps its own cookies, like one visitor's browser."""

    def __init__(self, port, ip="203.0.113.7"):
        self.port, self.ip, self.cookies = port, ip, {}

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": "groundcheck.onrender.com", "X-Forwarded-For": f"{self.ip}, 10.0.0.1", "X-Forwarded-Proto": "https"}
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if body is not None:
            body = json.dumps(body); h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data, hdrs = r.read(), dict(r.getheaders())
        c.close()
        if "Set-Cookie" in hdrs:
            k, v = hdrs["Set-Cookie"].split(";")[0].split("=", 1)
            self.cookies[k] = v
        return r.status, hdrs, (json.loads(data) if data and hdrs.get("Content-Type", "").startswith("application/json") else data)


class TestPublicMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server(port=0, host="127.0.0.1", db=":memory:", public=True, behind_proxy=True,
                              allowed_hosts=["groundcheck.onrender.com"])
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close(); cls.srv.store.close()

    def test_no_access_key_and_secure_cookie(self):
        a = Client(self.port)
        status, h, _ = a.call("GET", "/")
        self.assertEqual(status, 200)
        cookie = h["Set-Cookie"]
        for flag in ("gc_ws=", "HttpOnly", "SameSite=Lax", "Secure"):
            self.assertIn(flag, cookie)
        self.assertIn("max-age=31536000", h["Strict-Transport-Security"])      # HTTPS seen through the proxy

    def test_visitors_cannot_see_each_other(self):
        a, b = Client(self.port, "198.51.100.1"), Client(self.port, "198.51.100.2")
        a.call("GET", "/"); b.call("GET", "/")
        self.assertNotEqual(a.cookies["gc_ws"], b.cookies["gc_ws"])
        _, _, added = a.call("POST", "/api/documents", {"name": "secret.txt", "text": "Alice's private refund rule."})
        doc_id = added["documents"][0]["id"]
        _, _, r = a.call("POST", "/api/check", {"document_ids": [doc_id], "answer": "Alice's private refund rule.", "save": True})
        self.assertIn("secret.txt", [d["name"] for d in a.call("GET", "/api/documents")[2]["documents"]])
        self.assertNotIn("secret.txt", [d["name"] for d in b.call("GET", "/api/documents")[2]["documents"]])
        self.assertEqual(b.call("GET", f"/api/documents/{doc_id}")[0], 404)
        self.assertEqual(b.call("DELETE", f"/api/documents/{doc_id}")[0], 404)
        self.assertEqual(b.call("POST", "/api/check", {"document_ids": [doc_id], "answer": "x"})[0], 404)
        self.assertEqual(b.call("GET", f"/api/history/{r['history_id']}")[0], 404)
        self.assertEqual(b.call("GET", "/api/history")[2]["total"], 0)
        self.assertEqual(a.call("GET", "/api/history")[2]["total"], 1)

    def test_every_visitor_starts_with_the_sample(self):
        c = Client(self.port, "198.51.100.9")
        c.call("GET", "/")
        self.assertEqual([d["name"] for d in c.call("GET", "/api/documents")[2]["documents"]], ["policy.txt"])

    def test_forged_workspace_cookie_gets_a_fresh_one(self):
        c = Client(self.port, "198.51.100.10")
        c.cookies["gc_ws"] = "../../etc"
        c.call("GET", "/api/documents")
        self.assertRegex(c.cookies["gc_ws"], r"^[0-9a-f]{32}$")

    def test_storage_quota(self):
        c = Client(self.port, "198.51.100.11")
        c.call("GET", "/")
        with unittest.mock.patch.dict(srvmod.PUBLIC_LIMITS, {"documents": 2}):
            c.call("POST", "/api/documents", {"name": "a.txt", "text": "one two three"})
            status, _, body = c.call("POST", "/api/documents", {"name": "b.txt", "text": "four five six"})
        self.assertEqual(status, 413)
        self.assertIn("at most 2 documents", body["error"])

    def test_host_check_still_on_and_health_open(self):
        c = Client(self.port)
        self.assertEqual(c.call("GET", "/api/documents", headers={"Host": "evil.example"})[0], 421)
        self.assertEqual(c.call("GET", "/api/health", headers={"Host": "10.0.0.5:10000"})[0], 200)

    def test_cross_site_still_blocked_over_https(self):
        c = Client(self.port)
        c.call("GET", "/")
        body = {"reference": "a b c", "answer": "a b c"}
        self.assertEqual(c.call("POST", "/api/check", body, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(c.call("POST", "/api/check", body, {"Origin": "https://groundcheck.onrender.com"})[0], 200)
        self.assertEqual(c.call("POST", "/api/check", body, {"Origin": "http://groundcheck.onrender.com"})[0], 403)

    def test_rate_limit_uses_the_real_visitor_address(self):
        s = make_server(port=0, db=":memory:", public=True, behind_proxy=True, rate=0.5, burst=3,
                        allowed_hosts=["groundcheck.onrender.com"])
        threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            noisy, other = Client(s.server_address[1], "192.0.2.1"), Client(s.server_address[1], "192.0.2.2")
            codes = [noisy.call("GET", "/api/health")[0] for _ in range(5)]
            self.assertEqual(codes[-1], 429)
            self.assertEqual(other.call("GET", "/api/health")[0], 200)                 # others unaffected
        finally:
            s.shutdown(); s.server_close(); s.store.close()


if __name__ == "__main__":
    unittest.main()
