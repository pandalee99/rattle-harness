#!/usr/bin/env python3
"""Build a real downstream Rattle module and check the Bazel/JUnit contract."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SHARDED = "7 payments' snapshot"
WALLET = ["wallet::reads_fixture", "wallet::returns_zero", "wallet::rejects_duplicate"]
IGNORED = "wallet::expensive_check"
HEADERS = [
    "headers::tests::writes_it_all",
    "headers::tests::needs_an_open_file",
    "headers::tests::prints_beside_them",
]


def setup(temp, rattle):
    project = temp / "consumer"
    (project / "src").mkdir(parents=True)
    (temp / "rattle").mkdir()
    (temp / "rattle/rattle").symlink_to(rattle, target_is_directory=True)
    (temp / "harness").symlink_to(ROOT, target_is_directory=True)
    # Reuse the root's toolchain pins. The harness is a dependency of this app.
    module = (ROOT / "MODULE.bazel").read_text(encoding="utf-8")
    module = module.replace('name = "rattle_harness"', 'name = "consumer"', 1)
    module += """
bazel_dep(name = "rattle_harness")
local_path_override(module_name = "rattle_harness", path = "../harness")
"""
    (project / "MODULE.bazel").write_text(module, encoding="utf-8")
    for name in (".bazelrc", ".bazelversion"):
        shutil.copyfile(ROOT / name, project / name)
    shutil.copyfile(ROOT / "bazel/downstream.BUILD.bazel", project / "BUILD.bazel")
    shutil.copyfile(ROOT / "bazel/downstream.rt", project / "src/lib.rt")
    (project / "balance fixture.txt").write_bytes(b"175\n")
    return project


def check_analysis(project, bazel):
    bazel("build", "--nobuild", "//...", "@rattle_harness//:rattle-test")
    validations = bazel(
        "cquery",
        "--nobuild",
        "set(//:reused @rattle_harness//:rattle-test)",
        "--output=starlark",
        '--starlark:expr=target.label.name + " " + " ".join([f.basename for f in '
        'providers(target)["OutputGroupInfo"]._validation.to_list()])',
        stdout=subprocess.PIPE,
    )
    groups = {name: set(files) for name, *files in map(str.split, validations.stdout.splitlines())}
    for target in ("rattle-test", "reused"):
        required = {
            "rattle_core.tests.theorem",
            "catalog.tests.theorem",
            "policy.tests.theorem",
        }
        if target == "reused":
            required.update(
                {
                    "wallet.tests.theorem",
                    "original_v1_harness.tests.theorem",
                    "original_v1_io_harness.tests.theorem",
                }
            )
        missing = required - groups.get(target, set())
        if missing:
            raise AssertionError(f"{target} dropped validations {sorted(missing)}")

    # Isolate the deliberately invalid targets from every real build and test.
    with TemporaryDirectory(prefix="rejected-", dir=project) as directory:
        package = Path(directory)
        shutil.copyfile(ROOT / "bazel/rejected.BUILD.bazel", package / "BUILD.bazel")
        for name, reason in {
            "mismatch": "does not run",
            "omitted": "does not request a complete proof",
            "partial": "does not request a complete proof",
            "deferred": "must check its proofs on build",
            "logical": "declares additional axioms",
            "conditional": "foreign image or conditional verdict",
        }.items():
            bad = bazel(
                "build",
                "--nobuild",
                f"//{package.name}:{name}",
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            if bad.returncode == 0 or reason not in bad.stdout:
                raise AssertionError(f"{name} expected '{reason}'\n{bad.stdout}")


def check_xml(project, target, shards, passed, skipped=(), *, phase="default"):
    files = sorted((project / "bazel-testlogs" / target).rglob("test.xml"))
    if len(files) != shards:
        raise AssertionError(f"{target} expected {shards} reports, got {files}")
    actual = Counter()
    for index, path in enumerate(files):
        if os.environ.get("RATTLE_EVIDENCE"):
            results = Path(os.environ["RATTLE_EVIDENCE"]) / "downstream" / phase
            results.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, results / f"{target}-{index}.xml")
        for case in ET.parse(path).findall("./testsuite/testcase"):
            if case.get("classname") != "//:" + target:
                raise AssertionError(f"{path} unexpected suite {case.attrib}")
            if case.find("failure") is not None or case.find("error") is not None:
                raise AssertionError(f"{path} unexpected failure {case.attrib}")
            actual[case.get("name"), case.find("skipped") is not None] += 1
    expected = Counter((name, False) for name in passed)
    expected.update((name, True) for name in skipped)
    if actual != expected:
        raise AssertionError(f"{target} missing {expected - actual}, unexpected {actual - expected}")


def exercise(temp, args):
    project = setup(temp, args.rattle.resolve(strict=True))
    startup = [
        args.bazel,
        "--batch",
        "--nosystem_rc",
        "--nohome_rc",
        f"--output_base={temp / 'output'}",
    ]
    options = ["--define=checked=off", "--run_validations", f"--jobs={args.jobs}"]
    if args.distdir:
        options.append(f"--distdir={args.distdir.resolve(strict=True)}")
    if args.disk_cache:
        options.append(f"--disk_cache={args.disk_cache.resolve()}")

    def bazel(action, *arguments, check=True, **kwargs):
        return subprocess.run(
            [*startup, action, *options, *arguments],
            cwd=project,
            text=True,
            check=check,
            **kwargs,
        )

    check_analysis(project, bazel)
    bazel("test", "--nocache_test_results", "//...")
    check_xml(project, SHARDED, 3, WALLET, [IGNORED])
    check_xml(project, "reused", 1, WALLET, [IGNORED])
    check_xml(project, "upstream", 1, HEADERS)

    # The two empty shards still have to acknowledge sharding and write XML.
    bazel(
        "test",
        "--nocache_test_results",
        "--test_filter=*::reads_fixture",
        "//:" + SHARDED,
    )
    check_xml(project, SHARDED, 3, ["wallet::reads_fixture"], phase="filter")
    bazel("test", "--nocache_test_results", "--test_arg=--ignored", "//:reused")
    check_xml(project, "reused", 1, [IGNORED], phase="ignored")
    bazel(
        "test",
        "--nocache_test_results",
        "--test_sharding_strategy=disabled",
        "--test_arg=--replay-case",
        "--test_arg=wallet::returns_zero",
        "//:replay",
    )
    check_xml(project, "replay", 1, ["wallet::returns_zero"], phase="replay")

    # Exercise an actual nested CLI discovery, including the label with
    # spaces. Keep queries and builds in the isolated consumer output base.
    client = project / "client"
    client.write_text(
        "#!/bin/sh\nset -eu\nverb=$1\nshift\n"
        + 'if [ "$verb" != query ]; then set -- "$@" '
        + shlex.join(options)
        + "\nfi\n"
        + "exec "
        + shlex.join(startup)
        + ' "$verb" "$@"\n'
    )
    client.chmod(0o755)
    # In --batch mode Bazel holds the output-base lock until the program
    # exits. Materialize the launcher first so its nested query and build
    # can acquire that same lock. Server mode can use bazel run directly.
    launcher = temp / "list.sh"
    bazel(
        "run",
        f"--script_path={launcher}",
        "@rattle_harness//:rattle-test",
        "--",
        "list",
        "//:" + SHARDED,
        "--json",
        "-",
        "--bazel",
        str(client),
        "--build-timeout",
        "120",
    )
    result = subprocess.run(
        [str(launcher)],
        cwd=project,
        text=True,
        check=True,
        stdout=subprocess.PIPE,
    )
    listing = json.loads(result.stdout)
    if (
        listing["summary"]["attempts"] != 0
        or listing["build"]["targets"] != ["//:" + SHARDED]
        or sorted(t["name"] for t in listing["tests"]) != sorted(WALLET + [IGNORED])
    ):
        raise AssertionError(f"downstream catalog mismatch: {listing}")
    if os.environ.get("RATTLE_EVIDENCE"):
        (Path(os.environ["RATTLE_EVIDENCE"]) / "downstream" / "list.json").write_text(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rattle",
        type=Path,
        default=Path(os.environ.get("RATTLE_SOURCE", ROOT.parent / "rattle")) / "rattle",
        help="upstream Bazel module containing build/rattle",
    )
    parser.add_argument("--bazel", default=os.environ.get("BAZEL", "bazel"))
    parser.add_argument("--distdir", type=Path, help="optional Bazel archive directory")
    parser.add_argument("--disk-cache", type=Path, help="optional trusted Bazel action cache")
    parser.add_argument("--jobs", type=int, default=12, help="maximum simultaneous Bazel actions")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="rattle-bazel-") as directory:
        exercise(Path(directory), args)
    print("Downstream Bazel bindings, shards, filters, ignored cases and JUnit verified.")


if __name__ == "__main__":
    main()
