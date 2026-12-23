"""A stuck forked child must not hang the run (``fork_guard``), shown on a small pytest session."""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import textwrap

import pytest

from . import fork_guard

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="fork_guard is for Linux only")

_CONFTEST = """
import importlib.util

spec = importlib.util.spec_from_file_location("fork_guard", {path!r})
fork_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fork_guard)
fork_guard.install()
pytest_runtest_protocol = fork_guard.pytest_runtest_protocol
"""

_TESTS = """
import faulthandler
import os
import signal
import threading
import time


def _fork(in_child):
    pid = os.fork()
    if pid == 0:
        signal.alarm(120)  # leaves nothing behind, whatever happens
        in_child()
        os._exit(0)
    return pid


def _status_within(pid, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return status
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    return None


def test_waits_for_a_stuck_child():
    os.waitpid(_fork(signal.pause), 0)


def test_a_child_outlives_the_thread_that_forked_it():
    pids = []

    def fork_then_end():
        pids.append(_fork(lambda: time.sleep(1.0)))
        time.sleep(0.3)  # the child is set up before this thread ends

    thread = threading.Thread(target=fork_then_end)
    thread.start()
    thread.join()
    assert _status_within(pids[0], 30) == 0


def test_a_child_can_use_faulthandler():
    def in_child():
        faulthandler.dump_traceback_later(60)
        faulthandler.cancel_dump_traceback_later()

    assert _status_within(_fork(in_child), 2) == 0
"""


def _run(folder: pathlib.Path, seconds: float) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    command = [sys.executable, "-m", "pytest", "-c", "pytest.ini", "-n", "2", "-p", "no:cacheprovider"]
    proc = subprocess.Popen(
        command,
        cwd=folder,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        return proc.communicate(timeout=seconds)[0]
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        pytest.fail(f"the run hung:\n{proc.communicate()[0]}")


def test_a_stuck_forked_child_does_not_hang_the_run(tmp_path):
    assert fork_guard.installed(), "conftest.py installs the guard for these tests"
    (tmp_path / "conftest.py").write_text(_CONFTEST.format(path=fork_guard.__file__))
    (tmp_path / "test_sample.py").write_text(textwrap.dedent(_TESTS))
    (tmp_path / "pytest.ini").write_text("[pytest]\ntimeout = 8\ntimeout_method = thread\nfaulthandler_timeout = 5\n")

    output = _run(tmp_path, seconds=90)

    assert "crashed while running 'test_sample.py::test_waits_for_a_stuck_child'" in output, output
    assert "in test_waits_for_a_stuck_child" in output, output  # its stack
    assert "1 failed, 2 passed" in output, output
