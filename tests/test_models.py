"""Deterministic differential checks against the compiled Rattle engine.

The oracles here use test data only. They never participate in CLI execution.
Each seed produces a complete input transcript and independently expected
output. On a mismatch the failing seed is sufficient to replay the session.
"""

from __future__ import annotations

import collections
import fnmatch
import itertools
import os
import random
import subprocess
import unittest

import test_rth as protocol

frame = protocol.frame


def schedule(seed, *, review_policy=None):
    rng = random.Random(seed)
    size = rng.randrange(8, 80)
    jobs = rng.choice((1, 2, 4, 8, 16))
    limit = rng.randrange(4)
    fast, strict = (seed >> 1) & 1, seed & 1
    stop_at = rng.randrange(1, size) if seed % 5 == 0 else -1
    if review_policy is not None:
        limit, fast, strict = review_policy
        stop_at = -1  # A cancelled run is never an input to reconciliation.
    send = [protocol.config(jobs=jobs, retries=limit, fast=fast, strict=strict)]
    want = [frame("PLAN", size, size, size)]
    waiting = collections.deque()
    active = {}
    ends = collections.Counter()
    for i in range(size):
        ignored = rng.randrange(9) == 0
        name = f"queue::case_{i}"
        send.append(frame("T", 0, f"{i:x} {name}" + (" ignored" if ignored else "")))
        want.append(frame("CASE", i, 0, f"{i:016x}", name, int(ignored), 0, ""))
        if ignored:
            ends["ignored"] += 1
            want.append(frame("SKIP", i, "ignored"))
        else:
            waiting.append(i)
    send.append("BEGIN")

    def admit(i, attempt, route):
        active[i] = (attempt, route)
        want.append(frame("RUN", i, attempt, route))

    stopped = cancelled = False
    events = 0
    while True:
        while waiting and len(active) < jobs and not stopped:
            admit(waiting.popleft(), 1, "plain")
        if not active:
            break
        want.append("WAIT")
        if events == stop_at:
            send.append("STOP")
            want.append("WAIT")
            cancelled = stopped = True
        # Choose a completion independently of dispatch order.
        i = rng.choice(list(active))
        attempt, route = active.pop(i)
        kind, code, outcome = rng.choice(
            [
                ("exit", 50, "passed"),
                ("exit", 50, "passed"),
                ("exit", 51, "return_error"),
                ("exit", 132, "unexpected_exit"),
                ("signal", 5, "trap"),
                ("signal", 4, "panic"),
                ("timeout", 0, "timeout"),
                ("exit", 52, "dispatch_io" if route == "plain" else "unknown_id"),
                ("exit", 52, "dispatch_io" if route == "plain" else "unknown_id"),
                ("infra", 2, "infrastructure"),
            ]
        )
        events += 1
        send.append(protocol.event(i, code, kind=kind, attempt=attempt, route=route))
        if cancelled:
            outcome = result = "cancelled"
        elif outcome == "dispatch_io":
            want.append(frame("OBS", i, outcome, "redirect"))
            admit(i, attempt, "io")
            continue
        elif outcome == "passed":
            result = "flaky" if attempt > 1 else "passed"
        elif outcome in ("unknown_id", "infrastructure"):
            result = "error"
        elif not stopped and attempt < 1 + limit:
            want.append(frame("OBS", i, outcome, "retry"))
            admit(i, attempt + 1, "plain")
            continue
        else:
            result = "failed"
        want.append(frame("OBS", i, outcome, result))
        ends["errors" if result == "error" else result] += 1
        if fast and (result in ("failed", "error") or (strict and result == "flaky")):
            stopped = True

    for i in waiting:
        want.append(frame("SKIP", i, "cancelled" if cancelled else "fail_fast"))
        ends["cancelled" if cancelled else "skipped"] += 1
    if sum(ends.values()) != size:
        raise AssertionError("reference accounting is incomplete")
    failed = ends["failed"] or (strict and ends["flaky"])
    status = 130 if cancelled else 3 if ends["errors"] else 1 if failed else 0
    want.append(protocol.done(status, **ends))
    return send, want


def review(seed):
    """Rearrange the independent model's interleaved observations into per-case reports."""
    rng = random.Random(seed)
    count = rng.randrange(1, 7)
    policy = (rng.randrange(4), (seed >> 1) & 1, seed & 1)
    inventory, parts = [], []
    totals = [0] * 7
    code = 0
    for shard in range(count):
        if shard and rng.randrange(5) == 0:
            parts.append([frame("S", shard, 0, 0, 1)])
            continue
        inputs, responses = schedule(1000 * seed + shard, review_policy=policy)
        tests = []
        for row in inputs[1 : inputs.index("BEGIN")]:
            _, _, entry = row.split("\t")
            old, name = entry.split(" ", 1)
            ident = int(old, 16) * count + shard
            case = f"{ident:x} " + name.replace("queue::", f"queue::part_{shard}::")
            inventory.append(frame("P", 0, case))
            tests.append(case)
        processes = iter(inputs[inputs.index("BEGIN") + 1 :])
        by_case = collections.defaultdict(list)
        statuses = {}
        attempts = collections.Counter()
        for row in responses:
            fields = row.split("\t")
            if fields[0] == "OBS":
                i = int(fields[1])
                event = next(processes)
                attempts[i] = int(event.split("\t")[2])
                by_case[i].append(frame(fields[2], event))
                statuses[i] = fields[3]
            if fields[0] == "SKIP":
                statuses[int(fields[1])] = "skipped" if fields[2] == "fail_fast" else fields[2]
        local, *counts = map(int, responses[-1].split("\t")[1:])
        totals = [x + y for x, y in zip(totals, counts, strict=True)]
        code = max(code, local)
        jobs = int(inputs[0].split("\t")[2])
        part = [frame("S", shard, len(tests), local, jobs)]
        for i, case in enumerate(tests):
            part.append(frame("C", 0, statuses[i], attempts[i], case))
            part.extend(by_case[i])
        parts.append(part)
    rng.shuffle(parts)
    retries, fast, strict = policy
    header = frame("RTM1", 1, len(inventory), count, retries, fast, strict, "skip", "-", 0)
    rows = [header, *inventory, *(row for shard in parts for row in shard), "END"]
    return rows, [frame("DONE", code, *totals)]


def reachable(size, jobs):
    """Explore completion orders for one retry, fail-fast and four final outcomes.

    P passed immediately, H exhausted retries, C failed after retries
    were cancelled by another result, S was never dispatched. A digit
    denotes a running first or second attempt. No flaky outcome is used.
    """
    pending, visited, complete = {"_" * size}, set(), set()
    while pending:
        state = pending.pop()
        stopped = "H" in state
        running = sum(c in "12" for c in state)
        if not stopped:
            state = state.replace("_", "1", jobs - running)
        if state in visited:
            continue
        visited.add(state)
        if "1" not in state and "2" not in state:
            complete.add(state.replace("_", "S"))
        for i, slot in enumerate(state):
            if slot in "12":
                choices = "H" if slot == "2" else "PC" if stopped else "P2"
                for next_slot in choices:
                    pending.add(state[:i] + next_slot + state[i + 1 :])
    return complete


def partition_record(statuses, jobs):
    n = len(statuses)
    names = [f"{i:x} cases::test_{i}" for i in range(n)]
    code = int(statuses != "P" * n)
    yield frame("RTM1", 1, n, 1, 1, 1, 0, "skip", "-", 0)
    for name in names:
        yield frame("P", 0, name)
    yield frame("S", 0, n, code, jobs)
    for i, status in enumerate(statuses):
        count = {"P": 1, "H": 2, "C": 1, "S": 0}[status]
        reported = {"P": "passed", "H": "failed", "C": "failed", "S": "skipped"}[status]
        yield frame("C", 0, reported, count, names[i])
        for attempt in range(1, count + 1):
            if status == "P":
                yield frame("passed", protocol.event(i, 50))
            else:
                yield frame("return_error", protocol.event(i, 51, attempt=attempt))
    yield "END"


class Differential(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = protocol.executable("RT_ENGINE", "rattle_core")

    def ask(self, inputs):
        child = subprocess.run(
            [self.engine], input=protocol.encode(*inputs), capture_output=True, timeout=protocol.TIMEOUT
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertFalse(child.stderr)
        return child.stdout.decode().splitlines()

    def test_scheduler_matches_reservation_model(self):
        runs = max(96, int(os.environ.get("RATTLE_MODEL_RUNS", 96)))
        for seed in range(runs):
            with self.subTest(seed=seed):
                inputs, expected = schedule(seed)
                self.assertEqual(self.ask(inputs), expected)

    def test_native_review_reconstructs_shuffled_partition_results(self):
        runs = max(96, int(os.environ.get("RATTLE_MODEL_RUNS", 96)))
        for seed in range(runs):
            with self.subTest(seed=seed):
                inputs, expected = review(seed)
                self.assertEqual(self.ask(inputs), expected)

    def test_all_four_case_fail_fast_records_against_completion_orders(self):
        for jobs in range(1, 5):
            possible = reachable(4, jobs)
            for states in itertools.product("PHCS", repeat=4):
                row = "".join(states)
                with self.subTest(jobs=jobs, record=row):
                    transcript = list(partition_record(row, jobs))
                    if row in possible:
                        expected = protocol.done(
                            int("H" in row),
                            passed=row.count("P"),
                            failed=row.count("H") + row.count("C"),
                            skipped=row.count("S"),
                        )
                        self.assertEqual(self.ask(transcript), [expected])
                    else:
                        child = subprocess.run(
                            [self.engine],
                            input=protocol.encode(*transcript),
                            capture_output=True,
                            timeout=protocol.TIMEOUT,
                        )
                        self.assertEqual(child.returncode, 3, child)
                        self.assertIn(b"rattle_core:", child.stderr)
                        self.assertFalse(child.stdout)

    def test_globs_match_an_independent_implementation(self):
        # fnmatchcase has the same semantics on this alphabet, which deliberately
        # excludes bracket expressions. Include repeated pieces around word sizes.
        rng = random.Random(735)
        names = [
            f"sample::mod_{i % 7}::"
            + "".join(rng.choices("abc", k=rng.choice([5, 31, 64, 65, 127, 180])))
            + f"_{i}"
            for i in range(128)
        ]
        catalog = [frame("T", 0, f"{i:x} {name}") for i, name in enumerate(names)]
        for _ in range(72):
            name = rng.choice(names)
            pattern = "".join(rng.choices([char, "*", "?"], weights=[8, 1, 2])[0] for char in name)
            if rng.randrange(2):
                pattern = "*" + pattern[20:65] + "*"
            with self.subTest(pattern=pattern):
                rows = self.ask(
                    [protocol.config("list", empty=1), frame("F", "glob", pattern), *catalog, "BEGIN"]
                )
                expected = [s for s in names if fnmatch.fnmatchcase(s, pattern)]
                self.assertEqual(rows[0], frame("PLAN", len(names), len(expected), len(expected)))
                self.assertEqual([r.split("\t")[4] for r in rows[1:-1]], expected)
                self.assertEqual(rows[-1], protocol.done(0))


if __name__ == "__main__":
    unittest.main()
