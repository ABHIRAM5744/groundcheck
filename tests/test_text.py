import unittest

from groundcheck.text import analyse, split_claims, stem


def qty(text):
    return [(q.kind, q.value, q.op) for q in analyse(text).quantities]


class TestQuantities(unittest.TestCase):
    def test_units_normalise_to_days(self):
        self.assertEqual(qty("within two weeks"), [("days", 14, "le")])
        self.assertEqual(qty("a month"), [("days", 30, None)])
        self.assertEqual(qty("a 30-day window"), [("days", 30, None)])

    def test_money_and_percent(self):
        self.assertEqual(qty("over $50"), [("money", 50, "gt")])
        self.assertEqual(qty("50 dollars"), [("money", 50, None)])
        self.assertEqual(qty("10% off"), [("percent", 10, None)])

    def test_clock(self):
        self.assertEqual(qty("from 9am to 6 pm"), [("clock", 540, None), ("clock", 1080, None)])
        self.assertEqual(qty("by 12:30pm"), [("clock", 750, None)])

    def test_negated_limit_flips(self):
        u = analyse("Items can't be returned after 30 days.")
        self.assertFalse(u.negated)
        self.assertEqual(u.quantities[0].op, "le")


class TestWords(unittest.TestCase):
    def test_synonyms(self):
        self.assertTrue({"return", "item"} <= analyse("send the products back").concepts)
        self.assertIn("refund", analyse("get your money back").concepts)
        self.assertIn("weekday", analyse("Monday to Friday").concepts)

    def test_stem_consistency(self):
        for a, b in (("purchase", "purchased"), ("shipping", "ship"), ("refunds", "refunded"),
                     ("personalized", "personalised"), ("returnable", "return")):
            self.assertEqual(stem(a), stem(b), (a, b))

    def test_quantifiers(self):
        self.assertEqual(analyse("All items").quantifier, "universal")
        self.assertEqual(analyse("Most items").quantifier, "limited")

    def test_split_claims(self):
        self.assertEqual([c[0] for c in split_claims("Shipping is free, and refunds take 5 days. Prices are $4.99!")],
                         ["Shipping is free", "refunds take 5 days.", "Prices are $4.99!"])


if __name__ == "__main__":
    unittest.main()
