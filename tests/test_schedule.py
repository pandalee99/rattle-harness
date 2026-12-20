"""Negative AnTT checks use copies. No mutation ever touches the working source."""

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


class ScheduleTools(unittest.TestCase):
    """Check the shell script's tool selection without building or running either kernel."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="schedule tools ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.check = self.root / "scripts/check-schedule"
        for path in ["scripts/check-schedule", "policy/specs/Schedule.antt", "verification/statements.json"]:
            (self.root / path).parent.mkdir(parents=True)
            shutil.copy2(ROOT / path, self.root / path)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("bash", "cp", "dirname", "mkdir", "mktemp", "rm"):
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "python3").symlink_to(sys.executable)
        upstream = self.root / "shared checkout"
        self.antt = upstream / "antt"
        (self.antt / "lib/native").mkdir(parents=True)
        self.local = self.antt / "target/release"
        self.compiler = upstream / "rattle/build/cargo/release"
        self.env = {"PATH": str(self.bin), "RATTLE_SOURCE": str(upstream), "TMPDIR": str(self.root)}
        # Record the actual pair passed to the second check. The integration
        # tests below exercise the real reviewed statements and both kernels.
        host = self.root / "host"
        host.mkdir()
        (host / "rattle-test").write_text("""import os, sys
from pathlib import Path
assert sys.argv[1:3] == ["verify", "--antt"]
assert sys.argv[4:] == ["--expect", str(Path(__file__).parents[1] / "verification/statements.json")]
assert (Path(sys.argv[3]) / "src/Lib.antt").is_file()
print(os.environ["ANTT"])
print(os.environ["ANTT_CORE"])
sys.exit(int(os.getenv("VERIFY_EXIT", 0)))
""")

    def tool(self, folder, name, body=None):
        folder.mkdir(exist_ok=True, parents=True)
        path = folder / name
        if body is None:
            body = 'test "$1 $2 $3 $4" = "check --no-cache -j 4"\ntest -f "$5/Lib.antt"\necho "$0"'
        path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        path.chmod(0o755)
        return path

    def invoke(self, *args, code=0):
        result = subprocess.run(
            [self.check, *args], cwd=self.root, env=self.env, text=True, capture_output=True, timeout=10
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return [Path(path).resolve() for path in result.stdout.splitlines()]

    def test_each_tool_uses_override_then_path_then_both_checkout_locations(self):
        checker = self.tool(self.local, "antt")
        core = self.tool(self.local, "antt-core")
        self.assertEqual(self.invoke("--both"), [checker, checker, core])
        checker = self.tool(self.compiler, "antt")
        self.assertEqual(self.invoke("--both"), [checker, checker, core])
        core = self.tool(self.compiler, "antt-core")
        self.assertEqual(self.invoke("--both"), [checker, checker, core])
        checker = self.tool(self.bin, "antt")
        core = self.tool(self.bin, "antt-core")
        self.assertEqual(self.invoke("--both"), [checker, checker, core])
        checker, core = self.local / "antt", self.compiler / "antt-core"
        self.env.update(ANTT=str(checker), ANTT_CORE=str(core))
        self.env["VERIFY_EXIT"] = "6"
        self.assertEqual(self.invoke("--both", code=6), [checker, checker, core])

    def test_explicit_directory_and_non_executable_candidates(self):
        checker = self.tool(self.local, "antt")
        self.tool(self.compiler, "antt").chmod(0o644)
        self.tool(self.bin, "antt").chmod(0o644)
        self.env.update(RATTLE_SOURCE=str(self.root / "elsewhere"), CDPATH=str(self.root))
        self.assertEqual(self.invoke(self.antt.relative_to(self.root)), [checker])
        self.env["ANTT"] = str(self.tool(self.root, "override", "exit 37"))
        self.assertEqual(self.invoke(self.antt, code=37), [])

    def test_failed_cargo_build_cannot_run_an_old_tool(self):
        self.tool(self.bin, "probe")
        self.tool(
            self.bin,
            "cargo",
            """test "$1 $2 $3 $4 $5 $6" = "build --locked --release --target-dir target --package"
mkdir -p target/release
cp "$PATH/probe" "target/release/$7"
echo "building $7"
exit "$CARGO_EXIT"
""",
        )
        self.env["CARGO_EXIT"] = "42"
        self.assertEqual(self.invoke("--both", code=42), [])
        checker = self.tool(self.bin, "antt")
        self.assertEqual(self.invoke("--both", code=42), [checker])
        core = self.local / "antt-core"
        core.unlink()
        self.env["CARGO_EXIT"] = "0"
        self.assertEqual(self.invoke("--both"), [checker, checker, core])


class RejectedLaws(unittest.TestCase):
    def verify(self, label, name, expected, *extra):
        cli = os.environ.get("RATTLE_TEST", str(ROOT / "host/rattle-test"))
        with tempfile.TemporaryDirectory() as tmp:
            files = Path(os.environ.get("RATTLE_EVIDENCE", tmp)).resolve()
            files.mkdir(exist_ok=True, parents=True)
            xml = files / f"{name}.xml"
            result = subprocess.run(
                [cli, "verify", label, *extra, "--json", "-", "--junit", xml],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=3600,
            )
            (files / f"{name}.json").write_text(result.stdout, encoding="utf-8")
            (files / f"{name}.log").write_text(result.stderr, encoding="utf-8")
            self.assertEqual(result.returncode, expected, result.stderr[-3000:])
            report = json.loads(result.stdout)
            self.assertEqual(report["exit_code"], expected)
            self.assertEqual(report["tests"], [])
            self.assertEqual(ET.parse(xml).getroot().get("errors"), "1" if expected else "0")
            return report

    def test_verified_antt_library_is_discoverable(self):
        report = self.verify("//verification/...", "schedule-library", 0)
        self.assertEqual(report["build"]["antt_libraries"], ["//verification:schedule"])
        self.assertRegex(report["build"]["configuration_ids"]["//verification:schedule"], "^[a-f0-9]{64}$")

    def test_build_must_use_the_inspected_configuration(self):
        # Exercise real cquery JSON and real BEP completions. The differing
        # option mimics a cquery-only .bazelrc entry and changes the checksum.
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "bazel"
            wrapper.write_text(
                '#!/bin/sh\nif [ "$1" = cquery ]; then\n'
                '  set -- "$@" --define=queried_only=1\nfi\nexec "${BAZEL:-bazel}" "$@"\n'
            )
            wrapper.chmod(0o755)
            label = "//verification:schedule"
            report = self.verify(label, "schedule-drift", 6, "--bazel", wrapper)
            self.assertEqual(report["problem"]["kind"], "proof_configuration")
            self.assertEqual(report["problem"]["target"], label)
            self.assertIn("different or missing configuration", report["problem"]["message"])

    def test_upstream_test_timeout_inherited_only_by_cquery(self):
        # Rattle's own .bazelrc sets these four timeouts on test. cquery
        # inherits them even though only the external runner starts tests.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            rc = path / "bazel.rc"
            rc.write_text(
                "test --test_timeout=600,1800,10800,10800\n"
                "build --nobuild_runfile_links --nobuild_runfile_manifests --enable_runfiles=no\n"
                "query --noproto:default_values --proto:output_rule_attrs=library,tags,srcs\n"
                "cquery --proto:output_rule_attrs=proved,proves_on_build,with_tests\n"
                "query --output=label_kind --line_terminator_null\n"
                "cquery --line_terminator_null\n"
            )
            wrapper = path / "bazel"
            wrapper.write_text('#!/bin/sh\nexec "${BAZEL:-bazel}" --bazelrc="$0.rc" "$@"\n')
            wrapper.chmod(0o755)
            target = "//examples/ledger:ledger_test"
            report = self.verify(target, "upstream-timeouts", 0, "//verification/...", "--bazel", wrapper)
            self.assertIn(target, report["build"]["configuration_ids"])
            self.assertEqual(report["build"]["antt_libraries"], ["//verification:schedule"])
            report = self.verify(
                "@rattle//tests/programs/assuming/numbers:numbers", "restricted-query", 6, "--bazel", wrapper
            )
            self.assertIn("foreign code", report["problem"]["message"])
            self.assertIn("assumed contracts", report["problem"]["message"])

    def test_bazel_proof_failure_is_not_a_runtime_failure(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="reject_schedule_") as tmp:
            folder = Path(tmp)
            shutil.copytree(ROOT / "verification", folder, dirs_exist_ok=True)
            src = folder / "src/Lib.antt"
            self.assertFalse(src.is_symlink())
            src.write_text(src.read_text().replace("ltb 0 count && eqb (id % count) index", "ltb 0 count"))
            label = f"//{folder.name}:schedule"
            report = self.verify(label, "schedule-rejected", 6)
            self.assertEqual(report["problem"]["kind"], "proof")
            self.assertIn("unique-shard", report["problem"]["log"])
            self.assertEqual(report["problem"]["target"], label)
            self.assertEqual(report["build"]["failed_actions"][0]["type"], "AnttCheck")

    def test_additional_axioms_refused_before_build(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="reject_axioms_") as tmp:
            folder = Path(tmp)
            shutil.copytree(ROOT / "verification", folder, dirs_exist_ok=True)
            definition = folder / "BUILD.bazel"
            definition.write_text(
                definition.read_text().replace(
                    'name = "schedule"', 'name = "schedule", axioms = ["Prim.Axiom.lem"]'
                )
            )
            report = self.verify(f"//{folder.name}:schedule", "schedule-configuration", 6)
            self.assertEqual(report["problem"]["kind"], "proof_configuration")
            self.assertNotIn("failed_actions", report["build"])

    def test_upstream_c_contracts_are_not_unconditional_library_proofs(self):
        target = "@rattle//tests/programs/assuming/numbers:numbers"
        report = self.verify(target, "foreign-upstream", 6)
        self.assertEqual(report["problem"]["kind"], "proof_configuration")
        self.assertIn("foreign", report["problem"]["message"])
        self.assertNotIn("failed_actions", report["build"])

    def test_indirect_and_test_only_foreign_contracts(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="foreign_lib_") as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src/lib.rt").write_text("pub fn body() {}\n")
            (root / "BUILD.bazel").write_text(
                'load("@rattle//bazel:rules.bzl", "rattle_library")\n'
                'rattle_library(name = "assumed", cc_deps = [])\n'
                'rattle_library(name = "wrapped", deps = [":assumed"])\n'
                'rattle_library(name = "testing", test_deps = [":assumed"])\n'
            )
            for name, suffix in (("wrapped", ""), ("testing", ".tests")):
                target = f"//{root.name}:{name}"
                report = self.verify(target, f"foreign-{name}", 6)
                self.assertEqual(report["problem"]["kind"], "proof_configuration")
                self.assertEqual(report["problem"]["target"], target + suffix)
                self.assertIn("foreign contracts in assumed", report["problem"]["message"])
                self.assertNotIn("failed_actions", report["build"])

    def test_broken_shard_assignment_still_has_to_satisfy_the_original_theorems(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "scripts").mkdir()
            check = tmp / "scripts/check-schedule"
            shutil.copy2(ROOT / "scripts/check-schedule", check)
            spec = tmp / "policy/specs/Schedule.antt"
            spec.parent.mkdir(parents=True)
            original = (ROOT / spec.relative_to(tmp)).read_text(encoding="utf-8")
            clause = "ltb 0 count && eqb (id % count) index"
            self.assertEqual(original.count(clause), 1)
            spec.write_text(original.replace(clause, "ltb 0 count"), encoding="utf-8")
            result = subprocess.run([check, SOURCE / "antt"], text=True, capture_output=True, timeout=300)
            log = result.stdout + result.stderr
            if os.environ.get("RATTLE_EVIDENCE"):
                output = Path(os.environ["RATTLE_EVIDENCE"]) / "reject-antt.log"
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(log, encoding="utf-8")
            self.assertEqual(result.returncode, 1, log[-2000:])
            self.assertIn("NoProofFound: in `unique-shard`", log)
            self.assertIn("NoProofFound: in `valid-shard`", log)
            self.assertIn("2 rejected, 0 with holes", log)

    def test_both_kernels_require_the_reviewed_schedule_for_custom_mounts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in (
                "scripts/check-schedule",
                "verification/statements.json",
                "policy/specs/Schedule.antt",
            ):
                (root / path).parent.mkdir(parents=True)
                shutil.copy2(ROOT / path, root / path)
            shutil.copytree(ROOT / "host", root / "host")
            args = [root / "scripts/check-schedule", "--both", SOURCE / "antt"]
            baseline = root / "verification/statements.json"
            data = json.loads(baseline.read_bytes())
            data["statements"]["Schedule.unique-shard"] = "0" * 64
            baseline.write_text(json.dumps(data))
            result = subprocess.run(args, capture_output=True, text=True, timeout=300)
            self.assertEqual(result.returncode, 6, result.stderr)
            self.assertIn("proof_change", result.stderr)
            self.assertIn("Schedule.unique-shard", result.stderr)


if __name__ == "__main__":
    unittest.main()
