"""The shell test, provider, runfiles tree and bytes must describe one theorem."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import builds  # noqa: E402
import common  # noqa: E402


class TheoremEvidence(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.script = self.root / "test.sh"
        self.short = "lib/widget.typing"
        self.artifact = self.root / "bin/widget.typing"
        self.artifact.parent.mkdir()
        self.artifact.write_bytes(b"proof bytes")
        self.link = self.root / "test.sh.runfiles/_main" / self.short
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.artifact)
        self.script.write_text(f"#!/bin/sh\ntest -s {self.short}\n")
        self.proof = ["bin/widget.typing", self.short, False]
        self.crate = ["@@//lib:widget", [self.proof], [], []]
        self.target = ["@@//:check", [], ["test.sh"], ["test.sh", self.proof[0]]]
        self.rule = {
            "ruleClass": "_theorem_test",
            "attribute": [{"name": "crate", "type": "LABEL", "stringValue": self.crate[0]}],
            "_deferred": True,
        }

    def check(self, *rows):
        response = "\n".join(json.dumps(row) for row in rows)
        with (
            patch.object(builds, "_run", return_value=(0, response, "")),
            patch.object(builds, "_execution_root", return_value=self.root),
            common.Interrupt() as interrupt,
        ):
            return builds._theorem_checks(
                None, interrupt, {"//:check": "//lib:widget"}, {"//:check": self.rule}
            )

    def reject(self, *rows):
        with self.assertRaisesRegex(common.Problem, "invalid theorem evidence") as error:
            self.check(*rows)
        self.assertEqual(error.exception.kind, "infrastructure")

    def test_runfile_bound_to_actual_bytes(self):
        (check,) = self.check(self.target, self.crate)
        self.assertEqual(check["sha256"], hashlib.sha256(self.artifact.read_bytes()).hexdigest())
        self.assertEqual(check["bytes"], self.artifact.stat().st_size)
        self.assertEqual(check["artifact"], self.short)
        self.assertEqual(check["crate"], "//lib:widget")
        self.assertTrue(check["deferred"])

    def test_missing_duplicate_wrong_or_sliced_provider(self):
        self.reject(self.target)
        self.reject(self.target, self.crate, self.crate)
        self.reject(self.target, ["@@//lib:other", [self.proof], [], []])
        self.reject(self.target, [self.crate[0], [], [], []])
        self.reject(self.target, [self.crate[0], [self.proof, self.proof], [], []])
        self.reject(self.target[:-1] + [["test.sh", "bin/other.typing"]], self.crate)
        self.proof[2] = True
        self.reject(self.target, self.crate)

    def test_script_cannot_be_a_noop(self):
        self.script.write_text("#!/bin/sh\nexit 0\n")
        self.reject(self.target, self.crate)

    def test_wrong_or_missing_runfile_even_with_the_same_content(self):
        self.link.unlink()
        self.reject(self.target, self.crate)
        self.link.write_bytes(self.artifact.read_bytes())
        self.reject(self.target, self.crate)

    def test_empty_missing_and_nonregular_inputs(self):
        self.artifact.write_bytes(b"")
        self.reject(self.target, self.crate)
        self.artifact.unlink()
        self.reject(self.target, self.crate)
        os.mkfifo(self.artifact)
        self.reject(self.target, self.crate)

    def test_disallow_escape_from_the_runfiles_root(self):
        for value in (
            "../../widget.typing",
            "../repo//widget.typing",
            "../repo/../widget.typing",
            "/abs/widget.typing",
            "./widget.typing",
            "",
        ):
            self.proof[1] = value
            with self.subTest(value=value):
                self.reject(self.target, self.crate)


if __name__ == "__main__":
    unittest.main()
