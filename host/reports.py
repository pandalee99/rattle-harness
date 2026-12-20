"""Human diagnostics, a versioned run record, JUnit and safe failure indexes."""

from __future__ import annotations

import base64
import collections
import contextlib
import io
import json
import os
import re
import select
import shlex
import signal
import sys
import time
from pathlib import Path

from common import COUNTERS, FAILURES, VERSION, decode_json, regular_input, safe_text, staged_file, usage

EXPLANATIONS = {
    "return_error": "returned Err or a nonzero test value",
    "missing_panic": "returned normally, expected a panic",
    "wrong_message": "panic payload did not contain the required bytes",
    "incomplete_message": "panic message truncated, increase --output-limit to check it",
    "assertion": "assertion failed",
    "panic": "unexpected Rattle panic",
    "trap": "possible stack or heap exhaustion",
    "signal": "process terminated by signal",
    "unexpected_exit": "process exited outside the Rattle test protocol",
    "unknown_id": "neither harness recognizes this test ID",
    "timeout": "exceeded the attempt deadline",
    "infrastructure": "monitor could not execute or clean up the process",
    "cancelled": "run cancelled",
    "fail_fast": "not started after an earlier failure",
    "ignored": "ignored by the test author",
}


def new(a):
    return {
        "schema_version": 1,
        "tool_version": VERSION,
        "command": a.command,
        "exit_code": 3,
        "duration_ms": 0,
        "settings": {"fail_flaky": getattr(a, "fail_flaky", False)},
        "build": None,
        "suites": [],
        "warnings": [],
        "problem": None,
        "tests": [],
        "summary": dict.fromkeys(("discovered", "matched", "selected", "attempts", *COUNTERS), 0),
    }


def _output(stream, chunks, check=None, *, idle=60):
    """Use bounded writes so a stalled pipe cannot swallow a cancellation.

    The CLI is the sole writer to its result pipe. Once poll reports space,
    PIPE_BUF bytes fit without blocking. Leave inherited descriptor flags alone.
    """
    if stream is None:
        raise OSError("output stream is closed")
    try:
        fd = stream.fileno()
    except (AttributeError, io.UnsupportedOperation):
        # Respect callers using redirect_stdout/redirect_stderr with StringIO.
        for text in chunks:
            if check:
                check()
            stream.write(text)
        stream.flush()
        return
    ready = select.poll()
    ready.register(fd, select.POLLOUT)
    stalled = None
    wait_ms = 50 if idle else 0
    for text in chunks:
        data = memoryview(text.encode("utf-8"))
        while data:
            if check:
                check()
            if ready.poll(wait_ms):
                try:
                    sent = os.write(fd, data[: select.PIPE_BUF])
                except BlockingIOError:
                    sent = 0
                if sent:
                    data = data[sent:]
                    # Normal output gets a fresh idle window. For diagnostics
                    # and a cancellation already in progress, give a slow
                    # reader only one grace period after its first stall.
                    if check:
                        stalled = None
                    continue
            if stalled is None:
                stalled = time.monotonic()
            if time.monotonic() - stalled >= idle:
                raise TimeoutError("output pipe stopped accepting data")


_stderr_blocked = False


def diagnostic(text):
    """A blocked or closed human-facing stream must not stall the worker pool."""
    # Give a busy consumer a chance to catch up once. While it stays blocked,
    # probe without waiting, or thousands of progress lines cost minutes.
    global _stderr_blocked
    try:
        _output(sys.stderr, (safe_text(text) + "\n",), idle=0 if _stderr_blocked else 0.05)
    except (OSError, ValueError):
        _stderr_blocked = True
    else:
        _stderr_blocked = False


def listing(text, interrupt):
    _output(sys.stdout, (safe_text(text) + "\n",), interrupt.check)


def warn(report, message):
    if report["command"] == "merge":
        # Keep the aggregate log-budget warning visible in the bounded preview.
        report["warnings"].insert(0, message)
        return
    report["warnings"].append(message)
    diagnostic("warning: " + message)


def problem(report, error):
    report["exit_code"] = error.code
    report["problem"] = {"kind": error.kind, "message": str(error), "log": error.log, "target": error.target}
    if report["build"] and report["build"]["status"] in ("building", "discovering"):
        report["build"]["status"] = "failed"
    for test in report["tests"]:
        if test["status"] in ("pending", "running", "redirect", "retry"):
            if error.kind == "cancelled":
                test.update(status="cancelled", outcome="cancelled")
            else:
                test.update(status="error", outcome="infrastructure")
    for key in COUNTERS:
        status = "error" if key == "errors" else key
        report["summary"][key] = sum(t["status"] == status for t in report["tests"])
    report["summary"]["attempts"] = sum(len(t["attempts"]) for t in report["tests"])
    diagnostic(f"{error.kind}: {error}")
    if error.log:
        diagnostic(error.log)


def execution_flags(a):
    return _replay_flags(vars(a))


def _replay_flags(settings):
    """Use the same per-case options for a live CLI and a checked worker policy."""
    flags = []
    if (seed := settings.get("seed")) is not None:
        flags.extend(["--seed", str(seed)])
    # Parsed arguments and JSON settings both store integer milliseconds.
    timeout = settings.get("timeout_ms", settings.get("timeout"))
    grace = settings.get("grace_ms", settings.get("grace", 200))
    if timeout is not None:
        flags.extend(["--timeout", f"{timeout / 1000:.3f}"])
    for name, default in (("memory_mib", 0), ("output_limit", 65536), ("retries", 0)):
        if settings.get(name, default) != default:
            flags.extend(["--" + name.replace("_", "-"), str(settings[name])])
    if grace != 200:
        flags.extend(["--grace", f"{grace / 1000:.3f}"])
    if settings.get("fail_flaky", False):
        flags.append("--fail-flaky")
    return flags


def reproduce(a, suite, test):
    flags = (
        ["--replay-case", test["name"]]
        if a.bazel_test
        else ["--exact", test["name"], "-j", "1", "--no-state"]
    )
    flags.extend(execution_flags(a))
    if test["ignored"]:
        flags.append("--ignored" if a.ignored else "--include-ignored")
    if a.bazel_test:
        return shlex.join(
            [
                a.bazel,
                "test",
                "--test_sharding_strategy=disabled",
                "--nocache_test_results",
                "--define=checked=off",
                "--run_validations",
                suite.label,
                *("--test_arg=" + opt for opt in flags),
            ]
        )
    source = [suite.label] if suite.origin == "bazel" else suite.direct_args()
    if suite.origin == "bazel" and a.bazel != "bazel":
        flags.extend(["--bazel", a.bazel])
    return shlex.join(["rattle-test", "run", *source, *flags])


class LogBudget:
    """Bound retained payloads separately from the per-process capture cap."""

    def __init__(self, budget=64 * 1024 * 1024):
        self.remaining = budget
        self.omitted = 0
        self.reclaimable = collections.deque()
        self.reclaimable_bytes = 0

    def _omit(self, record, key, size):
        self.omitted += size
        record[key + "_budget_omitted_bytes"] = size
        record[key + "_truncated"] = True
        record.pop(key + "_base64", None)
        record[key] = f"[... run-wide log budget omitted {size} captured bytes ...]"

    def _retain(self, record, key, raw):
        self.remaining -= len(raw)
        total = record[key + "_bytes"]
        record[key + "_truncated"] = total != len(raw)
        visible = raw
        if total > len(raw):
            # Decode both retained ranges across a real gap. Joining them
            # first can accidentally create a valid UTF-8 character.
            gap = f"\n[... {total - len(raw)} bytes omitted ...]\n".encode()
            head = len(raw) // 2
            view = memoryview(raw)
            visible = b"".join((view[:head], gap, view[head:]))
        try:
            record[key] = visible.decode("utf-8")
        except UnicodeDecodeError:
            record[key + "_base64"] = base64.b64encode(raw).decode("ascii")
            record[key] = visible.decode("utf-8", "replace")

    def capture(self, result, route, outcome):
        record = {
            "route": route,
            "kind": result.kind,
            "code": result.code,
            "outcome": outcome,
            "duration_us": result.duration_us,
            "peak_rss_kib": result.peak_rss_kib,
        }
        for key in ("stderr", "stdout"):
            raw = getattr(result, key)
            record[key + "_bytes"] = getattr(result, key + "_bytes")
            if len(raw) > self.remaining:
                self._omit(record, key, len(raw))
            else:
                self._retain(record, key, raw)
        return record

    def complete(self, record, result, decision):
        """Prefer a late failure or expected panic to output from a clean return."""
        if decision == "redirect":
            return
        if decision == "passed" and result.kind == "exit":
            for key in ("stdout", "stderr"):
                size = len(getattr(result, key))
                if size and key + "_budget_omitted_bytes" not in record:
                    self.reclaimable.append((record, key, size))
                    self.reclaimable_bytes += size
            return
        # capture() can keep stdout after the larger stderr failed to fit.
        # Release it only if that makes room for this diagnostic. The loop
        # below tries to restore both streams, in order of priority.
        available = self.remaining + self.reclaimable_bytes
        stdout = len(result.stdout) if "stdout_budget_omitted_bytes" not in record else 0
        needed = record.get("stderr_budget_omitted_bytes", 0)
        if needed == len(result.stderr) and available < needed <= available + stdout:
            self._omit(record, "stdout", stdout)
            self.remaining += stdout
        for key in ("stderr", "stdout"):
            field = key + "_budget_omitted_bytes"
            needed = record.get(field, 0)
            if (
                not needed
                or needed != len(getattr(result, key))
                or needed > self.remaining + self.reclaimable_bytes
            ):
                continue
            while self.remaining < needed:
                old, stream, size = self.reclaimable.popleft()
                self._omit(old, stream, size)
                self.reclaimable_bytes -= size
                self.remaining += size
            self.omitted -= record.pop(field)
            self._retain(record, key, getattr(result, key))

    def adopt(self, record, result, decision):
        """Apply the same aggregate cap to captured bytes from separate CI workers."""
        for key in ("stderr", "stdout"):
            size = len(getattr(result, key))
            if size > self.remaining:
                self._omit(record, key, size)
            else:
                self.remaining -= size
        self.complete(record, result, decision)


def describe(t):
    if t["status"] == "flaky":
        return f"passed on attempt {len(t['attempts'])}"
    outcome = t["outcome"]
    text = EXPLANATIONS.get(outcome, outcome or t["status"])
    if outcome == "wrong_message":
        text += " " + repr(bytes.fromhex(t["expected_hex"]).decode("utf-8", "replace"))
    if t["attempts"] and t["attempts"][-1]["processes"]:
        p = t["attempts"][-1]["processes"][-1]
        cleanup = p.get("cleanup_errno")
        if cleanup:
            reason = f"temporary directory cleanup failed [{os.strerror(cleanup)}, errno {cleanup}]"
            text = reason if outcome == "infrastructure" else f"{text}, {reason}"
        if p["kind"] == "signal":
            try:
                text += f" [{signal.Signals(p['code']).name}]"
            except ValueError:
                text += f" [signal {p['code']}]"
        elif p["kind"] == "infra":
            text += f" [{os.strerror(p['code'])}]"
        elif p["kind"] == "exit" and cleanup:
            text += f" [exit {p['code']}]"
        elif p["kind"] == "exit" and outcome == "unexpected_exit":
            text += f" [{p['code']}]"
        if p.get("location"):
            point = p["location"]
            text += f" at {point['file']}:{point['line']}:{point['column']}"
    return text


def _log_parts(t, stream, last=False):
    separator = ""
    attempts = t["attempts"][-1:] if last else t["attempts"]
    for attempt in attempts:
        for proc in attempt["processes"]:
            if proc[stream]:
                yield f"{separator}[attempt {attempt['number']}, {proc['route']}, {stream}]\n"
                yield proc[stream]
                separator = "\n"


def logs(t, stream, last=False):
    return "".join(_log_parts(t, stream, last))


def _preview(test, stream):
    # At most two processes in the final attempt. Slice before joining so a
    # short terminal preview never copies a large capture in its entirety.
    parts = list(_log_parts(test, stream, last=True))
    if sum(map(len, parts)) <= 65536:
        return "".join(parts)
    head = "".join(s[:32768] for s in parts)[:32768]
    tail = "".join(s[-32768:] for s in parts)[-32768:]
    return head + "\n[... terminal preview shortened ...]\n" + tail


def progress(a, test):
    state = test["status"]
    bad = state in ("failed", "error", "flaky", "retry")
    if not bad and a.quiet:
        return
    shown = test["name"]
    duration = f"  {test['duration_us'] / 1000:.2f} ms" if test["attempts"] else ""
    suffix = f"  {describe(test)}" if bad else ""
    if a.verbose or bad:
        shown = test["suite"] + "  " + shown
    diagnostic(f"{state:>9}  {shown}{duration}{suffix}")
    if bad or a.show_output:
        for key in ("stdout", "stderr"):
            data = _preview(test, key)
            if data:
                diagnostic(data.rstrip("\n"))
    if bad and state != "retry":
        diagnostic("    reproduce  " + test["reproduce"])


def _rerunnable(report):
    return [
        t
        for t in report["tests"]
        if t["status"] in FAILURES or (t["status"] == "flaky" and report["settings"]["fail_flaky"])
    ]


def _history_entries(data):
    if "failures" in data:
        if {"tests", "summary", "command", "exit_code"} & data.keys():
            raise ValueError("mixed failure index and run report")
        return data["failures"]
    if data.get("command", "run") not in ("run", "rerun", "merge") or not isinstance(data["tests"], list):
        raise ValueError("expected a finished run report")
    tests = data["tests"]
    counts = collections.Counter(test["status"] for test in tests)
    if counts.keys() - {"passed", "failed", "skipped", "error", "ignored", "flaky"}:
        raise ValueError("unknown or unfinished test status")
    if len({(test["suite"], test["id"]) for test in tests}) != len(tests):
        raise ValueError("duplicate test identity")
    if "summary" in data:
        summary = data["summary"]
        totals = {key: counts["error" if key == "errors" else key] for key in COUNTERS}
        totals["selected"] = len(tests)
        if any(type(summary[key]) is not int or summary[key] != n for key, n in totals.items()):
            raise ValueError("test counts disagree with the summary")
        if not summary["discovered"] >= summary["matched"] >= len(tests):
            raise ValueError("inconsistent selection counts")
    if "exit_code" in data or "summary" in data:
        strict = data["settings"]["fail_flaky"]
        if type(strict) is not bool or type(data["exit_code"]) is not int:
            raise ValueError("invalid run settings or exit code")
        expected = 3 if counts["error"] else int(bool(counts["failed"] or (strict and counts["flaky"])))
        if tests and (data["exit_code"] != expected or (counts["skipped"] and not expected)):
            raise ValueError("exit code disagrees with test results")
    return _rerunnable(data)


def load_failures(path, *, infer=False, sources_out=None):
    try:
        with regular_input(path) as stream:
            data = decode_json(stream.read())
        if (
            not isinstance(data, dict)
            or type(data["schema_version"]) is not int
            or data["schema_version"] != 1
        ):
            raise usage("unsupported failure index or report version")
        if data.get("problem") is not None or data.get("exit_code") in (129, 130, 143):
            raise usage("incomplete run report. Use the last complete failure index instead.")
        entries = _history_entries(data)
        if not isinstance(entries, list):
            raise ValueError("expected a list of failures")
        listed = data.get("suites", [])
        sources = {s["label"]: s["source"] for s in listed}
        if (
            not isinstance(listed, list)
            or len(sources) != len(listed)
            or any(
                not isinstance(k, str) or not k or v not in ("artifacts", "bazel") for k, v in sources.items()
            )
        ):
            raise ValueError("invalid or duplicate suite information")
        seen = set()
        out = {}
        for record in entries:
            label, ident, name = (record[k] for k in ("suite", "id", "name"))
            if (
                not isinstance(label, str)
                or not re.fullmatch("[0-9a-f]{16}", ident)
                or not label
                or not re.fullmatch("[^\\s\\x00-\\x1f]+", name)
                or any(ord(c) < 32 for c in label)
            ):
                raise ValueError("invalid test identity")
            if infer and (
                sources.get(label) != "bazel"
                or "..." in label
                or not re.fullmatch(r'(?:@@?[A-Za-z0-9_.+~-]+)?//[^:"\\]*:[^:"\\]+', label)
                or label.endswith((":*", ":all", ":all-targets"))
            ):
                raise usage("supply the original --suite inputs or explicit Bazel test targets to rerun")
            if (label, ident) in seen:
                raise ValueError("duplicate failure identity")
            seen.add((label, ident))
            out.setdefault(label, []).append((ident, name))
        if sources_out is not None:
            sources_out.update({k: sources.get(k, "artifacts") for k in out})
        return out
    except (ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise usage(f"cannot read failures from {path}: {exc}") from exc


def _index(a, report):
    failed = [{key: t[key] for key in ("suite", "id", "name")} for t in _rerunnable(report)]
    suites = {s["label"]: s for s in report["suites"]}
    if a.previous_ids:
        included = {(t["suite"], t["id"]) for t in report["tests"]}
        for label, entries in a.previous_ids.items():
            for ident, name in entries:
                # A report from another partition may be imported with
                # --from. Never strand those IDs in this shard's default
                # history. An explicitly shared --state retains all IDs.
                if not a.state and a.count > 1 and int(ident, 16) % a.count != a.index:
                    continue
                if (label, ident) not in included:
                    failed.append({"suite": label, "id": ident, "name": name})
                    # A subset rerun must preserve both the identity and
                    # the original source type of every untouched suite.
                    suites.setdefault(
                        label,
                        {
                            "label": label,
                            "source": a.previous_sources.get(label, "artifacts"),
                            "timeout_ms": None,
                        },
                    )
    return {"schema_version": 1, "suites": list(suites.values()), "failures": failed}


def rerun_command(a, labels=()):
    words = ["rattle-test", "rerun"]
    if a.static:
        for suite in a.suite:
            words.extend(["--suite", *suite])
    else:
        words.extend(labels)
        if a.bazel != "bazel":
            words.extend(["--bazel", a.bazel])
    if a.state:
        words.extend(["--state", str(a.state)])
    if a.count != 1:
        words.extend(["--shard", f"{a.index}/{a.count}"])
    words.extend(execution_flags(a))
    return shlex.join(words)


def _rerun_hint(a, index):
    supplied = {entry[0] for entry in a.suite or ()}
    origins = {s["label"]: s["source"] for s in index["suites"]}
    reachable, missing = set(), set()
    for failure in index["failures"]:
        label = failure["suite"]
        available = label in supplied if a.static else origins.get(label) == "bazel"
        if available and int(failure["id"], 16) % a.count == a.index:
            reachable.add(label)
        else:
            missing.add(label)
    if reachable:
        # Mixed histories need explicit targets. Never reuse paths from a report.
        diagnostic("    rerun  " + rerun_command(a, sorted(reachable) if missing else ()))
    if missing:
        sample = ", ".join(sorted(missing)[:3])
        diagnostic(
            f"    retained failures outside these inputs or shard ({sample}). Use the original inputs."
        )


def _merge_details(a, report):
    """Summarize checked failures without replaying worker logs or commands."""
    limit = 10

    def brief(text):
        if len(text) > 512:
            text = text[:250] + " ... " + text[-250:]
        return text.replace("\n", r"\n")

    warnings = report["warnings"]
    for warning in warnings[:limit]:
        diagnostic("warning: " + brief(warning))
    if len(warnings) > limit:
        diagnostic(f"    {len(warnings) - limit} more warning(s). See the worker reports.")

    settings = report["settings"]
    strict = settings["fail_flaky"]
    shards = len(a.inputs)
    failures = 0
    for test in report["tests"]:
        state = test["status"]
        if state not in ("error", "failed") and not (strict and state == "flaky"):
            continue
        failures += 1
        if failures <= limit:
            reason = describe(test)
            if state == "flaky":
                reason += " (--fail-flaky)"
            where = f"  [shard {int(test['id'], 16) % shards}/{shards}]" if shards > 1 else ""
            diagnostic(f"{state:>9}{where}  {brief(test['suite'])}  {brief(test['name'])}  {brief(reason)}")
    if failures > limit:
        diagnostic(f"    {failures - limit} more failing case(s). See the worker reports.")

    # A saved report works without an index. Never infer a path from a worker.
    source = a.state or a.json
    if not failures or a.quiet or not source or str(source) == "-":
        return
    flags = ["--from", str(source), "--no-state", *_replay_flags(settings)]
    if all(s["source"] == "bazel" for s in report["suites"]):
        diagnostic("    rerun  " + shlex.join(["rattle-test", "rerun", *flags]))
    else:
        diagnostic("    rerun with the original --suite inputs and " + shlex.join(flags))


def _time(microseconds):
    return f"{microseconds / 1_000_000:.6f}"


def _junit_tag(test, strict):
    state = test["status"]
    if state in ("ignored", "listed", "skipped"):
        return "skipped"
    if state in ("error", "cancelled"):
        return "error"
    if state == "failed" or (strict and state == "flaky"):
        return "failure"
    return None


def _counts(tests, strict):
    tags = collections.Counter(_junit_tag(t, strict) for t in tests)
    return dict(tests=len(tests), failures=tags["failure"], errors=tags["error"], skipped=tags["skipped"])


def _xml_text(xml, text, check):
    # Both control-byte expansion and XML escaping can multiply log size.
    # Keep each conversion bounded even for a single 16 MiB binary stream.
    for start in range(0, len(text), 32768):
        if check:
            check()
        xml.characters(safe_text(text[start : start + 32768]))


def _junit_case(xml, test, strict, check):
    attempts = test["attempts"]
    attrs = dict(
        name=safe_text(test["name"]), classname=safe_text(test["suite"]), time=_time(test["duration_us"])
    )
    if attempts and attempts[-1]["processes"]:
        point = attempts[-1]["processes"][-1].get("location")
        if point:
            attrs.update(file=safe_text(point["file"]), line=str(point["line"]))
    xml.startElement("testcase", attrs)
    xml.startElement("properties", {})
    for key, value in (("id", test["id"]), ("status", test["status"]), ("attempts", len(attempts))):
        xml.startElement("property", {"name": key, "value": str(value)})
        xml.endElement("property")
    xml.endElement("properties")
    tag = _junit_tag(test, strict)
    if tag:
        message = safe_text(describe(test))
        attrs = {"message": message}
        if tag != "skipped":
            attrs["type"] = "flaky" if test["status"] == "flaky" else test["outcome"]
        xml.startElement(tag, attrs)
        if tag != "skipped":
            xml.characters(message + "\n")
            _xml_text(xml, test["reproduce"], check)
        xml.endElement(tag)
    for stream, tag in (("stdout", "system-out"), ("stderr", "system-err")):
        evidence = stream == "stderr" and len(attempts) > 1
        parts = _log_parts(test, stream)
        header = next(parts, None)
        if not evidence and not header:
            continue
        xml.startElement(tag, {})
        if evidence:
            outcomes = ", ".join(attempt.get("outcome", "interrupted") for attempt in attempts)
            xml.characters("Attempt outcomes: " + outcomes + "\n")
        if header:
            xml.characters(header)
            for part in parts:
                _xml_text(xml, part, check)
        xml.endElement(tag)
    xml.endElement("testcase")


def _write_junit(stream, report, check=None):
    """Stream one case at a time, retaining only references for suite ordering."""
    from xml.sax.saxutils import XMLGenerator

    strict = report["settings"]["fail_flaky"]
    groups = collections.defaultdict(list)
    for test in report["tests"]:
        groups[test["suite"]].append(test)
    totals = _counts(report["tests"], strict)
    problem = report["problem"]
    if not problem and report["exit_code"] and not (totals["failures"] or totals["errors"]):
        problem = {"kind": "empty", "message": "no matching tests", "log": ""}
    if problem:
        totals["tests"] += 1
        totals["errors"] += 1
    xml = XMLGenerator(stream, encoding="utf-8", short_empty_elements=True)
    xml.startDocument()
    attrs = {k: str(v) for k, v in totals.items()}
    attrs.update(name="rattle-test", time=_time(report["duration_ms"] * 1000))
    xml.startElement("testsuites", attrs)
    for name, tests in groups.items():
        attrs = {k: str(v) for k, v in _counts(tests, strict).items()}
        attrs.update(name=safe_text(name), time=_time(sum(t["duration_us"] for t in tests)))
        xml.characters("\n  ")
        xml.startElement("testsuite", attrs)
        for test in tests:
            if check:
                check()
            xml.characters("\n    ")
            _junit_case(xml, test, strict, check)
        xml.characters("\n  ")
        xml.endElement("testsuite")
    if problem:
        xml.characters("\n  ")
        xml.startElement(
            "testsuite", dict(name="rattle-test", tests="1", failures="0", errors="1", skipped="0")
        )
        xml.startElement("testcase", {"name": problem["kind"], "classname": "rattle-test.lifecycle"})
        xml.startElement("error", {"type": problem["kind"], "message": safe_text(problem["message"])})
        _xml_text(xml, problem["log"], check)
        xml.endElement("error")
        xml.endElement("testcase")
        xml.endElement("testsuite")
    xml.characters("\n")
    xml.endElement("testsuites")
    xml.characters("\n")
    xml.endDocument()


def junit(report):
    """Return JUnit XML for in-memory callers. File publication streams directly."""
    stream = io.StringIO()
    _write_junit(stream, report)
    return stream.getvalue()


def _json_tokens(value, encode, parents):
    """Stream JSON in insertion order, including keys and logs of arbitrary length."""
    # A character needs at most twelve ASCII bytes (two escaped surrogates).
    # Quoting depends only on that character. Removing the outer quotes of
    # each encoded fragment therefore preserves the exact standard encoding.
    fragment = 4096
    if isinstance(value, str):
        if len(value) <= fragment:
            yield encode(value)
        else:
            yield '"'
            for offset in range(0, len(value), fragment):
                yield encode(value[offset : offset + fragment])[1:-1]
            yield '"'
    elif type(value) is int:
        yield str(value)
    elif value is None:
        yield "null"
    elif value is True:
        yield "true"
    elif value is False:
        yield "false"
    elif isinstance(value, (dict, list, tuple)):
        marker = id(value)
        if marker in parents:
            raise ValueError("Circular reference detected")
        parents.add(marker)
        obj = isinstance(value, dict)
        yield "{" if obj else "["
        for index, item in enumerate(value.items() if obj else value):
            if obj:
                key, item = item
                if not isinstance(key, str):
                    if key is not None and not isinstance(key, (int, float)):
                        raise TypeError(f"invalid JSON key type: {type(key).__name__}")
                    key = encode(key)
                if len(key) <= fragment:
                    yield ("," if index else "") + encode(key) + ":"
                else:
                    if index:
                        yield ","
                    yield from _json_tokens(key, encode, parents)
                    yield ":"
            elif index:
                yield ","
            yield from _json_tokens(item, encode, parents)
        yield "}" if obj else "]"
        parents.remove(marker)
    else:
        yield encode(value)


def _json_chunks(data):
    # JSONEncoder.iterencode materializes an entire escaped log before
    # yielding it. Split *before* escaping and batch tokens for the writer.
    encode = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode
    limit = 65535  # Leave room for the final newline.
    parts = []
    size = 0
    for token in _json_tokens(data, encode, set()):
        if size + len(token) > limit:
            if parts:
                yield "".join(parts)
                parts.clear()
                size = 0
            if len(token) > limit:
                for start in range(0, len(token), limit):
                    yield token[start : start + limit]
                continue
        parts.append(token)
        size += len(token)
    yield "".join(parts) + "\n"


def _json(stream, data, check=None):
    for chunk in _json_chunks(data):
        if check:
            check()
        stream.write(chunk)


def publish(a, report, interrupt):
    settings = report["settings"]
    settings.update(
        shard_index=a.index, shard_count=a.count, selectors=a.selectors, build_timeout_ms=a.build_timeout
    )
    for field in (
        "jobs",
        "retries",
        "seed",
        "fail_fast",
        "memory_mib",
        "output_limit",
        "include_ignored",
        "ignored",
        "allow_empty",
    ):
        if hasattr(a, field):
            settings[field] = getattr(a, field)
    if hasattr(a, "timeout"):
        settings.update(timeout_ms=a.timeout, grace_ms=a.grace)
    # All renders and fsyncs must succeed before any rename. ExitStack
    # commits the failure index last, preserving it on a report error.
    # A known cancellation can still produce a diagnostic report. A new
    # cancellation while publishing a successful run must abort the commit.
    cancelled = (report["problem"] or {}).get("kind") == "cancelled"
    check = None if cancelled else interrupt.check
    if check:
        check()
    index = None
    with contextlib.ExitStack() as files:
        if (
            a.state_path
            and not report["problem"]
            and report["tests"]
            and report["exit_code"] not in (129, 130, 143)
            and not report["summary"]["cancelled"]
        ):
            index = _index(a, report)
            files.enter_context(staged_file(a.state_path, lambda f: _json(f, index, check)))
            # An interrupt during a report rename can still save the old index.
            files.callback(interrupt.check)
        paths = {Path(p) for p in (a.junit, a.xml_env) if p}
        for path in paths:
            files.enter_context(staged_file(path, lambda f: _write_junit(f, report, check)))
        if a.json and str(a.json) != "-":
            files.enter_context(staged_file(a.json, lambda f: _json(f, report, check)))
        if str(a.json) == "-":
            try:
                _output(sys.stdout, _json_chunks(report), check, idle=0.25 if cancelled else 60)
            except OSError:
                interrupt.check()
                raise
        if check:
            check()
    summary = report["summary"]
    if report["problem"]:
        return
    if a.command == "merge":
        _merge_details(a, report)
    elif index and index["failures"] and not a.quiet:
        _rerun_hint(a, index)
    if report.get("audit"):
        audit = report["audit"]
        if not a.quiet:
            for name, digest in audit["statements"].items():
                diagnostic(f"    {name}  {digest}")
        native = ", ".join(audit["native_extensions"]) or "none"
        diagnostic(
            f"Checked {audit['declarations']} declaration(s) and {audit['checked_items']} kernel item(s) "
            f"across {audit['modules']} module(s) with both kernels. Native extensions: {native}."
        )
    elif a.command == "targets":
        kind = "theorem" if a.theorems else "test"
        diagnostic(
            f"Inspected {len(report['build']['targets'])} {kind} target(s). No build, proof or test run."
        )
    elif a.command == "verify":
        if checks := report["build"].get("theorem_checks"):
            if not a.quiet:
                for check in checks:
                    diagnostic(f"    {check['crate']}  {check['sha256']}  {check['bytes']} bytes")
            diagnostic(f"{len(checks)} explicit library theorem(s). These do not certify an executable.")
        diagnostic(f"Checked {len(report['build']['targets'])} Bazel target(s). No tests executed.")
    elif report["exit_code"] == 5:
        diagnostic("No matching tests. Use list to inspect names or --allow-empty to permit this.")
    else:
        parts = [
            f"{summary[key]} {key}"
            for key in COUNTERS
            if summary[key] or (key == "passed" and a.command != "list")
        ]
        elapsed = f"{report['duration_ms'] / 1000:.3f}s"
        first = f"{summary['selected']}/{summary['discovered']} selected"
        if a.command == "merge":
            first = f"Checked {summary['selected']} planned test(s) across {len(a.inputs)} shard(s)"
            elapsed = f"{elapsed} review"
        diagnostic(" · ".join([first, *parts, elapsed]))
