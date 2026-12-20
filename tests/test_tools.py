"""Deadlines, process-group lifetime and build diagnostics at the host boundary."""

import ctypes
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
import common  # noqa: E402
import tools  # noqa: E402


class ToolBoundary(unittest.TestCase):
    def diagnostic(self, data):
        with tempfile.TemporaryFile() as err:
            err.write(data)
            err.flush()
            return tools._diagnostics(err)

    def test_ordinary_log_does_not_split_a_compiler_diagnostic(self):
        text = "x" * (tools.LOG_EDGE - 10) + "\ncannot find value foo"
        self.assertEqual(self.diagnostic(text.encode()), text)
        exact = b"a" * (2 * tools.LOG_EDGE)
        self.assertEqual(self.diagnostic(exact), exact.decode())
        self.assertEqual(self.diagnostic(b"raw:\xff"), "raw:�")

    def test_shortened_log_never_splits_a_utf8_character(self):
        for char in ("é", "中", "🌍"):
            raw = char.encode()
            for cut in range(1, len(raw)):
                with self.subTest(char=char, cut=cut):
                    head = b"a" * (tools.LOG_EDGE - cut)
                    tail = b"b" * (tools.LOG_EDGE - (len(raw) - cut))
                    data = head + raw + b"omitted" + raw + tail
                    self.assertEqual(
                        self.diagnostic(data),
                        head.decode() + "\n[... build log shortened ...]\n" + tail.decode(),
                    )

    def test_late_poll_cannot_accept_an_already_finished_command(self):
        # Simulate the host being descheduled during a short deadline.
        delays = []
        clock = SimpleNamespace(monotonic=lambda: 1 if delays else 0, sleep=delays.append)
        with (
            tempfile.TemporaryFile() as out,
            patch.object(tools, "time", clock),
            patch.object(tools, "_stopped", side_effect=[None, True]),
            self.assertRaises(common.Problem) as caught,
        ):
            tools._observe(None, common.Interrupt(), 0.005, "build", out)
        self.assertEqual(caught.exception.kind, "build_timeout")
        self.assertTrue(0 < delays[0] < 0.005)

    def test_oversized_response_is_rejected_while_the_tool_is_running(self):
        with tempfile.TemporaryFile() as out, patch.object(tools, "_stopped", return_value=None):
            out.truncate(tools.MAX_RESPONSE + 1)
            with self.assertRaisesRegex(common.Problem, "response exceeds"):
                tools._observe(None, common.Interrupt(), time.monotonic() + 5, "query", out)

    def test_never_signal_a_reused_pid_and_reap_even_if_signalling_fails(self):
        proc = Mock(pid=123)
        with patch.object(tools, "_stopped", side_effect=ChildProcessError), patch("tools.os.killpg") as send:
            with self.assertRaises(ChildProcessError):
                tools._stop_group(proc, "query")
            send.assert_not_called()
        with patch.object(tools, "_stopped", return_value=True):
            with patch("tools.os.killpg", side_effect=PermissionError), self.assertRaises(PermissionError):
                tools._stop_group(proc, "query")
        proc.wait.assert_called_once()

    def test_darwin_checks_for_other_members_when_the_leader_is_a_zombie(self):
        for probe in (ProcessLookupError, PermissionError, None):
            with (
                self.subTest(probe=probe),
                patch.object(sys, "platform", "darwin"),
                patch.object(tools, "_stopped", return_value=True),
                patch("tools.os.killpg", side_effect=[PermissionError, probe]) as send,
            ):
                proc = Mock(pid=123)
                if probe is ProcessLookupError:
                    tools._stop_group(proc, "query")
                else:
                    with self.assertRaises(PermissionError):
                        tools._stop_group(proc, "query")
                self.assertEqual(send.call_args_list, [call(123, signal.SIGKILL), call(123, 0)])
                proc.wait.assert_called_once()


@unittest.skipUnless(sys.platform in ("linux", "darwin"), "requires waitid and process groups")
class ToolProcesses(unittest.TestCase):
    def invoke(self, program, *args, timeout=5000, interrupt=None):
        return tools.invoke(
            SimpleNamespace(verbose=False, build_timeout=timeout),
            interrupt or common.Interrupt(),
            [sys.executable, "-IB", "-c", program, *map(str, args)],
            "test tool",
        )

    def test_timeout_and_cancellation_preserve_progress(self):
        source = """
import os, signal, sys, time
signal.signal(signal.SIGINT, lambda *_: os._exit(0))
os.write(2, "checking 账本\\n".encode())
parent = int(sys.argv[1])
if parent and os.getppid() == parent:
    os.kill(parent, signal.SIGTERM)
time.sleep(10)
"""
        for parent, timeout, kind, code in (
            (0, 1000, "build_timeout", 3),
            (os.getpid(), 5000, "cancelled", 143),
        ):
            with self.subTest(kind=kind), common.Interrupt() as interrupt:
                with self.assertRaises(common.Problem) as caught:
                    self.invoke(source, parent, timeout=timeout, interrupt=interrupt)
                self.assertEqual((caught.exception.kind, caught.exception.code), (kind, code))
                self.assertEqual(caught.exception.log, "checking 账本")

    def test_invalid_structured_response_preserves_diagnostics(self):
        with self.assertRaisesRegex(common.Problem, "UTF-8") as caught:
            self.invoke(r"import os; os.write(2,b'context'); os.write(1,b'\xff')")
        self.assertEqual(caught.exception.log, "context")

    def test_waitid_keeps_the_leader_until_wait(self):
        with subprocess.Popen(
            [sys.executable, "-IB", "-c", "import sys; sys.stdin.read(); sys.exit(17)"],
            stdin=subprocess.PIPE,
            start_new_session=True,
        ) as proc:
            self.assertFalse(tools._stopped(proc))
            proc.stdin.close()
            deadline = time.monotonic() + 5
            while not tools._stopped(proc):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertTrue(tools._stopped(proc))
            self.assertEqual(proc.wait(), 17)
            with self.assertRaises(ChildProcessError):
                tools._stopped(proc)

    @unittest.skipUnless(sys.platform == "linux", "uses PR_SET_CHILD_SUBREAPER")
    def test_success_and_failure_reap_clients_but_leave_detached_servers(self):
        # Adopt this test's grandchildren to inspect and reap them ourselves.
        libc = ctypes.CDLL(None)
        before = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(before), 0, 0, 0), 0)  # PR_GET_CHILD_SUBREAPER
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)  # PR_SET_CHILD_SUBREAPER
        self.addCleanup(libc.prctl, 36, before.value, 0, 0, 0)
        source = """
import os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
for role in ('client', 'server'):
    reader, writer = os.pipe()
    if os.fork() == 0:
        os.close(reader)
        if role == 'server':
            os.setsid()
        (root / role).write_text(str(os.getpid()))
        os.close(writer)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (root / 'release').exists():
            time.sleep(.005)
        os._exit(0)
    os.close(writer)
    os.read(reader, 1)
    os.close(reader)
print("ready")
sys.exit(int(sys.argv[2]))
"""
        for code in (0, 17):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                try:
                    self.assertEqual(self.invoke(source, root, code), (code, "ready\n", ""))
                    client, server = (int((root / role).read_text()) for role in ("client", "server"))
                    self.assertEqual(self.wait_child(client), -signal.SIGKILL)
                    self.assertEqual(os.waitpid(server, os.WNOHANG), (0, 0))
                    (root / "release").touch()
                    self.assertEqual(self.wait_child(server), 0)
                finally:
                    for role in ("client", "server"):
                        if (root / role).is_file():
                            pid = int((root / role).read_text())
                            with suppress(ChildProcessError):
                                if os.waitpid(pid, os.WNOHANG)[0] == 0:
                                    os.kill(pid, signal.SIGKILL)
                                    os.waitpid(pid, 0)

    def wait_child(self, pid):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            child, status = os.waitpid(pid, os.WNOHANG)
            if child:
                return os.waitstatus_to_exitcode(status)
            time.sleep(0.005)
        self.fail(f"worker {pid} did not terminate")


if __name__ == "__main__":
    unittest.main()
