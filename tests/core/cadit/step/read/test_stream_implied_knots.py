"""B-splines whose knots are implied by their type, written as complex instances (the only form a rational one has).

The control points come from the polar form of the quarter circle ``(1 - s^2, 2 s) / (1 + s^2)``: a control point is
the polar form at the ``degree`` knots after its first one. So the same circle, at the same parameters, has exact
control points for each of the knot sequences, and a wrong sequence, a shifted one included, gives other points."""

from __future__ import annotations

import math

import numpy as np
import pytest

from ada.cadit.step.read import stream_reader as sr
from ada.geom.curves import BSplineCurveWithKnots, RationalBSplineCurveWithKnots
from ada.geom.surfaces import BSplineSurfaceWithKnots, RationalBSplineSurfaceWithKnots

# Degree 2 over two spans (parameters 0 to 2), and over one (0 to 1): the knots of ISO 10303-42, each repeated.
TWO_SPANS = {
    "BEZIER": [0, 0, 0, 1, 1, 2, 2, 2],
    "UNIFORM": [-2, -1, 0, 1, 2, 3, 4],
    "QUASI_UNIFORM": [0, 0, 0, 1, 2, 2, 2],
}
ONE_SPAN = {
    "BEZIER": [0, 0, 0, 1, 1, 1],
    "UNIFORM": [-2, -1, 0, 1, 2, 3],
    "QUASI_UNIFORM": [0, 0, 0, 1, 1, 1],
}
KINDS = list(TWO_SPANS)


def _circle(s):
    return np.array([1.0 - s * s, 2.0 * s]) / (1.0 + s * s)


def _poles(knots, spans):
    """Homogeneous ``(x w, y w, w)`` control points of the quarter circle, ``s`` = parameter / spans."""
    pairs = [(knots[i + 1] / spans, knots[i + 2] / spans) for i in range(len(knots) - 3)]
    return [(1.0 - a * b, a + b, 1.0 + a * b) for a, b in pairs]


def _expanded(knots, mults):
    return [k for k, m in zip(knots, mults) for _ in range(m)]


def _basis(i, d, t, u):
    """Cox-de Boor, by the book."""
    if d == 0:
        return 1.0 if t[i] <= u < t[i + 1] else 0.0
    left = (u - t[i]) / (t[i + d] - t[i]) * _basis(i, d - 1, t, u) if t[i + d] > t[i] else 0.0
    right = t[i + d + 1] - t[i + 1]
    return left + ((t[i + d + 1] - u) / right * _basis(i + 1, d - 1, t, u) if right > 0 else 0.0)


def _read(text, ref):
    """The entity ``#ref`` of the statements in ``text``, as the reader builds it."""
    records = [sr._parse_statement(stmt.strip()) for stmt in text.split(";") if stmt.strip()]
    return sr._Resolver({i: sr._Rec(kind, args) for i, kind, args in records}).resolve(ref)


def _points(points, first=10):
    text = "".join(f"#{first + i}=CARTESIAN_POINT('',({x!r},{y!r},{z!r}));\n" for i, (x, y, z) in enumerate(points))
    return text, [f"#{first + i}" for i in range(len(points))]


def _curve_text(kind, points, weights=None, degree=2):
    text, refs = _points(points)
    rational = f"RATIONAL_B_SPLINE_CURVE(({','.join(map(repr, weights))}))" if weights else ""
    return text + (
        f"#1=(BOUNDED_CURVE()B_SPLINE_CURVE({degree},({','.join(refs)}),.UNSPECIFIED.,.F.,.F.)CURVE()"
        f"GEOMETRIC_REPRESENTATION_ITEM(){kind}_CURVE(){rational}REPRESENTATION_ITEM(''));\n"
    )


def _surface_text(kind, rows, weights=None):
    text, refs = _points([p for row in rows for p in row])
    n = len(rows[0])
    grid = ",".join(f"({','.join(refs[i : i + n])})" for i in range(0, len(refs), n))
    rational = ""
    if weights:
        rational = "RATIONAL_B_SPLINE_SURFACE((" + ",".join(f"({','.join(map(repr, w))})" for w in weights) + "))"
    return text + (
        f"#1=(BOUNDED_SURFACE()B_SPLINE_SURFACE(2,2,({grid}),.UNSPECIFIED.,.F.,.F.,.F.)"
        f"GEOMETRIC_REPRESENTATION_ITEM(){kind}_SURFACE(){rational}REPRESENTATION_ITEM('')SURFACE());\n"
    )


@pytest.mark.parametrize("kind", KINDS)
def test_a_rational_curve_is_the_circle_it_states(kind):
    poles = _poles(TWO_SPANS[kind], 2)

    curve = _read(_curve_text(kind, [(x / w, y / w, 0.0) for x, y, w in poles], [w for _, _, w in poles]), 1)

    assert type(curve) is RationalBSplineCurveWithKnots
    assert _expanded(curve.knots, curve.knot_multiplicities) == TWO_SPANS[kind]
    assert curve.weights_data == [w for _, _, w in poles]
    at = np.linspace(0.0, 2.0, 21)
    points = curve.points_at(at)
    np.testing.assert_allclose(points[:, :2], [_circle(u / 2.0) for u in at], rtol=0, atol=1e-12)
    np.testing.assert_allclose(np.linalg.norm(points, axis=1), 1.0, rtol=0, atol=1e-12)


@pytest.mark.parametrize("kind", KINDS)
def test_a_rational_surface_is_the_sphere_it_states(kind):
    """An eighth of a sphere, with two spans one way and one the other, so that the two cannot be mixed up."""
    around, up = _poles(TWO_SPANS[kind], 2), _poles(ONE_SPAN[kind], 1)
    rows = [[(x * c / (w * v), y * c / (w * v), s / v) for c, s, v in up] for x, y, w in around]
    weights = [[w * v for _, _, v in up] for _, _, w in around]

    surface = _read(_surface_text(kind, rows, weights), 1)

    assert type(surface) is RationalBSplineSurfaceWithKnots
    tu = _expanded(surface.u_knots, surface.u_multiplicities)
    tv = _expanded(surface.v_knots, surface.v_multiplicities)
    assert (tu, tv) == (TWO_SPANS[kind], ONE_SPAN[kind])
    poles = np.array(surface.control_points_list, dtype=float)
    w = np.array(surface.weights_data)
    for u in (0.0, 0.3, 1.0, 1.7):
        for v in (0.0, 0.25, 0.9):
            nu = [_basis(i, 2, tu, u) for i in range(len(rows))]
            nv = [_basis(j, 2, tv, v) for j in range(len(up))]
            point = np.einsum("i,j,ij,ijk->k", nu, nv, w, poles) / np.einsum("i,j,ij->", nu, nv, w)
            (x, y), (c, s) = _circle(u / 2.0), _circle(v)
            np.testing.assert_allclose(point, (x * c, y * c, s), rtol=0, atol=1e-12)


@pytest.mark.parametrize("kind", KINDS)
def test_without_weights_a_complex_instance_equals_the_simple_one(kind):
    points = [(float(i), float(i * i), 0.0) for i in range(5)]
    text, refs = _points(points)
    simple = f"#1={kind}_CURVE('',2,({','.join(refs)}),.UNSPECIFIED.,.F.,.F.);\n"
    curve = _read(_curve_text(kind, points), 1)
    assert type(curve) is BSplineCurveWithKnots
    assert curve == _read(text + simple, 1)

    rows = [[(float(i), float(j), float(i * j)) for j in range(3)] for i in range(5)]
    text, refs = _points([p for row in rows for p in row])
    grid = ",".join(f"({','.join(refs[i : i + 3])})" for i in range(0, 15, 3))
    simple = f"#1={kind}_SURFACE('',2,2,({grid}),.UNSPECIFIED.,.F.,.F.,.F.);\n"
    surface = _read(_surface_text(kind, rows), 1)
    assert type(surface) is BSplineSurfaceWithKnots
    assert surface == _read(text + simple, 1)


@pytest.mark.parametrize(
    ("kind", "n", "degree"), [("BEZIER", 4, 2), ("BEZIER", 2, 2), ("UNIFORM", 2, 2), ("QUASI_UNIFORM", 2, 2)]
)
def test_a_count_of_control_points_no_knots_fit_is_refused(kind, n, degree):
    text = _curve_text(kind, [(float(i), 0.0, 0.0) for i in range(n)], [1.0] * n, degree)
    with pytest.raises(sr.StepStreamUnsupported, match=f"^{kind}_CURVE .*degree {degree} with {n} control points"):
        _read(text, 1)


def test_a_complex_instance_without_a_known_knot_type_is_refused_with_its_types():
    text = _curve_text("OTHER", [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0), (2.0, 0.0, 0.0)], [1.0, 0.7, 1.0])
    with pytest.raises(sr.StepStreamUnsupported, match="complex entity .*'OTHER_CURVE'.*'RATIONAL_B_SPLINE_CURVE'"):
        _read(text, 1)


def _quarter_cylinder_step(kind):
    """A quarter of a cylinder, radius 1 and height 2 in metres, its two arcs rational curves of ``kind``."""
    out = []

    def add(body):
        out.append(f"#{len(out) + 1}={body};")
        return f"#{len(out)}"

    def point(*p):
        return add(f"CARTESIAN_POINT('',({','.join(repr(float(c)) for c in p)}))")

    def direction(*d):
        return add(f"DIRECTION('',({','.join(repr(float(c)) for c in d)}))")

    def placement(at, z, x):
        return add(f"AXIS2_PLACEMENT_3D('',{point(*at)},{direction(*z)},{direction(*x)})")

    corners = {
        (x, y, z): add(f"VERTEX_POINT('',{point(x, y, z)})") for z in (0, 2) for x, y in ((0, 0), (1, 0), (0, 1))
    }

    def straight(a, b):
        d = np.subtract(b, a) / np.linalg.norm(np.subtract(b, a))
        line = add(f"LINE('',{point(*a)},{add(f'VECTOR({chr(39) * 2},{direction(*d)},1.)')})")
        return add(f"EDGE_CURVE('',{corners[a]},{corners[b]},{line},.T.)")

    def arc(z):
        poles = _poles(TWO_SPANS[kind], 2)
        refs = ",".join([point(x / w, y / w, z) for x, y, w in poles])
        curve = add(
            f"(BOUNDED_CURVE()B_SPLINE_CURVE(2,({refs}),.UNSPECIFIED.,.F.,.F.)CURVE()GEOMETRIC_REPRESENTATION_ITEM()"
            f"{kind}_CURVE()RATIONAL_B_SPLINE_CURVE(({','.join(repr(w) for _, _, w in poles)}))REPRESENTATION_ITEM(''))"
        )
        return add(f"EDGE_CURVE('',{corners[1, 0, z]},{corners[0, 1, z]},{curve},.T.)")

    def face(surface, *edges):
        loop = ",".join([add(f"ORIENTED_EDGE('',*,*,{e},.{'T' if along else 'F'}.)") for e, along in edges])
        bound = add(f"FACE_OUTER_BOUND('',{add(f'EDGE_LOOP({chr(39) * 2},({loop}))')},.T.)")
        return add(f"ADVANCED_FACE('',({bound}),{surface},.T.)")

    def plane(at, z, x):
        return add(f"PLANE('',{placement(at, z, x)})")

    arcs, to_x, from_y = {}, {}, {}
    for z in (0, 2):
        arcs[z], to_x[z], from_y[z] = arc(z), straight((0, 0, z), (1, 0, z)), straight((0, 1, z), (0, 0, z))
    rise = {(x, y): straight((x, y, 0), (x, y, 2)) for x, y in ((0, 0), (1, 0), (0, 1))}
    cylinder = add(f"CYLINDRICAL_SURFACE('',{placement((0, 0, 0), (0, 0, 1), (1, 0, 0))},1.)")
    y_side, x_side = plane((0, 0, 0), (0, -1, 0), (1, 0, 0)), plane((0, 0, 0), (-1, 0, 0), (0, 1, 0))
    faces = [
        face(plane((0, 0, 2), (0, 0, 1), (1, 0, 0)), (to_x[2], True), (arcs[2], True), (from_y[2], True)),
        face(plane((0, 0, 0), (0, 0, -1), (1, 0, 0)), (from_y[0], False), (arcs[0], False), (to_x[0], False)),
        face(cylinder, (arcs[0], True), (rise[0, 1], True), (arcs[2], False), (rise[1, 0], False)),
        face(y_side, (to_x[0], True), (rise[1, 0], True), (to_x[2], False), (rise[0, 0], False)),
        face(x_side, (from_y[0], True), (rise[0, 0], True), (from_y[2], False), (rise[0, 1], False)),
    ]
    solid = add(f"MANIFOLD_SOLID_BREP('solid',{add(f'CLOSED_SHELL({chr(39) * 2},({chr(44).join(faces)}))')})")
    units = [
        add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.))"),
        add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))"),
        add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())"),
    ]
    context = add(
        f"(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT(({','.join(units)}))"
        "REPRESENTATION_CONTEXT('','3D'))"
    )
    add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('solid',({solid}),{context})")
    return (
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
        "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));\nENDSEC;\nDATA;\n"
        + "\n".join(out)
        + "\nENDSEC;\nEND-ISO-10303-21;\n"
    )


@pytest.mark.adacpp
@pytest.mark.parametrize("kind", KINDS)
def test_a_solid_with_such_edges_goes_through_step_to_step(tmp_path, monkeypatch, kind):
    from ada.cad import active_backend
    from ada.cadit.step.write import _solid_source
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    # The Python reader is what is tested, whatever the installed adacpp makes of the file.
    monkeypatch.setattr(_solid_source, "native_available", lambda: False)
    (tmp_path / "in.stp").write_text(_quarter_cylinder_step(kind))

    stats = stream_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")

    assert (stats["emitted"], stats["skipped"]) == (1, 0)
    written = (tmp_path / "out.stp").read_text()
    assert written.count("RATIONAL_B_SPLINE_CURVE(") == 2
    backend = active_backend()
    shapes = backend.read_step_shapes((tmp_path / "out.stp").read_bytes(), "M")
    (solid,) = [s for d in shapes for s in backend.solids(d.shape)]
    assert backend.is_valid(solid)
    assert backend.volume(solid) == pytest.approx(math.pi / 2.0, rel=1e-6)
