"""Bazel graph adapter. Never parse BUILD files or scan source for #[test]."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
from pathlib import Path

import reports
from common import Problem, Suite, check_processor, decode_json, regular_input, usage
from tools import invoke

TEST_RULES = {"_crate_test", "_rattle_harness_test"}
QUERY_KIND = '"^(_crate_test|_rattle_harness_test) rule$"'
THEOREM_KIND = '"^_theorem_test rule$"'
PROOF_STEPS = {
    "RattleLogic",
    "RattleContracts",
    "RattleTheorem",
    "RattleTyping",
    "RattleVerdict",
    "AnttCheck",
}
COMPILE_STEPS = {
    "RattleInterface",
    "RattleCodegenInterface",
    "RattleTestList",
    "RattleBodies",
    "RattleObject",
    "RattleLink",
    "RattleMir",
    "RattleBuild",
    "RattleImports",
}
# Rattle's frontend may surface errors while computing proof inputs as well.
PROOF_ERROR = re.compile(
    r"has goals that|no proof can be generated|\.antt:\d+:\d+:|"
    r"doesn.t prove|failed to prove|unanswered goal|\bproof obligation",
    re.I,
)
SOURCE_ERROR = re.compile(
    r"\.r[ts]:\d+:\d+:[^\n]*(?:error|expected|unknown|unresolved)|"
    r"cannot find (?:a |the )?(?:name|value|type)|syntax error|unclosed delimiter",
    re.I,
)
SYSTEM_ERROR = re.compile(
    r"out of memory|no space left on device|permission denied|timed out|"
    r"segmentation fault|internal compiler error|failed to fetch|outofmemoryerror|"
    r"failed to start|lost remote|action failed to execute|killed by signal",
    re.I,
)


def label(text):
    return text[2:] if text.startswith("@@//") else text


def _run(a, interrupt, verb, *words):
    cmd = [a.bazel, verb, "--color=no", "--curses=no", "--noshow_progress"]
    if verb in ("query", "cquery"):
        # Custom query display preferences must not hide proof options,
        # implicit AnTT tools or tags on targets discovered by a pattern.
        cmd.extend(["--proto:output_rule_attrs=all", "--proto:default_values", "--proto:flatten_selects"])
        cmd.append("--noline_terminator_null")
    if verb in ("cquery", "build"):
        # cquery inherits "test" lines in .bazelrc, build does not. In
        # particular upstream sets a custom --test_timeout there. Neither
        # command executes tests. Normalize this one runner-only option and
        # still require identical configurations, including select() flags.
        # auto enables the default Linux runfiles tree without invalidating
        # analysis between unmodified Bazel builds and CLI invocations.
        cmd.extend(
            [
                "--test_timeout=-1",
                "--build_runfile_manifests",
                "--build_runfile_links",
                "--enable_runfiles=auto",
            ]
        )
    if os.environ.get("RATTLE_SOURCE"):
        source = Path(os.environ["RATTLE_SOURCE"]).resolve() / "rattle"
        cmd.append(f"--override_module=rattle={source}")
    cmd.extend(words)
    code, output, log = invoke(a, interrupt, cmd, f"bazel {verb}")
    if code and verb != "build":
        refused = re.search(r"^Error in fail: rattle-harness: proof_configuration (\S+) (.+)$", log, re.M)
        if refused:
            target = label(refused[1])
            raise Problem(f"{target} {refused[2]}", 6, "proof_configuration", target=target, log=log)
        raise Problem(f"bazel {verb} failed (exit {code})", log=log)
    return code, output, log


def _attr(rule, key):
    for attr in rule["attribute"]:
        if attr["name"] == key:
            return attr
    return {}


def _text(rule, key):
    return _attr(rule, key).get("stringValue", "")


def _items(rule, key):
    return _attr(rule, key).get("stringListValue", [])


def _require_options(rule, options):
    for key, kind in options.items():
        attr = _attr(rule, key)
        if attr.get("type") != kind or (kind == "BOOLEAN" and type(attr.get("booleanValue")) is not bool):
            raise Problem(
                f"{label(rule['name'])} is missing the configured proof option {key}",
                6,
                "proof_configuration",
                target=label(rule["name"]),
            )


def _check_complete(rule):
    if rule["ruleClass"] not in ("_library", "_binary"):
        raise Problem(
            f"{label(rule['name'])} requires a foreign or conditional verdict",
            6,
            "proof_configuration",
            target=label(rule["name"]),
        )
    _require_options(
        rule,
        {
            "proved": "BOOLEAN",
            "proves_on_build": "BOOLEAN",
            "sliced": "BOOLEAN",
            "unproved": "STRING_LIST",
            "axioms": "STRING_LIST",
            "with_tests": "LABEL",
            "shims": "LABEL",
            "processor": "STRING",
        },
    )
    if _text(rule, "shims"):
        raise Problem(
            f"{label(rule['name'])} links foreign code with assumed contracts",
            6,
            "proof_configuration",
            target=label(rule["name"]),
        )
    if _items(rule, "axioms"):
        raise Problem(
            f"{label(rule['name'])} declares additional axioms",
            6,
            "proof_configuration",
            target=label(rule["name"]),
        )
    if (
        not _attr(rule, "proved").get("booleanValue")
        or _items(rule, "unproved")
        or _attr(rule, "sliced").get("booleanValue")
    ):
        raise Problem(
            f"{label(rule['name'])} does not request a complete proof",
            6,
            "proof_configuration",
            target=label(rule["name"]),
        )


def _check_proved(rule):
    _check_complete(rule)
    if not _attr(rule, "proves_on_build")["booleanValue"]:
        raise Problem(
            f"{label(rule['name'])} defers its proofs to another target",
            6,
            "proof_configuration",
            target=label(rule["name"]),
        )


def _check_crate(rule, graph):
    _check_proved(rule)
    companion = _text(rule, "with_tests")
    if companion:
        if companion not in graph:
            raise Problem(f"missing proof companion {companion}")
        _check_proved(graph[companion])


def _antt(rule):
    # Both antt.bzl and rules.bzl name their internal rule _library.
    return (
        rule["ruleClass"] == "_library"
        and _text(rule, "$check").endswith("//bazel:check_antt.sh")
        and bool(_text(rule, "project"))
        and bool(_text(rule, "$antt"))
    )


def _check_target(rule, graph, *, inspect_only):
    if rule["ruleClass"] == "_theorem_test":
        # This upstream rule explicitly requests ProofInfo.theorem. It
        # proves just the named crate, even if ordinary builds defer it.
        _require_options(rule, {"crate": "LABEL"})
        crate = graph.get(_text(rule, "crate"))
        if not crate or crate["ruleClass"] != "_library":
            raise Problem(
                f"{label(rule['name'])} needs a Rattle library theorem",
                6,
                "proof_configuration",
                target=label(rule["name"]),
            )
        _check_complete(crate)
        rule["_deferred"] = not _attr(crate, "proves_on_build")["booleanValue"]
        return
    if _antt(rule):
        _require_options(rule, {"axioms": "STRING_LIST", "srcs": "LABEL_LIST"})
        if _items(rule, "axioms") or not _items(rule, "srcs"):
            raise Problem(
                f"{label(rule['name'])} needs AnTT sources and no extra axioms",
                6,
                "proof_configuration",
                target=label(rule["name"]),
            )
        return
    if rule["ruleClass"] not in TEST_RULES:
        _check_crate(rule, graph)
        return
    crate = _text(rule, "crate")
    if not crate or crate not in graph:
        raise Problem(f"missing test crate for {rule['name']}")
    _check_crate(graph[crate], graph)
    for key, root in (("harness", "plain.rt"), ("io_harness", "with_io.rt")):
        harness = graph.get(_text(rule, key))
        if not harness:
            raise Problem(f"missing {key} for {rule['name']}")
        _check_crate(harness, graph)
        if not inspect_only and _text(harness, "processor").startswith("x86-64-v4"):
            check_processor(_text(harness, "processor"))
        if not _text(harness, "root").endswith("//bazel/harness:" + root) or crate not in _items(
            harness, "deps"
        ):
            raise Problem(f"{rule['name']} has a mismatched {key}")


def _patterns(targets):
    for target in targets:
        if (
            not target
            or '"' in target
            or "\\" in target
            or any(ord(c) < 32 for c in target)
            or target.startswith("-")
        ):
            raise usage(f"invalid Bazel target {target!r}")
    return "set(" + " ".join('"' + t + '"' for t in targets) + ")"


def _foreign_assumptions(a, interrupt, libraries):
    # An ordinary program verdict already rejects a dependency with shims.
    # Standalone libraries have no such verdict. Inspect the transitive
    # provider, including dependencies introduced only by the .tests variant.
    expr = (
        "json.encode([str(target.label), [p.crates.to_list() "
        "for k,p in providers(target).items() "
        'if k.endswith("//bazel:foreign.bzl%ForeignInfo")]])'
    )
    _, raw, _ = _run(
        a,
        interrupt,
        "cquery",
        "--consistent_labels",
        "--define=checked=off",
        "--run_validations",
        "--output=starlark",
        "--starlark:expr=" + expr,
        _patterns(sorted(libraries)),
    )
    seen, blocked = set(), {}
    for line in raw.splitlines():
        name, records = decode_json(line)
        key = label(name)
        if key in seen or key not in libraries or len(records) != 1 or not isinstance(records[0], list):
            raise Problem(f"ambiguous foreign dependency information for {key}")
        if records[0]:
            blocked[key] = f"{key} assumes foreign contracts in {', '.join(sorted(records[0]))}"
        seen.add(key)
    if seen != libraries:
        raise Problem("Bazel did not return foreign dependency information for every requested library")
    return blocked


def _configured(a, interrupt, selected):
    # Unconfigured query merges select() branches. Inspect the proof and
    # dispatch attributes in the same configuration as the requested build.
    scope = _patterns(sorted(selected))
    expression = (
        f"let s = {scope} in let t = kind({QUERY_KIND}, $s) in let r = $s "
        "union labels(crate, $t) union labels(harness, $t) union labels(io_harness, $t) "
        'in $r union labels(with_tests, attr("proved", ".*", $r))'
    )
    if any(t["ruleClass"] == "_theorem_test" for t in selected.values()):
        expression += f" union labels(crate, kind({THEOREM_KIND}, $s))"
    _, raw, _ = _run(
        a,
        interrupt,
        "cquery",
        "--consistent_labels",
        "--define=checked=off",
        "--run_validations",
        "--output=jsonproto",
        "--proto:include_configurations",
        expression,
    )
    graph = {}
    for item in decode_json(raw)["results"]:
        rule = item["target"]["rule"]
        name = rule["name"]
        checksum = item["configuration"]["checksum"]
        if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
            raise Problem(f"missing Bazel configuration for {label(name)}")
        rule["_configuration"] = checksum
        if name in graph and (
            rule["attribute"] != graph[name]["attribute"] or checksum != graph[name]["_configuration"]
        ):
            raise Problem(f"ambiguous configurations for {label(name)}")
        graph[name] = rule
    rules = {label(k): v for k, v in graph.items() if label(k) in selected}
    if rules.keys() != selected.keys():
        raise Problem("Bazel did not configure every requested target")
    libraries = set()
    for key in sorted(rules):
        rule = rules[key]
        if rule["ruleClass"] != selected[key]["ruleClass"]:
            raise Problem(f"Bazel returned a different rule for {key}")
        try:
            _check_target(rule, graph, inspect_only=a.command == "targets")
        except Problem as exc:
            if exc.kind != "proof_configuration":
                raise
            if a.command != "targets":
                if len(rules) > 1 and a.command in ("list", "run", "rerun"):
                    raise Problem(
                        f"{exc}. Use 'rattle-test targets' to inspect test configurations.",
                        exc.code,
                        exc.kind,
                        target=exc.target,
                    ) from exc
                raise
            rule["_blocker"] = {"dependency": exc.target, "reason": str(exc)}
            continue
        if rule["ruleClass"] == "_theorem_test":
            libraries.add(label(_text(rule, "crate")))
        elif rule["ruleClass"] in ("_library", "_binary") and not _antt(rule):
            if rule["ruleClass"] == "_library":
                libraries.add(key)
            if companion := _text(rule, "with_tests"):
                libraries.add(label(companion))
    if libraries:
        blocked = _foreign_assumptions(a, interrupt, libraries)
        if blocked and a.command != "targets":
            crate = min(blocked)
            raise Problem(blocked[crate], 6, "proof_configuration", target=crate)
        if blocked:
            for rule in rules.values():
                crate = label(_text(rule, "crate"))
                if crate in blocked and "_blocker" not in rule:
                    rule["_blocker"] = {"dependency": crate, "reason": blocked[crate]}
    return rules


def discover(a, interrupt):
    requested = a.targets or ["//..."]
    scope = _patterns(requested)
    theorems = getattr(a, "theorems", False)
    query = f"kind({THEOREM_KIND if theorems else QUERY_KIND}, {scope})"
    # Library, binary and theorem_test labels are explicit inputs to verify. Wildcards
    # discover test rules, avoiding generated harnesses and private .tests crates.
    explicit = [t for t in requested if "..." not in t and not t.endswith((":*", ":all"))]
    if explicit:
        query += " union " + _patterns(explicit)
    if a.command == "verify" and not theorems:
        query += f' union labels(library,kind("^_checked_test rule$", {scope}))'
    _, raw, _ = _run(a, interrupt, "query", "--consistent_labels", "--output=streamed_jsonproto", query)
    try:
        graph = {}
        for line in raw.splitlines():
            item = decode_json(line)
            if "rule" in item:
                graph[item["rule"]["name"]] = item["rule"]
        exact = {label(t) for t in explicit}
        if explicit and any(
            t.startswith(("@", ":")) or ":" not in t or not t.startswith("//") for t in explicit
        ):
            _, canonical, _ = _run(
                a, interrupt, "query", "--consistent_labels", "--output=label", _patterns(explicit)
            )
            exact = {label(t) for t in canonical.splitlines()}
        if a.command == "verify" and not theorems:
            # antt_library generates a companion <name>_test that points
            # to the checked library. Accept either spelling explicitly.
            for name, rule in graph.items():
                if label(name) in exact and rule["ruleClass"] == "_checked_test":
                    exact.remove(label(name))
                    exact.add(label(_text(rule, "library")))
        selected = {}
        for name, rule in graph.items():
            key = label(name)
            if theorems:
                # Most upstream compiler theorem targets are manual. Their
                # inclusion requires this opt-in or an exact verify label.
                if rule["ruleClass"] == "_theorem_test":
                    selected[key] = rule
                continue
            if key not in exact and set(_items(rule, "tags")) & {"manual", "rattle-harness-internal"}:
                continue
            named = key in exact and rule["ruleClass"] in ("_library", "_binary", "_theorem_test")
            if rule["ruleClass"] in TEST_RULES or (a.command == "verify" and (named or _antt(rule))):
                selected[key] = rule
        for missing in sorted(exact - selected.keys()):
            raise usage(f"{missing} is not a supported target for {a.command}")
        return _configured(a, interrupt, selected) if selected else {}
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise Problem(f"invalid Bazel query response: {exc}") from exc


def build_events(lines):
    """Consume the entire Bazel 9 JSON stream before using any collected outputs.

    A target can complete successfully *before* its ValidateTarget aspect
    fails. buildFinished describes the invocation. lastMessage can appear
    later, on a progress, log or metrics event.
    """
    finished = None
    last = failed = False
    for number, line in enumerate(lines, 1):
        if last:
            raise ValueError("Bazel event after lastMessage")
        try:
            event = decode_json(line)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"invalid Bazel event JSON at line {number}: {exc}") from exc
        key = event.get("id") if isinstance(event, dict) else None
        if not isinstance(key, dict) or len(key) != 1 or not isinstance(next(iter(key.values())), dict):
            raise ValueError(f"invalid Bazel event ID at line {number}")
        payloads = event.keys() - {"id", "children", "lastMessage"}
        if len(payloads) != 1 or not isinstance(event[next(iter(payloads))], dict):
            raise ValueError(f"invalid Bazel event payload at line {number}")
        last = event.get("lastMessage", False)
        if type(last) is not bool:
            raise ValueError(f"invalid lastMessage at line {number}")
        if "aborted" in event and ("targetCompleted" in key or "actionCompleted" in key):
            # A failed build can abort unfinished validation aspects before
            # reporting all failed actions. Keep reading for diagnostics.
            failed = True
            continue
        if "buildFinished" in key or "finished" in event:
            if finished is not None:
                raise ValueError("duplicate Bazel buildFinished event")
            if key != {"buildFinished": {}} or "finished" not in event:
                raise ValueError(f"invalid Bazel buildFinished event at line {number}")
            finished = event["finished"]
        for identifier, payload in (("actionCompleted", "action"), ("targetCompleted", "completed")):
            if identifier in key or payload in event:
                if identifier not in key or payload not in event:
                    raise ValueError(f"invalid Bazel {identifier} event at line {number}")
                detail = event[payload]
                if detail.get("success") is not True or "failureDetail" in detail:
                    failed = True
        if "targetCompleted" in key:
            name = key["targetCompleted"].get("label")
            if not isinstance(name, str) or not name:
                raise ValueError(f"invalid Bazel target at line {number}")
        if "action" in event:
            action = event["action"]
            if not isinstance(action.get("type", ""), str) or type(action.get("exitCode", 0)) is not int:
                raise ValueError(f"invalid Bazel action metadata at line {number}")
            if action.get("exitCode", 0):
                failed = True
        yield event
    if finished is None:
        raise ValueError("missing Bazel buildFinished event")
    if not last:
        raise ValueError("truncated Bazel event stream (missing lastMessage)")
    status = finished.get("exitCode")
    if (
        not isinstance(status, dict)
        or status.get("name") != "SUCCESS"
        or type(status.get("code", 0)) is not int
        or status.get("code", 0) != 0
        or finished.get("overallSuccess") is not True
        or "failureDetail" in finished
    ):
        raise ValueError("buildFinished did not report SUCCESS")
    if failed:
        raise ValueError("a Bazel action, target or validation failed or was aborted")


def _build_events(file):
    actions, completed = [], {}
    try:
        with file.open("rb") as stream:
            for event in build_events(stream):
                target = event["id"].get("targetCompleted")
                if target and not target.get("aspect") and event["completed"].get("success") is True:
                    completed.setdefault(label(target["label"]), set()).add(
                        target.get("configuration", {}).get("id")
                    )
                action = event.get("action")
                if action and action.get("success") is not True:
                    identity = event["id"]["actionCompleted"]
                    actions.append(
                        {
                            "type": action.get("type", ""),
                            "target": label(identity.get("label", "")),
                            "exit_code": action.get("exitCode"),
                        }
                    )
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        # Keep the available diagnostics even if a failed build cut the stream short.
        return actions, completed, str(exc)
    return actions, completed, None


def classify_build(actions, log):
    names = {item["type"] for item in actions}
    if SYSTEM_ERROR.search(log) or any(
        (item["exit_code"] or 0) in (126, 127, 132, 134, 137, 139, 143) for item in actions
    ):
        return 3, "infrastructure"
    if PROOF_ERROR.search(log):
        return 6, "proof"
    if SOURCE_ERROR.search(log) or names & COMPILE_STEPS:
        return 4, "compile"
    if names & PROOF_STEPS:
        return 6, "proof"
    return 3, "infrastructure"


def _build(a, interrupt, labels, build, *, rules=None):
    with tempfile.TemporaryDirectory(prefix="rattle-build-") as tmp:
        bep = Path(tmp) / "events.jsonl"
        code, _, log = _run(
            a,
            interrupt,
            "build",
            "--build",
            "--nobuild_tests_only",
            # Bazel 9 stores an executable's runfiles tree in this hidden
            # group. "default" alone can build just a launcher script.
            "--output_groups=default,_hidden_top_level_INTERNAL_",
            "--define=checked=off",
            "--run_validations",
            "--remote_download_outputs=all",
            f"--build_event_json_file={bep}",
            *labels,
        )
        actions, completed, error = _build_events(bep)
        if code or error is not None:
            build["failed_actions"] = actions
            target = next((item["target"] for item in actions if item["target"]), "")
            if not code:
                raise Problem(
                    f"Bazel launcher exited successfully but the build evidence is invalid: {error}. "
                    "Check that any Bazel wrapper preserves the exit status.",
                    target=target,
                    log=log,
                )
            exit_code, kind = classify_build(actions, log)
            raise Problem(
                f"{kind} failure in bazel build (exit {code})", exit_code, kind, log=log, target=target
            )
        missing = set(labels) - completed.keys()
        if missing:
            raise Problem("no successful Bazel completion event for " + ", ".join(sorted(missing)), log=log)
        # A cquery-specific option in a user's .bazelrc can point select()
        # at a different proof policy. Never accept success by label alone.
        for name, checksum in build["configuration_ids"].items():
            if completed[name] != {checksum}:
                raise Problem(
                    f"{name} was built with a different or missing configuration. "
                    "Use the same Bazel build options for cquery and build.",
                    6,
                    "proof_configuration",
                    target=name,
                    log=log,
                )
    if targets := build.get("theorem_targets"):
        build["theorem_checks"] = _theorem_checks(a, interrupt, targets, rules)
    build["status"] = "built"


def _execution_root(a, interrupt):
    _, path, _ = _run(a, interrupt, "info", "execution_root")
    root = Path(path.strip())
    if not root.is_absolute():
        raise Problem("Bazel returned no absolute execution root")
    return root


def _relative(path):
    if not isinstance(path, str) or any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError(f"invalid Bazel artifact path {path!r}")
    return path


def _theorem_evidence(root, script, proof, interrupt):
    """Check the exact nonempty file named by the pinned theorem_test rule."""
    path, short, sliced = proof
    executable = root / _relative(script)
    artifact = root / _relative(path)
    if (
        sliced is not False
        or not artifact.name.endswith((".typing", ".theorem"))
        or Path(short).name != artifact.name
    ):
        raise ValueError("expected an unsliced Rattle theorem")
    # External short paths are relative to the _main runfiles directory.
    relative = _relative(short[3:]) if short.startswith("../") else "_main/" + _relative(short)
    link = root / (script + ".runfiles") / relative
    expected = f"#!/bin/sh\ntest -s {short}\n".encode()
    with regular_input(executable) as source:
        if source.read(len(expected) + 1) != expected:
            raise ValueError("unexpected theorem_test launcher")
    digest = hashlib.sha256()
    size = 0
    with regular_input(artifact) as source:
        before = os.fstat(source.fileno())
        if not os.path.samestat(before, link.stat()):
            raise ValueError("theorem runfile differs from ProofInfo")
        while chunk := source.read(1 << 20):
            interrupt.check()
            size += len(chunk)
            if size > before.st_size:
                raise ValueError("growing Rattle theorem")
            digest.update(chunk)
        after = os.fstat(source.fileno())
        if (
            not size
            or size != before.st_size
            or size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("empty or changing Rattle theorem")
    return {"artifact": short, "bytes": size, "sha256": digest.hexdigest()}


def _theorem_checks(a, interrupt, targets, rules):
    # Building a shell test alone could leave its proof absent. Tie the
    # configured crate's provider to the actual file checked by the launcher.
    wanted = set(targets) | set(targets.values())
    expr = (
        "json.encode([str(target.label), "
        "[[p.theorem.path, p.theorem.short_path, p.is_sliced] for k,p in providers(target).items() "
        'if k.endswith("//bazel:proofs.bzl%ProofInfo")], [f.path for f in target.files.to_list()][:2], '
        '[f.path for f in providers(target)["DefaultInfo"].default_runfiles.files.to_list()]])'
    )
    _, raw, _ = _run(
        a,
        interrupt,
        "cquery",
        "--consistent_labels",
        "--define=checked=off",
        "--run_validations",
        "--output=starlark",
        "--starlark:expr=" + expr,
        _patterns(sorted(wanted)),
    )
    root = _execution_root(a, interrupt)
    records, checks = {}, []
    try:
        for line in raw.splitlines():
            name, proofs, files, runfiles = decode_json(line)
            key = label(name)
            if key not in wanted or key in records:
                raise ValueError(f"unexpected or duplicate target {key}")
            records[key] = proofs, files, runfiles
        if records.keys() != wanted:
            raise ValueError("incomplete theorem provider information")
        for key, crate in sorted(targets.items()):
            _, (script,), runfiles = records[key]
            (proof,), _, _ = records[crate]
            if len(proof) != 3 or sorted(runfiles) != sorted([script, proof[0]]):
                raise ValueError("theorem_test runfiles disagree with ProofInfo")
            evidence = _theorem_evidence(root, script, proof, interrupt)
            checks.append({"target": key, "crate": crate, "deferred": rules[key]["_deferred"], **evidence})
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise Problem(f"invalid theorem evidence: {exc}") from exc
    return checks


def _runfile(root, files, key, suffix):
    # Resolve package + target, since data can contain the same basename.
    package, name = suffix.split("//", 1)[-1].split(":", 1)
    tail = "/" + (package + "/" if package else "") + name
    possible = [root / f for f in files if f.endswith(tail)]
    if len(possible) != 1:
        raise Problem(f"{key}: expected one runfile for {suffix}, found {len(possible)}")
    return possible[0]


def _artifacts(a, interrupt, rules):
    # Use configured output paths, not the bazel-bin convenience symlink. It
    # need not exist and a different configuration may have changed it.
    expr = (
        "json.encode([str(target.label), [f.path for f in target.files.to_list()], "
        '[f.path for f in providers(target)["DefaultInfo"].default_runfiles.files.to_list()], '
        'getattr(providers(target).get("RunEnvironmentInfo"), "environment", {})])'
    )
    _, raw, _ = _run(
        a,
        interrupt,
        "cquery",
        "--define=checked=off",
        "--run_validations",
        "--output=starlark",
        "--starlark:expr=" + expr,
        _patterns(sorted(rules)),
    )
    root = _execution_root(a, interrupt)
    suites = {}
    for row in raw.splitlines():
        try:
            key, primary, files, environment = decode_json(row)
            key = label(key)
            rule = rules[key]
            if len(primary) != 1 or key in suites:
                raise Problem(f"ambiguous test executable for {key}")
            manifest = _runfile(root, files, key, _text(rule, "crate") + ".test-list")
            plain = _runfile(root, files, key, _text(rule, "harness"))
            io = _runfile(root, files, key, _text(rule, "io_harness"))
            timeout = None
            legacy = _items(rule, "args")
            if rule["ruleClass"] == "_crate_test" and legacy and legacy[0].isdigit():
                timeout = int(legacy[0]) * 1000
            suites[key] = Suite(
                key, manifest, plain, io, "bazel", timeout, root / (primary[0] + ".runfiles"), environment
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise Problem(f"invalid Bazel runfiles response: {exc}") from exc
    if set(suites) != set(rules):
        raise Problem("Bazel did not return every requested test suite")
    return [suites[key] for key in sorted(suites)]


def _inspect(a, build, rules, interrupt):
    """Inventory configured test roots. Never promote analysis to a proof verdict."""
    entries = []
    blocked = 0
    for key in build["targets"]:
        rule = rules[key]
        issue = rule.get("_blocker", {})
        status = "blocked" if issue else "eligible"
        entries.append({"label": key, "status": status, **issue})
        if issue:
            blocked += 1
        if str(a.json) != "-" and (not a.quiet or issue):
            suffix = "  " + issue["reason"] if issue else ""
            reports.listing(f"{status:8}  {key}{suffix}", interrupt)
    build.update(status="inspected", inspections=entries)
    if blocked:
        kind = "theorem" if a.theorems else "test"
        raise Problem(
            f"{blocked} of {len(entries)} {kind} target(s) have unsupported proof settings. "
            "Configuration inspection only. No tests built or executed.",
            6,
            "proof_configuration",
        )


def prepare(a, report, interrupt):
    started = time.monotonic()
    build = report["build"] = {"status": "discovering", "targets": []}
    try:
        rules = discover(a, interrupt)
        if not rules:
            if getattr(a, "allow_empty", False):
                build["status"] = "empty"
                return []
            raise Problem("no matching targets found", 5, "empty")
        labels = build["targets"] = sorted(rules)
        build["configuration_ids"] = {key: rules[key]["_configuration"] for key in labels}
        build["antt_libraries"] = [key for key in labels if _antt(rules[key])]
        if theorems := {
            key: label(_text(rules[key], "crate"))
            for key in labels
            if rules[key]["ruleClass"] == "_theorem_test"
        }:
            build["theorem_targets"] = theorems
        if a.command == "targets":
            _inspect(a, build, rules, interrupt)
            return []
        build["status"] = "building"
        if not a.quiet:
            reports.diagnostic(f"Building and checking {len(labels)} Bazel target(s)…")
        _build(a, interrupt, labels, build, rules=rules)
        if a.command == "verify":
            return []
        suites = _artifacts(a, interrupt, rules)
        for suite in suites:
            if not suite.runfiles.is_dir():
                raise Problem(f"{suite.label}: Bazel did not materialize its runfiles tree: {suite.runfiles}")
        return suites
    finally:
        build["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
