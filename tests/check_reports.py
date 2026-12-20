"""Validate a release's JSON reports and reconcile their JUnit counterparts.

Development dependency: jsonschema with Draft 2020-12 support. No harness
modules are imported. Keep benchmark results separate from runtime counts.
"""

from __future__ import annotations

import argparse
import base64
import json
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check_record(report):
    summary = report["summary"]
    tests = report["tests"]
    settings = report["settings"]
    require(settings["shard_index"] < settings["shard_count"], "bad partition")
    require(summary["discovered"] >= summary["matched"] >= summary["selected"], "selection counts")
    require(summary["selected"] >= len(tests), "unplanned tests")
    if not report["problem"]:
        require(len(tests) == summary["selected"], "incomplete plan")
    require(len({(t["suite"], t["id"]) for t in tests}) == len(tests), "duplicate test identity")
    statuses = Counter(t["status"] for t in tests)
    for status in ("passed", "flaky", "failed", "error", "skipped", "cancelled", "ignored"):
        require(summary["errors" if status == "error" else status] == statuses[status], f"bad {status} count")
    require(summary["attempts"] == sum(len(t["attempts"]) for t in tests), "bad attempt count")
    for test in tests:
        duration = 0
        require(int(test["id"], 16) % settings["shard_count"] == settings["shard_index"], "wrong shard")
        for index, attempt in enumerate(test["attempts"], 1):
            require(index == attempt["number"], "attempts out of sequence")
            processes = attempt["processes"]
            require([p["route"] for p in processes] == ["plain", "io"][: len(processes)], "incorrect route")
            for process in processes:
                duration += process["duration_us"]
                for stream in ("stdout", "stderr"):
                    if stream + "_budget_omitted_bytes" in process:
                        discarded = process[stream + "_budget_omitted_bytes"]
                        require(0 < discarded <= process[stream + "_bytes"], "invalid omitted count")
                        require(process[stream + "_truncated"], "missing omission flag")
                        require(stream + "_base64" not in process, "omitted stream still contains data")
                        if stream == "stderr" and test["expected_hex"] and process["outcome"] == "passed":
                            require(discarded == process[stream + "_bytes"], "incomplete panic evidence")
                        continue
                    if stream + "_base64" in process:
                        payload = base64.b64decode(process[stream + "_base64"], validate=True)
                    elif not process[stream + "_truncated"]:
                        payload = process[stream].encode("utf-8")
                    else:
                        continue
                    require(
                        (len(payload) < process[stream + "_bytes"]) == process[stream + "_truncated"],
                        f"inconsistent truncation of {stream}",
                    )
                    require(len(payload) <= process[stream + "_bytes"], f"extra bytes in {stream}")
        require(test["duration_us"] == duration, "bad duration sum")
    failed = statuses["failed"] + (statuses["flaky"] if settings["fail_flaky"] else 0)
    errors = statuses["error"] + statuses["cancelled"]
    skipped = statuses["listed"] + statuses["skipped"] + statuses["ignored"]
    if report["exit_code"] == 0:
        require(not (failed or errors or report["problem"]), "unexplained success")
        if report["command"] == "verify":
            build = report["build"] or {}
            audit = report.get("audit") or {}
            require(build.get("status") == "built" or audit.get("status") == "checked", "no proof evidence")
            theorems = build.get("theorem_targets", {})
            checks = build.get("theorem_checks", [])
            require(set(theorems) <= set(build.get("targets", [])), "unexpected theorem target")
            require([c["target"] for c in checks] == sorted(theorems), "incomplete theorem checks")
            require(all(c["crate"] == theorems[c["target"]] for c in checks), "theorem crate mismatch")
    if report["exit_code"] == 1:
        require(failed, "exit 1 without a failure")
    if report["command"] == "targets":
        require(not tests, "configuration inspection started tests")
        build = report["build"] or {}
        if not report["problem"] or build.get("status") == "inspected":
            require(build["status"] == "inspected", "inspection does not attest a build")
            items = build["inspections"]
            require([item["label"] for item in items] == build["targets"], "inspections do not cover targets")
            if report["exit_code"] not in (129, 130, 143):
                blocked = any(item["status"] == "blocked" for item in items)
                require(report["exit_code"] == (6 if blocked else 0), "inconsistent inspection")
    if report["command"] == "merge" and report["problem"] is None:
        shards = report["merge"]["shards"]
        require([s["index"] for s in shards] == list(range(len(shards))), "partition index gap")
        sizes = Counter(int(t["id"], 16) % len(shards) for t in tests)
        require(all(s["selected"] == sizes[s["index"]] for s in shards), "incorrect partition size")
        require(max(s["exit_code"] for s in shards) == report["exit_code"], "incoherent merged status")
        require(summary["matched"] == len(tests), "incomplete shard union")
        require(report["build"] is None, "merge must not imply a new build")
    if report["exit_code"] in (4, 6):
        require(report["problem"] and not tests, "invalid compile or proof refusal")
    extra = int(bool(report["problem"] or (report["exit_code"] and not (failed or errors))))
    return (len(tests) + extra, failed, errors + extra, skipped)


def check_xml(xmlfile, expected):
    root = ET.parse(xmlfile).getroot()
    require(root.tag == "testsuites", "unexpected JUnit root")
    keys = ("tests", "failures", "errors", "skipped")
    require(tuple(int(root.get(k)) for k in keys) == expected, "JUnit and JSON totals differ")
    for node in [root, *root.findall("testsuite")]:
        cases = node.findall(".//testcase")
        observed = (
            len(cases),
            *(sum(t.find(tag) is not None for t in cases) for tag in ("failure", "error", "skipped")),
        )
        require(observed == tuple(int(node.get(k)) for k in keys), "JUnit children disagree with total")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    schema = json.loads((ROOT / "docs/report.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    check = Draft202012Validator(schema)
    reports = pairs = 0
    for path in sorted(args.directory.glob("*.json")):
        record = json.loads(path.read_bytes())
        if {"system", "warmups", "repeat"} <= record.keys() and {
            "compatibility",
            "proved",
            "stress",
        } & record.keys():
            print(f"benchmark (separate format)  {path.name}")
            continue
        try:
            check.validate(record)
            totals = check_record(record)
            reports += 1
            xmlfile = path.with_suffix(".xml")
            if xmlfile.exists():
                check_xml(xmlfile, totals)
                pairs += 1
        except Exception as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
        print(f"{path.name}  {record['command']}  exit {record['exit_code']}  {len(record['tests'])} cases")
    require(reports, "no reports found")
    print(f"Checked {reports} JSON reports and {pairs} JUnit pairs")


if __name__ == "__main__":
    main()
