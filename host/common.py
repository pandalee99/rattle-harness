"""Data at the native/OS boundary. No test verdicts are computed here."""

from __future__ import annotations

import json
import math
import os
import platform
import signal
import stat
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

VERSION = "0.2.0"
COUNTERS = ("passed", "flaky", "failed", "errors", "ignored", "skipped", "cancelled")
FAILURES = {"failed", "error", "cancelled", "skipped"}


class Problem(Exception):
    """A diagnosed error, suitable for a report as well as the terminal."""

    def __init__(self, message, code=3, kind="infrastructure", *, log="", target=""):
        super().__init__(message)
        self.code, self.kind = code, kind
        self.log, self.target = log, target


def usage(message):
    return Problem(message, 2, "usage")


def matches_summary(code, counts, matched, *, fail_flaky, allow_empty):
    """Check the announced exit code against terminal counts for a completed plan."""
    if counts["cancelled"]:
        return code == 130
    if counts["errors"]:
        return code == 3
    if counts["failed"] or (counts["flaky"] and fail_flaky):
        return code == 1
    if not matched and not allow_empty:
        return code == 5
    return code == 0 and not counts["skipped"]


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _finite(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"invalid JSON number {text}")
    return number


def decode_json(data):
    """Do not silently replace earlier declarations or accept infinities in evidence."""
    if isinstance(data, bytes):
        data = data.decode("utf-8")
    return json.loads(data, object_pairs_hook=_unique_fields, parse_constant=_finite, parse_float=_finite)


@contextmanager
def regular_input(path):
    """Open without waiting for a FIFO writer, then check the descriptor we actually read."""
    if os.name == "nt":
        flags = os.O_BINARY
    else:
        flags = os.O_NONBLOCK | os.O_NOCTTY
    fd = os.open(path, os.O_RDONLY | flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"expected a regular input file: {path}")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def check_processor(processor="x86-64-v3"):
    """Guard against misinterpreting a missing CPU instruction as a panic."""
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise Problem(
            "Rattle requires Linux on an x86-64-v3 processor. "
            "Read a saved report here with 'rattle-test show REPORT.json'."
        )
    required = {
        "pni",
        "ssse3",
        "sse4_1",
        "sse4_2",
        "movbe",
        "popcnt",
        "avx",
        "avx2",
        "bmi1",
        "bmi2",
        "f16c",
        "fma",
        "xsave",
    }
    if processor.startswith("x86-64-v4"):
        required.update(
            (
                "avx512f",
                "avx512bw",
                "avx512cd",
                "avx512dq",
                "avx512vl",
                "avx512vbmi",
                "avx512_vbmi2",
                "avx512_vnni",
                "avx512_vpopcntdq",
            )
        )
    # A process may migrate to any permitted logical CPU. A first-CPU-only
    # check can silently treat a missing instruction as an expected panic.
    pending = set(os.sched_getaffinity(0))
    cpu = None
    with Path("/proc/cpuinfo").open(encoding="ascii", errors="replace") as info:
        for row in info:
            if not row.lstrip().startswith(("processor", "flags")):
                continue
            key, _, data = row.partition(":")
            if key.strip() == "processor":
                cpu = int(data)
            if cpu in pending and key.strip() == "flags":
                flags = set(data.split())
                missing = required - flags
                if "sse3" in flags:
                    missing.discard("pni")
                if not flags & {"abm", "lzcnt"}:
                    missing.add("lzcnt")
                if missing:
                    raise Problem(
                        f"{processor} instructions unavailable on CPU {cpu}: {', '.join(sorted(missing))}"
                    )
                pending.remove(cpu)
                if not pending:
                    return
    raise Problem("cannot determine x86-64 instruction support from /proc/cpuinfo")


@dataclass(frozen=True)
class Suite:
    label: str
    manifest: Path
    plain: Path
    io: Path
    origin: str = "artifacts"
    timeout_ms: int | None = None
    runfiles: Path | None = None
    environment: dict | None = None

    def direct_args(self):
        return ["--suite", self.label, str(self.manifest), str(self.plain), str(self.io)]


class Interrupt:
    """Signal callbacks record intent only. The event loop owns child cleanup."""

    def __init__(self):
        self.signum = 0
        self.handlers = {}

    def __enter__(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.handlers[sig] = signal.signal(sig, self._handle)
        return self

    def __exit__(self, *unused):
        for sig, handler in self.handlers.items():
            signal.signal(sig, handler)

    def _handle(self, sig, frame):
        if not self.signum:
            self.signum = int(sig)

    def check(self):
        if self.signum:
            raise Problem(f"cancelled by signal {self.signum}", 128 + self.signum, "cancelled")


def check_file(path):
    path = Path(path)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise OSError(f"refusing a non-regular output file: {path}")
    if path.exists() and path.stat().st_mode & 0o111:
        raise OSError(f"refusing to replace an executable: {path}")
    # Both a new directory and an atomic replacement need a writable
    # directory. This catches read-only checkouts before a long build.
    # Staging and rename still have to handle late permission changes.
    parent = path.parent
    while parent != parent.parent and not parent.exists() and not parent.is_symlink():
        parent = parent.parent
    if not parent.is_dir():
        raise OSError(f"output parent is not a directory: {parent}")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise PermissionError(f"cannot write {path} (directory {parent.absolute()} is not writable)")


@contextmanager
def staged_file(path, render):
    """Stage an entire file. Only a clean exit publishes it by atomic rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_file(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".rattle-test-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            render(stream)
            stream.flush()
            os.fsync(stream.fileno())
        yield
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


_ESCAPES = {
    i: f"\\u{i:04x}"
    for low, high in (
        (0, 31),
        (127, 159),
        (0xD800, 0xDFFF),
        (0x202A, 0x202E),
        (0x2066, 0x2069),
        (0xFFFE, 0xFFFF),
    )
    for i in range(low, high + 1)
    if i not in (9, 10)
}
_ASCII_ESCAPES = tuple((chr(i), value) for i, value in _ESCAPES.items() if i < 128)


def safe_text(text):
    """Make process output safe to paste into a terminal or an XML 1.0 node."""
    # One expanding control character makes str.translate visit every
    # subsequent byte individually. Large colored logs benefit from the
    # bulk search path. No replacement contains another control byte.
    if len(text) >= 4096 and text.isascii():
        for char, escaped in _ASCII_ESCAPES:
            if char in text:
                text = text.replace(char, escaped)
        return text
    return text.translate(_ESCAPES)
