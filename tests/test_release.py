"""Check release staging with isolated Bazel events and product files."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

import check_verdicts as cv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import materialize  # noqa: E402


class Staging(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.target = self.root / "release"
        self.target.mkdir()
        self.tool = self.target / "tool"
        self.tool.write_bytes(b"known good")
        self.file = self.root / "a build #1"
        self.file.write_bytes(b"new build")
        self.record = {
            "name": "engine/tool",
            "uri": self.file.as_uri(),
            "digest": hashlib.sha256(self.file.read_bytes()).hexdigest(),
        }
        self.requested = {("//engine:tool", "default", "engine/tool"): ("tool", 0o755)}
        self.events = [
            {
                "id": {"targetCompleted": {"label": "//engine:tool"}},
                "completed": {
                    "success": True,
                    "outputGroup": [{"name": "default", "fileSets": [{"id": "1"}]}],
                },
            },
            {"id": {"namedSet": {"id": "0"}}, "namedSetOfFiles": {"files": [self.record]}},
            {"id": {"namedSet": {"id": "1"}}, "namedSetOfFiles": {"fileSets": [{"id": "0"}]}},
            {
                "id": {"buildFinished": {}},
                "finished": {"overallSuccess": True, "exitCode": {"name": "SUCCESS"}},
            },
            {"id": {"buildMetrics": {}}, "buildMetrics": {}, "lastMessage": True},
        ]

    def stage(self):
        materialize.materialize(map(json.dumps, self.events), self.requested, self.target)

    def test_concrete_outputs_resolve_spaces_and_nested_references(self):
        self.stage()
        self.assertEqual(self.tool.read_bytes(), b"new build")
        self.assertEqual(self.tool.stat().st_mode & 0o777, 0o755)
        self.assertEqual(list(self.target.iterdir()), [self.tool])

    def test_rebuilt_in_place_product_does_not_replace_installed_program(self):
        self.file.write_bytes(b"unrelated")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.stage()
        self.assertEqual(self.tool.read_bytes(), b"known good")
        self.assertEqual(list(self.target.iterdir()), [self.tool])

    def test_inline_only_or_both_output_groups(self):
        group = self.events[0]["completed"]["outputGroup"][0]
        group["inlineFiles"] = [self.record]
        self.stage()
        self.assertEqual(self.tool.read_bytes(), b"new build")
        del group["fileSets"]
        self.stage()
        self.assertEqual(self.tool.read_bytes(), b"new build")

    def test_inconsistent_or_incomplete_group_is_not_a_release(self):
        group = self.events[0]["completed"]["outputGroup"][0]
        group["inlineFiles"] = [self.record | {"digest": "0" * 64}]
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.stage()
        group["incomplete"] = True
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.stage()
        self.assertEqual(self.tool.read_bytes(), b"known good")
        self.assertEqual(list(self.target.iterdir()), [self.tool])

    def test_missing_second_program_keeps_the_first(self):
        self.requested[("//engine:tool", "default", "other")] = ("second", 0o755)
        with self.assertRaisesRegex(ValueError, "expected one"):
            self.stage()
        self.assertEqual(self.tool.read_bytes(), b"known good")

    def test_invalid_invocation_never_replaces_a_good_program(self):
        *ready, finish, footer = self.events
        failed = finish | {"finished": {"exitCode": {"name": "BUILD_FAILURE", "code": 1}}}
        aspect = {
            "id": {"targetCompleted": {"label": "//engine:tool", "aspect": "ValidateTarget"}},
            "completed": {},
        }
        for suffix in (
            [],
            [finish],
            [finish, finish, footer],
            [failed, footer],
            [{"id": aspect["id"], "aborted": {"reason": "INCOMPLETE"}}, finish, footer],
            [aspect, finish, footer],
            [aspect, failed, footer],
            [self.events[1], finish, footer],
        ):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                materialize.materialize(map(json.dumps, ready + suffix), self.requested, self.target)
            self.assertEqual(self.tool.read_bytes(), b"known good")
            self.assertEqual(list(self.target.iterdir()), [self.tool])
        with self.assertRaisesRegex(ValueError, "invalid Bazel event JSON"):
            materialize.materialize([*map(json.dumps, ready), "{"], self.requested, self.target)
        self.assertEqual(self.tool.read_bytes(), b"known good")

    def test_failed_or_ambiguous_target_does_not_supply_files(self):
        self.events.insert(1, self.events[0])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.stage()
        self.events[0]["completed"]["success"] = False
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(self.tool.read_bytes(), b"known good")

    def test_remote_only_result_cannot_be_distributed(self):
        self.record["uri"] = "bytestream://cache/blobs/123"
        with self.assertRaisesRegex(ValueError, "downloaded"):
            self.stage()
        self.assertEqual(self.tool.read_bytes(), b"known good")


class ExecutionLog(unittest.TestCase):
    """Inject faults in synthetic event streams. The real run uses a clean Bazel output base."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.events = []
        for label in sorted(cv.REQUIRED):
            data = label.encode()
            filename = "bin/" + label.split(":")[1]
            digest = {
                "hash": hashlib.sha256(data).hexdigest(),
                "hashFunctionName": "SHA-256",
                "sizeBytes": str(len(data)),
            }
            for step in ("RattleVerdict", "RattlePublish"):
                source = filename + (".theorem" if step == "RattleVerdict" else ".verdict")
                product = filename + (".verdict" if step == "RattleVerdict" else "")
                self.events.append(
                    {
                        "mnemonic": step,
                        "targetLabel": label,
                        "exitCode": 0,
                        "status": "",
                        "cacheHit": False,
                        "inputs": [{"path": source, "digest": digest}],
                        "actualOutputs": [{"path": product, "digest": digest}],
                    }
                )
            if label in cv.PACKAGED:
                target = self.root / cv.PACKAGED[label]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

    def test_adjacent_records_and_truncation(self):
        import io

        for sep in ("", "\n"):
            stream = sep.join(json.dumps(e, indent=2) for e in self.events)
            report = cv.audit(cv.records(io.StringIO(stream)), self.root)
            self.assertEqual(len(report["verdicts"]), 9)
            with self.assertRaises(ValueError):
                cv.audit(cv.records(io.StringIO(stream[:-3])), self.root)

    def test_missing_or_unexecuted_actions(self):
        for events in (self.events[1:], self.events[:-1], self.events * 2):
            with self.assertRaises(ValueError):
                cv.audit(events, self.root)
        for patch in ({"exitCode": 1}, {"cacheHit": True}, {"inputs": []}):
            with self.assertRaises(ValueError):
                cv.audit([self.events[0] | patch, *self.events[1:]], self.root)

    def test_changed_release_or_publication(self):
        (self.root / cv.PACKAGED[cv.ENGINE]).write_bytes(b"different binary")
        with self.assertRaisesRegex(ValueError, "release file"):
            cv.audit(self.events, self.root)
        self.events[1]["actualOutputs"][0]["digest"] = self.events[3]["actualOutputs"][0]["digest"]
        with self.assertRaisesRegex(ValueError, "changed during publication"):
            cv.audit(self.events, self.root)


if __name__ == "__main__":
    unittest.main()
