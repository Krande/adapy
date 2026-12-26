"""The input STEP files of a run whose bodies carry a placement in their B-rep, and of one that cannot write them."""

from __future__ import annotations

import logging
import math

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe import HexPipeConfig, run
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.models import SolidSpec
from ada.fem.hexpipe.report import publish
from ada.fem.hexpipe.report.publish import publish_run
from ada.fem.hexpipe.report.step import export_bodies_step
from ada.fem.hexpipe.store import DirFeedStore
from ada.geom.booleans import BoolOpEnum

FILES = ["input.step", "input_all.step", "input_regularised.step"]


@pytest.fixture(scope="module")
def kernel():
    if "adacpp" not in [b.value for b in available_backends()]:
        pytest.skip("adacpp is not installed")
    return Kernel("adacpp")


@pytest.fixture
def ada_log(monkeypatch, caplog):
    """The records of adapy's logger, which does not propagate to the root one."""
    from ada.config import logger

    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])
    return caplog


def _at(x, angle=0.0):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0, x], [s, c, 0, 0.25], [0, 0, 1, 0], [0, 0, 0, 1.0]])


def _bodies(bk, kind):
    """``(placed, the same with the placement in its geometry)``."""
    shape = bk.make_box(1.0, 0.5, 0.2)
    if kind == "compound":
        shape = bk.boolean(BoolOpEnum.UNION, shape, bk.transform(bk.make_box(0.5, 0.5, 0.2), _at(3.0), copy=True))
    matrix = _at(1005.0, 0.4 if kind == "rotated" else 0.0)
    placed = bk.transform(shape, matrix, copy=False)
    if kind == "placed twice":
        placed, matrix = bk.transform(placed, _at(2.0, 0.3), copy=False), _at(2.0, 0.3) @ matrix
    assert bk.serialize(placed).split()[-1] != "0"
    return placed, bk.transform(shape, matrix, copy=True)


def _run(bk, shape, kernel):
    specs = [SolidSpec(name="part_a", brep=bk.serialize(shape)), SolidSpec(name="part_b", brep=_plain(bk))]
    return run([], specs, HexPipeConfig.from_dict({"partition": {"procs": 1}}), kernel=kernel, mesh=False)


def _plain(bk):
    return bk.serialize(bk.make_box(1.0, 1.0, 1.0))


@pytest.mark.parametrize("unit", ["m", "mm"])
@pytest.mark.parametrize("kind", ["moved", "rotated", "placed twice", "compound"])
def test_a_placed_body_is_written_where_it_is(kernel, tmp_path, ada_log, kind, unit):
    bk = kernel.backend
    placed, right = _bodies(bk, kind)
    with ada_log.at_level(logging.WARNING, logger="ada"):
        published = publish_run(_run(bk, placed, kernel), DirFeedStore(tmp_path), "t", kernel=kernel, step_unit=unit)
    assert [f for f in sorted(published["files"]) if f in FILES] == FILES
    assert not [r for r in ada_log.records if "not written" in r.getMessage()]
    want = sorted((bk.volume(s), bk.center_of_mass(s), bk.bbox(s)) for s in bk.solids(right))
    names = ["a"] if len(want) == 1 else ["a", "a_2"]
    for name in FILES:
        (path,) = tmp_path.rglob(name)
        read = bk.read_step_shapes(path.read_bytes(), "M")
        got = {d.name: d.shape for d in read if bk.solids(d.shape)}
        assert sorted(got) == [*names, "b"]
        found = sorted((bk.volume(got[n]), bk.center_of_mass(got[n]), bk.bbox(got[n])) for n in names)
        for (v0, c0, b0), (v1, c1, b1) in zip(want, found):
            assert v1 == pytest.approx(v0, rel=1e-9)
            assert list(c1) == pytest.approx(list(c0), abs=1e-8)
            assert list(b1) == pytest.approx(list(b0), abs=1e-6)


def test_only_a_placed_body_is_copied(kernel, tmp_path, monkeypatch):
    bk = kernel.backend
    placed, _ = _bodies(bk, "moved")
    moved = []
    transform = type(bk).transform
    monkeypatch.setattr(type(bk), "transform", lambda *a, **k: moved.append(1) or transform(*a, **k))
    export_bodies_step(kernel, {"part_b": _plain(bk)}, tmp_path / "plain.step")
    assert not moved
    export_bodies_step(kernel, {"part_a": bk.serialize(placed), "part_b": _plain(bk)}, tmp_path / "placed.step")
    assert len(moved) == 1


@pytest.mark.parametrize("fails", ["raises", "gives nothing"])
def test_a_run_says_which_input_files_it_could_not_write(kernel, tmp_path, monkeypatch, ada_log, fails):
    def no_file(*_, **__):
        if fails == "raises":
            raise RuntimeError("the writer is out of order")
        return None, {"ok": False, "why": "the writer is out of order", "failed": [{"name": "part_a", "why": "x"}]}

    monkeypatch.setattr(publish, "bodies_step_bytes", no_file)
    bk = kernel.backend
    out = _run(bk, bk.make_box(1.0, 0.5, 0.2), kernel)
    with ada_log.at_level(logging.WARNING, logger="ada"):
        published = publish_run(out, DirFeedStore(tmp_path), "t", kernel=kernel)
    assert not set(FILES) & set(published["files"])
    said = [r.getMessage() for r in ada_log.records if "is not written" in r.getMessage()]
    assert sorted(next(f for f in FILES if f" {f} " in m) for m in said) == FILES
    assert all("the writer is out of order" in m for m in said)
