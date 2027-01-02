"""``from_step`` followed by ``to_stp``: what was a solid in the file is one again, and an open shell stays a shell."""

from __future__ import annotations

import math

import pytest

import ada
from ada.cad import active_backend
from ada.config import logger

pytestmark = pytest.mark.adacpp

BALL = 4.0 / 3.0 * math.pi


def _box(name, x, *cutters):
    box = ada.PrimBox(name, (x, 0, 0), (x + 1, 1, 1))
    for cutter in cutters:
        box.add_boolean(cutter)
    return box


def _objects():
    """name -> (object, its volume, None where the kernel's own of the source file is held against)"""
    return {
        "box": (_box("box", 0), 1.0),
        "beam": (ada.Beam("beam", (0, 3, 0), (2, 3, 1), "IPE300"), None),
        "cylinder": (ada.PrimCyl("cylinder", (4, 0, 0), (4, 0, 1), 0.3), math.pi * 0.09),
        "ball": (ada.PrimSphere("ball", (8, 0, 0), 0.4), BALL * 0.064),
        "drilled": (_box("drilled", 10, ada.PrimCyl("d", (10.5, 0.5, -1), (10.5, 0.5, 2), 0.2)), 1 - math.pi * 0.04),
        "round_cavity": (_box("round_cavity", 12, ada.PrimSphere("r", (12.5, 0.5, 0.5), 0.2)), 1 - BALL * 0.008),
        "two_cavities": (
            _box(
                "two_cavities",
                14,
                ada.PrimBox("a", (14.1, 0.1, 0.1), (14.4, 0.4, 0.4)),
                ada.PrimCyl("b", (14.7, 0.7, 0.2), (14.7, 0.7, 0.8), 0.1),
            ),
            1 - 0.027 - math.pi * 0.006,
        ),
    }


def _solids(path) -> list[float]:
    backend = active_backend()
    solids = [s for d in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(d.shape)]
    assert all(backend.is_valid(s) for s in solids)
    return sorted(backend.volume(s) for s in solids)


def _file(path, names, units="m"):
    a = ada.Assembly("a") / (ada.Part("p") / [_objects()[n][0] for n in names])
    a.units = units
    a.to_stp(path)
    volumes = _solids(path)
    assert len(volumes) == len(names)
    known = [_objects()[n][1] for n in names]
    if None not in known:
        assert volumes == pytest.approx(sorted(known), rel=1e-6)
    return volumes


@pytest.mark.parametrize("writer", ["occ", "stream"])
@pytest.mark.parametrize("name", list(_objects()))
def test_an_imported_solid_is_written_as_a_solid(tmp_path, name, writer):
    want = _file(tmp_path / "in.stp", [name])
    stats = ada.from_step(tmp_path / "in.stp").to_stp(tmp_path / "out.stp", writer=writer)
    assert stats == {"emitted": 1, "skipped": 0}
    assert _solids(tmp_path / "out.stp") == pytest.approx(want, rel=1e-6)


@pytest.mark.parametrize("units", ["m", "mm"])
def test_a_model_of_them_all(tmp_path, units):
    want = _file(tmp_path / "in.stp", list(_objects()), units)
    a = ada.from_step(tmp_path / "in.stp")
    assert a.to_stp(tmp_path / "out.stp") == {"emitted": len(want), "skipped": 0, "writer": "stream"}
    assert _solids(tmp_path / "out.stp") == pytest.approx(want, rel=1e-6)
    a.units = "mm" if a.units.value == "m" else "m"
    a.to_stp(tmp_path / "again.stp")
    assert _solids(tmp_path / "again.stp") == pytest.approx(want, rel=1e-6)


@pytest.mark.parametrize("writer", ["occ", "stream"])
def test_an_imported_solid_can_be_cut(tmp_path, writer):
    _file(tmp_path / "in.stp", ["box"])
    a = ada.from_step(tmp_path / "in.stp")
    (box,) = a.get_all_physical_objects()
    box.add_boolean(ada.PrimBox("cut", (0.2, 0.2, -1), (0.5, 0.5, 2)))
    a.to_stp(tmp_path / "out.stp", writer=writer)
    assert _solids(tmp_path / "out.stp") == pytest.approx([0.91], rel=1e-6)


def _faces_file(path, count):
    """A box without its last faces, as the surface model STEP has for that."""
    backend = active_backend()
    faces = backend.faces(ada.PrimBox("b", (0, 0, 0), (1, 1, 1)).solid_occ())[:count]
    backend.write_step([backend._cad.sew_faces(faces)], ["open"], [(1, 0, 0)], str(path))


@pytest.mark.parametrize("count", [1, 5])
def test_an_open_shell_stays_a_shell(tmp_path, count):
    _faces_file(tmp_path / "in.stp", count)
    assert _solids(tmp_path / "in.stp") == []

    stats = ada.from_step(tmp_path / "in.stp").to_stp(tmp_path / "out.stp")

    assert (stats["emitted"], stats["skipped"], stats["shells"], len(stats["shell_names"])) == (1, 0, 1, 1)
    assert _solids(tmp_path / "out.stp") == []
    assert "OPEN_SHELL" in (tmp_path / "out.stp").read_text()
    backend = active_backend()
    assert (tmp_path / "out.stp").read_text().count("ADVANCED_FACE(") == count
    # The reader gives a shell of one face, and that face once more.
    item = backend.read_step_shapes((tmp_path / "out.stp").read_bytes(), "M")[0]
    assert len(backend.faces(item.shape)) == count
    assert backend.area(item.shape) == pytest.approx(count)


def test_a_closed_shell_that_bounds_no_solid_is_named(tmp_path, monkeypatch, caplog):
    from ada.cadit.step.write import cut_solids

    _file(tmp_path / "in.stp", ["box"])
    monkeypatch.setattr(cut_solids, "shell_solid", lambda *a: None)
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level("WARNING", logger=logger.name):
        stats = ada.from_step(tmp_path / "in.stp").to_stp(tmp_path / "out.stp")
    assert (stats["emitted"], stats["shells"]) == (1, 1)
    assert "written as a shell" in caplog.text


def test_edges_that_do_not_meet_exactly(tmp_path):
    """Faces whose shared corners differ in the last digits still bound the solid they did."""
    import ada.geom.surfaces as su
    from ada.cadit.step.write.cut_solids import shell_solid
    from ada.geom.points import Point

    corners = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    from ada.geom.curves import PolyLoop
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D

    normals = [(-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1)]
    faces = []
    for k, (quad, n) in enumerate(zip(quads, normals)):
        pts = [Point(*(c + 1e-9 * k for c in corners[i])) for i in quad]
        plane = su.Plane(Axis2Placement3D(pts[0], Direction(*n), Direction(*(pts[1] - pts[0]))))
        faces.append(su.FaceSurface([su.FaceBound(PolyLoop(pts), True)], plane, True))
    backend = active_backend()
    solid = shell_solid(su.ClosedShell(faces), backend)
    assert solid is not None
    assert backend.volume(solid) == pytest.approx(1.0, rel=1e-6)
