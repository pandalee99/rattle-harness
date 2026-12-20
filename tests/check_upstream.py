"""Exercise the pinned Rattle workspace in place, including compiler proof targets.

This separate, expensive release check keeps every unsupported label in the
inventory. It requires the mixed scopes to be refused and compares only the
explicit supported cohorts with fresh native Bazel test results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
sys.path.insert(0, str(ROOT / "scripts"))
import builds  # noqa: E402
import materialize  # noqa: E402
from common import decode_json  # noqa: E402

PIN = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
POSTULATES = "//tests/prover/axioms/postulates:postulates_test"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def native_results(stream, labels):
    """Keep only the observations needed for comparison. The raw BEP may include environment data."""
    results, summaries = {}, {}
    for event in builds.build_events(stream):
        if "testResult" in event:
            identity = event["id"]["testResult"]
            name = builds.label(identity["label"])
            result = event["testResult"]
            require(name not in results, f"duplicate native test result for {name}")
            require(result["status"] == "PASSED", f"failed native test {name}")
            require(all(identity[k] == 1 for k in ("shard", "run", "attempt")), f"unplanned retry of {name}")
            require(not result.get("cachedLocally"), f"locally cached test {name}")
            require(not result.get("executionInfo", {}).get("cachedRemotely"), f"remote test cache {name}")
            results[name] = {
                "status": result["status"],
                "configuration": identity["configuration"]["id"],
                "strategy": result.get("executionInfo", {}).get("strategy", ""),
            }
        if "testSummary" in event:
            name = builds.label(event["id"]["testSummary"]["label"])
            summary = event["testSummary"]
            require(name not in summaries, f"duplicate native summary for {name}")
            require(summary["overallStatus"] == "PASSED", f"non-passing summary for {name}")
            require(summary["totalRunCount"] == 1, f"unexpected run count for {name}")
            summaries[name] = event["id"]["testSummary"]["configuration"]["id"]
    require(
        set(labels) == set(summaries) == set(results), "native execution did not cover exactly the cohort"
    )
    for name, config in summaries.items():
        require(results[name]["configuration"] == config, f"inconsistent native configuration for {name}")
    return results


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def reconcile_artifacts(stream, results, checks, suites):
    """Compare actual bytes. Bazel's --nocache_test_results changes the test configuration ID."""
    requested = {(k, "default", k[2:].replace(":", "/") + ".sh"): k for k in results}
    proofs = {c["target"]: c for c in checks}
    programs = {s["label"]: s for s in suites}
    for item, key in materialize.outputs(stream, requested):
        uri = urlsplit(item["uri"])
        require(uri.scheme == "file" and not uri.netloc and uri.path.startswith("/"), f"nonlocal {key}")
        launcher = Path(unquote(uri.path))
        script = launcher.read_bytes()
        require(hashlib.sha256(script).hexdigest() == item["digest"], f"changed launcher for {key}")
        record = results[key]
        record["launcher_sha256"] = item["digest"]
        tree = Path(str(launcher) + ".runfiles") / "_main"
        if key in proofs:
            name = proofs[key]["artifact"]
            require(script == f"#!/bin/sh\ntest -s {name}\n".encode(), f"unexpected theorem launcher {key}")
            artifact = tree / name
            require(artifact.stat().st_size == proofs[key]["bytes"], f"theorem size changed for {key}")
            record["theorem_sha256"] = digest(artifact)
            require(record["theorem_sha256"] == proofs[key]["sha256"], f"theorem changed for {key}")
        elif key in programs:
            match = re.fullmatch(rb'#!/bin/sh\nexec bazel/run_tests.sh (\S+) (\S+) (\S+) "\$@"\n', script)
            require(match is not None, f"unexpected test launcher {key}")
            for field, path in zip(("plain", "io", "manifest"), match.groups(), strict=True):
                field += "_sha256"
                record[field] = digest(tree / path.decode())
                require(record[field] == programs[key][field], f"{field} changed for {key}")
        else:
            require(script == b"#!/bin/sh\n" and key.endswith("_test"), f"unexpected AnTT check {key}")
            cache = tree / (item["name"].removesuffix("_test.sh") + ".checked")
            require(cache.is_dir() and any(cache.iterdir()), f"missing AnTT check output {key}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for reports and logs")
    parser.add_argument("--cli", type=Path, default=os.environ.get("RATTLE_TEST", ROOT / "build/rattle-test"))
    args = parser.parse_args()
    cli = args.cli.absolute()
    out = args.directory.absolute()
    source = Path(os.environ.get("RATTLE_SOURCE", ROOT.parent / "rattle")).resolve()
    bazel = os.environ.get("BAZEL", "bazel")
    # The Rattle module is the workspace root here, not a dependency override.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TEST_", "TESTBRIDGE_", "XML_OUTPUT", "RUNFILES_", "RT_"))
        and k != "RATTLE_SOURCE"
    }
    os.chdir(source / "rattle")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], env=env, text=True).strip()
    require(revision == PIN, f"expected upstream revision {PIN}")
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], env=env, check=True)
    out.mkdir(parents=True)
    reports = out / "reports"
    reports.mkdir()

    def check(name, *words, code=0):
        path = reports / name
        cmd = [cli, *words, "--json", path.with_suffix(".json"), "--junit", path.with_suffix(".xml")]
        with path.with_suffix(".log").open("wb") as log:
            result = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
        require(result.returncode == code, f"{name} returned {result.returncode}, see {path}.log")
        report = decode_json(path.with_suffix(".json").read_bytes())
        require(report["exit_code"] == code and report["command"] == words[0], f"bad report for {name}")
        if code == 6:
            require(report["problem"]["kind"] == "proof_configuration", f"wrong refusal in {name}")
        print(f"{name}  exit {code}", flush=True)
        return report

    def cohort(name, total, count, *flags):
        inventory = check(name, "targets", *flags, "//...", code=6)
        items = inventory["build"]["inspections"]
        selected = [row["label"] for row in items if row["status"] == "eligible"]
        require(len(items) == total and len(selected) == count, f"{name} inventory changed")
        require(len({row["label"] for row in items}) == total, f"duplicate labels in {name}")
        print(f"{name}  {count} eligible, {total - count} explicitly blocked", flush=True)
        return selected

    runtime = cohort("runtime-roots", 77, 8)
    proofs = cohort("theorem-roots", 302, 289, "--theorems")
    check("mixed-runtime", "run", "//...", "--no-state", code=6)
    check("mixed-theorems", "verify", "--theorems", "//...", code=6)
    check("added-axiom", "verify", POSTULATES, code=6)
    query = 'kind("^_checked_test rule$", //...)'
    checked = set(
        subprocess.check_output([bazel, "query", "--output=label", query], text=True, env=env).splitlines()
    )
    require(len(checked) == 92 and POSTULATES in checked, "unexpected AnTT inventory")
    checked.remove(POSTULATES)
    own = subprocess.check_output(
        [bazel, "query", "--output=label", 'kind("^_library rule$", //antt:all)'], text=True, env=env
    ).splitlines()
    require(len(own) == 7, "unexpected foundational AnTT libraries")
    # A cold compiler proof build on a low-concurrency worker can take
    # substantially longer than a developer's normal interactive build.
    long_build = "--build-timeout=7200"
    logic = check("logic", "verify", long_build, *sorted(checked), *sorted(own))
    libraries = {label.removesuffix("_test") for label in checked} | set(own)
    require(set(logic["build"]["antt_libraries"]) == libraries, "AnTT companion resolution changed")
    proved = check("proofs", "verify", long_build, "--theorems", *proofs)
    evidence = proved["build"]["theorem_checks"]
    require([item["target"] for item in evidence] == proofs, "missing library theorem checks")
    require(sum(item["deferred"] for item in evidence) == 285, "deferred proof count changed")
    plan = check("plan", "list", *runtime)
    check("dispatchers", "verify", *runtime)
    run = check("run", "run", *runtime, "--no-state", "-j", "8")
    identities = [(case["suite"], case["id"], case["name"]) for case in plan["tests"]]
    require(len(identities) == 16 and len(set(identities)) == 16, "unexpected case inventory")
    require(identities == [(t["suite"], t["id"], t["name"]) for t in run["tests"]], "case identity drift")
    require(all(case["status"] == "passed" for case in run["tests"]), "unexpected runtime outcomes")

    labels = sorted([*runtime, *proofs, *checked])
    with tempfile.TemporaryDirectory() as temp, (out / "bazel.log").open("wb") as log:
        path = Path(temp) / "build.jsonl"
        subprocess.run(
            [
                bazel,
                "test",
                "--define=checked=off",
                "--run_validations",
                "--nocache_test_results",
                "--runs_per_test=1",
                "--flaky_test_attempts=1",
                "--test_timeout=-1",
                "--output_groups=default,_hidden_top_level_INTERNAL_",
                "--remote_download_outputs=all",
                "--color=no",
                "--curses=no",
                "--test_output=errors",
                "--test_summary=short",
                f"--build_event_json_file={path}",
                *labels,
            ],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
        with path.open("rb") as stream:
            results = native_results(stream, labels)
        with path.open("rb") as stream:
            reconcile_artifacts(stream, results, evidence, run["suites"])
    summary = {
        "upstream": revision,
        "runtime_targets": len(runtime),
        "runtime_cases": len(identities),
        "theorem_targets": len(proofs),
        "theorem_bytes": sum(item["bytes"] for item in evidence),
        "antt_test_targets": len(checked),
        "antt_libraries": len(libraries),
        "native_targets": len(results),
    }
    for name, data in [("comparison", summary), ("native-results", results)]:
        (out / (name + ".json")).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
