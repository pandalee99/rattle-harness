"""Standalone AnTT verification against the real elaborator and both upstream kernels."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get("RATTLE_SOURCE", ROOT.parent / "rattle")).resolve()
CLI = os.environ.get("RATTLE_TEST", str(ROOT / "host/rattle-test"))


class Standalone(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.project = self.tmp / "an example"
        shutil.copytree(ROOT / "examples/gate", self.project)
        self.src = self.project / "src/Lib.antt"

    def check(self, expected, *args, env=None, evidence=None):
        directory = Path(os.environ.get("RATTLE_EVIDENCE", self.tmp)).resolve()
        directory.mkdir(exist_ok=True, parents=True)
        xml = directory / f"{evidence}.xml" if evidence else self.tmp / "junit.xml"
        run = subprocess.run(
            [CLI, "verify", "--antt", self.project, *args, "--json", "-", "--junit", xml],
            env={**os.environ, "RATTLE_SOURCE": str(SOURCE), **(env or {})},
            text=True,
            capture_output=True,
            timeout=120,
            cwd=ROOT,
        )
        if evidence:
            (directory / f"{evidence}.json").write_text(run.stdout, encoding="utf-8")
            (directory / f"{evidence}.log").write_text(run.stderr, encoding="utf-8")
        self.assertEqual(run.returncode, expected, run.stderr)
        data = json.loads(run.stdout)
        self.assertEqual(data["exit_code"], expected)
        self.assertIsNone(data["build"])
        self.assertEqual(data["tests"], [])
        self.assertEqual(ET.parse(xml).getroot().get("errors"), "1" if expected else "0")
        return data

    def test_check_has_no_extra_trust(self):
        hostile_cache = self.tmp / "ambient"
        hostile_cache.mkdir()
        sentinel = hostile_cache / "Gate.oantt"
        sentinel.write_text("Do not touch")
        report = self.check(
            0,
            "--show",
            "Gate.has-test",
            "--show",
            "Gate.has-proof",
            env={"ANTT_CACHE_DIR": str(hostile_cache)},
            evidence="audit-gate",
        )
        self.assertEqual(sentinel.read_text(), "Do not touch")
        self.assertEqual(list(hostile_cache.iterdir()), [sentinel])
        audit = report["audit"]
        self.assertEqual(audit["kernels"], ["new", "proved"])
        self.assertEqual(audit["native_extensions"], [])
        self.assertEqual(audit["native_items"], 0)
        self.assertEqual(audit["declarations"], 4)
        self.assertEqual(audit["modules"], 1)
        self.assertEqual(set(audit["statements"]), {"Gate.has-test", "Gate.has-proof"})
        for value in audit["statements"].values():
            self.assertRegex(value, "^[a-f0-9]{64}$")

    def test_baseline_is_a_regular_input_file(self):
        fifo = self.tmp / "baseline.pipe"
        os.mkfifo(fifo)
        for path in (fifo, Path("/dev/null")):
            with self.subTest(path=path):
                error = self.check(2, "--expect", path)["problem"]
                self.assertIn("regular input file", error["message"])

    def test_check_full_schedule(self):
        lib = SOURCE / "antt/lib"
        config = {
            "name": "Schedule",
            "mounts": {"std": str(lib), "native": str(lib / "native")},
            "native-extensions": ["nat"],
        }
        (self.project / "antt-project.json").write_text(json.dumps(config))
        shutil.copyfile(ROOT / "policy/specs/Schedule.antt", self.src)
        report = self.check(
            0,
            "--expect",
            ROOT / "verification/statements.json",
            evidence="audit-schedule",
        )
        audit = report["audit"]
        self.assertEqual(audit["native_extensions"], ["nat"])
        self.assertGreater(audit["native_answers"], 0)
        self.assertGreater(audit["native_items"], 0)
        self.assertLessEqual(audit["native_items"], audit["checked_items"])
        self.assertGreater(audit["modules"], 1)
        self.assertEqual(audit["declarations"], 18)
        self.assertEqual(len(audit["statements"]), 13)
        self.assertIn("Schedule.unique-shard", audit["statements"])

    def test_long_module_name_reaches_both_kernels(self):
        # Exercise both cache layouts in one project, including long/<digest>.oantt.
        name = "M" * 129
        self.src.write_text(f"pub mod {name}\n" + self.src.read_text())
        self.src.with_name(f"{name}.antt").write_text(
            "pub identity : (A : Type 0) → A → A\nidentity A x = x\n"
        )
        requested = f"Gate.{name}.identity"
        audit = self.check(0, "--show", requested)["audit"]
        self.assertEqual(audit["modules"], 2)
        self.assertEqual(audit["kernels"], ["new", "proved"])
        self.assertIn(requested, audit["statements"])

    def baseline(self):
        baseline = self.tmp / "reviewed.json"
        previous = self.check(0, "--show", "Gate.has-proof")
        baseline.write_text(json.dumps(previous))
        return previous, baseline

    def test_valid_replacement_theorem_fails_reviewed_statement(self):
        previous, baseline = self.baseline()
        self.check(0, "--expect", baseline)
        self.src.write_text(
            self.src.read_text()
            .replace("→ Accepted Proof Test → Proof", "→ Accepted Proof Test → Test")
            .replace("ok Proof (λ p t. p)", "ok Test (λ p t. t)")
        )
        report = self.check(6, "--expect", baseline, evidence="audit-drift")
        self.assertEqual(report["problem"]["kind"], "proof_change")
        self.assertIn("Gate.has-proof", report["problem"]["log"])
        self.assertNotEqual(previous["audit"]["statements"], report["audit"]["statements"])
        self.assertEqual(report["audit"]["kernels"], ["new", "proved"])
        # Even the extracted audit object contains the replacement hashes.
        for value in (report, report["audit"]):
            baseline.write_text(json.dumps(value))
            self.assertEqual(self.check(2, "--expect", baseline)["problem"]["kind"], "usage")

    def test_changed_dependency_is_visible_even_when_statement_is_identical(self):
        previous, baseline = self.baseline()
        changed = (
            self.src.read_text()
            .replace("(Proof → Test → R)", "(Test → Proof → R)")
            .replace("f p t", "f t p")
            .replace("λ p t.", "λ t p.")
        )
        self.src.write_text(changed)
        report = self.check(6, "--expect", baseline, evidence="audit-dependency")
        self.assertEqual(report["problem"]["kind"], "proof_change")
        self.assertEqual(previous["audit"]["statements"], report["audit"]["statements"])
        self.assertNotEqual(previous["audit"]["content_sha256"], report["audit"]["content_sha256"])

    def test_baseline_must_include_evidence(self):
        baseline = self.tmp / "reviewed.json"
        for value in [{}, self.check(0), {"exit_code": 6, "audit": {}}]:
            baseline.write_text(json.dumps(value))
            self.assertEqual(self.check(2, "--expect", baseline)["problem"]["kind"], "usage")

    def test_without_requested_statement(self):
        self.assertEqual(self.check(0)["audit"]["statements"], {})

    def test_ambiguous_or_partial_baseline_cannot_authorize_a_review(self):
        data, target = self.baseline()
        for patch in (
            {"command": "list"},
            {"problem": {}},
            {"audit": {**data["audit"], "requested": []}},
            {"audit": {**data["audit"], "kernels": ["new"]}},
        ):
            target.write_text(json.dumps(data | patch))
            self.assertEqual(self.check(2, "--expect", target)["problem"]["kind"], "usage")
        target.write_text('{"exit_code":6,' + json.dumps(data)[1:])
        self.assertIn("duplicate JSON", self.check(2, "--expect", target)["problem"]["message"])

    def test_ambiguous_project_settings_are_refused_before_elaboration(self):
        (self.project / "antt-project.json").write_text(
            '{"name":"Gate","axioms":["Prim.Axiom.lem"],"axioms":[]}'
        )
        report = self.check(2, env={"ANTT": "/missing/elaborator"})
        self.assertIn("duplicate JSON", report["problem"]["message"])

    def test_missing_name_is_a_failure(self):
        report = self.check(6, "--show", "Gate.typo")
        self.assertIn("Gate.typo", report["problem"]["log"])
        self.assertEqual(report["audit"]["status"], "failed")

    def test_proof_hole_is_a_failure(self):
        original = self.src.read_text()
        self.src.write_text(original.replace("ok Proof (λ p t. p)", "?"))
        report = self.check(6, evidence="audit-hole")
        self.assertEqual(report["problem"]["kind"], "proof")
        self.assertIn("has-proof", report["problem"]["log"])
        self.assertNotIn("kernels", report["audit"])

    def test_wrong_proof_identifies_its_declaration(self):
        self.src.write_text(self.src.read_text().replace("λ p t. p", "λ p t. t"))
        report = self.check(6, evidence="audit-wrong")
        self.assertIn("has-proof", report["problem"]["log"])
        self.assertIn("Lib.antt:", report["problem"]["log"])

    def test_no_additional_axioms(self):
        (self.project / "antt-project.json").write_text('{"name":"Gate","axioms":["Prim.Axiom.lem"]}')
        self.assertEqual(self.check(6)["problem"]["kind"], "proof_configuration")

    def test_reject_duplicate_native_extensions(self):
        (self.project / "antt-project.json").write_text('{"name":"Gate","native-extensions":["nat","nat"]}')
        result = self.check(6, env={"ANTT": "/missing"})
        self.assertEqual(result["problem"]["kind"], "proof_configuration")

    def test_corrupted_real_inventory_cannot_reach_a_success(self):
        # Perturb one fact after successful elaboration in the actual fresh cache.
        wrapper = self.tmp / "alter-report"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, subprocess, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(ROOT / 'host')!r})\n"
            "import audit\n"
            "os.environ['ANTT'] = os.environ['ORIGINAL_ANTT']\n"
            "r = json.loads(subprocess.check_output([audit._tool('antt'), *sys.argv[1:]]))\n"
            "p = Path(os.environ['ANTT_CACHE_DIR']) / 'Gate.oantt'\n"
            "m, = r['modules']\n"
            "lib, = r['libraries']\n"
            "fault = os.environ['CORRUPTION']\n"
            "if fault == 'relabel': p.rename(p.with_name('Other.oantt'))\n"
            "if fault == 'link': p.symlink_to(p.rename(p.with_suffix('.hidden')))\n"
            "if fault == 'source': Path(m['file']).write_bytes(b'changed')\n"
            "if fault == 'kernel': r['antt']['kernel_build'] = 'different'\n"
            "if fault == 'header': p.write_bytes(p.read_bytes().replace(b'@ module Gate', b'@ module Late'))\n"
            "if fault == 'repeat': r['modules'].append(m)\n"
            "if fault == 'missing': lib['own_modules'].clear()\n"
            "if fault == 'foreign': lib['reached_modules'].append('Other')\n"
            "if fault == 'count': m['counts']['admitted'] += 1\n"
            "if fault == 'partial': m['checked_file']['in_part'] = True\n"
            "if fault == 'stale': m['elaborated_this_run'] = 'false'\n"
            "print(json.dumps(r))\n"
        )
        wrapper.chmod(0o700)
        original = self.src.read_bytes()
        for fault in "relabel link source kernel header repeat missing foreign count partial stale".split():
            with self.subTest(fault=fault):
                self.src.write_bytes(original)
                env = {
                    "ORIGINAL_ANTT": os.environ.get("ANTT", ""),
                    "ANTT": str(wrapper),
                    "CORRUPTION": fault,
                }
                refused = fault in ("partial", "stale")
                result = self.check(6 if refused else 3, env=env)
                self.assertEqual(result["audit"]["status"], "failed")
                self.assertNotIn("kernels", result["audit"])
                self.assertIn("complete, fresh" if refused else "invalid antt", result["problem"]["message"])

    def test_missing_or_silent_tool_is_infrastructure(self):
        for tool in ("ANTT", "ANTT_CORE"):
            for path in ("/bin/true", "/bin/false", str(self.tmp / "missing")):
                with self.subTest(tool=tool, path=path):
                    report = self.check(3, env={tool: path})
                    self.assertEqual(report["problem"]["kind"], "infrastructure")
                    self.assertEqual(report["audit"]["status"], "failed")

    def test_invalid_refusal_is_infrastructure(self):
        bad = self.tmp / "broken elaborator"
        bad.write_text('#!/bin/sh\nprintf "%s\\n" "$BAD_REPORT"\nexit 1\n')
        bad.chmod(0o700)
        library = {"name": "Gate", "src": str(self.src.parent), "files_that_are_no_modules": []}
        empty = {
            "exit_status": 1,
            "verdict": "rejected:user",
            "libraries": [library],
            "modules": [],
            "only": "Gate",
        }
        for payload in ("{", json.dumps(empty), json.dumps(dict(empty, exit_status=0))):
            with self.subTest(payload=payload):
                report = self.check(3, env={"ANTT": str(bad), "BAD_REPORT": payload})
                self.assertEqual(report["problem"]["kind"], "infrastructure")
                self.assertIn("invalid antt report", report["problem"]["message"])
                self.assertEqual(report["audit"]["status"], "failed")

    def test_preserve_sources_and_require_project_scope(self):
        original = self.src.read_bytes()
        for flags in [
            ["--antt", self.src],
            ["--show", "Gate.has-test"],
            ["--antt", self.project, "//..."],
            ["--antt", self.project, "--json", self.src],
        ]:
            run = subprocess.run([CLI, "verify", *flags], capture_output=True, timeout=30, cwd=ROOT)
            self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(self.src.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
