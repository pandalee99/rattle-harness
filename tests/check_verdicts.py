"""Reconcile a clean Bazel 9 execution log with the unpacked Linux release.

Use a fresh output base and no action cache hits. This checks provenance
from the compiler's output through publication and packaging. It does not
itself check a theorem or establish that the compiler is correct.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

ENGINE = "//engine:rattle_core"
LEDGER = "//examples/ledger:ledger_test_native"
TESTS = ("//policy:policy_test", "//catalog:catalog_test", "//engine:rattle_core_test", LEDGER)
REQUIRED = {ENGINE} | {target + suffix for target in TESTS for suffix in ("_harness", "_io_harness")}
PACKAGED = {
    ENGINE: "libexec/rattle-test/rattle_core",
    LEDGER + "_harness": "demo/ledger-plain",
    LEDGER + "_io_harness": "demo/ledger-io",
}


def records(stream):
    # Bazel emits a series of pretty-printed, adjacent JSON objects. Never
    # retain the entire execution log, which includes all dependency inputs.
    buffer = []
    for line in stream:
        if line.startswith("}{"):
            buffer.append("}")
            yield json.loads("".join(buffer))
            buffer = [line[1:]]
        else:
            buffer.append(line)
        if line.rstrip() == "}":
            yield json.loads("".join(buffer))
            buffer.clear()
    if buffer:
        yield json.loads("".join(buffer))


def digest(file):
    record = file["digest"]
    if record["hashFunctionName"].replace("-", "") != "SHA256" or not re.fullmatch(
        r"[a-f0-9]{64}", record["hash"]
    ):
        raise ValueError(f"missing SHA-256 digest of {file['path']}")
    return {"sha256": record["hash"], "bytes": int(record["sizeBytes"])}


def audit(events, release):
    verdicts, published, theorems = {}, {}, {}
    for event in events:
        label = event.get("targetLabel")
        step = event["mnemonic"]
        if label not in REQUIRED or step not in ("RattleVerdict", "RattlePublish"):
            continue
        if event["exitCode"] or event["status"] or event["cacheHit"]:
            raise ValueError(f"{label} needs a fresh, successful {step}")
        dst = verdicts if step == "RattleVerdict" else published
        if label in dst:
            raise ValueError(f"ambiguous {step} of {label}")
        # The verdict action also emits a directory of proof caches. Bazel
        # lists each file of that tree beside the program in the execution log.
        base = "/" + label.split(":")[1]
        suffix = base + (".verdict" if step == "RattleVerdict" else "")
        [output] = (file for file in event["actualOutputs"] if file["path"].endswith(suffix))
        dst[label] = digest(output)
        if step == "RattlePublish":
            [source] = (file for file in event["inputs"] if file["path"] == output["path"] + ".verdict")
            if digest(source) != published[label]:
                raise ValueError(f"{label} changed during publication")
        if step == "RattleVerdict":
            files = [
                file
                for file in event["inputs"]
                if file["path"].endswith((".theorem", ".typing", ".linked-theorem"))
            ]
            if not any(file["path"].endswith(base + ".theorem") for file in files):
                raise ValueError(f"no program theorem for {label}")
            theorems[label] = {file["path"]: digest(file) for file in files}
    missing = (REQUIRED - verdicts.keys()) | (REQUIRED - published.keys())
    if missing:
        raise ValueError(f"missing publication data for {sorted(missing)}")
    for label, verdict in verdicts.items():
        if verdict != published[label]:
            raise ValueError(f"{label} changed during publication")
        if not verdict["bytes"] and not label.endswith("_io_harness"):
            raise ValueError(f"{label} has an empty executable")
    for label, name in PACKAGED.items():
        data = (release / name).read_bytes()
        if not data or published[label] != {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}:
            raise ValueError(f"release file {name} differs from the verdict")
    return {"verdicts": verdicts, "theorem_inputs": theorems, "checked_release_files": PACKAGED}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("execution_log", type=Path)
    parser.add_argument("unpacked_release", type=Path)
    args = parser.parse_args()
    with args.execution_log.open(encoding="utf-8") as stream:
        result = audit(records(stream), args.unpacked_release)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
