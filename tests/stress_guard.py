"""Opt-in Linux stress run. RT_GUARD may name the release monitor.

RT_GUARD=build/rt-guard python3 tests/stress_guard.py -v
"""

import os
import random
import statistics
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import test_guard as guard


class Stress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        guard.GuardTests.setUpClass()
        cls.addClassCleanup(guard.GuardTests.doClassCleanups)
        cls.suite = guard.GuardTests()

    def setUp(self):
        self.fd_count = len(os.listdir("/proc/self/fd"))

    def tearDown(self):
        self.assertEqual(len(os.listdir("/proc/self/fd")), self.fd_count)

    def test_short_lived_processes(self):
        def start_one(_):
            result = self.suite.invoke(["/bin/true"], timeout=5000, grace=10)
            self.assertEqual((result.kind, result.code, result.out, result.err), ("exit", 0, b"", b""))
            return result.elapsed_us

        for jobs, count in ((1, 512), (4, 4096)):
            start = time.monotonic()
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                samples = sorted(pool.map(start_one, range(count)))
            duration = time.monotonic() - start
            print(
                f"\n{count} /bin/true, jobs={jobs}, wall={duration:.3f}s, "
                f"rate={count / duration:.0f}/s, monitor p50={statistics.median(samples):.0f}us, "
                f"p95={samples[int(0.95 * count)]}us, p99={samples[int(0.99 * count)]}us",
                flush=True,
            )

    def test_overlapping_detached_families(self):
        def family(index):
            with tempfile.TemporaryDirectory() as tmp:
                ready = Path(tmp) / "ready"
                mode = ("exit", "signal", "wait")[index % 3]
                command = self.suite.command(
                    guard.python(guard.FAMILY, mode, str(ready)), timeout=3000, grace=index % 5
                )
                with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    if mode == "wait":
                        guard.wait_for_file(ready)
                        proc.terminate()
                    out, err = proc.communicate(timeout=7)
                    self.assertEqual((proc.returncode, err), (0, b""))
                result = self.suite.frame(out)
                self.suite.assert_family_gone(result.out)
                self.assertEqual(result.kind, {"exit": "exit", "signal": "signal", "wait": "cancel"}[mode])

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(family, range(120)))
        print("\n120 four-process families checked for live and zombie descendants", flush=True)

    def test_randomized_capture_boundaries(self):
        rng = random.Random(20261219)
        for _ in range(100):
            limit = rng.randrange(1, 100000)
            chunks = [rng.randrange(1, 35000) for _ in range(rng.randint(1, 10))]
            data = b"".join(bytes([j]) * size for j, size in enumerate(chunks))
            program = (
                f"import os\nfor j,c in enumerate({chunks}):\n"
                " os.write(1,bytes([j])*c)\n os.write(2,bytes([j^255])*c)"
            )
            result = self.suite.invoke(guard.python(program), limit=limit)
            head = limit // 2
            expected = data if len(data) <= limit else data[:head] + data[head - limit :]
            self.assertEqual(result.out, expected)
            self.assertEqual(result.err, bytes((x ^ 255) for x in expected))
            self.assertEqual((result.out_total, result.err_total), (len(data), len(data)))


if __name__ == "__main__":
    unittest.main()
