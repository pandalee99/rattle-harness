"""Real compiler tests. Run after scripts/build, at the pinned Rattle revision.

The negative cases each create an ordinary temporary Bazel package in this
checkout. They require a failed *proof* or *compile*, never just nonzero.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LEDGER = "//examples/ledger:ledger_test"
FAILURES = "//examples/failures:failures_test"
SCENARIOS = "//tests/scenarios:scenarios_test"
UPSTREAM = "@rattle//tests/runner/..."


def by_name(report):
    return {test["name"].rsplit("::", 1)[-1]: test for test in report["tests"]}


class Compiler(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cli = os.environ.get("RATTLE_TEST", str(REPO / "build/rattle-test"))
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("TEST_", "TESTBRIDGE_", "RUNFILES_", "XML_OUTPUT"))
        }
        self.evidence = self.tmp
        if self.env.get("RATTLE_EVIDENCE"):
            self.evidence = Path(self.env["RATTLE_EVIDENCE"]).resolve()
            self.evidence.mkdir(exist_ok=True, parents=True)

    def invoke(self, name, *opts, code=0, command="run"):
        args = [self.cli, command, *opts, "--json", "-", "--junit", str(self.evidence / (name + ".xml"))]
        if command in ("run", "rerun") and "--state" not in opts:
            args.append("--no-state")
        result = subprocess.run(args, cwd=REPO, env=self.env, capture_output=True, timeout=3600)
        self.trace = result.stderr.decode(errors="replace")
        (self.evidence / (name + ".log")).write_text(self.trace)
        (self.evidence / (name + ".json")).write_bytes(result.stdout)
        self.assertEqual(result.returncode, code, self.trace[-6000:])
        self.assertNotIn("Traceback", self.trace)
        r = json.loads(result.stdout)
        self.assertEqual(r["exit_code"], code)
        self.assertEqual(r["command"], command)
        if command == "merge":
            self.assertIsNone(r["build"])
        elif command == "targets":
            self.assertEqual(r["build"]["status"], "inspected")
        else:
            self.assertIsNotNone(r["build"])
            self.assertEqual(r["build"]["status"], "failed" if code in (4, 6) else "built")
        self.xml = ET.parse(self.evidence / (name + ".xml")).getroot()
        if code in (1, 4, 6):
            self.assertGreater(int(self.xml.get("errors")) + int(self.xml.get("failures")), 0)
        return r

    def test_verified_library_and_program(self):
        r = self.invoke("verify", "//examples/ledger:ledger", "//engine:rattle_core", command="verify")
        self.assertEqual(len(r["build"]["targets"]), 2)
        self.assertEqual(r["tests"], [])
        self.assertEqual(self.xml.get("tests"), "0")

    def test_named_library_theorems_use_the_configured_proof_files(self):
        r = self.invoke(
            "theorems",
            "@rattle//tests/rules:theorem",
            "//verification:schedule",
            command="verify",
        )
        build = r["build"]
        self.assertEqual(len(build["targets"]), 2)
        self.assertEqual(build["antt_libraries"], ["//verification:schedule"])
        (library,) = build["theorem_checks"]
        self.assertFalse(library["deferred"])
        self.assertTrue(library["artifact"].endswith("/proved_library.typing"))
        self.assertIn(library["target"], build["targets"])
        self.assertGreater(library["bytes"], 0)
        self.assertRegex(library["sha256"], "^[a-f0-9]{64}$")
        self.assertIn(library["sha256"], self.trace)
        self.assertIn("do not certify an executable", self.trace)
        self.assertEqual(r["tests"], [])
        self.assertEqual(self.xml.get("tests"), "0")

    def test_explicit_theorem_really_checks_a_deferred_contract(self):
        with tempfile.TemporaryDirectory(dir=REPO, prefix="deferred_") as tmp:
            folder = Path(tmp)
            shutil.copytree(REPO / "examples/invalid/proof", folder, dirs_exist_ok=True)
            (folder / "BUILD.bazel").write_text("""
load("@rattle//bazel:rules.bzl", "rattle_library")
load("@rattle//tests:defs.bzl", "theorem_test")
rattle_library(name = "broken", proves_on_build = False, deps = ["@rattle//library/std"])
theorem_test(name = "proof", crate = ":broken", tags = ["manual"])
theorem_test(name = "proof_tests", crate = ":broken.tests", tags = ["manual"])
""")
            root = f"//{folder.name}:"
            direct = self.invoke("deferred-crate", root + "broken", command="verify", code=6)
            self.assertEqual(direct["problem"]["kind"], "proof_configuration")
            self.assertIn("defers", direct["problem"]["message"])
            log = self.negative(folder, "reject-theorem", 6, "proof", target="proof", command="verify")
            self.assertIn("`identity` has goals", log)
            src = folder / "src/lib.rt"
            src.write_text(src.read_text().replace("    0\n", "    value\n"))
            good = self.invoke("theorem-repaired", "--theorems", root + "all", command="verify")
            check, test = good["build"]["theorem_checks"]
            self.assertEqual(check["crate"], root + "broken")
            self.assertTrue(check["deferred"])
            self.assertEqual(check["artifact"], f"{folder.name}/broken.typing")
            self.assertTrue(test["deferred"])
            self.assertEqual(test["crate"], root + "broken.tests")
            self.assertEqual(test["artifact"], f"{folder.name}/broken.tests.theorem")
            self.assertEqual(good["summary"]["attempts"], 0)

    def test_theorem_rejects_transitive_foreign_contracts(self):
        report = self.invoke(
            "foreign-theorem", "@rattle//compiler/antt/tests:antt_tests_test", command="verify", code=6
        )
        self.assertEqual(report["problem"]["kind"], "proof_configuration")
        self.assertIn("assumes foreign contracts in antt", report["problem"]["message"])
        self.assertNotIn("theorem_checks", report["build"])
        self.assertEqual(report["summary"]["attempts"], 0)

    def test_theorem_inventory_exposes_manual_and_foreign_roots(self):
        report = self.invoke("theorem-inventory", "--theorems", "@rattle//...", command="targets", code=6)
        build = report["build"]
        self.assertNotIn("theorem_checks", build)
        self.assertEqual(len(build["inspections"]), 302)
        self.assertEqual(sorted(build["theorem_targets"]), build["targets"])
        refused = [c for c in build["inspections"] if c["status"] == "blocked"]
        self.assertEqual(len(refused), 13)
        for item in refused:
            self.assertIn("foreign", item["reason"])
            self.assertEqual(item["dependency"], build["theorem_targets"][item["label"]])
        self.assertTrue(any(c.endswith(":layout_tests.tests") for c in build["theorem_targets"].values()))
        self.assertEqual(report["tests"], [])
        self.assertEqual(report["summary"]["attempts"], 0)
        # A pattern must not drop unsupported roots to report a successful verification.
        all_roots = self.invoke(
            "theorem-blocked-group", "--theorems", "@rattle//compiler/antt/...", command="verify", code=6
        )
        self.assertEqual(all_roots["problem"]["kind"], "proof_configuration")
        self.assertNotIn("theorem_checks", all_roots["build"])

    def test_target_inventory_reports_mixed_proof_settings_without_building(self):
        # No engine, guard, proof build or test action is needed to inspect the graph.
        self.env.update(RT_GUARD="/missing/guard", RT_ENGINE="/missing/engine")
        upstream = self.invoke("configured-mixed", "@rattle//...", command="targets", code=6)
        self.assertEqual(upstream["problem"]["kind"], "proof_configuration")
        self.assertEqual(upstream["tests"], [])
        self.assertEqual(upstream["summary"]["attempts"], 0)
        build = upstream["build"]
        checks = build["inspections"]
        self.assertEqual([c["label"] for c in checks], sorted(build["configuration_ids"]))
        self.assertEqual(len(checks), 77)
        self.assertEqual(sum(c["status"] == "eligible" for c in checks), 8)
        lookup = {entry["label"].split("//", 1)[1]: entry for entry in checks}
        self.assertEqual(lookup["tests/rules:proved_tests"]["status"], "eligible")
        self.assertIn("complete proof", lookup["tests/rules:unproved_tests"]["reason"])
        self.assertIn("axioms", lookup["tests/prover/axioms/digits:digits_test"]["reason"])
        self.assertIn("defers", lookup["compiler/antt/tests:antt_tests_run"]["reason"])
        report = self.invoke("configured-good", UPSTREAM, LEDGER, command="targets")
        self.assertEqual(len(report["build"]["inspections"]), 7)
        self.assertTrue(all(c["status"] == "eligible" for c in report["build"]["inspections"]))
        self.assertEqual(self.xml.get("tests"), "0")
        self.assertIn("No build", self.trace)

    def test_ci_recipe_and_offline_reconciliation(self):
        root = self.evidence / "ci-fixture"
        root.mkdir(exist_ok=True)
        paths = []
        for i in range(2):
            output = root / f"rattle-results-{i}"
            output.mkdir(exist_ok=True)
            env = dict(
                self.env,
                SHARD_INDEX=str(i),
                SHARD_COUNT="2",
                TEST_JOBS=str(i + 1),
                RATTLE_TEST=self.cli,
                ARTIFACTS_DIR=str(output),
            )
            proc = subprocess.run(
                [REPO / "examples/ci/test.sh", LEDGER, UPSTREAM],
                cwd=REPO,
                env=env,
                capture_output=True,
                timeout=3600,
            )
            (output / "worker.log").write_bytes(proc.stderr)
            self.assertEqual(proc.returncode, 0, proc.stderr[-3000:])
            self.assertEqual((output / "verify.json").is_file(), i == 0)
            paths.append(output / f"tests-{i}.json")
        self.env["BAZEL"] = "/not-used-for-offline-review"
        plan = root / "rattle-results-0/plan.json"
        merged = self.invoke("merged", "--plan", plan, *reversed(paths), command="merge")
        cases = json.loads(plan.read_bytes())["tests"]
        self.assertEqual(len(cases), 20)
        for key in ("name", "suite", "id"):
            self.assertEqual([t[key] for t in merged["tests"]], [t[key] for t in cases])
        self.assertEqual(merged["summary"]["passed"], 19)
        self.assertEqual(merged["summary"]["ignored"], 1)
        self.assertEqual([s["jobs"] for s in merged["merge"]["shards"]], [1, 2])
        self.assertEqual(self.xml.get("tests"), "20")
        self.invoke("merged-missing", "--plan", plan, paths[0], command="merge", code=3)
        self.invoke("merged-duplicate", "--plan", plan, paths[0], paths[0], command="merge", code=3)

    def test_ledger_and_proved_io(self):
        r = self.invoke("ledger", LEDGER, "--seed", "42", "--show-output")
        self.assertEqual(r["summary"]["passed"], 6)
        self.assertEqual(r["summary"]["ignored"], 1)
        self.assertEqual(self.xml.get("skipped"), "1")
        tests = by_name(r)
        write = tests["writes_paid_amount"]["attempts"][0]["processes"]
        self.assertEqual([p["route"] for p in write], ["plain", "io"])
        self.assertEqual(write[0]["code"], 52)
        self.assertEqual(write[1]["stdout"], "paid 9\n")
        self.assertIn("paid 9", self.trace)
        panic = tests["rejected_payment_has_no_receipt"]["attempts"][0]["processes"][0]
        self.assertEqual((panic["kind"], panic["code"]), ("signal", 4))
        self.assertTrue(tests["rejected_payment_has_no_receipt"]["expected_panic"])
        self.assertEqual(tests["pays_in_two_steps"]["status"], "passed")
        self.assertEqual(tests["pays_in_full"]["status"], "passed")

    def test_explicit_ignored_and_discovery(self):
        listing = self.invoke("list", LEDGER, "--module", "ledger::tests::receipts", command="list")
        self.assertEqual(list(by_name(listing)), ["writes_paid_amount"])
        self.assertEqual(listing["summary"]["attempts"], 0)
        self.assertEqual(self.xml.get("skipped"), "1")
        r = self.invoke("ignored", LEDGER, "--ignored")
        self.assertEqual(list(by_name(r)), ["compare_with_checked_subtraction"])
        self.assertEqual(r["summary"]["passed"], 1)

    def test_runtime_diagnostics(self):
        state = str(self.tmp / "failures.json")
        r = self.invoke("failures", FAILURES, "--state", state, code=1)
        expected = {
            "wrong_balance": "assertion",
            "unexpected_panic": "panic",
            "returned_status": "return_error",
            "returned_error": "return_error",
            "wrong_message": "wrong_message",
            "missing_panic": "missing_panic",
            "stalls": "ignored",
            "expected_panic": "passed",
            "still_runs": "passed",
        }
        self.assertEqual({k: t["outcome"] for k, t in by_name(r).items()}, expected)
        self.assertEqual(self.xml.get("failures"), "6")
        self.assertIn("payment service unavailable", self.trace)
        self.assertIn("src/lib.rt", self.trace)
        location = by_name(r)["wrong_balance"]["attempts"][0]["processes"][0]["location"]
        self.assertTrue(location["file"].endswith("src/lib.rt"))
        self.assertEqual(location["line"], 7)
        case = self.xml.find(".//testcase[@name='failures::wrong_balance']")
        self.assertEqual(case.get("line"), "7")
        self.assertIn("rattle-test run", self.trace)
        rerun = self.invoke("rerun", "--state", state, command="rerun", code=1)
        self.assertEqual(rerun["summary"]["selected"], 6)
        self.assertEqual(rerun["summary"]["failed"], 6)
        self.assertEqual(
            {t["id"] for t in rerun["tests"]}, {t["id"] for t in r["tests"] if t["status"] == "failed"}
        )

    def test_real_timeout(self):
        r = self.invoke("timeout", FAILURES, "--ignored", "--timeout", ".25", "--grace", ".05", code=1)
        self.assertEqual(list(by_name(r)), ["stalls"])
        self.assertEqual(r["tests"][0]["outcome"], "timeout")

    def test_real_process_protocol_and_data(self):
        r = self.invoke("protocol", SCENARIOS, "--seed", "735", "--exclude", "intermittent", code=1)
        tests = by_name(r)
        for short, code in (("exits_early", 0), ("exits_like_timeout", 124), ("exits_like_panic", 132)):
            self.assertEqual(tests[short]["outcome"], "unexpected_exit")
            p = tests[short]["attempts"][0]["processes"][0]
            self.assertEqual((p["kind"], p["code"]), ("exit", code))
        self.assertEqual(tests["has_runfiles"]["status"], "passed")
        self.assertEqual(tests["has_identity"]["attempts"][0]["processes"][0]["stdout"], "seed=735\n")

    def test_real_flaky(self):
        r = self.invoke("flaky", SCENARIOS, "-k", "intermittent", "--retries", "1", "--fail-flaky", code=1)
        self.assertEqual(r["summary"]["flaky"], 1)
        self.assertEqual([a["outcome"] for a in r["tests"][0]["attempts"]], ["assertion", "passed"])
        self.assertEqual(self.xml.find(".//failure").get("type"), "flaky")

    def test_upstream_binary_and_crate_targets(self):
        r = self.invoke("upstream", UPSTREAM, "//examples/upstream:beside_main_test")
        self.assertEqual(len(r["suites"]), 7)
        self.assertGreater(r["summary"]["passed"], 0)
        self.assertEqual(r["summary"]["failed"], 0)
        self.assertTrue(all(s["source"] == "bazel" for s in r["suites"]))
        self.assertTrue(any(t["expected_panic"] for t in r["tests"]))

    def test_macro_generated_owners_survive_filters_and_shard_replay(self):
        label = "//tests/paths:paths_test"
        expected = [
            "paths::item-2::shared",
            "paths::r#type::r#match",
            "paths::impl-Point::outer::block-1::inner",
            "paths::impl-Render-for-Point::draw::block-1::inner",
            "paths::unnamed-constant::block-1::inner",
            "paths::unnamed-constant-2::block-1::inner",
            "paths::local::block-1::inner",
        ]
        plan = self.invoke("paths-plan", label, command="list")
        self.assertEqual([t["name"] for t in plan["tests"]], expected)
        first = self.invoke("paths-module", label, "--module", "paths::unnamed-constant")
        self.assertEqual([t["name"] for t in first["tests"]], [expected[4]])
        replay = self.invoke("paths-replay", label, "--replay-case", expected[3])
        self.assertEqual([t["name"] for t in replay["tests"]], [expected[3]])
        paths = []
        for index in range(2):
            self.invoke(f"paths-{index}", label, "--seed", "37", "--shard", f"{index}/2")
            paths.append(self.evidence / f"paths-{index}.json")
        merged = self.invoke(
            "paths-merged", "--plan", self.evidence / "paths-plan.json", *paths, command="merge"
        )
        self.assertEqual([t["name"] for t in merged["tests"]], expected)
        self.assertEqual(merged["summary"]["passed"], len(expected))

    def negative(self, folder, name, code, kind, target="broken_test", command="run"):
        r = self.invoke(name, f"//{folder.name}:{target}", code=code, command=command)
        self.assertEqual(r["problem"]["kind"], kind)
        self.assertEqual(r["tests"], [])
        self.assertEqual(r["summary"]["attempts"], 0)
        self.assertTrue(r["build"]["failed_actions"], r["problem"])
        self.assertEqual(self.xml.find(".//error").get("type"), kind)
        self.assertTrue(re.search(r"\.(rt|antt)\b|proof|goal|requires", r["problem"]["log"], re.I))
        return r["problem"]["log"]

    def test_bad_source_false_contract_and_unsatisfiable_io(self):
        templates = REPO / "examples/invalid"
        for case, code, kind, required in (
            ("compile", 4, "compile", "nothing named `absent_function`"),
            ("proof", 6, "proof", "`identity` has goals"),
            ("io", 6, "proof", "`main` has goals"),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=REPO, prefix="reject_") as tmp:
                folder = Path(tmp)
                shutil.copytree(templates / case, folder, dirs_exist_ok=True)
                shutil.copyfile(templates / "BUILD.bazel.in", folder / "BUILD.bazel")
                if case == "io":
                    # The library has no obligation to invoke this test.
                    # Only its I/O dispatcher has to establish the initial log.
                    built = self.invoke("io-library", f"//{folder.name}:broken", command="verify")
                    self.assertEqual(built["summary"]["attempts"], 0)
                    self.negative(folder, "reject-io-verify", 6, "proof", command="verify")
                log = self.negative(folder, "reject-" + case, code, kind)
                self.assertIn(required, log)

    def reject_mutation(self, library, file, original, mutated, report, function):
        with tempfile.TemporaryDirectory(dir=REPO, prefix="mutation_") as tmp:
            folder = Path(tmp)
            shutil.copytree(REPO / library, folder, dirs_exist_ok=True)
            src = folder / "src" / file
            text = src.read_text()
            self.assertEqual(text.count(original), 1)
            src.write_text(text.replace(original, mutated))
            log = self.negative(folder, report, 6, "proof", target=library, command="verify")
            self.assertIn(f"error: `{function}` has goals that its tactic doesn't prove", log)

    def test_mutated_shard_implementation_is_refused_by_original_contract(self):
        self.reject_mutation(
            "policy", "lib.rt", "id % count == index", "id % count != index", "reject-mutation", "belongs"
        )

    def test_merging_a_failure_as_success_is_refused(self):
        self.reject_mutation(
            "policy", "lib.rt", "if left == 1 { 1 }", "if left == 1 { 0 }", "reject-merge", "merge_code"
        )

    def test_turning_a_timeout_into_a_pass_is_refused(self):
        self.reject_mutation(
            "policy",
            "lib.rt",
            "Termination::Timeout => Outcome::TimedOut",
            "Termination::Timeout => Outcome::Passed",
            "reject-timeout",
            "observe",
        )

    def test_replaying_an_old_attempt_is_refused(self):
        self.reject_mutation(
            "policy",
            "lib.rt",
            "Some(Ticket::Plain(attempt + 1))",
            "Some(Ticket::Plain(attempt))",
            "reject-replay",
            "advance",
        )

    def test_accepting_an_incorrect_panic_witness_is_refused(self):
        self.reject_mutation(
            "catalog",
            "checks.rt",
            "&& bytes.split_at(offset).1.starts_with(needle)",
            "&& !bytes.split_at(offset).1.starts_with(needle)",
            "reject-witness",
            "checks-matches_at",
        )


if __name__ == "__main__":
    unittest.main()
