"""The Python STEP to IFC writer: the size of what it writes, each solid once, and a count of those left out."""

import dataclasses
import sys
import types
from collections import Counter

import ifcopenshell
import ifcopenshell.util.placement
import ifcopenshell.util.unit
import numpy as np
import pytest

import ada
from ada.cad import active_backend
from ada.cadit.ngeom import deserialize
from ada.cadit.step.read import native_reader
from ada.cadit.step.read.stream_reader import stream_read_step
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

needs_native = pytest.mark.skipif(
    not native_reader.native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable"
)

#: Metres per unit, and the unit record a STEP file declares it with.
UNITS = {
    "m": (1.0, "#5=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));"),
    "mm": (0.001, "#5=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));"),
    "inch": (
        0.0254,
        "#5=(CONVERSION_BASED_UNIT('INCH',#900002)LENGTH_UNIT()NAMED_UNIT(#900003));\n"
        "#900001=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
        "#900002=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#900001);\n"
        "#900003=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);",
    ),
}


def _shell(tmp_path, shape):
    """The faces of ``shape``, with the numbers it was made with."""
    path = tmp_path / "shape.stp"
    (ada.Assembly("a") / (ada.Part("p") / shape)).to_stp(path, writer="stream")
    (geom,) = stream_read_step(path, local_pool=False)
    return geom.geometry


def _write_step(path, solids, unit="m"):
    """A STEP file of ``(name, shell, x of each instance)``."""
    with open(path, "w") as fh, Ap242StreamWriter(fh) as writer:
        writer.closed_edge_flags = True  # the shells come from a STEP file: the reader keeps a circle's direction there
        for name, shell, places in solids:
            instances = [([1, 0, 0, x, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], None) for x in places]
            assert writer.add_solid_instances(shell, name=name, instances=instances) == len(places)
    text = path.read_text()
    assert text.count(UNITS["m"][1]) == 1
    path.write_text(text.replace(UNITS["m"][1], UNITS[unit][1]))
    return path


def _sizes(path):
    """``{name: (box round the origins of its face surfaces, radii)}`` of the products, in metres."""
    model = ifcopenshell.open(path)
    scale = ifcopenshell.util.unit.calculate_unit_scale(model)
    out = {}
    for product in model.by_type("IfcBuildingElementProxy"):
        placement = ifcopenshell.util.placement.get_local_placement(product.ObjectPlacement)
        assert np.array_equal(placement, np.eye(4))  # the instance placement is in the points
        surfaces = [f.FaceSurface for f in model.traverse(product) if f.is_a("IfcAdvancedFace")]
        at = np.array([s.Position.Location.Coordinates for s in surfaces]) * scale
        radii = [s.Radius * scale for s in surfaces if s.is_a("IfcCylindricalSurface")]
        out[product.Name] = ([*at.min(axis=0), *at.max(axis=0)], radii)
    return out


@pytest.fixture(params=[pytest.param("native", marks=needs_native), "python"])
def reader(request, monkeypatch):
    """Which of the two readers the writer takes the solids from."""
    if request.param == "python":
        monkeypatch.setattr(native_reader, "native_adacpp_step_available", lambda: False)
    return request.param


@pytest.mark.parametrize("unit", UNITS)
def test_solids_and_their_placements_have_the_size_of_the_source(tmp_path, reader, unit):
    scale = UNITS[unit][0]
    one = 1.0 / scale  # a metre, in the unit of the file
    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (one, one, one)))
    rod = _shell(tmp_path, ada.PrimCyl("rod", (0, 0, 0), (0, 0, one), one / 4))
    src = _write_step(tmp_path / "in.stp", [("box", box, [0.0, 5 * one]), ("rod", rod, [10 * one])], unit)

    stats = stream_step_to_ifc(src, tmp_path / "out.ifc")

    assert (stats["emitted"], stats["skipped"], stats["instances"]) == (2, 0, 3)
    assert _sizes(tmp_path / "out.ifc") == {
        "box": (pytest.approx([0, 0, 0, 1, 1, 1]), []),
        "box/2": (pytest.approx([5, 0, 0, 6, 1, 1]), []),
        # the ends have their origin on the rim, and the side is two half cylinders
        "rod": (pytest.approx([10, 0, 0, 10.25, 0, 1]), pytest.approx([0.25, 0.25])),
    }


@needs_native
def test_each_solid_is_written_once_when_the_native_reader_fails_on_the_way(tmp_path, monkeypatch):
    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    names = ["a", "b", "c", "d"]
    src = _write_step(tmp_path / "in.stp", [(n, box, [3.0 * i]) for i, n in enumerate(names)])
    decode = native_reader.decode_step_root_meta
    read = []

    def fail_at_the_third(meta):
        read.append(meta.id)
        if len(read) == 3:
            raise deserialize.NgeomDecodeError("forced")
        return decode(meta)

    monkeypatch.setattr(native_reader, "decode_step_root_meta", fail_at_the_third)

    stats = stream_step_to_ifc(src, tmp_path / "out.ifc")

    assert len(read) == 3
    products = ifcopenshell.open(tmp_path / "out.ifc").by_type("IfcBuildingElementProxy")
    assert sorted(p.Name for p in products) == names
    assert (stats["total"], stats["emitted"], stats["skipped"]) == (4, 4, 0)
    assert (stats["total_instances"], stats["instances"]) == (4, 4)


def _counts(stats):
    return {k: stats[k] for k in ("total", "emitted", "skipped", "total_instances", "instances", "reasons")}


@needs_native
def test_a_solid_that_decodes_to_nothing_is_counted(tmp_path, monkeypatch):
    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    src = _write_step(tmp_path / "in.stp", [("a", box, [0.0]), ("b", box, [3.0, 6.0]), ("c", box, [9.0])])
    faces_of = deserialize.iter_connected_face_set_faces
    buffers = []

    def none_in_the_second(buffer):
        if not any(buffer is b for b in buffers):  # the writer asks twice for a solid it writes
            buffers.append(buffer)
        return None if len(buffers) > 1 and buffer is buffers[1] else faces_of(buffer)

    monkeypatch.setattr(deserialize, "iter_connected_face_set_faces", none_in_the_second)
    monkeypatch.setattr(deserialize, "deserialize_geometries", lambda buffer: [])

    assert _counts(stream_step_to_ifc(src, tmp_path / "out.ifc")) == {
        "total": 3,
        "emitted": 2,
        "skipped": 1,
        "total_instances": 4,
        "instances": 2,
        "reasons": {"no geometry": 1},
    }


POINT = "#901=CARTESIAN_POINT('',(0.,0.,0.));\n#902=AXIS2_PLACEMENT_3D('',#901,$,$);\n"
DISK = "#910=SWEPT_DISK_SOLID('x',#911,1.,$,0.,1.);\n#911=POLYLINE('',(#901,#912));\n#912=CARTESIAN_POINT('',(0.,0.,9.));\n"


@pytest.mark.parametrize(
    "reader, statements, reasons",
    [
        pytest.param("native", "#910=BLOCK('x',#902,1.,1.,1.);\n", {"not read:BLOCK": 1}, id="native-block"),
        pytest.param(
            "native",
            "#910=CSG_SOLID('x',#911);\n#911=BLOCK('',#902,1.,1.,1.);\n",
            [{"not read:BLOCK": 1}, {"no geometry": 1}],
            id="native-wrapped-block",
        ),
        pytest.param(
            "native",
            "#910=SPHERE('x',1.,#901);\n",
            [{"not read:SPHERE": 1}, {"geometry:Sphere": 1}],
            id="native-sphere",
        ),
        pytest.param(
            "native",
            "#910=MANIFOLD_SOLID_BREP('x',#911);\n#911=CLOSED_SHELL('',());\n",
            {"no geometry": 1},
            id="native-empty",
        ),
        pytest.param("python", DISK, {"not read:SWEPT_DISK_SOLID": 1}, id="python-swept-disk"),
        pytest.param("python", "#910=MANIFOLD_SOLID_BREP('x',#999);\n", {"not built:error": 1}, id="python-dangling"),
    ],
    indirect=["reader"],
)
def test_a_solid_the_reader_does_not_give_is_counted(tmp_path, reader, statements, reasons):
    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    src = _write_step(tmp_path / "in.stp", [("a", box, [0.0])])
    head, end = src.read_text().rsplit("ENDSEC;", 1)
    src.write_text(head + POINT + statements + "ENDSEC;" + end)

    counts = _counts(stream_step_to_ifc(src, tmp_path / "out.ifc"))
    # Two where adacpp 0.63.1 passes over the solid and a later one yields it, read or without geometry.
    assert counts.pop("reasons") in (reasons if isinstance(reasons, list) else [reasons])
    assert counts == {"total": 2, "emitted": 1, "skipped": 1, "total_instances": 2, "instances": 1}


@needs_native
def test_a_sphere_the_reader_gives_hides_no_other_solid(tmp_path):
    """A later adacpp yields the sphere and passes over the others, which are still named."""
    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    src = _write_step(tmp_path / "in.stp", [("a", box, [0.0])])
    head, end = src.read_text().rsplit("ENDSEC;", 1)
    more = "#910=SPHERE('x',1.,#901);\n#911=BLOCK('',#902,1.,1.,1.);\n#912=RIGHT_ANGULAR_WEDGE('',#902,1.,1.,1.,0.5);\n"
    src.write_text(head + POINT + more + "ENDSEC;" + end)

    reasons = _counts(stream_step_to_ifc(src, tmp_path / "out.ifc"))["reasons"]
    assert reasons.pop("not read:SPHERE", 0) + reasons.pop("geometry:Sphere", 0) == 1
    assert reasons == {"not read:BLOCK": 1, "not read:RIGHT_ANGULAR_WEDGE": 1}


@needs_native
def test_a_solid_the_native_reader_passes_over_is_counted(tmp_path, monkeypatch):
    import adacpp

    box = _shell(tmp_path, ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    src = _write_step(tmp_path / "in.stp", [("a", box, [0.0]), ("b", box, [3.0])])
    first = next(iter(adacpp.cad.StepNgeomStream(str(src))))
    cad = types.SimpleNamespace(StepNgeomStream=lambda path: iter([first]))
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))

    stats = stream_step_to_ifc(src, tmp_path / "out.ifc")

    assert (stats["total"], stats["emitted"], stats["skipped"]) == (2, 1, 1)
    assert stats["reasons"] == {"not resolved": 1}


def _plate_with_hole(one):
    plate = ada.Plate("body", [(0, 0), (2 * one, 0), (2 * one, one), (0, one)], one / 10)
    plate.add_boolean(ada.PrimCyl("hole", (one, one / 2, -one), (one, one / 2, one), one / 5))
    return plate


def _i_beam(one):
    section = ada.Section(
        "I", "I", h=0.3 * one, w_top=0.2 * one, w_btn=0.2 * one, t_w=0.01 * one, t_ftop=0.02 * one, t_fbtn=0.02 * one
    )
    return ada.Beam("body", (0, 0, 0), (0, 0, 3 * one), section)


#: name: (the body for a metre of so many units, faces, edges, the part of its box it fills or None for a round body).
#: The volume of a round body is not asked for: the kernel builds its faces wrong from the STEP geometry
#: as well, without an IFC file between.
BODIES = {
    "box": (lambda one: ada.PrimBox("body", (0, 0, 0), (one, 2 * one, 3 * one)), 6, 12, 1.0),
    "i-beam": (_i_beam, 14, 36, (2 * 0.2 * 0.02 + 0.26 * 0.01) / (0.2 * 0.3)),
    "cylinder": (lambda one: ada.PrimCyl("body", (0, 0, 0), (0, 0, one), one / 4), 4, 6, None),
    "plate with a hole": (_plate_with_hole, 7, 15, None),
}


def _check_topology(model):
    """Every loop closes, and every edge is used by two loops, once each way."""
    uses = Counter()
    for bound in model.by_type("IfcFaceBound"):
        ends = []
        for oriented in bound.Bound.EdgeList:
            uses[oriented.EdgeElement.id(), oriented.Orientation == bound.Orientation] += 1
            edge = oriented.EdgeElement
            pair = (edge.EdgeStart.id(), edge.EdgeEnd.id())
            ends.append(pair if oriented.Orientation else pair[::-1])
        assert all(ends[i - 1][1] == ends[i][0] for i in range(len(ends))), ends
    edges = {e.id() for e in model.by_type("IfcEdgeCurve")}
    assert uses == {(e, way): 1 for e in edges for way in (True, False)}


@pytest.mark.parametrize("unit", ["m", "mm"])
@pytest.mark.parametrize("body", BODIES)
def test_faces_share_their_edges_and_the_loops_close(tmp_path, reader, body, unit):
    make, n_faces, n_edges, share = BODIES[body]
    shell = _shell(tmp_path, make(1.0 / UNITS[unit][0]))
    src = _write_step(tmp_path / "in.stp", [("body", shell, [0.0])], unit)

    assert stream_step_to_ifc(src, tmp_path / "out.ifc")["emitted"] == 1

    model = ifcopenshell.open(tmp_path / "out.ifc")
    _check_topology(model)
    assert len(model.by_type("IfcAdvancedFace")) == n_faces
    assert len(model.by_type("IfcEdgeCurve")) == n_edges
    assert not model.by_type("IfcPolyLoop") and not model.by_type("IfcTessellatedItem")
    if share is None:
        assert model.by_type("IfcCylindricalSurface") and model.by_type("IfcCircle")
        return
    (read_back,) = ada.from_ifc(tmp_path / "out.ifc").get_all_physical_objects()
    solid = read_back.solid_occ()
    assert active_backend().is_valid(solid)
    x0, y0, z0, x1, y1, z1 = active_backend().bbox(solid)
    # how much of its box it fills: the size is tested above
    filled = active_backend().volume(solid) / ((x1 - x0) * (y1 - y0) * (z1 - z0))
    assert filled == pytest.approx(share, rel=1e-4)


@needs_native
def test_edges_that_coincide_are_not_taken_for_one(tmp_path):
    """Two boxes in one shell that touch along an edge have an edge each there."""
    boxes = [
        _shell(tmp_path, ada.PrimBox("b", (0, 0, 0), (1, 1, 1))),
        _shell(tmp_path, ada.PrimBox("b", (1, 1, 0), (2, 2, 1))),
    ]
    shell = dataclasses.replace(boxes[0], cfs_faces=[f for box in boxes for f in box.cfs_faces])
    src = _write_step(tmp_path / "in.stp", [("body", shell, [0.0])])

    stream_step_to_ifc(src, tmp_path / "out.ifc")

    model = ifcopenshell.open(tmp_path / "out.ifc")
    _check_topology(model)
    assert len(model.by_type("IfcEdgeCurve")) == 24
