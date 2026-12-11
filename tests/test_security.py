"""Every security control in security.py / server.py / loaders.py, proven with real requests."""
import base64
import http.client
import io
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import zipfile
import zlib
from unittest import mock

from groundcheck import loaders
from groundcheck.loaders import LoadError, load_bytes, safe_name
from groundcheck.server import make_server
from groundcheck.store import Store


class Live:
    """A running server plus a tiny raw HTTP client (so we control every header)."""

    def __init__(self, **kw):
        self.srv = make_server(port=0, db=":memory:", **kw)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown(); self.srv.server_close(); self.srv.store.close()

    def request(self, method, path, body=None, headers=None, tls=False):
        conn = (http.client.HTTPSConnection("127.0.0.1", self.port, context=ssl._create_unverified_context(), timeout=10)
                if tls else http.client.HTTPConnection("127.0.0.1", self.port, timeout=10))
        h = {"Host": f"127.0.0.1:{self.port}"}
        if body is not None and not isinstance(body, (bytes, str)):
            body = json.dumps(body); h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, dict(r.getheaders()), data


class TestHeadersAndRequests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Live()

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_security_headers_everywhere(self):
        for path in ("/", "/api/documents", "/app.js", "/nope.js"):
            _, h, _ = self.s.request("GET", path)
            csp = h["Content-Security-Policy"]
            for part in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "object-src 'none'"):
                self.assertIn(part, csp, path)
            self.assertNotIn("unsafe-eval", csp)
            self.assertNotIn("script-src 'self' 'unsafe-inline'", csp)
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
            self.assertEqual(h["Referrer-Policy"], "no-referrer")
            self.assertEqual(h["Cross-Origin-Opener-Policy"], "same-origin")
            self.assertIn("camera=()", h["Permissions-Policy"])
            self.assertNotRegex(h.get("Server", ""), r"\d")          # no version numbers leaked

    def test_dns_rebinding_blocked(self):
        status, _, _ = self.s.request("GET", "/api/documents", headers={"Host": "evil.example:8080"})
        self.assertEqual(status, 421)

    def test_cross_site_posts_blocked(self):
        body = {"reference": "x y z", "answer": "x y z"}
        self.assertEqual(self.s.request("POST", "/api/check", body, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.s.request("POST", "/api/check", body, {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.s.request("DELETE", "/api/history", None, {"Origin": "http://evil.example"})[0], 403)
        same = {"Origin": f"http://127.0.0.1:{self.s.port}", "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.s.request("POST", "/api/check", body, same)[0], 200)

    def test_other_methods(self):
        status, h, _ = self.s.request("OPTIONS", "/api/check", headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 204)
        self.assertNotIn("Access-Control-Allow-Origin", h)                   # no CORS for anyone
        for m in ("PUT", "PATCH", "TRACE"):
            self.assertEqual(self.s.request(m, "/api/documents")[0], 405, m)
        status, h, data = self.s.request("FOO", "/")
        self.assertEqual(status, 501)
        self.assertIn("default-src 'none'", h["Content-Security-Policy"])    # even errors carry the headers
        self.assertTrue(data.startswith(b"{"))

    def test_html_form_posts_refused(self):        # forms can't send JSON, so classic CSRF can't either
        status, _, _ = self.s.request("POST", "/api/documents", "name=x&text=y",
                                      {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 415)

    def test_path_traversal(self):
        for path in ("/../server.py", "/..%2f..%2fserver.py", "/%2e%2e/groundcheck/server.py", "/static/../server.py",
                     "/....//server.py", "/app.js/../../store.py"):
            status, _, data = self.s.request("GET", path)
            self.assertNotIn(b"import", data, path)
            self.assertIn(status, (200, 404), path)                 # 200 = the app shell, never source code

    def test_size_limits(self):
        big = {"reference": "a b c", "answer": "word " * 60_000}
        self.assertEqual(self.s.request("POST", "/api/check", big)[0], 413)
        try:                                   # refused before the body is read: 413, or the connection is cut
            status = self.s.request("POST", "/api/check", b"{" + b" " * 5_000_000 + b"}",
                                    {"Content-Type": "application/json"})[0]
        except ConnectionError:                # broken pipe / reset (Linux, macOS) or aborted (Windows)
            status = 413
        self.assertEqual(status, 413)
        many = {"documents": [{"name": str(i), "text": "x y"} for i in range(60)], "answer": "x"}
        self.assertEqual(self.s.request("POST", "/api/check", many)[0], 400)

    def test_errors_do_not_leak_internals(self):
        with mock.patch.object(Store, "stats", side_effect=RuntimeError("secret internal detail /etc/x")):
            status, _, data = self.s.request("GET", "/api/stats")
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret", data)
        self.assertNotIn(b"Traceback", data)

    def test_sql_injection_and_wildcards_in_search(self):
        for q in ("' OR 1=1 --", "%", "_", "\\"):
            status, _, data = self.s.request("GET", "/api/history?q=" + q.replace(" ", "%20").replace("%", "%25")
                                             if q != "%" else "/api/history?q=%25")
            self.assertEqual(status, 200, q)
            self.assertEqual(json.loads(data)["total"], 0, q)

    def test_document_names_are_sanitised(self):
        evil = '<img src=x onerror=alert(1)>../../evil.txt'
        status, _, data = self.s.request("POST", "/api/documents", {"name": evil, "text": "Gift cards cannot be returned."})
        name = json.loads(data)["documents"][0]["name"]
        self.assertNotIn("<", name); self.assertNotIn("/", name)


class TestAccessKey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Live(auth=True, token="correct-horse-battery")

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def login(self, key, addr_headers=None):
        return self.s.request("POST", "/api/login", {"key": key}, addr_headers)

    def test_locked_without_key(self):
        self.assertEqual(self.s.request("GET", "/api/documents")[0], 401)
        status, h, _ = self.s.request("GET", "/")
        self.assertEqual((status, h.get("Location")), (303, "/login"))
        status, _, data = self.s.request("GET", "/login")
        self.assertEqual(status, 200); self.assertIn(b"Access key", data)
        health = json.loads(self.s.request("GET", "/api/health")[2])
        self.assertEqual(health, {"ok": True, "auth": True})           # no version for strangers

    def test_bearer_token(self):
        ok = {"Authorization": "Bearer correct-horse-battery"}
        self.assertEqual(self.s.request("GET", "/api/documents", headers=ok)[0], 200)
        self.assertEqual(self.s.request("GET", "/api/documents", headers={"Authorization": "Bearer nope"})[0], 401)

    def test_cookie_login_logout_and_forgery(self):
        status, h, _ = self.login("correct-horse-battery")
        self.assertEqual(status, 200)
        cookie = h["Set-Cookie"]
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        value = cookie.split(";")[0]
        self.assertEqual(self.s.request("GET", "/api/documents", headers={"Cookie": value})[0], 200)
        forged = value[:-4] + "abcd"
        self.assertEqual(self.s.request("GET", "/api/documents", headers={"Cookie": forged})[0], 401)
        self.s.request("POST", "/api/logout", {}, {"Cookie": value})
        self.assertEqual(self.s.request("GET", "/api/documents", headers={"Cookie": value})[0], 401)

    def test_brute_force_lockout(self):
        s = Live(auth=True, token="k3y-for-lockout-test")
        try:
            codes = [s.request("POST", "/api/login", {"key": f"guess{i}"})[0] for i in range(6)]
            self.assertEqual(codes[:5], [401] * 5)
            self.assertEqual(codes[5], 429)
            self.assertEqual(s.request("POST", "/api/login", {"key": "k3y-for-lockout-test"})[0], 429)  # still locked
        finally:
            s.close()

    def test_auth_on_automatically_for_network_hosts(self):
        from groundcheck.security import SecurityConfig
        self.assertTrue(SecurityConfig(bind_host="0.0.0.0").auth)
        self.assertTrue(SecurityConfig(bind_host="192.168.1.20").token)
        self.assertFalse(SecurityConfig(bind_host="127.0.0.1").auth)


class TestRateLimit(unittest.TestCase):
    def test_rate_limit(self):
        s = Live(rate=0.5, burst=3)
        try:
            codes = [s.request("GET", "/api/health")[0] for _ in range(5)]
            self.assertEqual(codes[:3], [200, 200, 200])
            status, h, _ = s.request("GET", "/api/health")
            self.assertEqual(status, 429)
            self.assertIn("Retry-After", h)
        finally:
            s.close()


class TestHostileFiles(unittest.TestCase):
    def test_zip_bomb_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", b"\0" * 40_000_000)            # 40 MB of zeros -> ~40 KB
        with self.assertRaisesRegex(LoadError, "zip bomb"):
            load_bytes("bomb.docx", buf.getvalue())

    def test_pdf_bomb_refused(self):
        inflated = zlib.compress(b"\0" * 6_000_000, 9)
        pdf = (b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(inflated)).encode() + b" /Filter /FlateDecode >>\nstream\n"
               + inflated + b"\nendstream\nendobj\ntrailer << >>\n%%EOF\n")
        with mock.patch.object(loaders, "MAX_PDF_INFLATED", 1_000_000), mock.patch.dict("sys.modules", {"pypdf": None}):
            with self.assertRaises(LoadError):
                load_bytes("bomb.pdf", pdf)

    def test_disguised_files(self):
        with self.assertRaises(LoadError):
            load_bytes("report.pdf", b"MZ\x90\x00 not really a pdf")
        with self.assertRaises(LoadError):
            load_bytes("sheet.xlsx", b"plain text pretending")

    def test_safe_names(self):
        self.assertEqual(safe_name("../../etc/passwd"), "passwd")
        self.assertEqual(safe_name("C:\\Windows\\evil<>.pdf"), "evil.pdf")
        self.assertEqual(safe_name("\x00\x1b.."), "file")
        self.assertLessEqual(len(safe_name("a" * 500 + ".pdf")), 150)


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class TestHttps(unittest.TestCase):
    def test_tls_hsts_and_secure_cookie(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = os.path.join(tmp, "c.pem"), os.path.join(tmp, "k.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                            "-days", "1", "-subj", "/CN=localhost"], check=True, capture_output=True)
            s = Live(cert=cert, key=key, auth=True, token="tls-key")
            try:
                status, h, _ = s.request("POST", "/api/login", {"key": "tls-key"}, tls=True)
                self.assertEqual(status, 200)
                self.assertIn("max-age=31536000", h["Strict-Transport-Security"])
                self.assertIn("Secure", h["Set-Cookie"])
            finally:
                s.close()


if __name__ == "__main__":
    unittest.main()
