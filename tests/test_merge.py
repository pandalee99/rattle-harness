"""End-to-end report checks using the real native scheduler and a controlled C peer."""

import copy
import hashlib
import json
import os
import subprocess
import unittest
import xml.etree.ElementTree as ET

from test_cli import Fixture


class Partitions(Fixture):
    def save(self, name, doc):
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def partition(self, exits, *options, selection=(), source=None):
        listing = self.invoke(*selection, command="list", source=source)
        self.plan = self.save("plan.json", listing)
        self.results = []
        for i, code in enumerate(exits):
            result = self.invoke(
                *selection, "--shard", f"{i}/{len(exits)}", "--no-state", *options, code=code, source=source
            )
            self.results.append(self.save(f"report {i}.json", result))
        return listing

    def merge(self, *paths, code=0):
        before = self.log.read_bytes() if self.log.exists() else b""
        result = self.invoke(
            "--plan",
            self.plan,
            "--junit",
            self.xml,
            *(paths or self.results),
            source=[],
            command="merge",
            code=code,
        )
        self.assertEqual(self.log.read_bytes() if self.log.exists() else b"", before)
        self.assertFalse(self.state.exists())
        if result["problem"]:
            self.assertEqual(result["tests"], [])
            self.assertEqual(result["problem"]["kind"], "shard_evidence")
            self.assertEqual(ET.parse(self.xml).getroot().get("errors"), "1")
        return result

    def test_reversed_order_with_empty_shards_io_and_panic(self):
        self.write("io", "panic panics 746f74616c", "skip ignored")
        listing = self.partition([0] * 5, "--seed", "73")
        out = self.merge(*reversed(self.results))
        self.assertEqual([t["id"] for t in out["tests"]], [t["id"] for t in listing["tests"]])
        self.assertEqual(out["summary"]["passed"], 2)
        self.assertEqual(out["summary"]["ignored"], 1)
        self.assertEqual(out["summary"]["attempts"], 2)
        self.assertIsNone(out["build"])
        self.assertEqual(out["merge"]["plan_sha256"], hashlib.sha256(self.plan.read_bytes()).hexdigest())
        self.assertEqual([s["selected"] for s in out["merge"]["shards"]], [0, 1, 1, 1, 0])
        self.assertEqual(ET.parse(self.xml).getroot().get("skipped"), "1")
        self.assertEqual(len(out["tests"][0]["attempts"][0]["processes"]), 2)

    def test_failure_strict_retry_and_rerun_of_merged_report(self):
        self.write("iofail", "flaky", "ok", "fail")
        self.partition([1, 1], "--retries", "1", "--fail-flaky")
        out = self.merge(code=1)
        self.assertEqual([out["summary"][k] for k in ("failed", "flaky", "passed")], [1, 2, 1])
        self.assertEqual(ET.parse(self.xml).getroot().get("failures"), "3")
        self.assertEqual([len(a["processes"]) for a in out["tests"][0]["attempts"]], [2, 2])
        record = self.save("merged.json", out)
        rerun = self.invoke("--from", record, "--no-state", command="rerun", code=1)
        self.assertEqual(
            [t["name"] for t in rerun["tests"]], ["sample::iofail", "sample::flaky", "sample::fail"]
        )

    def test_process_errors_survive_the_fold(self):
        self.write("fail", "unknown", "io", "assertion", "binary")
        self.partition([3, 1], "--output-limit", "7")
        out = self.merge(code=3)
        self.assertIsNone(out["problem"])
        self.assertEqual(out["summary"]["errors"], 1)
        self.assertEqual(out["summary"]["failed"], 3)
        self.assertIn("stdout_base64", out["tests"][-1]["attempts"][0]["processes"][0])

    def test_id_names_are_scoped_by_suite_and_ignored_is_an_execution_policy(self):
        self.write("a ignored", "b ignored", "c")
        second = [*self.source]
        second[1] = "second"
        self.partition([0, 0], selection=("--ignored",), source=self.source + second)
        out = self.merge()
        self.assertEqual(out["summary"]["passed"], 4)
        self.assertEqual(out["summary"]["ignored"], 0)

    def test_a_real_terminal_failure_can_explain_skipped_records(self):
        self.write("fail", "a", "b", "c")
        self.partition([1], "-j", "1", "-x", "--retries", "1")
        self.assertEqual(self.merge(code=1)["summary"]["skipped"], 3)

    def test_fail_fast_cannot_skip_initial_jobs_or_resume_after_skipping(self):
        self.write("fail", "skip ignored", "a", "b")
        self.partition([1], "-j", "1", "-x")
        self.assertEqual(self.merge(code=1)["summary"]["skipped"], 2)
        doc = json.loads(self.results[0].read_bytes())
        doc["settings"]["jobs"] = 3
        error = self.merge(self.save("too-early", doc), code=3)["problem"]
        self.assertIn("filling the pool", error["message"])
        doc["settings"]["jobs"] = 1
        doc["tests"].reverse()
        self.merge(self.save("wrong-order", doc), code=3)

    def test_plan_and_workers_cannot_agree_on_impossible_coverage(self):
        self.write("one", "two", "three")
        original = self.partition([0])
        run = json.loads(self.results[0].read_bytes())
        for field, value in (
            (("summary", "discovered"), 4),
            (("settings", "selectors"), [["exact", "sample::one"]]),
            (("settings", "selectors"), [["kind", "unknown"]]),
            (("settings", "selectors"), [["filter", "a\nb"]]),
            (("settings", "selectors"), [["bridge", "a"], ["bridge", "b"]]),
        ):
            with self.subTest(value=value):
                a, b = copy.deepcopy(original), copy.deepcopy(run)
                for doc in (a, b):
                    doc[field[0]][field[1]] = value
                self.plan = self.save("plan.json", a)
                self.merge(self.save("worker", b), code=3)

    def test_seeded_dispatch_order_and_explicit_plan_seed(self):
        self.write("one", "two", "three", "io")
        self.partition([0], selection=("--seed", "0", "--glob", "sample::*"))
        self.merge()
        doc = json.loads(self.results[0].read_bytes())
        doc["tests"].reverse()
        self.assertIn("order", self.merge(self.save("permuted", doc), code=3)["problem"]["message"])
        doc["tests"].reverse()
        doc["settings"]["seed"] = None
        self.assertIn("seed", self.merge(self.save("unseeded", doc), code=3)["problem"]["message"])

    def test_missing_and_duplicate_partitions_even_when_they_contain_no_cases(self):
        self.write("one")
        self.partition([0, 0, 0])
        a, b, _ = self.results
        self.assertIn("expected 3 reports", self.merge(a, b, code=3)["problem"]["message"])
        self.assertIn("duplicate", self.merge(a, b, a, code=3)["problem"]["message"])

    def test_consistent_totals_do_not_excuse_a_missing_case(self):
        self.write("one", "two")
        self.partition([0, 0])
        a, b = self.results
        partial = json.loads(a.read_bytes())
        partial["tests"] = []
        partial["summary"].update(selected=0, attempts=0, passed=0)
        self.assertIn(
            "missing 1 planned", self.merge(self.save("missing", partial), b, code=3)["problem"]["message"]
        )

    def test_plan_rejects_a_whole_set_of_stale_workers_with_unchanged_names(self):
        self.write("one", "two")
        for count in (1, 2):
            with self.subTest(count=count):
                original = self.partition([0] * count)
                self.merge()
                self.assertEqual(
                    original["suites"][0]["plain_sha256"], hashlib.sha256(self.plain.read_bytes()).hexdigest()
                )
                # A second build keeps the compiler's catalog and replaces
                # just the plain program. All old runs agree with each other.
                new = self.root / "new build"
                new.write_bytes(self.plain.read_bytes() + b"newer")
                new.chmod(0o755)
                fresh = self.invoke(command="list", source=[*self.source[:-2], new, self.io])
                self.assertEqual(
                    original["suites"][0]["manifest_sha256"], fresh["suites"][0]["manifest_sha256"]
                )
                self.plan = self.save("fresh.json", fresh)
                self.assertIn("differs from the plan", self.merge(code=3)["problem"]["message"])

    def test_manifest_only_view_cannot_authorize_merge(self):
        self.write("example")
        self.partition([0])
        listing = self.invoke(command="list", source=[*self.source[:3], "absent", "absent-io"])
        self.assertIn("without program digests", " ".join(listing["warnings"]))
        self.plan = self.save("incomplete.json", listing)
        self.assertIn("both program digests", self.merge(code=3)["problem"]["message"])

    def test_cross_build_policy_and_contradictory_observations(self):
        self.write("panic panics 746f74616c", "ok")
        self.partition([0, 0])
        original = json.loads(self.results[1].read_bytes())
        case = ("tests", 0)
        proc = (*case, "attempts", 0, "processes", 0)
        for field, value in (
            (("tool_version",), "other"),
            (("problem",), {}),
            (("command",), "rerun"),
            (("settings", "shard_index"), 0),
            (("settings", "selectors"), [["kind", "panic"]]),
            (("settings", "fail_flaky"), True),
            (("settings", "retries"), 1),
            (("suites", 0, "manifest_sha256"), "f" * 64),
            (("suites", 0, "plain_sha256"), "0" * 64),
            (("suites", 0, "io_sha256"), "a" * 64),
            (("summary", "attempts"), 2),
            ((*case, "name"), "other::test"),
            ((*case, "expected_hex"), "00"),
            ((*case, "expected_panic"), False),
            ((*case, "attempts"), None),
            ((*case, "status"), "skipped"),
            ((*case, "id"), "0000000000000002"),
            ((*proc, "stderr"), "panicked at src/lib.rt:37:9:\ninvalid bogus\n"),
            ((*proc, "stderr_bytes"), 0),
            ((*proc, "stderr_truncated"), True),
            ((*proc, "deadline_exhausted"), False),
            ((*proc, "stderr_budget_omitted_bytes"), 0),
            ((*proc, "code"), 132),
            ((*proc, "kind"), "exit"),
            ((*proc, "code"), 5),
            ((*proc, "location"), {"file": "", "line": "x"}),
            ((*proc, "location"), {"file": "other.rt", "line": 37, "column": 9}),
            ((*proc, "duration_us"), -1),
            ((*proc, "route"), "io"),
            ((*proc, "outcome"), "unknown"),
        ):
            with self.subTest(field=field, value=value):
                changed = copy.deepcopy(original)
                parent = changed
                for key in field[:-1]:
                    parent = parent[key]
                parent[field[-1]] = value
                self.merge(self.results[0], self.save("edited", changed), code=3)

    def test_omitted_stderr_cannot_stand_in_for_a_panic_message(self):
        self.write("panic panics 746f74616c")
        self.partition([0])
        doc = json.loads(self.results[0].read_bytes())
        proc = doc["tests"][0]["attempts"][0]["processes"][0]
        size = proc["stderr_bytes"]
        proc.update(stderr_budget_omitted_bytes=size, stderr_truncated=True)
        report = self.merge(self.save("hidden", doc), code=3)
        self.assertIn("omission marker", report["problem"]["message"])
        proc["stderr"] = f"[... run-wide log budget omitted {size} captured bytes ...]"
        report = self.merge(self.save("omitted", doc), code=3)
        self.assertIn("incomplete_message", report["problem"]["message"])

    def test_plan_and_output_paths_are_distinct(self):
        self.write("one")
        self.partition([0])
        for target in (self.plan, self.results[0]):
            before = target.read_bytes()
            result = subprocess.run(
                [self.cli, "merge", "--plan", self.plan, *self.results, "--json", target],
                capture_output=True,
                cwd=self.root,
                env=self.env,
                timeout=5,
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(target.read_bytes(), before)

    def test_compact_failure_index_is_opt_in_and_published_last(self):
        self.write("fail", "io", "skip ignored", "flaky")
        self.partition([1, 1], "--retries", "1", "--fail-flaky")
        state = self.root / "for rerun"
        options = ["--plan", self.plan, "--state", state]
        result = self.invoke(*options, *self.results, source=[], command="merge", code=1)
        self.assertIsNone(result["problem"])
        self.assertIn("--from", self.trace)
        original = state.read_bytes()
        self.assertEqual(
            [t["name"] for t in json.loads(original)["failures"]], ["sample::fail", "sample::flaky"]
        )
        self.assertNotIn(b"processes", original)
        self.invoke(*options, self.results[0], source=[], command="merge", code=3)
        self.assertEqual(state.read_bytes(), original)
        rerun = self.invoke("--from", state, "--no-state", command="rerun", code=1)
        self.assertEqual([t["name"] for t in rerun["tests"]], ["sample::fail", "sample::flaky"])
        self.assertFalse(self.state.exists())

    def test_malformed_files_and_unfinished_runs(self):
        self.write("one")
        self.partition([0])
        bad = self.root / "bad"
        bad.write_bytes(b'{"schema_version":1,"schema_version":1}')
        self.assertIn("duplicate JSON", self.merge(bad, code=3)["problem"]["message"])
        bad.write_bytes(b"\xff")
        self.merge(bad, code=3)
        bad.unlink()
        os.mkfifo(bad)
        self.merge(bad, code=3)
        partial = json.loads(self.results[0].read_bytes())
        partial["exit_code"] = 143
        self.merge(self.save("partial", partial), code=3)


if __name__ == "__main__":
    unittest.main()
