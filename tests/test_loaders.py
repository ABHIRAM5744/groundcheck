import json
import unittest
from unittest import mock

from groundcheck import check
from groundcheck.loaders import LoadError, _pdf_builtin, load_bytes
from tests.fixtures import POLICY, docx_bytes, odt_bytes, pdf_cid, pdf_simple, pptx_bytes, rtf_bytes, xlsx_bytes


class TestFormats(unittest.TestCase):
    def assertHasPolicy(self, doc):
        for line in POLICY:
            self.assertIn(line, doc.text)

    def test_txt_and_encodings(self):
        self.assertHasPolicy(load_bytes("p.txt", "\n".join(POLICY).encode("utf-8")))
        self.assertIn("café", load_bytes("p.txt", "café prices".encode("cp1252")).text)

    def test_markdown(self):
        md = "# Returns\n\n- **Gift cards cannot be returned.**\n- [Shipping](http://x) is free for orders over $50."
        doc = load_bytes("p.md", md.encode())
        self.assertIn("Gift cards cannot be returned.", doc.text)
        self.assertIn("Shipping is free for orders over $50.", doc.text)
        self.assertNotIn("http", doc.text)

    def test_html_drops_scripts(self):
        html = "<html><style>p{}</style><body><p>Gift cards cannot be returned.</p><script>alert(1)</script><p>A &amp; B</p></body></html>"
        doc = load_bytes("p.html", html.encode())
        self.assertIn("Gift cards cannot be returned.", doc.text)
        self.assertIn("A & B", doc.text)
        self.assertNotIn("alert", doc.text)

    def test_docx(self):
        self.assertHasPolicy(load_bytes("p.docx", docx_bytes()))

    def test_office_formats(self):
        self.assertHasPolicy(load_bytes("p.odt", odt_bytes()))
        self.assertHasPolicy(load_bytes("p.rtf", rtf_bytes()))
        self.assertHasPolicy(load_bytes("p.pptx", pptx_bytes()))
        sheet = load_bytes("p.xlsx", xlsx_bytes()).text
        self.assertIn("Rule: Gift cards cannot be returned.", sheet)

    def test_rtf_skips_font_tables_and_decodes(self):
        rtf = rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}{\*\generator Word;}\f0 Caf\'e9 rules\par Gift cards cannot be returned.}"
        text = load_bytes("x.rtf", rtf).text
        self.assertIn("Café rules", text)
        self.assertNotIn("Arial", text)
        self.assertNotIn("Word", text)

    def test_csv_and_json(self):
        csv = "topic,rule\nreturns,Gift cards cannot be returned\nshipping,Free over $50\n"
        self.assertIn("rule: Gift cards cannot be returned", load_bytes("p.csv", csv.encode()).text)
        js = json.dumps({"faq": [{"q": "Gift cards?", "a": "Gift cards cannot be returned."}]})
        self.assertIn("Gift cards cannot be returned.", load_bytes("p.json", js.encode()).text)

    def test_wrapped_lines_are_rejoined(self):
        doc = load_bytes("p.txt", b"Refunds are issued within 5 business\ndays after we receive the return.\nNext rule.")
        self.assertIn("5 business days after", doc.text)

    def test_errors(self):
        with self.assertRaises(LoadError):
            load_bytes("x.exe", b"MZ\x90\x00\x03\x00\x00\x00\x04\x00")
        with self.assertRaises(LoadError):
            load_bytes("photo.jpg", b"\xff\xd8\xff")
        with self.assertRaises(LoadError):
            load_bytes("x.docx", b"not a zip")
        with self.assertRaises(LoadError):
            load_bytes("x.pdf", b"not a pdf")
        with self.assertRaises(LoadError):
            load_bytes("empty.txt", b"   ")


class TestPdf(unittest.TestCase):
    """The built-in extractor is tested directly, so these pass with or without pypdf."""

    def test_simple_pdf(self):
        for compress in (True, False):
            text, pages = _pdf_builtin(pdf_simple(compress=compress))
            self.assertEqual(pages, 1)
            for line in POLICY:
                self.assertIn(line, text)

    def test_glyph_id_pdf_with_tounicode(self):
        text, _ = _pdf_builtin(pdf_cid())
        for line in POLICY:
            self.assertIn(line, text)

    def test_load_without_pypdf(self):
        with mock.patch.dict("sys.modules", {"pypdf": None}):
            doc = load_bytes("policy.pdf", pdf_cid())
        self.assertEqual(doc.kind, "pdf")
        self.assertIn("Gift cards cannot be returned.", doc.text)


class TestMultipleSources(unittest.TestCase):
    def test_evidence_names_the_file(self):
        docs = [load_bytes("returns.docx", docx_bytes(POLICY[:1])), load_bytes("shipping.pdf", pdf_simple(POLICY[1:2]))]
        report = check(docs, "Return shipping is free for orders over $30. Gift cards cannot be returned.")
        got = [(c["verdict"], c["evidence_source"]) for c in report["claims"]]
        self.assertEqual(got, [("contradicted", "shipping.pdf"), ("supported", "returns.docx")])


if __name__ == "__main__":
    unittest.main()
