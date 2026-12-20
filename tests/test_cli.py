"""Black-box tests of the compiled Rattle engine with controlled OS observations.

Run scripts/build first. The peer is a C fault injector, never the compiler or
a second implementation of the planner. See test_rattle.py for real suites.
"""

import base64
import json
import os
import shlex
import signal
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def environment():
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TEST_", "TESTBRIDGE_", "RUNFILES_", "FIXTURE_", "XML_OUTPUT"))
    }


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory(prefix="rattle peer ")
        cls.addClassCleanup(cls.td.cleanup)
        cls.plain = Path(cls.td.name) / "peer"
        cls.io = Path(cls.td.name) / "peer-io"
        subprocess.run(
            [
                os.environ.get("CC", "cc"),
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                REPO / "tests/fixture.c",
                "-o",
                cls.plain,
            ],
            check=True,
        )
        cls.io.hardlink_to(cls.plain)
        cls.cli = os.environ.get("RATTLE_TEST", str(REPO / "host/rattle-test"))

    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="harness 'test' ")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.manifest = self.root / "my list"
        self.log = self.root / "started"
        self.xml = self.root / "report.xml"
        self.state = self.root / ".rattle-test/last-failed.json"
        self.env = environment() | {"FIXTURE_LOG": str(self.log)}
        self.source = ["--suite", "peer's suite", str(self.manifest), str(self.plain), str(self.io)]

    def write(self, *items):
        self.manifest.write_text("".join(f"{i:016x} sample::{name}\n" for i, name in enumerate(items, 1)))

    def invoke(self, *extra, command="run", code=0, source=None):
        words = [self.cli, command, *(self.source if source is None else source), "--json", "-", *extra]
        p = subprocess.run(words, cwd=self.root, env=self.env, capture_output=True, timeout=15)
        self.trace = p.stderr.decode()
        self.assertNotIn("Traceback", self.trace)
        self.assertEqual(p.returncode, code, self.trace[-4000:])
        report = json.loads(p.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["exit_code"], code)
        self.assertEqual(report["command"], command)
        return report


class Command(Fixture):
    def test_list_is_non_executing_and_does_not_need_executables(self):
        self.write("one", "two ignored", "three panics 6e", "alpha::four")
        view = self.invoke(command="list", source=[*self.source[:3], "missing-plain", "missing-io"])
        self.assertEqual(view["summary"]["selected"], 4)
        self.assertEqual([t["status"] for t in view["tests"]], ["listed"] * 4)
        self.assertTrue(view["tests"][1]["ignored"])
        self.assertEqual(view["tests"][2]["expected_hex"], "6e")
        self.assertFalse(self.log.exists())
        self.assertFalse(self.state.exists())

    def test_alternatives_intersections_and_component_exclusion(self):
        self.write("acct::x", "acct::hidden::x", "acct2::x", "acct::y", "acct::xy", "acct::z ignored")
        r = self.invoke(
            "-k",
            "::x",
            "-k",
            "::y",
            "--module",
            "sample::acct",
            "--glob",
            "*::?",
            "--exclude-module",
            "sample::acct::hidden",
            "--exclude",
            "::y",
        )
        self.assertEqual([t["name"] for t in r["tests"]], ["sample::acct::x"])
        self.assertEqual(r["summary"]["discovered"], 6)
        self.assertEqual(r["summary"]["passed"], 1)
        self.assertFalse(r["build"])

    def test_repeated_suite_labels_are_independent_and_ordered(self):
        self.write("one", "two")
        source = [*self.source, "--suite", "aardvark", *self.source[2:]]
        report = self.invoke(source=source)
        self.assertEqual(report["summary"]["passed"], 4)
        labels = [t["suite"] for t in report["tests"]]
        self.assertEqual(labels, ["aardvark"] * 2 + [self.source[1]] * 2)

    def test_bazel_reproduction_restricts_existing_exact_flags_and_keeps_state(self):
        self.write("fail", "fail_sibling", "slow ignored")
        self.env.update(TEST_TMPDIR=str(self.root), TEST_SRCDIR=str(self.root))
        prior = self.root / "earlier"
        prior.write_text("keep me")
        fixed = ("--state", str(prior), "--exact", "sample::fail_sibling", "--exact", "sample::fail")
        initial = self.invoke(*fixed, "--seed", "735", "--retries", "1", code=1)
        prior.write_text("keep me")
        failed = next(t for t in initial["tests"] if t["status"] == "failed")
        words = shlex.split(failed["reproduce"])
        self.assertIn("--nocache_test_results", words)
        args = [w.removeprefix("--test_arg=") for w in words if w.startswith("--test_arg=")]
        result = self.invoke(*fixed, *args, code=1)
        self.assertEqual([t["name"] for t in result["tests"]], ["sample::fail"])
        self.assertEqual(result["settings"]["jobs"], 1)
        self.assertEqual(result["settings"]["seed"], 735)
        self.assertEqual(result["summary"]["attempts"], 2)
        self.assertEqual(prior.read_text(), "keep me")

    def test_exact_replay_requires_one_suite_and_an_actual_match(self):
        self.write("one", "slow ignored")
        r = self.invoke("--replay-case", "sample::slow")
        self.assertEqual(r["summary"]["passed"], 1)
        self.assertFalse(self.state.exists())
        self.invoke("--replay-case", "sample::gone", "--allow-empty", code=5)
        source = [*self.source, "--suite", "other", *self.source[2:]]
        self.invoke("--replay-case", "sample::one", source=source, code=2)

    def test_shards_partition_and_seed_only_affects_order(self):
        self.write(*(f"unit_{i}" for i in range(61)))

        def order(*flags):
            return [t["id"] for t in self.invoke(*flags, command="list")["tests"]]

        shuffled = order("--seed", "18446744073709551615")
        self.assertEqual(shuffled, order("--seed", "18446744073709551615"))
        self.assertNotEqual(shuffled, order("--seed", "0"))
        all_ids = set()
        for shard in range(7):
            selected = order("--shard", f"{shard}/7", "--seed", "18446744073709551615")
            self.assertEqual(selected, [x for x in shuffled if int(x, 16) % 7 == shard])
            self.assertTrue(all_ids.isdisjoint(selected))
            all_ids.update(selected)
        self.assertEqual(all_ids, set(order()))
        self.assertFalse(self.log.exists())

    def test_empty_shard_is_success_but_global_miss_is_not(self):
        self.write("one")
        view = self.invoke("--shard", "0/3")
        self.assertEqual((view["summary"]["matched"], view["summary"]["selected"]), (1, 0))
        self.assertEqual(self.invoke("-k", "no_such", code=5)["tests"], [])
        self.assertEqual(self.invoke("-k", "no_such", "--allow-empty")["tests"], [])
        self.assertFalse(self.state.exists())
        self.assertFalse(self.log.exists())

    def test_observations_preserve_exit_signal_distinction(self):
        self.write(
            "one",
            "fail",
            "panic",
            "assertion",
            "manual132 panics",
            "manual124",
            "manual133",
            "zero",
            "trap panics",
            "segv panics",
            "silent panics",
            "normal panics",
            "wrong panics 6578706563746564",
            "expected::panic panics 746f74616c",
            "after",
        )
        r = self.invoke("-j", "4", "--junit", self.xml, code=1)
        outcomes = [test["outcome"] for test in r["tests"]]
        self.assertEqual(
            outcomes,
            [
                "passed",
                "return_error",
                "panic",
                "assertion",
                "unexpected_exit",
                "unexpected_exit",
                "unexpected_exit",
                "unexpected_exit",
                "trap",
                "signal",
                "passed",
                "missing_panic",
                "wrong_message",
                "passed",
                "passed",
            ],
        )
        self.assertEqual(r["summary"]["passed"], 4)
        self.assertEqual(r["summary"]["failed"], 11)
        self.assertEqual(ET.parse(self.xml).getroot().get("failures"), "11")
        self.assertIn("src/lib.rt:37:9", self.trace)
        self.assertIn("unexpected Rattle panic [SIGILL] at src/lib.rt:37:9", self.trace)
        self.assertIn("possible stack or heap exhaustion [SIGTRAP]", self.trace)
        self.assertEqual(
            r["tests"][2]["attempts"][0]["processes"][0]["location"],
            {"file": "src/lib.rt", "line": 37, "column": 9},
        )
        case = ET.parse(self.xml).find(".//testcase[@name='sample::panic']")
        self.assertEqual((case.get("file"), case.get("line")), ("src/lib.rt", "37"))
        self.assertEqual(case.find("failure").get("message").count("SIGILL"), 1)
        self.assertIn("rattle-test rerun", self.trace)
        failing = r["tests"][1]
        words = shlex.split(failing["reproduce"])
        self.assertEqual(words[:2], ["rattle-test", "run"])
        again = self.invoke(*words[2:], source=[], code=1)
        self.assertEqual([t["id"] for t in again["tests"]], [failing["id"]])

    def test_io_moves_the_slot_and_attempts_restart_at_plain(self):
        self.write("io", "iofail", "ok")
        r = self.invoke("--retries", "1", "-j", "1")
        self.assertEqual(r["summary"]["attempts"], 4)
        self.assertEqual(r["summary"]["flaky"], 1)
        self.assertEqual(r["tests"][1]["status"], "flaky")
        for attempt in r["tests"][1]["attempts"]:
            self.assertEqual([p["route"] for p in attempt["processes"]], ["plain", "io"])
            self.assertEqual(attempt["processes"][0]["outcome"], "dispatch_io")
        self.assertIn("receipt:", r["tests"][0]["attempts"][0]["processes"][1]["stdout"])

    def test_redirect_inherits_attempt_timeout(self):
        self.write("slowio", "after")
        r = self.invoke("--timeout", "0.24", "--grace", "0.01", "-j", "1", code=1)
        self.assertEqual([t["outcome"] for t in r["tests"]], ["timeout", "passed"])
        self.assertEqual(len(r["tests"][0]["attempts"][0]["processes"]), 2)

    def test_unknown_id_is_infrastructure_and_never_retried(self):
        self.write("unknown", "after")
        r = self.invoke("--retries", "4", "-j", "1", code=3)
        self.assertEqual([t["outcome"] for t in r["tests"]], ["unknown_id", "passed"])
        self.assertEqual(r["summary"]["attempts"], 2)
        empty = self.root / "empty-io-harness"
        empty.touch()
        self.write("one")
        self.invoke(source=[*self.source[:-1], str(empty)])
        self.write("io")
        r = self.invoke(source=[*self.source[:-1], str(empty)], code=3)
        self.assertEqual(r["tests"][0]["outcome"], "infrastructure")

    def test_retry_is_visible_in_human_json_and_junit_reports(self):
        self.write("flaky", "one")
        self.assertEqual(self.invoke("--retries", "1")["summary"]["flaky"], 1)
        self.assertEqual(json.loads(self.state.read_text())["failures"], [])
        r = self.invoke("--retries", "2", "--fail-flaky", "--junit", self.xml, code=1)
        self.assertEqual(r["summary"]["attempts"], 3)
        self.assertIn("passed on attempt 2", self.trace)
        xml = ET.parse(self.xml)
        self.assertEqual(xml.find(".//failure").get("type"), "flaky")
        self.assertIn("attempt 1", xml.find(".//system-err").text)
        self.assertIn("attempt 2", xml.find(".//system-err").text)
        self.assertEqual(json.loads(self.state.read_text())["failures"][0]["name"], "sample::flaky")

    def test_fail_fast_preserves_queue_and_drains_reserved_slots(self):
        self.write("fail", "hold", "third", "fourth", "ignored ignored")
        r = self.invoke("-j", "2", "--fail-fast", code=1)
        self.assertEqual(
            [t["status"] for t in r["tests"]], ["failed", "passed", "skipped", "skipped", "ignored"]
        )
        self.assertEqual(len(self.log.read_text().splitlines()), 2)
        self.assertEqual(len(json.loads(self.state.read_text())["failures"]), 3)
        r = self.invoke(command="rerun", code=1)
        self.assertEqual(r["summary"]["selected"], 3)
        self.assertEqual(len(json.loads(self.state.read_text())["failures"]), 1)

    def test_partial_suite_rerun_can_clear_two_suites_independently(self):
        self.write("toggle", "one")
        other = ["--suite", "another", *self.source[2:]]
        report = self.invoke(code=1, source=[*self.source, *other])
        self.assertEqual(report["summary"]["failed"], 2)
        self.env["FIXTURE_FIXED"] = "1"
        self.assertEqual(self.invoke(command="rerun")["summary"]["passed"], 1)
        self.assertNotIn("rattle-test rerun", self.trace)
        self.assertIn("another", self.trace)
        index = json.loads(self.state.read_text())
        self.assertEqual([x["suite"] for x in index["failures"]], ["another"])
        self.assertEqual(self.invoke(command="rerun", source=other)["summary"]["passed"], 1)
        self.assertEqual(json.loads(self.state.read_text())["failures"], [])

    def test_sharded_import_does_not_strand_failures_in_an_unrelated_index(self):
        self.write("toggle", "other::toggle")
        history = self.root / "unsharded.json"
        report = self.invoke(code=1)
        self.assertEqual(report["summary"]["failed"], 2)
        history.write_text(json.dumps(report))
        self.env["FIXTURE_FIXED"] = "1"
        for shard in (0, 1):
            run = self.invoke("--from", str(history), "--shard", f"{shard}/2", command="rerun")
            self.assertEqual(run["summary"]["passed"], 1)
            self.assertNotIn("rattle-test rerun", self.trace)
            path = self.state.with_name(f"last-failed-{shard}-of-2.json")
            self.assertEqual(json.loads(path.read_text())["failures"], [])
        self.assertEqual(len(json.loads(self.state.read_text())["failures"]), 2)
        self.assertEqual(json.loads(history.read_text()), report)

    def test_damaged_report_cannot_drop_failures_or_replace_history(self):
        self.write("fail", "other::fail")
        report = self.invoke(code=1)
        self.assertEqual(report["summary"]["failed"], 2)
        before = self.state.read_bytes()
        first, second = report["tests"]
        history = self.root / "damaged.json"
        for patch in (
            {"tests": [first]},
            {"tests": [first, first]},
            {"tests": [first, second | {"status": "running"}]},
            {"tests": [first, second | {"status": "other"}]},
            {"tests": [first, second | {"status": "passed"}]},
            {"failures": [first]},
            {"exit_code": 0},
        ):
            with self.subTest(keys=list(patch)):
                history.write_text(json.dumps(report | patch))
                self.invoke("--from", str(history), command="rerun", code=2)
                self.assertEqual(self.state.read_bytes(), before)

    def test_ignored_failure_reruns_without_silently_skipping(self):
        self.write("toggle ignored", "one")
        r = self.invoke()
        self.assertEqual(r["summary"]["ignored"], 1)
        self.invoke("--ignored", code=1)
        self.assertIn("panic expectations", self.trace)
        r = self.invoke(command="rerun", code=1)
        self.assertEqual((r["summary"]["failed"], r["summary"]["ignored"]), (1, 0))
        self.env["FIXTURE_FIXED"] = "1"
        self.assertEqual(self.invoke(command="rerun")["summary"]["passed"], 1)
        self.assertEqual(self.invoke(command="rerun", code=5)["problem"]["kind"], "empty")

    def test_rerun_keeps_stale_failures_and_unselected_entries(self):
        self.write("one", "fail", "fail2")
        report = self.invoke(code=1)
        prev = self.root / "old.json"
        prev.write_text(json.dumps(report))
        self.invoke("--from", str(prev), "--exact", "sample::fail", command="rerun", code=1)
        old = self.state.read_bytes()
        self.assertEqual(len(json.loads(old)["failures"]), 2)
        self.write("one", "renamed", "fail2")
        self.log.unlink()
        self.invoke(command="rerun", code=3)
        self.assertIn("stale", self.trace)
        self.assertEqual(self.state.read_bytes(), old)
        self.assertFalse(self.log.exists())
        self.write("one", "fail")
        self.invoke(command="rerun", code=3)
        self.assertIn("missing", self.trace)
        self.assertEqual(self.state.read_bytes(), old)

    def test_truncation_cannot_join_halves_into_a_panic(self):
        self.write("flood panics 686561647461696c", "after")
        r = self.invoke("--output-limit", "28", "--retries", "4", code=3)
        t = r["tests"][0]
        self.assertEqual(t["outcome"], "incomplete_message")
        self.assertEqual(len(t["attempts"]), 1)
        p = t["attempts"][0]["processes"][0]
        self.assertTrue(p["stderr_truncated"])
        self.assertIn("bytes omitted", p["stderr"])
        self.assertEqual(r["summary"]["passed"], 1)
        self.assertEqual(self.invoke(code=1)["tests"][0]["outcome"], "wrong_message")

    def test_binary_logs_xml_and_shell(self):
        self.write("binary")
        r = self.invoke("--junit", self.xml, code=1)
        p = r["tests"][0]["attempts"][0]["processes"][0]
        self.assertEqual(base64.b64decode(p["stdout_base64"]), b"\x00\xff\x1b[2J&<>]")
        self.assertNotIn("\x1b", self.trace)
        self.assertIn("\\u001b", self.trace)
        out = ET.parse(self.xml).find(".//system-out").text
        self.assertIn("&<>", out)
        self.assertIn("\\u0000", out)

    def test_manifest_validation_precedes_side_effects(self):
        for malformed in (
            "",
            "zzz x::q",
            "1 x::diff",
            "2 x::a",
            "2 x::b panics af0",
            "2 x::b ignored panics",
            "2 no_qualifier",
            "2 x::b\tpanics\tfG",
        ):
            with self.subTest(label=malformed):
                self.manifest.write_text("1 x::a\n" + malformed + "\n")
                self.invoke(code=3)
                self.assertFalse(self.log.exists())
                self.assertFalse(self.state.exists())
        self.manifest.write_bytes(b"1 x::a\n2 x::b\xff\n")
        self.invoke(code=3)
        self.assertFalse(self.log.exists())

    def test_cut_catalog_must_not_relax_an_expected_panic(self):
        for tail in (b"panics ", b"panics 4f", b"panics 4f4b"):
            with self.subTest(tail=tail):
                self.manifest.write_bytes(b"1 sample::one\n2 sample::panic " + tail)
                result = self.invoke(code=3)
                self.assertIn(":2: unterminated test record", result["problem"]["message"])
                self.assertFalse(self.log.exists())
                self.assertFalse(self.state.exists())
        self.manifest.write_bytes(b"1 sample::one\r\n2 sample::panic panics \r")
        self.assertEqual(self.invoke()["summary"]["passed"], 2)

    def test_history_requires_a_regular_file_but_accepts_a_link_to_one(self):
        fifo = self.root / "history.pipe"
        os.mkfifo(fifo)
        for path in (fifo, "/dev/null"):
            with self.subTest(path=path):
                result = self.invoke("--from", str(path), "--no-state", command="rerun", code=2)
                self.assertIn("regular input file", result["problem"]["message"])
                self.assertFalse(self.log.exists())
        self.write("toggle")
        self.invoke(code=1)
        link = self.root / "history-link"
        link.symlink_to(self.state)
        self.env["FIXTURE_FIXED"] = "1"
        self.assertEqual(
            self.invoke("--from", str(link), "--no-state", command="rerun")["summary"]["passed"], 1
        )

    def test_bazel_shard_environment_and_private_tmp(self):
        self.write("examine", "other::examine", "three::examine", "four::examine")
        marker = self.root / "sharded"
        self.env.update(
            TEST_SHARD_INDEX="1",
            TEST_TOTAL_SHARDS="2",
            TESTBRIDGE_TEST_ONLY="*::examine",
            TEST_SHARD_STATUS_FILE=str(marker),
            XML_OUTPUT_FILE=str(self.xml),
            TEST_TMPDIR=str(self.root),
            TEST_SRCDIR=str(self.root),
        )
        r = self.invoke("--seed", "42")
        self.assertTrue(marker.exists())
        self.assertEqual(ET.parse(self.xml).getroot().get("tests"), "2")
        self.assertFalse(self.state.exists())
        directories = set()
        for t in r["tests"]:
            out = t["attempts"][0]["processes"][0]["stdout"]
            prefix = "42 peer's suite 1 "
            self.assertTrue(out.startswith(prefix))
            tmp = Path(out.removeprefix(prefix).strip())
            self.assertFalse(tmp.exists())
            directories.add(tmp)
        self.assertEqual(len(directories), 2)

    def test_test_can_delete_its_temporary_directory(self):
        self.write("remove_tmp", "after")
        self.assertEqual(self.invoke("-j", "1")["summary"]["passed"], 2)

    def assert_reaped(self, log):
        pids = [int(line.split()[1]) for line in log.splitlines()]
        self.assertGreaterEqual(len(pids), 2)
        for pid in pids:
            self.assertFalse(Path(f"/proc/{pid}").exists(), f"still running or zombie pid {pid}")

    def test_timeout_reaps_descendants_and_next_case_runs(self):
        self.write("tree", "after")
        r = self.invoke("-j", "1", "--timeout", ".3", "--grace", ".04", code=1)
        self.assertEqual([t["outcome"] for t in r["tests"]], ["timeout", "passed"])
        self.assertIn("detached", self.log.read_text())
        self.assert_reaped(self.log.read_text())

    def test_interrupted_batch_neither_launches_more_nor_clears_state(self):
        self.write("tree", "tree2", "never")
        self.state.parent.mkdir()
        self.state.write_text("preserve this")
        output = self.root / "cancelled.json"
        with subprocess.Popen(
            [
                self.cli,
                "run",
                *self.source,
                "-j",
                "2",
                "--timeout",
                "20",
                "--grace",
                ".05",
                "--json",
                output,
                "--junit",
                self.xml,
            ],
            cwd=self.root,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                end = time.monotonic() + 8
                while time.monotonic() < end and proc.poll() is None:
                    if self.log.exists() and self.log.read_text().count("detached") == 2:
                        break
                    time.sleep(0.02)
                self.assertTrue(self.log.exists())
                self.assertEqual(self.log.read_text().count("detached"), 2)
                proc.send_signal(signal.SIGTERM)
                _, err = proc.communicate(timeout=6)
                self.assertEqual(proc.returncode, 143, err.decode())
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assert_reaped(self.log.read_text())
        self.assertNotIn("never", self.log.read_text())
        self.assertEqual(self.state.read_text(), "preserve this")
        self.assertEqual(json.loads(output.read_text())["problem"]["kind"], "cancelled")
        self.assertEqual(ET.parse(self.xml).find(".//error").get("type"), "cancelled")


if __name__ == "__main__":
    unittest.main()
