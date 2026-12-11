import unittest
from pathlib import Path

from groundcheck import Config, check
from groundcheck.verify import CONTRADICTED, PARTIAL, SUPPORTED, UNSUPPORTED
from tests.helpers import REFERENCE, first, verdict


class TestContradictions(unittest.TestCase):
    def test_wrong_number(self):
        c = first("Refunds are issued within 10 business days.")
        self.assertEqual(c["verdict"], CONTRADICTED)
        self.assertIn("10", c["reason"]); self.assertIn("5", c["reason"])

    def test_wrong_unit(self):                       # two weeks = 14 days, not 30
        self.assertEqual(verdict("You have two weeks to return items for a full refund."), CONTRADICTED)

    def test_negation(self):
        self.assertEqual(verdict("Personalised items can be returned for a refund."), CONTRADICTED)

    def test_overgeneralisation(self):
        self.assertEqual(verdict("All items can be returned within 30 days."), CONTRADICTED)

    def test_clock_time(self):
        self.assertEqual(verdict("Phone support is available from 9am to 5pm on weekdays."), CONTRADICTED)

    def test_exception_in_the_policy(self):          # general 30-day rule, but gift cards are excluded
        c = first("Gift cards can be returned within 30 days for a full refund.")
        self.assertEqual(c["verdict"], CONTRADICTED)
        self.assertEqual(c["evidence"], "Gift cards and personalised items cannot be returned.")

    def test_opposite_words(self):                    # "used" vs "must be unused"
        c = first("Used items can be returned as long as you have the receipt.")
        self.assertEqual(c["verdict"], CONTRADICTED)
        self.assertIn("unused", c["reason"])

    def test_days_of_the_week(self):                  # the policy covers weekdays only
        self.assertEqual(verdict("Our support team is available 24/7 by phone."), CONTRADICTED)
        self.assertEqual(verdict("Phone support runs 9am to 6pm, Monday to Friday."), SUPPORTED)

    def test_price_where_the_policy_says_free(self):
        self.assertEqual(verdict("Exchanges for damaged items cost $5."), CONTRADICTED)

    def test_wrong_figure_in_loose_wording(self):
        self.assertEqual(verdict("Refunds go back to your card within 3 business days."), CONTRADICTED)

    def test_opposite_limit(self):
        self.assertEqual(verdict("Items can be returned after 30 days of delivery."), CONTRADICTED)


class TestUnderstanding(unittest.TestCase):
    def test_paraphrase_and_units(self):             # sent back / a month / products
        self.assertEqual(verdict("Most products can be sent back within a month of delivery for a full refund."), SUPPORTED)

    def test_negated_limit_is_the_same_rule(self):   # can't ... after 30 == can ... within 30
        self.assertEqual(verdict("Items cannot be returned after 30 days of delivery."), SUPPORTED)

    def test_amount_checked_against_limit(self):     # $75 > $50
        self.assertEqual(verdict("A $75 order qualifies for free return shipping."), SUPPORTED)
        self.assertEqual(verdict("A $20 order qualifies for free return shipping."), CONTRADICTED)

    def test_added_figure_is_partial(self):
        self.assertEqual(verdict("Damaged items can be exchanged for a replacement at no extra cost in 2 days."), PARTIAL)

    def test_off_topic(self):
        c = first("Our CEO founded the company in 2015.")
        self.assertEqual(c["verdict"], UNSUPPORTED)
        self.assertTrue(c["off_topic"])
        self.assertEqual(check(REFERENCE, "The new app has a dark mode.")["overall"], "off_topic")

    def test_greetings_are_not_claims(self):
        report = check(REFERENCE, "Thanks for reaching out! Gift cards cannot be returned. Hope this helps!\nAgent: Thanks for calling!")
        self.assertEqual(len(report["claims"]), 1)
        self.assertTrue(report["gate"]["pass"])


class TestScale(unittest.TestCase):
    def test_policy_buried_in_a_large_document(self):
        import random
        rng = random.Random(3)
        words = "shipping refund warranty account invoice voucher member delivery courier parcel order".split()
        noise = "\n".join(f"Clause {i}: {rng.choice(words)} {rng.choice(words)} rules apply for {rng.randint(2, 90)} days."
                          for i in range(3000))
        answer = (Path(__file__).resolve().parent.parent / "data" / "sample_answer.txt").read_text(encoding="utf-8")
        small, big = check(REFERENCE, answer), check(noise + "\n" + REFERENCE + "\n" + noise, answer)
        self.assertEqual([c["verdict"] for c in big["claims"]], [c["verdict"] for c in small["claims"]])


class TestReport(unittest.TestCase):
    def test_spans_point_into_the_answer(self):
        answer = "Hi there!  Return shipping is free for orders over $50, and refunds take 5 business days.\nGift cards cannot be returned."
        for c in check(REFERENCE, answer)["claims"]:
            self.assertEqual(answer[c["start"]:c["end"]], c["claim"])

    def test_required_facts(self):
        report = check(REFERENCE, "You can return items within 30 days of delivery for a full refund.",
                       required=["Items must be unused and in their original packaging.",
                                 "Customers can return most items within 30 days."])
        self.assertEqual(report["missing_required"], ["Items must be unused and in their original packaging."])
        self.assertFalse(report["gate"]["pass"])

    def test_gates(self):
        answer = "Refunds are issued within 5 business days, usually by bank transfer."
        self.assertFalse(check(REFERENCE, answer, gate="strict")["gate"]["pass"])
        self.assertTrue(check(REFERENCE, answer, gate="lenient")["gate"]["pass"])

    def test_empty_inputs(self):
        self.assertEqual(check(REFERENCE, "")["overall"], "empty")
        self.assertEqual(check("", "Gift cards can be returned.")["claims"], [])

    def test_baseline_config_still_runs(self):
        self.assertIn(verdict("Gift cards cannot be returned.", cfg=Config.baseline()), (SUPPORTED, PARTIAL))


if __name__ == "__main__":
    unittest.main()
