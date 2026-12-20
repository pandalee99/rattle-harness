"""Linux fault injection at the host boundary.

Only the RTH1 peer is scripted here. The CLI, RHG1 monitor, child processes
and their signals are real. No result here is evidence about Rattle proofs.
"""

import ctypes
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
import common  # noqa: E402
import processes  # noqa: E402
import reports  # noqa: E402
import runner  # noqa: E402
import tools  # noqa: E402

PRELUDE = """#!/usr/bin/env python3
import os, sys, time
from pathlib import Path

def send(*parts):
    print(*parts, sep="\\t", flush=True)

def case(i=0, ignored=0, panic=0, expected=""):
    send("CASE", i, 0, f"{i+1:016x}", f"crate::test{i}", ignored, panic, expected)

def exchange(i=0, attempt=1, route="plain"):
    send("RUN", i, attempt, route)
    send("WAIT")
    event = sys.stdin.readline()
    if not event:
        sys.exit(4)
    with open("events", "a") as stream:
        stream.write(event)

def block():
    Path("ready").touch()
    time.sleep(20)
"""

LOAD = """for line in sys.stdin:
    if line == "BEGIN\\n":
        break
else:
    sys.exit(5)
"""
ONE = 'send("PLAN", 1, 1, 1)\ncase()\n'
TWO = 'send("PLAN", 2, 2, 2)\ncase()\ncase(1)\n'
PASS = 'exchange()\nsend("OBS", 0, "passed", "passed")\nsend("DONE", 0, 1, 0, 0, 0, 0, 0, 0)\n'
MANIFEST = "1 crate::test0\n"
PAIR = MANIFEST + "2 crate::test1\n"


def script(path, source):
    path.write_text(source)
    path.chmod(0o700)
    return path


def wait_for(path, proc):
    deadline = time.monotonic() + 4
    while not path.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise TimeoutError(f"no marker at {path}")
        time.sleep(0.005)


@unittest.skipUnless(sys.platform == "linux", "requires Linux process supervision")
class HostFaults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "RT_GUARD" in os.environ:
            cls.guard = str(Path(os.environ["RT_GUARD"]).resolve(strict=True))
            return
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.guard = str(Path(tmp.name) / "rt-guard")
        subprocess.run(
            [os.environ.get("CC", "cc"), "-std=c11", "-O2", ROOT / "guard" / "guard.c", "-o", cls.guard],
            check=True,
        )

    def invoke(
        self,
        fault,
        program="exit 50",
        *,
        manifest=MANIFEST,
        options=(),
        code=3,
        interrupt=None,
        load=True,
        problem=True,
        previous=None,
    ):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = work = Path(tmp.name)
        (work / "manifest").write_text(manifest)
        (work / "state").write_text("old failures")
        if previous is not None:
            (work / "import.json").write_text(json.dumps({"schema_version": 1, "failures": previous}))
            options = ("--from", "import.json", *options)
        (work / "keep").mkdir()
        (work / "keep" / "user").write_text("untouched")
        engine = script(work / "engine", PRELUDE + (LOAD if load else "") + fault)
        script(work / "plain", '#!/bin/sh\necho "$RT_TEST_NAME" >> launched\n' + program + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TEST", "XML_", "RT_"))}
        env.update(TMPDIR=str(work), RT_GUARD=self.guard, RT_ENGINE=str(engine))
        cmd = [
            sys.executable,
            "-B",
            ROOT / "host" / "rattle-test",
            "rerun" if previous is not None else "run",
            "--suite",
            "s",
            "manifest",
            "plain",
            "plain",
            "--state",
            "state",
            "--json",
            "report",
            "--junit",
            "xml",
            "--grace",
            ".05",
            *options,
        ]
        with subprocess.Popen(cmd, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                if interrupt:
                    wait_for(work / "ready", proc)
                    proc.send_signal(interrupt)
                _, stderr = proc.communicate(timeout=5)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
        self.assertEqual(proc.returncode, code, stderr)
        self.assertNotIn(b"Traceback", stderr)
        report = json.loads((work / "report").read_text())
        self.assertEqual(report["exit_code"], code)
        if problem:
            expected = "cancelled" if interrupt else "infrastructure"
            self.assertEqual(report["problem"]["kind"], expected)
            self.assertIsNotNone(ET.parse(work / "xml").find(f".//error[@type='{expected}']"))
            self.assertEqual((work / "state").read_text(), "old failures")
        else:
            self.assertIsNone(report["problem"])
        self.assertFalse(list(work.glob("rattle-workers-*")))
        return report

    def test_false_pass_preserves_the_observed_exit_signal_or_timeout(self):
        for command, kind, code in (
            ("exit 51", "exit", 51),
            ("exit 132", "exit", 132),
            ("kill -ILL $$", "signal", signal.SIGILL),
            ("kill -SEGV $$", "signal", signal.SIGSEGV),
            ("sleep 20", "timeout", 0),
        ):
            with self.subTest(command=command):
                report = self.invoke(
                    ONE + PASS, "echo diagnostic >&2; " + command, options=("--timeout", ".3")
                )
                test = report["tests"][0]
                self.assertEqual(test["status"], "error")
                proc = test["attempts"][0]["processes"][0]
                self.assertEqual((proc["kind"], proc["code"]), (kind, code))
                self.assertEqual(proc["stderr"], "diagnostic\n")
                packet = (self.work / "events").read_text().rstrip("\n").split("\t")
                self.assertEqual(packet[7], b"diagnostic\n".hex() if code == signal.SIGILL else "")

    def test_constrained_panic_needs_a_real_signal_and_complete_bytes(self):
        fault = 'send("PLAN", 1, 1, 1)\ncase(panic=1, expected="4f4b")\n' + PASS
        for command in ("exit 132", "printf NO >&2; kill -ILL $$", "printf OxxxK >&2; kill -ILL $$"):
            with self.subTest(command=command):
                self.invoke(
                    fault, command, manifest="1 crate::test0 panics 4F4B\n", options=("--output-limit", "2")
                )
                self.assertTrue((self.work / "events").exists())
        self.assertTrue((self.work / "events").read_text().endswith("\t0\t\n"))

    def test_claimed_panic_pass_excludes_location_prefix_and_final_newline(self):
        fault = 'send("PLAN",1,1,1)\ncase(panic=1, expected="4f4b")\n' + PASS
        for text, accepted in (
            (r"panicked at OK.rt:2:1:\nNO\n", False),
            (r"OK\npanicked: wrong\n", False),
            (r"panicked: OK\npanicked: NO\n", False),
            (r"OK", False),
            (r"worker panicked: OK\n", True),
            (r"noise panicked at file:3:1:\nbefore\nOK\n", True),
            (r"panicked: OK\nworker panicked: other\n", True),
            (r"bogus panicked at x\npanicked: aOKb\n", True),
        ):
            with self.subTest(text=text):
                self.invoke(
                    fault,
                    f"printf '{text}' >&2; kill -ILL $$",
                    manifest="1 crate::test0 panics 4f4b\n",
                    code=0 if accepted else 3,
                    problem=not accepted,
                )
        self.assertFalse(runner._panic_evidence(b"panicked: OK\n", b"OK\n"))
        self.assertTrue(runner._panic_evidence(b"panicked: OK\n\n", b"OK\n"))

    def test_spurious_failure_code_cannot_replace_the_failure_index(self):
        for code in (1, 3, 5, 130):
            with self.subTest(code=code):
                report = self.invoke(ONE + PASS.replace('"DONE", 0', f'"DONE", {code}'))
                self.assertEqual(report["summary"]["passed"], 1)
                self.assertIn("exit status", report["problem"]["message"])

    def test_malformed_dispatch_preserves_running_process_evidence(self):
        for frame in ('send("RUN",99,1,"plain")', 'send("SKIP",99,"ignored")', r'os.write(1,b"\xff\n")'):
            with self.subTest(frame=frame):
                fault = (
                    ONE
                    + 'send("RUN",0,1,"plain")\n'
                    + 'while not Path("ready").exists():\n    time.sleep(.005)\n'
                    + frame
                )
                program = "echo running; echo $$ > pid; touch ready; exec sleep 20"
                report = self.invoke(fault, program)
                proc = report["tests"][0]["attempts"][0]["processes"][0]
                self.assertEqual(proc["stdout"], "running\n")
                self.assertFalse(Path("/proc", (self.work / "pid").read_text().strip()).exists())

    def test_dead_peer_cannot_erase_an_observation(self):
        fault = ONE + 'exchange()\nsys.stderr.buffer.write(b"x" * 500_000)\nsys.stderr.flush()\nos._exit(9)\n'
        report = self.invoke(fault, r"printf '\377\000'; exit 51")
        self.assertEqual(report["problem"]["log"], "x" * 16384)
        proc = report["tests"][0]["attempts"][0]["processes"][0]
        self.assertEqual((proc["code"], proc["stdout_base64"]), (51, "/wA="))

    def test_invalid_plans_cannot_start_or_silently_skip_tests(self):
        for fault, manifest in (
            (ONE + 'send("SKIP", -1, "ignored")', MANIFEST),
            (ONE + 'send("SKIP", 0, "ignored")', MANIFEST),
            (ONE + 'send("SKIP", 0, "fail_fast")', MANIFEST),
            ('send("PLAN", 1, 1, 1)\ncase(ignored=1)\n' + PASS, MANIFEST),
            ('send("PLAN", 1, 1, 1)\ncase(ignored=1)\n' + PASS, "1 crate::test0 ignored\n"),
            ('send("PLAN", 2, 2, 2)\ncase()\n' + PASS, PAIR),
            (
                'send("PLAN", 2, 2, 2)\ncase()\nsend("CASE",1,0,"0000000000000001","crate::test0",0,0,"")',
                PAIR,
            ),
            ('send("PLAN", 0, 0, 0)\nsend("DONE",0,0,0,0,0,0,0,0)', MANIFEST),
        ):
            with self.subTest(fault=fault):
                self.invoke(fault, manifest=manifest)
                self.assertFalse((self.work / "launched").exists())

    def test_allow_empty_does_not_accept_a_zero_byte_manifest(self):
        report = self.invoke(
            'send("PLAN",0,0,0)\nsend("DONE",0,0,0,0,0,0,0,0)', manifest="", options=("--allow-empty",)
        )
        self.assertIn("test list is empty", report["problem"]["message"])

    def test_no_launch_outside_the_requested_shard_or_previous_identities(self):
        selection = 'send("PLAN", 2, 2, 1)\ncase()\n' + PASS
        scenarios = [
            (selection, ("--shard", "0/2"), None),
            ('send("PLAN",2,2,0)\nsend("DONE",0,0,0,0,0,0,0,0)', ("--shard", "1/2"), None),
            (
                'send("PLAN", 2, 1, 1)\ncase()\n' + PASS,
                (),
                [{"suite": "s", "name": "crate::test1", "id": "0000000000000002"}],
            ),
        ]
        for reply, flags, history in scenarios:
            with self.subTest(flags=flags, previous=history):
                self.invoke(reply, manifest=PAIR, options=flags, previous=history)
                self.assertFalse((self.work / "launched").exists())

    def test_no_success_on_inconsistent_or_trailing_frames(self):
        for fault in (
            PASS + 'send("unexpected")',
            PASS + "sys.exit(7)",
            PASS.replace('"OBS", 0', '"OBS", -1'),
            PASS.replace('"DONE", 0, 1', '"DONE", 0, 0'),
            'exchange()\nsend("OBS", 0, "dispatch_io", "redirect")',
        ):
            with self.subTest(fault=fault):
                self.invoke(ONE + fault)
        self.invoke('send("PLAN", 1, 0, 0)\nsend("DONE",0,0,0,0,0,0,0,0)', options=("-k", "none"))

    def test_cancel_while_writing_catalog_before_launch_and_after_done(self):
        self.invoke("block()", manifest=MANIFEST * 50000, interrupt=signal.SIGTERM, code=143, load=False)
        self.invoke(ONE + "block()\n" + PASS, interrupt=signal.SIGTERM, code=143)
        self.assertFalse((self.work / "launched").exists())
        self.invoke(ONE + PASS + "block()", interrupt=signal.SIGHUP, code=129)
        self.assertTrue((self.work / "launched").exists())

    def test_cancel_active_test_keeps_logs_and_reaps_child(self):
        program = "echo running; echo $$ > pid; touch ready; exec sleep 20"
        report = self.invoke(ONE + PASS, program, interrupt=signal.SIGINT, code=130)
        proc = report["tests"][0]["attempts"][0]["processes"][0]
        self.assertEqual((proc["kind"], proc["code"], proc["stdout"]), ("cancel", signal.SIGINT, "running\n"))
        self.assertFalse(Path("/proc", (self.work / "pid").read_text().strip()).exists())

    def test_dead_scheduler_during_wait_stops_the_active_test(self):
        fault = (
            ONE
            + """send("RUN", 0, 1, "plain")
send("WAIT")
while not Path("pid").exists():
    time.sleep(.005)
os._exit(7)
"""
        )
        report = self.invoke(fault, "echo started; echo $$ > pid; exec sleep 20")
        self.assertEqual(report["tests"][0]["attempts"][0]["processes"][0]["stdout"], "started\n")
        self.assertFalse(Path("/proc", (self.work / "pid").read_text().strip()).exists())

    def test_inherited_scheduler_stdout_neither_hangs_nor_leaves_a_child(self):
        # Adopt and reap the intentionally orphaned fault process ourselves.
        libc = ctypes.CDLL(None)
        old = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(old), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(libc.prctl, 36, old.value, 0, 0, 0)
        self.invoke(
            ONE
            + PASS
            + """
child = os.fork()
if child == 0:
    time.sleep(20)
    os._exit(0)
Path("child").write_text(str(child))
"""
        )
        pid = int((self.work / "child").read_text())
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                return
            time.sleep(0.005)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        self.fail("scheduler child survived cleanup")

    def test_build_timeout_cleans_the_group_even_if_the_launcher_stops_first(self):
        libc = ctypes.CDLL(None)
        old = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(old), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(libc.prctl, 36, old.value, 0, 0, 0)
        with tempfile.TemporaryDirectory() as folder:
            pidfile = Path(folder) / "client"
            source = """
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGINT, lambda *args: sys.exit(0))
if os.fork() == 0:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(20)
"""
            with self.assertRaises(common.Problem) as failure:
                tools.invoke(
                    SimpleNamespace(verbose=False, build_timeout=500),
                    common.Interrupt(),
                    [sys.executable, "-c", source, str(pidfile)],
                    "test launcher",
                )
            self.assertEqual(failure.exception.kind, "build_timeout")
            pid = int(pidfile.read_text())
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                child, status = os.waitpid(pid, os.WNOHANG)
                if child:
                    self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                    return
                time.sleep(0.005)
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            self.fail("client survived launcher timeout")

    def test_removed_test_directory_does_not_cancel_the_next_test(self):
        fault = (
            TWO
            + """exchange()
send("OBS",0,"passed","passed")
exchange(1)
send("OBS",1,"passed","passed")
send("DONE",0,2,0,0,0,0,0,0)
"""
        )
        report = self.invoke(fault, 'rmdir "$TEST_TMPDIR"; exit 50', manifest=PAIR, code=0, problem=False)
        self.assertEqual(report["summary"]["passed"], 2)

    def test_ignored_and_fail_fast_skips_are_separate_protocol_phases(self):
        fault = """send("PLAN",3,3,3)
case()
case(1,ignored=1)
send("SKIP",1,"ignored")
case(2)
exchange()
send("OBS",0,"return_error","failed")
send("SKIP",2,"fail_fast")
send("DONE",1,0,0,1,0,1,1,0)
"""
        manifest = MANIFEST + "2 crate::test1 ignored\n3 crate::test2\n"
        report = self.invoke(
            fault, "exit 51", manifest=manifest, options=("-j", "1", "--fail-fast"), code=1, problem=False
        )
        self.assertEqual([t["status"] for t in report["tests"]], ["failed", "ignored", "skipped"])
        self.assertEqual((self.work / "launched").read_text(), "crate::test0\n")

    def test_concurrent_cancel_preserves_each_childs_own_log(self):
        fault = (
            TWO
            + """send("RUN",0,1,"plain")
send("RUN",1,1,"plain")
send("WAIT")
while not (Path("crate::test0").exists() and Path("crate::test1").exists()):
    time.sleep(.005)
block()
"""
        )
        program = 'echo "$RT_TEST_NAME"; echo $$ > "$RT_TEST_NAME"; exec sleep 20'
        report = self.invoke(
            fault, program, manifest=PAIR, options=("-j", "2"), interrupt=signal.SIGTERM, code=143
        )
        self.assertEqual(report["summary"]["cancelled"], 2)
        for t in report["tests"]:
            proc = t["attempts"][0]["processes"][0]
            self.assertEqual(proc["stdout"], t["name"] + "\n")
            self.assertFalse(Path("/proc", (self.work / t["name"]).read_text().strip()).exists())

    def test_directory_replaced_by_symlink_keeps_raw_result_and_does_not_follow_target(self):
        fault = (
            TWO
            + """exchange()
send("OBS",0,"infrastructure","error")
exchange(1)
send("OBS",1,"passed","passed")
send("DONE",3,1,0,0,1,0,0,0)
"""
        )
        program = """if [ "$RT_TEST_NAME" = crate::test0 ]; then
    rmdir "$TEST_TMPDIR"; ln -s "$PWD/keep" "$TEST_TMPDIR"
fi
exit 50"""
        report = self.invoke(fault, program, manifest=PAIR, problem=False)
        self.assertEqual((self.work / "keep" / "user").read_text(), "untouched")
        self.assertEqual(report["summary"]["passed"], 1)
        proc = report["tests"][0]["attempts"][0]["processes"][0]
        self.assertEqual((proc["kind"], proc["code"]), ("exit", 50))
        self.assertGreater(proc["cleanup_errno"], 0)
        self.assertIn("\tinfra\t", (self.work / "events").read_text())

    def test_retry_and_io_redirect_preserve_the_three_real_statuses(self):
        fault = (
            ONE
            + """exchange()
send("OBS",0,"return_error","retry")
exchange(0,2)
send("OBS",0,"dispatch_io","redirect")
exchange(0,2,"io")
send("OBS",0,"passed","flaky")
send("DONE",0,0,1,0,0,0,0,0)
"""
        )
        program = """if [ "$RT_TEST_ATTEMPT" = 1 ]; then exit 51; fi
if [ -f dispatch ]; then exit 50; fi
touch dispatch
exit 52"""
        report = self.invoke(fault, program, options=("--retries", "1"), code=0, problem=False)
        attempts = report["tests"][0]["attempts"]
        self.assertEqual([[p["code"] for p in a["processes"]] for a in attempts], [[51], [52, 50]])

    def test_incomplete_panic_cannot_be_retried_into_a_pass(self):
        fault = """send("PLAN",1,1,1)
case(panic=1, expected="4f4b")
exchange()
send("OBS",0,"incomplete_message","retry")
exchange(0,2)
"""
        self.invoke(
            fault,
            "printf OxxxxK >&2; kill -ILL $$",
            manifest="1 crate::test0 panics 4f4b\n",
            options=("--output-limit", "2", "--retries", "1"),
        )
        self.assertEqual((self.work / "launched").read_text(), "crate::test0\n")

    def test_dispatch_budget_boundary_keeps_raw_exit_52(self):
        for duration, event_kind in ((999, "exit"), (1000, "timeout"), (1100, "timeout")):
            observation = processes.unpack(f"RHG1 exit 52 {duration} 0 0 0 0 0\n".encode(), 64)
            test = {"duration_us": 0, "attempts": [{"processes": []}]}
            key = (0, 1, "plain")
            runner._capture([test], reports.LogBudget(), (key, observation), budget_ms=1)
            self.assertEqual(observation.event(key).split("\t")[4], event_kind)
            proc = test["attempts"][0]["processes"][0]
            self.assertEqual((proc["kind"], proc["code"]), ("exit", 52))

    def test_spooled_capture_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as name, patch.dict(os.environ, RT_GUARD=self.guard):
            program = script(
                Path(name) / "worker",
                """#!/bin/sh
test "$TEST_TMPDIR" = "$TMPDIR" && test -d "$TEST_TMPDIR" || exit 1
echo "$INHERITED/$RT_TEST_SEED/$RT_ENGINE/$RT_GUARD/$XML_OUTPUT_FILE" >&2
dd if=/dev/zero bs=65536 count=4 2>/dev/null
exit 50
""",
            )
            env = dict(INHERITED="yes", RT_TEST_SEED="7", RT_ENGINE="x", RT_GUARD="x", XML_OUTPUT_FILE="x")
            suite = common.Suite("suite", program, program, program, environment=env)
            args = SimpleNamespace(jobs=256, grace=10, seed=9, memory_mib=0, output_limit=200000)
            with closing(processes.Monitors(args, common.Interrupt())) as pool:
                pool.start((0, 1, "plain"), suite, {"id": "1", "name": "crate::test"}, 2000)
                _, result = pool.next(lambda: None)
            self.assertEqual(result.status(), ("exit", 50))
            self.assertEqual(result.stderr, b"yes/9///\n")
            self.assertEqual(result.stdout_bytes, 262144)
            self.assertEqual(result.stdout, bytes(200000))

    def test_partial_protocol_frame_cannot_extend_a_deadline(self):
        with tempfile.TemporaryDirectory() as name, patch.object(processes, "CONTROL_TIMEOUT", 0.25):
            peer = script(
                Path(name) / "peer", PRELUDE + "for _ in range(100):\n    os.write(1,b'x'); time.sleep(.03)"
            )
            with closing(processes.Channel(peer, common.Interrupt(), 1000)) as core:
                with self.assertRaisesRegex(common.Problem, "no complete response"):
                    core.read()

    def test_invalid_guard_status_and_overflows_are_rejected(self):
        for kind, code in (
            ("exit", 256),
            ("signal", 0),
            ("signal", 65),
            ("cancel", 0),
            ("timeout", 1),
            ("infra", 0),
            ("infra", 2**32 - 1),
            ("exit", 2**64),
            ("other", 1),
        ):
            with self.subTest(kind=kind, code=code), self.assertRaises(common.Problem):
                processes.unpack(f"RHG1 {kind} {code} 0 0 0 0 0 0\n".encode(), 64)


if __name__ == "__main__":
    unittest.main()
