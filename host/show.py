"""Read saved results without an engine, a Bazel checkout or access to the worker."""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter

from common import COUNTERS, VERSION, decode_json, matches_summary, regular_input, safe_text

COMMANDS = {"run", "rerun", "list", "targets", "verify", "merge"}
EXIT_CODES = {0, 1, 2, 3, 4, 5, 6, 129, 130, 143}
STATUSES = (set(COUNTERS) - {"errors"}) | {"error", "listed"}


def arguments(parser):
    parser.description = "Read a saved report. Return its recorded exit code, even when filtered."
    parser.add_argument("report", metavar="REPORT", help="version 1 JSON report, '-' for stdin")
    parser.add_argument("-k", "--filter", metavar="TEXT", help="match a test name or suite substring")
    parser.add_argument("--all", action="store_true", help="include passing and ignored cases")
    parser.add_argument("--show-output", action="store_true", help="show captured output for displayed cases")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"rattle-report {VERSION}")
    arguments(parser)
    return display(parser.parse_args())


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _line(text):
    """Keep labels and paths on one line, even in a redirected terminal."""
    return safe_text(text).replace("\n", r"\n").replace("\t", r"\t")


def _number(n, unit):
    _require(type(n) is int and n >= 0, f"invalid {unit} count")
    return f"{n} {unit}" if n == 1 else f"{n} {unit}s"


def _check_success(report):
    command = report["command"]
    build, audit = report["build"], report.get("audit")
    if command == "targets":
        rows = build["inspections"]
        _require(
            build["status"] == "inspected"
            and rows
            and all(r["status"] == "eligible" for r in rows)
            and [r["label"] for r in rows] == build["targets"],
            "incomplete target inspection",
        )
    elif command == "verify" and audit is not None:
        _require(build is None and audit["status"] == "checked", "missing proof record")
        for key in ("checked_items", "modules", "declarations"):
            _require(type(audit[key]) is int and audit[key] > 0, "empty proof record")
    elif command == "verify" or build is not None:
        if build["status"] == "empty" and command in ("list", "run", "rerun"):
            _require(report["settings"].get("allow_empty") is True and not report["tests"], "empty build")
        else:
            _require(build["status"] == "built" and build["targets"], "incomplete build")
            theorems = build.get("theorem_targets", {})
            checks = build.get("theorem_checks", [])
            _require(
                set(theorems) <= set(build["targets"])
                and [c["target"] for c in checks] == sorted(theorems)
                and all(c["crate"] == theorems[c["target"]] for c in checks),
                "incomplete theorem checks",
            )


def _check_merge(report):
    shards = report["merge"]["shards"]
    _require(
        shards and report["build"] is None and len(report["tests"]) == report["summary"]["matched"],
        "incomplete merged report",
    )
    sizes = Counter(int(test["id"], 16) % len(shards) for test in report["tests"])
    for index, shard in enumerate(shards):
        _require(
            shard["index"] == index and shard["selected"] == sizes[index],
            "inconsistent shard counts",
        )
    _require(max(s["exit_code"] for s in shards) == report["exit_code"], "inconsistent merged status")


def _check_pass(test):
    attempts = test["attempts"]
    _require(
        attempts
        and (len(attempts) == 1) == (test["status"] == "passed")
        and test["outcome"] == attempts[-1]["outcome"] == "passed",
        "incomplete passing result",
    )
    # These are the protocol's Linux status values, independent of the
    # viewing host. Only the Rattle engine replays a panic witness.
    processes = attempts[-1]["processes"]
    expected = ("signal", 4) if test["expected_panic"] else ("exit", 50)
    if len(processes) == 2:
        first = processes[0]
        _require(
            (first["route"], first["kind"], first["code"], first["outcome"])
            == ("plain", "exit", 52, "dispatch_io"),
            "inconsistent I/O dispatch",
        )
    final = processes[-1]
    _require(
        1 <= len(processes) <= 2
        and final["route"] == ("io" if len(processes) == 2 else "plain")
        and final["outcome"] == "passed"
        and (final["kind"], final["code"]) == expected,
        "process status contradicts a pass",
    )


def _check(report):
    # Check the fields we display. Replaying worker evidence belongs to merge.
    _require(type(report["schema_version"]) is int and report["schema_version"] == 1, "expected schema 1")
    command = report["command"]
    code = report["exit_code"]
    _require(command in COMMANDS and type(code) is int and code in EXIT_CODES, "invalid command or exit code")
    _require(isinstance(report["tool_version"], str) and report["tool_version"], "missing tool version")
    _require(type(report["duration_ms"]) in (int, float) and report["duration_ms"] >= 0, "invalid duration")
    problem = report["problem"]
    tests = report["tests"]
    totals = report["summary"]
    settings = report["settings"]
    strict = settings["fail_flaky"]
    index, size = settings["shard_index"], settings["shard_count"]
    _require(type(index) is int and type(size) is int and 0 <= index < size, "invalid shard settings")
    _require(isinstance(tests, list) and type(strict) is bool, "invalid tests or settings")
    _require(isinstance(report["warnings"], list), "invalid warnings")
    _require(problem is None or isinstance(problem, dict) and problem, "invalid problem")
    _require(command == "verify" or "audit" not in report, "unexpected proof record")
    _require(command == "merge" or "merge" not in report, "unexpected merge record")
    _require(command not in ("targets", "verify") or not tests, "unexpected test results")
    if report["build"] is not None:
        _require(isinstance(report["build"]["targets"], list), "invalid target list")
    for key in ("matched", "selected", "discovered", "attempts", *COUNTERS):
        _require(type(totals[key]) is int and totals[key] >= 0, f"invalid {key} count")
    _require(totals["discovered"] >= totals["matched"] >= totals["selected"] >= len(tests), "bad selection")
    _require(problem is not None or totals["selected"] == len(tests), "incomplete test list")
    counts = Counter()
    seen = set()
    for test in tests:
        key = test["suite"], test["id"]
        _require(key not in seen and re.fullmatch("[0-9a-f]{16}", key[1]), "invalid or duplicate test ID")
        _require(int(key[1], 16) % size == index, "test recorded in wrong shard")
        seen.add(key)
        _require(isinstance(key[0], str) and isinstance(test["name"], str) and test["name"], "invalid name")
        _require(type(test["expected_panic"]) is bool, "invalid expected panic flag")
        _require(isinstance(test["attempts"], list), "invalid attempts")
        status = test["status"]
        _require(status in STATUSES, "unknown status")
        _require((status == "listed") == (command == "list"), "unexpected listing")
        attempts = test["attempts"]
        if status in ("passed", "flaky"):
            _check_pass(test)
        elif status in ("ignored", "listed", "skipped"):
            _require(not attempts, "unexpected execution evidence")
        counts["errors" if status == "error" else status] += 1
        counts["attempts"] += len(attempts)
    _require(all(counts[k] == totals[k] for k in (*COUNTERS, "attempts")), "summary differs from test rows")
    if code == 0:
        _require(problem is None, "exit 0 contradicts a recorded problem")
        _check_success(report)
    if problem is None and command not in ("verify", "targets"):
        if command == "merge":
            _check_merge(report)
        _require(
            matches_summary(
                code,
                counts,
                totals["matched"],
                fail_flaky=strict,
                allow_empty=report["settings"].get("allow_empty") is True,
            ),
            "exit code contradicts the summary",
        )
    return counts


def _case(test, verbose):
    state = test["status"]
    reason = test["outcome"]
    label = f"{state:>9}  {_line(test['name'])}"
    if state == "passed" and test["expected_panic"]:
        label += "  expected panic"
    elif reason and reason != state and state != "flaky":
        label += f"  {_line(reason)}"
    if len(test["attempts"]) > 1:
        label += f"  ({len(test['attempts'])} attempts)"
    # A signal number belongs to the Linux producer, even on macOS or Windows.
    if state != "passed" and test["attempts"] and test["attempts"][-1]["processes"]:
        proc = test["attempts"][-1]["processes"][-1]
        if proc["kind"] == "signal":
            label += f"  signal {proc['code']}"
        if point := proc.get("location"):
            label += f"  {_line(point['file'])}:{point['line']}:{point['column']}"
    yield _line(label)
    if verbose:
        for attempt in test["attempts"]:
            for proc in attempt["processes"]:
                for channel in ("stdout", "stderr"):
                    if proc[channel] or proc[channel + "_truncated"]:
                        suffix = ", truncated" if proc[channel + "_truncated"] else ""
                        yield _line(f"    [attempt {attempt['number']}, {proc['route']}, {channel}{suffix}]")
                        yield proc[channel].rstrip("\n")


def _lines(report, args, counts):
    build = report["build"] or {}
    for warning in report["warnings"]:
        yield "warning: " + _line(warning)
    if problem := report["problem"]:
        yield f"{_line(problem['kind'])}: {_line(problem['message'])}"
        if problem["target"]:
            yield "  " + _line(problem["target"])
        if problem["log"]:
            yield problem["log"].rstrip("\n")
    if audit := report.get("audit"):
        yield _line(f"AnTT  {audit['status']}  {audit['project']}")
        if audit["status"] == "checked":
            _require(audit["kernels"] == ["new", "proved"], "incomplete kernel list")
            yield f"  new + proved  {_number(audit['modules'], 'module')}, {_number(audit['checked_items'], 'item')}"
            for name, digest in audit["statements"].items():
                _require(re.fullmatch("[0-9a-f]{64}", digest), "invalid statement digest")
                yield f"  {_line(name)}  {digest}"
    if build:
        yield f"Bazel  {_line(build['status'])}  {_number(len(build['targets']), 'target')}"
        if args.all and report["command"] == "verify":
            for label in build["targets"]:
                yield "  " + _line(label)
        for item in build.get("inspections", []):
            if args.all or item["status"] == "blocked":
                yield _line(f"  {item['status']}  {item['label']}  {item.get('reason', '')}").rstrip()
    if merged := report.get("merge"):
        yield "Merged  " + _number(len(merged["shards"]), "shard")
        for shard in merged["shards"]:
            if args.all or shard["exit_code"]:
                yield _line(
                    f"  shard {shard['index']}  {shard['selected']} selected  exit {shard['exit_code']}"
                )
    previous = None
    shown = 0
    for test in report["tests"]:
        if args.filter is not None:
            if args.filter not in test["name"] and args.filter not in test["suite"]:
                continue
        elif not args.all and test["status"] in ("passed", "ignored"):
            continue
        if test["suite"] != previous:
            previous = test["suite"]
            yield _line(previous)
        yield from _case(test, args.show_output)
        shown += 1
    if args.filter is not None:
        yield f"{_number(shown, 'matching row')}. Totals cover the whole report."
    if report["tests"]:
        yield ", ".join(f"{counts[k]} {k}" for k in ("listed", *COUNTERS) if counts[k])


def display(args):
    # A Windows pipe or an ASCII-only terminal can have a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        if args.report == "-":
            raw = sys.stdin.buffer.read()
        else:
            with regular_input(args.report) as stream:
                raw = stream.read()
        report = decode_json(raw)
        del raw
        counts = _check(report)
        # Render before emitting the heading so broken records never print a success banner.
        lines = [safe_text(line) for line in _lines(report, args, counts)]
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError) as exc:
        print(safe_text(f"rattle-test: cannot read report {args.report}: {exc}"), file=sys.stderr)
        return 3
    try:
        print(
            f"Recorded {report['command']}  rattle-test {_line(report['tool_version'])}"
            f"  exit {report['exit_code']}  {report['duration_ms']} ms"
        )
        for line in lines:
            print(line)
        sys.stdout.flush()
    except OSError:
        return 3
    return report["exit_code"]
