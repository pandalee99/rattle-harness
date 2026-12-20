"""Deadline and cancellation for trusted build and proof tools."""

from __future__ import annotations

import codecs
import errno
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import suppress

import reports
from common import Problem

MAX_RESPONSE = 256 * 1024 * 1024
LOG_EDGE = 65_536


if sys.platform == "darwin" and not hasattr(os, "waitid"):
    # Darwin provides waitid(2) but CPython does not always expose it.
    # Mirror the 64-bit Darwin siginfo_t from <sys/signal.h>. Using waitpid
    # instead would release the group leader before cleanup.
    import ctypes as c

    class _SigInfo(c.Structure):
        _fields_ = [
            ("signo", c.c_int),
            ("error", c.c_int),
            ("code", c.c_int),
            ("pid", c.c_int),
            ("uid", c.c_uint),
            ("status", c.c_int),
            ("addr", c.c_void_p),
            ("value", c.c_void_p),
            ("band", c.c_long),
            ("reserved", c.c_ulong * 7),
        ]

    _waitid = c.CDLL(None, use_errno=True).waitid
    _waitid.argtypes = [c.c_int, c.c_uint, c.POINTER(_SigInfo), c.c_int]
    _waitid.restype = c.c_int


def _stopped(proc):
    # Retain the pid until the last signal to the process group. Reaping a
    # launcher early can leave a client alive or let its pid be reused.
    flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
    if hasattr(os, "waitid"):
        return os.waitid(os.P_PID, proc.pid, flags)
    info = _SigInfo()
    if _waitid(os.P_PID, proc.pid, c.byref(info), flags) < 0:
        error = c.get_errno()
        if error == errno.EINTR:
            return False
        raise OSError(error, os.strerror(error))
    return info.pid == proc.pid


def _response_size(out, operation):
    size = os.fstat(out.fileno()).st_size
    if size > MAX_RESPONSE:
        raise Problem(f"{operation} response exceeds {MAX_RESPONSE >> 20} MiB")
    return size


def _observe(proc, interrupt, deadline, operation, out):
    while True:
        stopped = _stopped(proc)
        interrupt.check()
        # A delayed poll cannot establish that the command finished in time.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Problem(f"{operation} exceeded its deadline", kind="build_timeout")
        if stopped:
            return
        _response_size(out, operation)
        # Leave a chance to observe completion even for sub-20 ms deadlines.
        time.sleep(min(0.02, remaining / 2))


def _signal_group(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        return True
    except PermissionError:
        # Darwin's killpg excludes zombies, then reports EPERM if no
        # candidate remains. Check for a surviving group once we reap.
        if sys.platform != "darwin" or not _stopped(proc):
            raise
        return False
    return True


def _stop_group(proc, operation):
    if not _stopped(proc):
        # Give a live Bazel client a chance to cancel the action first.
        _signal_group(proc, signal.SIGINT)
        deadline = time.monotonic() + 5
        while not _stopped(proc) and time.monotonic() < deadline:
            time.sleep(0.02)
    # A launcher can exit with clients still running. The private group is
    # ours until wait(), including on success. Detached servers are outside it.
    try:
        delivered = _signal_group(proc, signal.SIGKILL)
    finally:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired as exc:
            raise Problem(f"{operation} did not stop after SIGKILL") from exc
    if not delivered:
        # Never send another signal to a potentially recycled group id.
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return
        raise PermissionError(f"could not terminate the {operation} process group")


def _diagnostics(err):
    """Keep short diagnostics intact and avoid cutting a UTF-8 character at either edge."""
    fd = err.fileno()
    size = os.fstat(fd).st_size
    if size <= 2 * LOG_EDGE:
        return os.pread(fd, size, 0).decode("utf-8", "replace").strip()
    # The incremental decoder holds back an incomplete final character.
    head = codecs.getincrementaldecoder("utf-8")("replace").decode(os.pread(fd, LOG_EDGE, 0))
    tail = os.pread(fd, LOG_EDGE, size - LOG_EDGE)
    start = 0
    while start < min(3, len(tail)) and tail[start] & 0xC0 == 0x80:
        start += 1
    return (head + "\n[... build log shortened ...]\n" + tail[start:].decode("utf-8", "replace")).strip()


def invoke(a, interrupt, cmd, operation, *, env=None):
    if a.verbose:
        reports.diagnostic("$ " + shlex.join(cmd))
    interrupt.check()
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        deadline = time.monotonic() + a.build_timeout / 1000
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True, env=env
            )
        except OSError as exc:
            raise Problem(f"cannot start {operation} ({cmd[0]}): {exc}") from exc
        try:
            try:
                _observe(proc, interrupt, deadline, operation, out)
            finally:
                _stop_group(proc, operation)
                interrupt.check()
            size = _response_size(out, operation)
        except Problem as exc:
            # Preserve the cause of a timeout or cancellation even if the disk failed.
            with suppress(OSError):
                exc.log = _diagnostics(err)
            raise
        log = _diagnostics(err)
        if a.verbose and log:
            reports.diagnostic(log)
        output = os.pread(out.fileno(), size, 0)
        if len(output) != size:
            raise Problem(f"incomplete response from {operation}", log=log)
        try:
            text = output.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Problem(f"invalid UTF-8 response from {operation}", log=log) from exc
        interrupt.check()
        return proc.returncode, text, log
