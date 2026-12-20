"""Exercise the source distribution and the standalone release checker."""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
from common import VERSION  # noqa: E402

SCRIPT = ROOT / "scripts/check-bundle"
ARCHIVE = f"rattle-harness-{VERSION}-src.tar.gz"
RUNTIME = f"rattle-test-{VERSION}-linux-x86_64"
KIT = f"rattle-harness-{VERSION}-offline-linux-x86_64"
DOWNLOADS = (
    RUNTIME + ".tar.gz",
    "rattle-proof-tools-3237c149-linux-x86_64.tar.gz",
    "rattle-upstream-3237c149.bundle",
    "rattle-3237c149-linux-x86_64.tar.gz",
    ARCHIVE,
    "bazel-9.3.1-linux-x86_64.tar.gz",
    "rattle-harness-bazel-repos-9.3.1-linux-x86_64.tar.gz",
)


class Bundle(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="bundle test ")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }

    def invoke(self, *argv, expected=0):
        run = subprocess.run(argv, cwd=self.root, env=self.env, text=True, capture_output=True, timeout=20)
        self.assertEqual(run.returncode, expected, run.stderr)
        return run.stdout + run.stderr

    def test_release_check_removes_read_only_bazel_trees_on_failure(self):
        scratch = self.root / "build area"
        scratch.mkdir()
        (self.root / "libexec/rattle-test").mkdir(parents=True)
        upstream = self.root / "rattle"
        upstream.mkdir()
        upstream.chmod(0o555)
        self.addCleanup(upstream.chmod, 0o755)
        bazel = self.root / "bazel"
        bazel.write_text(
            """#!/usr/bin/env bash
set -eu
for arg do
    if [[ $arg == --output_user_root=* ]]; then
        tree=${arg#*=}/contracts.cache
        mkdir -p "$tree/sub"
        touch "$tree/sub/checked"
        ln -s "$RATTLE_SOURCE/rattle" "$tree/source"
        chmod 555 "$tree/sub" "$tree"
        exit 37
    fi
done
exit 2
"""
        )
        bazel.chmod(0o755)
        self.env.update(TMPDIR=str(scratch), BAZEL=str(bazel), RATTLE_SOURCE=str(self.root))
        self.invoke(ROOT / "scripts/check-release", self.root, expected=37)
        self.assertEqual(list(scratch.iterdir()), [])
        self.assertEqual(upstream.stat().st_mode & 0o777, 0o555)

    def test_source_is_reproducible_and_excludes_local_files(self):
        for path in ("scripts/dist-source", "scripts/check-bundle", "host/common.py"):
            (self.root / path).parent.mkdir(exist_ok=True)
            shutil.copy2(ROOT / path, self.root / path)
        (self.root / "entry").symlink_to("scripts/check-bundle")
        self.assertIn("Git checkout", self.invoke("scripts/dist-source", expected=3))
        self.invoke("git", "init", "-q", "--template=")
        self.invoke("git", "add", ".")
        self.invoke("git", "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "v1")
        local = self.root / "user.bazelrc"
        local.write_text("local options")
        self.invoke("scripts/dist-source")
        dist = self.root / "dist"
        self.assertEqual((dist / "check-bundle").read_bytes(), SCRIPT.read_bytes())
        packed = dist / ARCHIVE
        original = packed.read_bytes()
        checksum = hashlib.sha256(original).hexdigest()
        self.assertEqual((dist / (ARCHIVE + ".sha256")).read_text(), f"{checksum}  {ARCHIVE}\n")
        with tarfile.open(packed, "r:gz") as data:
            self.assertNotIn("rattle-harness/user.bazelrc", data.getnames())
            self.assertEqual(data.getmember("rattle-harness/entry").linkname, "scripts/check-bundle")
            self.assertEqual(data.getmember("rattle-harness/scripts/check-bundle").mode & 0o777, 0o755)
        local.unlink()
        self.invoke("scripts/dist-source")
        self.assertEqual(packed.read_bytes(), original)
        (self.root / "scripts/check-bundle").write_text("in progress")
        self.assertIn("tracked changes", self.invoke("scripts/dist-source", expected=3))
        self.assertEqual(packed.read_bytes(), original)

    def download(self, name, data):
        (self.root / name).write_bytes(data)
        (self.root / (name + ".sha256")).write_text(f"{hashlib.sha256(data).hexdigest()}  {name}\n")

    def archive(self, name, prefix, files, *, executables=()):
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as tar:
            for path, payload in files.items():
                entry = tarfile.TarInfo(prefix + "/" + path)
                if isinstance(payload, str):
                    entry.type, entry.linkname = tarfile.SYMTYPE, payload
                    tar.addfile(entry)
                    continue
                if path in executables or path in (
                    "demo/ledger-plain",
                    "demo/ledger-io",
                    "libexec/rattle-test/rattle_core",
                    "libexec/rattle-test/rt-guard",
                ):
                    entry.mode = 0o755
                entry.size = len(payload)
                tar.addfile(entry, io.BytesIO(payload))
        self.download(name, data.getvalue())

    def kit_inputs(self):
        # A tiny checkout and its actual source and runtime tarballs. No Rattle compiler is needed.
        checkout = self.root / "checkout"
        guides = ["README.md", "docs/offline.md", "docs/lang/fr.md", "docs/assets/logo.svg"]
        paths = {
            "LICENSE": "LICENSE",
            "NOTICE": "NOTICE",
            "README.md": "docs/binary-release.md",
            "scripts/install": "scripts/install",
            "demo/run": "scripts/demo",
            "demo/BUILD.bazel": "examples/ledger/BUILD.bazel",
            "demo/proofs/Lib.antt": "examples/ledger/proofs/Lib.antt",
            "demo/src/lib.rt": "examples/ledger/src/lib.rt",
            "libexec/rattle-test/common.py": "host/common.py",
            "libexec/rattle-test/rattle-test": "host/rattle-test",
            **{"share/doc/rattle-test/" + name: name for name in guides},
        }
        source = {name: name.encode() for name in paths.values()}
        source["scripts/install"] = (
            f"MODULES = ['common.py']\nGUIDES = {guides!r}\nNOTICES = ['LICENSE']\n".encode()
        )
        source["engine/src/main.rt"] = b"engine"
        for name in ("host/common.py", "scripts/dist_kit.py", "scripts/check-bundle"):
            source[name] = (ROOT / name).read_bytes()
        for name, data in source.items():
            (checkout / name).parent.mkdir(parents=True, exist_ok=True)
            (checkout / name).write_bytes(data)
        self.invoke("git", "init", "-q", "--template=", "checkout")
        self.invoke("git", "-C", "checkout", "add", ".")
        shutil.copyfile(SCRIPT, self.root / "check-bundle")
        for name in DOWNLOADS:
            if name not in (ARCHIVE, DOWNLOADS[0]):
                self.download(name, name.encode())
        runtime = {key: source[value] for key, value in paths.items()}
        runtime.update(
            {
                "demo/ledger-plain": b"fixture",
                "demo/ledger-io": b"fixture",
                "demo/ledger.test-list": b"fixture",
                "libexec/rattle-test/rattle_core": b"fixture",
                "libexec/rattle-test/rt-guard": b"fixture",
                "bin/rattle-test": "../libexec/rattle-test/rattle-test",
                "share/doc/rattle-test/licenses/LICENSE": b"notice",
            }
        )
        self.archive(ARCHIVE, "rattle-harness", source)
        self.archive(DOWNLOADS[0], RUNTIME, runtime)
        return [sys.executable, "-B", checkout / "scripts/dist_kit.py", self.root], source, runtime

    def test_full_kit_has_only_checksummed_inputs_and_is_reproducible(self):
        command, _, _ = self.kit_inputs()
        (self.root / "personal.log").write_text("do not package")
        self.invoke(*command)
        path = self.root / (KIT + ".tar")
        before = path.read_bytes()
        with tarfile.open(path) as tar:
            names = ["check-bundle", *self.invoke(SCRIPT, "--list", "full").splitlines(), "README.md"]
            self.assertEqual(tar.getnames(), [KIT + "/" + name for name in [*names, "SHA256SUMS"]])
            checks = tar.extractfile(KIT + "/SHA256SUMS").read().decode().splitlines()
            self.assertEqual(len(checks), len(names))
            for name, line in zip(names, checks, strict=True):
                data = tar.extractfile(KIT + "/" + name).read()
                self.assertEqual(line, f"{hashlib.sha256(data).hexdigest()}  {name}")
        self.invoke(*command)
        self.assertEqual(path.read_bytes(), before)
        (self.root / DOWNLOADS[-1]).write_bytes(b"different contents")
        self.assertIn("incorrect checksum", self.invoke(*command, expected=1))
        self.assertEqual(path.read_bytes(), before)
        (self.root / "check-bundle").write_bytes(b"unrelated")
        self.assertIn("checker differs", self.invoke(*command, expected=1))
        self.assertEqual(path.read_bytes(), before)

    def test_kit_rejects_a_checker_pinned_to_another_version(self):
        command, _, _ = self.kit_inputs()
        checker = self.root / "checkout/scripts/check-bundle"
        checker.write_text(checker.read_text().replace(f"version={VERSION}", "version=0.0.0"))
        shutil.copyfile(checker, self.root / "check-bundle")
        self.assertIn(f"Harness {VERSION}", self.invoke(*command, expected=1))
        self.assertFalse((self.root / (KIT + ".tar")).exists())

    def test_kit_rejects_stale_files_even_with_matching_checksums(self):
        command, source, runtime = self.kit_inputs()
        self.invoke(*command)
        outputs = [self.root / (KIT + suffix) for suffix in (".tar", ".tar.sha256")]
        before = [path.read_bytes() for path in outputs]
        for name, prefix, files, member in (
            (ARCHIVE, "rattle-harness", source, "engine/src/main.rt"),
            (ARCHIVE, "rattle-harness", source, "scripts/check-bundle"),
            (DOWNLOADS[0], RUNTIME, runtime, "libexec/rattle-test/common.py"),
            (DOWNLOADS[0], RUNTIME, runtime, "README.md"),
            (DOWNLOADS[0], RUNTIME, runtime, "share/doc/rattle-test/README.md"),
            (DOWNLOADS[0], RUNTIME, runtime, "share/doc/rattle-test/docs/lang/fr.md"),
            (DOWNLOADS[0], RUNTIME, runtime, "share/doc/rattle-test/docs/assets/logo.svg"),
        ):
            with self.subTest(archive=name, member=member):
                self.archive(name, prefix, {**files, member: b"!" + files[member][1:]})
                output = self.invoke(*command, expected=1)
                self.assertIn(name, output)
                self.assertIn("differs from this checkout", output)
                self.assertEqual([path.read_bytes() for path in outputs], before)
                self.archive(name, prefix, files)

    def test_kit_rejects_missing_source_and_installed_assets(self):
        command, source, runtime = self.kit_inputs()
        incomplete = {name: data for name, data in source.items() if name != "engine/src/main.rt"}
        self.archive(ARCHIVE, "rattle-harness", incomplete)
        self.assertIn("missing rattle-harness/engine/src/main.rt", self.invoke(*command, expected=1))
        self.archive(ARCHIVE, "rattle-harness", source)
        self.archive(DOWNLOADS[0], RUNTIME, {**runtime, "share/doc/rattle-test/old.svg": b"old"})
        self.assertIn("unexpected guide", self.invoke(*command, expected=1))
        del runtime["share/doc/rattle-test/docs/assets/logo.svg"]
        self.archive(DOWNLOADS[0], RUNTIME, runtime)
        self.assertIn("docs/assets/logo.svg", self.invoke(*command, expected=1))

    def test_kit_rejects_drift_in_layout_and_executable_bits(self):
        command, source, runtime = self.kit_inputs()
        (self.root / "checkout/user.bazelrc").write_bytes(b"local only")
        self.archive(ARCHIVE, "rattle-harness", {**source, "user.bazelrc": b"local only"})
        self.assertIn("unexpected file", self.invoke(*command, expected=1))
        self.archive(ARCHIVE, "rattle-harness", source)
        for path, data in (
            ("bin/rattle-test", "../stale-cli"),
            ("libexec/rattle-test/rt-guard", b""),
            ("libexec/rattle-test/local.py", b"extra"),
            ("share/doc/rattle-test/licenses/LICENSE", "/stale"),
        ):
            with self.subTest(path=path):
                self.archive(DOWNLOADS[0], RUNTIME, {**runtime, path: data})
                self.assertIn(path, self.invoke(*command, expected=1))
        self.archive(DOWNLOADS[0], RUNTIME, runtime, executables=["README.md"])
        self.assertIn("differs from this checkout", self.invoke(*command, expected=1))
        self.assertFalse((self.root / (KIT + ".tar")).exists())

    def test_check_bundle_usage_leaves_no_workspace(self):
        self.assertIn("proof", self.invoke(SCRIPT, "--help"))
        self.assertIn("Usage", self.invoke(SCRIPT, "unknown", expected=2))
        self.assertIn("Usage", self.invoke(SCRIPT, "--list", "full", "dir", expected=2))
        for value in ("0", "-1", "1.0", "2\nbuild --keep_going"):
            self.env["RATTLE_BUILD_JOBS"] = value
            for mode in ("full", "upstream"):
                self.assertIn("RATTLE_BUILD_JOBS", self.invoke(SCRIPT, mode, expected=2))
        self.assertFalse(list(self.root.iterdir()))

    def test_inventory_includes_each_archive_and_checksum_for_the_requested_mode(self):
        for mode, count in (
            ("smoke", 1),
            ("proof", 2),
            ("full", len(DOWNLOADS)),
            ("upstream", len(DOWNLOADS)),
        ):
            files = [name + suffix for name in DOWNLOADS[:count] for suffix in ("", ".sha256")]
            self.assertEqual(self.invoke(SCRIPT, "--list", mode).splitlines(), files)
        self.assertEqual(self.invoke(SCRIPT, "--list"), self.invoke(SCRIPT, "--list", "smoke"))
        self.assertFalse(list(self.root.iterdir()))

    def test_offline_bazel_version_precedes_startup_flags_only_for_version_probe(self):
        wrapper = self.root / "tools/bazel"
        wrapper.parent.mkdir()
        code = SCRIPT.read_text().split("cat > \"$root/tools/bazel\" <<'END'\n", 1)[1].split("\nEND\n", 1)[0]
        wrapper.write_text(code + "\n")
        wrapper.chmod(0o755)
        probe = self.root / "bazel-9.3.1-linux-x86_64/bin/bazel"
        probe.parent.mkdir(parents=True)
        probe.write_text("#!/bin/bash\nprintf '%s\\n' \"$@\"\n")
        probe.chmod(0o755)
        self.assertEqual(self.invoke(wrapper, "--version"), "--version\n")
        startup = ["--nohome_rc", "--nosystem_rc", f"--output_user_root={self.root}/output"]
        for args in ([], ["version"], ["test", "//...", "--test_arg=--version"]):
            self.assertEqual(self.invoke(wrapper, *args).splitlines(), startup + args)

    def test_both_installation_guides_name_every_download(self):
        for name in ("installation.md", "installation.zh-CN.md"):
            guide = (ROOT / "docs" / name).read_text(encoding="utf-8")
            self.assertIn("bash check-bundle --list full", guide)
            for archive in DOWNLOADS:
                with self.subTest(guide=name, archive=archive):
                    self.assertIn(f"`{archive}`", guide)

    def test_all_missing_files_are_reported_before_starting_a_check(self):
        files = self.invoke(SCRIPT, "--list", "full").splitlines()
        present = [files[0], files[3], files[-1]]
        for name in present:
            (self.root / name).write_bytes(b"pending")
        output = self.invoke(SCRIPT, "full", "new", expected=3)
        header, *missing = output.splitlines()
        self.assertIn("Missing or unreadable files for full", header)
        self.assertEqual([line.strip() for line in missing], [f for f in files if f not in present])
        self.assertCountEqual([p.name for p in self.root.iterdir()], present)

    def upstream(self, commits):
        # Pin a temporary copy of the release script to an entirely local history.
        self.invoke("git", "init", "-q", "--template=", "upstream")
        commit = ["git", "-C", "upstream", "-c", "user.name=Test", "-c", "user.email=test@example.org"]
        for number in range(commits):
            (self.root / "upstream/file").write_text(str(number))
            self.invoke("git", "-C", "upstream", "add", "file")
            self.invoke(*commit, "commit", "-qm", str(number))
        head = self.invoke("git", "-C", "upstream", "rev-parse", "HEAD").strip()
        program = (ROOT / "scripts/dist-upstream").read_text()
        (pin,) = (line for line in program.splitlines() if line.startswith("pin="))
        script = self.root / "scripts/dist-upstream"
        script.parent.mkdir()
        script.write_text(program.replace(pin, "pin=" + head))
        script.chmod(0o755)
        self.invoke("git", "clone", "-q", "--depth=1", "--no-local", "upstream", "shallow")
        self.env["RATTLE_SOURCE"] = str(self.root / "shallow")
        return head, self.root / "dist" / f"rattle-upstream-{head[:8]}.bundle"

    def test_one_commit_bundle_round_trips_through_a_fresh_clone(self):
        head, bundle = self.upstream(1)
        self.invoke("scripts/dist-upstream", "source")
        digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
        self.assertEqual(bundle.with_suffix(".bundle.sha256").read_text(), f"{digest}  {bundle.name}\n")
        self.invoke("git", "clone", "-q", "--", bundle, "consumer")
        self.assertEqual(self.invoke("git", "-C", "consumer", "rev-parse", "HEAD").strip(), head)
        self.invoke("git", "-C", "consumer", "fsck", "--full")
        self.assertEqual((self.root / "consumer/file").read_text(), "0")

    def test_incomplete_history_cannot_replace_a_complete_bundle(self):
        _, bundle = self.upstream(2)
        self.env["RATTLE_SOURCE"] = str(self.root / "upstream")
        self.invoke("scripts/dist-upstream", "source")
        digest = bundle.with_suffix(".bundle.sha256")
        original = (bundle.read_bytes(), digest.read_bytes())
        self.env["RATTLE_SOURCE"] = str(self.root / "shallow")
        self.assertIn("complete history", self.invoke("scripts/dist-upstream", "source", expected=3))
        self.assertEqual((bundle.read_bytes(), digest.read_bytes()), original)

    @unittest.skipUnless(os.uname().sysname == "Linux", "release checker requires Linux")
    def test_checker_rejects_bad_digest_before_extraction_and_preserves_other_runs(self):
        # Distinct workspace names allow two developers to check the same download.
        runtime = DOWNLOADS[0]
        (self.root / runtime).write_bytes(b"partial")
        digest = self.root / (runtime + ".sha256")
        digest.write_text(f"{'0' * 64}  {runtime}\n")
        self.assertIn("FAILED", self.invoke(SCRIPT, "smoke", "first", expected=1))
        (self.root / "first/untouched").touch()
        self.invoke(SCRIPT, "smoke", "first", expected=1)
        self.assertTrue((self.root / "first/untouched").exists())
        digest.write_text(f"{'0' * 64}  wrong-name\n")
        self.assertIn("Unexpected checksum", self.invoke(SCRIPT, "smoke", "second", expected=3))


if __name__ == "__main__":
    unittest.main()
