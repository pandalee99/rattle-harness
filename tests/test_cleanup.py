"""Resource limits and directory identity at the worker cleanup boundary."""

import errno
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import processes  # noqa: E402
from common import Interrupt, Suite  # noqa: E402


class CleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.keep = self.work / "keep"
        self.keep.mkdir()
        (self.keep / "data").write_text("untouched")

    def test_deep_tree_under_stack_and_descriptor_limits(self):
        # Set real limits in a subprocess so they cannot affect other tests.
        probe = """
import os, resource, sys, tempfile
from processes import _remove_tree
if sys.argv[1] == "stack":
    sys.setrecursionlimit(80)
    _remove_tree(sys.argv[2])
else:
    temp = tempfile.TemporaryDirectory(dir=os.path.dirname(sys.argv[2]))
    os.rename(sys.argv[2], os.path.join(temp.name, "slot"))
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (32 if soft == resource.RLIM_INFINITY else min(32, soft), hard))
    _remove_tree(temp.name, temp.cleanup)
"""
        for limit in ("stack", "descriptors"):
            with self.subTest(limit=limit):
                case = self.work / limit
                case.mkdir()
                point = case
                for _ in range(120):
                    point = point / "d"
                    point.mkdir()
                (point / "data").touch()
                (point / "outside").symlink_to(self.keep)
                (case / "sibling").mkdir()
                (case / "sibling" / "data").touch()
                subprocess.run(
                    [sys.executable, "-B", "-c", probe, limit, case],
                    cwd=ROOT / "host",
                    check=True,
                    timeout=15,
                )
                self.assertEqual(list(self.work.iterdir()), [self.keep])
                self.assertEqual((self.keep / "data").read_text(), "untouched")

    def test_fallback_refuses_a_substituted_top_level_symlink(self):
        alias = self.work / "alias"
        alias.symlink_to(self.keep)
        with patch("processes.shutil.rmtree", side_effect=RecursionError):
            with self.assertRaises(OSError):
                processes._remove_tree(alias)
        self.assertTrue(alias.is_symlink())
        self.assertEqual((self.keep / "data").read_text(), "untouched")

    def test_reparented_directory_does_not_redirect_cleanup(self):
        case = self.work / "case"
        (case / "nested").mkdir(parents=True)
        real_open = os.open

        def move_before_ascent(name, *args, **kwargs):
            if name == "..":
                (case / "nested").rename(self.keep / "nested")
            return real_open(name, *args, **kwargs)

        with patch("processes.shutil.rmtree", side_effect=RecursionError):
            with patch("processes.os.open", side_effect=move_before_ascent):
                with self.assertRaises(OSError) as caught:
                    processes._remove_tree(case)
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertTrue((self.keep / "nested").is_dir())
        self.assertEqual((self.keep / "data").read_text(), "untouched")

    def test_spool_flush_failure_still_reaps_and_closes_every_worker(self):
        # Inject the disk error at shutdown only, without running any tests.
        for broken in (0, 1):
            with self.subTest(broken=broken), patch.dict(os.environ, TEST_TMPDIR=str(self.work)):
                with patch("processes.executable", return_value=None):
                    pool = processes.Monitors(SimpleNamespace(grace=100), Interrupt())
                for index in range(2):
                    pool.children[index] = Mock(deadline=float("inf"))
                pool.children[broken].data.close.side_effect = OSError(errno.ENOSPC, "disk full")
                with self.assertRaises(OSError) as caught:
                    pool.close()
                self.assertEqual(caught.exception.errno, errno.ENOSPC)
                for child in pool.children.values():
                    child.proc.wait.assert_called_once()
                    child.proc.stdout.close.assert_called_once()
                    child.data.close.assert_called_once()
                    child.diag.close.assert_called_once()
                self.assertFalse(Path(pool.temp.name).exists())

    def _guard(self):
        if "RT_GUARD" in os.environ:
            return Path(os.environ["RT_GUARD"]).resolve(strict=True)
        guard = self.work / "rt-guard"
        subprocess.run(
            [os.environ.get("CC", "cc"), "-std=c11", "-O2", ROOT / "guard" / "guard.c", "-o", guard],
            check=True,
        )
        return guard

    @unittest.skipUnless(sys.platform == "linux", "requires the Linux process monitor")
    def test_workers_use_a_fresh_copy_of_the_run_environment(self):
        program = self.work / "probe"
        program.write_text(
            '#!/bin/sh\nprintf "%s/%s/%s/%s/%s" "$BASE_VALUE" "$ALIAS" "$TEST_SHARD_INDEX" '
            '"$RT_TEST_NAME" "$RT_ENGINE"\nexit 50\n'
        )
        program.chmod(0o700)
        args = SimpleNamespace(jobs=1, grace=100, memory_mib=0, output_limit=1024, seed=None)
        with patch.dict(
            os.environ, RT_GUARD=str(self._guard()), BASE_VALUE="base", ALIAS="original", TEST_SHARD_INDEX="2"
        ):
            with closing(processes.Monitors(args, Interrupt())) as pool:
                os.environ["BASE_VALUE"] = "changed"
                first = {"ALIAS": "override", "TEST_SHARD_INDEX": "7", "RT_ENGINE": "not-forwarded"}
                for i, environment in enumerate((first, None)):
                    suite = Suite("s", self.work / "unused", program, program, environment=environment)
                    pool.start((i, 1, "plain"), suite, {"id": str(i), "name": f"test{i}"}, 3000)
                    _, raw = pool.next(lambda: None)
                    self.assertEqual(raw.status(), ("exit", 50))
                    self.assertEqual(raw.stdout, (b"base/override//test0/", b"base/original//test1/")[i])

    @unittest.skipUnless(sys.platform == "linux", "requires the Linux process monitor")
    def test_deep_worker_retains_result_and_next_worker_runs(self):
        guard = self._guard()
        program = self.work / "test"
        program.write_text("""#!/usr/bin/env python3
import os
if os.environ["RT_TEST_NAME"] == "crate::deep":
    os.chdir(os.environ["TEST_TMPDIR"])
    for _ in range(1100):
        os.mkdir("d")
        os.chdir("d")
    os.symlink(os.environ["KEEP"], "outside")
    print("observed before cleanup")
    raise SystemExit(51)
raise SystemExit(50)
""")
        program.chmod(0o700)
        suite = Suite("suite", self.work / "unused", program, program, environment={"KEEP": str(self.keep)})
        args = SimpleNamespace(jobs=1, grace=100, memory_mib=0, output_limit=1024, seed=None)
        with patch.dict(os.environ, RT_GUARD=str(guard), TEST_TMPDIR=str(self.work)):
            with closing(processes.Monitors(args, Interrupt())) as pool:

                def observe(index, name):
                    key = (index, 1, "plain")
                    pool.start(key, suite, {"id": f"{index + 1:016x}", "name": name}, 15000)
                    received, raw = pool.next(lambda: None)
                    self.assertEqual(received, key)
                    return raw

                first = observe(0, "crate::deep")
                self.assertEqual(first.status(), ("exit", 51))
                self.assertEqual(first.stdout, b"observed before cleanup\n")
                self.assertFalse(list(Path(pool.temp.name).iterdir()))
                # A genuine cleanup failure is reported without losing the exit.
                with patch("processes.shutil.rmtree", side_effect=PermissionError(errno.EACCES, "denied")):
                    second = observe(1, "crate::restricted")
                self.assertEqual((second.kind, second.code), ("exit", 50))
                self.assertEqual(second.status(), ("infra", errno.EACCES))
                self.assertEqual(observe(2, "crate::next").status(), ("exit", 50))
        self.assertFalse(list(self.work.glob("rattle-workers-*")))
        self.assertEqual((self.keep / "data").read_text(), "untouched")


if __name__ == "__main__":
    unittest.main()
