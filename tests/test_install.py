"""Exercise the shipped installer in isolated source and release trees.

These are packaging tests. Build and native program fixtures never run a test suite
or supply a proof verdict. The real binaries are exercised by scripts/dist.
"""

import fcntl
import io
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path("libexec/rattle-test")
DOCS = Path("share/doc/rattle-test")
LINK = Path("bin/rattle-test")


def script(path, contents):
    path.write_text("#!/bin/sh\nset -eu\n" + contents + "\n")
    path.chmod(0o755)


def listing(version):
    # Protocol fixtures only for testing install/rollback on any host.
    return (
        f"#!/bin/sh\n# packaging fixture {version}\ncat >/dev/null\n"
        "printf 'PLAN\\t1\\t1\\t1\\nCASE\\t0\\t0\\t0000000000000001\\tinstall::probe\\t0\\t0\\t\\n"
        "DONE\\t0\\t0\\t0\\t0\\t0\\t0\\t0\\t0\\n'\n"
    )


class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.release = self.base / "unpacked archive"
        self.prefix = self.base / "a user's prefix"
        self.installer = self.release / "scripts/install"
        self.installer.parent.mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/install", self.installer)
        # Use the interpreter that is running the tests, also for the shebangs.
        (self.base / "python3").symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=f"{self.base}:{os.environ['PATH']}", HOME=str(self.base))
        self.env.pop("RATTLE_SOURCE", None)
        shutil.copytree(ROOT / "host", self.release / TOOLS)
        script(
            self.release / TOOLS / "rt-guard",
            'test "$5" = --\nshift 5\nvalue=$("$@")\nn=$(printf "%s\\n" "$value" | wc -c)\n'
            'printf "RHG1 exit 0 1000 4096 %d 0 %d 0\\n%s\\n" "$n" "$n" "$value"',
        )
        (self.release / TOOLS / "rattle_core").write_text(listing("v1"))
        for name in (
            "LICENSE",
            "NOTICE",
            "README.md",
            "licenses/LICENSE",
            "licenses/NOTICE",
            "licenses/rattle/LICENSE",
            "licenses/rattle/NOTICE",
        ):
            path = self.release / DOCS / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("document v1")

    def invoke(self, *args, code=0):
        proc = subprocess.run(
            [self.installer, *args],
            cwd=self.base,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertFalse(list(self.prefix.rglob(".rattle-install-*")))
        return proc

    def check_version(self, version):
        self.assertEqual(os.readlink(self.prefix / LINK), "../libexec/rattle-test/rattle-test")
        self.assertEqual((self.prefix / TOOLS / "rattle_core").read_text(), listing(version))
        self.assertEqual((self.prefix / DOCS / "README.md").read_text(), "document " + version)
        proc = subprocess.run(
            [self.prefix / LINK, "--version"], env=self.env, capture_output=True, text=True, timeout=10
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.startswith("rattle-test "))

    def upgrade(self):
        self.invoke(self.prefix)
        (self.release / TOOLS / "rattle_core").write_text(listing("v2"))
        (self.release / DOCS / "README.md").write_text("document v2")

    def test_release_reinstall_and_relocation(self):
        neighbor = self.prefix / "bin/other"
        neighbor.parent.mkdir(parents=True)
        neighbor.write_text("keep me")
        (self.release / TOOLS / "unrelated.py").write_text("not shipped")
        self.upgrade()
        self.check_version("v1")
        self.invoke(self.prefix.name)
        self.assertEqual(neighbor.read_text(), "keep me")
        self.assertFalse((self.prefix / TOOLS / "unrelated.py").exists())
        self.prefix = self.prefix.rename(self.base / "moved")
        self.check_version("v2")

    def test_default_prefix_and_usage(self):
        self.prefix = self.base / ".local"
        for args in (("--prefix",), ("one", "two"), ("",)):
            self.invoke(*args, code=2)
        self.assertFalse(self.prefix.exists())
        self.invoke()
        self.check_version("v1")

    def test_unrelated_executable_or_directory_is_not_claimed(self):
        for path in (LINK, TOOLS, DOCS):
            with self.subTest(path=path):
                item = self.prefix / path
                if path != LINK:
                    item = item / "user data"
                item.parent.mkdir(parents=True, exist_ok=True)
                item.write_text("mine")
                self.assertIn("Refusing", self.invoke(self.prefix, code=3).stderr)
                self.assertEqual(item.read_text(), "mine")
                shutil.rmtree(self.prefix)

    def test_symlink_conflicts_do_not_modify_their_targets(self):
        outside = self.base / "outside"
        outside.mkdir()
        for path in (LINK, TOOLS, DOCS, "bin", "libexec", "share", "share/doc"):
            with self.subTest(path=path):
                entry = self.prefix / path
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.symlink_to(outside)
                self.invoke(self.prefix, code=3)
                self.assertTrue(entry.is_symlink())
                self.assertFalse(list(outside.iterdir()))
                shutil.rmtree(self.prefix)

    def test_unknown_files_in_existing_installation_are_preserved(self):
        self.upgrade()
        for directory in (TOOLS, DOCS):
            extra = self.prefix / directory / "user data"
            extra.write_text("mine")
            self.invoke(self.prefix, code=3)
            self.check_version("v1")
            self.assertEqual(extra.read_text(), "mine")
            extra.unlink()

    def test_expected_link_does_not_grant_ownership_of_an_unrelated_program(self):
        (self.prefix / LINK).parent.mkdir(parents=True)
        (self.prefix / LINK).symlink_to("../libexec/rattle-test/rattle-test")
        (self.prefix / TOOLS).mkdir(parents=True)
        (self.prefix / TOOLS / "rattle-test").write_text("unrelated")
        self.assertIn("Refusing", self.invoke(self.prefix, code=3).stderr)
        self.assertEqual((self.prefix / LINK).read_text(), "unrelated")

    def test_repair_missing_native_program(self):
        self.upgrade()
        (self.prefix / TOOLS / "rt-guard").unlink()
        self.invoke(self.prefix)
        self.assertTrue(os.access(self.prefix / TOOLS / "rt-guard", os.X_OK))
        self.check_version("v2")

    def test_bad_inputs_and_unsuccessful_probes_preserve_installation(self):
        self.upgrade()
        for path in (TOOLS / "audit.py", TOOLS / "rt-guard", DOCS / "licenses/rattle/NOTICE"):
            with self.subTest(path=path):
                source = self.release / path
                saved = source.rename(self.base / "saved")
                self.invoke(self.prefix, code=3)
                self.check_version("v1")
                saved.rename(source)
        for name in ("rattle_core", "rt-guard", "rattle-test"):
            source = self.release / TOOLS / name
            saved = source.read_bytes()
            source.write_bytes(b"" if name == "rattle_core" else b"#!/bin/sh\nexit 1\n")
            self.invoke(self.prefix, code=3)
            self.check_version("v1")
            source.write_bytes(saved)
        script(self.release / TOOLS / "rattle-test", "exit 0")
        self.assertIn("version", self.invoke(self.prefix, code=3).stderr)
        self.check_version("v1")

    def test_other_installer_holds_prefix_lock(self):
        self.upgrade()
        lock = os.open(self.prefix, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("in progress", self.invoke(self.prefix, code=3).stderr)
            self.check_version("v1")
        finally:
            os.close(lock)

    def test_truncated_or_incompatible_native_upgrade_keeps_previous_install(self):
        self.upgrade()
        engine = self.release / TOOLS / "rattle_core"
        for contents in ("ELF", "#!/bin/sh\nexit 0\n", listing("v2").replace("PLAN", "OTHER")):
            with self.subTest(contents=contents):
                engine.write_text(contents)
                self.invoke(self.prefix, code=3)
                self.check_version("v1")
        engine.write_text(listing("v2"))
        script(self.release / TOOLS / "rt-guard", "exit 0")
        self.assertIn("monitor", self.invoke(self.prefix, code=3).stderr)
        self.check_version("v1")

    def test_link_creation_failure_rolls_back_a_fresh_install(self):
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(Path, "symlink_to", side_effect=OSError),
        ):
            with self.assertRaises(OSError):
                runpy.run_path(str(self.installer))["install"](self.prefix)
        for target in (LINK, TOOLS, DOCS):
            self.assertFalse(os.path.lexists(self.prefix / target))
        self.assertFalse(list(self.prefix.rglob(".rattle-install-*")))
        self.invoke(self.prefix)
        self.check_version("v1")

    def test_failure_during_activation_restores_both_trees(self):
        self.upgrade()
        rename = Path.rename

        def fail_once(path, target):
            if path.name == "new" and target == self.prefix / TOOLS:
                raise OSError("out of space")
            return rename(path, target)

        with mock.patch.dict(os.environ, self.env), mock.patch.object(Path, "rename", fail_once):
            with self.assertRaisesRegex(OSError, "out of space"):
                runpy.run_path(str(self.installer))["install"](self.prefix)
        self.check_version("v1")
        self.assertFalse(list(self.prefix.rglob(".rattle-install-*")))

    def test_failed_rollback_retains_and_identifies_backup(self):
        self.upgrade()
        rename = Path.rename
        message = io.StringIO()

        def fail_at_tools(path, target):
            if target == self.prefix / TOOLS:
                raise OSError("disk offline")
            return rename(path, target)

        with mock.patch.dict(os.environ, self.env), mock.patch.object(Path, "rename", fail_at_tools):
            with self.assertRaisesRegex(OSError, "disk offline"), redirect_stderr(message):
                runpy.run_path(str(self.installer))["install"](self.prefix)
        [backup] = self.prefix.glob("libexec/.rattle-install-*/previous")
        self.assertIn(str(backup), message.getvalue())
        backup.rename(self.prefix / TOOLS)
        self.check_version("v1")

    def source_install(self):
        source = self.base / "source"
        for name in "bazel catalog docs engine examples guard host policy verification".split():
            shutil.copytree(ROOT / name, source / name)
        for name in (
            "README.md",
            "README.zh-CN.md",
            "NOTICE",
            "LICENSE",
            "MODULE.bazel",
            "CONTRIBUTING.md",
            "CHANGELOG.md",
            "CODE_OF_CONDUCT.md",
            "SECURITY.md",
            "tests/test_rth.py",
            "scripts/install",
        ):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, source / name)
        self.installer = source / "scripts/install"
        shutil.copytree(self.release / TOOLS, source / "build")
        script(source / "scripts/notices", 'mkdir -p "$2"\ncp -R "$1/." "$2/"')
        script(source / "scripts/build", 'printf %s "$RATTLE_SOURCE" > built')
        upstream = self.base / "full checkout"
        self.env["RATTLE_SOURCE"] = upstream.name
        return source, upstream

    def test_source_preflight_and_build_share_the_checkout(self):
        source, upstream = self.source_install()
        self.assertIn("RATTLE_SOURCE", self.invoke(self.prefix, code=3).stderr)
        self.assertFalse((self.base / "built").exists())
        shutil.copytree(self.release / DOCS / "licenses", upstream)
        self.invoke(self.prefix)
        self.assertEqual((self.base / "built").read_text(), str(upstream))
        self.assertEqual((self.prefix / DOCS / "README.md").read_bytes(), (source / "README.md").read_bytes())
        self.assertTrue((self.prefix / DOCS / "docs/report.schema.json").is_file())
        self.assertTrue((self.prefix / DOCS / "verification/engine-statements.json").is_file())
        self.assertTrue((self.prefix / DOCS / "docs/i18n/README.ja.md").is_file())
        self.assertTrue((self.prefix / DOCS / "docs/assets/shards.svg").is_file())
        self.assertTrue((self.prefix / DOCS / "examples/reports/ledger.json").is_file())

    def test_source_install_ignores_local_drafts_and_can_be_reinstalled_without_them(self):
        source, upstream = self.source_install()
        shutil.copytree(self.release / DOCS / "licenses", upstream)
        drafts = ("README.dev.md", "docs/draft.md", "engine/src/future.rt", "host/extra.py")
        for name in drafts:
            (source / name).write_text("local draft")
        self.invoke(self.prefix)
        for name in drafts:
            self.assertFalse((self.prefix / DOCS / name).exists())
            (source / name).unlink()
        self.invoke(self.prefix)
        for name in ("README.zh-CN.md", "docs/installation.zh-CN.md", "engine/src/main.rt"):
            self.assertEqual((self.prefix / DOCS / name).read_bytes(), (source / name).read_bytes())

    def test_missing_public_guide_stops_install_before_build(self):
        source, upstream = self.source_install()
        shutil.copytree(self.release / DOCS / "licenses", upstream)
        (source / "docs/installation.zh-CN.md").unlink()
        self.assertIn("installation.zh-CN.md", self.invoke(self.prefix, code=3).stderr)
        self.assertFalse((self.base / "built").exists())
        self.assertFalse((self.prefix / LINK).exists())

    def test_cancelled_build_leaves_no_incomplete_upgrade(self):
        self.upgrade()
        source, upstream = self.source_install()
        shutil.copytree(self.release / DOCS / "licenses", upstream)
        script(source / "scripts/build", 'kill -TERM "$PPID"')
        self.invoke(self.prefix, code=143)
        self.check_version("v1")

    def test_source_notices_or_build_failure_preserves_prior_installation(self):
        self.upgrade()
        source, upstream = self.source_install()
        shutil.copytree(self.release / DOCS / "licenses", upstream)
        script(source / "scripts/build", "exit 1")
        self.invoke(self.prefix, code=3)
        self.check_version("v1")
        script(source / "scripts/notices", "exit 1")
        script(source / "scripts/build", "touch built")
        self.invoke(self.prefix, code=3)
        self.assertFalse((self.base / "built").exists())
        self.check_version("v1")


if __name__ == "__main__":
    unittest.main()
