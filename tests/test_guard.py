"""Black-box Linux tests for the single-invocation RHG1 supervisor."""

import ctypes
import errno
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path


def python(script, *args):
    return [sys.executable, "-I", "-S", "-c", script, *args]


@dataclass(frozen=True)
class Frame:
    kind: str
    code: int
    elapsed_us: int
    rss_kib: int
    out_total: int
    err_total: int
    out: bytes
    err: bytes


# Synchronize across processes with a pipe instead of hoping that forks have
# finished by a particular time. All descendants keep the capture pipes open.
FAMILY = """
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
reader, writer = os.pipe()
for detach in (False, True):
    if os.fork() == 0:
        os.close(reader)
        if detach:
            os.setsid()
            if os.fork() == 0:
                os.setsid()
        os.write(writer, (str(os.getpid()) + "\\n").encode())
        os.close(writer)
        time.sleep(20)
        os._exit(1)
os.close(writer)
with os.fdopen(reader) as f:
    family = [os.getpid()] + [int(f.readline()) for _ in range(3)]
print(*family, flush=True)
if len(sys.argv) > 2:
    with open(sys.argv[2] + ".part", "w") as f:
        print(*family, file=f)
    os.replace(sys.argv[2] + ".part", sys.argv[2])
if sys.argv[1] == "signal":
    os.kill(os.getpid(), signal.SIGILL)
elif sys.argv[1] == "wait":
    time.sleep(20)
sys.exit(50)
"""


def wait_for_file(path, timeout=5):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"no readiness marker at {path}")
        time.sleep(0.005)


@unittest.skipUnless(sys.platform == "linux", "requires Linux process supervision")
class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if "RT_GUARD" in os.environ:
            cls.guard = str(Path(os.environ["RT_GUARD"]).resolve(strict=True))
            return
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.guard = str(Path(tmp.name) / "rt-guard")
        source = Path(__file__).resolve().parents[1] / "guard" / "guard.c"
        subprocess.run(
            [
                os.environ.get("CC", "cc"),
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pedantic",
                "-O2",
                str(source),
                "-o",
                cls.guard,
            ],
            check=True,
        )

    def command(self, program, *, timeout=3000, grace=50, memory=0, limit=4096):
        return [
            self.guard,
            str(timeout),
            str(grace),
            str(memory),
            str(limit),
            "--",
            *program,
        ]

    def frame(self, data, limit=4096):
        header, newline, raw = data.partition(b"\n")
        self.assertTrue(newline)
        fields = header.decode("ascii").split(" ")
        self.assertEqual(len(fields), 9, header)
        self.assertEqual(fields[0], "RHG1")
        self.assertIn(fields[1], {"exit", "signal", "timeout", "cancel", "infra"})
        self.assertTrue(all(num.isdigit() for num in fields[2:]), header)
        code, elapsed, rss, total_out, total_err, outs, errs = map(int, fields[2:])
        self.assertEqual(outs, min(total_out, limit))
        self.assertEqual(errs, min(total_err, limit))
        self.assertEqual(len(raw), outs + errs)
        return Frame(fields[1], code, elapsed, rss, total_out, total_err, raw[:outs], raw[outs:])

    def capture(self, command, limit=4096, **kwargs):
        p = subprocess.run(command, check=False, capture_output=True, timeout=8, **kwargs)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, b"")
        return self.frame(p.stdout, limit)

    def invoke(self, program, **options):
        return self.capture(self.command(program, **options), options.get("limit", 4096))

    def assert_family_gone(self, raw):
        pids = tuple(map(int, raw.split()))
        self.assertEqual(len(set(pids)), 4)
        for pid in pids:
            self.assertFalse(Path(f"/proc/{pid}").exists(), f"process {pid} survived")

    def test_options_are_strict(self):
        for key, values in {
            "timeout": ("", "-1", "0", " 1", "+1", "86400001", "1e4", "1" * 100),
            "grace": ("-1", "10001"),
            "memory": ("-1", "1048577"),
            "limit": ("0", "42x", "16777217"),
        }.items():
            for bad in values:
                with self.subTest(option=key, value=bad):
                    command = self.command(["/bin/true"], **{key: bad})
                    p = subprocess.run(command, check=False, capture_output=True, timeout=2)
                    self.assertEqual((p.returncode, p.stdout), (2, b""))
                    self.assertIn(b"Usage:", p.stderr)
        for args in (
            [],
            ["1", "0", "0", "1", "--"],
            ["1", "0", "0", "1", "invalid", "/bin/true"],
        ):
            p = subprocess.run([self.guard, *args], check=False, capture_output=True, timeout=2)
            self.assertEqual(p.returncode, 2)
        out = self.invoke(["/bin/true"], timeout=86400000, grace=10000, memory=1048576, limit=16777216)
        self.assertEqual((out.kind, out.code), ("exit", 0))

    def test_exit_is_not_a_signal_or_supervisor_status(self):
        for code in (0, 1, 50, 51, 52, 124, 126, 127, 132, 133, 255):
            with self.subTest(code=code):
                r = self.invoke(["/bin/sh", "-c", f"exit {code}"])
                self.assertEqual((r.kind, r.code), ("exit", code))
                self.assertGreater(r.elapsed_us, 0)

    def test_signal_is_not_an_exit_code(self):
        for sig in ("ILL", "TRAP", "SEGV", "ABRT", "PIPE", "KILL", "TERM", "INT"):
            with self.subTest(signal=sig):
                r = self.invoke(["/bin/sh", "-c", f"kill -{sig} $$"])
                self.assertEqual((r.kind, r.code), ("signal", getattr(signal, "SIG" + sig)))

    def test_exec_errors_are_distinct_and_never_start_a_shell(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "no assigned interpreter"
            r = self.invoke([str(path)])
            self.assertEqual((r.kind, r.code), ("infra", errno.ENOENT))
            path.write_text("echo should-not-run\n")
            path.chmod(0o600)
            r = self.invoke([str(path)])
            self.assertEqual((r.kind, r.code), ("infra", errno.EACCES))
            path.chmod(0o700)
            r = self.invoke([str(path)])
            self.assertEqual((r.kind, r.code, r.out), ("infra", errno.ENOEXEC, b""))

    def test_binary_logs_and_verbatim_arguments(self):
        arg = "quote \" $HOME ' ; \n 测试"
        program = python(
            "import os, sys; os.write(1, os.fsencode(sys.argv[1]) + bytes(range(256))); "
            "os.write(2, bytes(reversed(range(256))))",
            arg,
        )
        r = self.invoke(program)
        self.assertEqual((r.kind, r.code), ("exit", 0))
        self.assertEqual(r.out, arg.encode() + bytes(range(256)))
        self.assertEqual(r.err, bytes(reversed(range(256))))

    def test_session_stdin_and_inherited_fds(self):
        with tempfile.TemporaryFile() as inherited:
            fd = inherited.fileno()
            code = """
import os, sys
assert os.getpid() == os.getsid(0) == os.getpgrp()
assert os.readlink("/proc/self/fd/0") == "/dev/null" and os.read(0, 1) == b""
assert not os.path.exists("/proc/self/fd/" + sys.argv[1])
try:
    target = os.readlink("/proc/%d/fd/%s" % (os.getppid(), sys.argv[1]))
except FileNotFoundError:
    pass
else:
    assert target != sys.argv[2]
"""
            target = os.readlink(f"/proc/self/fd/{fd}")
            r = self.capture(
                self.command(python(code, str(fd), target)),
                input=b"must not reach the test",
                pass_fds=(fd,),
            )
            self.assertEqual((r.kind, r.code), ("exit", 0), r.err)

    def test_ignored_dispositions_and_signal_masks_do_not_leak(self):
        wrapper = """
import os, signal, sys
signal.signal(signal.SIGCHLD, signal.SIG_IGN)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGUSR1})
os.execv(sys.argv[1], sys.argv[1:])
"""
        r = self.capture(python(wrapper, *self.command(["/bin/sh", "-c", "kill -TERM $$"])))
        self.assertEqual((r.kind, r.code), ("signal", signal.SIGTERM))

    def test_address_space_and_coredump_caps(self):
        probe = """
import resource
print(*resource.getrlimit(resource.RLIMIT_AS), *resource.getrlimit(resource.RLIMIT_CORE))
pages = bytearray(4 * 1024 * 1024)
try:
    bytearray(128 * 1024 * 1024)
except MemoryError:
    print("bounded")
"""
        for initial, request, expected in ((96, 64, 64), (64, 96, 64)):
            with self.subTest(initial=initial, request=request):
                wrapper = f"""
import os, resource, sys
resource.setrlimit(resource.RLIMIT_AS, ({initial} * 1024**2, 128 * 1024**2))
os.execv(sys.argv[1], sys.argv[1:])
"""
                result = self.capture(python(wrapper, *self.command(python(probe), memory=request)))
                self.assertEqual(result.code, 0, result.err)
                self.assertGreaterEqual(result.rss_kib, 4096)
                size = expected * 1024**2
                self.assertEqual(result.out, f"{size} {size} 0 0\nbounded\n".encode())

    def test_fd_exhaustion_before_start_is_infrastructure(self):
        wrapper = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_NOFILE, (8, 8))
os.execv(sys.argv[1], sys.argv[1:])
"""
        result = self.capture(python(wrapper, *self.command(["/bin/true"])))
        self.assertEqual((result.kind, result.code), ("infra", errno.EMFILE))

    def test_head_tail_and_byte_counts(self):
        code = """
import os
for n in [1, 12, 3, 128, 512, 16, 32, 1024]:
    os.write(1, bytes(range(256)) * n)
    os.write(2, bytes(reversed(range(256))) * n)
"""
        source = bytes(range(256)) * (1 + 12 + 3 + 128 + 512 + 16 + 32 + 1024)
        for limit in (
            1,
            2,
            3,
            13,
            4096,
            65537,
            len(source) - 1,
            len(source),
            len(source) + 1,
        ):
            with self.subTest(limit=limit):
                r = self.invoke(python(code), limit=limit)
                self.assertEqual((r.kind, r.code), ("exit", 0))
                self.assertEqual((r.out_total, r.err_total), (len(source), len(source)))
                for got, expected in ((r.out, source), (r.err, source[::-1])):
                    head = limit // 2
                    if len(expected) > limit:
                        expected = expected[:head] + expected[head - limit :]
                    self.assertEqual(got, expected)

    def test_infinite_output_cannot_starve_deadline_or_other_stream(self):
        code = """
import os, signal
signal.signal(signal.SIGTERM, signal.SIG_IGN)
fd = 1 if os.fork() else 2
while True:
    os.write(fd, bytes([fd]) * 65536)
"""
        r = self.invoke(python(code), timeout=300, grace=20, limit=29)
        self.assertEqual((r.kind, r.code), ("timeout", 0))
        self.assertGreaterEqual(r.elapsed_us, 319000)
        self.assertGreater(min(r.out_total, r.err_total), 29)
        self.assertEqual((r.out, r.err), (b"\x01" * 29, b"\x02" * 29))

    def test_output_larger_than_guard_memory_limit(self):
        # Emit 96 MiB under a 64 MiB limit on the guard itself.
        wrapper = """
import os, resource, sys
resource.setrlimit(resource.RLIMIT_AS, (64 * 1024**2, 64 * 1024**2))
os.execv(sys.argv[1], sys.argv[1:])
"""
        writer = """
import os
for value in range(96):
    os.write(1, bytes([value]) * 1024**2)
"""
        limit = 1025
        cmd = self.command(python(writer), timeout=5000, limit=limit)
        r = self.capture(python(wrapper, *cmd), limit)
        self.assertEqual((r.kind, r.code), ("exit", 0), r.err)
        self.assertEqual(r.out_total, 96 * 1024**2)
        self.assertEqual(r.out, bytes(512) + bytes([95]) * 513)

    def test_timeout_survives_cooperative_exit(self):
        code = """
import os, signal
def term(sig, context):
    os.write(2, b"shutting down")
    os._exit(50)
signal.signal(signal.SIGTERM, term)
signal.pause()
"""
        r = self.invoke(python(code), timeout=300, grace=500)
        self.assertEqual((r.kind, r.code, r.err), ("timeout", 0, b"shutting down"))

    def test_stopped_test_and_minimum_timeout(self):
        for ms in (1, 50):
            r = self.invoke(["/bin/sh", "-c", "kill -STOP $$; sleep 20"], timeout=ms, grace=0)
            self.assertEqual((r.kind, r.code), ("timeout", 0))

    def test_descheduled_guard_cannot_pass_a_late_exit(self):
        # Pause the guard while the test exceeds its deadline and returns 50.
        # Both the deadline and exit are visible at the next observation.
        code = """
import sys, time
open(sys.argv[1], 'w').close()
time.sleep(0.35)
sys.exit(50)
"""
        with tempfile.TemporaryDirectory() as d:
            ready = Path(d) / "ready"
            command = self.command(python(code, str(ready)), timeout=250)
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                wait_for_file(ready)
                p.send_signal(signal.SIGSTOP)
                try:
                    time.sleep(0.45)
                finally:
                    p.send_signal(signal.SIGCONT)
                data, err = p.communicate(timeout=5)
                self.assertEqual((p.returncode, err), (0, b""))
            r = self.frame(data)
            self.assertEqual((r.kind, r.code), ("timeout", 0))

    def test_pending_cancel_does_not_start_program(self):
        wrapper = """
import os, signal, sys
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
os.kill(os.getpid(), signal.SIGTERM)
os.execv(sys.argv[1], sys.argv[1:])
"""
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "started"
            r = self.capture(python(wrapper, *self.command(["/usr/bin/touch", str(marker)])))
            self.assertEqual((r.kind, r.code), ("cancel", signal.SIGTERM))
            self.assertFalse(marker.exists())

    def test_second_cancel_ends_grace_early(self):
        code = """
import signal, sys
def term(sig, context):
    open(sys.argv[2], 'w').close()
signal.signal(signal.SIGTERM, term)
open(sys.argv[1], 'w').close()
while True:
    signal.pause()
"""
        with tempfile.TemporaryDirectory() as d:
            started, terminating = Path(d) / "ready", Path(d) / "term"
            command = self.command(python(code, str(started), str(terminating)), grace=10000)
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                wait_for_file(started)
                p.send_signal(signal.SIGINT)
                wait_for_file(terminating)
                p.send_signal(signal.SIGTERM)
                data, err = p.communicate(timeout=3)
                self.assertEqual((p.returncode, err), (0, b""))
            r = self.frame(data)
            self.assertEqual((r.kind, r.code), ("cancel", signal.SIGINT))

    def test_normal_signal_timeout_all_reap_new_sessions(self):
        for mode, kind, code in (
            ("exit", "exit", 50),
            ("signal", "signal", signal.SIGILL),
            ("wait", "timeout", 0),
        ):
            with self.subTest(mode=mode):
                timeout = 500 if mode == "wait" else 3000
                r = self.invoke(python(FAMILY, mode), timeout=timeout, grace=20)
                self.assert_family_gone(r.out)
                self.assertEqual((r.kind, r.code), (kind, code), r.err)

    def test_cancellation_reaps_new_sessions(self):
        for sig in (
            signal.SIGINT,
            signal.SIGTERM,
            signal.SIGHUP,
            signal.SIGQUIT,
            signal.SIGUSR1,
        ):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as d:
                ready = Path(d) / "ready"
                command = self.command(python(FAMILY, "wait", str(ready)), grace=20)
                with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                    wait_for_file(ready)
                    p.send_signal(sig)
                    data, err = p.communicate(timeout=6)
                    self.assertEqual((p.returncode, err), (0, b""))
                r = self.frame(data)
                self.assert_family_gone(r.out)
                self.assertEqual((r.kind, r.code), ("cancel", sig))

    def adopt_orphans(self):
        # Do not depend on a container's PID 1 to take care of zombies.
        libc = ctypes.CDLL(None, use_errno=True)
        before = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(before), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(libc.prctl, 36, before.value, 0, 0, 0)

    def test_exec_with_unrelated_children_refuses_to_supervise(self):
        self.adopt_orphans()
        launcher = """
import os, sys, time
child = os.fork()
if not child:
    time.sleep(0.15)
    os._exit(42)
with open(sys.argv[1], "w") as f:
    print(child, file=f)
os.execv(sys.argv[2], sys.argv[2:])
"""
        with tempfile.TemporaryDirectory() as d:
            pidfile = Path(d) / "pid"
            cmd = self.command(["/bin/true"])
            r = self.capture(python(launcher, str(pidfile), *cmd))
            pid = int(pidfile.read_text())
            self.assertEqual(os.waitpid(pid, 0), (pid, 42 << 8))
            self.assertEqual((r.kind, r.code), ("infra", errno.EBUSY))

    def test_parent_death_cancels_guard_and_reaps_descendants(self):
        self.adopt_orphans()
        launcher = """
import signal, subprocess, sys
guard = subprocess.Popen(sys.argv[2:])
with open(sys.argv[1], "w") as f:
    print(guard.pid, file=f)
signal.pause()
"""
        with tempfile.TemporaryDirectory() as d:
            ready, pidfile = Path(d) / "ready", Path(d) / "guard.pid"
            command = self.command(python(FAMILY, "wait", str(ready)), grace=20)
            with subprocess.Popen(
                python(launcher, str(pidfile), *command),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as p:
                try:
                    wait_for_file(ready)
                finally:
                    p.kill()
                data, err = p.communicate(timeout=6)
                self.assertEqual(err, b"")
            pid = int(pidfile.read_text())
            self.assertEqual(os.waitpid(pid, 0), (pid, 0))
            r = self.frame(data)
            self.assert_family_gone(r.out)
            self.assertEqual((r.kind, r.code), ("cancel", signal.SIGTERM))

    def test_orphans_do_not_accumulate_as_zombies_while_test_runs(self):
        code = """
import os, time
reader, writer = os.pipe()
if os.fork() == 0:
    if os.fork() == 0:
        os.write(writer, str(os.getpid()).encode())
    os._exit(0)
os.close(writer)
pid = int(os.read(reader, 1024))
os.wait()
until = time.monotonic() + 1
while os.path.exists('/proc/%d' % pid):
    if time.monotonic() >= until:
        raise SystemExit("adopted zombie was not reaped")
    time.sleep(0.005)
"""
        r = self.invoke(python(code))
        self.assertEqual((r.kind, r.code), ("exit", 0), r.err)

    def test_broken_result_pipe_is_not_a_successful_capture(self):
        with tempfile.TemporaryDirectory() as d:
            ready = Path(d) / "ready"
            cmd = self.command(python(FAMILY, "wait", str(ready)), timeout=15000)
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
                wait_for_file(ready)
                p.stdout.close()
                self.assertEqual(p.wait(timeout=4), 1)
                self.assertIn(b"cannot write RHG1", p.stderr.read())
            self.assert_family_gone(ready.read_bytes())

    def test_orphaned_before_main_sees_the_lost_result_reader(self):
        # The launcher dies before exec, hence before PR_SET_PDEATHSIG can
        # observe the original parent. Its pipe reader disappears with it.
        self.adopt_orphans()
        launcher = """
import os, sys, time
reader, writer = os.pipe()
parent = os.getpid()
child = os.fork()
if child:
    with open(sys.argv[1], 'w') as f:
        print(child, file=f)
    os._exit(0)
os.close(reader)
os.dup2(writer, 1)
os.close(writer)
while os.getppid() == parent:
    time.sleep(0.001)
os.execv(sys.argv[2], sys.argv[2:])
"""
        with tempfile.TemporaryDirectory() as d:
            pidfile, marker = Path(d) / "guard.pid", Path(d) / "started"
            cmd = self.command(["/usr/bin/touch", str(marker)])
            p = subprocess.run(
                python(launcher, str(pidfile), *cmd),
                capture_output=True,
                check=True,
                timeout=4,
            )
            pid = int(pidfile.read_text())
            self.assertEqual(os.waitpid(pid, 0), (pid, 1 << 8))
            self.assertIn(b"cannot write RHG1", p.stderr)
            self.assertFalse(marker.exists())

    def test_closed_stdout_fails_before_start(self):
        wrapper = "import os,sys; os.close(1); os.execv(sys.argv[1], sys.argv[1:])"
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "started"
            cmd = self.command(["/usr/bin/touch", str(marker)])
            p = subprocess.run(python(wrapper, *cmd), check=False, capture_output=True, timeout=2)
            self.assertEqual(p.returncode, 1)
            self.assertIn(b"RHG1", p.stderr)
            self.assertFalse(marker.exists())

    def test_concurrent_guards_do_not_reap_one_another(self):
        def once(n):
            r = self.invoke(["/bin/sh", "-c", f"echo {n}; exit {n}"])
            self.assertEqual((r.kind, r.code, r.out), ("exit", n, f"{n}\n".encode()))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(once, range(64)))


if __name__ == "__main__":
    unittest.main()
