#!/usr/bin/env python3
"""Build a self-contained report reader with a reproducible ZIP directory."""

import argparse
import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
from common import VERSION  # noqa: E402

NAME = f"rattle-report-{VERSION}.pyz"


def build(folder):
    # No executable bit, platform-specific launcher or third-party modules.
    # Use STORE to avoid depending on a particular zlib for reproducibility.
    files = {
        "__main__.py": b"from show import main\nraise SystemExit(main())\n",
        "show.py": (ROOT / "host/show.py").read_bytes(),
        "common.py": (ROOT / "host/common.py").read_bytes(),
        "LICENSE": (ROOT / "LICENSE").read_bytes(),
        "NOTICE": (ROOT / "NOTICE").read_bytes(),
    }
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        archive = Path(scratch) / NAME
        with zipfile.ZipFile(archive, "w") as package:
            for name, content in files.items():
                member = zipfile.ZipInfo(name)
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                package.writestr(member, content)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = archive.with_suffix(".pyz.sha256")
        checksum.write_bytes(f"{digest}  {NAME}\n".encode("ascii"))
        for item in (archive, checksum):
            item.replace(folder / item.name)
    print(f"{digest}  {NAME}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=ROOT / "dist", type=Path, help="output directory (default dist)")
    build(parser.parse_args().out)
