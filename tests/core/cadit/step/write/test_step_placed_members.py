"""Members in a moved, turned or mirrored part keep their size, shape and place in the streamed STEP file.

Each is written, read back by the CAD kernel and held against the kernel's own solid of the member, moved by a matrix
that is made here. A plain beam follows it, as one object must not leave its placement to the next.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.curves import CurveOpen3d, CurvePoly2d, SplineEdge
from ada.cad import active_backend
from ada.cadit.step.read.stream_reader import stream_read_step
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

pytestmark = pytest.mark.adacpp


def _turn(axis, degrees):
    x, y, z = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    a = math.radians(degrees)
    return np.eye(3) + math.sin(a) * k + (1 - math.cos(a)) * k @ k


FLIP = np.diag([-1.0, 1.0, 1.0])
AT = (1.0, 2.0, 3.0)
TURNED = {"about_z": _turn((0, 0, 1), 30), "oblique": _turn((1, 2, 3), 50)}
MIRRORED = {"mirrored": FLIP, "mirrored_oblique": TURNED["oblique"] @ FLIP}


def _spline_plate():
    form, spec = cu.BSplineCurveFormEnum.UNSPECIFIED, cu.KnotType.UNSPECIFIED
    bulge = cu.BSplineCurveWithKnots(
        2, [(1, 0, 0), (1.3, 0.5, 0), (1, 1, 0)], form, False, False, [3, 3], [0.0, 1.0], spec
    )
    corners = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    edges = CurvePoly2d.build_edge_segments(corners, [SplineEdge(a=(1, 0, 0), b=(1, 1, 0), curve=bulge)])
    return ada.Plate.from_segments("m", edges, 0.05)


def _with_hole(plate):
    plate.add_boolean(ada.PrimCyl("hole", (0.4, 0.5, -1), (0.6, 0.5, 1), 0.1))
    return plate


def _cut_beam():
    beam = ada.Beam("m", (0, 0, 0), (2, 0, 0), "IPE300")
    beam.add_boolean(ada.BoolHalfSpace((1.5, 0, 0), (1, 0, 1)))
    return beam


def _revolved():
    curve = ada.CurveRevolve((0, 0, 0), (1, 1, 0), radius=1.0, rot_axis=(0, 0, 1))
    return ada.BeamRevolve("m", curve, "IPE200")


MEMBERS = {
    "beam": lambda: ada.Beam("m", (0, 0, 0), (2, 0, 0), "IPE300"),
    "tube": lambda: ada.Beam("m", (0, 0, 0), (2, 0, 0), "TUB300x20"),
    "taper": lambda: ada.BeamTapered("m", (0, 0, 0), (2, 0, 0), "IPE600", "IPE300"),
    "revolved": _revolved,
    "curved": lambda: ada.BeamSweep("m", curve=CurveOpen3d([(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)]), sec="IPE200"),
    "swept": lambda: ada.BeamSweep("m", curve=CurveOpen3d([(0, 0, 0), (1, 0, 0), (1, 1, 0.5)]), sec="BG200x100x10x10"),
    "cut_beam": _cut_beam,
    "plate_with_slanted_hole": lambda: _with_hole(ada.Plate("m", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.05)),
    "spline_plate_with_hole": lambda: _with_hole(_spline_plate()),
    "pipe": lambda: ada.Pipe(
        "m", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1)], ada.Section("ps", "PIPE", r=0.1, wt=0.01)
    ),
    "cone": lambda: ada.PrimCone("m", (0.1, 0, 0), (1, 0.5, 1), 0.5),
}


def _facts(backend, solid):
    box = np.array(backend.bbox(solid), dtype=float).ravel()
    return backend.volume(solid), np.array(backend.center_of_mass(solid), dtype=float), box


def _solids_written(path):
    """name -> its solids, all of them valid"""
    backend, found = active_backend(), {}
    for read in backend.read_step_shapes(path.read_bytes(), "M"):
        for solid in backend.solids(read.shape):
            assert backend.is_valid(solid), read.name
            found.setdefault(read.name, []).append(solid)
    return found


def _stated_volumes(path):
    """The volumes inside the faces as the file states them. The kernel turns a wrong face round when it reads a
    solid; this mesh takes each as it is, so one that looks inwards takes from the volume."""
    volumes = []
    for solid in stream_read_step(path, local_pool=False, tolerant=True):
        mesh = active_backend().tessellate_stream(
            [("0", solid.geometry)], pipeline="libtess2", deflection=1e-3, angular_deg=10.0
        )
        points = np.asarray(mesh.positions, dtype=float).reshape(-1, 3)
        a, b, c = np.moveaxis((points - points.mean(axis=0))[np.asarray(mesh.indices).reshape(-1, 3)], 1, 0)
        volumes.append(float(np.einsum("ij,ij->", a, np.cross(b, c))) / 6.0)
    return volumes


def _check_faces(path, volumes, tolerance=0.02):
    assert sorted(_stated_volumes(path)) == pytest.approx(sorted(volumes), rel=tolerance)


def _check(got, want, tolerance=1e-6):
    (volume, centre, box), (volume0, centre0, box0) = got, want
    assert volume == pytest.approx(volume0, rel=tolerance)
    assert centre == pytest.approx(centre0, abs=tolerance)
    assert box == pytest.approx(box0, abs=1e-4)


def _write_placed(path, linear, *objects):
    placement = ada.Placement(AT, xdir=linear[:, 0], ydir=linear[:, 1], zdir=linear[:, 2])
    model = ada.Assembly("a") / (ada.Part("p", placement=placement) / list(objects))
    return model.to_stp(path, writer="stream")


def _matrix(linear):
    m = np.eye(4)
    m[:3, :3], m[:3, 3] = linear, AT
    return m


def _check_member(tmp_path, name, linear):
    member, after = MEMBERS[name](), ada.Beam("after", (0, 3, 0), (1, 3, 0), "IPE300")
    parts = member.segments if isinstance(member, ada.Pipe) else [member]
    backend = active_backend()
    # The kernel's own solids, made before the members have a part
    want = {o.name: backend.transform(o.solid_occ(), _matrix(linear), True) for o in [*parts, after]}

    stats = _write_placed(tmp_path / "out.stp", linear, member, after)

    assert stats == {"emitted": len(want), "skipped": 0}
    found = _solids_written(tmp_path / "out.stp")
    assert {n: len(solids) for n, solids in found.items()} == dict.fromkeys(want, 1)
    for n, (solid,) in found.items():
        _check(_facts(backend, solid), _facts(backend, want[n]))
    # The mesh of a cone is coarse at its tip
    _check_faces(tmp_path / "out.stp", [backend.volume(s) for s in want.values()], 0.1 if name == "cone" else 0.02)


@pytest.mark.parametrize("place", TURNED)
@pytest.mark.parametrize("name", MEMBERS)
def test_a_member_of_a_turned_part(tmp_path, name, place):
    _check_member(tmp_path, name, TURNED[place])


@pytest.mark.parametrize("place", MIRRORED)
@pytest.mark.parametrize("name", MEMBERS)
def test_a_member_of_a_mirrored_part(tmp_path, name, place):
    _check_member(tmp_path, name, MIRRORED[place])


@pytest.mark.parametrize("place", [None, *TURNED, *MIRRORED])
@pytest.mark.parametrize(("base", "tip"), [((0, 0, 0), (0, 0, 1)), ((0.1, 0, 0), (1, 0.5, 1))], ids=["upright", "lean"])
def test_a_cone_stands_between_its_two_points(tmp_path, base, tip, place):
    linear = np.eye(3) if place is None else {**TURNED, **MIRRORED}[place]
    radius = 0.5

    stats = _write_placed(tmp_path / "out.stp", linear, ada.PrimCone("m", base, tip, radius))

    assert stats == {"emitted": 1, "skipped": 0}
    ((solid,),) = _solids_written(tmp_path / "out.stp").values()
    base, tip = (linear @ np.array(p, dtype=float) + AT for p in (base, tip))
    height = float(np.linalg.norm(tip - base))
    reach = radius * np.sqrt(np.clip(1.0 - ((tip - base) / height) ** 2, 0.0, None))  # of the base circle, per axis
    box = np.concatenate([np.minimum(base - reach, tip), np.maximum(base + reach, tip)])
    volume = math.pi * radius**2 * height / 3.0
    _check(_facts(active_backend(), solid), (volume, base + (tip - base) / 4.0, box))


@pytest.mark.parametrize("place", [None, *TURNED, *MIRRORED])
def test_a_plate_with_a_spline_outline(tmp_path, place):
    linear = np.eye(3) if place is None else {**TURNED, **MIRRORED}[place]

    stats = _write_placed(tmp_path / "out.stp", linear, _spline_plate())

    assert stats == {"emitted": 1, "skipped": 0}
    assert (tmp_path / "out.stp").read_text().count("SURFACE_OF_LINEAR_EXTRUSION(") == 1
    ((solid,),) = _solids_written(tmp_path / "out.stp").values()
    # A parabola over a chord of 1, 0.15 high: two thirds of the box around it, with its centre at 0.4 of the height
    bulge = 2.0 / 3.0 * 0.15
    volume, centre, _ = _facts(active_backend(), solid)
    x = (0.5 + bulge * (1.0 + 0.4 * 0.15)) / (1.0 + bulge)
    assert volume == pytest.approx(0.05 * (1.0 + bulge), rel=1e-6)
    assert centre == pytest.approx(linear @ (x, 0.5, -0.025) + AT, abs=1e-6)
    _check_faces(tmp_path / "out.stp", [volume])


# -- the writer itself, with a matrix ------------------------------------------------------------ #
def _rect_profile():
    corners = [Point(-0.05, -0.1), Point(0.05, -0.1), Point(0.05, 0.1), Point(-0.05, 0.1)]
    outline = cu.IndexedPolyCurve([cu.Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
    return su.ArbitraryProfileDef(su.ProfileType.AREA, outline, [])


def _spline_sweep():
    """Its long faces are B-spline surfaces."""
    form, spec = cu.BSplineCurveFormEnum.UNSPECIFIED, cu.KnotType.UNSPECIFIED
    points = [Point(0, 0, 0), Point(1, 0, 0), Point(2, 1, 0), Point(3, 1, 1)]
    path = cu.BSplineCurveWithKnots(3, points, form, False, False, [4, 4], [0.0, 1.0], spec)
    place = Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0))
    return so.FixedReferenceSweptAreaSolid(_rect_profile(), place, path, Direction(0, 0, 1))


def _extruded_spline(tmp_path):
    """The faces a reader makes of a plate, one of them a surface of linear extrusion."""
    _write_placed(tmp_path / "plate.stp", np.eye(3), _spline_plate())
    (solid,) = stream_read_step(tmp_path / "plate.stp", local_pool=False)
    assert any(isinstance(f.face_surface, su.SurfaceOfLinearExtrusion) for f in solid.geometry.cfs_faces)
    return solid.geometry


SOLIDS = {
    "spline": lambda _: _spline_sweep(),
    "arcs": lambda _: _revolved().solid_geom().geometry,
    "extruded_spline": _extruded_spline,
}


def _read_solids(path):
    backend = active_backend()
    solids = [s for read in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(read.shape)]
    assert all(backend.is_valid(s) for s in solids)
    return sorted((_facts(backend, s) for s in solids), key=lambda f: f[0])


@pytest.mark.parametrize("instanced", [False, True], ids=["add_brep", "add_solid_instances"])
@pytest.mark.parametrize("name", SOLIDS)
def test_the_writer_takes_a_mirrored_matrix(tmp_path, name, instanced):
    """An instance that is a mirror image has no STEP placement: it is written with geometry of its own."""
    solid, linear = SOLIDS[name](tmp_path), MIRRORED["mirrored_oblique"]
    flat = tuple(_matrix(linear).ravel())
    facts = {}
    for file, matrix in (("plain", None), ("mirrored", flat)):
        with open(tmp_path / file, "w") as fh, Ap242StreamWriter(fh) as writer:
            if instanced:
                assert writer.add_solid_instances(solid, instances=[(matrix, None)]) == 1
            else:
                assert writer.add_brep(solid, transform=matrix)
        (facts[file],) = _read_solids(tmp_path / file)
        _check_faces(tmp_path / file, [facts[file][0]])

    assert facts["mirrored"][0] == pytest.approx(facts["plain"][0], rel=1e-6)
    assert facts["mirrored"][1] == pytest.approx(linear @ facts["plain"][1] + AT, abs=1e-6)


def test_only_the_mirrored_instances_have_geometry_of_their_own(tmp_path):
    solid, moved = _revolved().solid_geom().geometry, _matrix(np.eye(3)).ravel()
    mirrored = _matrix(FLIP).ravel()
    with open(tmp_path / "out.stp", "w") as fh, Ap242StreamWriter(fh) as writer:
        assert writer.add_solid_instances(solid, instances=[(None, None), (mirrored, None), (moved, None)]) == 3

    assert (tmp_path / "out.stp").read_text().count("MANIFOLD_SOLID_BREP(") == 2
    volumes = [f[0] for f in _read_solids(tmp_path / "out.stp")]
    assert volumes == pytest.approx([volumes[0]] * 3, rel=1e-6)


@pytest.mark.parametrize("stretch", [2.0, 3.0], ids=["uniform", "stretched"])
def test_a_mirrored_instance_of_a_sweep(tmp_path, stretch):
    """It keeps its faces, but one that is stretched as well has none of them left and goes as facets."""
    factors = np.array([-2.0, 2.0, stretch])
    shape = ada.Shape("s", Geometry("s", _spline_sweep(), transforms=[np.eye(4), np.diag([*factors, 1.0])]))

    stats = (ada.Assembly("a") / (ada.Part("p") / shape)).to_stp(tmp_path / "out.stp", writer="stream")

    exact = stretch == 2.0
    assert stats == {"emitted": 1, "skipped": 0, **({} if exact else {"faceted": 1, "faceted_names": ["s"]})}
    plain, mirrored = _read_solids(tmp_path / "out.stp")
    assert mirrored[0] == pytest.approx(4.0 * stretch * plain[0], rel=1e-6 if exact else 1e-2)
    assert mirrored[1] == pytest.approx(plain[1] * factors, abs=1e-6 if exact else 1e-2)
    if exact:
        _check_faces(tmp_path / "out.stp", [plain[0], mirrored[0]])


def test_mirrored_facets_face_the_way_the_others_do(tmp_path):
    volumes = []
    for x in (1.0, -1.0):
        with open(tmp_path / "out.stp", "w") as fh, Ap242StreamWriter(fh) as writer:
            transform = tuple(np.diag([x, 1.0, 3.0, 1.0]).ravel())
            assert writer.add_baked_instances(_spline_sweep(), transforms=[transform]) == 1
        volumes += _stated_volumes(tmp_path / "out.stp")
    assert volumes[1] == pytest.approx(volumes[0], rel=1e-6)


# -- bends -------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("writer", ["stream", "occ"])
@pytest.mark.parametrize("section", ["IPE200", "TUB300x20", "FB200x20"])
@pytest.mark.parametrize(("angle", "radius"), [(45.0, 0.4), (60.0, 0.35), (90.0, 0.4)])
def test_a_beam_with_a_rounded_bend(tmp_path, writer, section, angle, radius):
    """The ends of the arc made for a bend are rounded, so it can be a little off its tangents. The arcs of a profile
    then sweep a surface of revolution instead of a torus."""
    turn = math.radians(angle)
    metre = ada.Beam("straight", (0, 0, 0), (1, 0, 0), section).solid_occ()
    path = CurveOpen3d([(0, 0, 0), (1, 0, 0, radius), (1 + math.cos(turn), math.sin(turn), 0)])
    length = 2.0 - 2.0 * radius * math.tan(turn / 2.0) + radius * turn
    model = ada.Assembly("a") / (ada.Part("p") / ada.BeamSweep("m", curve=path, sec=section))

    stats = model.to_stp(tmp_path / "out.stp", writer=writer)

    assert stats == {"emitted": 1, "skipped": 0}
    ((solid,),) = _solids_written(tmp_path / "out.stp").values()
    volume = active_backend().volume(metre) * length
    assert active_backend().volume(solid) == pytest.approx(volume, rel=1e-6)
    _check_faces(tmp_path / "out.stp", [volume])
    revolved = "SURFACE_OF_REVOLUTION" in (tmp_path / "out.stp").read_text()
    assert revolved == (angle != 90.0 and section != "FB200x20")
