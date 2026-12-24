"""Swept, tapered and cut solids in the STEP writers: exact faces, or smooth ones, never facets or a hole short.

One table of made-up solids with their volumes in closed form. Each is written, read back by the CAD kernel and
held against the volume, the kinds of faces it may have and their number.
"""

from __future__ import annotations

import collections
import io
import math
import re

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.cad import active_backend
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
from ada.geom import Geometry
from ada.geom.booleans import BooleanOperation, BoolOpEnum
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point
from ada.geom.sweep_brep import (
    SMOOTH_TOLERANCE,
    SweepUnsupported,
    _Nurbs,
    swept_solid_to_shell,
)

pytestmark = pytest.mark.adacpp

#: Relative volume error of what is exact.
EXACT = 1e-6
#: The same where faces are B-splines within SMOOTH_TOLERANCE of the profile's extent.
SMOOTH = 2.0 * SMOOTH_TOLERANCE

EXACT_FACES = {
    "PLANE",
    "CYLINDRICAL_SURFACE",
    "CONICAL_SURFACE",
    "TOROIDAL_SURFACE",
    "SPHERICAL_SURFACE",
    "SURFACE_OF_REVOLUTION",
}
SPLINE_FACES = {"B_SPLINE_SURFACE_WITH_KNOTS", "BOUNDED_SURFACE"}


def _place(at=(0, 0, 0), axis=(0, 0, 1), ref=(1, 0, 0)):
    return Axis2Placement3D(Point(*at), Direction(*axis), Direction(*ref))


def _polygon(*pts):
    return cu.IndexedPolyCurve([cu.Edge(Point(*a), Point(*b)) for a, b in zip(pts, pts[1:] + pts[:1])])


def _rect(b=0.1, h=0.2, cx=0.0):
    return _polygon((cx - b / 2, -h / 2), (cx + b / 2, -h / 2), (cx + b / 2, h / 2), (cx - b / 2, h / 2))


def _slot(w=0.1, r=0.05):
    """A rectangle ``w`` wide between two half circles of radius ``r``."""
    a, b, c, d = (Point(*p) for p in ((-w / 2, -r), (w / 2, -r), (w / 2, r), (-w / 2, r)))
    right, left = Point(w / 2 + r, 0), Point(-w / 2 - r, 0)
    return cu.IndexedPolyCurve([cu.Edge(a, b), cu.ArcLine(b, right, c), cu.Edge(c, d), cu.ArcLine(d, left, a)])


def _circle(r):
    return cu.Circle(_place(), r)


def _area(outer, *inner):
    return su.ArbitraryProfileDef(su.ProfileType.AREA, outer, list(inner))


#: name -> (profile, area, faces around it)
PROFILES = {
    "rectangle": (_area(_rect()), 0.02, 4),
    "arcs": (_area(_slot()), 0.01 + math.pi * 0.0025, 4),
    "arcs_with_hole": (_area(_slot(), _circle(0.03)), 0.01 + math.pi * 0.0016, 6),
    "tube": (_area(_circle(0.1), _circle(0.08)), math.pi * 0.0036, 4),
}

_S = math.sqrt(0.5)


def _spline():
    pts = [Point(0, 0, 0), Point(1, 0, 0), Point(2, 1, 0), Point(3, 1, 1)]
    form, spec = cu.BSplineCurveFormEnum.UNSPECIFIED, cu.KnotType.UNSPECIFIED
    return cu.BSplineCurveWithKnots(3, pts, form, False, False, [4, 4], [0.0, 1.0], spec)


def _spline_length():
    x, w = np.polynomial.legendre.leggauss(60)
    speed = np.linalg.norm(_Nurbs.of(_spline()).derivatives(0.5 * (x + 1.0))[1], axis=1)
    return float(0.5 * speed @ w)


def _alignment():
    """10 straight, a clothoid of 20 into a bend, 15 along the bend; level."""
    from ada.cadit.ngeom._alignment_sweep import _seg_eval

    segs, at, heading = [], np.zeros(2), 0.0
    for parent, length in (
        (cu.Line(Point(0, 0, 0), Direction(1, 0, 0)), 10.0),
        (cu.Clothoid((0.0, 0.0), (1.0, 0.0), 30.0), 20.0),
        (cu.Circle(_place(), 45.0), 15.0),
    ):
        ref = (math.cos(heading), math.sin(heading))
        segs.append(cu.CurveSegment("CONTINUOUS", tuple(at), ref, 0.0, length, parent))
        at, t = _seg_eval(segs[-1], length)
        heading = math.atan2(t[1], t[0])
    level = cu.CurveSegment("CONTINUOUS", (0.0, 1.0), (1.0, 0.0), 0.0, 45.0, cu.Line(Point(0, 0), Direction(1, 0, 0)))
    return cu.GradientCurve(cu.CompositeCurve(segs), [level])


#: name -> (path, length, legs, exact). A mitre cuts off as much as it adds for a profile centred on the path.
PATHS = {
    "line": (cu.PolyLine([Point(0, 0, 0), Point(2, 0, 0)]), 2.0, 1, True),
    "arc": (cu.ArcLine(Point(0, 0, 0), Point(_S, 1 - _S, 0), Point(1, 1, 0)), math.pi / 2, 1, True),
    "trimmed_circle": (cu.TrimmedCurve(cu.Circle(_place(), 1.0), 0.0, 1.5 * math.pi), 1.5 * math.pi, 2, True),
    "line_arc_line": (
        cu.IndexedPolyCurve(
            [
                cu.Edge(Point(0, 0, 0), Point(1, 0, 0)),
                cu.ArcLine(Point(1, 0, 0), Point(1 + _S, 1 - _S, 0), Point(2, 1, 0)),
                cu.Edge(Point(2, 1, 0), Point(2, 2, 0)),
            ]
        ),
        2.0 + math.pi / 2,
        3,
        True,
    ),
    "corners": (cu.PolyLine([Point(0, 0, 0), Point(1, 0, 0), Point(1, 1, 0), Point(1, 1, 1)]), 3.0, 3, True),
    "spline": (_spline(), _spline_length(), 1, False),
    "clothoid": (_alignment(), 45.0, 3, False),
}


def _sweep(profile, path):
    return so.FixedReferenceSweptAreaSolid(profile, _place(), path, Direction(0, 0, 1))


def _revolve(profile, angle, axis_x=1.0):
    return so.RevolvedAreaSolid(profile, _place(), Axis1Placement(Point(axis_x, 0, 0), Direction(0, 1, 0)), angle)


def _taper(start, end, direction=(0, 0, 1)):
    return so.ExtrudedAreaSolidTapered(start, _place(), 1.0, Direction(*direction), end)


def _simpson(a, middle, b):
    """The volume between two profiles, exact as areas are quadratic in the height."""
    return (a + 4.0 * middle + b) / 6.0


def _cases():
    """(name, solid, volume, faces, exact)"""
    for pn, (profile, area, around) in PROFILES.items():
        for qn, (path, length, legs, exact) in PATHS.items():
            yield f"sweep-{pn}-{qn}", _sweep(profile, path), area * length, legs * around + 2, exact
        for angle, legs in ((70.0, 1), (200.0, 2)):
            volume = area * math.radians(angle)
            yield f"revolve-{pn}-{angle:g}", _revolve(profile, angle), volume, legs * around + 2, True
        yield f"revolve-{pn}-360", _revolve(profile, 360.0), area * 2.0 * math.pi, 2 * around, True
    for name, inner, around in (("disk", None, 2), ("hollow_disk", 0.08, 4)):
        area = math.pi * (0.01 - (inner or 0.0) ** 2)
        for qn, (path, length, legs, exact) in PATHS.items():
            if qn != "clothoid":
                yield f"{name}-{qn}", so.SweptDiskSolid(path, 0.1, inner), area * length, legs * around + 2, exact

    ball = cu.IndexedPolyCurve(
        [cu.ArcLine(Point(0, -0.2), Point(0.2, 0), Point(0, 0.2)), cu.Edge(Point(0, 0.2), Point(0, -0.2))]
    )
    yield "revolve-to_sphere", _revolve(_area(ball), 360.0, 0.0), 4.0 / 3.0 * math.pi * 0.008, 4, True
    triangle = _area(_polygon((0, 0), (0.3, 0), (0, 0.5)))
    yield "revolve-to_cone", _revolve(triangle, 360.0, 0.0), math.pi * 0.09 * 0.5 / 3.0, 4, True

    small = _area(_rect(0.05, 0.1))
    frustum = _simpson(0.02, 0.075 * 0.15, 0.005)
    yield "taper-rectangle", _taper(PROFILES["rectangle"][0], small), frustum, 6, True
    lean = (0.3, 0.0, 1.0)
    yield "taper-oblique", _taper(PROFILES["rectangle"][0], small, lean), frustum / math.hypot(0.3, 1.0), 6, True
    cone = math.pi / 3.0 * (0.01 + 0.005 + 0.0025)
    bore = math.pi / 3.0 * (0.0064 + 0.0024 + 0.0009)
    tube, end = PROFILES["tube"][0], _area(_circle(0.05), _circle(0.03))
    yield "taper-tube", _taper(tube, end), cone - bore, 6, True


CASES = list(_cases())


def _written(solid):
    fh = io.StringIO()
    with Ap242StreamWriter(fh, assembly=False) as writer:
        item = writer.add_brep(solid, name="solid")
    return writer, item, fh.getvalue()


def _surfaces(text):
    names = "|".join(sorted(EXACT_FACES | SPLINE_FACES))
    return collections.Counter(re.findall(rf"=\(?({names})\b", text))


@pytest.mark.parametrize(("solid", "volume", "faces", "exact"), [pytest.param(*c[1:], id=c[0]) for c in CASES])
def test_a_swept_solid_is_written_with_its_own_faces(solid, volume, faces, exact):
    writer, item, text = _written(solid)

    assert item is not None, writer.refusal
    assert writer.faceted_solids == 0
    kinds = _surfaces(text)
    assert text.count("ADVANCED_FACE(") == faces
    assert set(kinds) <= (EXACT_FACES if exact else EXACT_FACES | SPLINE_FACES)
    assert exact or set(kinds) & SPLINE_FACES

    backend = active_backend()
    (read,) = backend.read_step_shapes(text.encode(), "M")
    assert len(backend.solids(read.shape)) == 1
    assert backend.is_valid(read.shape)
    assert backend.volume(read.shape) == pytest.approx(volume, rel=EXACT if exact else SMOOTH)


@pytest.mark.parametrize("name", ["sweep-arcs-arc", "sweep-arcs-corners", "revolve-arcs-70", "disk-line_arc_line"])
def test_an_arc_stays_an_arc(name):
    solid = next(c[1] for c in CASES if c[0] == name)
    _, _, text = _written(solid)

    assert re.search(r"=(CIRCLE|ELLIPSE)\(", text)
    assert set(_surfaces(text)) & {"CYLINDRICAL_SURFACE", "TOROIDAL_SURFACE"}


def test_a_taper_between_profiles_with_arcs_is_ruled():
    """Half circles about centres that move apart are no cone of revolution: the faces are ruled B-splines."""
    volume = _simpson(0.01 + math.pi * 0.0025, 0.075 * 0.07 + math.pi * 0.035**2, 0.002 + math.pi * 0.0004)
    _, _, text = _written(_taper(PROFILES["arcs"][0], _area(_slot(0.05, 0.02))))

    (read,) = active_backend().read_step_shapes(text.encode(), "M")
    assert _surfaces(text) == {"PLANE": 4, "BOUNDED_SURFACE": 2}
    # The faces are exact; the kernel integrates over a rational face with a few points only.
    assert active_backend().volume(read.shape) == pytest.approx(volume, rel=1e-5)


def test_the_profile_stands_where_the_placement_of_the_sweep_says():
    """An angle section round a bend: turned or mirrored it would have the same volume elsewhere."""
    angle = _area(_polygon((0, 0), (0.15, 0), (0.15, 0.03), (0.05, 0.03), (0.05, 0.25), (0, 0.25)))
    solid = _sweep(angle, PATHS["line_arc_line"][0])
    _, _, text = _written(solid)

    backend = active_backend()
    (read,) = backend.read_step_shapes(text.encode(), "M")
    reference = backend.build(Geometry("reference", solid))  # a prism, a revolve and a prism fused
    assert backend.volume(read.shape) == pytest.approx(backend.volume(reference), rel=EXACT)
    assert list(backend.center_of_mass(read.shape)) == pytest.approx(list(backend.center_of_mass(reference)), abs=1e-7)


@pytest.mark.parametrize(
    ("solid", "why"),
    [
        (so.SweptDiskSolid(cu.PolyLine([Point(0, 0, 0), Point(1, 0, 0), Point(0, 0.01, 0)]), 0.1), "turns back"),
        (so.SweptDiskSolid(cu.PolyLine([Point(0, 0, 0), Point(0.05, 0, 0), Point(0.05, 1, 0)]), 0.1), "too short"),
        (_revolve(PROFILES["rectangle"][0], 90.0, 0.0), "crosses the axis"),
        (_taper(PROFILES["rectangle"][0], PROFILES["tube"][0]), "do not correspond"),
    ],
)
def test_what_has_no_form_says_why(solid, why):
    with pytest.raises(SweepUnsupported, match=why):
        swept_solid_to_shell(solid)

    writer, item, _ = _written(solid)
    assert item is None
    assert why in writer.refusal


# -- through a model, with both writers --------------------------------------------------------- #
def _write(tmp_path, writer, *objects):
    out = tmp_path / f"{writer}.stp"
    model = ada.Assembly("a") / (ada.Part("p") / list(objects))
    stats = model.to_stp(out, writer=writer)
    backend = active_backend()
    solids, seen = [], out.read_bytes()
    for read in backend.read_step_shapes(seen, "M"):
        solids.extend(backend.solids(read.shape))
    assert all(backend.is_valid(s) for s in solids)
    return stats, sorted(round(backend.volume(s), 9) for s in solids), seen.decode()


def _shape(name, solid, **more):
    return ada.Shape(name, Geometry(name, solid, **more))


@pytest.mark.parametrize("writer", ["stream", "occ"])
@pytest.mark.parametrize("name", ["sweep-tube-spline", "hollow_disk-line_arc_line", "sweep-rectangle-clothoid"])
def test_both_writers_keep_a_sweep_smooth(tmp_path, writer, name):
    _, solid, volume, faces, _ = next(c for c in CASES if c[0] == name)

    stats, volumes, text = _write(tmp_path, writer, _shape("s", solid))

    assert stats == {"emitted": 1, "skipped": 0}
    assert volumes == pytest.approx([volume], rel=SMOOTH)
    assert text.count("ADVANCED_FACE(") == faces


@pytest.mark.parametrize("writer", ["stream", "occ"])
def test_cuts_are_carried_out(tmp_path, writer):
    drilled = ada.PrimBox("drilled", (0, 0, 0), (1, 1, 1))
    drilled.add_boolean(ada.PrimCyl("drill", (0.5, 0.5, -1), (0.5, 0.5, 2), 0.2))
    half_space = ada.BoolHalfSpace((1.0, 0, 0), (1, 0, 0)).solid_geom()
    cut = [BooleanOperation(half_space, BoolOpEnum.DIFFERENCE)]
    tube = _shape("tube", so.SweptDiskSolid(PATHS["line_arc_line"][0], 0.1, 0.08), bool_operations=cut)

    stats, volumes, text = _write(tmp_path, writer, drilled, tube)

    assert stats == {"emitted": 2, "skipped": 0}
    assert volumes == pytest.approx([math.pi * 0.0036, 1.0 - math.pi * 0.04], rel=EXACT)
    assert text.count("ADVANCED_FACE(") == 7 + 6


@pytest.mark.parametrize("writer", ["stream", "occ"])
@pytest.mark.parametrize(
    ("low", "high"),
    [((0.55, 0.55), (0.7, 0.7)), ((0.4, 0.4), (0.6, 0.6)), ((0.2, 0.2), (0.5, 0.5))],
    ids=["beside_the_pole", "over_the_pole", "edge_through_the_pole"],
)
def test_a_cut_sphere_is_right_or_left_out(tmp_path, writer, low, high):
    """An outline through the pole read back as the piece that was cut away, under the name of what was left."""
    ball = ada.PrimSphere("ball", (0.5, 0.5, 0.5), 0.6)
    ball.add_boolean(ada.PrimBox("cut", (*low, -0.5), (*high, 2.0)))
    want = active_backend().volume(ball.solid_occ())
    assert 0.75 < want < 0.9

    stats, volumes, _ = _write(tmp_path, writer, ball)

    if stats["emitted"]:
        assert volumes == pytest.approx([want], rel=1e-6)
    else:
        assert writer == "stream" and stats["skipped_names"] == ["ball"] and volumes == []
    if low[0] != 0.2:
        assert stats["emitted"] == 1


def test_a_cut_in_two_gives_both_solids(tmp_path):
    box = ada.PrimBox("box", (0, 0, 0), (1, 1, 1))
    box.add_boolean(ada.PrimBox("slot", (0.4, -1, -1), (0.6, 2, 2)))

    stats, volumes, _ = _write(tmp_path, "stream", box)

    assert stats == {"emitted": 1, "skipped": 0}
    assert volumes == pytest.approx([0.4, 0.4], rel=EXACT)


def test_a_cut_nobody_can_evaluate_is_counted_and_not_written_whole(tmp_path, monkeypatch):
    import ada.cad

    box = ada.PrimBox("box", (0, 0, 0), (1, 1, 1))
    box.add_boolean(ada.PrimCyl("drill", (0.5, 0.5, -1), (0.5, 0.5, 2), 0.2))
    model = ada.Assembly("a") / (ada.Part("p") / box)

    def no_backend():
        raise ImportError("no CAD backend")

    monkeypatch.setattr(ada.cad, "active_backend", no_backend)
    stats = model.to_stp(tmp_path / "out.stp", writer="stream")

    assert stats["emitted"] == 0
    assert stats["reasons"] == {"boolean operations need a CAD backend": 1}
    assert stats["skipped_names"] == ["box"]
    assert "MANIFOLD_SOLID_BREP" not in (tmp_path / "out.stp").read_text()


def test_sweeps_need_no_cad_backend(tmp_path, monkeypatch):
    import ada.cad

    def no_backend():
        raise ImportError("no CAD backend")

    monkeypatch.setattr(ada.cad, "active_backend", no_backend)
    shapes = [_shape(name, solid) for name, solid, *_ in CASES]
    stats = (ada.Assembly("a") / (ada.Part("p") / shapes)).to_stp(tmp_path / "out.stp", writer="stream")
    monkeypatch.undo()

    assert stats == {"emitted": len(CASES), "skipped": 0}
    backend = active_backend()
    read = {d.name: d.shape for d in backend.read_step_shapes((tmp_path / "out.stp").read_bytes(), "M")}
    for name, _, volume, _, exact in CASES:
        (solid,) = backend.solids(read[name])
        assert backend.volume(solid) == pytest.approx(volume, rel=EXACT if exact else SMOOTH), name


def _matrix(linear, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, :3] = linear
    m[:3, 3] = at
    return m


@pytest.mark.parametrize("writer", ["stream", "occ"])
def test_every_instance_is_written(tmp_path, writer):
    solid, volume = CASES[0][1], CASES[0][2]
    twice, moved = _matrix(2.0 * np.eye(3)), _matrix(np.eye(3), (5.0, 0.0, 0.0))

    stats, volumes, text = _write(tmp_path, writer, _shape("s", solid, transforms=[np.eye(4), moved, twice]))

    assert stats == {"emitted": 1, "skipped": 0}
    assert volumes == pytest.approx([volume, volume, 8.0 * volume], rel=EXACT)
    assert text.count("MANIFOLD_SOLID_BREP(") == 3


@pytest.mark.parametrize("writer", ["stream", "occ"])
def test_a_stretched_instance_is_facets_and_counted(tmp_path, writer):
    _, solid, volume, *_ = next(c for c in CASES if c[0] == "sweep-rectangle-line_arc_line")
    stretched = _matrix(np.diag([1.0, 1.0, 2.0]))

    stats, volumes, _ = _write(tmp_path, writer, _shape("s", solid, transforms=[stretched]))

    assert stats == {"emitted": 1, "skipped": 0, "faceted": 1, "faceted_names": ["s"]}
    assert volumes == pytest.approx([2.0 * volume], rel=1e-2)


def test_a_stretched_hollow_sweep_is_left_out_and_counted(tmp_path):
    """The mesher gives a hollow sweep as one closed solid inside another: the bore would add to the volume."""
    solid = next(c[1] for c in CASES if c[0] == "sweep-tube-spline")
    stretched = _matrix(np.diag([1.0, 1.0, 2.0]))

    stats, volumes, _ = _write(tmp_path, "stream", _shape("s", solid, transforms=[stretched]))

    assert stats["skipped_names"] == ["s"]
    assert stats["emitted"] == 0
    assert volumes == []
