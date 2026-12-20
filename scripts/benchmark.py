#!/usr/bin/env python3
"""Compare the upstream runner and Rattle Harness on the same proved artifacts.

The upstream script is serial. Each measured invocation includes startup and
process creation, with no Bazel calls inside the timed region. Use --workload
ledger with --real to exercise a million input pairs per case. --stress uses
a separate, explicitly synthetic OS peer so large workloads need no compiler
changes. This script requires Linux, like the compiled tools it measures.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import functools
import hashlib
import json
import os
import platform
import re
import signal
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import builds  # noqa: E402
import cli  # noqa: E402
import common  # noqa: E402
import reports  # noqa: E402

UPSTREAM = Path(os.environ.get("RATTLE_SOURCE", ROOT.parent / "rattle")).resolve()
RUNNER = UPSTREAM / "rattle/bazel/run_tests.sh"
EXE = Path(os.environ.get("RATTLE_TEST", ROOT / "build/rattle-test")).resolve()


def sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for part in iter(lambda: stream.read(1 << 20), b""):
            digest.update(part)
        return digest.hexdigest()


@functools.cache
def observer():
    work = tempfile.TemporaryDirectory(prefix="rattle-measure-")
    atexit.register(work.cleanup)
    program = Path(work.name) / "measure"
    subprocess.run(
        ["cc", "-std=c11", "-O2", "-Wall", "-Wextra", "-o", program, ROOT / "tests/measure.c"],
        check=True,
    )
    return program


def measure(words, *, limit=600):
    """Time fork to wait4 from a small parent, excluding the Python driver's RSS."""
    with (
        tempfile.TemporaryFile() as stdout,
        tempfile.TemporaryFile() as stderr,
        tempfile.TemporaryFile() as usage,
    ):
        with subprocess.Popen(
            [observer(), str(usage.fileno()), *words],
            pass_fds=(usage.fileno(),),
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        ) as child:
            try:
                code = child.wait(timeout=limit)
            except subprocess.TimeoutExpired as exc:
                raise TimeoutError(f"benchmark exceeded {limit} seconds") from exc
            finally:
                if child.returncode is None:
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(child.pid, signal.SIGKILL)
                        child.wait()
        if code:
            raise RuntimeError(f"benchmark observer failed with exit {code}")
        usage.seek(0)
        status, elapsed_ns, user_us, system_us, peak = map(int, usage.read().split())
        metrics = dict(
            wall_s=round(elapsed_ns / 1e9, 6),
            user_s=user_us / 1e6,
            system_s=system_us / 1e6,
            maxrss_kib=peak,
            exit_code=os.waitstatus_to_exitcode(status),
        )
        stdout.seek(0)
        stderr.seek(0)
        return metrics, stdout.read(), stderr.read()


def prepare(labels):
    a = cli.parse(["run", *labels])
    cli.configure(a)
    report = reports.new(a)
    with common.Interrupt() as interrupt:
        suites = builds.prepare(a, report, interrupt)
    return suites, report["build"]["duration_ms"]


def source(package, count, workload, *, start=0):
    if workload == "ledger":
        extra = ', test_deps = ["@rattle//library/std", "//examples/ledger:ledger"]'
        preamble = (ROOT / "tests/debit.rt").read_text(encoding="utf-8")
    else:
        extra = ""
        preamble = (
            "#[total]\npub fn twice(n: u16) -> u32\n    ensures { result ≡ n + n }\n{ n as u32 + n as u32 }\n"
        )
    files = package / "src"
    files.mkdir()
    (package / "proofs").mkdir()
    (package / "proofs/Lib.antt").write_text(
        "pub from Rattle.core.specs.Lemmas.Auto use auto as default_tactic\n"
    )
    (package / "BUILD.bazel").write_text(
        'load("@rattle//bazel:rules.bzl", "rattle_library", "rattle_test")\n'
        f'rattle_library(name = "many"{extra})\n'
        'rattle_test(name = "many_test", crate = ":many", size = "medium")\n'
    )
    with (files / "lib.rt").open("w", encoding="utf-8") as file:
        file.write(preamble)
        for i in range(start, start + count):
            check = f"check_block({i})" if workload == "ledger" else f"assert_eq!(twice({i}), {2 * i})"
            file.write(f"#[test]\nfn check_{i}() {{ {check}; }}\n")
    return f"//{package.name}:many_test"


def native(suites, jobs, record=False):
    args = [arg for suite in suites for arg in suite.direct_args()]
    words = [EXE, "run", *args, "--no-state", "--quiet", "-j", str(jobs)]
    if record:
        words.extend(["--json", "-"])
    return measure(words)


def upstream(suite):
    return measure(["bash", RUNNER, suite.plain, suite.io, suite.manifest, "60"])


def upstream_batch(suites, size):
    """The shell runner handles one suite. Time each call, without charging Python overhead."""
    results = []
    per_suite = size // len(suites)
    for suite in suites:
        metrics, out, err = upstream(suite)
        if metrics["exit_code"] or not out.endswith(f"{per_suite} passed, 0 failed\n".encode()):
            raise AssertionError((suite.label, metrics, out[-1024:], err[-1024:]))
        results.append((metrics, out, err))
    if len(results) == 1:
        return results[0]
    runs, outputs, errors = zip(*results, strict=True)
    combined = {key: round(sum(r[key] for r in runs), 6) for key in ("wall_s", "user_s", "system_s")}
    combined.update(maxrss_kib=max(r["maxrss_kib"] for r in runs), exit_code=0, invocations=runs)
    return combined, b"".join(outputs), b"".join(errors)


def legacy_verdicts(raw):
    statuses = {"ok": "passed", "ignored": "ignored", "FAILED": "failed"}
    out = {}
    for line in raw.decode("utf-8", "replace").splitlines():
        match = re.fullmatch(r"(ok|ignored|FAILED)\s+(\S+?)(?:: .*)?", line)
        if match:
            name = match[2]
            if name in out:
                raise AssertionError(f"duplicate upstream result {name}")
            out[name] = statuses[match[1]]
    return out


def compare():
    """Differential check every outcome, including the intentional failures."""
    suites, cost = prepare(
        [
            "@rattle//tests/runner/...",
            "@rattle//tests/programs/by_hand/scan:scan_test",
            "@rattle//tests/rules:proved_tests",
            "//examples/upstream:beside_main_test",
            "//tests/paths:paths_test",
            "//examples/ledger:ledger_test",
            "//examples/failures:failures_test",
        ]
    )
    if len(suites) != 12:
        raise RuntimeError(f"expected twelve compatibility suites, got {len(suites)}")
    results = []
    for suite in suites:
        old, raw, err = upstream(suite)
        new, data, trace = native([suite], 4, record=True)
        baseline = legacy_verdicts(raw)
        report = json.loads(data)
        observed = {t["name"]: t["status"] for t in report["tests"]}
        expected = 1 if "examples/failures:" in suite.label else 0
        if (
            not baseline
            or baseline != observed
            or len(observed) != report["summary"]["discovered"]
            or old["exit_code"] != expected
            or new["exit_code"] != expected
        ):
            raise AssertionError((suite.label, baseline, observed, old, new, err[-1000:], trace[-1000:]))
        print(f"agreed on {len(observed):4}  {suite.label}", file=sys.stderr)
        results.append(
            dict(
                label=suite.label,
                outcomes=observed,
                original_stdout=raw.decode("utf-8", "replace"),
                harness_outcomes={t["name"]: t["outcome"] for t in report["tests"]},
                original=old,
                harness=new,
                manifest_sha256=sha(suite.manifest),
                plain_sha256=sha(suite.plain),
                io_sha256=sha(suite.io),
            )
        )
    return {"suites": results, "build_ms": cost}


def values(samples):
    return {
        key: statistics.median(sample[key] for sample in samples)
        for key in ("wall_s", "user_s", "system_s", "maxrss_kib")
    }


def run_series(suites, size, jobs, repeat, *, baseline, with_json):
    commands = {}
    if baseline:
        commands["upstream"] = lambda: upstream_batch(suites, size)
    for workers in jobs:
        commands[f"jobs_{workers}"] = lambda count=workers: native(suites, count)
    if with_json:
        commands[f"jobs_{jobs[-1]}_json"] = lambda: native(suites, jobs[-1], record=True)
    samples = {key: [] for key in commands}
    # Rotate the order to spread host interference. Warm-ups are also checked.
    order = list(commands)
    for index in range(repeat + 1):
        for name in order:
            metrics, out, err = commands[name]()
            if metrics["exit_code"]:
                raise AssertionError((name, metrics, out[-1024:], err[-1024:]))
            if name == "upstream":
                observed = legacy_verdicts(out)
                correct = len(observed) == size and set(observed.values()) == {"passed"}
            elif name.endswith("_json"):
                r = json.loads(out)
                correct = (
                    r["summary"]["passed"] == size
                    and r["summary"]["attempts"] == size
                    and [s["label"] for s in r["suites"]] == [s.label for s in suites]
                    and len({t["name"] for t in r["tests"]}) == size
                    and len(r["tests"]) == size
                    and all(t["status"] == "passed" for t in r["tests"])
                )
            else:
                correct = err.splitlines()[-1].startswith(
                    f"{size}/{size} selected · {size} passed · ".encode()
                )
            if not correct:
                raise AssertionError((name, size, out[-1024:], err[-1024:]))
            if index:
                samples[name].append(metrics)
            print(f"{name:16} {index}/{repeat}   {metrics['wall_s']:.3f} s", file=sys.stderr)
        order = order[1:] + order[:1]
    programs = [
        {
            "label": s.label,
            "manifest_sha256": sha(s.manifest),
            "plain_sha256": sha(s.plain),
            "io_sha256": sha(s.io),
        }
        for s in suites
    ]
    return {
        "count": size,
        "samples": samples,
        "medians": {k: values(v) for k, v in samples.items()},
        **(programs[0] if len(programs) == 1 else {"programs": programs}),
    }


def proved(n, a):
    with contextlib.ExitStack() as stack:
        sources = {}
        count = n // a.suites
        for start in range(0, n, count):
            directory = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT, prefix="scale_")))
            label = source(directory, count, a.workload, start=start)
            sources[label] = sha(directory / "src/lib.rt")
        suites, cost = prepare(sorted(sources))
        if (
            len(suites) != a.suites
            or {s.label for s in suites} != sources.keys()
            or any(len(s.manifest.read_bytes().splitlines()) != count for s in suites)
        ):
            raise AssertionError("unexpected size of the compiler-generated catalog")
        return {
            "source": "Rattle, compiled and verified by Bazel",
            "workload": a.workload,
            "checks_per_case": 1024 * 1024 if a.workload == "ledger" else 1,
            "source_sha256": next(iter(sources.values())) if a.suites == 1 else sources,
            "suite_count": a.suites,
            "build_ms": cost,
            **run_series(suites, n, a.jobs, a.repeat, baseline=True, with_json=True),
        }


def synthetic(n, a):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        exe, manifest = root / "peer", root / "catalog"
        subprocess.run(
            [os.environ.get("CC", "cc"), "-std=c11", "-O2", "-o", exe, ROOT / "tests/fixture.c"], check=True
        )
        with manifest.open("w") as file:
            for i in range(n):
                file.write(f"{i:016x} scale::probe_{i}\n")
        suite = common.Suite("synthetic", manifest, exe, exe)
        return {
            "source": "synthetic C peer, not compiler output",
            **run_series([suite], n, a.jobs, a.repeat, baseline=False, with_json=True),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--compare", action="store_true", help="check twelve suites, including eight upstream"
    )
    parser.add_argument(
        "--real", type=cli.integer(1, 65536), metavar="N", help="generate and verify N Rattle tests"
    )
    parser.add_argument(
        "--workload", choices=("tiny", "ledger"), help="for --real, one assertion or 1,048,576 debit checks"
    )
    parser.add_argument(
        "--suites",
        type=cli.integer(1, 256),
        help="divide --real cases evenly across separately proved crates",
    )
    parser.add_argument("--stress", type=cli.integer(1, 1_000_000), metavar="N", help="synthetic OS load")
    parser.add_argument("--jobs", nargs="+", type=cli.integer(1, 256), default=[1, 4, 8])
    parser.add_argument("--repeat", type=cli.integer(1, 100), default=5)
    parser.add_argument("--out", type=Path)
    a = parser.parse_args()
    if a.workload and not a.real:
        parser.error("--workload requires --real N")
    a.workload = a.workload or "tiny"
    if a.suites and (not a.real or a.real % a.suites):
        parser.error("--suites needs a --real count divisible by the number of suites")
    a.suites = a.suites or 1
    if not (a.real or a.stress or a.compare):
        parser.error("choose --compare, --real N or --stress N")
    if not EXE.is_file():
        parser.error("run scripts/build first")
    if a.out:
        a.out = a.out.absolute()
    os.chdir(ROOT)
    report = {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "affinity": len(os.sched_getaffinity(0)),
        "python": platform.python_version(),
        "observer": "tests/measure.c, CLOCK_MONOTONIC and wait4 from a small process",
        "jobs": a.jobs,
        "warmups": 1,
        "repeat": a.repeat,
    }
    if a.compare:
        report["compatibility"] = compare()
    if a.real:
        report["proved"] = proved(a.real, a)
    if a.stress:
        report["stress"] = synthetic(a.stress, a)
    result = json.dumps(report, indent=2) + "\n"
    if a.out:
        a.out.parent.mkdir(exist_ok=True, parents=True)
        a.out.write_text(result)
    else:
        sys.stdout.write(result)


if __name__ == "__main__":
    try:
        main()
    except common.Problem as problem:
        sys.exit(f"{problem.kind}: {problem}\n{problem.log}")
