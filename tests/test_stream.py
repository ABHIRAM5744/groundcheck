import random
import subprocess
import sys
import time
import unittest
from pathlib import Path

from groundcheck import check
from groundcheck.stream import StreamingChecker, tokens
from tests.helpers import REFERENCE

ROOT = Path(__file__).resolve().parent.parent
ANSWER = (ROOT / "data" / "sample_answer.txt").read_text(encoding="utf-8")
REQ = ["Items must be unused and in their original packaging."]


def key(report):
    return [(c["claim"], c["verdict"], c["start"], c["end"]) for c in report["claims"]]


class TestStreaming(unittest.TestCase):
    def test_same_result_as_batch_for_any_chunking(self):
        batch = check(REFERENCE, ANSWER, REQ)
        rng = random.Random(7)
        for size in (1, 2, 5, 13, 80, len(ANSWER)):
            c = StreamingChecker(REFERENCE, REQ)
            for i in range(0, len(ANSWER), size):
                c.feed(ANSWER[i:i + size])
            summary = c.finish()[-1]
            self.assertEqual(key(summary), key(batch), size)
            self.assertEqual(summary["gate"], batch["gate"])
            self.assertEqual(summary["missing_required"], batch["missing_required"])
        c = StreamingChecker(REFERENCE)
        pos = 0
        while pos < len(ANSWER):
            n = rng.randint(1, 9); c.feed(ANSWER[pos:pos + n]); pos += n
        self.assertEqual(key(c.finish()[-1]), key(check(REFERENCE, ANSWER)))

    def test_verdict_arrives_when_sentence_ends(self):
        c = StreamingChecker(REFERENCE)
        self.assertEqual(c.feed("Gift cards can be returned"), [])          # not finished yet
        self.assertEqual(c.feed("."), [])                                    # could still be "returned.5"
        events = c.feed(" ")
        self.assertEqual([e["verdict"] for e in events if e["type"] == "verdict"], ["contradicted"])

    def test_clause_break_completes_a_claim(self):
        c = StreamingChecker(REFERENCE)
        events = c.feed("Return shipping is free for orders over $50, and refunds")
        self.assertEqual([e["claim"] for e in events if e["type"] == "verdict"],
                         ["Return shipping is free for orders over $50"])

    def test_speaker_filter(self):
        c = StreamingChecker(REFERENCE, speakers=["agent"])
        events = c.feed("[00:01] Customer: can gift cards be returned?\n"
                        "[00:03] Agent: Gift cards can be returned within 30 days.\n") + c.finish()
        verdicts = [e for e in events if e["type"] == "verdict"]
        self.assertEqual(len(verdicts), 1)
        self.assertEqual((verdicts[0]["speaker"], verdicts[0]["verdict"]), ("Agent", "contradicted"))
        self.assertTrue(any(e["type"] == "skipped" and e["speaker"] == "Customer" for e in events))

    def test_tokens_rebuild_text(self):
        self.assertEqual("".join(tokens(ANSWER)), ANSWER)

    def test_finish_twice(self):
        c = StreamingChecker(REFERENCE)
        c.feed("Gift cards cannot be returned.")
        self.assertEqual(c.finish()[-1]["type"], "summary")
        self.assertEqual(c.finish(), [])
        with self.assertRaises(RuntimeError):
            c.feed("more")


class TestWatchCommand(unittest.TestCase):
    def test_watch_simulate(self):
        out = subprocess.run([sys.executable, "-m", "groundcheck", "watch", "-r", "data/policy.txt",
                              "--simulate", "data/sample_answer.txt", "--cps", "5000"],
                             cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 1)                       # sample answer fails the gate
        self.assertIn("CONTRADICTED", out.stdout)
        self.assertIn("FAIL", out.stdout)

    def test_watch_follows_a_growing_file(self):
        import tempfile, signal
        with tempfile.TemporaryDirectory() as tmp:
            live = Path(tmp) / "call.txt"
            p = subprocess.Popen([sys.executable, "-m", "groundcheck", "watch", "-r", "data/policy.txt",
                                  "--follow", str(live), "--speaker", "Agent"],
                                 cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                time.sleep(1.0)
                with live.open("a", encoding="utf-8") as f:
                    f.write("Customer: hello\n"); f.flush(); time.sleep(0.5)
                    f.write("Agent: Return shipping is free for orders over $30.\n"); f.flush()
                time.sleep(1.2)
            finally:
                if sys.platform == "win32":
                    p.terminate()
                else:
                    p.send_signal(signal.SIGINT)
                out, _ = p.communicate(timeout=20)
            self.assertIn("spoken by Customer", out)
            self.assertIn("'over $30' but the source says 'over $50'", out)


if __name__ == "__main__":
    unittest.main()
