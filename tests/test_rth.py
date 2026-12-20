"""Black-box RTH1 tests. Build the native scheduler first, then run this file.

The driver supplies catalog rows and process observations at the supervisor
boundary. All selections, launch requests and decisions come from rattle_core.
These tests exercise the protocol independently of Bazel and the CLI adapter.
"""

import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from processes import executable  # noqa: E402

TIMEOUT = 15
A = "T\t0\t1 ledger::a"
B = "T\t0\t2 ledger::b"
C = "T\t0\t3 ledger::c"


def frame(*fields):
    return "\t".join(map(str, fields))


def encode(*rows):
    return ("\n".join(rows) + "\n").encode()


def config(
    command="run",
    *,
    jobs=1,
    retries=0,
    fast=0,
    strict=0,
    mode="skip",
    shard=(0, 1),
    seed="-",
    empty=0,
    rerun=0,
    suites=1,
):
    return frame("RTH1", command, jobs, retries, fast, strict, mode, *shard, seed, empty, rerun, suites)


def event(index, code, *, kind="exit", attempt=1, route="plain", log=b"", complete=1):
    return frame("E", index, attempt, route, kind, code, complete, log.hex())


def done(code, *, passed=0, flaky=0, failed=0, errors=0, ignored=0, skipped=0, cancelled=0):
    return frame("DONE", code, passed, flaky, failed, errors, ignored, skipped, cancelled)


class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Missing binaries must fail a CI invocation that requested this test.
        cls.engine = executable("RT_ENGINE", "rattle_core")

    def exchange(self, *rows):
        result = subprocess.run([self.engine], input=encode(*rows), capture_output=True, timeout=TIMEOUT)
        # A well-formed session returns 0. The user-facing run status is in DONE.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertTrue(result.stdout.endswith(b"\n"))
        transcript = result.stdout.decode().splitlines()
        self.assertEqual(sum(s.startswith("DONE\t") for s in transcript), 1)
        self.assertTrue(transcript[-1].startswith("DONE\t"))
        return transcript

    def reject(self, data):
        result = subprocess.run([self.engine], input=data, capture_output=True, timeout=TIMEOUT)
        self.assertEqual(result.returncode, 3, result)
        self.assertIn(b"rattle_core:", result.stderr)
        self.assertNotIn(b"DONE\t", result.stdout)
        return result.stdout.decode().splitlines()

    def test_shard_review_replays_signals_and_checks_each_partition(self):
        header = frame("RTM1", 1, 1, 2, 0, 0, 0, "skip", "-", 0)
        case = "3 ledger::panic panics 6162"
        ev = event(0, 4, kind="signal", log=b"panicked: abc\n")
        rows = [
            header,
            frame("P", 0, case),
            frame("S", 1, 1, 0, 1),
            frame("C", 0, "passed", 1, case),
            frame("passed", ev),
            frame("S", 0, 0, 0, 1),
            "END",
        ]
        self.assertEqual(self.exchange(*rows), [done(0, passed=1)])
        for index, replacement in (
            (0, frame("RTM1", 1, 1, 2, 101, 0, 0, "skip", "-", 0)),
            (1, frame("P", 0, "3 ledger::panic panics 6263")),
            (2, frame("S", 0, 1, 0, 1)),
            (3, frame("C", 0, "passed", 0, case)),
            (4, frame("passed", event(0, 132))),
            (4, frame("passed", event(0, 4, kind="signal", log=b"panicked: other\n"))),
            (4, frame("passed", event(0, 4, kind="signal", complete=0, log=b"panicked: abc\n"))),
            (4, frame("passed", event(0, 4, kind="signal", route="io", log=b"panicked: abc\n"))),
            (5, frame("S", 1, 0, 0, 1)),
            (6, "UNKNOWN"),
        ):
            with self.subTest(index=index, replacement=replacement):
                changed = list(rows)
                changed[index] = replacement
                self.reject(encode(*changed))

    def test_incomplete_fail_fast_is_not_its_own_justification(self):
        header = frame("RTM1", 1, 1, 1, 1, 1, 0, "skip", "-", 0)
        case = "1 ledger::fail"
        rows = [
            header,
            frame("P", 0, case),
            frame("S", 0, 1, 1, 1),
            frame("C", 0, "failed", 1, case),
            frame("return_error", event(0, 51)),
            "END",
        ]
        self.reject(encode(*rows))
        rows[3] = frame("C", 0, "failed", 2, case)
        rows.insert(5, frame("return_error", event(0, 51, attempt=2)))
        self.assertEqual(self.exchange(*rows), [done(1, failed=1)])

    def test_live_and_offline_paths_agree_at_the_202_observation_bound(self):
        events, saved = [], []
        for n in range(1, 102):
            redirect = event(0, 52, attempt=n)
            io = event(0, 50 if n == 101 else 51, attempt=n, route="io")
            events.extend([redirect, io])
            saved.extend(
                [frame("dispatch_io", redirect), frame("passed" if n == 101 else "return_error", io)]
            )
        live = self.exchange(config(retries=100), A, "BEGIN", *events)
        self.assertEqual(sum(r.startswith("RUN\t") for r in live), 202)
        self.assertEqual(live[-1], done(0, flaky=1))
        record = "1 ledger::a"
        plan = [
            frame("RTM1", 1, 1, 1, 100, 0, 0, "skip", "-", 0),
            frame("P", 0, record),
            frame("S", 0, 1, 0, 1),
            frame("C", 0, "flaky", 101, record),
        ]
        self.assertEqual(self.exchange(*plan, *saved, "END"), [live[-1]])
        for position in (0, 1, 40, 100, 199, 201):
            with self.subTest(position=position):
                repeated = saved[:position] + saved[position : position + 1] + saved[position:]
                self.reject(encode(*plan, *repeated, "END"))
                missing = saved[:position] + saved[position + 1 :]
                self.reject(encode(*plan, *missing, "END"))

    def test_wait_is_flushed_before_the_next_input(self):
        # A batch transcript cannot detect a WAIT left in a userspace buffer.
        pipe = subprocess.PIPE
        with subprocess.Popen([self.engine], stdin=pipe, stdout=pipe, stderr=pipe) as core:
            try:
                core.stdin.write(encode(config(), A, "BEGIN"))
                core.stdin.flush()
                deadline = time.monotonic() + TIMEOUT
                prefix = bytearray()
                while not prefix.endswith(b"WAIT\n"):
                    remaining = max(0, deadline - time.monotonic())
                    self.assertTrue(select.select([core.stdout], [], [], remaining)[0], prefix)
                    block = os.read(core.stdout.fileno(), 4096)
                    self.assertTrue(block, prefix)
                    prefix.extend(block)
                    self.assertLess(len(prefix), 4096)
                self.assertEqual(
                    prefix,
                    encode(
                        "PLAN\t1\t1\t1",
                        "CASE\t0\t0\t0000000000000001\tledger::a\t0\t0\t",
                        "RUN\t0\t1\tplain",
                        "WAIT",
                    ),
                )
                tail, errors = core.communicate(input=encode(event(0, 50)), timeout=TIMEOUT)
                self.assertEqual((core.returncode, errors), (0, b""))
                self.assertEqual(tail, encode("OBS\t0\tpassed\tpassed", done(0, passed=1)))
            finally:
                if core.poll() is None:
                    core.kill()

    def test_bad_discovery_never_starts_a_process(self):
        for rows in [
            ("RTH2",),
            (config(jobs=257), A),
            (config(retries=101), A),
            (config(strict=2), A),
            (config(shard=(1, 1)), A),
            (config(seed=2**64), A),
            (config(suites=2**64 - 1), A),
            (config(suites=2, empty=1), A),
            (config(seed="+1"), A),
            (config(jobs="+1"), A),
            (config(), "F\tunknown\tx", A),
            (config(), A, "F\texact\tledger::a"),
            (config(), A, "T\t1\t2 ledger::other"),
            (config(), A, "T\t0\t2 ledger::bad panics 0g"),
            (config(), A, "T\t0\t2 ledger::bad ignored panics"),
            (config(), "F\texact\tledger::a", A, "T\t0\t01 ledger::excluded"),
            (config(), A, "T\t0\t2 ledger::a"),
            (config(), "R\t0\t1 ledger::a", A),
            (config(rerun=1), "R\t0\t1 ledger::renamed", A),
            (config(rerun=1), "R\t0\t1 ledger::a", B),
            (config(rerun=1), "R\t0\t1 ledger::a", "R\t0\t1 ledger::a", A),
        ]:
            with self.subTest(rows=rows):
                self.assertEqual(self.reject(encode(*rows, "BEGIN")), [])

    def test_truncated_input_cannot_commit(self):
        beginning = encode(config(), A)
        for data in (b"", beginning, beginning + b"BEGIN", beginning + b"T\t0\t2 \xff\nBEGIN\n"):
            with self.subTest(data=data):
                self.assertEqual(self.reject(data), [])
        for tail in (b"", event(0, 50).encode()):
            with self.subTest(tail=tail):
                self.assertEqual(self.reject(beginning + b"BEGIN\n" + tail)[-1], "WAIT")

    def test_list_filters_are_intersected_and_metadata_is_canonical(self):
        rows = self.exchange(
            config("list", jobs=8, suites=2),
            "F\tbridge\tledger::*it",
            "F\tmodule\tledger::tests",
            "F\tfilter\tcredit",
            "F\tfilter\tdebit",
            "F\tkind\tignored",
            "F\tkind\tpanic",
            "F\texclude-module\tledger::tests::slow",
            "T\t0\tA ledger::tests::credit panics 00Af",
            "T\t0\tB ledger::tests::ok_credit",
            "T\t0\tC ledger::tests::slow::credit ignored",
            "T\t0\tD ledger::tests2::credit ignored",
            "T\t0\tE ledger::tests::commit panics ",
            "T\t1\tA ledger::tests::debit ignored",
            "T\t1\tB other::tests::credit ignored",
            "T\t1\tC ledger::tests::credits ignored",
            "BEGIN",
        )
        self.assertEqual(
            rows,
            [
                "PLAN\t8\t2\t2",
                "CASE\t0\t0\t000000000000000a\tledger::tests::credit\t0\t1\t00af",
                "CASE\t1\t1\t000000000000000a\tledger::tests::debit\t1\t0\t",
                done(0),
            ],
        )

    def test_empty_shard_and_empty_global_selection_are_different(self):
        for allow, code in ((0, 5), (1, 0)):
            rows = self.exchange(config(empty=allow), "F\texact\tledger::absent", A, "BEGIN")
            self.assertEqual(rows, ["PLAN\t1\t0\t0", done(code)])
        self.assertEqual(self.exchange(config(shard=(0, 2)), A, "BEGIN"), ["PLAN\t1\t1\t0", done(0)])

    def test_seed_changes_order_only_and_each_shard_is_a_subsequence(self):
        ids = [*range(257), 2**63, 2**64 - 1]
        catalog = [frame("T", 0, f"{i:x} ledger::case_{i}") for i in ids]

        def order(**options):
            plan, *cases, summary = self.exchange(config("list", **options), *catalog, "BEGIN")
            self.assertEqual(plan, frame("PLAN", len(ids), len(ids), len(cases)))
            self.assertEqual(summary, done(0))
            result = []
            for index, case in enumerate(cases):
                ident = int(case.split("\t")[3], 16)
                self.assertEqual(
                    case, frame("CASE", index, 0, f"{ident:016x}", f"ledger::case_{ident}", 0, 0, "")
                )
                result.append(ident)
            return result

        self.assertEqual(order(), ids)
        seed = 2**64 - 1
        shuffled = order(seed=seed)
        self.assertCountEqual(shuffled, ids)
        self.assertEqual(order(seed=seed, jobs=17), shuffled)
        self.assertNotEqual(order(seed=0), shuffled)
        for index in range(7):
            with self.subTest(index=index):
                self.assertEqual(order(shard=(index, 7), seed=seed), [i for i in shuffled if i % 7 == index])

    def test_rerun_keys_include_suite_and_do_not_silently_skip_previous_failures(self):
        ignored = "1 ledger::a ignored"
        default = self.exchange(config(), frame("T", 0, ignored), "BEGIN")
        self.assertEqual(default[2:], ["SKIP\t0\tignored", done(0, ignored=1)])
        rows = self.exchange(
            config(rerun=1, suites=2),
            "R\t1\t1 ledger::a",
            A,
            B,
            frame("T", 1, ignored),
            "BEGIN",
            event(0, 51),
        )
        self.assertEqual(
            rows,
            [
                "PLAN\t3\t1\t1",
                "CASE\t0\t1\t0000000000000001\tledger::a\t1\t0\t",
                "RUN\t0\t1\tplain",
                "WAIT",
                "OBS\t0\treturn_error\tfailed",
                done(1, failed=1),
            ],
        )

    def test_events_must_address_the_exact_live_slot(self):
        start = (config(jobs=2, retries=1), A, B, C, "BEGIN")
        # A bad event must fail immediately. If it were accepted, EOF while
        # waiting for the other slot would also produce status 3 and no DONE.
        initial = ["RUN\t0\t1\tplain", "RUN\t1\t1\tplain", "WAIT"]
        after = {
            event(0, 50): ["OBS\t0\tpassed\tpassed", "RUN\t2\t1\tplain", "WAIT"],
            event(0, 51): ["OBS\t0\treturn_error\tretry", "RUN\t0\t2\tplain", "WAIT"],
            event(0, 52): ["OBS\t0\tdispatch_io\tredirect", "RUN\t0\t1\tio", "WAIT"],
            "STOP": ["WAIT"],
        }
        for observations in [
            (event(2, 50),),  # queued but never launched
            (event(99, 50),),
            (event(0, 50, attempt=0),),
            (event(0, 50, route="io"),),
            (event(0, 256),),
            (event(0, "+50"),),
            (event(0, 4096, kind="infra"),),
            (event(0, 2**32 + 50),),
            (event(0, 0, kind="signal"),),
            (event(0, 65, kind="cancel"),),
            (event(0, 1, kind="timeout"),),
            (event(0, 0, kind="infra"),),
            (event(0, 50, kind="pass"),),
            (event(0, 50, complete=2),),
            (event(0, 4, kind="signal") + "zz",),
            (event(0, 50), event(0, 50)),  # duplicate while others are running
            (event(0, 51), event(0, 50)),  # stale attempt after retry
            (event(0, 52), event(0, 50)),  # late plain success during IO
            ("STOP", event(0, 50, route="io")),  # still must validate while draining
        ]:
            with self.subTest(events=observations):
                output = self.reject(encode(*start, *observations))
                valid_prefix = after[observations[0]] if len(observations) == 2 else []
                self.assertEqual(output[4:], initial + valid_prefix)

    def test_out_of_order_completions_at_the_job_limit(self):
        # Keep the first 255 slots occupied while the last is reused, then
        # drain in reverse order. Every released slot admits at most one case.
        jobs = 256
        size = 2 * jobs + 1
        catalog = [frame("T", 0, f"{i:x} ledger::case_{i}") for i in range(size)]
        order = [*range(jobs - 1, size), *reversed(range(jobs - 1))]
        rows = self.exchange(config(jobs=jobs), *catalog, "BEGIN", *(event(i, 50) for i in order))
        self.assertEqual(rows[0], frame("PLAN", size, size, size))
        expected = [frame("RUN", i, 1, "plain") for i in range(jobs)]
        for i in order:
            expected.extend(["WAIT", frame("OBS", i, "passed", "passed")])
            if jobs - 1 <= i < size - 1:
                expected.append(frame("RUN", i + 1, 1, "plain"))
        expected.append(done(0, passed=size))
        self.assertEqual(rows[size + 1 :], expected)

    def test_stop_drains_active_slots_and_never_redirects_or_retries(self):
        rows = self.exchange(config(jobs=2, retries=5), A, B, C, "BEGIN", "STOP", event(1, 52), event(0, 50))
        self.assertEqual(
            rows[4:],
            [
                "RUN\t0\t1\tplain",
                "RUN\t1\t1\tplain",
                "WAIT",
                "WAIT",
                "OBS\t1\tcancelled\tcancelled",
                "WAIT",
                "OBS\t0\tcancelled\tcancelled",
                "SKIP\t2\tcancelled",
                done(130, cancelled=3),
            ],
        )

    def test_fail_fast_preserves_reserved_io_but_blocks_new_work(self):
        rows = self.exchange(
            config(jobs=2, retries=1, fast=1),
            A,
            B,
            C,
            "BEGIN",
            event(0, 51),
            event(0, 51, attempt=2),
            event(1, 52),
            event(1, 51, route="io"),
        )
        self.assertEqual(
            rows[4:],
            [
                "RUN\t0\t1\tplain",
                "RUN\t1\t1\tplain",
                "WAIT",
                "OBS\t0\treturn_error\tretry",
                "RUN\t0\t2\tplain",
                "WAIT",
                "OBS\t0\treturn_error\tfailed",
                "WAIT",
                "OBS\t1\tdispatch_io\tredirect",
                "RUN\t1\t1\tio",
                "WAIT",
                "OBS\t1\treturn_error\tfailed",
                "SKIP\t2\tfail_fast",
                done(1, failed=2, skipped=1),
            ],
        )

    def test_cancellation_supersedes_an_infrastructure_failure(self):
        rows = self.exchange(
            config(jobs=2, fast=1),
            A,
            B,
            C,
            "BEGIN",
            event(1, 13, kind="infra"),
            event(0, 15, kind="cancel"),
        )
        self.assertEqual(
            rows[4:],
            [
                "RUN\t0\t1\tplain",
                "RUN\t1\t1\tplain",
                "WAIT",
                "OBS\t1\tinfrastructure\terror",
                "WAIT",
                "OBS\t0\tcancelled\tcancelled",
                "SKIP\t2\tcancelled",
                done(130, errors=1, cancelled=2),
            ],
        )

    def test_io_retry_restarts_plain_and_strict_flaky_stops_dispatch(self):
        for strict in (0, 1):
            with self.subTest(strict=strict):
                tail = (
                    ["SKIP\t1\tfail_fast", done(1, flaky=1, skipped=1)]
                    if strict
                    else [
                        "RUN\t1\t1\tplain",
                        "WAIT",
                        "OBS\t1\tpassed\tpassed",
                        done(0, passed=1, flaky=1),
                    ]
                )
                rows = self.exchange(
                    config(fast=1, retries=1, strict=strict),
                    A,
                    B,
                    "BEGIN",
                    event(0, 52),
                    event(0, 0, kind="timeout", route="io"),
                    event(0, 52, attempt=2),
                    event(0, 50, attempt=2, route="io"),
                    *([] if strict else [event(1, 50)]),
                )
                self.assertEqual(
                    rows[3:],
                    [
                        "RUN\t0\t1\tplain",
                        "WAIT",
                        "OBS\t0\tdispatch_io\tredirect",
                        "RUN\t0\t1\tio",
                        "WAIT",
                        "OBS\t0\ttimeout\tretry",
                        "RUN\t0\t2\tplain",
                        "WAIT",
                        "OBS\t0\tdispatch_io\tredirect",
                        "RUN\t0\t2\tio",
                        "WAIT",
                        "OBS\t0\tpassed\tflaky",
                        *tail,
                    ],
                )

    def test_missing_evidence_is_terminal_even_with_retries_left(self):
        rows = self.exchange(
            config(retries=100),
            A,
            B + " panics 61",
            C,
            "BEGIN",
            event(0, 52),
            event(0, 52, route="io"),
            event(1, 4, kind="signal", complete=0, log=b"panicked: a\n"),
            event(2, 13, kind="infra"),
        )
        self.assertEqual(
            rows[4:],
            [
                "RUN\t0\t1\tplain",
                "WAIT",
                "OBS\t0\tdispatch_io\tredirect",
                "RUN\t0\t1\tio",
                "WAIT",
                "OBS\t0\tunknown_id\terror",
                "RUN\t1\t1\tplain",
                "WAIT",
                "OBS\t1\tincomplete_message\terror",
                "RUN\t2\t1\tplain",
                "WAIT",
                "OBS\t2\tinfrastructure\terror",
                done(3, errors=3),
            ],
        )

    def test_exit_signal_and_binary_diagnostic_classification(self):
        cases = [
            ("", "exit", 0, b"", "unexpected_exit"),
            ("", "exit", 124, b"", "unexpected_exit"),
            (" panics", "exit", 132, b"", "unexpected_exit"),
            (" panics", "exit", 50, b"", "missing_panic"),
            (" panics", "signal", 4, b"", "passed"),
            (" panics", "signal", 5, b"", "trap"),
            (" panics", "signal", 11, b"", "signal"),
            ("", "signal", 4, b"panicked: assertion failed: amount\n", "assertion"),
            ("", "signal", 4, b"panicked: amount\n", "panic"),
            (" panics ff000a", "signal", 4, b"partial panicked: A\xff\x00\nB\n", "passed"),
            (" panics 6162", "signal", 4, b"panicked: ab\npanicked at ab:1:2:\nno\n", "wrong_message"),
        ]
        tests = [frame("T", 0, f"{i:x} ledger::case_{i}{c[0]}") for i, c in enumerate(cases)]
        events = [event(i, code, kind=kind, log=log) for i, (_, kind, code, log, _) in enumerate(cases)]
        rows = self.exchange(config(), *tests, "BEGIN", *events)
        observed = [row for row in rows if row.startswith("OBS\t")]
        expected = [
            frame("OBS", i, outcome, "passed" if outcome == "passed" else "failed")
            for i, (_, _, _, _, outcome) in enumerate(cases)
        ]
        expected[-1] += "\t" + b"ab:1:2".hex()
        self.assertEqual(observed, expected)
        self.assertEqual(rows[-1], done(1, passed=2, failed=9))


if __name__ == "__main__":
    unittest.main()
