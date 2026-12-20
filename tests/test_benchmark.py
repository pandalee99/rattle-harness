"""Exercise timing and accounting with real children and independent evidence."""

import hashlib
import json
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import benchmark  # noqa: E402
import check_upstream  # noqa: E402


class BenchObserver(unittest.TestCase):
    def test_exit_streams_and_signal(self):
        command = ["sh", "-c", "printf 'a\\000b'; printf 'diagnostic\\n' >&2; exit 13"]
        metrics, out, err = benchmark.measure(command)
        self.assertEqual((metrics["exit_code"], out, err), (13, b"a\0b", b"diagnostic\n"))
        self.assertGreater(metrics["wall_s"], 0)
        killed, _, _ = benchmark.measure(["sh", "-c", "kill -TERM $$"])
        self.assertEqual(killed["exit_code"], -signal.SIGTERM)

    def test_small_workload_has_its_own_memory_high_water_mark(self):
        parent = bytearray(32 << 20)
        small, _, _ = benchmark.measure(["/usr/bin/true"])
        self.assertEqual(small["exit_code"], 0)
        self.assertLess(small["maxrss_kib"] * 1024, len(parent))
        large, _, _ = benchmark.measure([sys.executable, "-c", "x = bytearray(40 << 20)"])
        self.assertEqual(large["exit_code"], 0)
        self.assertGreater(large["maxrss_kib"] * 1024, len(parent))

    def test_observer_has_a_deadline(self):
        with self.assertRaises(TimeoutError):
            benchmark.measure(["sleep", "60"], limit=0.1)


class Workloads(unittest.TestCase):
    def test_disjoint_crates_cover_separate_inputs_and_preserve_each_serial_measurement(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root)
            for start in (0, 8):
                directory = p / f"scale_{start}"
                directory.mkdir()
                benchmark.source(directory, 8, "tiny", start=start)
                text = (directory / "src/lib.rt").read_text()
                for i in range(16):
                    self.assertEqual(f"check_{i}()" in text, start <= i < start + 8)
        first = dict(wall_s=1.0, user_s=0.4, system_s=0.1, maxrss_kib=100, exit_code=0)
        last = dict(wall_s=2.0, user_s=1.1, system_s=0.2, maxrss_kib=87, exit_code=0)
        outputs = [(r, b"1 passed, 0 failed\n", b"") for r in (first, last)]
        with patch.object(benchmark, "upstream", side_effect=outputs):
            metrics, _, _ = benchmark.upstream_batch(["first", "second"], 2)
        self.assertEqual(metrics["invocations"], (first, last))
        self.assertEqual(metrics["maxrss_kib"], 100)
        self.assertEqual((metrics["wall_s"], metrics["user_s"], metrics["system_s"]), (3, 1.5, 0.3))
        second = benchmark.common.Suite("second", Path("list"), Path("plain"), Path("io"))
        for bad in [(last, b"0 passed, 0 failed\n", b""), (last | {"exit_code": 1}, *outputs[-1][1:])]:
            with patch.object(benchmark, "upstream", side_effect=[outputs[0], bad]):
                with self.assertRaises(AssertionError):
                    benchmark.upstream_batch(["first", second], 2)

    def test_generated_series_have_distinct_cases_and_reproducible_sources(self):
        with tempfile.TemporaryDirectory() as temporary:
            for name in ("tiny", "ledger"):
                runs = []
                for run in (0, 1):
                    package = Path(temporary) / f"{name}_{run}"
                    package.mkdir()
                    label = benchmark.source(package, 3, name)
                    self.assertEqual(label, f"//{package.name}:many_test")
                    code = (package / "src/lib.rt").read_text()
                    build = (package / "BUILD.bazel").read_text()
                    runs.append((code, build))
                    self.assertEqual(code.count("#[test]\nfn check_"), 3)
                    self.assertEqual("//examples/ledger:ledger" in build, name == "ledger")
                    for i in range(3):
                        expression = (
                            f"check_block({i})" if name == "ledger" else f"assert_eq!(twice({i}), {i * 2})"
                        )
                        self.assertIn(f"fn check_{i}() {{ {expression}; }}", code)
                self.assertEqual(runs[0], runs[1])

    def test_synthetic_load_cannot_be_mislabeled_a_ledger_run(self):
        result = subprocess.run(
            [sys.executable, "-B", benchmark.__file__, "--stress", "2", "--workload", "ledger"],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"--workload requires --real N", result.stderr)
        result = subprocess.run(
            [sys.executable, "-B", benchmark.__file__, "--real", "5", "--suites", "2"],
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"divisible", result.stderr)


class NativeComparison(unittest.TestCase):
    def test_a_passed_bazel_target_still_needs_the_same_runfiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            launcher = folder / "test.sh"
            launcher.write_bytes(b'#!/bin/sh\nexec bazel/run_tests.sh p i m "$@"\n')
            root = folder / "test.sh.runfiles/_main"
            root.mkdir(parents=True)
            suite = {"label": "//pkg:test"}
            for kind in ["plain", "io", "manifest"]:
                data = kind.encode()
                (root / kind[0]).write_bytes(data)
                suite[kind + "_sha256"] = hashlib.sha256(data).hexdigest()
            file = {
                "name": "pkg/test.sh",
                "uri": launcher.as_uri(),
                "digest": hashlib.sha256(launcher.read_bytes()).hexdigest(),
            }
            events = [
                {
                    "id": {"targetCompleted": {"label": suite["label"]}},
                    "completed": {
                        "success": True,
                        "outputGroup": [{"name": "default", "inlineFiles": [file]}],
                    },
                },
                {
                    "id": {"buildFinished": {}},
                    "finished": {"overallSuccess": True, "exitCode": {"name": "SUCCESS"}},
                    "lastMessage": True,
                },
            ]

            def compare():
                results = {suite["label"]: {"status": "PASSED"}}
                check_upstream.reconcile_artifacts(map(json.dumps, events), results, [], [suite])

            compare()
            (root / "i").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "io_sha256 changed"):
                compare()
            launcher.write_bytes(b"#!/bin/sh\nexit 0\n")
            with self.assertRaisesRegex(ValueError, "changed launcher"):
                compare()

    def test_only_one_fresh_passing_attempt_per_expected_label(self):
        name = "//:case"
        identity = {"label": name, "configuration": {"id": "a" * 64}}
        result = {
            "id": {"testResult": dict(identity, run=1, attempt=1, shard=1)},
            "testResult": {"status": "PASSED"},
        }
        summary = {
            "id": {"testSummary": identity},
            "testSummary": {"overallStatus": "PASSED", "totalRunCount": 1},
        }
        finish = {
            "id": {"buildFinished": {}},
            "finished": {"overallSuccess": True, "exitCode": {"name": "SUCCESS"}},
            "lastMessage": True,
        }

        def read(*events):
            return check_upstream.native_results(map(json.dumps, [*events, finish]), [name])

        self.assertEqual(list(read(result, summary)), [name])
        for incomplete in ([], [result], [summary], [result, result, summary], [result, summary, summary]):
            with self.assertRaises(ValueError):
                read(*incomplete)
        for wrong in [
            {"cachedLocally": True},
            {"executionInfo": {"cachedRemotely": True}},
            {"status": "FLAKY"},
            {"status": "FAILED"},
        ]:
            with self.assertRaises(ValueError):
                read(result | {"testResult": result["testResult"] | wrong}, summary)
        with self.assertRaises(ValueError):
            read(result | {"id": {"testResult": dict(result["id"]["testResult"], attempt=2)}}, summary)


if __name__ == "__main__":
    unittest.main()
