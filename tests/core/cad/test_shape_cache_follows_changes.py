"""A body, a bounding box or a distance kept for an object is that of the object as it is now."""

import numpy as np
import pytest

import ada
from ada import Units
from ada.api.beams.beam_tapered import TaperTypes
from ada.cad import active_backend, shape_cache
from ada.core.clash_distance import plates_min_distance

SQUARE = [(0, 0), (1, 0), (1, 1), (0, 1)]


@pytest.fixture(autouse=True)
def empty_cache():
    shape_cache.clear_all()
    yield
    shape_cache.clear_all()


def _plate(name="pl", z=0.0, **kwargs) -> ada.Plate:
    return ada.Plate(name, SQUARE, 0.01, orientation=ada.Placement((0, 0, z)), **kwargs)


def _beam() -> ada.Beam:
    return ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE200")


def _tapered() -> ada.BeamTapered:
    return ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "IPE300", "IPE200")


def _extent(shape) -> np.ndarray:
    return np.array(active_backend().bbox(shape, optimal=True), dtype=float)


def _volume(shape) -> float:
    return active_backend().volume(shape)


def _set(name, value):
    def change(obj):
        setattr(obj, name, value() if callable(value) else value)

    change.__name__ = name
    return change


def _move_node(beam):
    beam.n2.p = ada.Point(3, 0, 0)


def _move_node_container(beam):
    part = ada.Part("p") / beam
    part.nodes.move((0, 0, 1.5))


def _change_shared_section(beam):
    beam.section.w_top = 0.4


def _change_units_of_other_beam(beam):
    ada.Beam("other", beam.n1, beam.n2, beam.section).units = Units.MM


def _move_outline(plate):
    plate.poly.orientation = ada.Placement((0, 0, 2))


BEAM_CHANGES = [
    _set("section", lambda: ada.Section("s", from_str="IPE400")),
    _set("n1", lambda: ada.Node((-1, 0, 0))),
    _set("n2", lambda: ada.Node((3, 0, 0))),
    _set("e1", (0, 0, 0.3)),
    _set("e2", (0, 0, 0.3)),
    _set("up", (0, 1, 0)),
    _set("angle", 90.0),
    _set("justification", "flush_top"),
    _set("units", "mm"),
    _move_node,
    _move_node_container,
    _change_shared_section,
    _change_units_of_other_beam,
]
PLATE_CHANGES = [_set("t", 0.03), _set("units", "mm"), _move_outline]
TAPERED_CHANGES = [
    _set("taper", lambda: ada.Section("s", from_str="IPE400")),
    _set("taper_type", TaperTypes.FLUSH_TOP),
    _set("units", "mm"),
]
CASES = [
    pytest.param(make, change, id=f"{make.__name__[1:]}-{change.__name__.strip('_')}")
    for make, changes in ((_beam, BEAM_CHANGES), (_plate, PLATE_CHANGES), (_tapered, TAPERED_CHANGES))
    for change in changes
]


@pytest.mark.parametrize("make, change", CASES)
def test_the_solid_is_rebuilt_after_a_change(make, change):
    obj = make()
    before = _extent(obj.solid_occ()), _volume(obj.solid_occ())
    change(obj)

    built_now = active_backend().build(obj.solid_geom())
    now = _extent(built_now), _volume(built_now)
    assert not (np.allclose(before[0], now[0]) and before[1] == pytest.approx(now[1])), "the change must show"
    np.testing.assert_allclose(_extent(obj.solid_occ()), now[0], atol=1e-6)
    assert _volume(obj.solid_occ()) == pytest.approx(now[1])


@pytest.mark.parametrize("make, change", CASES)
def test_the_box_is_rebuilt_after_a_change(make, change):
    obj = make()
    obj.bbox()
    change(obj)

    kept = obj.bbox()
    obj._bbox = None
    np.testing.assert_allclose(kept.minmax, obj.bbox().minmax)


def test_the_shell_is_rebuilt_after_a_change():
    beam = _beam()
    beam.shell_occ()
    beam.n2 = ada.Node((3, 0, 0))
    assert _extent(beam.shell_occ())[3] == pytest.approx(3.0, abs=1e-6)


@pytest.mark.parametrize("make", [_beam, _plate, _tapered, lambda: ada.PrimBox("b", (0, 0, 0), (1, 1, 1))])
def test_an_unchanged_object_keeps_its_solid_and_box(make):
    obj = make()
    assert obj.solid_occ() is obj.solid_occ()
    assert obj.bbox() is obj.bbox()


def test_the_box_follows_the_placement():
    for obj in (_plate(), _beam(), ada.PrimBox("b", (0, 0, 0), (1, 1, 1))):
        obj.bbox()
        obj.placement = ada.Placement((0, 0, 5))
        assert tuple(obj.bbox().placement.origin) == (0, 0, 5)


def test_occ_step_file_has_the_thickness_set_after_the_solid_was_built(tmp_path):
    plate = _plate()
    part = ada.Part("p") / plate
    plate.solid_occ()
    plate.t = 0.03
    part.to_stp(tmp_path / "a.stp", writer="occ")

    read = active_backend().read_step_shapes((tmp_path / "a.stp").read_bytes())
    (extent,) = [_extent(getattr(s, "shape", s)) for s in read]
    # metres are read as metres or millimetres, by backend: compare with the 1 m side
    assert (extent[5] - extent[2]) / (extent[3] - extent[0]) == pytest.approx(0.03, rel=1e-4)


def test_a_cut_placed_in_the_world_stays_there_when_the_parent_of_the_plate_moves():
    from ada.api.boolean import Boolean

    plate = _plate()
    part = ada.Part("p")
    part.add_plate(plate)
    cutter = ada.PrimBox("cut", (0, 0, -1), (0.5, 0.5, 1), placement=ada.Placement((0.25, 0.25, 0)))
    plate.add_boolean(Boolean(cutter))
    assert _volume(plate.solid_occ()) == pytest.approx(0.0075)

    part.placement = ada.Placement((5, 0, 0))
    assert _volume(plate.solid_occ()) == pytest.approx(0.01)


def test_the_distance_follows_a_change_of_either_plate():
    for first in (True, False):
        pl1, pl2 = _plate("pl1"), _plate("pl2", z=0.03)
        assert plates_min_distance(pl1, pl2, tol=1.0) == pytest.approx(0.02)
        pl1.t = 0.02
        args = (pl1, pl2) if first else (pl2, pl1)
        assert plates_min_distance(*args, tol=1.0) == pytest.approx(0.01)
        pl2.poly.orientation = ada.Placement((0, 0, 0.05))
        assert plates_min_distance(*args, tol=1.0) == pytest.approx(0.03)


def test_a_distance_is_measured_once_and_dropped_with_the_solids(monkeypatch):
    backend = active_backend()
    calls = []
    measure = type(backend).distance
    monkeypatch.setattr(type(backend), "distance", lambda self, a, b: calls.append(1) or measure(self, a, b))

    pl1, pl2 = _plate("pl1"), _plate("pl2", z=0.03)
    assert plates_min_distance(pl1, pl2, tol=1.0) == pytest.approx(0.02)
    assert plates_min_distance(pl2, pl1, tol=1e-3) is None
    assert len(calls) == 1

    shape_cache.invalidate(pl1.guid)
    assert not any(shape_cache._distances.values())
    plates_min_distance(pl1, pl2, tol=1.0)
    assert len(calls) == 2
    shape_cache.clear_all()
    assert not shape_cache._distances


def test_the_distance_follows_the_parts_the_plates_are_in():
    pl1, pl2 = _plate("pl1"), _plate("pl2", z=0.03)
    part = ada.Part("p2")
    ada.Assembly("a") / [ada.Part("p1") / pl1, part / pl2]
    assert plates_min_distance(pl1, pl2, tol=1.0) == pytest.approx(0.02)
    part.placement = ada.Placement((0, 0, 0.1))
    assert plates_min_distance(pl1, pl2, tol=1.0) == pytest.approx(0.12)
