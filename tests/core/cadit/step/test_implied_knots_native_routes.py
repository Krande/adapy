"""The routes that are native from end to end refuse a file with implied B-spline knots, and the converters fall
back to the pure-Python reader; what that reader has no form for is said, and a boolean is one solid to it."""

import logging
import math
import pathlib

import numpy as np
import pytest

import ada
from ada.cadit.step.native_step_to_glb import (
    NativeStepKnotsUnsupported,
    native_step_to_glb,
)
from ada.cadit.step.read import native_reader, stream_reader
from ada.cadit.step.write import _solid_source
from ada.comms.rest.converters import ada_export, engine_record, step_stream
from ada.config import logger as ada_logger
from ada.fem.formats import conversion_report
from ada.geom.booleans import BooleanResult

from .test_implied_knots_route import KINDS, _file, _quarter_cylinder
from .test_implied_knots_route import _volume as _volume_in
from .test_implied_knots_route import _write

pytestmark = [
    pytest.mark.adacpp,
    pytest.mark.skipif(not native_reader.native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable"),
]

_FRAME = (
    "#5000=CARTESIAN_POINT('',(5.,0.,0.));\n#5001=CARTESIAN_POINT('',(5.,0.,3.));\n#5002=DIRECTION('',(0.,0.,1.));\n"
    "#5003=DIRECTION('',(1.,0.,0.));\n#5004=AXIS2_PLACEMENT_3D('',#5000,#5002,#5003);\n"
)
_ROD = _FRAME + "#5010=POLYLINE('',(#5000,#5001));\n#5011=SWEPT_DISK_SOLID('rod',#5010,0.1,$,$,$);\n"


def _square(first, at):
    points = [(at, at), (at + 2, at), (at + 2, at + 2), (at, at + 2)]
    text = "".join(f"#{first + i}=CARTESIAN_POINT('',({x}.,{y}.));\n" for i, (x, y) in enumerate(points))
    refs = ",".join(f"#{first + i}" for i in (0, 1, 2, 3, 0))
    return text + (
        f"#{first + 4}=POLYLINE('',({refs}));\n#{first + 5}=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#{first + 4});\n"
        f"#{first + 6}=EXTRUDED_AREA_SOLID('block {first}',#{first + 5},#5004,#5002,1.);\n"
    )


#: Two blocks of 2 x 2 x 1 that share a corner of 1 x 1 x 1.
_BLOCKS = _FRAME + _square(5020, 0) + _square(5030, 1)
_BOOLEANS = {
    "difference": (_BLOCKS + "#5040=BOOLEAN_RESULT('it''s one',.DIFFERENCE.,#5026,#5036);\n", 3.0),
    "nested": (
        _BLOCKS + "#5040=BOOLEAN_RESULT('in',.DIFFERENCE.,#5026,#5036);\n"
        "#5041=BOOLEAN_RESULT('it''s one',.UNION.,#5040,#5036);\n",
        7.0,
    ),
}


def _with(text, statements):
    return text.replace("ENDSEC;\nEND-ISO", statements + "ENDSEC;\nEND-ISO")


def _silent(*_a, **_k):
    pass


@pytest.fixture
def warnings():
    records = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                records.append(record.getMessage())

    handler = _Collect()
    ada_logger.addHandler(handler)
    try:
        yield records
    finally:
        ada_logger.removeHandler(handler)


def _cap_areas(path):
    """The areas of the mesh at the two ends of the quarter cylinder, whichever axis the file has up."""
    import trimesh

    mesh = trimesh.load(path, force="mesh")
    up = int(np.argmax(mesh.extents))
    heights = mesh.triangles[:, :, up]
    ends = mesh.bounds[:, up]
    return [mesh.area_faces[np.all(np.abs(heights - end) < 1e-6, axis=1)].sum() for end in ends]


def _to_glb(src, **options):
    return ada_export._via_ada(src, ".stp", "glb", _silent, **options)


ROUTES = {
    "glb": _to_glb,
    "stl": lambda src: step_stream._via_step_stream_to_mesh(src, ".stp", ".stl", _silent),
    "obj": lambda src: step_stream._via_step_stream_to_mesh(src, ".stp", ".obj", _silent),
    "ifc": lambda src: step_stream._via_step_stream_to_ifc(src, _silent),
}


# --------------------------------------------------------------------------- the refusal


@pytest.mark.parametrize("target", ROUTES)
def test_the_default_route_falls_back_and_keeps_the_curves(tmp_path, capfd, target):
    out = pathlib.Path(ROUTES[target](_write(tmp_path, _quarter_cylinder("BEZIER"))))
    try:
        log = capfd.readouterr().err
        record = engine_record.parse(log)
        assert len(record["fallbacks"]) == 1, log  # the log says why another reader was tried
        (fallback,) = record["fallbacks"]
        assert fallback["from"].startswith("adacpp:native")
        assert "NativeStepKnotsUnsupported" in fallback["reason"] and "BEZIER_CURVE" in fallback["reason"]
        assert not record["engine"].startswith("adacpp:native")
        if target == "ifc":
            assert out.read_text().upper().count("IFCRATIONALBSPLINECURVEWITHKNOTS(") == 2
        else:
            # not the volume: flat caps hide in it
            assert _cap_areas(out) == pytest.approx([math.pi / 4.0] * 2, rel=0.02)
    finally:
        out.unlink()


@pytest.mark.parametrize("target", ROUTES)
def test_explicit_knots_still_take_the_native_route(tmp_path, capfd, target):
    out = pathlib.Path(ROUTES[target](_write(tmp_path, _quarter_cylinder("BEZIER", explicit=True))))
    out.unlink()
    record = engine_record.parse(capfd.readouterr().err)
    assert record["engine"].startswith("adacpp:native") and not record.get("fallbacks")


@pytest.mark.parametrize("spline", ["curve", "surface"])
@pytest.mark.parametrize("kind", KINDS)
def test_step_to_step_keeps_the_volume(tmp_path, kind, spline):
    """adacpp makes valid solids of them that are 12 to 15 % too small, and counts them as written."""
    out = step_stream._via_step_stream_to_step(_write(tmp_path, _quarter_cylinder(kind, spline=spline)), _silent)
    try:
        assert _volume_in(out) == pytest.approx(math.pi / 2.0, rel=1e-6)
    finally:
        out.unlink()


@pytest.mark.parametrize("spline", ["curve", "surface"])
def test_the_native_step_writer_is_not_started_on_them(tmp_path, monkeypatch, spline):
    import adacpp

    from ada.cadit.step import native_step_to_step as route

    started = []
    monkeypatch.setattr(route, "native_step_to_step_fault", lambda: None)
    monkeypatch.setattr(adacpp.cad, "stream_step_to_step", lambda *a, **k: started.append(a))
    with pytest.raises(NativeStepKnotsUnsupported, match=f"UNIFORM_{spline.upper()}"):
        route.native_step_to_step(_write(tmp_path, _quarter_cylinder("UNIFORM", spline=spline)), tmp_path / "out.stp")
    assert not started and not (tmp_path / "out.stp").exists()


def test_strict_tessellation_fails_and_says_why(tmp_path):
    src = _write(tmp_path, _quarter_cylinder("UNIFORM", spline="surface"))
    with pytest.raises(
        NativeStepKnotsUnsupported, match=r"UNIFORM_SURFACE.*straight edges and planes.*nothing as left"
    ):
        _to_glb(src, strict_tess=True)


def test_a_refused_file_is_scanned_once(tmp_path, monkeypatch):
    scans = []
    real = _solid_source.step_root_census
    monkeypatch.setattr(_solid_source, "step_root_census", lambda path: scans.append(path) or real(path))
    src = _write(tmp_path, _quarter_cylinder("BEZIER"))
    for route in ROUTES.values():
        pathlib.Path(route(src)).unlink()
    assert scans == [src]

    src.write_text(_quarter_cylinder("BEZIER", explicit=True))  # another file under the same name
    native_step_to_glb(src, tmp_path / "out.glb")
    assert len(scans) == 2


# --------------------------------------------------------------------------- what the Python reader leaves out


@pytest.mark.parametrize("route", [*ROUTES, "step", "iter_from_step", "from_step"])
def test_a_swept_disk_left_out_is_said(tmp_path, warnings, route):
    src = _write(tmp_path, _with(_quarter_cylinder("BEZIER"), _ROD))
    with conversion_report.collect() as report:
        if route == "iter_from_step":
            assert [g.id for g in ada.iter_from_step(src)] == ["solid"]
        elif route == "from_step":
            assert len(list(ada.from_step(src).get_all_physical_objects())) == 1
        elif route == "step":
            step_stream._via_step_stream_to_step(src, _silent).unlink()
        else:
            pathlib.Path(ROUTES[route](src)).unlink()

    (line,) = [w for w in warnings if "pure-Python STEP reader leaves out" in w]
    assert "1 of the roots" in line and "1 SWEPT_DISK_SOLID" in line
    (finding,) = [f for f in report.findings if f.stage == "python step reader"]
    assert (finding.keyword, finding.count) == ("SWEPT_DISK_SOLID", 1)


def test_the_glb_stats_count_the_swept_disk(tmp_path):
    from ada.cadit.step.stream_to_glb import stream_step_to_glb

    stats = stream_step_to_glb(_write(tmp_path, _with(_quarter_cylinder("BEZIER"), _ROD)), tmp_path / "out.glb")
    assert (stats["meshed"], stats["total"], stats["skipped"]) == (1, 2, 1)
    assert stats["reasons"] == {"not read:SWEPT_DISK_SOLID": 1}


# --------------------------------------------------------------------------- booleans


def _volume(geometry):
    from ada.cad import active_backend
    from ada.cadit.step.write.cut_solids import built_solid

    backend = active_backend()
    return backend.volume(built_solid(geometry, backend))


def _tree(geometry):
    if isinstance(geometry, BooleanResult):
        return geometry.operator, _tree(geometry.first_operand), _tree(geometry.second_operand)
    return type(geometry).__name__


@pytest.mark.parametrize("name", _BOOLEANS)
def test_a_boolean_beside_implied_knots_is_the_one_the_native_reader_gives(tmp_path, warnings, name):
    statements, volume = _BOOLEANS[name]
    (want,) = native_reader.native_stream_read_step(_write(tmp_path, _file(statements), "alone.stp"))

    solids = {g.id: g for g in ada.iter_from_step(_write(tmp_path, _with(_quarter_cylinder("BEZIER"), statements)))}

    assert set(solids) == {"solid", want.id}  # the operands are no solids of their own
    got = solids[want.id].geometry
    assert _tree(got) == _tree(want.geometry)
    assert _volume(got) == pytest.approx(volume) == _volume(want.geometry)
    assert warnings == []


@pytest.mark.parametrize("csg", [False, True])
@pytest.mark.parametrize("mode", ["single pass", "in memory", "by offsets"])
def test_every_way_of_reading_leaves_the_operands_out(tmp_path, mode, csg):
    statements = _BOOLEANS["nested"][0] + ("#5050=CSG_SOLID('tree',#5041);\n" if csg else "")
    path = _write(tmp_path, _file(statements))
    if mode == "single pass":
        solids = list(stream_reader.stream_read_step(path))
    else:
        solids = list(stream_reader._read_two_pass(path, low_memory=mode == "by offsets"))
    (solid,) = solids
    assert solid.id == ("tree" if csg else "it's one")
    assert _volume(solid.geometry) == pytest.approx(7.0)


def test_a_b_rep_can_be_an_operand(tmp_path):
    text = _quarter_cylinder("BEZIER")
    brep = next(line for line in text.splitlines() if "=MANIFOLD_SOLID_BREP(" in line).split("=")[0]
    far_block = _FRAME + _square(5020, 0)
    path = _write(tmp_path, _with(text, far_block + f"#5040=BOOLEAN_RESULT('both',.UNION.,{brep},#5026);\n"))
    (solid,) = ada.iter_from_step(path)
    assert solid.id == "both"
    assert _volume(solid.geometry) == pytest.approx(4.0 + math.pi / 2.0, rel=1e-6)
