import numpy as np
import pytest

import ada
from ada.cad import active_backend


def test_roundtrip_pipe_straight(tmp_path):
    # A custom circular-hollow section round-trips exactly via the ADA parameter bag on the
    # segment's IfcCircleHollowProfileDef.
    pipe = ada.Pipe("Pipe1", [(0, 0, 0), (0, 0, 3.2)], ada.Section("PSec", "PIPE", r=0.10, wt=5e-3))
    fp = (ada.Assembly() / (ada.Part("MyPart") / pipe)).to_ifc(tmp_path / "pipe.ifc", file_obj_only=True)

    a = ada.from_ifc(fp)
    p: ada.Pipe = a.get_by_name("Pipe1")

    assert isinstance(p, ada.Pipe)
    assert p.parent.name == "MyPart"
    assert len(p.segments) == 1
    assert isinstance(p.segments[0], ada.PipeSegStraight)
    # parametric section preserved (not just the catalog name)
    sec = p.segments[0].section
    assert sec.type == ada.Section.TYPES.TUBULAR
    assert sec.r == 0.10
    assert sec.wt == 5e-3


def test_roundtrip_pipe_with_bends(tmp_path):
    points = [(0, 0, 0), (5, 0, 0), (5, 5, 0), (5, 5, 3)]
    pipe = ada.Pipe("BentPipe", points, ada.Section("PSec", "PIPE", r=0.10, wt=5e-3))
    n_straight = sum(isinstance(s, ada.PipeSegStraight) for s in pipe.segments)
    n_elbow = sum(isinstance(s, ada.PipeSegElbow) for s in pipe.segments)

    fp = (ada.Assembly() / (ada.Part("MyPart") / pipe)).to_ifc(tmp_path / "bent.ifc", file_obj_only=True)

    a = ada.from_ifc(fp)
    p: ada.Pipe = a.get_by_name("BentPipe")

    assert isinstance(p, ada.Pipe)
    # segment composition (straights + elbows) preserved
    assert sum(isinstance(s, ada.PipeSegStraight) for s in p.segments) == n_straight
    assert sum(isinstance(s, ada.PipeSegElbow) for s in p.segments) == n_elbow
    # every segment (incl. elbows) round-trips its parametric section via the ADA bag
    assert n_elbow > 0
    for s in p.segments:
        assert s.section.type == ada.Section.TYPES.TUBULAR
        assert s.section.r == 0.10
        assert s.section.wt == 5e-3


_STRAIGHT = [(0, 0, 0), (1.5, 0, 0)]
_ONE_BEND = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
_BENDS_IN_SPACE = [(0, 0, 0), (2, 0, 0), (2, 2, 0), (2, 2, 1.5), (4, 2, 1.5)]


def _turned():
    return ada.Placement((10, 20, 30), xdir=(0, 0.6, 0.8), zdir=(1, 0, 0))


def _centreline(seg) -> np.ndarray:
    """What a segment is drawn along, in the world: its ends, and of an elbow the midpoint, centre and corner"""
    if isinstance(seg, ada.PipeSegElbow):
        arc = seg.arc_seg
        assert np.allclose(seg.p1.p, arc.p1) and np.allclose(seg.p3.p, arc.p2)
        points = [arc.p1, arc.p2, arc.midpoint, arc.center, arc.intersection]
    else:
        points = [seg.p1.p, seg.p2.p]
    matrix = seg.world_matrix()
    points = np.asarray(points, dtype=float)
    return points if matrix is None else points @ matrix[:3, :3].T + matrix[:3, 3]


def _body(seg, in_world=True) -> tuple[np.ndarray, float]:
    """Bounds and volume. Built here: ``solid_occ`` keeps bodies by guid, which a file preserves."""
    be = active_backend()
    shape = be.build(seg.solid_geom())
    matrix = seg.world_matrix()
    if in_world and matrix is not None:
        shape = be.transform(shape, matrix, copy=True)
    return np.asarray(be.bbox(shape), dtype=float), be.volume(shape)


@pytest.mark.parametrize("model_unit", ["m", "mm"])
@pytest.mark.parametrize("file_unit", ["m", "mm"])
@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize(
    "points, placement",
    [(_STRAIGHT, None), (_ONE_BEND, None), (_BENDS_IN_SPACE, None), (_BENDS_IN_SPACE, _turned)],
    ids=["straight", "one_bend", "bends_in_space", "placed_and_turned"],
)
def test_pipe_survives_a_written_file(tmp_path, points, placement, writer, file_unit, model_unit):
    f = ada.Units.get_scale_factor("m", file_unit)
    sec = ada.Section("PSec", "PIPE", r=0.05 * f, wt=0.005 * f, units=file_unit)
    pipe = ada.Pipe("pi", [tuple(c * f for c in p) for p in points], sec, units=file_unit)
    place = placement().with_scaled_origin(f) if placement else None
    a = ada.Assembly("A", units=file_unit) / (ada.Part("P", placement=place, units=file_unit) / pipe)
    expected = list(pipe.segments)
    assert sum(isinstance(s, ada.PipeSegElbow) for s in expected) == len(points) - 2

    path = tmp_path / "pipe.ifc"
    a.to_ifc(path, writer=writer)
    read_pipe = ada.from_ifc(path, units=model_unit).get_by_name("pi")

    assert isinstance(read_pipe, ada.Pipe)
    assert read_pipe.parent.name == "P"
    assert read_pipe.units == ada.Units.from_str(model_unit)
    assert [(type(s), s.name, s.guid) for s in read_pipe.segments] == [(type(s), s.name, s.guid) for s in expected]

    scale = ada.Units.get_scale_factor(file_unit, model_unit)
    # The coordinates of a pipe are rounded to 1e-6 of its unit when its bends are made, so the ends of its arcs are
    # a little off the circle
    tol = {"m": 3e-6, "mm": 1e-4}[file_unit] * scale
    for seg, exp in zip(read_pipe.segments, expected):
        np.testing.assert_allclose(_centreline(seg), _centreline(exp) * scale, rtol=0, atol=tol)
        if isinstance(exp, ada.PipeSegElbow):
            assert seg.bend_radius == pytest.approx(exp.bend_radius * scale, rel=1e-6)
            assert seg.arc_seg.radius == seg.bend_radius
        assert seg.section.type == exp.section.type == ada.Section.TYPES.TUBULAR
        assert (seg.section.r, seg.section.wt) == pytest.approx((exp.section.r * scale, exp.section.wt * scale))
        # In the system of the pipe, and where that is in the world. The kernel's box around a turned bend can be up to
        # 8 mm too wide, and whether it is depends on the last digits
        matrix, exp_matrix = (np.eye(4) if m is None else m for m in (seg.world_matrix(), exp.world_matrix()))
        np.testing.assert_allclose(matrix[:3, :3], exp_matrix[:3, :3], rtol=0, atol=1e-9)
        np.testing.assert_allclose(matrix[:3, 3], exp_matrix[:3, 3] * scale, rtol=0, atol=tol)
        (bounds, volume), (exp_bounds, exp_volume) = _body(seg, in_world=False), _body(exp, in_world=False)
        # The kernel widens the bounds of a bend by 1e-7 of the unit it is built in, so by another length in each unit
        widened = 1e-7 * (1 + scale)
        np.testing.assert_allclose(bounds, exp_bounds * scale, rtol=0, atol=tol + widened)
        assert volume == pytest.approx(exp_volume * scale**3, rel=2e-5)


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_pipe_with_its_own_placement_survives_a_second_round_trip(tmp_path, writer):
    pipe = ada.Pipe("pi", _ONE_BEND, ada.Section("PSec", "PIPE", r=0.05, wt=0.005), place=_turned())
    expected = [_centreline(s) for s in pipe.segments]
    a = ada.Assembly("A") / (ada.Part("P") / pipe)
    for i in range(2):
        path = tmp_path / f"pipe{i}.ifc"
        a.to_ifc(path, writer=writer)
        a = ada.from_ifc(path)
        pipe = a.get_by_name("pi")
        assert len(pipe.segments) == len(expected)
        for seg, exp in zip(pipe.segments, expected):
            np.testing.assert_allclose(_centreline(seg), exp, rtol=0, atol=3e-6)


@pytest.mark.parametrize("file_unit, model_unit", [("mm", "m"), ("m", "mm")])
@pytest.mark.parametrize("writer", [None, "ifcopenshell"], ids=["default_writer", "ifcopenshell"])
@pytest.mark.parametrize("placement", [None, _turned], ids=["unplaced", "placed_and_turned"])
def test_bent_pipe_is_converted_once_from_a_file_in_another_unit(tmp_path, placement, writer, file_unit, model_unit):
    """The centreline comes from the bodies of the segments and the section from the parameters on their profiles:
    both are converted with the file. All is compared in metres."""
    r, wt = 0.05, 0.005
    pipe = ada.Pipe("pi", _ONE_BEND, ada.Section("PSec", "PIPE", r=r, wt=wt))
    part = ada.Part("P", placement=placement() if placement else None)
    a = ada.Assembly("A") / (part / pipe)
    a.units = file_unit
    path = tmp_path / "pipe.ifc"
    a.to_ifc(path, writer=writer)
    assert (".MILLI." in path.read_text()) == (file_unit == "mm")

    read_pipe = ada.from_ifc(path, units=model_unit).get_by_name("pi")

    file_metre, model_metre = (ada.Units.get_scale_factor(u, "m") for u in (file_unit, model_unit))
    kinds = [ada.PipeSegStraight, ada.PipeSegElbow, ada.PipeSegStraight]
    assert [type(s) for s in pipe.segments] == kinds
    assert [type(s) for s in read_pipe.segments] == kinds
    assert (read_pipe.section.r * model_metre, read_pipe.section.wt * model_metre) == pytest.approx((r, wt))

    # The ends of the pipe, in the world
    matrix = placement().get_matrix4x4() if placement else np.eye(4)
    ends = np.array([_ONE_BEND[0], _ONE_BEND[-1]], dtype=float) @ matrix[:3, :3].T + matrix[:3, 3]
    got = [_centreline(read_pipe.segments[0])[0], _centreline(read_pipe.segments[-1])[1]]
    np.testing.assert_allclose(np.array(got) * model_metre, ends, rtol=0, atol=3e-6)

    for seg, exp in zip(read_pipe.segments, pipe.segments):
        assert seg.section.type == ada.Section.TYPES.TUBULAR
        assert (seg.section.r * model_metre, seg.section.wt * model_metre) == pytest.approx((r, wt))
        np.testing.assert_allclose(_centreline(seg) * model_metre, _centreline(exp) * file_metre, rtol=0, atol=3e-6)
        if isinstance(exp, ada.PipeSegElbow):
            assert seg.bend_radius * model_metre == pytest.approx(exp.bend_radius * file_metre, rel=1e-6)
        (bounds, volume), (exp_bounds, exp_volume) = _body(seg), _body(exp)
        np.testing.assert_allclose(bounds * model_metre, exp_bounds * file_metre, rtol=0, atol=3e-6)
        assert volume * model_metre**3 == pytest.approx(exp_volume * file_metre**3, rel=2e-5)
