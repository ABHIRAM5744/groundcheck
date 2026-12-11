"""The three cases the brief asks for: supported, not supported, in between."""
import unittest

from groundcheck.verify import CONTRADICTED, PARTIAL, SUPPORTED, UNSUPPORTED
from tests.helpers import REFERENCE, first, verdict
from groundcheck import check


class TestBriefCases(unittest.TestCase):
    def test_supported(self):
        c = first("You can return most items within 30 days of delivery for a full refund.")
        self.assertEqual(c["verdict"], SUPPORTED)
        self.assertIn("30 days", c["evidence"])

    def test_not_supported(self):
        self.assertEqual(verdict("We also offer free gift wrapping on every order."), UNSUPPORTED)

    def test_in_between(self):
        c = first("Refunds are issued within 5 business days, usually by bank transfer.")
        self.assertEqual(c["verdict"], PARTIAL)
        self.assertIn("bank", c["reason"])

    def test_one_answer_several_verdicts(self):
        report = check(REFERENCE, "Return shipping is free for orders over $50. "
                                  "Gift cards can be returned. We price-match any competitor.")
        self.assertEqual([c["verdict"] for c in report["claims"]], [SUPPORTED, CONTRADICTED, UNSUPPORTED])
        self.assertFalse(report["gate"]["pass"])


if __name__ == "__main__":
    unittest.main()
