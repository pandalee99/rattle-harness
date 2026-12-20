#!/usr/bin/env python3
"""Replay the Rattle engine's generated proof caches with both AnTT kernels.

This release check is specific to the pinned build graph. Use the CLI's
verify --antt for a source audit of standalone libraries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

import materialize

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import audit  # noqa: E402
from common import Problem, decode_json, regular_input  # noqa: E402

LAWS = """exit-success single-redirect accepted-signal accepted-only-after-pass
missing-evidence-is-terminal accepted-is-in-budget retry-requires-open-pool no-premature-stop
merge-success merge-commutes merge-associates accepted-observation
initial-bound current-only advance-progress no-event-replay retry-and-redirect"""
DECISIONS = """on_exit on_panic on_signal belongs slots retry in_budget decide halt
exit_code merge_code valid_status observe advance"""
CLAIMS = [
    *("Rattle-policy-crate-proofs." + law for law in LAWS.split()),
    *("Rattle-policy-crate-theorems." + fn for fn in DECISIONS.split()),
    "Rattle-policy-crate-link.theorem",
    "Rattle-policy-crate-typing.typed",
    "Rattle-catalog-crate-theorems.hex_pair",
    "Rattle-catalog-crate-theorems.checks-aligned",
    "Rattle-catalog-crate-theorems.checks-fixed",
    "Rattle-catalog-crate-theorems.checks-header",
    "Rattle-catalog-crate-theorems.checks-matches_at",
    "Rattle-catalog-crate-theorems.checks-matches_module",
    "Rattle-catalog-crate-link.theorem",
    "Rattle-catalog-crate-typing.typed",
    "Rattle-rattle_core-crate-theorems.plan-collect",
    "Rattle-rattle_core-crate-theorems.wire-event",
    "Rattle-rattle_core-crate-theorems.run-classify",
    "Rattle-rattle_core-crate-theorems.run-execute",
    "Rattle-rattle_core-crate-theorems.merge-verify",
    "Rattle-rattle_core-crate-theorems.drive",
    "Rattle-rattle_core-crate-theorems.main",
    "Rattle-rattle_core-crate-link.theorem",
    "Program.theorem",
]
# The same declaration allowance as rattle/bootstrap/recheck/recheck.sh.
# A *dependency* on either axiom is fatal for each of the claims above.
DECLARATIONS = ["Prim.Axiom.lem", "Prim.Axiom.ac"]
EXTENSIONS = ["nat", "char", "string"]


def build(log):
    target = "//engine:rattle_core"
    command = [
        os.environ.get("BAZEL", "bazel"),
        "build",
        "--build",
        "--run_validations",
        "--define=checked=off",
        "--output_groups=default,_hidden_top_level_INTERNAL_",
        "--nobuild_tests_only",
        "--remote_download_outputs=all",
        f"--build_event_json_file={log}",
    ]
    if os.environ.get("RATTLE_SOURCE"):
        command.append(f"--override_module=rattle={Path(os.environ['RATTLE_SOURCE']).resolve() / 'rattle'}")
    subprocess.run([*command, target], cwd=ROOT, check=True, stdout=sys.stderr)
    with log.open("rb") as stream:
        [(product, _)] = materialize.outputs(stream, {(target, "default", "engine/rattle_core"): None})
    uri = urlsplit(product["uri"])
    if uri.scheme != "file" or uri.netloc or not uri.path.startswith("/"):
        raise Problem("the engine and all proof caches must be local")
    path = Path(unquote(uri.path))
    return path, product["digest"]


def caches(bin_dir):
    # Dependency order is the order of the theorem inputs to RattleVerdict.
    external = bin_dir / "external/rattle+"
    yield external / "bazel/checked_linux_logic"
    for lib in "core os access global alloc heap std".split():
        for phase in ("contracts", "theorem"):
            yield external / "library" / lib / f"{lib}.{phase}.cache"
    for lib in ("catalog", "policy"):
        for phase in ("contracts", "theorem", "typing"):
            yield bin_dir / lib / f"{lib}.{phase}.cache"
    yield bin_dir / "engine/rattle_core.theorem.cache"
    yield bin_dir / "engine/rattle_core.verdict.cache"


def reconcile(output, inputs):
    return {
        **audit.kernel_summary(output, inputs, EXTENSIONS),
        "caches": len(inputs),
        "native_extensions": EXTENSIONS,
        "allowed_declarations": DECLARATIONS,
        "axioms_used_by_selected_claims": [],
        **audit.statement_hashes(output, CLAIMS),
    }


def run(options, work):
    product, digest = build(work / "events")
    base = product.parent.parent
    if product != base / "engine/rattle_core":
        raise Problem("unexpected output location")
    paths = [cache.relative_to(base) for cache in caches(base)]
    for cache in paths:
        if not (base / cache).is_dir() or not any((base / cache).glob("*.oantt")):
            raise Problem(f"missing proof cache {cache}")
    os.environ.setdefault("RATTLE_SOURCE", str(ROOT.parent / "rattle"))
    checker = audit._tool("antt-core")
    command = [
        str(Path(checker).resolve()) if "/" in checker else checker,
        "--kernel",
        "both",
        "-j",
        "8",
        "--hashes",
        "--step-limit",
        "400000000000",
        "--memory-limit",
        "64GiB",
        "--arena-nodes",
        "4000000000",
        "--allow-native-ext",
        ",".join(EXTENSIONS),
        "--allow-axioms",
        ",".join(DECLARATIONS),
    ]
    for claim in CLAIMS:
        command.extend(["--show", claim])
    output = options.log or work / "listing"
    with output.open("xb") as stream:
        subprocess.run([*command, *paths], cwd=base, check=True, stdout=stream)
    result = reconcile(output.read_text(encoding="utf-8"), paths)
    if not re.fullmatch("[0-9a-f]{64}", digest) or any(
        hashlib.sha256(path.read_bytes()).hexdigest() != digest
        for path in (product, product.with_suffix(".verdict"))
    ):
        raise Problem("the engine, the verdict output and the build event disagree")
    result["engine_sha256"] = digest
    if options.expect:
        with regular_input(options.expect) as stream:
            expected = decode_json(stream.read())
        if set(expected) != {"statements", "content_sha256", "native_extensions"} or any(
            result[key] != value for key, value in expected.items()
        ):
            raise Problem("generated statements or dependencies differ from the reviewed baseline")
    print(json.dumps(result, sort_keys=True, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, help="also keep the kernel listing in a new file")
    parser.add_argument(
        "--expect", type=Path, help="require a reviewed set of statement and dependency hashes"
    )
    try:
        with tempfile.TemporaryDirectory() as scratch:
            run(parser.parse_args(), Path(scratch))
    except (OSError, KeyError, TypeError, ValueError, Problem, subprocess.CalledProcessError) as exc:
        sys.exit(f"cannot recheck Rattle engine: {exc}")


if __name__ == "__main__":
    main()
