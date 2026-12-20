"""Fresh AnTT library elaboration followed by independent checks of the finished terms."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

import reports
from common import Problem, decode_json, regular_input, usage
from tools import invoke


def _expectations(a):
    expected = None
    if a.expect:
        try:
            with regular_input(a.expect) as stream:
                expected = decode_json(stream.read())
            if not isinstance(expected, dict):
                raise ValueError("expected a report or a compact baseline")
            if "audit" in expected:
                if (
                    type(expected["schema_version"]) is not int
                    or expected["schema_version"] != 1
                    or expected["command"] != "verify"
                    or expected["problem"] is not None
                    or expected["build"] is not None
                    or expected["tests"] != []
                    or type(expected["exit_code"]) is not int
                    or expected["exit_code"] != 0
                    or expected["audit"]["status"] != "checked"
                    or expected["audit"]["kernels"] != ["new", "proved"]
                    or sorted(expected["audit"]["requested"]) != sorted(expected["audit"]["statements"])
                ):
                    raise ValueError("expected a complete successful standalone verification")
                expected = expected["audit"]
            elif set(expected) != {"statements", "content_sha256", "native_extensions"}:
                # A failed comparison still records the new hashes. Extracting
                # its audit object must not turn it into an approved baseline.
                raise ValueError("expected a successful report or the three compact baseline fields")
            statements = expected["statements"]
            if not statements or not isinstance(statements, dict):
                raise ValueError("a checked report made with --show is required")
            for digest in [expected["content_sha256"], *statements.values()]:
                if not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("expected a lowercase hexadecimal digest")
            if not isinstance(expected["native_extensions"], list):
                raise ValueError("missing native extensions")
            a.show = list(statements)
        except (KeyError, OSError, RecursionError, TypeError, ValueError) as exc:
            raise usage(f"invalid AnTT expectations in {a.expect}: {exc}") from exc
    if len(set(a.show)) != len(a.show) or any(
        not name or len(name) > 4096 or name.startswith("-") or '"' in name or not name.isprintable()
        for name in a.show
    ):
        raise usage("expected distinct printable AnTT names")
    return expected


def _tool(name):
    variable = name.upper().replace("-", "_")
    if os.environ.get(variable):
        return os.environ[variable]
    path = shutil.which(name)
    if path:
        return path
    if os.environ.get("RATTLE_SOURCE"):
        root = Path(os.environ["RATTLE_SOURCE"]).resolve()
        for directory in ("rattle/build/cargo/release", "antt/target/release"):
            tool = root / directory / name
            if tool.is_file() and os.access(tool, os.X_OK):
                return str(tool)
    raise Problem(f"cannot find {name}, set {variable} or install it on PATH")


def _diagnostics(record):
    lines = []
    for library in record["libraries"]:
        for entry in library["files_that_are_no_modules"]:
            lines.append(f"{entry['file']}: {entry['why']}")
            if len(lines) == 32:
                return "\n".join(lines)[:65536]
    for module in record.get("modules", []):
        if module["verdict"] == "accepted":
            continue
        for decl in [module, *module["declaration_reports"]]:
            errors = [decl["stopped"]] if decl.get("stopped") else decl.get("errors", [])
            if decl.get("goal_count") and not errors:
                errors = [{"kind": "hole", "message": f"{decl['goal_count']} open goal(s)"}]
            for error in errors:
                pos = error.get("span") or decl.get("span") or {}
                line, column = pos.get("start", ["?", "?"])
                where = f"{pos.get('file', module['file'])}:{line}:{column}"
                lines.append(f"{where}: {error['kind']} in {decl['name']}: {error['message']}")
                if len(lines) == 32:
                    return "\n".join(lines)[:65536]
        if not lines:
            lines.append(f"{module['file']}: {module['verdict']}")
    return "\n".join(lines)[:65536]


def _count(n):
    if type(n) is not int or n < 0:
        raise ValueError("invalid AnTT count")
    return n


def _framed_sha256(size):
    # antt-formats::envelope::sha256 feeds a length-prefixed byte string.
    return hashlib.sha256(size.to_bytes(8, "little"))


def _check_header(path, module, tool):
    """Bind the checked file to the report and the current source, including imports."""
    with regular_input(module["file"]) as src:
        size = os.fstat(src.fileno()).st_size
        fingerprint = _framed_sha256(size)
        while chunk := src.read(1 << 18):
            fingerprint.update(chunk)
        if src.tell() != size:
            raise ValueError(f"source changed during verification: {module['file']}")
    # Format of the pinned antt-checked envelope. The kernels check the
    # payload. A well-formed envelope alone never authorizes a proof.
    lines = [
        f"--@ kernel antt-checked-98/{tool['version']}/{tool['kernel_build']}",
        f"--@ module {module['name']}",
        f"--@ library {module['library']}",
        f"--@ source sha256:{fingerprint.hexdigest()}",
    ]
    with regular_input(path) as obj:
        if (
            obj.readline(64) != b"--@ antt-checked 98\n"
            or not re.fullmatch(rb"--@ seal [0-9a-f]{64}\n", obj.readline(128))
            or any(obj.readline(len(line.encode()) + 2) != line.encode() + b"\n" for line in lines)
        ):
            raise ValueError(f"checked module disagrees with the source or report: {module['name']}")


def _module_files(cache, library, modules, sums, tool):
    """Reconcile selected local modules, reached dependencies and the fresh cache."""
    own = library["own_modules"]
    reached = library["reached_modules"]
    names = [m["name"] for m in modules]
    if (
        not isinstance(own, list)
        or not isinstance(reached, list)
        or not all(isinstance(n, str) and n and "/" not in n for n in names)
        or len(set(names)) != len(names)
        or sorted(names) != sorted(own + reached)
        or {m["name"] for m in modules if m["library"] == library["name"]} != set(own)
        or _count(library["sums"]["modules"]) != len(own)
        or _count(library["sums"]["dependencies"]["modules"]) != len(reached)
        or _count(sums["modules"]) != len(own)
    ):
        raise ValueError("inconsistent AnTT module inventory")
    admitted = sum(_count(m["counts"]["admitted"]) for m in modules if m["library"] == library["name"])
    if admitted != _count(library["sums"]["admitted"]) or admitted != _count(sums["admitted"]):
        raise ValueError("inconsistent AnTT declaration counts")
    # Match antt-elab/src/session/options.rs Cache::file_in. The records/
    # directory contains separate declaration files, not kernel inputs.
    expected = {}
    for module in modules:
        name = module["name"]
        raw = name.encode()
        stem = name
        if len(raw) > 128:
            digest = _framed_sha256(len(raw))
            digest.update(raw)
            stem = "long/" + digest.hexdigest()
        expected[cache / (stem + ".oantt")] = module
    found = {file for folder in (cache, cache / "long") for file in folder.glob("*.oantt")}
    if (
        expected.keys() != found
        or len(expected) != len(names)
        or (cache / "long").is_symlink()
        or any(f.is_symlink() or not f.is_file() or not f.stat().st_size for f in found)
    ):
        raise ValueError("checked module files disagree with the AnTT inventory")
    for path, module in expected.items():
        _check_header(path, module, tool)
    return admitted


def _elaborate(a, interrupt, audit, src, cache):
    # A single-file check does not write the requested module to the cache.
    # A check of the parent of src also brings in unused libraries.
    code, output, log = invoke(
        a,
        interrupt,
        [_tool("antt"), "report", "-j", "4", str(src)],
        "antt report",
        env=dict(os.environ, ANTT_CACHE_DIR=str(cache)),
    )
    if code not in (0, 1):
        raise Problem(f"antt report failed (exit {code})", log=log)
    try:
        record = decode_json(output)
        (library,) = record["libraries"]
        modules = record["modules"]
        if Path(library["src"]).resolve() != src or record["only"] != library["name"]:
            raise Problem("AnTT reported a different library")
        verdict = record["verdict"]
        status = record["exit_status"]
        if type(status) is not int or status != code or (code and verdict == "accepted"):
            raise ValueError("verdict or exit status disagrees with the process")
        if verdict != "accepted":
            diagnostics = _diagnostics(record)
            if not diagnostics:
                raise ValueError("missing refusal diagnostics")
            raise Problem(
                "AnTT refused the source",
                6,
                "proof",
                log="\n".join(filter(None, [diagnostics, log])),
                target=str(a.antt),
            )
        trust = record["trust"]
        if not library["sums"] or not _count(library["sums"]["admitted"]):
            raise Problem("no admitted declarations in the requested library", 5, "empty")
        if record["cache_write_failure"] is not None or record["caught"] != []:
            raise Problem("AnTT could not write every checked module")
        admitted = _module_files(cache, library, modules, record["sums"], record["antt"])
        if (
            library["files_that_are_no_modules"] != []
            or library["not_checked"] is not None
            or trust["assumed"] != []
            or trust["on_trust_by_module"] != []
            or trust.get("native_warnings", []) != []
            or trust.get("cached_with_natives", []) != []
            or sorted(trust["native_extensions"]) != sorted(audit["native_extensions"])
            or not isinstance(trust.get("native_answers", []), list)
            or not modules
            or not all(
                m["kernel_checked"] is True
                and m["elaborated_this_run"] is True
                and m["checked_file"]["file_written"] is True
                and m["checked_file"]["in_part"] is False
                and _count(m["reused_declarations"]) == 0
                and m["stopped"] is None
                and m["verdict"] == "accepted"
                and all(
                    _count(m["counts"][key]) == 0
                    for key in (
                        "axioms",
                        "admitted_by_signature",
                        "with_holes",
                        "rejected",
                        "undetermined",
                        "errors_outside",
                    )
                )
                for m in modules
            )
        ):
            raise Problem("AnTT did not confirm a complete, fresh check of every module", 6, "proof", log=log)
        audit.update(
            library=library["name"],
            declarations=admitted,
            modules=len(modules),
            kernel_build=record["antt"]["kernel_build"],
            native_answers=len(trust.get("native_answers", [])),
        )
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
        raise Problem(f"invalid antt report: {exc}", log=log or output[:65536]) from exc


def kernel_summary(output, inputs, extensions):
    """Require each kernel to account for each input, in dependency order."""
    unit = re.compile(
        r'^(".*"): ([1-9][0-9]*) modules? checked; (?:left for last: [^;\n]+; )?'
        r"not checked: 0 files with statements alone, ([0-9]+) second files? with the same items;"
    )
    try:
        rows = output.split("\n", 2 * len(inputs) + 3)
        totals = []
        for kernel in ("new", "proved"):
            if rows.pop(0) != "kernel: " + kernel:
                raise ValueError("wrong kernel")
            counts = []
            for path in inputs:
                entry = unit.match(rows.pop(0))
                if not entry or decode_json(entry[1]) != str(path):
                    raise ValueError("missing or incomplete cache check")
                counts.append((int(entry[2]), int(entry[3])))
            totals.append(counts)
        checked = re.fullmatch(r"checked: ([1-9][0-9]*) items?", rows.pop(0))
        if (
            not checked
            or not inputs
            or totals[0] != totals[1]
            or not output.rstrip().endswith("\npassed")
            or re.search(r'^(?:kernel:|checked:|".*": \d+ modules? checked;)', rows[0], re.M)
        ):
            raise ValueError("contradictory kernel totals")
        items = int(checked[1])
        [line] = re.findall(r"^native extensions enabled: (.*)$", output, re.M)
        native = re.fullmatch(r"([^;]+); items that took an answer from native code: (\d+)", line)
        if not native:
            raise ValueError("missing native extension summary")
        used = [] if native[1] == "none" else native[1].split(", ")
        answers = int(native[2])
        if sorted(used) != sorted(extensions) or answers > items or (not used and answers):
            raise ValueError("unexpected native extensions or item count")
    except (IndexError, ValueError) as exc:
        raise Problem(f"incomplete dual-kernel check: {exc}", log=output[:2048]) from exc
    return dict(
        kernels=["new", "proved"],
        checked_items=items,
        native_items=answers,
        modules=sum(row[0] for row in totals[0]),
        duplicates=sum(row[1] for row in totals[0]),
    )


def _recheck(a, interrupt, audit, cache):
    cmd = [_tool("antt-core"), "--kernel", "both", "-j", "4"]
    if audit["native_extensions"]:
        cmd.extend(["--allow-native-ext", ",".join(audit["native_extensions"])])
    if a.show:
        cmd.append("--hashes")
        for name in a.show:
            cmd.extend(["--show", name])
    code, output, log = invoke(a, interrupt, [*cmd, str(cache)], "antt-core")
    # An exit code alone may be a launcher error. The pinned core starts
    # the first kernel on stdout and writes its refusal to stderr.
    if code == 1 and output.startswith("kernel: new\n") and re.search(r"^antt-core: \S", log, re.M):
        raise Problem("antt-core refused the terms or a requested name", 6, "proof", log=log)
    if code:
        raise Problem(f"antt-core failed (exit {code})", log=log or output[-65536:])
    totals = kernel_summary(output, [cache], audit["native_extensions"])
    if totals["modules"] != audit["modules"] or totals["duplicates"] or "-- what has no proof" in output:
        raise Problem("incomplete dual-kernel check", log=output[:2048])
    del totals["duplicates"]
    audit.update(**totals, **statement_hashes(output, a.show))


def statement_hashes(output, requested):
    """Require a checked, axiom-free dependency summary for every requested declaration."""
    matches = re.findall(
        r'^-- content hash of the statement of "([^"\n]+)": ([0-9a-f]{64}); [^\n]*\n'
        r"-- it rests on [^\n]*; axioms: none$",
        output,
        re.M,
    )
    if (
        len(matches) != len(requested)
        or set(dict(matches)) != set(requested)
        or len(re.findall(r"^-- it rests on ", output, re.M)) != len(requested)
        or len(re.findall(r"^-- content hash of the statement of ", output, re.M)) != len(requested)
    ):
        raise Problem("missing statement hash or unexpected axioms", log=output[-2048:])
    result = {"statements": dict(matches)}
    if matches:
        # AnTT's statement hash refers to dependencies by name. Include
        # *every* printed content hash so changing a definition is visible.
        rows = sorted(row for row in output.splitlines() if row.startswith("-- content hash of "))
        result["content_sha256"] = hashlib.sha256(("\n".join(rows) + "\n").encode()).hexdigest()
    return result


def verify(a, report, interrupt):
    expected = _expectations(a)
    root = a.antt.resolve()
    src = root / "src"
    project = root / "antt-project.json"
    if not project.is_file() or not src.is_dir() or src.is_symlink() or (src / project.name).exists():
        raise usage(
            "--antt needs an AnTT project directory with antt-project.json and a local src/ directory"
        )
    try:
        config = decode_json(project.read_bytes())
    except ValueError as exc:
        raise usage(f"cannot read {project}: {exc}") from exc
    if not isinstance(config, dict) or config.get("axioms"):
        raise Problem("standalone verification requires a project without axioms", 6, "proof_configuration")
    extensions = config.get("native-extensions", [])
    if (
        not isinstance(extensions, list)
        or not all(e in ("nat", "char", "string", "list") for e in extensions)
        or len(set(extensions)) != len(extensions)
    ):
        raise Problem("unrecognized or duplicate native extension", 6, "proof_configuration")
    audit = report["audit"] = {
        "status": "failed",
        "project": str(root),
        "native_extensions": extensions,
        "requested": a.show,
    }
    if not a.quiet:
        reports.diagnostic(f"Checking {src} with AnTT and both kernels…")
    with tempfile.TemporaryDirectory(prefix="rattle-antt-") as tmp:
        cache = Path(tmp).resolve()
        _elaborate(a, interrupt, audit, src, cache)
        _recheck(a, interrupt, audit, cache)
    if expected:
        audit["expect"] = str(a.expect)
        changed = [
            k for k in ("native_extensions", "content_sha256", "statements") if audit[k] != expected[k]
        ]
        if changed:
            names = [k for k, v in audit["statements"].items() if expected["statements"][k] != v]
            raise Problem(
                "AnTT evidence differs from the reviewed report",
                6,
                "proof_change",
                target=str(a.expect),
                log="Changed fields: " + ", ".join(changed + names),
            )
    audit["status"] = "checked"
