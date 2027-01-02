"""The bends of a pipe are the same in metres and in millimetres, and the pipe runs through all its points."""

import numpy as np
import pytest

import ada

#: 2 r less the wall that is left (1.5 times): the wall less 12.5 % and 3 mm
RADIUS = 2 * 0.1 - 1.5 * (0.005 * 0.875 - 0.003)
ONE_BEND = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]


def _pipe(units, points=ONE_BEND) -> ada.Pipe:
    f = ada.Units.get_scale_factor("m", units)
    points = [tuple(c * f for c in p) for p in points]
    return ada.Pipe("p", points, ada.Section("s", "PIPE", r=0.1 * f, wt=0.005 * f, units=units), units=units)


def _ends(segment) -> tuple:
    last = segment.p3 if isinstance(segment, ada.PipeSegElbow) else segment.p2
    return tuple(segment.p1.p), tuple(last.p)


def _run(pipe) -> list[tuple]:
    """The kind and the two ends of each segment, in metres"""
    f = ada.Units.get_scale_factor(pipe.units, "m")
    return [(type(s), *(tuple(c * f for c in end) for end in _ends(s))) for s in pipe.segments]


@pytest.mark.parametrize("made, changed", [("m", None), ("mm", None), ("m", "mm"), ("mm", "m")])
@pytest.mark.parametrize("drawn_first", [True, False])
def test_the_bend_is_the_same_in_either_unit(made, changed, drawn_first):
    pipe = _pipe(made)
    if drawn_first:
        _ = pipe.segments
    if changed is not None:
        pipe.units = changed
    unit = ada.Units.from_str(changed or made)
    f = ada.Units.get_scale_factor(unit, "m")

    first, bend, last = pipe.segments
    assert bend.bend_radius * f == pytest.approx(RADIUS, rel=1e-6)
    assert bend.arc_seg.radius * f == pytest.approx(RADIUS, rel=1e-6)
    assert first.length * f == pytest.approx(1 - RADIUS, abs=2e-6)
    assert np.allclose(np.asarray(bend.arc_seg.center) * f, (1 - RADIUS, RADIUS, 0), atol=2e-6)
    for segment in pipe.segments:
        assert (segment.units, segment.section.units) == (unit, unit)
        assert {n.units for n in (segment.p1, segment.p2)} == {unit}


def test_there_and_back_is_the_pipe_it_was():
    pipe, same = _pipe("m"), _pipe("m")
    guids = [s.guid for s in pipe.segments]
    pipe.units = "mm"
    pipe.units = "m"
    assert [s.guid for s in pipe.segments] == guids
    for got, expected in zip(pipe.segments, same.segments):
        assert np.allclose(_ends(got), _ends(expected), rtol=0, atol=1e-12)


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_a_pipe_from_a_file_keeps_its_bends(tmp_path, writer):
    """It has only its two ends as points, so its segments can't be built again from them"""
    (ada.Assembly("a") / (ada.Part("part") / _pipe("m"))).to_ifc(tmp_path / "pipe.ifc", writer=writer)
    a = ada.from_ifc(tmp_path / "pipe.ifc")
    pipe = a.get_by_name("p")
    assert len(pipe.points) == 2
    before = _run(pipe)
    a.units = "mm"
    after = _run(pipe)
    assert [kind for kind, *_ in after] == [ada.PipeSegStraight, ada.PipeSegElbow, ada.PipeSegStraight]
    assert np.allclose([ends for _, *ends in after], [ends for _, *ends in before], rtol=0, atol=1e-9)


def test_a_pipe_made_from_segments_in_mm_is_in_mm():
    segment = _pipe("mm", [(0, 0, 0), (1, 0, 0)]).segments[0]
    pipe = ada.Pipe.from_segments("q", [segment])
    assert pipe.units == ada.Units.MM
    pipe.units = "m"
    assert pipe.n2.p.tolist() == [1, 0, 0]


S, E = ada.PipeSegStraight, ada.PipeSegElbow


@pytest.mark.parametrize("units", ["m", "mm"])
@pytest.mark.parametrize(
    "points, kinds, corners",
    [
        ([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [S], []),
        ([(0, 0, 0), (1, 0, 0), (2, 0, 0), (2, 1, 0)], [S, E, S], [(2, 0, 0)]),
        ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 2, 0)], [S, E, S], [(1, 0, 0)]),
        ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 2, 0), (2, 2, 0)], [S, E, S, E, S], [(1, 0, 0), (1, 2, 0)]),
        # Three degrees off the line: a joint, and no bend
        ([(0, 0, 0), (1, 0, 0), (2, 0.05, 0)], [S, S], []),
        ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (1.05, 2, 0)], [S, E, S, S], [(1, 0, 0)]),
        ([(0, 0, 0), (1, 0, 0), (1, 1, 0), (1.05, 2, 0), (2, 2, 0)], [S, E, S, S, E, S], [(1, 0, 0), (1.05, 2, 0)]),
    ],
    ids=["all", "first", "last", "middle", "nearly_first", "nearly_last", "nearly_middle"],
)
def test_legs_in_line(points, kinds, corners, units):
    pipe = _pipe(units, points)
    f = ada.Units.get_scale_factor(units, "m")
    run = _run(pipe)
    assert [kind for kind, *_ in run] == kinds
    assert np.allclose((run[0][1], run[-1][2]), (points[0], points[-1]), atol=2e-6)
    for (_, _, end), (_, start, _) in zip(run[:-1], run[1:]):
        assert np.allclose(end, start, atol=2e-6)
    bends = [s for s in pipe.segments if isinstance(s, E)]
    assert np.allclose([np.asarray(s.arc_seg.intersection) * f for s in bends], corners or [], atol=2e-6)
    assert [s.bend_radius * f for s in bends] == pytest.approx([RADIUS] * len(bends), rel=1e-6)
