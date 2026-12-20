"""Read trusted CI reports and present their inventory and observations to RTM1."""

from __future__ import annotations

import base64
import hashlib
import math
import re
from contextlib import closing

import processes
import reports
import runner
from common import COUNTERS, VERSION, Problem, decode_json, regular_input

SHA = re.compile("[0-9a-f]{64}")
LABEL = re.compile("[a-z_]+")
SELECTION = ("selectors", "ignored", "include_ignored")
POLICY = (
    *SELECTION,
    "retries",
    "fail_fast",
    "fail_flaky",
    "seed",
    "memory_mib",
    "output_limit",
    "timeout_ms",
    "grace_ms",
    "allow_empty",
)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def integer(n, low=0, high=2**64 - 1):
    require(type(n) is int and low <= n <= high, f"expected an integer in {low}..{high}")
    return n


def read(path, command):
    with regular_input(path) as source:
        raw = source.read()
    doc = decode_json(raw)
    require(
        integer(doc["schema_version"]) == 1 and doc["tool_version"] == VERSION, "different report version"
    )
    require(doc["command"] == command and doc["problem"] is None, f"expected a completed {command} report")
    elapsed = doc["duration_ms"]
    require(type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed >= 0, "invalid duration")
    settings = doc["settings"]
    count = integer(settings["shard_count"], 1)
    integer(settings["shard_index"], 0, count - 1)
    for key in ("ignored", "include_ignored", "fail_flaky", "allow_empty"):
        require(type(settings[key]) is bool, "invalid selection flag")
    require(not (settings["ignored"] and settings["include_ignored"]), "contradictory ignored policy")
    require(
        isinstance(settings["selectors"], list)
        and all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(
                isinstance(s, str) and 1 <= len(s) <= 4096 and not set("\r\n\t\0").intersection(s)
                for s in pair
            )
            for pair in settings["selectors"]
        )
        and sum(key == "bridge" for key, _ in settings["selectors"]) <= 1,
        "invalid selector list",
    )
    if settings["seed"] is not None:
        integer(settings["seed"])
    tests, totals = doc["tests"], doc["summary"]
    require(isinstance(tests, list) and integer(totals["selected"]) == len(tests), "incomplete case list")
    require(
        integer(totals["discovered"]) >= integer(totals["matched"]) >= len(tests), "invalid selection totals"
    )
    if not settings["selectors"] and not settings["ignored"]:
        require(totals["discovered"] == totals["matched"], "incomplete unfiltered inventory")
    require(integer(totals["attempts"]) == sum(len(t["attempts"]) for t in tests), "incorrect attempt total")
    if command == "list":
        require(integer(doc["exit_code"]) == 0 and count == 1, "plan must be an unsharded successful list")
        require(len(tests) == totals["matched"] and tests, "plan must contain all matches and be nonempty")
        require(not any(integer(totals[key]) for key in COUNTERS), "plan contains execution results")
    else:
        reports._history_entries(doc)
        integer(settings["retries"], 0, 100)
        integer(settings["output_limit"], 1, 16 << 20)
        integer(settings["jobs"], 1, 256)
        integer(settings["grace_ms"], 0, 10_000)
        integer(settings["memory_mib"], 0, 1_048_576)
        if settings["timeout_ms"] is not None:
            integer(settings["timeout_ms"], 1, 86_400_000)
        require(type(settings["fail_fast"]) is bool, "invalid fail-fast flag")
    return doc, hashlib.sha256(raw).hexdigest()


def catalog(doc):
    suites = {}
    for item in doc["suites"]:
        label = item["label"]
        require(
            isinstance(label, str) and label and label not in suites and not any(ord(c) < 32 for c in label),
            "duplicate or invalid suite",
        )
        source = "bazel" if doc["build"] is not None else "artifacts"
        require(item["source"] == source and SHA.fullmatch(item["manifest_sha256"]), "bad catalog provenance")
        if doc["command"] == "run":
            integer(item["timeout_ms"], 1)
            configured = doc["settings"]["timeout_ms"]
            require(configured is None or item["timeout_ms"] == configured, "different suite timeout")
        programs = (item.get("plain_sha256"), item.get("io_sha256"))
        require(
            all(isinstance(v, str) and SHA.fullmatch(v) for v in programs),
            f"{label}: merge requires both program digests in the plan and every run",
        )
        suites[label] = (source, item["manifest_sha256"], *programs)
    if doc["build"] is not None:
        build = doc["build"]
        require(build["status"] == "built" and sorted(suites) == build["targets"], "incomplete build record")
        configs = build["configuration_ids"]
        require(
            configs.keys() == suites.keys() and all(SHA.fullmatch(v) for v in configs.values()),
            "missing build configuration",
        )
    return suites


def record(test):
    name = test["name"]
    require(
        re.fullmatch("[0-9a-f]{16}", test["id"]) and re.fullmatch(r"[^\s\x00-\x1f]+", name),
        "invalid test identity",
    )
    require(isinstance(test["reproduce"], str) and isinstance(test["attempts"], list), "invalid test record")
    ignored, panic, expected = test["ignored"], test["expected_panic"], test["expected_hex"]
    require(type(ignored) is bool and type(panic) is bool and not (ignored and panic), "bad expectations")
    require(re.fullmatch("(?:[0-9a-f]{2})*", expected) and (panic or not expected), "bad panic message")
    condition = " ignored" if ignored else " panics" if panic else ""
    row = f"{test['id']} {name}{condition}" + (" " + expected if expected else "")
    require(len(row) <= runner.MAX_ROW + 16, "oversized catalog entry")
    return row


def payload(p, key, limit):
    """Recover the original captured bytes, never joining ranges for panic matching."""
    n = integer(p[key + "_bytes"])
    size = min(n, limit)
    field = key + "_budget_omitted_bytes"
    omitted = integer(p[field], 1) if field in p else 0
    truncated = p[key + "_truncated"]
    require(truncated is (n > size or bool(omitted)), "inconsistent log truncation")
    text = p[key]
    require(isinstance(text, str), "expected a string log")
    if omitted:
        require(omitted == size and key + "_base64" not in p, "inconsistent log omission")
        marker = {}
        reports.LogBudget()._omit(marker, key, omitted)
        require(marker[key] == text, "unrecognized log omission marker")
        return b""
    if key + "_base64" in p:
        data = base64.b64decode(p[key + "_base64"], validate=True)
        # The displayed version can contain UTF-8 replacement characters.
        expected = {key + "_bytes": n}
        reports.LogBudget()._retain(expected, key, data)
        require(expected[key] == text, "binary log disagrees with displayed text")
    else:
        data = text.encode()
        if truncated:
            gap = f"\n[... {n - size} bytes omitted ...]\n".encode()
            at = size // 2
            require(data[at : at + len(gap)] == gap, "invalid log boundary")
            data = data[:at] + data[at + len(gap) :]
    require(len(data) == size, "inconsistent captured byte count")
    return data


def observation(p, limit, timeout):
    require(processes.valid_status(p["kind"], p["code"]), "invalid supervisor status")
    require(LABEL.fullmatch(p["outcome"]) and p["route"] in ("plain", "io"), "invalid process outcome")
    result = processes.Observation(
        p["kind"],
        p["code"],
        integer(p["duration_us"]),
        integer(p["peak_rss_kib"]),
        p["stdout_bytes"],
        p["stderr_bytes"],
        payload(p, "stdout", limit),
        payload(p, "stderr", limit),
    )
    if "cleanup_errno" in p:
        result.cleanup_errno = integer(p["cleanup_errno"], 1, 4095)
    exhausted = (
        p["route"] == "plain" and result.status() == ("exit", 52) and result.duration_us >= timeout * 1000
    )
    require(
        ("deadline_exhausted" in p) == exhausted and p.get("deadline_exhausted", False) is exhausted,
        "incorrect IO deadline evidence",
    )
    result.deadline_exhausted = exhausted
    if "location" in p:
        loc = p["location"]
        require(
            isinstance(loc["file"], str) and loc["file"] and loc["file"].isprintable(),
            "invalid source location",
        )
        integer(loc["line"], 1, 9_999_999_999)
        integer(loc["column"], 1, 9_999_999_999)
        # A late budget eviction may leave only the metadata. Do not copy
        # unverifiable locations into JUnit on the merge worker.
        if "stderr_budget_omitted_bytes" in p:
            del p["location"]
        else:
            raw = f"{loc['file']}:{loc['line']}:{loc['column']}".encode()
            try:
                require(runner._location(result, raw.hex()) == loc, "inconsistent source location")
            except Problem as exc:
                raise ValueError(str(exc)) from exc
    return result


def case_frames(test, index, suite, settings, timeout, logs):
    attempts = test["attempts"]
    require(LABEL.fullmatch(test["status"]), "invalid case status")
    yield runner._frame("C", suite, test["status"], len(attempts), record(test))
    duration = 0
    if not attempts:
        expected = {"skipped": "fail_fast", "ignored": "ignored"}
        require(test["outcome"] == expected[test["status"]], "invalid skip reason")
    for number, attempt in enumerate(attempts, 1):
        procs = attempt["processes"]
        require(
            integer(attempt["number"]) == number and isinstance(procs, list) and 1 <= len(procs) <= 2,
            "invalid attempt structure",
        )
        for p in procs:
            result = observation(p, settings["output_limit"], timeout)
            duration += result.duration_us
            event = result.event((index, number, p["route"]))
            yield (p["outcome"] + "\t" + event).encode()
            decision = (
                "redirect" if p is not procs[-1] else "retry" if number < len(attempts) else test["status"]
            )
            logs.adopt(p, result, decision)
        require(attempt["outcome"] == procs[-1]["outcome"], "attempt disagrees with its process")
    require(not attempts or test["outcome"] == attempts[-1]["outcome"], "inconsistent final outcome")
    require(integer(test["duration_us"]) == duration, "incorrect case duration")


def send(core, frames):
    batch = bytearray()
    for frame in frames:
        core.interrupt.check()
        batch.extend(frame)
        if len(batch) >= 65_536:
            core.write(batch)
            batch.clear()
    if batch:
        core.write(batch)


def inventory(plan, suites, rows):
    """Release verbose listing records after sending them. Keep only ordered identity keys."""
    for key, value in plan["settings"]["selectors"]:
        yield runner._frame("F", key, value)
    for item in plan.pop("tests"):
        require(
            item["status"] == "listed"
            and item["outcome"] is None
            and not item["attempts"]
            and integer(item["duration_us"]) == 0,
            "plan contains an executed test",
        )
        suite = suites[item["suite"]]
        key = (suite, item["id"])
        require(key not in rows, "duplicate plan identity")
        rows[key] = None
        yield runner._frame("P", suite, record(item))


def combine(a, report, interrupt):
    path = a.plan
    try:
        plan, digest = read(path, "list")
        sources = catalog(plan)
        suites = {key: i for i, key in enumerate(sources)}
        total = plan["summary"]
        rows, shards, warnings = {}, [], []
        logs = reports.LogBudget()
        with closing(
            processes.Channel(processes.executable("RT_ENGINE", "rattle_core"), interrupt, 4096)
        ) as core:
            for path in a.inputs:
                interrupt.check()
                doc, sha = read(path, "run")
                s = doc["settings"]
                i, n = s["shard_index"], s["shard_count"]
                require(n == len(a.inputs), f"expected {n} reports, received {len(a.inputs)}")
                require(
                    catalog(doc) == sources, "suite, catalog, program or build source differs from the plan"
                )
                require(
                    all(s[k] == plan["settings"][k] for k in SELECTION), "selection differs from the plan"
                )
                require(
                    all(doc["summary"][k] == total[k] for k in ("matched", "discovered")),
                    "different inventory size",
                )
                if doc["build"] is not None:
                    require(
                        doc["build"]["configuration_ids"] == plan["build"]["configuration_ids"],
                        "Bazel configurations differ",
                    )
                if not shards:
                    require(
                        plan["settings"]["seed"] in (None, s["seed"]),
                        "worker seed differs from the seeded plan",
                    )
                    policy = {k: s[k] for k in POLICY}
                    programs = doc["suites"]
                    timeouts = {suite["label"]: suite["timeout_ms"] for suite in programs}
                    mode = "only" if s["ignored"] else "include" if s["include_ignored"] else "skip"
                    core.write(
                        runner._frame(
                            "RTM1",
                            len(suites),
                            total["matched"],
                            n,
                            s["retries"],
                            int(s["fail_fast"]),
                            int(s["fail_flaky"]),
                            mode,
                            "-" if s["seed"] is None else s["seed"],
                            len(s["selectors"]),
                        )
                    )
                    send(core, inventory(plan, suites, rows))
                require(programs == doc["suites"], "different test programs or time limits")
                require(policy == {k: s[k] for k in POLICY}, "different execution policies")
                local = doc["tests"]
                core.write(runner._frame("S", i, len(local), doc["exit_code"], s["jobs"]))
                for j, test in enumerate(local):
                    label = test["suite"]
                    key = (suites[label], test["id"])
                    require(key in rows and rows[key] is None, "duplicate or unplanned test in shard")
                    send(core, case_frames(test, j, suites[label], policy, timeouts[label], logs))
                    rows[key] = test
                shards.append(
                    dict(
                        index=i,
                        sha256=sha,
                        selected=len(local),
                        jobs=s["jobs"],
                        duration_ms=doc["duration_ms"],
                        exit_code=doc["exit_code"],
                    )
                )
                require(
                    isinstance(doc["warnings"], list) and all(isinstance(w, str) for w in doc["warnings"]),
                    "invalid worker warnings",
                )
                warnings.extend(doc["warnings"])
                if not a.quiet:
                    reports.diagnostic(f"    shard {i}/{n}  {len(local)} test(s)  exit {doc['exit_code']}")
            core.write(b"END\n")
            done = core.read()
            require(len(done) == 9 and done[0] == "DONE", "missing native merge summary")
            core.finish()
        combined = list(rows.values())
        require(all(t is not None for t in combined), "missing planned test results")
        report.update(
            suites=programs, tests=combined, settings=policy, warnings=list(dict.fromkeys(warnings))
        )
        report["summary"].update({k: total[k] for k in ("matched", "discovered", "selected")})
        a.selectors = policy["selectors"]
        runner._finish(report, done, allow_empty=policy["allow_empty"])
        report["merge"] = {"plan_sha256": digest, "shards": sorted(shards, key=lambda x: x["index"])}
        if logs.omitted:
            reports.warn(report, f"merged log budget reached, {logs.omitted} captured bytes omitted")
    except Problem as exc:
        if exc.log.startswith("rattle_core: "):
            raise Problem(exc.log.removeprefix("rattle_core: "), kind="shard_evidence") from exc
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        AttributeError,
        RecursionError,
    ) as exc:
        raise Problem(f"cannot reconcile {path}: {exc}", kind="shard_evidence") from exc
