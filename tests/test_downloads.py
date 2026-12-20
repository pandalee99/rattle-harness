"""The checksum-only path works in a download folder with just Bash and Python."""

import hashlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).resolve().parents[1] / "scripts/check-bundle"


class Downloads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="download checks ")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.folder = root / "read only"
        self.folder.mkdir()
        # No uname, mktemp, sha256sum, tar or build tools on PATH.
        (root / "python3").symlink_to(sys.executable)
        self.env = {"PATH": str(root), "RATTLE_BUILD_JOBS": "unused"}
        self.bash = shutil.which("bash")
        self.files = self.invoke("--list", "full").stdout.splitlines()

    def invoke(self, *args, code=0):
        result = subprocess.run(
            [self.bash, CHECKER, *args],
            cwd=self.folder,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def supply(self, name, data):
        (self.folder / name).write_bytes(data)
        (self.folder / (name + ".sha256")).write_bytes(
            f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode("ascii")
        )

    def test_only_requested_digests_are_checked_in_place(self):
        # These deliberately are not tarballs or a Git bundle.
        for name in self.files[::2]:
            self.supply(name, name.encode("ascii"))
        self.assertEqual(len(self.files), 14)
        self.folder.chmod(0o555)
        self.addCleanup(self.folder.chmod, 0o755)
        for mode, count in [([], 1), (["smoke"], 1), (["proof"], 2), (["full"], 7), (["upstream"], 7)]:
            with self.subTest(mode=mode):
                output = self.invoke("--verify-only", *mode).stdout.splitlines()
                self.assertEqual(output[:-1], [f"{name}: OK" for name in self.files[: 2 * count : 2]])
                self.assertIn("No archives extracted or executed", output[-1])
        self.assertCountEqual([p.name for p in self.folder.iterdir()], self.files)

    def test_corruption_beyond_the_first_block(self):
        archive = self.files[0]
        self.supply(archive, b"x" * (1 << 20) + b"a")
        self.invoke("--verify-only")
        with (self.folder / archive).open("r+b") as handle:
            handle.seek(1 << 20)
            handle.write(b"b")
        result = self.invoke("--verify-only", code=1)
        self.assertIn(f"{archive}: FAILED", result.stderr)
        self.assertNotIn("digests match", result.stdout)

    def test_rejects_wrong_filename_extra_lines_and_malformed_digests(self):
        name, sidecar = self.files[:2]
        self.supply(name, b"test")
        path = self.folder / sidecar
        line = path.read_bytes()
        for data in (line[:66] + b"other\n", line * 2, line[1:], b"z" * 64 + line[64:]):
            with self.subTest(data=data):
                path.write_bytes(data)
                result = self.invoke("--verify-only", code=3)
                self.assertIn(f"Unexpected checksum entry for {name}", result.stderr)

    def test_reports_all_missing_files_and_refuses_workspace_arguments(self):
        self.supply(self.files[0], b"ok")
        result = self.invoke("--verify-only", "full", code=3)
        self.assertEqual([line.strip() for line in result.stderr.splitlines()[1:]], self.files[2:])
        for args in [("smoke", "out"), ("--list",), ("unknown",)]:
            self.assertIn("Usage", self.invoke("--verify-only", *args, code=2).stderr)
        self.assertCountEqual([p.name for p in self.folder.iterdir()], self.files[:2])


if __name__ == "__main__":
    unittest.main()
