"""OS adapter tests. No native engine, Bazel workspace or network required."""

import argparse
import errno
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import builds  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402
import processes  # noqa: E402
import reports  # noqa: E402
import runner  # noqa: E402


def args(*words):
    a = cli.parse(list(words))
    cli.configure(a)
    return a


class Settings(unittest.TestCase):
    def setUp(self):
        keys = {k: v for k, v in os.environ.items() if not k.startswith(("TEST", "XML_", "BAZEL"))}
        env = patch.dict(os.environ, keys, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_darwin_only_allows_configured_analysis_and_saved_reports(self):
        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(builds, "prepare", return_value=[]) as prepare,
            patch.object(cli.reports, "publish"),
        ):
            self.assertEqual(cli.main(["targets", "//..."]), 0)
            prepare.assert_called_once()
            prepare.reset_mock()
            for args in (
                ["list"],
                ["run", "--no-state"],
                ["verify"],
                ["verify", "--antt", "examples/gate"],
                ["merge", "--plan", "plan.json", "shard.json"],
            ):
                with self.subTest(args=args):
                    self.assertEqual(cli.main(args), 3)
            prepare.assert_not_called()

    def test_durations(self):
        self.assertEqual(cli.seconds("0.001"), 1)
        self.assertEqual(cli.seconds("0.0011"), 2)
        self.assertEqual(cli.seconds("2.007"), 2007)
        self.assertEqual(cli.seconds("4.001"), 4001)
        self.assertEqual(cli.seconds("0.0030000000000000000000000000001"), 4)
        initial = args("--timeout", "2.0061", "--grace", "2.0069")
        again = args(*reports.execution_flags(initial))
        self.assertEqual((again.timeout, again.grace), (2007, 2007))
        self.assertEqual(cli.seconds("86400"), 86400000)
        for raw in ("0.0001", "0", "-1", "inf", "nan", "x", "86401", "1e9999999999", "86400.00000000001"):
            with self.assertRaises(argparse.ArgumentTypeError):
                cli.seconds(raw)

    def test_defaults_and_arg_validation(self):
        a = args()
        self.assertEqual((a.command, a.index, a.count), ("run", 0, 1))
        self.assertTrue(1 <= a.jobs <= 8)
        self.assertEqual(a.state_path, Path(".rattle-test/last-failed.json"))
        self.assertEqual(args("run", "-k", "x", "-k", "y").selectors, [("filter", "x"), ("filter", "y")])
        self.assertEqual(args("rerun", "--shard", "2/4").previous_path.name, "last-failed-2-of-4.json")
        for words in (
            ("-k", ""),
            ("--exact", "a\nb"),
            ("--state", "x", "--no-state"),
            ("--suite", "s", "l", "p", "i", "//a:b"),
            ("--junit", "-"),
        ):
            with self.subTest(words=words), self.assertRaises(common.Problem):
                args(*words)
        for words in (
            ("-j", "0"),
            ("--jobs", "257"),
            ("--seed", str(1 << 64)),
            ("--reti", "1"),
            ("--output-limit", "0"),
            ("--memory-mib", "-1"),
        ):
            with (
                self.subTest(words=words),
                self.assertRaises(SystemExit) as error,
                redirect_stderr(io.StringIO()),
            ):
                args(*words)
            self.assertEqual(error.exception.code, 2)

    def test_bazel_shards_and_bridge(self):
        for raw in ("0", "0/0", "1/1", "2/1", "-1/2", "+1/2", "1/2/3", "1/2\n"):
            with self.assertRaises(common.Problem):
                cli.partition(raw)
        os.environ.update(
            TEST_SHARD_INDEX="1",
            TEST_TOTAL_SHARDS="2",
            TEST_TMPDIR="x",
            TEST_SRCDIR="y",
            TESTBRIDGE_TEST_ONLY="crate::*",
        )
        a = args("--shard", "1/2")
        self.assertTrue(a.bazel_test and a.allow_empty)
        self.assertIsNone(a.state_path)
        self.assertEqual(a.selectors, [("bridge", "crate::*")])
        with self.assertRaises(common.Problem):
            args("--shard", "0/2")

    def test_input_protocol_does_not_accept_duplicates(self):
        a = args("--suite", "foo", "l", "p", "i", "--suite", "foo", "x", "y", "z")
        with self.assertRaises(common.Problem):
            cli.static_suites(a)

    def test_bazel_ignored_reproducer_respects_existing_target_args(self):
        a = args("--ignored")
        a.bazel_test = True
        suite = common.Suite("//:7 payments' snapshot", Path("list"), Path("plain"), Path("io"))
        words = shlex.split(reports.reproduce(a, suite, {"name": "wallet::slow", "ignored": True}))
        self.assertIn(suite.label, words)
        self.assertIn("--test_sharding_strategy=disabled", words)
        flags = [word.removeprefix("--test_arg=") for word in words if word.startswith("--test_arg=")]
        replay = args("--ignored", *flags)
        self.assertTrue(replay.ignored)
        self.assertFalse(replay.include_ignored)
        self.assertEqual(replay.exact, ["wallet::slow"])


class Boundary(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_processor_features_cover_every_allowed_cpu(self):
        flags = "pni ssse3 sse4_1 sse4_2 movbe popcnt avx avx2 bmi1 bmi2 f16c fma xsave abm"
        advanced = (
            " avx512f avx512bw avx512cd avx512dq avx512vl avx512vbmi"
            " avx512_vbmi2 avx512_vnni avx512_vpopcntdq"
        )

        def check(data, cpus, processor="x86-64-v3"):
            with (
                patch.object(common.sys, "platform", "linux"),
                patch.object(common.platform, "machine", return_value="x86_64"),
                patch.object(common.os, "sched_getaffinity", create=True, return_value=cpus),
                patch.object(Path, "open", return_value=io.StringIO(data)),
            ):
                common.check_processor(processor)

        first = f"processor : 0\nflags : {flags}{advanced}\n\n"
        for feature in ("pni", "ssse3", "sse4_1", "sse4_2", "abm", "fma"):
            data = first + f"processor : 8\nflags : {flags.replace(feature, '')}\n"
            check(data, {0})
            with self.subTest(feature=feature), self.assertRaisesRegex(common.Problem, "CPU 8"):
                check(data, {0, 8})
        check(first.replace("abm", "lzcnt").replace("pni", "sse3"), {0}, "x86-64-v4")
        with self.assertRaisesRegex(common.Problem, "avx512vbmi"):
            check(first.replace(" avx512vbmi ", " "), {0}, "x86-64-v4")
        with self.assertRaisesRegex(common.Problem, "cannot determine"):
            check(first, {0, 5})

    def test_xml_escaping_and_signal_payload(self):
        controls = "界\t\x00\x1b\r\n\x7f\uffff\ud800\u2069"
        text = common.safe_text(controls)
        self.assertEqual(text, "界\t\\u0000\\u001b\\u000d\n\\u007f\\uffff\\ud800\\u2069")
        report = reports.new(cli.parse([]))
        report["problem"] = {"message": controls, "kind": "compile", "log": controls}
        xml = ET.fromstring(reports.junit(report))
        self.assertEqual(xml.find(".//error").text, text)
        self.assertEqual(xml.attrib["errors"], "1")

    def test_large_ascii_logs_use_the_same_escaping_at_chunk_boundaries(self):
        alphabet = "".join(map(chr, range(128)))
        for n in (4095, 4096, 4097, 32768, 65536):
            for sample in (alphabet, "\x1b[33mhello\x1b[0m\n", "中\x00文\u202e"):
                raw = (sample * (1 + n // len(sample)))[:n]
                with self.subTest(size=n):
                    self.assertEqual(common.safe_text(raw), raw.translate(common._ESCAPES))

    def test_guard_payload(self):
        value = processes.unpack(b"RHG1 signal 4 100 0 7 2 3 2\nabc\xff\x00", 3)
        self.assertEqual(value.stdout, b"abc")
        self.assertEqual(value.stderr, b"\xff\x00")
        self.assertEqual(value.event((0, 1, "io")), "E\t0\t1\tio\tsignal\t4\t1\tff00\n")
        log = reports.LogBudget(budget=4)
        proc = log.capture(value, "io", "panic")
        self.assertEqual(proc["stderr_base64"], "/wA=")
        self.assertTrue(proc["stdout_truncated"])
        self.assertEqual(log.omitted, 3)
        self.assertEqual(log.remaining, 2)

    def test_cleanup_failure_explains_the_error_and_preserves_raw_status(self):
        for kind, code, observed in (("exit", 50, "[exit 50]"), ("signal", 4, "[SIGILL]")):
            with self.subTest(kind=kind):
                result = processes.Observation(kind, code, 1, 0, 0, 0, b"", b"", cleanup_errno=errno.EACCES)
                test = {
                    "status": "error",
                    "outcome": "infrastructure",
                    "duration_us": 0,
                    "attempts": [{"number": 1, "processes": []}],
                }
                runner._capture([test], reports.LogBudget(), ((0, 1, "plain"), result))
                message = reports.describe(test)
                self.assertIn("temporary directory cleanup failed", message)
                self.assertIn(os.strerror(errno.EACCES), message)
                self.assertIn(f"errno {errno.EACCES}", message)
                self.assertIn(observed, message)

    def test_guard_rejects_malformed_header_or_payload(self):
        for packet in (
            b"",
            b"RHG1 exit 50 1 1 0 0 0 0",
            b"RHG2 exit 50 1 0 0 0 0 0\n",
            b"RHG1 exit 50 1 1 3 0 3 0\nab",
            b"RHG1 exit 50 -1 1 0 0 0 0\n",
            b"RHG1 exit 50 1 1 3 0 0 0\n",
            b"RHG1 exit 50 1 1 0 0 0 0\njunk",
        ):
            with self.subTest(header=packet), self.assertRaises(common.Problem):
                processes.unpack(packet, 64)

    def test_atomic_write_rolls_back_on_late_error(self):
        previous = self.root / "last.json"
        previous.write_text("still here")
        with self.assertRaises(OSError), common.staged_file(previous, lambda f: f.write("replacement")):
            self.assertEqual(previous.read_text(), "still here")
            raise OSError("full disk")
        self.assertEqual(previous.read_text(), "still here")
        self.assertEqual(list(self.root.iterdir()), [previous])

    def test_refuses_output_aliases_and_executables(self):
        original = self.root / "manifest"
        original.write_text("1 crate::safe\n")
        alias = self.root / "alias"
        alias.symlink_to(original)
        exe = self.root / "plain"
        exe.write_text("executable")
        exe.chmod(0o755)
        source = ["--suite", "s", str(original), str(exe), str(self.root / "io")]
        for options in (
            ["--json", str(original)],
            ["--junit", str(alias)],
            ["--state", str(exe)],
            ["--json", str(alias), "--junit", str(alias)],
            ["--json", str(self.root)],
        ):
            with self.subTest(options=options), redirect_stderr(io.StringIO()):
                self.assertIn(cli.main([*source, *options]), (2, 3))
        self.assertTrue(alias.is_symlink())
        self.assertEqual(original.read_text(), "1 crate::safe\n")
        self.assertEqual(exe.read_text(), "executable")

    def test_failure_history_in_read_only_worktree_is_diagnosed_before_build(self):
        root = self.root / "read-only"
        root.mkdir()
        index = root / "history" / "nested" / "failed.json"
        stderr = io.StringIO()
        with (
            patch.object(os, "access", return_value=False) as access,
            patch.object(builds, "prepare") as build,
            redirect_stderr(stderr),
        ):
            self.assertEqual(cli.main(["--state", str(index)]), 3)
            access.assert_called_once_with(root, os.W_OK | os.X_OK)
            build.assert_not_called()
        self.assertIn("--no-state", stderr.getvalue())
        self.assertIn("--state FILE", stderr.getvalue())
        self.assertFalse(index.parent.exists())

    def test_nested_report_path_cannot_pass_through_file(self):
        file = self.root / "regular"
        file.touch()
        with self.assertRaisesRegex(OSError, "not a directory"):
            common.check_file(file / "missing" / "results.json")

    def test_empty_selection_and_empty_shard_have_distinct_exit_policies(self):
        row = ["DONE", "0", *(["0"] * len(common.COUNTERS))]
        record = reports.new(args("run"))
        runner._finish(record, row, allow_empty=True)
        with self.assertRaisesRegex(common.Problem, "contradicts"):
            runner._finish(record, row, allow_empty=False)
        record["summary"].update(discovered=1, matched=1)
        runner._finish(record, row, allow_empty=False)
        self.assertEqual(record["exit_code"], 0)

    def test_no_index_update_when_any_report_fails(self):
        previous = self.root / "last.json"
        previous.write_text("known failure")
        xml = self.root / "report.xml"
        a = cli.parse(["--state", str(previous), "--junit", str(xml), "--json", str(self.root)])
        a.state_path = previous
        report = reports.new(a)
        report["tests"] = [
            {
                "status": "passed",
                "duration_us": 2,
                "suite": "s",
                "id": "0" * 16,
                "name": "x::y",
                "attempts": [],
            }
        ]
        with self.assertRaises(OSError):
            reports.publish(a, report, common.Interrupt())
        self.assertEqual(previous.read_text(), "known failure")
        self.assertFalse(xml.exists())

    def test_failure_reports_have_stable_identities_and_no_shell_input(self):
        path = self.root / "report"
        item = {
            "id": "1" * 16,
            "name": "crate::a",
            "suite": "//pkg:s",
            "status": "failed",
            "reproduce": "do not execute text fields",
        }
        doc = {"schema_version": 1, "tests": [item], "suites": [{"label": "//pkg:s", "source": "bazel"}]}
        path.write_text(json.dumps(doc))
        self.assertEqual(reports.load_failures(path, infer=True), {"//pkg:s": [("1" * 16, "crate::a")]})
        doc["suites"][0]["source"] = "artifacts"
        path.write_text(json.dumps(doc))
        with self.assertRaises(common.Problem):
            reports.load_failures(path, infer=True)
        self.assertIn("//pkg:s", reports.load_failures(path))
        for malformed in (
            None,
            True,
            [],
            {},
            {"schema_version": 1, "failures": "oops"},
            {"schema_version": 1, "failures": [{"id": "", "name": "bad", "suite": 2}]},
            {"schema_version": 2, "failures": []},
            {**doc, "problem": {"kind": "cancelled"}},
        ):
            path.write_text(json.dumps(malformed))
            with self.assertRaises(common.Problem):
                reports.load_failures(path)

    def test_partial_rerun_preserves_unselected_failures(self):
        a = cli.parse(["rerun"])
        a.previous_ids = {"one": [("a" * 16, "a::x"), ("b" * 16, "a::y")]}
        report = reports.new(a)
        report["tests"] = [{"suite": "one", "id": "a" * 16, "name": "a::x", "status": "passed"}]
        self.assertEqual(
            reports._index(a, report)["failures"], [{"suite": "one", "id": "b" * 16, "name": "a::y"}]
        )

    def test_ambiguous_fields_and_unbounded_numbers_cannot_replace_history(self):
        path = self.root / "history"
        for text in (
            '{"schema_version":1,"failures":[{}],"failures":[]}',
            '{"schema_version":1,"failures":[],"extra":NaN}',
            '{"schema_version":1,"failures":[],"extra":1e99999}',
            '{"schema_version":1,"failures":[],"problem":{}}',
            '{"schema_version":1,"failures":[],"suites":'
            '[{"label":"one","source":"bazel"},{"label":"one","source":"artifacts"}]}',
        ):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaises(common.Problem):
                reports.load_failures(path)

    def test_rerun_infers_concrete_bazel_labels_with_spaces(self):
        path = self.root / "previous.json"
        label = "//:7 payments' snapshot"
        data = {
            "schema_version": 1,
            "suites": [{"label": label, "source": "bazel"}],
            "failures": [{"suite": label, "id": "a" * 16, "name": "wallet::test"}],
        }
        path.write_text(json.dumps(data))
        a = args("rerun", "--state", str(path))
        cli.previous(a)
        self.assertEqual(a.targets, [label])
        with redirect_stderr(io.StringIO()) as trace:
            reports._rerun_hint(a, data)
        self.assertIn("rattle-test rerun", trace.getvalue())
        for invalid in ('//:a"b', "//:all", "//:all-targets", "//:a\\b", "//...:x", "//a:*"):
            path.write_text(json.dumps(data).replace(label, json.dumps(invalid)[1:-1]))
            with self.subTest(pattern=invalid), self.assertRaises(common.Problem):
                reports.load_failures(path, infer=True)

    def test_subset_keeps_other_suites_and_their_origins(self):
        path = self.root / "previous.json"
        prior = {
            "schema_version": 1,
            "suites": [{"label": f"//pkg:{name}", "source": "bazel"} for name in ("a", "b")],
            "failures": [
                {"suite": f"//pkg:{name}", "id": name * 16, "name": f"{name}::x"} for name in ("a", "b")
            ],
        }
        path.write_text(json.dumps(prior))
        a = args("rerun", "//pkg:a", "--state", str(path))
        cli.previous(a)
        report = reports.new(a)
        report["suites"] = [prior["suites"][0]]
        report["tests"] = [{**prior["failures"][0], "status": "passed"}]
        path.write_text(json.dumps(reports._index(a, report)))
        self.assertEqual(reports.load_failures(path, infer=True), {"//pkg:b": [("b" * 16, "b::x")]})

    def test_cancelled_supervisor_preserves_previous_state(self):
        path = self.root / "previous.json"
        path.write_text("previous failure")
        a = args("--state", str(path))
        report = reports.new(a)
        report["exit_code"] = 130
        report["tests"] = [{"status": "cancelled"}]
        report["summary"]["cancelled"] = 1
        with redirect_stderr(io.StringIO()):
            reports.publish(a, report, common.Interrupt())
        self.assertEqual(path.read_text(), "previous failure")

    def test_explicit_from_cannot_be_an_output(self):
        path = str(self.root / "last.json")
        for flag in ("--state", "--json", "--junit"):
            with self.subTest(flag=flag), self.assertRaises(common.Problem):
                cli.check_paths(args("rerun", "--from", path, flag, path), [])


class BuildEvidence(unittest.TestCase):
    def test_only_complete_panic_headers_supply_locations(self):
        point = b"folder with spaces/x.rt:42:10"
        raw = b"panicked at " + point + b":\ndetail\n"
        result = processes.Observation("signal", 4, 1, 0, 0, len(raw), b"", raw)
        self.assertEqual(
            runner._location(result, point.hex()),
            {"file": "folder with spaces/x.rt", "line": 42, "column": 10},
        )
        for invalid in ("", "0", "xx", b"other.rt:42:10".hex()):
            with self.assertRaises(common.Problem):
                runner._location(result, invalid)
        result.stderr_bytes += 1
        with self.assertRaises(common.Problem):
            runner._location(result, point.hex())
        result.stderr_bytes -= 1
        result.code = 5
        with self.assertRaises(common.Problem):
            runner._location(result, point.hex())

    def test_labels_do_not_break_out_of_query(self):
        self.assertEqual(builds.label("@@//p:t"), "//p:t")
        self.assertEqual(builds.label("@@rattle+//p:t"), "@@rattle+//p:t")
        for bad in ('//a:b" ) union //...', "-x", "bad\nname", "\\", ""):
            with self.assertRaises(common.Problem):
                builds._patterns([bad])

    def test_failed_event_and_completion(self):
        events = [
            {
                "id": {"targetCompleted": {"label": "@@//pkg:ok", "configuration": {"id": "c"}}},
                "completed": {"success": True},
            },
            {
                "id": {"targetCompleted": {"label": "//pkg:ok", "configuration": {"id": "d"}}},
                "completed": {"success": True},
            },
            {"id": {"targetCompleted": {"label": "//pkg:missing"}}, "completed": {"success": True}},
            {"id": {"targetCompleted": {"label": "//pkg:bad"}}, "completed": {"success": False}},
            {
                "id": {"targetCompleted": {"label": "//pkg:bad", "aspect": "ValidateTarget"}},
                "aborted": {"reason": "INCOMPLETE"},
            },
            {
                "id": {"actionCompleted": {"label": "//pkg:bad"}},
                "action": {"type": "RattleVerdict", "exitCode": 1},
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "events.jsonl"
            path.write_text("\n".join(map(json.dumps, events)) + "\n{")
            errors, completed, problem = builds._build_events(path)
        self.assertIn("invalid Bazel event JSON", problem)
        self.assertEqual(completed, {"//pkg:ok": {"c", "d"}, "//pkg:missing": {None}})
        self.assertEqual(errors, [{"type": "RattleVerdict", "target": "//pkg:bad", "exit_code": 1}])

    def test_bep_requires_one_global_success_and_complete_framing(self):
        # A successful Bazel 9 invocation omits exitCode.code (protobuf zero).
        success = {"overallSuccess": True, "exitCode": {"name": "SUCCESS"}}
        finish = {"id": {"buildFinished": {}}, "finished": success}
        footer = {"id": {"buildMetrics": {}}, "buildMetrics": {}, "lastMessage": True}
        self.assertEqual(list(builds.build_events(map(json.dumps, [finish, footer]))), [finish, footer])
        standalone = finish | {"lastMessage": True}
        self.assertEqual(list(builds.build_events([json.dumps(standalone)])), [standalone])
        for bad in (
            [],
            [footer],
            [finish],
            [finish, finish, footer],
            [finish, footer, footer],
            [finish, footer | {"lastMessage": 1}],
            [finish | {"id": {"progress": {}}}, footer],
            [{"id": {"buildFinished": {}}}, footer],
            [finish | {"finished": {}}, footer],
            [finish | {"finished": success | {"overallSuccess": 1}}, footer],
            [finish | {"finished": success | {"failureDetail": {"message": "failure"}}}, footer],
            [finish | {"finished": success | {"exitCode": {"name": "BUILD_FAILURE"}}}, footer],
            [finish | {"finished": success | {"exitCode": {"name": "SUCCESS", "code": 1}}}, footer],
            [finish | {"finished": success | {"exitCode": {"name": "SUCCESS", "code": False}}}, footer],
            [finish | {"aborted": {}}, footer],
            [finish, {"id": {"buildMetrics": {}}, "lastMessage": True}],
            [{"id": {"targetCompleted": {}}, "completed": {"success": True}}, finish, footer],
            [{"id": {"actionCompleted": {}}, "action": {"success": True, "exitCode": 1}}, finish, footer],
        ):
            with self.subTest(events=bad), self.assertRaises(ValueError):
                list(builds.build_events(map(json.dumps, bad)))
        for damaged in (
            "{",
            b"\xff",
            "null",
            "{}",
            '{"id":null}',
            '{"id":{"progress":{}},"id":{"progress":{}}}',
            '{"id":{"progress":{}},"progress":{"stdout":NaN}}',
        ):
            with self.subTest(line=damaged), self.assertRaises(ValueError):
                list(builds.build_events([json.dumps(finish), damaged, json.dumps(footer)]))

    def test_launcher_and_bep_must_both_succeed(self):
        label = "//pkg:demo"
        checksum = "1" * 64
        target = {"label": label, "configuration": {"id": checksum}}
        complete = {"id": {"targetCompleted": target}, "completed": {"success": True}}
        fail = {
            "id": {"actionCompleted": {"label": label}},
            "action": {"type": "RattleVerdict", "exitCode": 1},
        }
        finish = {
            "id": {"buildFinished": {}},
            "finished": {"overallSuccess": True, "exitCode": {"name": "SUCCESS", "code": 0}},
            "lastMessage": True,
        }
        failed = finish | {"finished": {"exitCode": {"name": "BUILD_FAILURE", "code": 1}}}

        def run(events, code):
            def launch(a, interrupt, verb, *words):
                path = next(w.split("=", 1)[1] for w in words if w.startswith("--build_event_json_file="))
                if events is not None:
                    Path(path).write_text("\n".join(map(json.dumps, events)))
                return code, "", "build output"

            build = {"configuration_ids": {label: checksum}}
            with patch.object(builds, "_run", launch):
                builds._build(args("verify", label), None, [label], build)
            return build["status"]

        self.assertEqual(run([complete, finish], 0), "built")
        for events in (
            None,
            [],
            [complete],
            [complete, failed],
            [complete, fail, finish],
            [complete, fail, failed],
        ):
            with self.subTest(events=events), self.assertRaises(common.Problem) as error:
                run(events, 0)
            self.assertEqual(error.exception.code, 3)
            self.assertEqual(error.exception.log, "build output")
        with self.assertRaises(common.Problem) as error:
            run([complete, finish], 1)
        self.assertEqual(error.exception.code, 3)
        # A real failed process still gets its proof diagnostic, even if
        # the last event never made it to disk.
        with self.assertRaises(common.Problem) as error:
            run([complete, fail], 1)
        self.assertEqual(error.exception.code, 6)
        self.assertEqual(error.exception.target, label)

    def test_infra_precedence_and_front_end_errors_in_proof_inputs(self):
        for action, log, code in (
            ("RattleInterface", "unknown type", 4),
            ("RattleVerdict", "proof obligation failed", 6),
            ("RattleVerdict", "out of memory", 3),
            ("RattleContracts", "syntax error", 4),
            ("RattleContracts", "failed to prove", 6),
            ("Other", "invalid BUILD", 3),
        ):
            failure = [{"type": action, "exit_code": 1}]
            self.assertEqual(builds.classify_build(failure, log)[0], code)

    def test_incomplete_proof_configuration(self):
        base = {"proved": True, "proves_on_build": True, "sliced": False, "axioms": [], "unproved": []}
        attrs = [
            {"name": key, "type": "BOOLEAN", "booleanValue": value}
            if isinstance(value, bool)
            else {"name": key, "type": "STRING_LIST", "stringListValue": value}
            for key, value in base.items()
        ]
        attrs.extend({"name": name, "type": "LABEL"} for name in ("with_tests", "shims"))
        attrs.append({"name": "processor", "type": "STRING", "stringValue": ""})
        rule = {"ruleClass": "_library", "name": "//:x", "attribute": attrs}
        builds._check_proved(rule)
        for missing in attrs:
            with self.assertRaisesRegex(common.Problem, "missing the configured proof option"):
                builds._check_proved(rule | {"attribute": [a for a in attrs if a is not missing]})
        for override in (
            {"proved": False},
            {"proves_on_build": False},
            {"sliced": True},
            {"axioms": ["extra"]},
            {"unproved": ["m"]},
        ):
            changed = [a.copy() for a in attrs]
            for item in changed:
                key = item["name"]
                if key in override:
                    item["booleanValue" if item["type"] == "BOOLEAN" else "stringListValue"] = override[key]
            with self.assertRaises(common.Problem) as error:
                builds._check_proved(rule | {"attribute": changed})
            self.assertEqual(error.exception.code, 6)


if __name__ == "__main__":
    unittest.main()
