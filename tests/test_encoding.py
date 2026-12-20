"""Byte-for-byte compatibility and bounded memory for streamed report JSON."""

import base64
import json
import signal
import sys
import tempfile
import tracemalloc
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import common  # noqa: E402
import processes  # noqa: E402
import reports  # noqa: E402


class EncodingTests(unittest.TestCase):
    def assert_encoding(self, value):
        expected = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        chunks = list(reports._json_chunks(value))
        self.assertTrue(all(chunk.isascii() and 0 < len(chunk) <= 65536 for chunk in chunks))
        self.assertEqual("".join(chunks), expected)

    def test_scalar_spelling_container_order_and_shared_objects(self):
        shared = [None, True, False, -(1 << 63), (1 << 64) - 1, 1e-305, -0.0, 1e100, signal.SIGTERM]
        for value in (None, "", 12, False, {}, [], (), *shared):
            self.assert_encoding(value)
        self.assert_encoding({"z": [shared, shared], "a": (), 7: True, 1.25: None, False: 0, None: 9})

    def test_escaping_on_fragment_and_final_newline_boundaries(self):
        special = "".join(chr(i) for i in range(256)) + '中🌍\u2028\u2029\ud800!\udfff"\\'
        for length in (4095, 4096, 4097, 65532, 65533, 65534, 65535, 65536, 65537, 131071):
            with self.subTest(length=length):
                text = "x" * length
                self.assert_encoding(text)
                self.assert_encoding({"first": 1, text + special: text + special, "last": [special]})
        # A literal UTF-16 surrogate pair straddles two encoded fragments.
        self.assert_encoding(" " * 4095 + "\ud83d\udc4b" + "\0" * 65536)

    def test_truncated_binary_capture_preserves_gap_and_raw_bytes(self):
        raw = b"x" * 4095 + b"\xc3\xa9" + b"y" * 4095
        observed = processes.Observation("exit", 51, 1, 1, 0, len(raw) + 8, b"", raw)
        process = reports.LogBudget().capture(observed, "plain", "return_error")
        self.assertTrue(process["stderr_truncated"])
        self.assertIn("8 bytes omitted", process["stderr"])
        self.assertEqual(base64.b64decode(process["stderr_base64"]), raw)
        self.assert_encoding(process)

    def test_cycles_invalid_keys_nonfinite_numbers_and_unsupported_types(self):
        cycle = {}
        cycle["self"] = [cycle]
        with self.assertRaises(ValueError):
            list(reports._json_chunks(cycle))
        for number in (float("inf"), -float("inf"), float("nan")):
            for value in ({"results": [number]}, {number: "key"}):
                with self.assertRaises(ValueError):
                    list(reports._json_chunks(value))
        for value in ({("unsupported",): 1}, [b"raw"]):
            with self.assertRaises(TypeError):
                list(reports._json_chunks(value))

    def test_single_unicode_log_does_not_allocate_its_escaped_length(self):
        value = "🌍" * (1 << 20)  # Twelve MiB when escaped.
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            initial = tracemalloc.get_traced_memory()[0]
            length = sum(map(len, reports._json_chunks(value)))
            peak = tracemalloc.get_traced_memory()[1] - initial
        finally:
            if not tracing:
                tracemalloc.stop()
        self.assertEqual(length, 12 * len(value) + 3)
        self.assertLess(peak, 4 << 20)

    def test_cancel_inside_one_log_discards_staged_file(self):
        interrupt = common.Interrupt()
        calls = 0

        def check():
            nonlocal calls
            calls += 1
            if calls == 2:
                interrupt.signum = signal.SIGTERM
            interrupt.check()

        # Reaching the final field would raise ValueError instead of cancellation.
        data = {"log": "\0" * (1 << 20), "later": float("nan")}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "state"
            path.write_text("last complete run")
            with self.assertRaises(common.Problem) as caught:
                with common.staged_file(path, lambda stream: reports._json(stream, data, check)):
                    self.fail("cancelled write was staged")
            self.assertEqual(caught.exception.code, 143)
            self.assertEqual(calls, 2)
            self.assertEqual(path.read_text(), "last complete run")
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
