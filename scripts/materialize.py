"""Copy a known set of build products from the same invocation's Bazel event stream."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from builds import build_events  # noqa: E402

# (target, output group, file name) -> (release name, mode)
LEDGER = "//examples/ledger:ledger_test"
OUTPUTS = {
    "tools": {
        ("//:rt-guard", "default", "rt-guard"): ("rt-guard", 0o755),
        ("//engine:rattle_core", "default", "engine/rattle_core"): ("rattle_core", 0o755),
    },
    "ledger": {
        (LEDGER, "rattle_suite", "examples/ledger/ledger.tests.test-list"): ("ledger.test-list", 0o644),
        (LEDGER, "rattle_suite", "examples/ledger/ledger_test_native_harness"): ("ledger-plain", 0o755),
        (LEDGER, "rattle_suite", "examples/ledger/ledger_test_native_io_harness"): ("ledger-io", 0o755),
    },
}


def outputs(events, requested):
    sets, groups = {}, {}
    # Exhaust the stream and validate buildFinished before returning any artifacts.
    for event in build_events(events):
        key = event["id"]
        if "namedSet" in key:
            identifier = key["namedSet"]["id"]
            if identifier in sets or not isinstance(event.get("namedSetOfFiles"), dict):
                raise ValueError(f"invalid or duplicate named set {identifier}")
            sets[identifier] = event["namedSetOfFiles"]
        target = key.get("targetCompleted", {})
        if target.get("aspect") or not event.get("completed", {}).get("success"):
            continue
        for group in event["completed"].get("outputGroup", []):
            pair = target["label"], group["name"]
            if pair in groups:
                raise ValueError(f"ambiguous Bazel outputs for {pair}")
            groups[pair] = group
    for (label, group, name), destination in requested.items():
        output = groups[label, group]
        if output.get("incomplete"):
            raise ValueError(f"incomplete {group} outputs for {label}")
        # Bazel supports inline_only and both as well as named sets.
        # In both mode count a file once and reconcile the two records.
        inline = [file for file in output.get("inlineFiles", []) if file["name"] == name]
        pending = [output]
        seen, files = set(), []
        while pending:
            item = pending.pop()
            files.extend(file for file in item.get("files", []) if file["name"] == name)
            for ref in item.get("fileSets", []):
                if ref["id"] not in seen:
                    seen.add(ref["id"])
                    pending.append(sets[ref["id"]])
        if output.get("fileSets"):
            if output.get("inlineFiles") and inline != files:
                raise ValueError(f"conflicting inline and named files for {name}")
        else:
            files.extend(inline)
        if len(files) != 1:
            raise ValueError(f"expected one {name} in {group} of {label}, found {len(files)}")
        yield files[0], destination


def materialize(events, requested, destination):
    destination.mkdir(parents=True, exist_ok=True)
    # Check the digest *after* copying. The bazel-bin symlink and even the
    # contents of an execroot can change between commands in a busy checkout.
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        for item, (name, mode) in outputs(events, requested):
            uri = urlsplit(item["uri"])
            if uri.scheme != "file" or uri.netloc or not uri.path.startswith("/"):
                raise ValueError(f"{name} was not downloaded locally")
            path = Path(scratch) / name
            checksum = hashlib.sha256()
            with open(unquote(uri.path), "rb") as source, path.open("xb") as copy:
                while chunk := source.read(1024 * 1024):
                    checksum.update(chunk)
                    copy.write(chunk)
            if checksum.hexdigest() != item["digest"]:
                raise ValueError(f"{name} differs from the Bazel build event SHA-256")
            path.chmod(mode)
        for name, _ in requested.values():
            os.replace(Path(scratch) / name, destination / name)


if __name__ == "__main__":
    try:
        _, profile, log, folder = sys.argv
        with open(log, "rb") as stream:
            materialize(stream, OUTPUTS[profile], Path(folder))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        sys.exit(f"could not stage Bazel outputs: {exc}")
