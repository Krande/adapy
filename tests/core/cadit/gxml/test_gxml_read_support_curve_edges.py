"""Support curves over SAT edges that are straight but not stored as one straight-curve.

The SAT body and the named edges come from adapy's own writer on a made-up model (a beam on a
plate edge names that edge); the ``<support_curve>`` elements are then added in GeniE's layout
(``guide`` + ``sat_reference``), as GeniE's export writes them:

* a straight edge stored as an ``intcurve`` (a B-spline with collinear control points) -- read;
* a straight support over two collinear edges -- read as one segment, with a two-point guide or
  a guide through the point where the edges meet;
* a guide that turns a corner (a polyline) -- refused: a curve constraint is one segment;
* an edge that really curves -- refused: read as its guide points it would be its chord;
* two straight edges forming an L under a two-point guide -- refused (it used to be read as the
  chord, because only the edges' curve type was checked).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
from ada.fem.formats import conversion_report
from ada.geom import Geometry
from ada.geom import curves as cu
from ada.geom import surfaces as su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.visit.colors import Color

STAGE = "genie xml reader"


def _line_edge(p1, p2):
    d = np.subtract(p2, p1, dtype=float)
    length = float(np.linalg.norm(d))
    ec = cu.EdgeCurve(Point(*p1), Point(*p2), cu.Line(Point(*p1), tuple(d / length)), True)
    return cu.OrientedEdge(Point(*p1), Point(*p2), ec, True, t_start=0.0, t_end=length)


def _spline_edge(p1, p2, bulge=(0.0, 0.0, 0.0)):
    mid = tuple((a + b) / 2 + c for a, b, c in zip(p1, p2, bulge))
    bs = cu.BSplineCurveWithKnots(
        degree=2,
        control_points_list=[Point(*p1), Point(*mid), Point(*p2)],
        curve_form=cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=False,
        self_intersect=False,
        knot_multiplicities=[3, 3],
        knots=[0.0, 1.0],
        knot_spec=cu.KnotType.UNSPECIFIED,
    )
    return cu.OrientedEdge(
        Point(*p1), Point(*p2), cu.EdgeCurve(Point(*p1), Point(*p2), bs, True), True, t_start=0.0, t_end=1.0
    )


def _plate(name, gid, corners, first_edge):
    edges = [first_edge] + [_line_edge(corners[i], corners[(i + 1) % 4]) for i in range(1, 4)]
    plane = su.Plane(Axis2Placement3D(Point(0, 0, 0), (0, 0, 1), (1, 0, 0)))
    face = su.AdvancedFace([su.FaceBound(cu.EdgeLoop(edges), True)], plane, True)
    return ada.PlateCurved(name, Geometry(gid, face, Color(0.5, 0.5, 0.5)), t=0.01)


A = [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)]  # bottom edge a straight B-spline
D = [(0, 6, 0), (2, 6, 0), (2, 7, 0), (0, 7, 0)]  # bottom edge a B-spline bulging to y = 5.85


def _model():
    p = ada.Part("P")
    p.add_plate(_plate("pc_a", 1, A, _spline_edge(A[0], A[1])))
    p.add_beam(ada.Beam("b_a", A[0], A[1], "IPE200"))
    p.add_plate(ada.Plate("pl_b1", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(0, 3, 0)))
    p.add_plate(ada.Plate("pl_b2", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(1, 3, 0)))
    p.add_beam(ada.Beam("b_b1", (0, 3, 0), (1, 3, 0), "IPE200"))
    p.add_beam(ada.Beam("b_b2", (1, 3, 0), (2, 3, 0), "IPE200"))
    p.add_beam(ada.Beam("b_c", (1, 3, 0), (1, 4, 0), "IPE200"))
    p.add_plate(_plate("pc_d", 2, D, _spline_edge(D[0], D[1], (0.0, -0.3, 0.0))))
    p.add_beam(ada.Beam("b_d", D[0], D[1], "IPE200"))
    return ada.Assembly("A") / p


def _support_curve(name, positions, edge_refs) -> ET.Element:
    """A guide-oriented support curve as GeniE writes one, dz fixed."""
    el = ET.Element("support_curve", {"name": name})
    x = np.subtract(positions[-1], positions[0], dtype=float)
    x /= np.linalg.norm(x)
    y = np.cross((0.0, 0.0, 1.0), x)
    y /= np.linalg.norm(y)
    ls = ET.SubElement(el, "local_system")
    for v, axis in ((x, "x"), (y, "y"), (np.cross(x, y), "z")):
        ET.SubElement(ls, "vector", {"x": f"{v[0]:.10g}", "y": f"{v[1]:.10g}", "z": f"{v[2]:.10g}", "dir": axis})
    wire = ET.SubElement(ET.SubElement(el, "geometry"), "wire")
    guide = ET.SubElement(wire, "guide")
    for i, pos in enumerate(positions):
        attrs = {"x": str(pos[0]), "y": str(pos[1]), "z": str(pos[2])}
        if i in (0, len(positions) - 1):
            attrs["end"] = "1" if i == 0 else "2"
        ET.SubElement(guide, "position", attrs)
    sat_reference = ET.SubElement(wire, "sat_reference")
    for ref in edge_refs:
        ET.SubElement(sat_reference, "edge", {"edge_ref": ref})
    bcs = ET.SubElement(el, "boundary_conditions")
    for dof in ("dx", "dy", "dz", "rx", "ry", "rz"):
        ET.SubElement(bcs, "boundary_condition", {"constraint": "fixed" if dof == "dz" else "free", "dof": dof})
    return el


#: name -> (guide positions, the beams whose edges it lies on, the ends it is read with or None if refused)
CASES = {
    "Sc_spline_straight": ([(0, 0, 0), (2, 0, 0)], ["b_a"], ((0, 0, 0), (2, 0, 0))),
    "Sc_collinear": ([(0, 3, 0), (2, 3, 0)], ["b_b1", "b_b2"], ((0, 3, 0), (2, 3, 0))),
    "Sc_collinear_split_guide": ([(0, 3, 0), (1, 3, 0), (2, 3, 0)], ["b_b1", "b_b2"], ((0, 3, 0), (2, 3, 0))),
    "Sc_polyline": ([(0, 3, 0), (1, 3, 0), (1, 4, 0)], ["b_b1", "b_c"], None),
    "Sc_curved": ([(0, 6, 0), (2, 6, 0)], ["b_d"], None),
    "Sc_l_shaped_edges": ([(0, 3, 0), (1, 4, 0)], ["b_b1", "b_c"], None),
    "Sc_guide_backtracks": ([(0, 3, 0), (2, 3, 0), (1, 3, 0), (2, 3, 0)], ["b_b1", "b_b2"], None),
}


@pytest.fixture(scope="module")
def read_back(tmp_path_factory):
    out = tmp_path_factory.mktemp("support_curves") / "m.xml"
    _model().to_genie_xml(out, embed_sat=True)
    tree = ET.parse(out)
    root = tree.getroot()
    refs = {sb.get("name"): [e.get("edge_ref") for e in sb.iter("edge")] for sb in root.iter("straight_beam")}
    assert all(refs[b] for b in ("b_a", "b_b1", "b_b2", "b_c", "b_d")), refs
    structures = root.find("./model/structure_domain/structures")
    for name, (positions, beams, _) in CASES.items():
        edge_refs = [r for b in beams for r in refs[b]]
        ET.SubElement(structures, "structure").append(_support_curve(name, positions, edge_refs))
    tree.write(out)

    with conversion_report.collect() as report:
        a = ada.from_genie_xml(out)
    (part,) = a.get_all_subparts()
    refused = {}
    for f in report.findings:
        if f.stage == STAGE:
            for subject in [f.subject, *f.other_subjects]:
                refused.setdefault(subject, []).append(f.keyword)
    return part.concept_fem.constraints.curve_constraints, refused


def test_the_spline_edge_is_stored_as_an_intcurve(tmp_path):
    from ada.cadit.gxml.sat_helpers import get_sat_text_from_xml

    out = tmp_path / "m.xml"
    _model().to_genie_xml(out, embed_sat=True)
    assert "intcurve-curve" in get_sat_text_from_xml(out)


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_support_curve_over_straight_edges_is_read_and_others_refused(read_back, name):
    curves, refused = read_back
    *_, ends = CASES[name]
    if ends is None:
        assert name not in curves
        assert refused.get(name) == ["support_curve"]
    else:
        assert name not in refused
        sc = curves[name]
        assert tuple(map(float, sc.start_pos)) == ends[0] and tuple(map(float, sc.end_pos)) == ends[1]
        assert {d.dof for d in sc.dof_constraints if d.constraint_type == "fixed"} == {"dz"}
