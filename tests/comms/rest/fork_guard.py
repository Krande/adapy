"""Keep a forked child that is stuck from hanging the whole test run. Linux only.

At the time limit pytest-timeout ends an xdist worker with ``os._exit``. A child forked by a test
(``run_isolated``) holds a copy of the worker's pipe to the controller: while it lives, the
controller does not see that the worker is gone, and waits for ever. So every forked child is
SIGKILLed by the kernel when its worker process ends.

Not ``prctl(PR_SET_PDEATHSIG)``: that fires when the forking THREAD ends, and tests fork from
threads (event loops) that are gone before their process is.

The stacks of a stuck test come from ``faulthandler_timeout`` (pyproject.toml). A child forked while
its timer runs would block for ever on the first ``faulthandler`` call that touches the timer, as
the timer's thread is not in the child. So the timer is stopped around each fork.

Loaded by the ``conftest.py`` next to it, and by path in the test of this module: no relative
imports.
"""

from __future__ import annotations

import faulthandler
import os
import signal
import sys
import time

import pytest

if sys.platform.startswith("linux"):
    import fcntl

# A pipe nothing is written to, whose write end only this process holds.
_read_fd: int | None = None
_write_fd: int | None = None
_pipe_inode: int | None = None

# The running test's stack dump: when it is due (time.monotonic) and where it goes.
_dump_at: float | None = None
_dump_fd: int | None = None


def installed() -> bool:
    return _pipe_inode is not None


def install() -> None:
    global _read_fd, _write_fd, _pipe_inode
    if installed() or not sys.platform.startswith("linux"):
        return
    _read_fd, _write_fd = os.pipe()
    _pipe_inode = os.fstat(_read_fd).st_ino
    os.register_at_fork(before=_stop_dump_timer, after_in_parent=_restart_dump_timer, after_in_child=_in_child)


def _is_our_pipe(fd: int | None) -> bool:
    # A process that closed its descriptors may have reused the numbers for something else.
    try:
        return fd is not None and os.fstat(fd).st_ino == _pipe_inode
    except OSError:
        return False


def _in_child() -> None:
    """Ask for a SIGKILL once the pipe has no writer left, which is when the worker process ends.

    Runs right after the fork: plain system calls only, nothing that takes a lock another thread
    of the parent may have held.
    """
    global _read_fd, _write_fd, _dump_at
    _dump_at = None
    if _is_our_pipe(_write_fd):
        os.close(_write_fd)
    _write_fd = None
    if not _is_our_pipe(_read_fd):
        return
    try:
        # Who gets the signal is a property of the open file, so each process opens its own.
        own = os.open(f"/proc/self/fd/{_read_fd}", os.O_RDONLY | os.O_NONBLOCK)
        os.close(_read_fd)
        _read_fd = own  # kept open for the life of the process, and what a grandchild reopens
        fcntl.fcntl(own, fcntl.F_SETOWN, os.getpid())
        fcntl.fcntl(own, fcntl.F_SETSIG, signal.SIGKILL)
        fcntl.fcntl(own, fcntl.F_SETFL, os.O_NONBLOCK | os.O_ASYNC)
        try:
            if not os.read(own, 1):  # the worker ended before the signal was asked for
                os.kill(os.getpid(), signal.SIGKILL)
        except BlockingIOError:
            pass
    except OSError:
        pass  # no /proc: the child is left as it was


def _stop_dump_timer() -> None:
    if _dump_at is not None:
        faulthandler.cancel_dump_traceback_later()


def _restart_dump_timer() -> None:
    if _dump_at is not None and (left := _dump_at - time.monotonic()) > 0:
        faulthandler.dump_traceback_later(left, file=_dump_fd)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    """Note when pytest's own dump timer for this test is due, to restart it after a fork."""
    global _dump_at, _dump_fd
    try:
        from _pytest.faulthandler import fault_handler_stderr_fd_key

        timeout = float(item.config.getini("faulthandler_timeout") or 0)
        _dump_fd = item.config.stash[fault_handler_stderr_fd_key]
    except (ImportError, KeyError, ValueError):  # no faulthandler plugin, so no timer
        timeout = 0.0
    _dump_at = time.monotonic() + timeout if timeout > 0 else None
    try:
        return (yield)
    finally:
        _dump_at = None
