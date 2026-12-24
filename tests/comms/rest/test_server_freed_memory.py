"""The server process gives large freed buffers back to the system."""

import ctypes
import os
import platform
import subprocess
import sys

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from ada.comms.rest import __main__ as server  # noqa: E402

VARIABLES = ("MALLOC_MMAP_THRESHOLD_", "MALLOC_TRIM_THRESHOLD_")

# Prints the MB still resident after every large block was freed. The first one raises the threshold;
# then each thread has buffers below it, with a small block that stays allocated above them.
FREED = """
import sys, threading
from ada.comms.rest.__main__ import give_freed_memory_back

def resident():
    return int(open("/proc/self/statm").read().split()[1]) * 4096 >> 20

if sys.argv[1] == "set":
    give_freed_memory_back()
before = resident()
block = b"x" * (31 << 20)
del block
stays, together = [], threading.Barrier(8)

def work():
    together.wait()
    for size in (1, 5, 10, 30):
        block = b"x" * (size << 20)
        stays.append(b"x" * 1000)
        together.wait()
        del block

threads = [threading.Thread(target=work) for _ in range(8)]
[t.start() for t in threads]
[t.join() for t in threads]
print(resident() - before)
"""


def _left(how: str) -> int:
    env = {k: v for k, v in os.environ.items() if k not in VARIABLES and k != "GLIBC_TUNABLES"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    done = subprocess.run([sys.executable, "-c", FREED, how], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return int(done.stdout.split()[-1])


@pytest.mark.skipif(platform.libc_ver()[0] != "glibc", reason="glibc's allocator")
def test_large_buffers_freed_in_threads_go_back_to_the_system():
    assert _left("not set") > 80  # else this pattern shows nothing
    assert _left("set") < 30


@pytest.fixture
def calls(monkeypatch):
    made = []

    class Library:
        def __init__(self, name):
            self.mallopt = lambda *args: made.append(args)

    monkeypatch.setattr(ctypes, "CDLL", Library)
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return made


def test_it_is_set_before_the_server_starts(calls, monkeypatch):
    class Stop(Exception):
        pass

    def load_settings():
        assert calls == [(-3, 131072), (-1, 131072)]
        raise Stop

    monkeypatch.setattr(server, "load_settings", load_settings)
    with pytest.raises(Stop):
        server.run()


def test_the_environment_wins(calls, monkeypatch):
    monkeypatch.setenv("MALLOC_MMAP_THRESHOLD_", "1000000")
    server.give_freed_memory_back()
    assert calls == [(-1, 131072)]


@pytest.mark.parametrize("error", [AttributeError, OSError, TypeError])
def test_a_platform_without_it_is_left_alone(monkeypatch, error):
    def missing(name):
        raise error

    monkeypatch.setattr(ctypes, "CDLL", missing)
    server.give_freed_memory_back()
