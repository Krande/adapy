"""A curved beam on the edges of a cylindrical shell is written to Genie XML as a curved beam on those edges."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
from ada.api.beams.base_bm import BeamHinge, BeamHingeDofType
from ada.cadit.sat.write.writer import part_to_sat_writer
from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.visit.colors import Color

RADIUS = 3.0
QUARTER = math.pi / 2


def _at(angle: float, z: float) -> Point:
    return Point(RADIUS * math.cos(angle), RADIUS * math.sin(angle), z)


def _nurbs_arc(t0: float, t1: float, z: float):
    """The arc as a rational quadratic, t0 < t1, as GeniE states most of its arcs."""
    half = 0.5 * (t1 - t0)
    mid = _at(0.5 * (t0 + t1), z)
    middle = Point(mid[0] / math.cos(half), mid[1] / math.cos(half), z)
    return geo_cu.RationalBSplineCurveWithKnots(
        degree=2,
        control_points_list=[_at(t0, z), middle, _at(t1, z)],
        curve_form=geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=False,
        self_intersect=False,
        knot_multiplicities=[3, 3],
        knots=[t0, t1],
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
        weights_data=[1.0, math.cos(half), 1.0],
    )


def _circle(t0: float, t1: float, z: float):
    return geo_cu.Circle(Axis2Placement3D(Point(0, 0, z), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)), RADIUS)


ARCS = {"nurbs": _nurbs_arc, "circle": _circle}


def _patch(t0: float, t1: float, z0: float, z1: float, kind: str) -> geo_su.AdvancedFace:
    def arc(a, b, z):
        curve = ARCS[kind](min(a, b), max(a, b), z)
        ec = geo_cu.EdgeCurve(_at(min(a, b), z), _at(max(a, b), z), curve, True)
        return geo_cu.OrientedEdge(_at(a, z), _at(b, z), ec, a < b, t_start=a, t_end=b)

    def line(p, q):
        d = np.asarray(q, dtype=float) - np.asarray(p, dtype=float)
        length = float(np.linalg.norm(d))
        ec = geo_cu.EdgeCurve(p, q, geo_cu.Line(p, tuple(d / length)), True)
        return geo_cu.OrientedEdge(p, q, ec, True, t_start=0.0, t_end=length)

    edges = [arc(t0, t1, z0), line(_at(t1, z0), _at(t1, z1)), arc(t1, t0, z1), line(_at(t0, z1), _at(t0, z0))]
    surface = geo_su.CylindricalSurface(Axis2Placement3D(Point(0, 0, 0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)), RADIUS)
    return geo_su.AdvancedFace([geo_su.FaceBound(geo_cu.EdgeLoop(edges), True)], surface, True)


def _shell(kind: str, until: float, n: int) -> ada.Part:
    """A shell from angle 0 to ``until``, 2 m high, in ``n`` patches round and two up, which meet at z = 1."""
    part = ada.Part("p")
    cuts = np.linspace(0.0, until, n + 1).tolist()
    for i, (t0, t1) in enumerate(zip(cuts, cuts[1:])):
        for k in range(2):
            face = _patch(t0, t1, float(k), k + 1.0, kind)
            geom = Geometry(f"{i}{k}", face, Color(0.5, 0.5, 0.5))
            part.add_plate(ada.PlateCurved(f"pl{i}{k}", geom, t=0.01))
    return part


def _ring(name: str, t0: float, t1: float, kind: str = "nurbs", z: float = 1.0, sec="IPE300", **kwargs) -> ada.Beam:
    kwargs.setdefault("up", (0, 0, 1))
    if kind == "nurbs":
        return ada.BeamCurved(name, _at(t0, z), _at(t1, z), _nurbs_arc(t0, t1, z), sec, **kwargs)
    curve = ada.CurveRevolve(
        _at(t0, z), _at(t1, z), RADIUS, (0, 0, 1), rot_origin=Point(0, 0, z), angle=math.degrees(t1 - t0)
    )
    return ada.BeamRevolve(name, curve, sec, **kwargs)


def _written(part: ada.Part, path) -> dict[str, ET.Element]:
    (ada.Assembly("a") / part).to_genie_xml(path, embed_sat=True)
    return {el.attrib["name"]: el for el in ET.parse(path).iter() if el.tag in ("curved_beam", "straight_beam")}


def _edges_of(part: ada.Part, beam: ada.Beam) -> list[tuple]:
    """The two ends of each edge the beam is written on."""
    from ada.cadit.sat.write import sat_entities as se

    sw = part_to_sat_writer(part)
    by_name = {e.attrib_name.name: e for e in sw.get_entities_by_type(se.Edge) if e.attrib_name is not None}
    edges = [by_name[name] for name in sw.edge_map.get(beam.guid, [])]
    return [(np.asarray(e.start_pt, dtype=float), np.asarray(e.end_pt, dtype=float)) for e in edges]


@pytest.mark.parametrize("kind", sorted(ARCS))
def test_a_ring_on_the_seam_of_two_shell_courses_is_written_on_its_edges(kind, tmp_path):
    part = _shell(kind, QUARTER, 3)
    ring = part.add_beam(_ring("ring", 0.0, QUARTER, kind))
    el = _written(part, tmp_path / "ring.xml")["ring"]

    assert el.tag == "curved_beam"
    refs = [e.attrib["edge_ref"] for e in el.findall(".//sat_reference/edge")]
    assert len(refs) == len(set(refs)) == 3

    (back,) = ada.from_genie_xml(tmp_path / "ring.xml").get_all_physical_objects(by_type=type(ring))
    np.testing.assert_allclose([back.n1.p, back.n2.p], [ring.n1.p, ring.n2.p], atol=1e-6)


@pytest.mark.parametrize("kind", sorted(ARCS))
def test_a_ring_keeps_to_its_axis_however_many_edges_it_is_in(kind):
    part = _shell(kind, QUARTER, 12)
    ring = part.add_beam(_ring("ring", 0.0, QUARTER, kind))
    edges = _edges_of(part, ring)
    assert len(edges) == 12
    angles = [math.atan2(*(0.5 * (a + b))[1::-1]) for a, b in edges]
    np.testing.assert_allclose(angles, (np.arange(12) + 0.5) * QUARTER / 12, atol=1e-6)


def test_two_half_rings_with_the_same_ends_are_each_on_their_own_half():
    part = _shell("circle", 2 * math.pi, 4)
    rings = [part.add_beam(_ring(f"r{i}", i * math.pi, (i + 1) * math.pi, "circle")) for i in range(2)]
    for ring, side in zip(rings, (1.0, -1.0)):
        edges = _edges_of(part, ring)
        assert len(edges) == 2
        assert all(side * (a + b)[1] > 1.0 for a, b in edges)


@pytest.mark.parametrize("kind", sorted(ARCS))
def test_a_ring_inside_the_patches_of_a_shell_parts_them(kind, tmp_path):
    part = _shell(kind, QUARTER, 2)
    ring = part.add_beam(_ring("ring", 0.0, QUARTER, kind, z=0.4))
    assert len(_edges_of(part, ring)) == 2
    assert _written(part, tmp_path / "ring.xml")["ring"].tag == "curved_beam"
    assert len(part_to_sat_writer(part).face_map[part.plates[0].guid]) == 2


# --- what else is written on a curved beam ---------------------------------------------------------------------------


@pytest.mark.parametrize("sec", ["IPE300", "TG300x500x20x32"])
@pytest.mark.parametrize(
    "up", [(0, 0, 1), (0.7071067811865475, 0.7071067811865475, 0)], ids=["up along z", "up radial"]
)
@pytest.mark.parametrize("o", [((0.0, 0.05, -0.2),) * 2, ((0.0, 0.05, -0.2), (0.1, -0.1, 0.3))], ids=["same", "vary"])
def test_a_local_offset_is_written_in_the_axes_at_the_two_ends(o, up, sec, tmp_path):
    """x along the curve there, which is how GeniE reads it. Local axes of a file give the same offset back."""
    from ada.cadit.gxml.read.read_beams import el_to_beam

    part = _shell("nurbs", QUARTER, 1)
    ring = part.add_beam(_ring("ring", 0.0, QUARTER, sec=sec, up=up))
    el = _written(part, tmp_path / "ring.xml")["ring"]
    assert el.tag == "curved_beam"
    ends = "".join(f'<offset_end{i} x="{v[0]}" y="{v[1]}" z="{v[2]}"/>' for i, v in enumerate(o, 1))
    offset = f'<curve_offset><linear_varying_curve_offset use_local_system="true">{ends}</linear_varying_curve_offset>'
    el.remove(el.find("curve_offset"))
    el.append(ET.fromstring(offset + "</curve_offset>"))
    curve = {e.attrib["edge_ref"]: ring.curve3d for e in el.iter("edge")}

    part2 = _shell("nurbs", QUARTER, 1)
    part2.add_section(ada.Section.from_str(sec))
    part2.add_material(ada.Material(ring.material.name))
    (read,) = el_to_beam(el, part2, edge_curve_resolver=curve.get)
    part2.add_beam(read)
    out = _written(part2, tmp_path / "again.xml")["ring"].find("curve_offset")[0]

    assert out.attrib["use_local_system"] == "true"
    got = [[float(v.attrib[k]) for k in "xyz"] for v in out]
    np.testing.assert_allclose(got, o[:1] if o[0] == o[1] else o, atol=1e-6)


def test_one_global_offset_at_both_ends_is_written_as_such(tmp_path):
    part = _shell("nurbs", QUARTER, 1)
    e = ada.Direction(-0.1, 0.05, 0.2)
    part.add_beam(_ring("ring", 0.0, QUARTER, e1=e, e2=e))
    out = _written(part, tmp_path / "ring.xml")["ring"].find("curve_offset/constant_curve_offset")
    assert out.attrib["use_local_system"] == "false"
    np.testing.assert_allclose([float(out[0].attrib[k]) for k in "xyz"], (0.1, -0.05, -0.2), atol=1e-9)


def test_the_end_hinges_of_a_curved_beam_are_written(tmp_path):
    part = _shell("nurbs", QUARTER, 1)
    ring = part.add_beam(_ring("ring", 0.0, QUARTER))
    ring.hinge2 = BeamHinge("H", [BeamHingeDofType(d, "fixed") for d in ("dx", "dy", "dz", "rx", "ry", "rz")])
    el = _written(part, tmp_path / "ring.xml")["ring"]
    assert el.tag == "curved_beam"
    assert el.find("end1") is None and el.find("end2").attrib["hinge_ref"] == "H"


def test_the_streaming_writer_writes_a_curved_beam_too(tmp_path):
    from ada.cadit.gxml.write.stream_xml import write_xml_stream

    part = _shell("nurbs", QUARTER, 2)
    part.add_beam(_ring("ring", 0.0, QUARTER))
    assembly = ada.Assembly("a") / part
    write_xml_stream(assembly, tmp_path / "ring.xml", embed_sat=True)
    (el,) = [e for e in ET.parse(tmp_path / "ring.xml").iter() if e.attrib.get("name") == "ring"]
    assert el.tag == "curved_beam" and len(el.findall(".//sat_reference/edge")) == 2
