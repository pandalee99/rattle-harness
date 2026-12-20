"""Replay upstream check.sh fixtures through *proved* test targets.

Upstream's check.sh builds the sources outside its regular rattle_test rules.
These temporary packages use the original inputs and checked-in expected
reports, preserving the Rattle or Rust dialect and the full verdict path.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get("RATTLE_SOURCE", ROOT.parent / "rattle")).resolve()
ORIGINAL = SOURCE / "rattle/tests/runner"
sys.path.insert(0, str(ROOT / "host"))
import builds  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402


class UpstreamRunner(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=ROOT, prefix="upstream_probe_")
        self.addCleanup(scratch.cleanup)
        self.temp = Path(scratch.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(ROOT)
        self.files = Path(os.environ.get("RATTLE_EVIDENCE", self.temp)).resolve()
        self.files.mkdir(exist_ok=True, parents=True)
        self.program = os.environ.get("RATTLE_TEST", str(ROOT / "build/rattle-test"))

    def package(self, name, *, copy_crate=False):
        if copy_crate:
            shutil.copytree(ORIGINAL / name / "src", self.temp / "src")
        else:
            (self.temp / "src").mkdir()
            shutil.copyfile(ORIGINAL / "captures.rt", self.temp / "src/lib.rt")
        rule = "rattle_binary" if name == "endings" else "rattle_library"
        (self.temp / "BUILD.bazel").write_text(
            f'load("@rattle//bazel:rules.bzl", "{rule}", "rattle_test")\n'
            f'{rule}(name = "{name}", deps = ["@rattle//library/std"])\n'
            f'rattle_test(name = "{name}_test", crate = ":{name}", size = "small")\n'
        )
        return f"//{self.temp.name}:{name}_test"

    def run_cli(self, name, label, code):
        prefix = self.files / ("upstream-" + name)
        run = subprocess.run(
            [
                self.program,
                "run",
                label,
                "-j",
                "4",
                "--timeout",
                "2",
                "--no-state",
                "--json",
                prefix.with_suffix(".json"),
                "--junit",
                prefix.with_suffix(".xml"),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=3600,
        )
        prefix.with_suffix(".log").write_bytes(run.stdout)
        self.assertEqual(run.returncode, code, run.stdout[-5000:])
        report = json.loads(prefix.with_suffix(".json").read_bytes())
        self.assertEqual(report["exit_code"], code)
        self.assertEqual(report["build"]["targets"], [label])
        return report, ET.parse(prefix.with_suffix(".xml")).getroot()

    def replay(self, name):
        label = self.package(name, copy_crate=True)
        report, xml = self.run_cli(name, label, 1)
        self.assertEqual(report["build"]["status"], "built")
        self.assertIsNone(report["problem"])
        self.assertEqual(xml.get("failures"), "4")
        self.assertEqual(xml.get("errors"), "0")
        a = cli.parse(["run", label])
        cli.configure(a)
        with common.Interrupt() as interrupt:
            rules = builds.discover(a, interrupt)
            self.assertEqual(rules[label]["_configuration"], report["build"]["configuration_ids"][label])
            (suite,) = builds._artifacts(a, interrupt, rules)
        old = subprocess.run(
            ["bash", SOURCE / "rattle/bazel/run_tests.sh", suite.plain, suite.io, suite.manifest, "2"],
            capture_output=True,
            timeout=60,
        )
        evidence = self.files / "upstream-protocol" / name
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "stdout.txt").write_bytes(old.stdout)
        (evidence / "stderr.txt").write_bytes(old.stderr)
        (evidence / "manifest.txt").write_bytes(suite.manifest.read_bytes())
        (evidence / "sha256.txt").write_text(
            "".join(
                f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                for p in [suite.manifest, suite.plain, suite.io]
            )
        )
        self.assertEqual(old.returncode, 1, old.stderr[-1500:])
        self.assertEqual(old.stdout, (ORIGINAL / name / "report.txt").read_bytes())
        statuses = {"ok": "passed", "ignored": "ignored", "FAILED": "failed"}
        expected = {}
        for line in old.stdout.decode().splitlines()[:-1]:
            state, full = line.split(maxsplit=1)
            expected[full.split(": ", 1)[0]] = statuses[state]
        self.assertEqual({t["name"]: t["status"] for t in report["tests"]}, expected)
        return {t["name"].split("::")[-1]: t for t in report["tests"]}

    def test_macro_generated_tests_and_panic_markers(self):
        cases = self.replay("expectations")
        self.assertEqual(cases["fails"]["outcome"], "return_error")
        self.assertEqual(cases["returns"]["outcome"], "missing_panic")
        self.assertEqual(cases["lacks_message"]["outcome"], "wrong_message")
        self.assertEqual(cases["location_is_no_message"]["outcome"], "wrong_message")
        self.assertEqual(cases["has_message"]["expected_hex"], b"is\n*".hex())
        self.assertEqual(cases["five"]["status"], "passed")
        self.assertNotIn("seven", cases)
        locations = []
        for test in cases.values():
            for attempt in test["attempts"]:
                for process in attempt["processes"]:
                    if loc := process.get("location"):
                        locations.append(f"{Path(loc['file']).name}:{loc['line']}:{loc['column']}:")
        self.assertEqual(locations, (ORIGINAL / "expectations/locations.txt").read_text().splitlines())

    def test_thread_abort_stack_exhaustion_timeout_and_stdin(self):
        cases = self.replay("endings")
        self.assertEqual(cases["aborts"]["outcome"], "panic")
        self.assertEqual(cases["aborts_on_another_thread"]["outcome"], "panic")
        self.assertEqual(cases["overflows_the_stack"]["outcome"], "trap")
        self.assertEqual(cases["never_ends"]["outcome"], "timeout")
        self.assertEqual(cases["has_no_input"]["status"], "passed")

    def test_test_only_code_cannot_change_shipped_mir(self):
        report, xml = self.run_cli("captures", self.package("captures"), 4)
        self.assertEqual(report["problem"]["kind"], "compile")
        self.assertEqual(report["tests"], [])
        self.assertEqual(xml.get("errors"), "1")
        for name in ("by_method", "by_glob", "ByLayout", "by_prelude"):
            self.assertIn("captures::" + name, report["problem"]["log"])


if __name__ == "__main__":
    unittest.main()
