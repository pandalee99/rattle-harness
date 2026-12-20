"""Check the host's independent panic evidence validation without a native build."""

import random
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from runner import _panic_evidence  # noqa: E402


def reference(data, expected):
    """Small-input oracle for the marker precedence in catalog/src/messages.rt."""
    data = data.removesuffix(b"\n")
    marker = rb"panicked(?:: | at [^\n]*:\n)"
    headers = list(re.finditer(rb"^" + marker, data, re.MULTILINE))
    match = headers[-1] if headers else re.search(marker, data)
    return match is not None and expected in data[match.end() :]


class PanicEvidence(unittest.TestCase):
    def test_payload_boundaries(self):
        data = b"panicked: earlier\n\n\npanicked at src/main.rt:3:2:\nactual\xff\x00\nmessage\n"
        self.assertTrue(_panic_evidence(data, b"actual\xff\x00\nmessage"))
        for excluded in (b"earlier", b"src/main.rt", b"message\n"):
            self.assertFalse(_panic_evidence(data, excluded))
        self.assertTrue(_panic_evidence(b"panicked: a\n\n", b"a\n"))
        self.assertFalse(_panic_evidence(b"panicked at missing:\n", b"missing"))
        self.assertFalse(_panic_evidence(b"panicked at bad:\r\nmessage\n", b"message"))

    def test_embedded_markers(self):
        # An embedded marker is a fallback only when no line begins with a header.
        self.assertTrue(_panic_evidence(b"panicked: keep\n\nnoise panicked: incidental\n", b"keep"))
        self.assertTrue(_panic_evidence(b"headpanicked: first\nlogpanicked: second\n", b"first"))
        self.assertFalse(_panic_evidence(b"headpanicked: first\n\npanicked: second\n", b"first"))
        data = b"noise panicked at file panicked: misleading:\nok\n"
        self.assertFalse(_panic_evidence(data, b"misleading"))
        self.assertTrue(_panic_evidence(data, b"ok"))
        self.assertTrue(_panic_evidence(b"panicked at bad panicked: fallback\n", b"fallback"))

    def test_generated_binary_logs(self):
        rng = random.Random(0x52544831)
        pieces = (
            b"panicked: ",
            b"panicked at ",
            b"panicked",
            b":\n",
            b":\n\n",
            b"\n",
            b"\n\n\n",
            b"\r",
            b"\x00",
            b"\xff",
            b"abc",
            b"::",
            b" ",
        )
        for _ in range(10_000):
            data = b"".join(rng.choices(pieces, k=rng.randrange(24)))
            start = rng.randrange(len(data)) if data else 0
            expected = data[start : start + rng.randrange(1, 16)] or b"empty"
            self.assertEqual(_panic_evidence(data, expected), reference(data, expected), (data, expected))

    def test_marker_free_lines_do_not_require_per_line_searches(self):
        class CountedBytes(bytes):
            searches = 0

            def find(self, *args):
                self.searches += 1
                return super().find(*args)

        # Count calls instead of benchmarking the speed of a shared CI worker.
        def searches(lines):
            log = CountedBytes(b"panicked: old\n" + b"\n" * lines + b"panicked at new:\nvalue\n")
            self.assertFalse(_panic_evidence(log, b"old"))
            self.assertTrue(_panic_evidence(log, b"value"))
            return log.searches

        self.assertLessEqual(searches(1 << 20), searches(1) + 2)


if __name__ == "__main__":
    unittest.main()
