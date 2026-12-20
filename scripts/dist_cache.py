#!/usr/bin/env python3
"""Inventory a dedicated Bazel 9.3.1 repository cache. Optional release tool, Python 3.11+."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
NAME = "rattle-harness-bazel-repos-9.3.1-linux-x86_64"
TREE = Path("content_addressable/sha256")


def raw_digest(integrity):
    """Convert the pinned registry's Subresource Integrity value."""
    algorithm, code = integrity.split("-", 1)
    value = base64.b64decode(code, validate=True)
    if algorithm != "sha256" or len(value) != 32:
        raise ValueError("expected SHA-256 integrity")
    return value.hex()


def scan(cache, dest=None):
    """Read only content-addressed objects. Never include extracted repos, actions or configs."""
    for path in (cache / TREE.parent, cache / TREE):
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f"expected a directory at {path}")
    files = {}
    for obj in sorted((cache / TREE).iterdir()):
        if not re.fullmatch("[0-9a-f]{64}", obj.name) or not stat.S_ISDIR(obj.lstat().st_mode):
            raise ValueError(f"unexpected cache entry {obj.name}")
        aliases = []
        for child in sorted(obj.iterdir()):
            info = child.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"expected regular file {child}")
            if child.name != "file":
                if info.st_size or not re.fullmatch("id-[0-9a-f]{64}", child.name):
                    raise ValueError(f"invalid canonical ID marker {child}")
                aliases.append(child.name)
        file = obj / "file"
        if dest:
            stage = dest / TREE / obj.name
            stage.mkdir(parents=True)
            shutil.copyfile(file, stage / "file")
            for marker in aliases:
                (stage / marker).touch()
            file = stage / "file"
        with file.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != obj.name:
                raise ValueError(f"SHA-256 mismatch for {obj.name}")
        files[obj.name] = {"bytes": file.stat().st_size, "markers": aliases}
    return files


def inventory(cache, files):
    # Infer the public URLs from the pinned dependency graph, never from
    # a user's remote configuration. The original download may use a mirror.
    urls = {}
    registry = json.loads((ROOT / "MODULE.bazel.lock").read_bytes())["registryFileHashes"]
    for url, digest in registry.items():
        if digest not in files:
            raise ValueError(f"missing pinned registry file {url}")
        urls[digest] = url
        if url.endswith("/source.json"):
            data = json.loads((cache / TREE / digest / "file").read_bytes())
            urls[raw_digest(data["integrity"])] = data["url"]
            for path, code in data.get("patches", {}).items():
                urls[raw_digest(code)] = f"{url.removesuffix('source.json')}patches/{path}"
    module = (ROOT / "MODULE.bazel").read_text()
    for name, digest in re.findall(r'"([^"]+-x86_64-unknown-linux-gnu\.tar\.gz)": "([0-9a-f]{64})"', module):
        urls[digest] = f"https://static.rust-lang.org/dist/{name}"
    source = Path(os.getenv("RATTLE_SOURCE", ROOT / "../rattle"))
    lock = tomllib.loads((source / "antt/Cargo.lock").read_text())
    for package in lock["package"]:
        if "checksum" in package:
            name = package["name"]
            urls[package["checksum"]] = (
                f"https://static.crates.io/crates/{name}/{name}-{package['version']}.crate"
            )
    # rules_rust 0.74.0, rust/private/repository_utils.bzl.
    urls["9ab95735ea2c8fd51154d01e39cf13912a78071c2d89abc49a7ef102a7dd725a"] = (
        "https://static.crates.io/crates/tinyjson/tinyjson-2.5.1.crate"
    )
    for digest, entry in files.items():
        if digest not in urls:
            raise ValueError(f"no pinned source for {digest}. Use a fresh repository cache")
        entry["url"] = urls[digest]
    return json.dumps({"bazel": "9.3.1", "sha256": files}, sort_keys=True, indent=2) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="the dedicated --repository_cache directory")
    parser.add_argument("--pack", action="store_true", help="also produce an archive in dist/")
    args = parser.parse_args()
    if not args.pack:
        print(inventory(args.cache, scan(args.cache)), end="")
        return
    with tempfile.TemporaryDirectory() as folder:
        dest = Path(folder) / NAME
        files = scan(args.cache, dest)
        (dest / "inventory.json").write_text(inventory(dest, files))
        shutil.copyfile(ROOT / "docs/bazel-cache.md", dest / "README.md")
        shutil.copyfile(ROOT / "LICENSE", dest / "LICENSE")
        subprocess.run(["scripts/archive", NAME, folder, NAME], cwd=ROOT, check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(f"{NAME}: {error}") from error
