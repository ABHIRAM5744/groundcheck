"""Regression guards on the measured quality. If a change drops these numbers,
the change made the checker worse on data it was not tuned on."""
import unittest

from groundcheck import evaluate, stress


class TestEvaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test = evaluate.evaluate("test")
        cls.dev = evaluate.evaluate("dev")

    def test_held_out_quality(self):
        full = self.test["full"]
        self.assertGreaterEqual(full["binary"]["recall"], 0.90)     # catches wrong claims
        self.assertGreaterEqual(full["binary"]["precision"], 0.65)  # false alarms on new wordings are the known weak spot
        self.assertGreaterEqual(full["accuracy"], 0.54)

    def test_development_quality(self):
        full = self.dev["full"]
        self.assertGreaterEqual(full["accuracy"], 0.88)
        self.assertGreaterEqual(full["binary"]["precision"], 0.95)

    def test_every_step_beats_word_overlap(self):
        for split in (self.dev, self.test):
            full = split["ablation"]["full"]
            base = split["ablation"]["baseline (words only)"]
            self.assertGreater(full["macro_f1"], base["macro_f1"])
            self.assertGreater(full["accuracy"], base["accuracy"])

    def test_confusion_matrix_adds_up(self):
        m = self.test["full"]["confusion"]
        self.assertEqual(sum(sum(r.values()) for r in m.values()), self.test["full"]["n"])


class TestStress(unittest.TestCase):
    def test_broken_answers_are_caught(self):
        r = stress.run()
        self.assertGreaterEqual(r["caught"] / r["tried"], 0.95)
        self.assertLessEqual(len(r["false_alarms"]), 1)


if __name__ == "__main__":
    unittest.main()
