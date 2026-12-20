"""Report publication under backpressure, cancellation and large binary logs."""

import base64
import errno
import io
import json
import os
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import cli  # noqa: E402
import common  # noqa: E402
import processes  # noqa: E402
import reports  # noqa: E402
import runner  # noqa: E402


def case(index, suite="ledger", status="passed", outcome="passed", output=""):
    code = 51 if outcome == "return_error" else 50
    proc = {"route": "plain", "stdout": output, "stderr": "", "kind": "exit", "code": code}
    return {
        "suite": suite,
        "id": f"{index:016x}",
        "name": f"ledger::test_{index}",
        "status": status,
        "outcome": outcome,
        "duration_us": 1000,
        "attempts": [{"number": 1, "processes": [proc], "outcome": outcome}],
        "reproduce": "rattle-test run --exact ledger::test_" + str(index),
    }


def flaky_case(index):
    test = case(index, status="flaky")
    test["attempts"][0]["number"] = 2
    test["attempts"].insert(0, case(index, status="failed", outcome="return_error")["attempts"][0])
    test["duration_us"] *= 2
    return test


def sample(directory):
    args = cli.parse(["run", "--quiet"])
    args.xml_env = None
    args.junit = directory / "report.xml"
    args.json = Path("-")
    args.state_path = directory / "failures.json"
    report = reports.new(args)
    report.update(exit_code=0, tests=[case(1)], duration_ms=1)
    report["summary"].update(discovered=1, matched=1, selected=1, attempts=1, passed=1)
    return args, report


def writer(mode):
    # Run the real output functions in their own process. The parent withholds
    # all reads until the writer exits, even after delivering SIGTERM.
    a, report = sample(Path.cwd())
    large = "x" * (4 << 20)
    with common.Interrupt() as interrupt:
        try:
            if mode == "listing":
                reports.listing(large, interrupt)
            elif mode == "diagnostic":
                reports.diagnostic(large)
                for i in range(200):
                    reports.diagnostic(f"case {i}")
            else:
                report["warnings"].append(large)
                if mode == "cancelled":
                    os.kill(os.getpid(), signal.SIGTERM)
                    try:
                        interrupt.check()
                    except common.Problem as exc:
                        reports.problem(report, exc)
                reports.publish(a, report, interrupt)
        except common.Problem as exc:
            return exc.code
    return report["exit_code"]


class Publication(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.args, self.report = sample(self.root)
        self.args.state_path.write_text("previous failure")
        self.args.junit.write_text("previous XML")

    def unchanged(self):
        self.assertEqual(self.args.state_path.read_text(), "previous failure")
        self.assertEqual(self.args.junit.read_text(), "previous XML")
        self.assertFalse(list(self.root.glob(".rattle-test-*")))

    def test_unread_pipe_cannot_trap_an_interrupted_process(self):
        for mode, expected in (("json", 143), ("listing", 143), ("cancelled", 143), ("diagnostic", 0)):
            with (
                self.subTest(mode=mode),
                subprocess.Popen(
                    [sys.executable, "-IB", Path(__file__).resolve(), "--writer", mode],
                    cwd=self.root,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                ) as proc,
            ):
                try:
                    if mode in ("json", "listing"):
                        self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                        self.assertIsNone(proc.poll())
                        proc.send_signal(signal.SIGTERM)
                    code = proc.wait(timeout=5)
                    stdout, stderr = proc.communicate(timeout=2)
                    self.assertEqual(code, expected, stderr[-1024:])
                    self.assertTrue(stderr if mode == "diagnostic" else stdout)
                    self.unchanged()
                finally:
                    if proc.poll() is None:
                        proc.kill()

    def test_delayed_reader_gets_complete_json_and_a_committed_index(self):
        with subprocess.Popen(
            [sys.executable, "-IB", Path(__file__).resolve(), "--writer", "json"],
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.15)
                self.assertEqual(self.args.state_path.read_text(), "previous failure")
                data, errors = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, errors)
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(json.loads(data)["warnings"], ["x" * (4 << 20)])
        self.assertEqual(json.loads(self.args.state_path.read_text())["failures"], [])
        self.assertEqual(ET.parse(self.args.junit).getroot().get("tests"), "1")

    def test_preview_and_closed_stderr_never_leak_into_json(self):
        test = case(1, status="failed", outcome="return_error", output="start\x1b" + "x" * 100000 + "end")
        full = reports.logs(test, "stdout")
        expected = full[:32768] + "\n[... terminal preview shortened ...]\n" + full[-32768:]
        with redirect_stderr(io.StringIO()) as err:
            reports.progress(self.args, test)
        self.assertIn(common.safe_text(expected), err.getvalue())
        with redirect_stderr(None), redirect_stdout(io.StringIO()) as out:
            reports.warn(self.report, "diagnostic")
            reports.publish(self.args, self.report, common.Interrupt())
        self.assertEqual(json.loads(out.getvalue())["warnings"], ["diagnostic"])

    def test_late_diagnostic_displaces_ordinary_success_with_explicit_accounting(self):
        budget = reports.LogBudget(16)
        ok = processes.Observation("exit", 50, 1, 0, 16, 0, b"\xff" * 16, b"")
        record = budget.capture(ok, "plain", "passed")
        self.assertIn("stdout_base64", record)
        budget.complete(record, ok, "passed")
        raw = b"panicked: fatal\n"
        panic = processes.Observation("signal", 4, 1, 0, 0, len(raw), b"", raw)
        failed = budget.capture(panic, "plain", "panic")
        budget.complete(failed, panic, "failed")
        self.assertTrue(record["stdout_truncated"])
        self.assertNotIn("stdout_base64", record)
        self.assertEqual(record["stdout_budget_omitted_bytes"], 16)
        self.assertFalse(failed["stderr_truncated"])
        self.assertEqual(failed["stderr"], raw.decode())
        self.assertEqual((budget.remaining, budget.omitted, budget.reclaimable_bytes), (0, 16, 0))
        expected = budget.capture(panic, "plain", "passed")
        budget.complete(expected, panic, "passed")
        self.assertEqual(expected["stderr_budget_omitted_bytes"], expected["stderr_bytes"])
        self.assertEqual((budget.remaining, budget.omitted), (0, 32))
        self.assertIn("log budget", expected["stderr"])
        self.assertEqual(failed["stderr"], raw.decode())

    def test_no_eviction_if_a_late_stream_still_cannot_fit(self):
        budget = reports.LogBudget(2)
        ok = processes.Observation("exit", 50, 1, 0, 2, 0, b"ok", b"")
        record = budget.capture(ok, "plain", "passed")
        budget.complete(record, ok, "passed")
        broken = processes.Observation("exit", 51, 1, 0, 0, 25, b"", b"....")
        failure = budget.capture(broken, "plain", "return_error")
        budget.complete(failure, broken, "failed")
        self.assertEqual(record["stdout"], "ok")
        self.assertEqual(failure["stderr_budget_omitted_bytes"], 4)
        self.assertEqual((budget.remaining, budget.omitted, budget.reclaimable_bytes), (0, 4, 2))

    def test_diagnostic_takes_priority_over_its_own_stdout_and_earlier_clean_output(self):
        for decision in ("failed", "cancelled", "unclassified"):
            with self.subTest(decision=decision):
                budget = reports.LogBudget(5)
                ok = processes.Observation("exit", 50, 1, 0, 2, 0, b"ok", b"")
                clean = budget.capture(ok, "plain", "passed")
                budget.complete(clean, ok, "passed")
                result = processes.Observation("exit", 51, 1, 0, 3, 5, b"out", b"error")
                late = budget.capture(result, "plain", "unclassified")
                budget.complete(late, result, decision)
                self.assertEqual(late["stderr"], "error")
                self.assertEqual(late["stdout_budget_omitted_bytes"], 3)
                self.assertEqual(clean["stdout_budget_omitted_bytes"], 2)
                self.assertEqual((budget.remaining, budget.omitted, budget.reclaimable_bytes), (0, 5, 0))

    def test_interrupt_during_the_last_stdout_flush_prevents_commit(self):
        interrupt = common.Interrupt()

        class LateSignal(io.StringIO):
            def flush(self):
                interrupt.signum = signal.SIGTERM

        with redirect_stdout(LateSignal()), self.assertRaises(common.Problem) as error:
            reports.publish(self.args, self.report, interrupt)
        self.assertEqual(error.exception.code, 143)
        self.unchanged()

    def test_late_signal_between_independent_renames_preserves_the_index(self):
        self.args.json = None
        interrupt = common.Interrupt()
        replace = os.replace

        def after_xml(src, dst):
            replace(src, dst)
            interrupt.signum = signal.SIGTERM

        with patch.object(os, "replace", after_xml), self.assertRaises(common.Problem) as error:
            reports.publish(self.args, self.report, interrupt)
        self.assertEqual(error.exception.code, 143)
        self.assertEqual(ET.parse(self.args.junit).getroot().get("tests"), "1")
        self.assertEqual(self.args.state_path.read_text(), "previous failure")
        self.assertFalse(list(self.root.glob(".rattle-test-*")))

    def test_complete_cancellation_report_can_still_be_published(self):
        interrupt = common.Interrupt()
        interrupt.signum = signal.SIGINT
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()) as output:
            try:
                interrupt.check()
            except common.Problem as exc:
                reports.problem(self.report, exc)
            reports.publish(self.args, self.report, interrupt)
        self.assertEqual(json.loads(output.getvalue())["exit_code"], 130)
        self.assertIsNotNone(ET.parse(self.args.junit).find(".//error[@type='cancelled']"))
        self.assertEqual(self.args.state_path.read_text(), "previous failure")

    def test_signal_during_summary_cannot_contradict_the_published_run(self):
        data = self.root / "result.json"
        original = reports.diagnostic
        received = []

        def during_summary(text):
            if " selected" in text:
                received.append(text)
                os.kill(os.getpid(), signal.SIGTERM)
            original(text)

        def finish(_args, _suites, report, _interrupt):
            report.update(self.report)

        words = [
            "--suite",
            "ledger",
            "catalog",
            "plain",
            "io",
            "--state",
            str(self.args.state_path),
            "--json",
            str(data),
            "--junit",
            str(self.args.junit),
        ]
        with (
            patch.object(cli, "check_processor"),
            patch.object(runner, "execute", finish),
            patch.object(reports, "diagnostic", during_summary),
            patch.dict(os.environ, {}, clear=True),
            redirect_stderr(io.StringIO()),
        ):
            code = cli.main(words)
        self.assertTrue(received)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(data.read_text())["exit_code"], code)
        self.assertEqual(json.loads(self.args.state_path.read_text())["failures"], [])
        self.assertEqual(ET.parse(self.args.junit).getroot().get("tests"), "1")

    def test_dead_reader_cannot_replace_state_or_reports(self):
        reader, writer_fd = os.pipe()
        os.close(reader)
        with os.fdopen(writer_fd, "w") as stream, redirect_stdout(stream), self.assertRaises(OSError):
            reports.publish(self.args, self.report, common.Interrupt())
        self.unchanged()

    def test_json_tokens_and_unicode_can_cross_buffer_boundaries(self):
        self.report["warnings"] = ["界\n\0🌍", "x" * 65536, "å" * 65537, "end"]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            reports.publish(self.args, self.report, common.Interrupt())
        expected = json.dumps(self.report, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        self.assertEqual(out.getvalue(), expected + "\n")
        self.assertEqual(json.loads(self.args.state_path.read_text())["failures"], [])
        self.assertEqual(self.args.junit.read_text(), reports.junit(self.report))

    @patch.dict(os.environ, {}, clear=True)
    def test_merge_hint_replays_worker_options_from_an_index_or_saved_report(self):
        label = "//ledger:payments_test"
        path = self.root / "worker's results.json"
        index = self.root / "failure index.json"
        xml = self.root / "merged.xml"
        for seed, source in ((0, index), (735, path)):
            with self.subTest(seed=seed):
                words = ["merge", "--plan", "plan", "worker", "--json", str(path), "--junit", str(xml)]
                if source == index:
                    words += ["--state", str(index)]
                a = cli.parse(words)
                cli.configure(a)
                report = reports.new(a)
                test = case(7, label, "error", "infrastructure", output="worker stdout")
                test["attempts"][0]["processes"][0]["cleanup_errno"] = errno.EACCES
                test["reproduce"] = "worker supplied command"
                suite = {"label": label, "source": "bazel", "timeout_ms": 2007}
                report.update(tests=[test], suites=[suite], exit_code=3)
                report["summary"].update(discovered=1, matched=1, selected=1, errors=1, attempts=1)
                report["settings"].update(
                    seed=seed,
                    retries=1,
                    fail_flaky=True,
                    fail_fast=True,
                    timeout_ms=2007,
                    grace_ms=0,
                    output_limit=4000,
                    memory_mib=512,
                )
                with redirect_stderr(io.StringIO()) as err:
                    reports.publish(a, report, common.Interrupt())
                trace = err.getvalue()
                self.assertIn(f"{label}  ledger::test_7", trace)
                self.assertNotIn("worker supplied command", trace)
                self.assertNotIn("worker stdout", trace)
                reason = ET.parse(xml).find(".//error").get("message")
                self.assertIn(os.strerror(errno.EACCES), reason)
                self.assertIn(reason, trace)
                hint = next(line for line in trace.splitlines() if "rattle-test rerun" in line)
                replay = cli.parse(shlex.split(hint)[2:])
                cli.configure(replay)
                cli.previous(replay)
                self.assertEqual(replay.previous_path, source)
                self.assertEqual(replay.targets, [label])
                self.assertTrue(replay.no_state and replay.fail_flaky)
                self.assertFalse(replay.fail_fast)
                self.assertEqual((replay.seed, replay.retries), (seed, 1))
                self.assertEqual((replay.timeout, replay.grace), (2007, 0))
                self.assertEqual((replay.memory_mib, replay.output_limit), (512, 4000))

    def test_merge_bounds_failure_details_and_warnings_without_shortening_json(self):
        a = cli.parse(["merge", "--plan", "plan", "worker1", "worker0", "--json", "-"])
        a.xml_env = None
        report = reports.new(a)
        report["settings"].update(retries=1, fail_flaky=True)
        failed = [case(i, status="failed", outcome="return_error") for i in range(1, 13)]
        report.update(tests=[flaky_case(0), *failed], exit_code=1)
        report["summary"].update(discovered=13, matched=13, selected=13, failed=12, flaky=1, attempts=14)
        report["warnings"] = ["a long warning\n" + "x" * 100000]
        report["warnings"].extend(f"worker {i}" for i in range(10))
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()) as out:
            reports.warn(report, "merged log budget reached")
            reports.publish(a, report, common.Interrupt())
        trace = err.getvalue()
        self.assertEqual(trace.count("merged log budget reached"), 1)
        self.assertEqual(trace.count("warning: "), 10)
        self.assertIn("2 more warning(s)", trace)
        self.assertIn("[shard 0/2]  ledger  ledger::test_0", trace)
        self.assertIn("[shard 1/2]  ledger  ledger::test_1", trace)
        self.assertIn("passed on attempt 2 (--fail-flaky)", trace)
        self.assertIn("3 more failing case(s)", trace)
        self.assertNotIn("ledger::test_12", trace)
        self.assertNotIn("--from", trace)
        self.assertLess(len(trace), 4096)
        self.assertEqual(json.loads(out.getvalue()), report)

    def test_merge_requires_explicit_artifacts_and_respects_quiet(self):
        a = cli.parse(["merge", "--plan", "plan", "worker", "--json", str(self.root / "all.json")])
        a.xml_env = None
        report = reports.new(a)
        report["settings"].update(seed=735, retries=1)
        report["suites"] = [{"source": "artifacts", "label": "ledger", "timeout_ms": 60000}]
        report["tests"] = [case(1, status="failed", outcome="return_error"), flaky_case(2)]
        report["summary"].update(discovered=2, matched=2, selected=2, failed=1, flaky=1, attempts=3)
        report["exit_code"] = 1
        for quiet in (True, False):
            a.quiet = quiet
            with redirect_stderr(io.StringIO()) as err:
                reports.publish(a, report, common.Interrupt())
            trace = err.getvalue()
            self.assertIn("ledger::test_1", trace)
            self.assertNotIn("ledger::test_2", trace)
            self.assertNotIn("reproduce", trace)
            self.assertEqual("original --suite inputs" in trace, not quiet)
            self.assertEqual("--no-state --seed 735 --retries 1" in trace, not quiet)

    def test_junit_counts_attempts_locations_and_escaped_evidence(self):
        flaky = case(1, "bank 🪙 <&>", "flaky")
        first = {"kind": "exit", "code": 51, "route": "plain", "stderr": "bad\x00&", "stdout": ""}
        flaky["attempts"].insert(0, {"number": 1, "outcome": "return_error", "processes": [first]})
        flaky["attempts"][-1]["number"] = 2
        last = flaky["attempts"][-1]["processes"][0]
        last.update(route="io", stderr="ran", location={"file": "a&b.rt", "line": 3, "column": 1})
        ignored = case(2, "ledger", "ignored", "ignored")
        ignored["attempts"].clear()
        self.report["tests"] = [
            flaky,
            ignored,
            case(3, "ledger", "failed", "return_error"),
            case(4, "ledger", "cancelled", "cancelled"),
            case(5, flaky["suite"]),
        ]
        self.report["exit_code"] = 130
        for strict in (False, True):
            self.report["settings"]["fail_flaky"] = strict
            root = ET.fromstring(reports.junit(self.report))
            totals = [root.get(key) for key in ("tests", "failures", "errors", "skipped")]
            self.assertEqual(totals, ["5", "2" if strict else "1", "1", "1"])
            self.assertEqual([s.get("name") for s in root], [flaky["suite"], "ledger"])
            self.assertEqual([s.get("tests") for s in root], ["2", "3"])
            node = root.find("testsuite/testcase")
            self.assertEqual((node.get("file"), node.get("line")), ("a&b.rt", "3"))
            self.assertEqual(node.find(".//property[@name='attempts']").get("value"), "2")
            self.assertEqual(node.find("failure[@type='flaky']") is not None, strict)
            self.assertEqual(
                node.findtext("system-err"),
                "Attempt outcomes: return_error, passed\n[attempt 1, plain, stderr]\n"
                "bad\\u0000&\n[attempt 2, io, stderr]\nran",
            )

    def test_large_binary_junit_does_not_materialize_the_document(self):
        # One large capture and many smaller ones. One non-BMP label would
        # force a single Unicode document to use four bytes per character.
        reports.junit(self.report)  # Load XML helpers before measuring.
        self.args.json = self.args.state_path = None
        self.report["tests"] = [case(0, "ledger🌍", output="\0" * (1 << 20))]
        self.report["tests"].extend(case(i + 1, output="\0" * 65536) for i in range(16))
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            initial = tracemalloc.get_traced_memory()[0]
            with redirect_stderr(io.StringIO()):
                reports.publish(self.args, self.report, common.Interrupt())
            peak = tracemalloc.get_traced_memory()[1] - initial
        finally:
            if not tracing:
                tracemalloc.stop()
        self.assertGreaterEqual(self.args.junit.stat().st_size, 12 << 20)
        self.assertLess(peak, 8 << 20)

    def test_capture_does_not_decode_across_a_gap(self):
        # The first stream retained the edges of b"\xc3x\xa9". The second
        # contains the same adjacent bytes without truncation.
        result = processes.unpack(b"RHG1 exit 50 8 64 3 2 2 2\n\xc3\xa9\xc3\xa9", 2)
        record = reports.LogBudget().capture(result, "plain", "passed")
        self.assertEqual(base64.b64decode(record["stdout_base64"]), b"\xc3\xa9")
        self.assertEqual(record["stdout"].count("�"), 2)
        self.assertIn("omitted", record["stdout"])
        self.assertEqual(record["stderr"], "é")
        self.assertNotIn("stderr_base64", record)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--writer":
        sys.exit(writer(sys.argv[2]))
    unittest.main()
