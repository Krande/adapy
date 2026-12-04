"""The STEP tessellation pool stops replacing workers that die before delivering anything.

A worker that cannot start (a native library that cannot load or initialise on the machine)
used to be replaced at once, twice per solid, with no pause and no end: a model of thousands of
solids became thousands of processes started and crashed back to back.
"""

import subprocess
import sys

import pytest

from ada.visit.scene_handling.scene_from_step_stream import (
    _STARTUP_DEATH_LIMIT,
    PoolWorkersCannotStart,
    StartupDeaths,
    describe_exit_code,
)

ILLEGAL_INSTRUCTION = 0xC000001D


def test_startup_deaths_back_off_then_give_up():
    deaths = StartupDeaths(limit=4, max_delay_s=1.0)
    assert [deaths.died(ILLEGAL_INSTRUCTION, delivered=0) for _ in range(3)] == [0.5, 1.0, 1.0]
    with pytest.raises(PoolWorkersCannotStart) as info:
        deaths.died(ILLEGAL_INSTRUCTION, delivered=0)
    assert info.value.deaths == 4
    assert "0xC000001D" in str(info.value) and "illegal instruction" in str(info.value)


def test_a_death_after_a_result_is_not_a_startup_death():
    deaths = StartupDeaths(limit=2)
    assert deaths.died(-11, delivered=0) == 0.5
    # Died on a solid: replaced at once, and the run of startup deaths is over.
    assert deaths.died(-11, delivered=3) == 0.0
    assert deaths.count == 0
    assert deaths.died(-11, delivered=0) == 0.5


def test_a_delivered_result_resets_the_count():
    deaths = StartupDeaths(limit=2)
    deaths.died(None, delivered=0)
    deaths.delivered()
    assert deaths.died(None, delivered=0) == 0.5


def test_default_limit_is_small():
    # A handful, not one per solid.
    assert 2 <= _STARTUP_DEATH_LIMIT <= 10


@pytest.mark.parametrize(
    "code, expected",
    [
        (ILLEGAL_INSTRUCTION, "0xC000001D (illegal instruction"),
        (ILLEGAL_INSTRUCTION - 2**32, "0xC000001D (illegal instruction"),
        (-4, "-4 (SIGILL"),
        (-11, "-11 (SIGSEGV"),
        (1, "1"),
        (None, "no exit code"),
    ],
)
def test_describe_exit_code(code, expected):
    assert describe_exit_code(code).startswith(expected)


def test_fem_tasks_does_not_import_gmsh():
    """ada.api.fem_tasks (and ada.fem.cases through it) imports without loading gmsh's native library."""
    code = "import sys, ada.api.fem_tasks, ada.fem.cases; print('gmsh' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip().splitlines()[-1] == "False"
