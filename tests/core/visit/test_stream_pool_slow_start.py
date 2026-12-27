"""The time limit per solid of the STEP tessellation pool counts a solid's time, not its worker's start.

It used to run from the moment a solid was handed to a worker, also to one still importing: on a
busy machine a start longer than the limit skipped healthy solids as hung.
"""

import time

import pytest

import ada
from ada.cadit.step.stream_to_glb import stream_step_to_glb
from ada.visit.scene_handling import scene_from_step_stream as sfs

pytestmark = pytest.mark.adacpp  # needs the adacpp kernel; deselected where it is absent

_real_worker_loop = sfs._pool_worker_loop
_real_load_kernel = sfs._load_kernel


def _slow_load(settings):
    time.sleep(3.5)
    _real_load_kernel(settings)


# Module-level: the spawned worker imports its target by name.
def _worker_starting_slowly(*args):
    sfs._load_kernel = _slow_load
    _real_worker_loop(*args)


def _worker_hanging_on_start(*args):
    time.sleep(60)


@pytest.fixture
def step_file(tmp_path, monkeypatch):
    pytest.importorskip("adacpp")
    monkeypatch.setenv("ADAPY_CAD_BACKEND", "adacpp")
    monkeypatch.setenv("ADA_STREAM_TESS_PIPELINE", "libtess2")
    monkeypatch.setenv("ADA_STEP_STREAM_WORKERS", "2")
    monkeypatch.setattr(sfs, "_POOL_MIN_SOLIDS", 2)
    src = tmp_path / "m.step"
    beams = [ada.Beam(f"b{i}", (i, 0, 0), (i, 0, 3), "IPE300") for i in range(4)]
    (ada.Assembly("m") / (ada.Part("p") / beams)).to_stp(src)
    return src


def test_a_start_longer_than_the_limit_loses_no_solid(step_file, tmp_path, monkeypatch):
    monkeypatch.setenv("ADA_STEP_STREAM_SOLID_TIMEOUT_S", "2")
    monkeypatch.setattr(sfs, "_pool_worker_loop", _worker_starting_slowly)
    stats = stream_step_to_glb(step_file, tmp_path / "o.glb", tolerant=True)
    assert (stats["meshed"], stats["skipped"], stats["reasons"]) == (4, 0, {})


def test_workers_that_hang_on_start_end_in_an_error_not_in_skipped_solids(step_file, tmp_path, monkeypatch):
    monkeypatch.setattr(sfs, "_STARTUP_TIMEOUT_S", 0.5)
    monkeypatch.setattr(sfs, "_pool_worker_loop", _worker_hanging_on_start)
    monkeypatch.setattr(sfs.StartupDeaths.__init__, "__defaults__", (2, 0.1))
    with pytest.raises(sfs.PoolWorkersCannotStart):
        stream_step_to_glb(step_file, tmp_path / "o.glb", tolerant=True)
