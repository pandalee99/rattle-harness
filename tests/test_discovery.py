"""Query real configured Rattle targets without requesting an executable."""

import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import builds  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402

RULES = """
load("@rattle//bazel:rules.bzl", "rattle_library")
load("//bazel:defs.bzl", "rattle_harness_test")

config_setting(name = "other", define_values = {"rattle_harness_tests": "unrelated"})
rattle_library(name = "good", unproved_tests = select({":other": ["special"], "//conditions:default": []}))
rattle_library(name = "bad", unproved_tests = select({":other": [], "//conditions:default": ["special"]}))
rattle_harness_test(name = "bad_test", crate = ":bad", tags = ["manual"])
"""


class ConfiguredGraph(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(ROOT)

    def discover(self, command, *targets, with_files=False):
        a = cli.parse([command, *targets])
        cli.configure(a)
        with common.Interrupt() as interrupt:
            rules = builds.discover(a, interrupt)
            return builds._artifacts(a, interrupt, rules) if with_files else rules

    def build_info(self, a, interrupt, label, *options):
        _, raw, _ = builds._run(
            a,
            interrupt,
            "cquery",
            "--define=checked=off",
            "--run_validations",
            "--output=jsonproto",
            "--proto:include_configurations",
            *options,
            label,
        )
        checksum = json.loads(raw)["results"][0]["configuration"]["checksum"]
        return {"configuration_ids": {label: checksum}}

    def test_selected_proof_options_including_test_companions(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="conditions_") as directory:
            folder = Path(directory)
            (folder / "src").mkdir()
            (folder / "src/lib.rt").write_text("pub fn body() {}\n")
            (folder / "BUILD.bazel").write_text(RULES)
            package = f"//{folder.name}:"
            self.assertIn(package + "good", self.discover("verify", package + "good"))
            ledger = "//examples/ledger:ledger_test"
            # The wrapper's aspect rejects this during analysis. Its upstream
            # rule can be inspected alongside the other eligible targets.
            native = package + "bad_test_native"
            targets = self.discover("targets", ledger, native)
            self.assertNotIn("_blocker", targets[ledger])
            self.assertEqual(targets[native]["_blocker"]["dependency"], package + "bad.tests")
            for name in ("bad", "bad_test"):
                with self.assertRaises(common.Problem) as refused:
                    self.discover("verify", package + name)
                self.assertEqual(refused.exception.kind, "proof_configuration")
                self.assertEqual(refused.exception.code, 6)
                self.assertEqual(refused.exception.target, package + "bad.tests")

    def test_manual_and_generated_targets_are_opt_in(self):
        labels = self.discover("run", "//examples/...")
        self.assertIn("//examples/ledger:ledger_test", labels)
        self.assertNotIn("//examples/failures:failures_test", labels)
        self.assertNotIn("//examples/ledger:ledger_test_native", labels)
        manual = "//examples/failures:failures_test"
        self.assertIn(manual, self.discover("run", manual))

    def test_external_crates_and_environment(self):
        scenarios = "//tests/scenarios:scenarios_test"
        suites = self.discover("list", "@rattle//tests/runner/...", scenarios, with_files=True)
        self.assertEqual(len(suites), 7)
        (local,) = [s for s in suites if s.label == scenarios]
        self.assertEqual(local.environment["RATTLE_DATA"], "tests/scenarios/input.txt")
        for suite in suites:
            self.assertTrue(suite.manifest.name.endswith(".tests.test-list"))
            self.assertTrue(suite.plain.name.endswith("_harness"))
            self.assertTrue(suite.io.name.endswith("_io_harness"))
            self.assertTrue(suite.runfiles.name.endswith(".runfiles"))

    def test_mixed_roots(self):
        labels = [
            "//engine:rattle_core",
            "//policy:policy",
            "//policy:policy_test",
            "//verification:schedule",
        ]
        self.assertEqual(set(self.discover("verify", *labels)), set(labels))

    def test_explicit_antt_checked_test_selects_the_verified_library(self):
        self.assertEqual(
            list(self.discover("verify", "//verification:schedule_test")), ["//verification:schedule"]
        )

    def test_theorem_is_explicit_and_never_selects_a_runtime_test(self):
        target = "@rattle//tests/rules:theorem"
        for command in ["list", "run", "rerun", "targets"]:
            with self.subTest(command=command), self.assertRaises(common.Problem) as refused:
                self.discover(command, target)
            self.assertEqual(refused.exception.kind, "usage")
        self.assertEqual(self.discover("verify", "@rattle//tests/config:all"), {})
        self.assertEqual(len(self.discover("verify", "--theorems", "@rattle//tests/config:all")), 1)
        for bad in ["//verification:schedule", "//policy:policy", "//policy:policy_test"]:
            with self.subTest(bad=bad), self.assertRaises(common.Problem) as refused:
                self.discover("verify", "--theorems", bad)
            self.assertEqual(refused.exception.kind, "usage")
        with self.assertRaises(common.Problem) as refused:
            self.discover("verify", "--theorems", "--antt", "verification")
        self.assertEqual(refused.exception.kind, "usage")
        (rule,) = self.discover("verify", target).values()
        self.assertEqual(rule["ruleClass"], "_theorem_test")

    def test_tee_cannot_hide_a_failed_validation_aspect(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="validation_") as tmp:
            folder = Path(tmp)
            (folder / "BUILD.bazel").write_text('load(":fixture.bzl", "fixture")\nfixture(name="example")\n')
            (folder / "fixture.bzl").write_text("""
def _fixture(ctx):
    product = ctx.actions.declare_file("product.txt")
    ctx.actions.write(product, "built")
    check = ctx.actions.declare_file("check.txt")
    ctx.actions.run_shell(
        command = "echo 'deliberate rejection' >&2; exit 1",
        inputs = [product],
        outputs = [check],
        mnemonic = "FixtureValidation",
    )
    return [
        DefaultInfo(files = depset([product])),
        OutputGroupInfo(_validation = depset([check])),
    ]
fixture = rule(implementation = _fixture)
""")
            label = f"//{folder.name}:example"
            a = cli.parse(["verify", "-q", label])
            cli.configure(a)
            wrapper = folder / "logged-bazel"
            # A logging wrapper without pipefail returns tee's exit status.
            wrapper.write_text(
                f'#!/bin/sh\n{shlex.quote(a.bazel)} "$@" --experimental_use_validation_aspect | tee /dev/null\n'
            )
            wrapper.chmod(0o755)
            with common.Interrupt() as interrupt:
                build = self.build_info(a, interrupt, label, "--experimental_use_validation_aspect")
                a.bazel = str(wrapper)
                with self.assertRaisesRegex(common.Problem, "build evidence is invalid") as failure:
                    builds._build(a, interrupt, [label], build)
                self.assertEqual(failure.exception.code, 3)
                self.assertIn("FixtureValidation", [x["type"] for x in build["failed_actions"]])
                self.assertNotEqual(build.get("status"), "built")

    def test_build_materializes_the_hidden_runfiles_group_and_validations(self):
        # Use a new label every time. A previous test's bazel-bin output
        # could otherwise conceal an omitted output group.
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="runfiles_") as tmp:
            folder = Path(tmp)
            (folder / "BUILD.bazel").write_text('load(":tools.bzl", "demo")\ndemo(name="tool")\n')
            (folder / "tools.bzl").write_text("""
def _demo(ctx):
    exe = ctx.actions.declare_file(ctx.label.name)
    ctx.actions.write(exe, "#!/bin/sh\\nexit 0\\n", is_executable = True)
    data = ctx.actions.declare_file("input.txt")
    ctx.actions.write(data, "test input")
    check = ctx.actions.declare_file("checked.txt")
    ctx.actions.write(check, "validation")
    return [
        DefaultInfo(executable = exe, runfiles = ctx.runfiles(files = [data])),
        OutputGroupInfo(_validation = depset([check])),
    ]
demo = rule(implementation = _demo, executable = True)
""")
            label = f"//{folder.name}:tool"
            a = cli.parse(["verify", "-q", label])
            cli.configure(a)
            with common.Interrupt() as interrupt:
                build = self.build_info(a, interrupt, label)
                builds._build(a, interrupt, [label], build)
                _, output, _ = builds._run(a, interrupt, "info", "bazel-bin")
                path = Path(output.strip()) / folder.name
                self.assertEqual((path / "checked.txt").read_text(), "validation")
                self.assertEqual(
                    (path / "tool.runfiles" / "_main" / folder.name / "input.txt").read_text(), "test input"
                )


if __name__ == "__main__":
    unittest.main()
