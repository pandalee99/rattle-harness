"""Command line, Bazel environment and the lifecycle of a single run."""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import time
from pathlib import Path

import reports
import show
from common import VERSION, Interrupt, Problem, Suite, check_file, check_processor, usage


# Units at the operating-system boundary are always integers.
def seconds(value, *, minimum=1, maximum=86_400_000):
    from decimal import ROUND_CEILING, Decimal, DecimalException, localcontext

    try:
        # Replaying a 2.007 second deadline must not turn it into 2008 ms.
        # Keep every typed digit until rounding up at the system-call boundary.
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
            raise ValueError
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, len(value))
            ctx.rounding = ROUND_CEILING
            amount = Decimal(value)
            ms = amount.scaleb(3)
            if amount < 0 or not minimum <= ms <= maximum:
                raise ValueError
            return int(ms.to_integral_value())
    except (ValueError, DecimalException, OverflowError) as exc:
        raise argparse.ArgumentTypeError(f"expected {minimum / 1000:g}..{maximum / 1000:g} seconds") from exc


def integer(low, high):
    def parse(text):
        if re.fullmatch(r"[0-9]{1,20}", text) and low <= int(text) <= high:
            return int(text)
        raise argparse.ArgumentTypeError(f"expected an integer in {low}..{high}")

    return parse


def partition(text):
    if re.fullmatch(r"[0-9]{1,10}/[1-9][0-9]{0,9}", text):
        i, n = map(int, text.split("/"))
        if i < n:
            return i, n
    raise usage("expected a zero-based shard INDEX/COUNT, for example 0/4")


def default_jobs():
    cpus = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        try:
            cpus = len(os.sched_getaffinity(0))
        except OSError:
            pass
    # Container images often expose all host CPUs while limiting CPU time.
    root = Path("/sys/fs/cgroup")
    try:
        if (root / "cpu.max").is_file():
            quota, period = (root / "cpu.max").read_text().split()
        else:
            quota = (root / "cpu/cpu.cfs_quota_us").read_text()
            period = (root / "cpu/cpu.cfs_period_us").read_text()
        if int(quota) > 0 and int(period) > 0:
            cpus = min(cpus, math.ceil(int(quota) / int(period)))
    except (OSError, ValueError):
        pass
    return max(1, min(cpus, 8))


def make_parser():
    parser = argparse.ArgumentParser(
        prog="rattle-test",
        description="Run and verify Rattle tests. With no command, run the current Bazel project.",
        epilog="Try 'rattle-test list //...' or 'rattle-test run --help'.",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"rattle-test {VERSION}")
    commands = parser.add_subparsers(title="commands", dest="command", required=True)
    for name, summary in [
        ("run", "build, verify and run tests"),
        ("targets", "inspect configured Bazel test targets without building or proving them"),
        ("list", "discover and list tests without starting them"),
        ("rerun", "rerun previous failures, including previously selected ignored tests"),
        ("verify", "check Rattle targets and AnTT proof libraries without executing tests"),
    ]:
        p = commands.add_parser(
            name, help=summary, description=summary[:1].upper() + summary[1:], allow_abbrev=False
        )
        target_help = "Bazel label or pattern (default //...)"
        if name == "verify":
            target_help += ". Name a library, binary or theorem_test explicitly to check it."
        p.add_argument("targets", nargs="*", metavar="LABEL", help=target_help)
        if name in ("targets", "verify"):
            p.add_argument(
                "--theorems",
                action="store_true",
                help="select only upstream theorem_test rules, including manual ones in the pattern",
            )
        if name == "verify":
            p.add_argument(
                "--antt",
                type=Path,
                metavar="DIR",
                help="check this standalone AnTT project's src/ with both kernels",
            )
            evidence = p.add_mutually_exclusive_group()
            evidence.add_argument(
                "--show",
                action="append",
                default=[],
                metavar="NAME",
                help="require this qualified AnTT definition and report its statement hash (repeatable)",
            )
            evidence.add_argument(
                "--expect",
                type=Path,
                metavar="FILE",
                help="require statements, dependency hashes and extensions from a reviewed AnTT report",
            )
        elif name != "targets":
            p.add_argument(
                "--suite",
                action="append",
                nargs=4,
                metavar=("LABEL", "LIST", "PLAIN", "IO"),
                help="consume existing upstream artifacts, without a build (repeatable)",
            )
            select = p.add_argument_group(
                "selection", "Repeat a selector for OR. Different selectors intersect."
            )
            for flag, help_text in [
                ("filter", "substring of the full name"),
                ("exact", "full crate::module::test name"),
                ("glob", "whole name, * and ? wildcards"),
                ("module", "crate-qualified module and descendants"),
                ("exclude", "omit a substring"),
                ("exclude-module", "omit a module and descendants"),
            ]:
                aliases = ["-k"] if flag == "filter" else []
                select.add_argument(
                    *aliases, "--" + flag, action="append", default=[], metavar="TEXT", help=help_text
                )
            select.add_argument(
                "--kind", choices=["ordinary", "panic", "ignored"], action="append", default=[]
            )
            group = select.add_mutually_exclusive_group()
            group.add_argument("--include-ignored", action="store_true", help="also run ignored tests")
            group.add_argument("--ignored", action="store_true", help="only ignored tests")
            select.add_argument("--shard", metavar="INDEX/COUNT", help="stable zero-based ItemId partition")
            select.add_argument(
                "--seed", type=integer(0, 2**64 - 1), help="shuffle deterministically with this seed"
            )
            select.add_argument(
                "--allow-empty", action="store_true", help="permit a global selection of zero tests"
            )
        if name in ("run", "rerun"):
            exe = p.add_argument_group("execution")
            if name == "run":
                exe.add_argument(
                    "--replay-case",
                    metavar="NAME",
                    help="isolate one exact test in one suite, with one job and no state update",
                )
            exe.add_argument(
                "-j",
                "--jobs",
                type=integer(1, 256),
                default=default_jobs(),
                help="parallel tests (default up to 8)",
            )
            exe.add_argument(
                "--timeout",
                type=seconds,
                metavar="SEC",
                help="per attempt, including IO dispatch (default 60)",
            )
            exe.add_argument(
                "--grace",
                type=lambda s: seconds(s, minimum=0, maximum=10_000),
                default=200,
                metavar="SEC",
                help="TERM to KILL delay (default 0.2)",
            )
            exe.add_argument(
                "--memory-mib",
                type=integer(0, 1_048_576),
                default=0,
                help="per-process virtual memory cap, 0 inherits the OS limit",
            )
            exe.add_argument(
                "--output-limit",
                type=integer(1, 16_777_216),
                default=65536,
                metavar="BYTES",
                help="per stream per process (default 65536)",
            )
            exe.add_argument(
                "--retries", type=integer(0, 100), default=0, help="extra attempts after failure"
            )
            exe.add_argument(
                "--fail-fast", "-x", action="store_true", help="stop scheduling after the first final failure"
            )
            exe.add_argument("--fail-flaky", action="store_true", help="a pass after retry fails CI")
            exe.add_argument(
                "--show-output", action="store_true", help="also display output from passing tests"
            )
            exe.add_argument(
                "--state", type=Path, help="failure index file (default .rattle-test/last-failed.json)"
            )
            exe.add_argument("--no-state", action="store_true", help="do not update the failure index")
            if name == "rerun":
                exe.add_argument("--from", dest="previous", type=Path, help="JSON report or failure index")
        p.add_argument(
            "--bazel", default=os.environ.get("BAZEL", "bazel"), help="Bazel or Bazelisk executable"
        )
        p.add_argument(
            "--build-timeout",
            metavar="SEC",
            type=seconds,
            default=1_800_000,
            help="deadline for each build or proof tool invocation (default 1800)",
        )
        p.add_argument("--json", type=Path, metavar="PATH", help="versioned JSON, '-' for stdout")
        p.add_argument("--junit", type=Path, metavar="PATH", help="JUnit XML report")
        output = p.add_mutually_exclusive_group()
        output.add_argument("-q", "--quiet", action="store_true", help="only failures and summary")
        output.add_argument(
            "-v", "--verbose", action="store_true", help="also show commands and process launches"
        )
    merge = commands.add_parser(
        "merge",
        help="check all shards against an unsharded list and combine their reports",
        description="Recheck recorded outcomes and require every planned case exactly once.",
        allow_abbrev=False,
    )
    merge.add_argument("--plan", type=Path, required=True, help="JSON from an unsharded rattle-test list")
    merge.add_argument("inputs", type=Path, nargs="+", metavar="REPORT", help="one run JSON per shard")
    merge.add_argument("--json", type=Path, metavar="PATH", help="combined JSON, '-' for stdout")
    merge.add_argument("--junit", type=Path, metavar="PATH", help="combined JUnit XML")
    merge.add_argument("--state", type=Path, metavar="PATH", help="write a compact failure index for rerun")
    merge.add_argument("-q", "--quiet", action="store_true", help="hide per-shard progress")
    merge.set_defaults(build_timeout=1_800_000)
    show.arguments(commands.add_parser("show", help="read a saved JSON report", allow_abbrev=False))
    return parser


def parse(argv):
    if not argv or argv[0] not in {
        "run",
        "targets",
        "list",
        "rerun",
        "verify",
        "merge",
        "show",
        "--version",
        "--help",
        "-h",
    }:
        argv = ["run", *argv]
    args = make_parser().parse_args(argv)
    if args.command == "show":
        return args
    args.static = bool(getattr(args, "suite", None))
    args.xml_env = os.environ.get("XML_OUTPUT_FILE")
    args.bazel_test = bool(os.environ.get("TEST_SRCDIR") and os.environ.get("TEST_TMPDIR"))
    args.state_path = None
    args.previous_ids = None
    args.previous_sources = {}
    args.infer_targets = False
    args.previous_path = None
    args.shard_status = None
    args.index, args.count = 0, 1
    args.selectors = []
    return args


def configure(a):
    if a.static and a.targets:
        raise usage("choose either Bazel labels or --suite inputs")
    if a.junit and str(a.junit) == "-":
        raise usage("--junit needs a file path")
    if a.command == "merge":
        if a.state and str(a.state) == "-":
            raise usage("--state needs a file path")
        a.state_path = a.state
        return
    if a.command == "targets":
        return
    if a.command == "verify":
        if a.antt and (a.targets or a.theorems):
            raise usage("choose Bazel labels or --antt DIR")
        if (a.show or a.expect) and not a.antt:
            raise usage("--show and --expect require --antt DIR")
        return
    replay = getattr(a, "replay_case", None)
    if replay is not None:
        # Bazel appends test_arg to BUILD args. --exact alone would union
        # the requested name with every existing --exact on that target.
        if a.exact and replay not in a.exact:
            raise usage("--replay-case is outside the configured --exact selection")
        a.exact = [replay]
        a.include_ignored = not a.ignored
        a.state, a.no_state, a.jobs = None, True, 1
    bridge = os.environ.get("TESTBRIDGE_TEST_ONLY")
    if bridge:
        a.selectors.append(("bridge", bridge))
    for key in ("filter", "exact", "glob", "module", "exclude", "exclude-module", "kind"):
        a.selectors.extend((key, v) for v in getattr(a, key.replace("-", "_")))
    for key, text in a.selectors:
        if not text or len(text) > 4096 or any(c in text for c in "\t\n\r\0"):
            raise usage(f"invalid {key} selector (expected 1..4096 characters on one line)")
    idx, total = os.environ.get("TEST_SHARD_INDEX"), os.environ.get("TEST_TOTAL_SHARDS")
    if idx is not None or total is not None:
        a.index, a.count = partition(f"{idx}/{total}")
        if a.shard and partition(a.shard) != (a.index, a.count):
            raise usage("--shard conflicts with the Bazel shard")
    elif a.shard:
        a.index, a.count = partition(a.shard)
    if replay is not None and a.count > 1:
        raise usage("--replay-case needs an unsharded run. In Bazel use --test_sharding_strategy=disabled")
    if os.environ.get("TEST_SHARD_STATUS_FILE"):
        a.shard_status = Path(os.environ["TEST_SHARD_STATUS_FILE"])
    # Bazel applies --test_filter to every target, including unrelated ones.
    a.allow_empty = replay is None and (a.allow_empty or bool(bridge and a.bazel_test))
    if a.command == "list":
        return
    if a.state and a.no_state:
        raise usage("--state and --no-state conflict")
    if a.state and str(a.state) == "-":
        raise usage("--state needs a file path")
    suffix = f"-{a.index}-of-{a.count}" if a.count > 1 else ""
    default = Path(".rattle-test") / f"last-failed{suffix}.json"
    if not a.no_state and (a.state or not a.bazel_test):
        a.state_path = a.state or default
    if a.command == "rerun":
        a.previous_path = a.previous or a.state or default
        # The failure identity is an explicit selection. A test marked
        # #[ignore] must never silently disappear from the failure index.
        a.include_ignored = not a.ignored
    if a.memory_mib and a.memory_mib < 512:
        reports.diagnostic(
            "warning: Rattle reserves 256 MiB of table space by default. A low memory cap may abort at startup."
        )


def previous(a):
    if a.previous_path is None:
        return
    a.infer_targets = not a.static and not a.targets
    a.previous_ids = reports.load_failures(
        a.previous_path, infer=a.infer_targets, sources_out=a.previous_sources
    )
    if not a.previous_ids:
        raise Problem("no failed tests in the previous run", 5, "empty")
    if a.infer_targets:
        a.targets = sorted(a.previous_ids)


def static_suites(args):
    suites, seen = [], set()
    for label, manifest, plain, io in args.suite:
        if not label or any(ord(c) < 32 for c in label) or label in seen:
            raise usage("suite labels must be nonempty, unique and single-line")
        seen.add(label)
        suites.append(Suite(label, Path(manifest).absolute(), Path(plain).absolute(), Path(io).absolute()))
    return sorted(suites, key=lambda s: s.label)


def check_paths(args, suites):
    inputs = {p.resolve() for s in suites for p in (s.manifest, s.plain, s.io)}
    if args.previous_path:
        inputs.add(args.previous_path.resolve())
    if getattr(args, "expect", None):
        inputs.add(args.expect.resolve())
    if args.command == "merge":
        inputs.update(path.resolve() for path in [args.plan, *args.inputs])
    paths = [args.json, args.junit, args.shard_status]
    if args.xml_env and Path(args.xml_env) != args.junit:
        paths.append(Path(args.xml_env))
    used = set()
    for path in [*paths, args.state_path]:
        if path is None or (path is args.json and str(path) == "-"):
            continue
        absolute = path.resolve()
        if getattr(args, "antt", None) and (
            absolute.name == "antt-project.json" or absolute.suffix == ".antt"
        ):
            raise usage(f"output path conflicts with AnTT inputs: {path}")
        own_state = (
            path is args.state_path and args.previous_path == path and not getattr(args, "previous", None)
        )
        if (
            absolute in used
            or (absolute in inputs and not own_state)
            or any(absolute in p.parents or p in absolute.parents for p in used)
        ):
            raise usage(f"conflicting output path: {path}")
        try:
            check_file(path)
        except OSError as exc:
            if path is args.state_path and args.command in ("run", "rerun"):
                raise Problem(f"{exc}. Use --no-state or choose a writable --state FILE.") from exc
            raise
        used.add(absolute)
    for suite in suites:
        if any(p.resolve() in used for p in (suite.manifest, suite.plain, suite.io)):
            raise usage(f"output path conflicts with an artifact for {suite.label}")


def main(argv=None):
    args = parse(sys.argv[1:] if argv is None else argv)
    if args.command == "show":
        return show.display(args)
    if sys.version_info < (3, 10) or sys.platform not in ("linux", "darwin"):
        print(
            "rattle-test: use Python 3.10+ on Linux or macOS for 'targets' or x86-64-v3 Linux to run tests. "
            "Read a saved report here with 'rattle-test show REPORT.json'.",
            file=sys.stderr,
        )
        return 3
    started = time.monotonic()
    report = reports.new(args)
    with Interrupt() as interrupt:
        safe_outputs = False
        try:
            configure(args)
            suites = static_suites(args) if args.static else []
            check_paths(args, suites)
            safe_outputs = True
            if args.shard_status:
                args.shard_status.touch()
            previous(args)
            # Configured analysis never launches the engine or a Rattle program.
            if args.command != "targets":
                check_processor(os.environ.get("RT_BAZEL_PROCESSOR", "x86-64-v3"))
            if args.command == "merge":
                import merge

                merge.combine(args, report, interrupt)
            elif getattr(args, "antt", None):
                import audit

                audit.verify(args, report, interrupt)
            elif not args.static:
                import builds

                suites = builds.prepare(args, report, interrupt)
                safe_outputs = False
                check_paths(args, suites)
                safe_outputs = True
            interrupt.check()
            if args.command in ("verify", "targets"):
                report["exit_code"] = 0
            elif args.command != "merge":
                import runner

                runner.execute(args, suites, report, interrupt)
            interrupt.check()
        except Problem as exc:
            reports.problem(report, exc)
        except (OSError, ValueError, RuntimeError) as exc:
            reports.problem(report, Problem(str(exc)))
        report["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        try:
            if safe_outputs:
                # publish checks for cancellation through its last commit.
                # Once committed, a late signal during the terminal summary
                # must not contradict the files we just made visible.
                reports.publish(args, report, interrupt)
        except Problem as exc:
            reports.problem(report, exc)
            return exc.code
        except (OSError, ValueError) as exc:
            reports.diagnostic(f"rattle-test: cannot publish results: {exc}")
            return 3
        return report["exit_code"]
