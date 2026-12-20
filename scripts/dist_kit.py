#!/usr/bin/env python3
"""Assemble the seven independently usable release files into one reproducible offline tar."""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
from common import VERSION, regular_input  # noqa: E402

CHECKER = ROOT / "scripts/check-bundle"
KIT = f"rattle-harness-{VERSION}-offline-linux-x86_64"
SOURCE = f"rattle-harness-{VERSION}-src.tar.gz"
RUNTIME = f"rattle-test-{VERSION}-linux-x86_64"
DOCS = "share/doc/rattle-test/"
NATIVE_PROGRAMS = {
    "demo/ledger-plain",
    "demo/ledger-io",
    "libexec/rattle-test/rattle_core",
    "libexec/rattle-test/rt-guard",
}


def release_members(required):
    """Map the two Harness archives back to this checkout, using the installer's public file list."""
    if SOURCE not in required or RUNTIME + ".tar.gz" not in required:
        raise ValueError(f"scripts/check-bundle does not list the Harness {VERSION} archives")
    installer = runpy.run_path(str(ROOT / "scripts/install"))
    runtime = {
        "LICENSE": "LICENSE",
        "NOTICE": "NOTICE",
        "README.md": "docs/binary-release.md",
        "scripts/install": "scripts/install",
        "demo/run": "scripts/demo",
    }
    for name in ("BUILD.bazel", "src/lib.rt", "proofs/Lib.antt"):
        runtime["demo/" + name] = "examples/ledger/" + name
    for name in ("rattle-test", *installer["MODULES"]):
        runtime["libexec/rattle-test/" + name] = "host/" + name
    for name in installer["GUIDES"]:
        runtime[DOCS + name] = name
    source = set(runtime.values()) | {"scripts/check-bundle", "scripts/dist_kit.py", "docs/offline.md"}
    if (ROOT / ".git").exists():
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        source.update(os.fsdecode(tracked).split("\0")[:-1])
    # These come from Bazel, the installer and the upstream checkout.
    # scripts/check-release compares native programs with an independent build.
    for path in (*NATIVE_PROGRAMS, "demo/ledger.test-list", "bin/rattle-test"):
        runtime[path] = None
    for path in installer["NOTICES"]:
        runtime[DOCS + "licenses/" + path] = None
    return {
        SOURCE: {"rattle-harness/" + name: name for name in source},
        RUNTIME + ".tar.gz": {RUNTIME + "/" + name: path for name, path in runtime.items()},
    }


def check_product(member, path):
    if path == "bin/rattle-test":
        if member.issym() and member.linkname == "../libexec/rattle-test/rattle-test":
            return
    elif member.isfile() and member.size > 0 and bool(member.mode & 0o111) == (path in NATIVE_PROGRAMS):
        return
    raise ValueError(f"invalid release product {path}")


def check_members(name, data, expected):
    """Compare the actual bytes about to be packed. A matching sidecar alone can be stale too."""
    pending = set(expected)
    prefix = "rattle-harness" if name == SOURCE else RUNTIME
    unpacked = name == SOURCE and not (ROOT / ".git").exists()
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            root, _, path = member.name.partition("/")
            if root != prefix or (
                path and (str(Path(path)) != path or ".." in Path(path).parts or path.startswith("/"))
            ):
                raise ValueError(f"unexpected path in {name}: {member.name}")
            if member.name in seen:
                raise ValueError(f"duplicate file in {name}: {member.name}")
            seen.add(member.name)
            if member.isdir():
                continue
            if member.name in expected:
                relative = expected[member.name]
            elif unpacked:
                relative = path
            elif name != SOURCE and path.startswith(DOCS + "licenses/"):
                relative = None
            else:
                kind = "guide" if path.startswith(DOCS) else "file"
                raise ValueError(f"unexpected {kind} in {name}: {member.name}")
            pending.discard(member.name)
            if relative is None:
                check_product(member, path)
                continue
            local = ROOT / relative
            if local.is_symlink():
                same = member.issym() and member.linkname == os.readlink(local)
            else:
                same = (
                    member.isfile()
                    and local.is_file()
                    and bool(member.mode & 0o111) == bool(local.stat().st_mode & 0o111)
                    and member.size == local.stat().st_size
                    and archive.extractfile(member).read() == local.read_bytes()
                )
            if not same:
                raise ValueError(f"{name} differs from this checkout at {relative}")
    if pending:
        raise ValueError(f"{name} is missing {min(pending)}")


class Measured:
    """Hash the bytes passed to tar, including when a file changes during the copy."""

    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, amount):
        block = self.source.read(amount)
        self.digest.update(block)
        return block


def add(archive, name, source, size):
    entry = tarfile.TarInfo(KIT + "/" + name)
    entry.mode = 0o755 if name == "check-bundle" else 0o644
    entry.size = size
    measured = Measured(source)
    archive.addfile(entry, measured)
    if source.read(1):
        raise ValueError(f"file grew while packing {name}")
    return f"{measured.digest.hexdigest()}  {name}\n"


def pack(folder):
    required = subprocess.check_output(["bash", CHECKER, "--list", "full"], text=True).splitlines()
    members = release_members(required)
    files = {name: folder / name for name in ["check-bundle", *required]}
    files["README.md"] = ROOT / "docs/offline.md"
    for path in files.values():
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing or unsafe release file {path}")
    if files["check-bundle"].read_bytes() != CHECKER.read_bytes():
        raise ValueError("the exported checker differs from this checkout")
    with tempfile.TemporaryDirectory(dir=folder, prefix=".kit-") as scratch:
        dest = Path(scratch) / (KIT + ".tar")
        with tarfile.open(dest, "w", format=tarfile.USTAR_FORMAT, copybufsize=1 << 20) as archive:
            lines = {}
            for name, path in files.items():
                with regular_input(path) as source:
                    if name == "check-bundle" or name.endswith(".sha256"):
                        expected = (
                            CHECKER.read_bytes()
                            if name == "check-bundle"
                            else lines[name.removesuffix(".sha256")].encode()
                        )
                        if source.read(len(expected) + 1) != expected:
                            raise ValueError(f"incorrect checksum or name in {name}")
                        lines[name] = add(archive, name, io.BytesIO(expected), len(expected))
                    elif name in members:
                        # Snapshot only the two small Harness archives. Stream the large upstream inputs.
                        data = source.read()
                        check_members(name, data, members[name])
                        lines[name] = add(archive, name, io.BytesIO(data), len(data))
                    else:
                        lines[name] = add(archive, name, source, os.fstat(source.fileno()).st_size)
            index = "".join(lines.values()).encode()
            add(archive, "SHA256SUMS", io.BytesIO(index), len(index))
        digest = hashlib.sha256()
        with dest.open("rb") as stream:
            while chunk := stream.read(1 << 20):
                digest.update(chunk)
        sidecar = dest.with_suffix(".tar.sha256")
        line = f"{digest.hexdigest()}  {dest.name}\n"
        sidecar.write_text(line, encoding="ascii")
        os.replace(dest, folder / dest.name)
        os.replace(sidecar, folder / sidecar.name)
        print(line, end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, nargs="?", default=ROOT / "dist")
    try:
        pack(parser.parse_args().directory)
    except (ValueError, OSError, EOFError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot assemble the offline release: {exc}")
