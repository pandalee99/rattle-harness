"""Bounded Linux transports for the native scheduler and single-process monitors."""

from __future__ import annotations

import errno
import io
import os
import select
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from common import Problem

CONTROL_TIMEOUT = 60
FINAL_TIMEOUT = 5


def executable(env, filename):
    here = Path(__file__).resolve().parent
    candidates = (
        [Path(os.environ[env])]
        if env in os.environ
        else [
            here / filename,
            here.parent / "build" / filename,
            here.parent / "bazel-bin" / ("engine/rattle_core" if env == "RT_ENGINE" else filename),
        ]
    )
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.absolute())
    raise Problem(f"cannot execute {filename}. Run scripts/build or set {env}.")


class Channel:
    """Bounded control pipe. A dead or wedged engine is an infrastructure error."""

    def __init__(self, path, interrupt, max_row):
        self.max_row = max_row
        self.interrupt = interrupt
        self.diagnostic = bytearray()
        self.pending = bytearray()
        self.proc = subprocess.Popen(
            [path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            start_new_session=True,
        )
        try:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                os.set_blocking(stream.fileno(), False)
            self.reader = select.poll()
            self.writer = select.poll()
            self.reader.register(self.proc.stdout, select.POLLIN)
            self.writer.register(self.proc.stdin, select.POLLOUT)
            for poller in (self.reader, self.writer):
                poller.register(self.proc.stderr, select.POLLIN)
        except OSError:
            self.close()
            raise

    def _diagnostics(self):
        # A noisy scheduler must neither fill the disk nor stall the protocol.
        stream = self.proc.stderr
        if stream.closed:
            return
        for _ in range(16):
            data = stream.read(65536)
            if data is None:
                return
            if not data:
                for poller in (self.reader, self.writer):
                    poller.unregister(stream)
                stream.close()
                return
            self.diagnostic.extend(data[: 16384 - len(self.diagnostic)])

    def failure(self, message):
        self._diagnostics()
        return Problem(message, log=self.diagnostic.decode("utf-8", "replace").strip())

    def _exited(self):
        # Retain the leader's PID until close() has signalled its process group.
        return os.waitid(os.P_PID, self.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)

    def _poll(self, poller, ms):
        ready = False
        for fd, _ in poller.poll(ms):
            if not self.proc.stderr.closed and fd == self.proc.stderr.fileno():
                self._diagnostics()
            else:
                ready = True
        return ready

    def _ready(self, poller, deadline, message):
        while True:
            self.interrupt.check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise self.failure(message)
            if self._poll(poller, min(100, max(1, int(remaining * 1000)))):
                self.interrupt.check()
                return
            if self._exited():
                # A final write can race poll(). A leaked descriptor must not
                # turn an already dead scheduler into a 60-second wait.
                if self._poll(poller, 0):
                    return
                raise self.failure("native scheduler exited with an open control pipe")

    def waiting(self):
        self.interrupt.check()
        if self.pending or self._poll(self.reader, 0) or self._exited():
            raise self.failure("native scheduler stopped waiting for an execution event")

    def write(self, data):
        deadline = time.monotonic() + CONTROL_TIMEOUT
        view = memoryview(data)
        while view:
            self._ready(self.writer, deadline, "native scheduler timed out receiving a command")
            try:
                view = view[os.write(self.proc.stdin.fileno(), view) :]
            except BlockingIOError:
                continue
            except BrokenPipeError as exc:
                raise self.failure("native scheduler rejected input") from exc

    def read(self):
        self.interrupt.check()
        deadline = time.monotonic() + CONTROL_TIMEOUT
        start = 0
        while True:
            end = self.pending.find(b"\n", start)
            if end > self.max_row or (end < 0 and len(self.pending) > self.max_row):
                raise self.failure("native scheduler response exceeded the frame limit")
            if end >= 0:
                row = bytes(self.pending[:end])
                del self.pending[: end + 1]
                return row.decode("utf-8").split("\t")
            self._ready(self.reader, deadline, "native scheduler sent no complete response")
            block = self.proc.stdout.read(65536)
            if block is None:
                continue
            if not block:
                raise self.failure("native scheduler exited before its summary")
            start = len(self.pending)
            self.pending.extend(block)

    def finish(self):
        self.proc.stdin.close()
        deadline = time.monotonic() + FINAL_TIMEOUT
        message = "native scheduler did not exit after its summary"
        if self.pending:
            raise self.failure("native scheduler wrote after its summary")
        self._ready(self.reader, deadline, message)
        if self.proc.stdout.read(1) != b"":
            raise self.failure("native scheduler wrote after its summary")
        while not (status := self._exited()):
            self.interrupt.check()
            if time.monotonic() >= deadline:
                raise self.failure(message)
            self._diagnostics()
            time.sleep(0.001)
        self.interrupt.check()
        if status.si_code != os.CLD_EXITED or status.si_status:
            raise self.failure("native scheduler returned an invalid final status")

    def close(self):
        try:
            with suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired as exc:
                raise Problem("native scheduler did not stop") from exc
        finally:
            self.proc.stdout.close()
            self.proc.stdin.close()
            self.proc.stderr.close()


@dataclass
class Observation:
    kind: str
    code: int
    duration_us: int
    peak_rss_kib: int
    stdout_bytes: int
    stderr_bytes: int
    stdout: bytes
    stderr: bytes
    cleanup_errno: int = 0
    deadline_exhausted: bool = False

    def status(self):
        """Transport failures and exhausted budgets take priority over raw status."""
        if self.cleanup_errno:
            return "infra", self.cleanup_errno
        if self.deadline_exhausted:
            return "timeout", 0
        return self.kind, self.code

    def event(self, key):
        idx, attempt, route = key
        kind, code = self.status()
        complete = len(self.stderr) == self.stderr_bytes
        diagnostic = self.stderr.hex() if (kind, code) == ("signal", signal.SIGILL) and complete else ""
        return f"E\t{idx}\t{attempt}\t{route}\t{kind}\t{code}\t{int(complete)}\t{diagnostic}\n"


def unpack(frame, limit):
    return _read_frame(io.BytesIO(frame), limit)


def valid_status(kind, code):
    bounds = {"exit": (0, 255), "signal": (1, 64), "cancel": (1, 64), "timeout": (0, 0), "infra": (1, 4095)}
    return kind in bounds and type(code) is int and bounds[kind][0] <= code <= bounds[kind][1]


def _read_frame(stream, limit):
    header = stream.readline(257)
    fields = header[:-1].split(b" ")
    if not header.endswith(b"\n") or len(fields) != 9 or fields[0] != b"RHG1":
        raise Problem("invalid supervisor header")
    if not all(0 < len(f) <= 20 and f.isdigit() and int(f) < 1 << 64 for f in fields[2:]):
        raise Problem("invalid supervisor measurement")
    kind = fields[1].decode("ascii", "replace")
    code, duration, rss, out, err, n, m = map(int, fields[2:])
    if not valid_status(kind, code):
        raise Problem("invalid supervisor status")
    if n != min(out, limit) or m != min(err, limit):
        raise Problem("inconsistent supervisor capture lengths")
    stdout, stderr = stream.read(n), stream.read(m)
    if len(stdout) != n or len(stderr) != m or stream.read(1):
        raise Problem("malformed or truncated supervisor response")
    return Observation(kind, code, duration, rss, out, err, stdout, stderr)


@dataclass
class Child:
    key: tuple
    proc: subprocess.Popen
    diag: object
    directory: Path
    deadline: float
    data: object


def _remove_tree(path, cleanup=None):
    """Keep normal rmtree semantics, including TemporaryDirectory's finalizer."""
    try:
        if cleanup is None:
            shutil.rmtree(path)
        else:
            cleanup()
        return
    except RecursionError:
        pass
    except OSError as exc:
        if exc.errno not in (errno.EMFILE, errno.ENFILE, errno.ENAMETOOLONG):
            raise

    # Some shutil versions recurse or hold an open descriptor per level.
    # Restart from what remains using at most two directory descriptors.
    # Validate directory identities on the way back up too: if a directory
    # moved, following ".." must never let us delete files in its new parent.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parents = []
    fd = os.open(path, flags)
    try:
        names = os.listdir(fd)
        while names or parents:
            descending = bool(names)
            if descending:
                name = names.pop()
                expected = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(expected.st_mode):
                    os.unlink(name, dir_fd=fd)
                    continue
                parents.append((os.fstat(fd), name, names))
            else:
                expected, name, names = parents.pop()
            old, fd = fd, os.open(name if descending else "..", flags, dir_fd=fd)
            os.close(old)
            if not os.path.samestat(expected, os.fstat(fd)):
                raise OSError(errno.ESTALE, "temporary directory moved during cleanup")
            if descending:
                names = os.listdir(fd)
            else:
                os.rmdir(name, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(path)


class Monitors:
    """One (bounded) pipe per active job. Only this thread spawns and signals."""

    def __init__(self, args, interrupt):
        self.args = args
        self.interrupt = interrupt
        self.guard = executable("RT_GUARD", "rt-guard")
        # Snapshot once. Re-decoding os.environ for every subprocess is a
        # measurable fraction of the cost of very short tests.
        self.environment = os.environ.copy()
        self.children = {}
        self.temp = tempfile.TemporaryDirectory(prefix="rattle-workers-", dir=os.environ.get("TEST_TMPDIR"))
        self.selector = selectors.DefaultSelector()
        self.cancelled = False

    def start(self, key, suite, test, timeout):
        self.interrupt.check()
        index, attempt, route = key
        if index in self.children or len(self.children) >= self.args.jobs or self.cancelled:
            raise Problem("native scheduler issued a conflicting launch")
        program = suite.io if route == "io" else suite.plain
        directory = Path(self.temp.name).absolute() / f"{index}-{attempt}-{route}"
        directory.mkdir()
        env = self.environment.copy()
        env.update(suite.environment or {})
        for name in (
            "TESTBRIDGE_TEST_ONLY",
            "TEST_SHARD_INDEX",
            "TEST_TOTAL_SHARDS",
            "TEST_SHARD_STATUS_FILE",
            "XML_OUTPUT_FILE",
            "RT_ENGINE",
            "RT_GUARD",
            "RT_BAZEL_PROCESSOR",
        ):
            env.pop(name, None)
        cwd = None
        if suite.runfiles:
            env.update(
                TEST_SRCDIR=str(suite.runfiles), TEST_WORKSPACE="_main", RUNFILES_DIR=str(suite.runfiles)
            )
            cwd = suite.runfiles / "_main"
            if not cwd.is_dir():
                cwd = suite.runfiles
        env.update(
            TMPDIR=str(directory),
            TEST_TMPDIR=str(directory),
            RT_TEST_ATTEMPT=str(attempt),
            RT_TEST_ID=test["id"],
            RT_TEST_NAME=test["name"],
            RT_TEST_SUITE=suite.label,
            RT_TEST_SEED=str(self.args.seed if self.args.seed is not None else 0),
        )
        cmd = [
            self.guard,
            str(timeout),
            str(self.args.grace),
            str(self.args.memory_mib),
            str(self.args.output_limit),
            "--",
            str(program),
            test["id"],
        ]
        # Reserve at most 16 MiB in total for partially received frames.
        # Otherwise 256 simultaneous captures could need 8 GiB in the host.
        with ExitStack() as opening:
            data = opening.enter_context(
                tempfile.SpooledTemporaryFile(max_size=(16 << 20) // self.args.jobs, dir=self.temp.name)
            )
            diag = opening.enter_context(tempfile.TemporaryFile())
            self.interrupt.check()
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=diag,
                    start_new_session=True,
                    env=env,
                    cwd=cwd,
                )
            except (OSError, ValueError) as exc:
                raise Problem(f"cannot launch supervisor for {test['name']}: {exc}") from exc
            opening.pop_all()  # Child now owns both streams.
        deadline = time.monotonic() + (timeout + self.args.grace) / 1000 + 15
        child = Child(key, proc, diag, directory, deadline, data)
        self.children[index] = child
        self.selector.register(proc.stdout, selectors.EVENT_READ, child)

    def cancel(self):
        if self.cancelled:
            return
        self.cancelled = True
        for child in self.children.values():
            child.proc.send_signal(self.interrupt.signum or signal.SIGTERM)
            child.deadline = min(child.deadline, time.monotonic() + 6 + self.args.grace / 1000)

    def _receive(self, child):
        stream = child.proc.stdout
        block = os.read(stream.fileno(), 131072)
        if block:
            child.data.write(block)
            if child.data.tell() > self.args.output_limit * 2 + 257:
                raise Problem("supervisor exceeded the frame limit")
            return None
        try:
            code = child.proc.wait(timeout=2)
        except subprocess.TimeoutExpired as exc:
            raise Problem("supervisor closed its pipe without exiting") from exc
        self.selector.unregister(stream)
        stream.close()
        del self.children[child.key[0]]
        with child.diag, child.data:
            if code:
                diagnostic = os.pread(child.diag.fileno(), 8192, 0).decode("utf-8", "replace")
                raise Problem(f"supervisor exited with status {code}", log=diagnostic)
            child.data.seek(0)
            observation = _read_frame(child.data, self.args.output_limit)
        try:
            _remove_tree(child.directory)
        except FileNotFoundError:
            # A test may have already removed its own temporary directory.
            if os.path.lexists(child.directory):
                observation.cleanup_errno = errno.ENOENT
        except OSError as exc:
            # Signal a per-test infrastructure error without destroying the
            # actual process result or following a substituted symlink.
            observation.cleanup_errno = exc.errno or errno.EIO
        return child.key, observation

    def next(self, check):
        if not self.children:
            raise Problem("scheduler is waiting without active processes")
        while True:
            check()
            now = time.monotonic()
            if any(now > child.deadline for child in self.children.values()):
                raise Problem("supervisor did not complete its timeout and cleanup protocol")
            for key, _ in self.selector.select(0.1):
                result = self._receive(key.data)
                if result is not None:
                    return result

    def close(self):
        # Reap the monitors before flushing any buffered spool files. A
        # full disk can make close() fail, even after earlier writes worked.
        with ExitStack() as cleanup:
            cleanup.callback(_remove_tree, self.temp.name, self.temp.cleanup)
            cleanup.callback(self.selector.close)
            for child in self.children.values():
                cleanup.callback(child.diag.close)
                cleanup.callback(child.data.close)
            self.cancel()
            # Loss of the only reader also requests immediate tree cleanup.
            for child in self.children.values():
                child.proc.stdout.close()
            until = time.monotonic() + 5 + self.args.grace / 1000
            stuck = []
            for child in self.children.values():
                try:
                    child.proc.wait(timeout=max(0, until - time.monotonic()))
                except subprocess.TimeoutExpired:
                    child.proc.kill()
                    stuck.append(child.proc)
            until = time.monotonic() + 2
            for proc in stuck:
                try:
                    proc.wait(timeout=max(0, until - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise Problem("supervisor did not stop after SIGKILL") from exc
