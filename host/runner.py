"""Drive the RTH1 protocol. The native executable owns the plan and decisions."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import signal

import processes
import reports
from common import COUNTERS, Problem, matches_summary, regular_input, usage

MAX_ROW = 1_048_576


def _frame(*fields):
    return ("\t".join(map(str, fields)) + "\n").encode("utf-8")


def _number(word):
    if not re.fullmatch("[0-9]{1,20}", word):
        raise Problem("invalid number in native response")
    return int(word)


def _program_digest(path, interrupt):
    digest = hashlib.sha256()
    with regular_input(path) as stream:
        while chunk := stream.read(1 << 20):
            interrupt.check()
            digest.update(chunk)
    return digest.hexdigest()


def _catalog(a, suites, interrupt, metadata=None):
    mode = "only" if a.ignored else "include" if a.include_ignored else "skip"
    command = "list" if a.command == "list" else "run"
    yield _frame(
        "RTH1",
        command,
        getattr(a, "jobs", 1),
        getattr(a, "retries", 0),
        int(getattr(a, "fail_fast", False)),
        int(getattr(a, "fail_flaky", False)),
        mode,
        a.index,
        a.count,
        a.seed if a.seed is not None else "-",
        int(a.allow_empty),
        int(a.previous_ids is not None),
        len(suites),
    )
    for flag, value in a.selectors:
        yield _frame("F", flag, value)
    if a.previous_ids:
        labels = {s.label: i for i, s in enumerate(suites)}
        for name, entries in a.previous_ids.items():
            if name not in labels:
                if a.infer_targets:
                    raise usage(f"previously failing suite {name} is missing")
                # Explicit targets narrow a rerun. Keep the other entries
                # in the failure index, without executing anything there.
                continue
            for item_id, test_name in entries:
                yield _frame("R", labels[name], f"{item_id} {test_name}")
    for index, suite in enumerate(suites):
        if a.command != "list":
            if not suite.plain.is_file() or not os.access(suite.plain, os.X_OK):
                raise Problem(f"{suite.label}: plain harness is missing or not executable: {suite.plain}")
            if not suite.io.is_file():
                raise Problem(f"{suite.label}: IO harness is missing: {suite.io}")
        # A fresh manifest can name exactly the same tests as an older
        # executable. Bind JSON plans to both programs, even for one shard.
        # A standalone listing remains useful with only a manifest.
        if metadata is not None and (a.count > 1 or a.json is not None):
            if a.command != "list" or all(
                p.is_file() and os.access(p, os.R_OK) for p in (suite.plain, suite.io)
            ):
                metadata[index]["plain_sha256"] = _program_digest(suite.plain, interrupt)
                metadata[index]["io_sha256"] = _program_digest(suite.io, interrupt)
        if not suite.manifest.is_file():
            raise Problem(f"{suite.label}: missing test list: {suite.manifest}")
        with regular_input(suite.manifest) as stream:
            digest = hashlib.sha256()
            row = 0
            while True:
                interrupt.check()
                line = stream.readline(MAX_ROW + 1)
                if not line:
                    break
                row += 1
                if len(line) > MAX_ROW:
                    raise Problem(f"{suite.manifest}:{row}: manifest record exceeds 1 MiB")
                # A partial copy may end immediately after "panics " or in
                # the middle of an otherwise valid hex substring. Never
                # silently downgrade a required message to a weaker match.
                if not line.endswith((b"\n", b"\r")):
                    raise Problem(f"{suite.manifest}:{row}: unterminated test record")
                digest.update(line)
                yield f"T\t{index}\t".encode() + line.removesuffix(b"\n") + b"\n"
            if row == 0:
                raise Problem(f"{suite.label}: the test list is empty: {suite.manifest}")
            if metadata is not None:
                metadata[index]["manifest_sha256"] = digest.hexdigest()
    yield b"BEGIN\n"


def _load(a, suites, core, metadata):
    batch = bytearray()
    identities = set()
    discovered = 0
    for frame in _catalog(a, suites, core.interrupt, metadata):
        if frame.startswith(b"T\t"):
            discovered += 1
            # Compare the returned CASE metadata against the bytes sent
            # to the engine. Parsing and validation belong to Rattle.
            fields = frame.split()
            if len(fields) >= 4:
                fields[2] = fields[2].lower().zfill(16)
                if len(fields) == 6:
                    fields[5] = fields[5].lower()
                identities.add(tuple(fields[1:]))
        batch.extend(frame)
        if len(batch) >= 65536:
            core.write(batch)
            batch.clear()
    core.write(batch)
    return discovered, identities


def _case(a, suites, tests, row, identities, requested, interrupt):
    if len(row) != 8 or row[0] != "CASE":
        raise Problem("scheduler did not announce every selected test")
    _, index, suite_index, item_id, name, ignored, panic, expected = row
    if (
        index != str(len(tests))
        or _number(suite_index) >= len(suites)
        or not re.fullmatch("[0-9a-f]{16}", item_id)
        or (a.count > 1 and int(item_id, 16) % a.count != a.index)
        or (requested is not None and (suite_index, item_id, name) not in requested)
        or (ignored, panic) not in (("0", "0"), ("1", "0"), ("0", "1"))
        or (a.ignored and ignored != "1")
        or (expected and (panic != "1" or len(expected) % 2 or not re.fullmatch("[0-9a-f]+", expected)))
    ):
        raise Problem("bad case identity from scheduler")
    metadata = [suite_index, item_id, name]
    if ignored == "1":
        metadata.append("ignored")
    if panic == "1":
        metadata.append("panics")
    if expected:
        metadata.append(expected)
    identity = tuple(word.encode() for word in metadata)
    if identity not in identities:
        raise Problem("duplicate case or case absent from the original test list")
    identities.remove(identity)
    suite = suites[int(suite_index)]
    test = {
        "suite": suite.label,
        "id": item_id,
        "name": name,
        "ignored": ignored == "1",
        "expected_panic": panic == "1",
        "expected_hex": expected,
        "status": "listed" if a.command == "list" else "pending",
        "outcome": None,
        "duration_us": 0,
        "attempts": [],
    }
    test["reproduce"] = reports.reproduce(a, suite, test)
    tests.append(test)
    if a.command == "list" and str(a.json) != "-":
        tag = "  [ignored]" if test["ignored"] else "  [should panic]" if test["expected_panic"] else ""
        prefix = f"{suite.label}  " if len(suites) > 1 else ""
        reports.listing(prefix + name + tag, interrupt)
    return suite


def _budget(a, suite):
    return a.timeout or suite.timeout_ms or 60_000


def _start(a, pool, suite, test, row):
    _, index, number, route = row
    index, number = _number(index), _number(number)
    attempts = test["attempts"]
    if route == "plain":
        if (
            number != len(attempts) + 1
            or number > a.retries + 1
            or test["status"] not in ("pending", "retry")
        ):
            raise Problem("invalid native attempt sequence")
        attempts.append({"number": number, "processes": []})
    elif route != "io" or number != len(attempts) or not attempts or test["status"] != "redirect":
        raise Problem("invalid native IO redirect")
    test["status"] = "running"
    budget = _budget(a, suite)
    spent = sum(p["duration_us"] for p in attempts[-1]["processes"])
    if spent >= budget * 1000:
        raise Problem("scheduler dispatched IO after the attempt deadline")
    if a.verbose:
        reports.diagnostic(f"  run {test['name']} [{route}, attempt {number}]")
    pool.start((index, number, route), suite, test, budget - spent // 1000)


def _capture(tests, logs, pending, budget_ms=None):
    """Record facts before sending an event, even if the scheduler then dies."""
    key, result = pending
    test = tests[key[0]]
    process = logs.capture(result, key[2], "unclassified")
    if result.cleanup_errno:
        process["cleanup_errno"] = result.cleanup_errno
    if (
        budget_ms is not None
        and key[2] == "plain"
        and result.status() == ("exit", 52)
        and result.duration_us >= budget_ms * 1000
    ):
        # Cleanup used the remaining attempt budget. Keep the original exit
        # in the report and send a timeout without starting a second process.
        result.deadline_exhausted = True
        process["deadline_exhausted"] = True
    test["duration_us"] += result.duration_us
    test["attempts"][-1]["processes"].append(process)
    return process


def _panic_evidence(data, expected):
    """Check a claimed match against the payload, never the location or earlier stderr."""
    end = len(data) - int(data.endswith(b"\n"))
    first_inline = last_header = None
    start = 0
    while start < end:
        # Skip marker-free lines in one byte search, even in very noisy stderr.
        marker = data.find(b"panicked", start, end)
        if marker < 0:
            break
        nl = data.find(b"\n", marker, end)
        stop = nl if nl >= 0 else end
        plain = data.find(b"panicked: ", marker, stop)
        located = -1
        if nl > marker and data[nl - 1] == ord(":"):
            located = data.find(b"panicked at ", marker, stop)
        if plain != -1 or located != -1:
            if plain != -1 and (located == -1 or plain < located):
                offset, payload = plain, plain + len(b"panicked: ")
            else:
                offset, payload = located, nl + 1
            if offset == 0 or data[offset - 1] == ord("\n"):
                last_header = payload
            elif first_inline is None:
                first_inline = payload
        start = stop + 1
    payload = last_header or first_inline
    return payload is not None and data.find(expected, payload, end) != -1


def _consistent(test, pending, outcome, decision, cancelled):
    """Reject contradictory control frames. Only Rattle classifies diagnostics."""
    (_, number, route), result = pending
    kind, code = result.status()
    if cancelled or kind == "cancel":
        return outcome == decision == "cancelled"
    if kind == "infra":
        return (outcome, decision) == ("infrastructure", "error")
    if kind == "exit" and code == 52:
        if route == "plain":
            return (outcome, decision) == ("dispatch_io", "redirect")
        return (outcome, decision) == ("unknown_id", "error")
    if (
        (kind, code) == ("signal", signal.SIGILL)
        and test["expected_hex"]
        and len(result.stderr) != result.stderr_bytes
    ):
        return (outcome, decision) == ("incomplete_message", "error")
    if decision in ("passed", "flaky"):
        if outcome != "passed" or (decision == "passed") != (number == 1):
            return False
        if not test["expected_panic"]:
            return (kind, code) == ("exit", 50)
        expected = bytes.fromhex(test["expected_hex"])
        return (kind, code) == ("signal", signal.SIGILL) and (
            not expected or _panic_evidence(result.stderr, expected)
        )
    return (
        decision in ("failed", "retry")
        and outcome in reports.EXPLANATIONS
        and outcome
        not in ("cancelled", "ignored", "fail_fast", "unknown_id", "incomplete_message", "infrastructure")
    )


def _location(result, text):
    """Accept only a marker that actually occurred in a complete SIGILL diagnostic."""
    if len(text) % 2 or not re.fullmatch("[0-9a-f]{2,8192}", text):
        raise Problem("invalid panic location from scheduler")
    raw = bytes.fromhex(text)
    if (
        result.status() != ("signal", signal.SIGILL)
        or len(result.stderr) != result.stderr_bytes
        or b"panicked at " + raw + b":\n" not in result.stderr
    ):
        raise Problem("panic location contradicts the process evidence")
    try:
        path, line, column = raw.decode("utf-8").rsplit(":", 2)
    except ValueError:
        return None
    if (
        not path
        or not path.isprintable()
        or not all(re.fullmatch("[1-9][0-9]{0,9}", x) for x in (line, column))
    ):
        return None
    return {"file": path, "line": int(line), "column": int(column)}


def _exchange(a, tests, suites, core, pool, logs):
    """One WAIT permits exactly one process observation and its acknowledgement."""
    pending = pool.next(core.waiting)
    key, result = pending
    process = _capture(tests, logs, pending, _budget(a, suites[key[0]]))
    decision = "unclassified"
    try:
        index, decision = _acknowledge(tests, core, pool, pending)
    finally:
        logs.complete(process, result, decision)
    if decision != "redirect":
        reports.progress(a, tests[int(index)])
    return index, decision


def _acknowledge(tests, core, pool, pending):
    key, result = pending
    core.write(result.event(key).encode())
    row = core.read()
    if len(row) not in (4, 5) or row[:2] != ["OBS", str(key[0])]:
        raise Problem("observation does not match the active process")
    _, index, outcome, decision = row[:4]
    test = tests[key[0]]
    if test["status"] != "running" or not _consistent(test, pending, outcome, decision, pool.cancelled):
        raise Problem(f"{test['name']}: scheduler verdict contradicts the process evidence")
    if decision == "cancelled":
        pool.cancel()
    attempt = test["attempts"][-1]
    if len(row) == 5:
        location = _location(result, row[4])
        if location:
            attempt["processes"][-1]["location"] = location
    attempt["processes"][-1]["outcome"] = outcome
    attempt["outcome"] = outcome
    test["status"] = decision
    test["outcome"] = outcome
    return index, decision


def _finish(report, row, *, allow_empty):
    tests = report["tests"]
    summary = report["summary"]
    code = _number(row[1])
    counts = dict(zip(COUNTERS, map(_number, row[2:]), strict=True))
    if code not in (0, 1, 3, 5, 130) or len(tests) != summary["selected"]:
        raise Problem("invalid launch accounting in native summary")
    for name in COUNTERS:
        expected = "error" if name == "errors" else name
        if counts[name] != sum(1 for t in tests if t["status"] == expected):
            raise Problem("native summary disagrees with terminal test records")
    if report["command"] != "list" and sum(counts.values()) != len(tests):
        raise Problem("scheduler ended with unfinished tests")
    # A spurious failure or cancellation can also destroy the rerun index.
    # Validate the status announced by the core in both directions.
    if not matches_summary(
        code,
        counts,
        summary["matched"],
        fail_flaky=report["settings"]["fail_flaky"],
        allow_empty=allow_empty,
    ):
        raise Problem("native exit status contradicts the terminal test records")
    summary.update(counts)
    summary["attempts"] = sum(len(t["attempts"]) for t in tests)
    report["exit_code"] = code


def _plan(a, suites, report, core):
    """Verify all announced identities before permitting the first launch."""
    tests = report["tests"]
    sent, identities = _load(a, suites, core, report["suites"])
    if a.command == "list" and a.json and any("plain_sha256" not in s for s in report["suites"]):
        reports.warn(report, "Listing without program digests. Supply both readable programs for merge.")
    plan = core.read()
    if len(plan) != 4 or plan[0] != "PLAN":
        raise Problem("native scheduler did not send a plan")
    discovered, matched, selected = map(_number, plan[1:])
    requested = None
    if a.previous_ids is not None:
        requested = {
            (str(index), ident, name)
            for index, suite in enumerate(suites)
            for ident, name in a.previous_ids.get(suite.label, ())
        }
    available = len(requested) if requested is not None else sent
    unfiltered = not a.selectors and not a.ignored
    if (
        not 0 <= selected <= matched <= discovered
        or discovered != sent
        or len(identities) != sent
        or (a.count == 1 and selected != matched)
        or matched > available
        or (unfiltered and available != matched)
    ):
        raise Problem("inconsistent selection counts")
    # These are integrity checks on the plan. No process is started until
    # the complete reply agrees with the requested partition and history.
    if unfiltered and a.count > 1:
        scope = requested if requested is not None else identities
        if selected != sum(int(record[1], 16) % a.count == a.index for record in scope):
            raise Problem("scheduler omitted or added cases in this shard")
    report["summary"].update(discovered=discovered, matched=matched, selected=selected)
    by_index = []
    skip_ignored = a.command != "list" and not (a.ignored or a.include_ignored)
    for index in range(selected):
        by_index.append(_case(a, suites, tests, core.read(), identities, requested, core.interrupt))
        test = tests[index]
        if skip_ignored and test["ignored"]:
            if core.read() != ["SKIP", str(index), "ignored"]:
                raise Problem("scheduler did not skip an ignored test")
            test.update(status="ignored", outcome="ignored")
            reports.progress(a, test)
    return by_index


def _stream(a, suites, report, core, pool, logs):
    tests = report["tests"]
    by_index = _plan(a, suites, report, core)
    warned = False
    stopped = False
    continuation = None
    while True:
        row = core.read()
        kind = row[0]
        if continuation is not None and row[:2] != ["RUN", continuation]:
            raise Problem("scheduler abandoned an active attempt")
        if kind == "SKIP" and len(row) == 3 and pool is not None:
            test = tests[_number(row[1])]
            allowed = {"fail_fast": stopped, "cancelled": pool.cancelled}
            if pool.children or test["status"] != "pending" or not allowed.get(row[2]):
                raise Problem("invalid skip transition")
            test["outcome"] = row[2]
            test["status"] = "skipped" if row[2] == "fail_fast" else row[2]
            reports.progress(a, test)
        elif kind == "RUN" and len(row) == 4 and pool is not None:
            index = _number(row[1])
            if stopped and tests[index]["status"] != "redirect":
                raise Problem("invalid native dispatch")
            continuation = None
            if tests[index]["ignored"] and not warned:
                reports.warn(
                    report,
                    "Rattle discards panic expectations on ignored tests. Running them as ordinary tests.",
                )
                warned = True
            _start(a, pool, by_index[index], tests[index], row)
        elif row == ["WAIT"] and pool is not None:
            index, decision = _exchange(a, tests, by_index, core, pool, logs)
            if decision in ("retry", "redirect"):
                continuation = index
            if a.fail_fast and (decision in ("failed", "error") or (decision == "flaky" and a.fail_flaky)):
                stopped = True
        elif kind == "DONE" and len(row) == 9:
            if pool and pool.children:
                raise Problem("scheduler ended with active processes")
            core.finish()
            _finish(report, row, allow_empty=a.allow_empty)
            if logs.omitted:
                reports.warn(report, f"run-wide log budget reached, {logs.omitted} captured bytes omitted")
            return
        else:
            raise Problem("unexpected message from native scheduler")


def execute(a, suites, report, interrupt):
    if getattr(a, "replay_case", None) is not None and len(suites) != 1:
        raise usage("--replay-case requires exactly one test suite")
    report["suites"] = [
        {"label": s.label, "source": s.origin, "timeout_ms": None if a.command == "list" else _budget(a, s)}
        for s in suites
    ]
    if a.static and not a.bazel_test:
        reports.warn(report, "Using supplied programs. This invocation cannot attest their proofs.")
    path = processes.executable("RT_ENGINE", "rattle_core")
    with contextlib.ExitStack() as stack:
        core = processes.Channel(path, interrupt, 2 * MAX_ROW)
        stack.callback(core.close)
        logs = reports.LogBudget()
        pool = None
        if a.command != "list":
            pool = processes.Monitors(a, interrupt)
            stack.callback(pool.close)
        try:
            _stream(a, suites, report, core, pool, logs)
        except (Problem, OSError, ValueError, IndexError) as exc:
            if pool and pool.children:
                pool.cancel()
                while pool.children:
                    before = len(pool.children)
                    try:
                        pending = pool.next(lambda: None)
                        record = _capture(report["tests"], logs, pending)
                        logs.complete(record, pending[1], "unclassified")
                    except (OSError, Problem) as cleanup:
                        reports.warn(report, f"could not collect all cancelled processes: {cleanup}")
                        # A malformed supervisor frame consumes only its own
                        # slot. Continue draining other processes if possible.
                        if len(pool.children) == before:
                            break
            if isinstance(exc, (Problem, OSError)):
                raise
            raise Problem("invalid data received from scheduler or supervisor") from exc
