"""The report reader runs on a fresh checkout, without any native programs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import cli  # noqa: E402
import common  # noqa: E402

CLI = ROOT / "host/rattle-test"
LEDGER = ROOT / "examples/reports/ledger.json"
FAILURES = ROOT / "examples/reports/failures.json"


class Show(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def launch(self, *args, expected=0, data=None):
        proc = subprocess.run(
            [sys.executable, "-IB", CLI, "show", *args],
            cwd=self.work,
            env=dict(os.environ, RT_ENGINE="missing", XML_OUTPUT_FILE=str(self.work / "ci.xml")),
            input=data,
            capture_output=True,
            timeout=15,
        )
        self.assertNotIn(b"Traceback", proc.stderr)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertFalse((self.work / "ci.xml").exists())
        self.assertFalse((self.work / ".rattle-test").exists())
        return proc.stdout.decode("utf-8")

    def display(self, data, *options, code=3):
        path = self.work / "report.json"
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            actual = cli.main(["show", str(path), *options])
        self.assertEqual(actual, code, errors.getvalue())
        if code == 3:
            self.assertEqual(output.getvalue(), "")
            self.assertIn("cannot read report", errors.getvalue())
        else:
            self.assertEqual(errors.getvalue(), "")
        return output.getvalue()

    def test_no_workspace_or_compiler_required(self):
        file = self.work / "收据 #1's copy.json"
        file.write_bytes(LEDGER.read_bytes())
        summary = self.launch(file)
        self.assertIn("Recorded run  rattle-test 0.1.0  exit 0", summary)
        self.assertIn("6 passed, 1 ignored", summary)
        self.assertNotIn("ledger::tests::", summary)
        names = self.launch(file, "--all")
        self.assertIn("ledger::tests::pays_in_full", names)
        self.assertIn("expected panic", names)
        self.assertEqual([file], list(self.work.iterdir()))

    def test_stdin_and_filtered_output_preserve_status(self):
        text = self.launch("-", "-k", "balance", "--show-output", data=FAILURES.read_bytes(), expected=1)
        self.assertIn("examples/failures/src/lib.rt:7:5", text)
        self.assertIn("Some(9)", text)
        self.assertIn("Some(8)", text)
        self.assertNotIn("failures::wrong_message", text)
        self.assertIn("2 passed, 6 failed, 1 ignored", text)
        text = self.launch(FAILURES, "-k", "nothing matched", expected=1)
        self.assertIn("0 matching rows", text)
        self.assertIn("exit 1", text)

    def test_io_and_standard_output(self):
        text = self.launch(LEDGER, "-k", "receipts", "--show-output")
        self.assertIn("[attempt 1, io, stdout]", text)
        self.assertIn("paid 9", text)
        self.assertNotIn("pays_in_full", text)

    def test_does_not_follow_report_paths_or_commands(self):
        doc = json.loads(FAILURES.read_bytes())
        test = doc["tests"][0]
        test["reproduce"] = "DO_NOT_RUN"
        test["suite"] = "\x1b[1mred\nsecond line"
        test["attempts"][0]["processes"][0]["stderr"] = "begin\u202eend\x1b[0m"
        text = self.display(doc, "--show-output", code=1)
        self.assertNotIn("DO_NOT_RUN", text)
        self.assertNotIn("\x1b", text)
        self.assertIn(r"red\nsecond line", text)
        self.assertIn(r"begin\u202eend", text)

    def test_invalid_records_never_print_a_success_summary(self):
        for data in (b"not json", b'{"a":1,"a":2}', b'{"v":NaN}', b"null", b"[]", b"\xff"):
            with self.subTest(data=data):
                self.display(data)
        for key, value in (
            ("schema_version", 3),
            ("schema_version", True),
            ("exit_code", False),
            ("exit_code", 42),
            ("command", "unknown"),
            ("summary", []),
            ("tests", {}),
            ("tests", []),
            ("problem", {"kind": "proof"}),
        ):
            with self.subTest(key=key):
                self.display({**json.loads(LEDGER.read_bytes()), key: value})
        doc = json.loads(LEDGER.read_bytes())
        doc["tests"][0]["id"] = doc["tests"][1]["id"]
        self.display(doc)
        doc = json.loads(FAILURES.read_bytes())
        doc["exit_code"] = 0
        self.display(doc)

    def test_cancelled_and_lifecycle_reports(self):
        for code, kind in ((4, "compile"), (6, "proof"), (130, "cancelled")):
            doc = json.loads(LEDGER.read_bytes())
            doc.update(
                exit_code=code,
                problem={"kind": kind, "target": "//demo:lib", "message": "stopped", "log": "detail"},
                tests=[],
                summary=dict.fromkeys(doc["summary"], 0),
                build=None,
            )
            text = self.display(doc, code=code)
            self.assertIn(f"{kind}: stopped", text)
            self.assertIn("detail", text)
            self.assertNotIn("passed", text)

    def test_incomplete_success_records_are_rejected_even_when_hidden(self):
        for change in ("build", "attempts", "outcome", "processes"):
            with self.subTest(change=change):
                report = json.loads(LEDGER.read_bytes())
                test = report["tests"][0]
                if change == "build":
                    report["build"]["status"] = "failed"
                elif change == "attempts":
                    test["attempts"] = []
                    report["summary"]["attempts"] -= 1
                elif change == "outcome":
                    test["outcome"] = "timeout"
                else:
                    test["attempts"][0]["processes"].clear()
                self.display(report, "-k", "absent")

    def test_inventory_cannot_hide_a_missing_target(self):
        doc = json.loads(LEDGER.read_bytes())
        doc.update(command="targets", tests=[], summary=dict.fromkeys(doc["summary"], 0))
        label = doc["build"]["targets"][0]
        doc["build"].update(status="inspected", inspections=[{"label": label, "status": "eligible"}])
        self.assertIn(label, self.display(doc, "--all", code=0))
        doc["build"]["targets"].append("//:unreported")
        self.display(doc)

    def test_filtered_pass_still_requires_the_recorded_process_status(self):
        for index, stage, key, value in (
            (0, 0, "code", 51),
            (0, 0, "kind", "timeout"),
            (2, 0, "code", 50),
            (2, 1, "route", "plain"),
            (4, 0, "code", 9),
        ):
            with self.subTest(index=index, stage=stage, key=key):
                doc = json.loads(LEDGER.read_bytes())
                doc["tests"][index]["attempts"][0]["processes"][stage][key] = value
                self.display(doc, "-k", "absent")

    def test_merge_view_checks_and_displays_shard_counts(self):
        doc = json.loads(LEDGER.read_bytes())
        doc.update(command="merge", build=None)
        self.display(doc)
        shards = [{"index": i, "selected": n, "exit_code": 0} for i, n in enumerate((2, 5))]
        doc["merge"] = {"shards": shards}
        text = self.display(doc, "--all", code=0)
        self.assertIn("Merged  2 shards", text)
        self.assertIn("shard 1  5 selected  exit 0", text)
        shards[0]["exit_code"] = 1
        self.display(doc)
        shards[0]["exit_code"] = 0
        shards[0]["selected"], shards[1]["selected"] = 5, 2
        self.display(doc)
        doc = json.loads(LEDGER.read_bytes())
        doc["settings"]["shard_count"] = 2
        self.display(doc)

    def test_verification_view_requires_both_kernels_for_a_checked_audit(self):
        doc = json.loads(LEDGER.read_bytes())
        doc.update(command="verify", tests=[], summary=dict.fromkeys(doc["summary"], 0))
        self.assertIn(doc["build"]["targets"][0], self.display(doc, "--all", code=0))
        doc["build"]["theorem_targets"] = {doc["build"]["targets"][0]: "//:lib"}
        self.display(doc)
        doc.update(build=None)
        self.display(doc)
        doc["audit"] = {
            "status": "checked",
            "project": "missing",
            "kernels": ["new"],
            "modules": 1,
            "declarations": 1,
            "checked_items": 3,
            "statements": {},
        }
        self.display(doc)
        doc["audit"]["kernels"].append("proved")
        doc["audit"]["checked_items"] = 0
        self.display(doc)

    def test_missing_input(self):
        with redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(cli.main(["show", str(self.work / "missing.json")]), 3)
        self.assertIn("missing.json", stderr.getvalue())

    def test_portable_reader_is_reproducible_and_preserves_output_and_exit_codes(self):
        directory = self.work / "build with spaces"
        archive = directory / f"rattle-report-{common.VERSION}.pyz"
        builder = ROOT / "scripts/dist_reader.py"
        digests = []
        for _ in range(2):
            subprocess.run(
                [sys.executable, "-IB", builder, "--out", directory],
                cwd=self.work,
                check=True,
                capture_output=True,
                timeout=15,
            )
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            self.assertEqual(
                archive.with_suffix(".pyz.sha256").read_bytes(), f"{digest}  {archive.name}\n".encode()
            )
            digests.append(digest)
        self.assertEqual(*digests)
        with zipfile.ZipFile(archive) as package:
            self.assertEqual(
                set(package.namelist()), {"show.py", "common.py", "__main__.py", "LICENSE", "NOTICE"}
            )
            for name in ("LICENSE", "NOTICE"):
                self.assertEqual(package.read(name), (ROOT / name).read_bytes())
        # The one file can be moved without keeping the source tree or sidecar.
        local = archive.replace(self.work / "reader.pyz")
        for file, status in ((LEDGER, 0), (FAILURES, 1)):
            expected = self.launch(file, "--all", "--show-output", expected=status)
            proc = subprocess.run(
                [sys.executable, "-IB", local, "-", "--all", "--show-output"],
                input=file.read_bytes(),
                cwd=self.work,
                capture_output=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, status, proc.stderr)
            self.assertEqual(proc.stdout.decode("utf-8"), expected)
            self.assertEqual(proc.stderr, b"")


if __name__ == "__main__":
    unittest.main()
