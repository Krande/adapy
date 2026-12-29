"""STEP to STEP keeps every solid: each file is read back by the CAD kernel, and the number and the volume of its
solids held against the source file's and against closed forms."""

from __future__ import annotations

import math
import re

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.cad import active_backend
from ada.cadit.step import _native_audit
from ada.cadit.step.write.stream_step_to_step import stream_step_to_step
from ada.config import logger
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point

pytestmark = pytest.mark.adacpp

BALL = 4.0 / 3.0 * math.pi


def _shape(name, solid, **more):
    return ada.Shape(name, Geometry(name, solid, **more))


def _disk(r, at=0.0):
    return cu.Circle(Axis2Placement3D(Point(at, 0, 0)), r)


def _area(outer, *inner):
    return su.ArbitraryProfileDef(su.ProfileType.AREA, outer, list(inner))


def _cut(name, x, cutter):
    box = ada.PrimBox(name, (x, 0, 0), (x + 1, 1, 1))
    box.add_boolean(cutter)
    return box


def _bend():
    s = math.sqrt(0.5)
    first, last = cu.Edge(Point(0, 0, 0), Point(1, 0, 0)), cu.Edge(Point(2, 1, 0), Point(2, 2, 0))
    return cu.IndexedPolyCurve([first, cu.ArcLine(Point(1, 0, 0), Point(1 + s, 1 - s, 0), Point(2, 1, 0)), last])


def _objects():
    """name -> (object, volumes of the solids it stands for)"""
    axis = Axis1Placement(Point(0, 0, 0), Direction(0, 1, 0))
    moved = np.eye(4)
    moved[:3, 3] = (5.0, 7.0, 0.0)
    tube = _area(_disk(0.2, 1.0), _disk(0.1, 1.0))
    bend = 2.0 + math.pi / 2.0
    return {
        "box": (ada.PrimBox("box", (0, 0, 0), (1, 1, 1)), [1.0]),
        "cylinder": (ada.PrimCyl("cylinder", (12, 0, 0), (12, 0, 1), 0.3), [math.pi * 0.09]),
        "cone": (ada.PrimCone("cone", (10, 0, 0), (10, 0, 1), 0.3), [math.pi * 0.03]),
        "ball": (ada.PrimSphere("ball", (8, 0, 0), 0.4), [BALL * 0.064]),
        "drilled": (_cut("drilled", 3, ada.PrimCyl("d", (3.5, 0.5, -1), (3.5, 0.5, 2), 0.2)), [1.0 - math.pi * 0.04]),
        "round_cavity": (_cut("round_cavity", 20, ada.PrimSphere("v", (20.5, 0.5, 0.5), 0.2)), [1.0 - BALL * 0.008]),
        "cavity": (_cut("cavity", 30, ada.PrimBox("w", (30.2, 0.2, 0.2), (30.5, 0.5, 0.5))), [0.973]),
        "hollow_ring": (
            _shape("hollow_ring", so.RevolvedAreaSolid(tube, Axis2Placement3D(), axis, 360.0)),
            [2.0 * math.pi * math.pi * 0.03],
        ),
        "pipe": (_shape("pipe", so.SweptDiskSolid(_bend(), 0.1, 0.08)), [math.pi * 0.0036 * bend]),
        "twice": (
            _shape("twice", so.SweptDiskSolid(_bend(), 0.1), transforms=[np.eye(4), moved]),
            [math.pi * 0.01 * bend] * 2,
        ),
    }


NAMES = list(_objects())


def _volumes(path):
    backend = active_backend()
    solids = [s for d in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(d.shape)]
    assert all(backend.is_valid(s) for s in solids)
    return sorted(backend.volume(s) for s in solids)


def _source(path, *names, writer="occ"):
    objects = _objects()
    (ada.Assembly("a") / (ada.Part("p") / [objects[n][0] for n in names])).to_stp(path, writer=writer)
    want = sorted(v for n in names for v in objects[n][1])
    assert _volumes(path) == pytest.approx(want, rel=1e-6)
    return want


@pytest.mark.parametrize("name", NAMES)
def test_a_solid_is_the_same_after_step_to_step(tmp_path, name):
    want = _source(tmp_path / "in.stp", name)

    stats = stream_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")

    assert (stats["skipped"], stats["instances"]) == (0, len(want))
    assert _volumes(tmp_path / "out.stp") == pytest.approx(want, rel=1e-6)


@pytest.mark.parametrize("writer", ["occ", "stream"])
def test_the_converter_keeps_every_solid(tmp_path, writer):
    """Whichever writer it takes: the installed adacpp's own only when that one passes this too."""
    from ada.comms.rest.converters.step_stream import _via_step_stream_to_step

    # The kernel-free writer leaves cut solids with a closed cavity out, and says so.
    names = [n for n in NAMES if writer == "occ" or "cavity" not in n]
    want = _source(tmp_path / "in.stp", *names, writer=writer)
    out = _via_step_stream_to_step(tmp_path / "in.stp", lambda *a, **k: None)
    try:
        assert _volumes(out) == pytest.approx(want, rel=1e-6)
    finally:
        out.unlink()


@pytest.mark.parametrize(
    ("unit", "metres", "declared"),
    [
        ("SI_UNIT(.MILLI.,.METRE.)", 1e-3, ".MILLI.,.METRE."),
        ("SI_UNIT(.CENTI.,.METRE.)", 1e-2, ".CENTI.,.METRE."),
    ],
)
def test_the_unit_of_the_source_is_kept(tmp_path, unit, metres, declared):
    _source(tmp_path / "m.stp", "box", "ball", "twice", writer="stream")
    text = (tmp_path / "m.stp").read_text()
    text, n = re.subn(r"SI_UNIT\(\$,\.METRE\.\)", unit, text)
    assert n == 1
    (tmp_path / "in.stp").write_text(text)
    want = sorted(v * metres**3 for name in ("box", "ball", "twice") for v in _objects()[name][1])
    assert _volumes(tmp_path / "in.stp") == pytest.approx(want, rel=1e-6)

    stream_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")

    assert declared in (tmp_path / "out.stp").read_text()
    assert _volumes(tmp_path / "out.stp") == pytest.approx(want, rel=1e-6)


def test_a_file_in_inches_is_written_in_metres(tmp_path):
    _source(tmp_path / "m.stp", "box", "twice", writer="stream")
    text = (tmp_path / "m.stp").read_text()
    line = re.search(r"#(\d+)=\(LENGTH_UNIT\(\)NAMED_UNIT\(\*\)SI_UNIT\(\$,\.METRE\.\)\);", text)
    inch = (
        f"#900001=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n"
        "#900002=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.0254),#900001);\n"
        "#900003=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n"
        f"#{line.group(1)}=(CONVERSION_BASED_UNIT('INCH',#900002)LENGTH_UNIT()NAMED_UNIT(#900003));"
    )
    (tmp_path / "in.stp").write_text(text.replace(line.group(0), inch))
    want = sorted(v * 0.0254**3 for name in ("box", "twice") for v in _objects()[name][1])
    assert _volumes(tmp_path / "in.stp") == pytest.approx(want, rel=1e-6)

    stream_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")

    assert _volumes(tmp_path / "out.stp") == pytest.approx(want, rel=1e-6)


def test_solids_in_ifc_s_form_are_written_as_b_reps(tmp_path):
    """Files that state an extrusion as IFC does exist: a CAD kernel finds nothing in one, the readers here do."""
    path = tmp_path / "in.stp"
    path.write_text(
        "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
        "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));\nENDSEC;\nDATA;\n"
        "#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n#2=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.));\n"
        "#3=(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT());\n"
        "#4=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#1,#2,#3))REPRESENTATION_CONTEXT('','3D'));\n"
        "#5=CARTESIAN_POINT('',(0.,0.,0.));\n#6=DIRECTION('',(0.,0.,1.));\n#7=DIRECTION('',(1.,0.,0.));\n"
        "#8=AXIS2_PLACEMENT_3D('',#5,#6,#7);\n"
        "#10=CARTESIAN_POINT('',(0.,0.));\n#11=CARTESIAN_POINT('',(2.,0.));\n#12=CARTESIAN_POINT('',(2.,1.));\n"
        "#13=CARTESIAN_POINT('',(0.,1.));\n#14=POLYLINE('',(#10,#11,#12,#13,#10));\n"
        "#15=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#14);\n#16=EXTRUDED_AREA_SOLID('solid',#15,#8,#6,3.);\n"
        "#17=SHAPE_REPRESENTATION('solid',(#8,#16),#4);\nENDSEC;\nEND-ISO-10303-21;\n"
    )

    stats = stream_step_to_step(path, tmp_path / "out.stp")

    assert stats["skipped"] == 0
    assert _volumes(tmp_path / "out.stp") == pytest.approx([6.0], rel=1e-9)
    assert _native_audit.ifc_entity_in_step(tmp_path / "out.stp") is None


@pytest.mark.parametrize("name", ["round_cavity", "cavity", "hollow_ring"])
def test_the_faces_of_a_cavity_face_into_it(tmp_path, name):
    """A kernel puts a cavity right whichever way it faces, other readers do not."""
    from ada.cadit.step.write.solid_shells import _signed_volume, solids_of
    from ada.factories import iter_from_step

    _source(tmp_path / "in.stp", name)
    (geom,) = iter_from_step(tmp_path / "in.stp")
    ((outer, voids),), _ = solids_of(geom)

    assert len(voids) == 1
    assert _signed_volume(outer.cfs_faces) > 0.0 > _signed_volume(voids[0].cfs_faces)


# -- which writer is taken ------------------------------------------------------------------------ #
@pytest.fixture
def installed_adacpp(monkeypatch):
    """The adacpp in use, to be changed for a test; the answer about it is asked anew before and after."""
    import adacpp

    _native_audit.native_step_to_step_fault.cache_clear()
    yield lambda **entry_points: [
        monkeypatch.setattr(adacpp.cad, k, v, raising=False) if v is not None else monkeypatch.delattr(adacpp.cad, k)
        for k, v in entry_points.items()
    ]
    _native_audit.native_step_to_step_fault.cache_clear()


def _copies(source, target, **_):
    with open(source, "rb") as a, open(target, "wb") as b:
        b.write(a.read())
    return {"solids_in": 1, "solids_out": 1}


def _loses_a_solid(source, target, **_):
    text = open(source).read()
    with open(target, "w") as fh:
        fh.write(re.sub(r"#\d+=MANIFOLD_SOLID_BREP\('ball'.*\n", "", text))
    return {"solids_in": 1, "solids_out": 1}


def _changes(pattern, new, fault):
    """A writer whose copy has ``new`` for ``pattern``, and what is to be said of it."""

    def write(source, target, **_):
        text, n = re.subn(pattern, new, open(source).read())
        assert n, "the check's own file has nothing of the kind"
        with open(target, "w") as fh:
            fh.write(text)
        return {"solids_in": 1, "solids_out": 1}

    return write, fault


#: What a copy can lose with every solid still in it, valid and counted as written.
_LOSSES = {
    "a colour": _changes(
        r"(MANIFOLD_SOLID_BREP\('ball',.*\n(?:.*\n)*?)#\d+=STYLED_ITEM\(.*\n", r"\1", "without their colour"
    ),
    "a name": _changes(r"PRODUCT\('ball','ball'", "PRODUCT('solid_4','solid_4'", "without their name"),
    "all names": _changes(r"PRODUCT\('\w+','\w+'", "PRODUCT('','", "without their name"),
    "a level": _changes(r"#\d+=NEXT_ASSEMBLY_USAGE_OCCURRENCE\('\d+','(hollow)'.*\n", "", "assembly of 1 solid"),
    "a cavity": _changes(
        r"BREP_WITH_VOIDS\('hollow',(#\d+),.*\);", r"MANIFOLD_SOLID_BREP('hollow',\1);", "another volume"
    ),
}


def _says_it_wrote_a_definition(source, target, **_):
    return {**_copies(source, target), "not_brep": {"REVOLVED_AREA_SOLID": 1}}


@pytest.mark.parametrize(
    ("entry_points", "good"),
    [
        ({"stream_step_to_step": _copies}, True),
        ({"stream_step_to_step": _loses_a_solid}, False),
        ({"stream_step_to_step": _says_it_wrote_a_definition}, False),
        ({"stream_step_to_step": None}, False),
        # A build that cannot read a STEP file back cannot show that its own is right.
        ({"stream_step_to_step": _copies, "read_step_shapes": None}, False),
    ],
)
def test_the_build_is_asked_not_its_version(installed_adacpp, entry_points, good):
    installed_adacpp(**entry_points)
    assert (_native_audit.native_step_to_step_fault() is None) is good


@pytest.mark.parametrize("lost", _LOSSES)
def test_a_build_that_loses_more_than_solids_is_not_taken(tmp_path, installed_adacpp, lost):
    """No stand-in for a reader: the CAD kernel finds every solid in each of these files."""
    from ada.comms.rest.converters import step_stream

    writer, fault = _LOSSES[lost]
    installed_adacpp(stream_step_to_step=writer)
    assert re.search(fault, _native_audit.native_step_to_step_fault())

    want = _source(tmp_path / "in.stp", "box", "hollow_ring")
    out = step_stream._via_step_stream_to_step(tmp_path / "in.stp", lambda *a, **k: None)
    try:
        assert _volumes(out) == pytest.approx(want, rel=1e-6)
    finally:
        out.unlink()


def test_a_direct_call_of_an_unfit_native_writer_says_why(tmp_path, installed_adacpp):
    from ada.cadit.step.native_step_to_step import native_step_to_step

    _source(tmp_path / "in.stp", "box")
    installed_adacpp(stream_step_to_step=_loses_a_solid)
    with pytest.raises(RuntimeError, match="4 of 5 solids read back"):
        native_step_to_step(tmp_path / "in.stp", tmp_path / "out.stp")
    assert not (tmp_path / "out.stp").exists()


@pytest.mark.parametrize(("native", "engine"), [(_copies, "native"), (_loses_a_solid, "python"), (None, "python")])
def test_the_converter_takes_the_native_writer_only_when_it_reads_back(
    tmp_path, installed_adacpp, monkeypatch, native, engine
):
    from ada.cadit.step.write import stream_step_to_step as python_writer
    from ada.comms.rest.converters import step_stream

    want = _source(tmp_path / "in.stp", "box", "ball")
    used = []
    real = python_writer.stream_step_to_step
    monkeypatch.setattr(python_writer, "stream_step_to_step", lambda *a, **k: used.append(1) or real(*a, **k))
    installed_adacpp(stream_step_to_step=native)

    out = step_stream._via_step_stream_to_step(tmp_path / "in.stp", lambda *a, **k: None)
    try:
        assert bool(used) is (engine == "python")
        assert _volumes(out) == pytest.approx(want, rel=1e-6)
    finally:
        out.unlink()


@pytest.mark.parametrize("large", [False, True])
def test_a_solid_the_stream_has_no_form_for(tmp_path, installed_adacpp, monkeypatch, caplog, large):
    """It takes the whole file to the B-rep writer, or is left out and named when the file is too large for that."""
    from ada.cadit.step.write import solid_shells
    from ada.comms.rest.converters import step_stream

    want = _source(tmp_path / "in.stp", "box", "ball")
    real = solid_shells.solids_of
    monkeypatch.setattr(
        solid_shells, "solids_of", lambda g: ([], "surface:Odd") if len(g.geometry.cfs_faces) == 1 else real(g)
    )
    installed_adacpp(stream_step_to_step=None)
    monkeypatch.setattr(step_stream, "_BREP_REEXPORT_LIMIT", 0 if large else 10**9)
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level("WARNING", logger=logger.name):
        out = step_stream._via_step_stream_to_step(tmp_path / "in.stp", lambda *a, **k: None)
    try:
        assert "1 of 2 solid(s)" in caplog.text and "surface:Odd" in caplog.text
        assert _volumes(out) == pytest.approx([1.0] if large else want, rel=1e-6)
    finally:
        out.unlink()


@pytest.mark.parametrize("ask", ["native_step_to_step_fault", "native_ngeom_to_step_fault"])
def test_the_answer_is_on_what_was_read_back(ask):
    """Not on an error of the question itself, which would keep a good build out for ever."""
    fault = getattr(_native_audit, ask)()
    assert fault is None or re.fullmatch(r"\d of \d solids read back", fault)


def test_a_build_that_writes_records_well_is_taken(monkeypatch):
    """Its file is made here by the kernel-free writer, from the same solids."""
    import adacpp

    from ada.cadit.ngeom import export

    real = export.collect_ngeom_records
    parts = []
    monkeypatch.setattr(export, "collect_ngeom_records", lambda part: parts.append(part) or real(part))
    monkeypatch.setattr(
        adacpp.cad, "stream_ngeom_to_step", lambda records, path, **_: parts[0].to_stp(path, writer="stream")
    )
    assert _native_audit._ngeom_to_step_fault() is None
