"""Files with B-splines whose knots are implied go to the pure-Python STEP reader.

adacpp's native reader takes them without an error, and gives edges without their curve and planes for surfaces.
The root census notices them in the pass it makes anyway, and the routes that prefer the native reader ask it."""

import logging
import math
import re

import pytest

import ada
from ada.cadit.step.read import native_reader
from ada.cadit.step.write import _solid_source
from ada.config import logger as ada_logger

needs_native = pytest.mark.skipif(
    not native_reader.native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable"
)

KINDS = ("BEZIER", "UNIFORM", "QUASI_UNIFORM")
#: The quarter circle from (1, 0) to (0, 1) as a rational quadratic of one span: kind -> its knots and
#: homogeneous control points, the polar form of ((1 - s^2), 2 s, 1 + s^2) at each two inner knots.
_KNOTS = {"BEZIER": (0, 0, 0, 1, 1, 1), "UNIFORM": (-2, -1, 0, 1, 2, 3), "QUASI_UNIFORM": (0, 0, 0, 1, 1, 1)}


def _poles(kind):
    t = _KNOTS[kind]
    return [(1.0 - a * b, float(a + b), 1.0 + a * b) for a, b in zip(t[1:4], t[2:5])]


def _quarter_cylinder(kind, *, explicit=False, spline="curve"):
    """A quarter of a cylinder, radius 1 and height 2 in metres. Its arcs (``spline="curve"``) or its round face
    (``"surface"``) are rational B-splines of ``kind``, their knots implied, or written out when ``explicit``."""
    out = []

    def add(body):
        out.append(f"#{len(out) + 1}={body};")
        return f"#{len(out)}"

    def vec(name, *c):
        return add(f"{name}('',({','.join(repr(float(x)) for x in c)}))")

    def placement(at, z, x):
        point, axis, ref = vec("CARTESIAN_POINT", *at), vec("DIRECTION", *z), vec("DIRECTION", *x)
        return add(f"AXIS2_PLACEMENT_3D('',{point},{axis},{ref})")

    def knots(t):
        values = sorted(set(t))
        return f"({','.join(str(t.count(v)) for v in values)})", f"({','.join(f'{v}.' for v in values)})"

    corners = {p: add(f"VERTEX_POINT('',{vec('CARTESIAN_POINT', *p)})") for p in _CORNERS}

    def straight(a, b):
        d = [q - p for p, q in zip(a, b)]
        direction = add(f"VECTOR('',{vec('DIRECTION', *(x / math.hypot(*d) for x in d))},1.)")
        line = add(f"LINE('',{vec('CARTESIAN_POINT', *a)},{direction})")
        return add(f"EDGE_CURVE('',{corners[a]},{corners[b]},{line},.T.)")

    poles = _poles(kind)
    weights = ",".join(repr(w) for _, _, w in poles)

    def arc(z):
        if spline == "curve":
            refs = ",".join([vec("CARTESIAN_POINT", x / w, y / w, z) for x, y, w in poles])
            m, k = knots(_KNOTS[kind])
            written, implied = (f"B_SPLINE_CURVE_WITH_KNOTS({m},{k},.UNSPECIFIED.)", "")
            if not explicit:
                written, implied = "", f"{kind}_CURVE()"
            curve = add(
                f"(BOUNDED_CURVE()B_SPLINE_CURVE(2,({refs}),.UNSPECIFIED.,.F.,.F.){written}CURVE()"
                f"GEOMETRIC_REPRESENTATION_ITEM(){implied}RATIONAL_B_SPLINE_CURVE(({weights}))REPRESENTATION_ITEM(''))"
            )
        else:
            curve = add(f"CIRCLE('',{placement((0, 0, z), (0, 0, 1), (1, 0, 0))},1.)")
        return add(f"EDGE_CURVE('',{corners[1, 0, z]},{corners[0, 1, z]},{curve},.T.)")

    def round_surface():
        if spline == "curve":
            return add(f"CYLINDRICAL_SURFACE('',{placement((0, 0, 0), (0, 0, 1), (1, 0, 0))},1.)")
        # degree 1 up the cylinder: a UNIFORM one has its span between its two inner knots too
        rows = ",".join(
            [f"({','.join([vec('CARTESIAN_POINT', x / w, y / w, z) for z in (0, 2)])})" for x, y, w in poles]
        )
        grid = ",".join(f"({w!r},{w!r})" for _, _, w in poles)
        (mu, ku), (mv, kv) = knots(_KNOTS[kind]), knots((-1, 0, 1, 2) if kind == "UNIFORM" else (0, 0, 1, 1))
        written, implied = f"B_SPLINE_SURFACE_WITH_KNOTS({mu},{mv},{ku},{kv},.UNSPECIFIED.)", ""
        if not explicit:
            written, implied = "", f"{kind}_SURFACE()"
        return add(
            f"(BOUNDED_SURFACE()B_SPLINE_SURFACE(2,1,({rows}),.UNSPECIFIED.,.F.,.F.,.F.){written}"
            f"GEOMETRIC_REPRESENTATION_ITEM(){implied}RATIONAL_B_SPLINE_SURFACE(({grid}))REPRESENTATION_ITEM('')"
            "SURFACE())"
        )

    def face(surface, *edges):
        loop = ",".join([add(f"ORIENTED_EDGE('',*,*,{e},.{'T' if along else 'F'}.)") for e, along in edges])
        loop = add(f"EDGE_LOOP('',({loop}))")
        bound = add(f"FACE_OUTER_BOUND('',{loop},.T.)")
        return add(f"ADVANCED_FACE('',({bound}),{surface},.T.)")

    def plane(at, z, x):
        return add(f"PLANE('',{placement(at, z, x)})")

    arcs, to_x, from_y = {}, {}, {}
    for z in (0, 2):
        arcs[z], to_x[z], from_y[z] = arc(z), straight((0, 0, z), (1, 0, z)), straight((0, 1, z), (0, 0, z))
    rise = {(x, y): straight((x, y, 0), (x, y, 2)) for x, y in ((0, 0), (1, 0), (0, 1))}
    top, bottom = plane((0, 0, 2), (0, 0, 1), (1, 0, 0)), plane((0, 0, 0), (0, 0, -1), (1, 0, 0))
    y_side, x_side = plane((0, 0, 0), (0, -1, 0), (1, 0, 0)), plane((0, 0, 0), (-1, 0, 0), (0, 1, 0))
    faces = [
        face(top, (to_x[2], True), (arcs[2], True), (from_y[2], True)),
        face(bottom, (from_y[0], False), (arcs[0], False), (to_x[0], False)),
        face(round_surface(), (arcs[0], True), (rise[0, 1], True), (arcs[2], False), (rise[1, 0], False)),
        face(y_side, (to_x[0], True), (rise[1, 0], True), (to_x[2], False), (rise[0, 0], False)),
        face(x_side, (from_y[0], True), (rise[0, 0], True), (from_y[2], False), (rise[0, 1], False)),
    ]
    shell = add(f"CLOSED_SHELL('',({','.join(faces)}))")
    solid = add(f"MANIFOLD_SOLID_BREP('solid',{shell})")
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
    return _file("\n".join(out))


_CORNERS = [(x, y, z) for z in (0, 2) for x, y in ((0, 0), (1, 0), (0, 1))]


def _file(statements):
    return (
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
        "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));\nENDSEC;\nDATA;\n"
        f"{statements}\nENDSEC;\nEND-ISO-10303-21;\n"
    )


def _write(tmp_path, text, name="in.stp"):
    path = tmp_path / name
    path.write_text(text)
    return path


def _shape_of(geometry):
    """The surfaces and the edge curves of a solid by type, and the curves' and surfaces' weights and knots."""
    seen = []
    for face in geometry.cfs_faces:
        edges = [e for bound in face.bounds for e in bound.bound.edge_list]
        for item in [face.face_surface, *(getattr(e.edge_element, "edge_geometry", None) for e in edges)]:
            detail = [getattr(item, a, None) for a in ("weights_data", "knots", "u_knots", "v_knots")]
            seen.append((type(item).__name__, detail))
    return seen


def _volume(path):
    from ada.cad import active_backend

    backend = active_backend()
    (solid,) = [s for d in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(d.shape)]
    assert backend.is_valid(solid)
    return backend.volume(solid)


@pytest.fixture
def native_reads(monkeypatch):
    """The files the native reader was started on."""
    reads = []
    real = native_reader.native_stream_read_step_blobs
    monkeypatch.setattr(native_reader, "native_stream_read_step_blobs", lambda p: reads.append(p) or real(p))
    return reads


@pytest.fixture
def infos():
    """What adapy's logger says at INFO (it does not propagate, so caplog cannot see it)."""
    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno == logging.INFO:
                records.append(record.getMessage())

    handler, level = _Collect(), ada_logger.level
    ada_logger.addHandler(handler)
    ada_logger.setLevel(logging.INFO)
    try:
        yield records
    finally:
        ada_logger.removeHandler(handler)
        ada_logger.setLevel(level)


# --------------------------------------------------------------------------- the census


def _implied(tmp_path, statements):
    return _solid_source.step_root_census(_write(tmp_path, _file(statements))).implied_knots


@pytest.mark.parametrize("entity", [f"{kind}_{what}" for kind in KINDS for what in ("CURVE", "SURFACE")])
def test_the_census_notices_each_type_simple_and_complex(tmp_path, entity):
    assert _implied(tmp_path, f"#1={entity}('',2,(#2,#3,#4),.UNSPECIFIED.,.F.,.F.);") == entity
    assert _implied(tmp_path, f"#1 = {entity} ( '',2,(#2,#3,#4),.UNSPECIFIED.,.F.,.F.);") == entity
    assert _implied(tmp_path, f"#1=(BOUNDED_CURVE(){entity}()REPRESENTATION_ITEM(''));") == entity
    assert _implied(tmp_path, f"#1 = ( REPRESENTATION_ITEM('it''s a (name;')\n{entity} ( ) );") == entity
    assert _implied(tmp_path, f"/* it's a remark */ #1=(REPRESENTATION_ITEM('a'){entity}());") == entity


@pytest.mark.parametrize(
    "statement",
    [
        "#1=PRODUCT('see #5=UNIFORM_CURVE(2) and (QUASI_UNIFORM_CURVE())','it''s; BEZIER_SURFACE()',$,(#2));",
        "#1=(REPRESENTATION_ITEM('UNIFORM_SURFACE()')B_SPLINE_SURFACE_WITH_KNOTS((3,3),(3,3),(0.,1.),(0.,1.),"
        ".QUASI_UNIFORM_KNOTS.));",
        "#1=B_SPLINE_CURVE_WITH_KNOTS('',2,(#2,#3,#4),.UNSPECIFIED.,.F.,.F.,(3,3),(0.,1.),.QUASI_UNIFORM_KNOTS.);",
        "#1=B_SPLINE_CURVE_WITH_KNOTS('',2,(#2,#3,#4),.UNSPECIFIED.,.F.,.F.,(3,3),(0.,1.),.PIECEWISE_BEZIER_KNOTS.);",
        "#1=B_SPLINE_CURVE_WITH_KNOTS('',1,(#2,#3),.UNSPECIFIED.,.F.,.F.,(1,1,1,1),(0.,1.,2.,3.),.UNIFORM_KNOTS.);",
        "#1=NOT_A_UNIFORM_CURVE('',2);",
    ],
)
def test_the_census_does_not_take_a_string_or_a_knot_type_for_one(tmp_path, statement):
    assert _implied(tmp_path, statement) is None


@pytest.mark.parametrize("shift", range(100, 260, 13))
@pytest.mark.parametrize(
    "text, found",
    [
        ("/* it's */ #1=UNIFORM_CURVE('',1);", "UNIFORM_CURVE"),
        ("#1=X('');#2=(B_SPLINE_CURVE() /* it's */ UNIFORM_CURVE());", "UNIFORM_CURVE"),
        ("/* ; #1=X('it''s') ' */ #2=(B_SPLINE_CURVE() UNIFORM_CURVE());", "UNIFORM_CURVE"),
        ("#1=X('/*');#2=UNIFORM_CURVE('',1);#3=X('*/');", "UNIFORM_CURVE"),
        ("#1=X('');/* #2=UNIFORM_CURVE('',1); */", None),
        ("#1=X('a; #2= UNIFORM_CURVE()');", None),
        ("#1=X('a',/* it's */'UNIFORM_CURVE()');", None),
    ],
)
def test_the_census_tells_a_comment_from_a_string(tmp_path, monkeypatch, text, found, shift):
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 200)
    monkeypatch.setattr(_solid_source, "_CENSUS_OVERLAP", 64)
    path = tmp_path / "in.stp"
    path.write_text("DATA;" + " " * shift + text)
    assert _solid_source.step_root_census(path).implied_knots == found


def test_the_census_notices_one_wherever_the_chunks_end(tmp_path, monkeypatch):
    """In every position against the end of a chunk, and in a statement that began one or more chunks earlier."""
    monkeypatch.setattr(_solid_source, "_CENSUS_CHUNK", 256)
    long_list = ",".join(f"#{i}" for i in range(10, 200))
    for shift in range(0, 256, 3):
        filler = "/*" + "x" * shift + "*/\n"
        real = f"#1=(B_SPLINE_CURVE(2,({'#7,' * 20}#7))REPRESENTATION_ITEM('a')UNIFORM_CURVE());"
        assert _implied(tmp_path, filler + real) == "UNIFORM_CURVE", shift
        in_string = f"#1=PRODUCT('{'x' * 60} (UNIFORM_CURVE())','',$,(#2));"
        assert _implied(tmp_path, filler + in_string) is None, shift
    assert _implied(tmp_path, f"#1=(B_SPLINE_CURVE(2,({long_list}))QUASI_UNIFORM_CURVE());") == "QUASI_UNIFORM_CURVE"


# --------------------------------------------------------------------------- the routes


@needs_native
@pytest.mark.adacpp
@pytest.mark.parametrize("spline", ["curve", "surface"])
@pytest.mark.parametrize("kind", KINDS)
def test_auto_reads_it_as_its_twin_with_explicit_knots(tmp_path, native_reads, infos, kind, spline):
    implied = _write(tmp_path, _quarter_cylinder(kind, spline=spline))
    twin = _write(tmp_path, _quarter_cylinder(kind, explicit=True, spline=spline), "twin.stp")

    (solid,) = ada.iter_from_step(implied)

    assert native_reads == []
    (line,) = [i for i in infos if "native STEP reader does not read" in i]
    assert f"B-splines whose knots are implied ({kind}_{spline.upper()})" in line and "pure-Python reader" in line
    (want,) = ada.iter_from_step(twin, reader="stream")
    shape = _shape_of(solid.geometry)
    assert shape == _shape_of(want.geometry)
    name = "RationalBSplineCurveWithKnots" if spline == "curve" else "RationalBSplineSurfaceWithKnots"
    assert sum(kind_ == name for kind_, _ in shape) == (4 if spline == "curve" else 1)

    list(ada.iter_from_step(twin))
    assert native_reads == [twin]  # explicit knots: the native reader, as before


@needs_native
@pytest.mark.adacpp
@pytest.mark.parametrize("spline", ["curve", "surface"])
@pytest.mark.parametrize("kind", KINDS)
def test_the_default_step_to_step_route_keeps_it(tmp_path, kind, spline):
    from ada.comms.rest.converters.step_stream import _via_step_stream_to_step

    out = _via_step_stream_to_step(_write(tmp_path, _quarter_cylinder(kind, spline=spline)), lambda *a, **k: None)
    try:
        text = re.sub(r"\s", "", out.read_text())
        assert text.count(f"RATIONAL_B_SPLINE_{spline.upper()}(") == (2 if spline == "curve" else 1)
        assert _volume(out) == pytest.approx(math.pi / 2.0, rel=1e-6)
    finally:
        out.unlink()


@needs_native
@pytest.mark.adacpp
@pytest.mark.parametrize("reader", ["auto", "kernel_free"])
def test_from_step_reads_it_with_the_python_reader(tmp_path, native_reads, reader):
    (shape,) = ada.from_step(_write(tmp_path, _quarter_cylinder("BEZIER")), reader=reader).get_all_physical_objects()
    assert native_reads == []
    assert [k for k, _ in _shape_of(shape.geom.geometry)].count("RationalBSplineCurveWithKnots") == 4

    ada.from_step(_write(tmp_path, _quarter_cylinder("BEZIER", explicit=True)), reader=reader)
    assert len(native_reads) == 1


@needs_native
@pytest.mark.adacpp
def test_the_python_ifc_writer_keeps_it(tmp_path):
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    out = tmp_path / "out.ifc"
    stats = stream_step_to_ifc(_write(tmp_path, _quarter_cylinder("BEZIER")), out)

    assert (stats["emitted"], stats["skipped"]) == (1, 0)
    assert out.read_text().upper().count("IFCRATIONALBSPLINECURVEWITHKNOTS(") == 2
