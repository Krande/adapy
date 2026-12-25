"""Shared by the benchmarks: the ``measure`` fixture and its statistics.

Uses pytest-benchmark's ``benchmark`` fixture. With ``-p no:benchmark`` a small stand-in with the same
``benchmark.pedantic(func, setup=..., rounds=...)`` call is used instead: it also records CPU time (child processes
included), which is steadier than wall time on a busy machine, and writes one JSON line per benchmark to the file named
by ``BENCH_JSON``. Either way the measured part is only ``func``.
"""

import gc
import json
import os
import resource
import statistics
import time
import tracemalloc

import pytest

ROUNDS = int(os.environ.get("BENCH_ROUNDS", "10"))


def _cpu():
    s, c = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return s.ru_utime + s.ru_stime + c.ru_utime + c.ru_stime


class _StandIn:
    def __init__(self, name):
        self.name, self.extra_info = name, {}

    def pedantic(self, func, setup=None, rounds=ROUNDS, iterations=1, warmup_rounds=1):
        wall, cpu, result = [], [], None
        for i in range(warmup_rounds + rounds):
            args, kwargs = setup() if setup else ((), {})
            result = None
            gc.collect()
            c, t = _cpu(), time.perf_counter()
            result = func(*args, **kwargs)
            t, c = time.perf_counter() - t, _cpu() - c
            if i >= warmup_rounds:
                wall.append(t)
                cpu.append(c)
        row = {"name": self.name, "rounds": rounds}
        for key, v in (("wall", wall), ("cpu", cpu)):
            row[key] = {"min": min(v), "median": statistics.median(v), "max": max(v)}
        if os.environ.get("BENCH_MEMORY"):  # Python allocations only; after the timing, as tracing slows it down
            args, kwargs = setup() if setup else ((), {})
            tracemalloc.start()
            func(*args, **kwargs)
            row["peak_python_mb"] = tracemalloc.get_traced_memory()[1] / 1e6
            tracemalloc.stop()
        if os.environ.get("BENCH_JSON"):
            with open(os.environ["BENCH_JSON"], "a") as f:
                f.write(json.dumps(row) + "\n")
        return result


class _StandInPlugin:
    @pytest.fixture
    def benchmark(self, request):
        return _StandIn(request.node.name)


def pytest_configure(config):
    if not config.pluginmanager.hasplugin("benchmark"):
        config.pluginmanager.register(_StandInPlugin(), "benchmark-stand-in")


@pytest.fixture
def measure(benchmark):
    """``measure(func, setup)``: ``setup()`` makes func's one argument, anew and unmeasured for every round."""

    def run(func, setup=lambda: None, rounds=ROUNDS):
        return benchmark.pedantic(func, setup=lambda: ((setup(),), {}), rounds=rounds, iterations=1, warmup_rounds=1)

    return run
