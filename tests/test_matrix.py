"""Exercise the full CLI across independent sharded workers and a subsequent fix.

The C peer supplies controlled protocol observations, including genuine SIGILLs.
Set RATTLE_MATRIX_CASES=50000 for the longer resource and recovery check.
"""

import hashlib
import json
import os
import signal
import subprocess
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from test_cli import Fixture, environment

SHARDS = 4
JOBS = 4
# Each tuple describes the wait observations for one complete logical attempt.
EXPECTED = {
    "toggle": ("failed", [(51,), (51,)]),
    "skip ignored": ("ignored", []),
    "panic panics 746f74616c": ("passed", [(-4,)]),
    "iofail": ("flaky", [(52, 51), (52, 50)]),
    "flaky": ("flaky", [(51,), (50,)]),
    "io": ("passed", [(52, 50)]),
    "ok": ("passed", [(50,)]),
}


def probe(i):
    # Put at least one failure on every worker. The coprime periods produce
    # different mixtures of statuses, routing and retries in each partition.
    for period, item in zip((251, 29, 31, 37, 41, 43), list(EXPECTED)[:-1], strict=True):
        if i % period < (SHARDS if item == "toggle" else 1):
            return item
    return "ok"


def sample(pid, peaks):
    """Read only the CLI's own /proc data. Do not sum RSS across processes."""
    task = Path(f"/proc/{pid}")
    try:
        status = (task / "status").read_text().splitlines()
        hwm = next((int(line.split()[1]) for line in status if line.startswith("VmHWM:")), None)
        fds = len(os.listdir(task / "fd"))
        children = (task / f"task/{pid}/children").read_text().split()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        # An unprivileged observer can lose access to /proc/PID/fd for
        # a moment during exec or exit. Never invent a zero sample.
        peaks["incomplete_samples"] += 1
        return
    if hwm is None or not fds:
        peaks["incomplete_samples"] += 1
        return
    peaks["samples"] += 1
    peaks["host_hwm_kib"] = max(peaks["host_hwm_kib"], hwm)
    peaks["host_fds"] = max(peaks["host_fds"], fds)
    peaks["direct_children"] = max(peaks["direct_children"], len(children))


def measurements():
    return {"host_hwm_kib": 0, "host_fds": 0, "direct_children": 0, "samples": 0, "incomplete_samples": 0}


def sample_worker(proc, peaks):
    # Linux walks /proc/.../children one PID at a time. A running worker
    # can reap one supervisor and launch its replacement during that walk.
    # Stop only this test's CLI so the child list stays fixed. Its children
    # may exit, but they remain waitable until the CLI resumes.
    deadline = time.monotonic() + 3
    try:
        proc.send_signal(signal.SIGSTOP)
        # Leave the exit status for Popen.wait(), even if the CLI exits
        # between sending SIGSTOP and observing it.
        flags = os.WSTOPPED | os.WEXITED | os.WNOWAIT | os.WNOHANG
        while proc.returncode is None:
            event = os.waitid(os.P_PID, proc.pid, flags)
            if event is not None:
                if event.si_code == os.CLD_STOPPED:
                    sample(proc.pid, peaks)
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("CLI did not stop for the resource sample")
            time.sleep(0.0001)
    finally:
        proc.send_signal(signal.SIGCONT)


class Sampling(unittest.TestCase):
    def test_denied_snapshot_does_not_contaminate_the_next_sample(self):
        peaks = measurements()
        with patch("os.listdir", side_effect=PermissionError):
            sample(os.getpid(), peaks)
        self.assertEqual(peaks, measurements() | {"incomplete_samples": 1})
        sample(os.getpid(), peaks)
        self.assertEqual(peaks["samples"], 1)
        self.assertGreater(peaks["host_hwm_kib"], 0)
        self.assertGreater(peaks["host_fds"], 0)

    def test_worker_resumes_after_a_failed_sample(self):
        with subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                with patch("os.listdir", side_effect=OSError("observation failed")):
                    with self.assertRaisesRegex(OSError, "observation failed"):
                        sample_worker(proc, measurements())
                self.assertEqual(proc.communicate(b"resumed", timeout=3)[0], b"resumed")
            finally:
                proc.kill()


class Matrix(Fixture):
    def command(self, name, expected, command, *flags, fixed=False):
        env = environment()
        if fixed:
            env.update(FIXTURE_FIXED="1", FIXTURE_LOG=str(self.log))
        path = self.root / f"{name}.json"
        args = [self.cli, command, *flags, "-q", "--json", path]
        peaks = measurements()
        start = time.monotonic()
        trace = self.root / f"{name}.log"
        with (
            trace.open("wb") as log,
            subprocess.Popen(args, cwd=self.root, env=env, stdout=subprocess.DEVNULL, stderr=log) as proc,
        ):
            try:
                while proc.poll() is None:
                    sample_worker(proc, peaks)
                    if time.monotonic() - start > 600:
                        self.fail(f"{name} stalled")
                    time.sleep(0.02)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        self.assertEqual(proc.returncode, expected, trace.read_text()[-3000:])
        self.assertGreater(peaks["samples"], 0, f"no complete /proc sample for {name}: {peaks}")
        peaks.update(name=name, wall_s=round(time.monotonic() - start, 3), exit_code=proc.returncode)
        peaks["json_bytes"] = path.stat().st_size
        self.assertLessEqual(peaks["direct_children"], JOBS + 1)
        return peaks

    def test_concurrent_shards_cover_every_identity_and_recover_after_failure(self):
        size = int(os.environ.get("RATTLE_MATRIX_CASES", "512"))
        self.assertGreaterEqual(size, 256)
        with self.manifest.open("w") as catalog:
            for i in range(size):
                catalog.write(f"{i:016x} sample::m{i}::{probe(i)}\n")
        plan = self.root / "plan.json"
        metrics = [self.command("plan", 0, "list", *self.source)]

        def worker(i):
            return self.command(
                f"worker-{i}",
                1,
                "run",
                *self.source,
                "--shard",
                f"{i}/{SHARDS}",
                "-j",
                str(JOBS),
                "--seed",
                "735",
                "--no-state",
                "--retries",
                "1",
            )

        with ThreadPoolExecutor(max_workers=SHARDS) as pool:
            metrics.extend(pool.map(worker, range(SHARDS)))
        paths = [self.root / f"worker-{i}.json" for i in reversed(range(SHARDS))]
        metrics.append(self.command("missing", 3, "merge", "--plan", plan, *paths[1:]))
        missing = json.loads((self.root / "missing.json").read_bytes())
        self.assertEqual(missing["problem"]["kind"], "shard_evidence")
        self.assertEqual(missing["tests"], [])
        self.assertFalse(self.state.exists())
        index = self.root / "failed-index.json"
        metrics.append(self.command("combined", 1, "merge", "--plan", plan, *paths, "--state", index))
        combined = self.root / "combined.json"
        report = json.loads(combined.read_bytes())
        self.assertIsNone(report["problem"])
        self.assertEqual(len(report["tests"]), size)
        self.assertEqual(report["merge"]["plan_sha256"], hashlib.sha256(plan.read_bytes()).hexdigest())
        totals = Counter()
        failures = []
        for i, test in enumerate(report["tests"]):
            item = probe(i)
            status, expected = EXPECTED[item]
            self.assertEqual(test["id"], f"{i:016x}")
            self.assertEqual(test["name"], f"sample::m{i}::{item.split()[0]}")
            self.assertEqual(test["status"], status)
            if status == "failed":
                failures.append(test["id"])
            observed = []
            for attempt in test["attempts"]:
                children = attempt["processes"]
                self.assertEqual([p["route"] for p in children], ["plain", "io"][: len(children)])
                self.assertTrue(all(p["kind"] in ("exit", "signal") for p in children))
                observed.append(tuple(-p["code"] if p["kind"] == "signal" else p["code"] for p in children))
                totals["processes"] += len(children)
            self.assertEqual(observed, expected)
            totals["attempts"] += len(observed)
            totals[status] += 1
        for key in ("passed", "failed", "flaky", "ignored", "attempts"):
            self.assertEqual(totals[key], report["summary"][key])
        del report
        self.assertEqual([t["id"] for t in json.loads(index.read_bytes())["failures"]], failures)
        for name, evidence in (("from-report", combined), ("from-index", index)):
            self.log.unlink(missing_ok=True)
            metrics.append(
                self.command(name, 0, "rerun", *self.source, "--from", evidence, "-j", str(JOBS), fixed=True)
            )
            recovery = json.loads((self.root / f"{name}.json").read_bytes())
            self.assertEqual([t["id"] for t in recovery["tests"]], failures)
            self.assertEqual(recovery["summary"]["passed"], len(failures))
            self.assertEqual(len(self.log.read_text().splitlines()), len(failures))
            self.assertEqual(json.loads(self.state.read_bytes())["failures"], [])
        result = {
            "source": "synthetic C protocol peer",
            "cases": size,
            "shards": SHARDS,
            "jobs_per_worker": JOBS,
            "observed": dict(totals),
            "recovered": len(failures),
            "index_bytes": index.stat().st_size,
            "sample_interval_ms": 20,
            "processes": metrics,
        }
        print(f"\n{size} cases, {totals['processes']} processes, {len(failures)} repaired, no lost cases")
        if os.environ.get("RATTLE_EVIDENCE"):
            destination = Path(os.environ["RATTLE_EVIDENCE"]) / "resources"
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "matrix.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main()
