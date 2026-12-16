"""A line element whose two nodes are one point is a beam when its end offsets give it a length, and is left out
(and said to be) when they don't: one such element must not stop a model's conversion to concepts."""

import numpy as np
import pytest

import ada
from ada import Node, Part, Section
from ada.fem import Elem, FemSection, FemSet
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.formats import conversion_report
from ada.fem.formats.utils import (
    ZERO_LENGTH_KEYWORD,
    ZeroLengthBeamElement,
    line_elem_to_beam,
)
from ada.fem.shapes.definitions import LineShapes
from ada.materials import Material


def _line(part: Part, el_id: int, p1, p2, end2_offset=None) -> Elem:
    fem = part.fem
    n1 = fem.nodes.add(Node(p1, el_id * 10 + 1))
    n2 = fem.nodes.add(Node(p2, el_id * 10 + 2))
    el = Elem(el_id, [n1, n2], LineShapes.LINE)
    fem.elements.add(el)
    fem_set = fem.sets.add(FemSet(f"s{el_id}", [el], FemSet.TYPES.ELSET, parent=fem))
    sec = FemSection(
        f"fs{el_id}", "line", fem_set, Material("mat"), Section("IPE300", from_str="IPE300"), local_z=(0, 0, 1)
    )
    fem.add_section(sec)
    if end2_offset is not None:
        el.eccentricity = Eccentricity(end2=EccPoint(n2, np.asarray(end2_offset, dtype=float)))
    return el


def _model() -> Part:
    """A beam of real length, one whose 1 m length is all its end offset, and one with no length at all."""
    p = Part("p")
    _line(p, 1, (0.0, 0.0, 0.0), (2.0, 0.0, 0.0))
    _line(p, 2, (5.0, 0.0, 0.0), (5.0, 0.0, 0.0), end2_offset=(1.0, 0.0, 0.0))
    _line(p, 3, (8.0, 0.0, 0.0), (8.0, 0.0, 0.0))
    return p


def test_a_beam_whose_length_is_its_end_offset_runs_between_the_offset_ends():
    p = _model()
    bm = line_elem_to_beam(p.fem.elements.from_id(2), p)
    np.testing.assert_allclose(bm.n1.p, (5.0, 0.0, 0.0))
    np.testing.assert_allclose(bm.n2.p, (6.0, 0.0, 0.0))
    # the offset is in the ends: not a second time as an offset of the beam
    assert bm.e1 is None and bm.e2 is None
    assert bm.length == pytest.approx(1.0)
    np.testing.assert_allclose(bm.xvec, (1.0, 0.0, 0.0))


def test_an_element_with_no_length_at_all_is_refused_by_id():
    p = _model()
    with pytest.raises(ZeroLengthBeamElement, match="line element 3"):
        line_elem_to_beam(p.fem.elements.from_id(3), p)


def test_the_model_converts_without_the_element_with_no_length_and_says_so():
    p = _model()
    a = ada.Assembly("a") / p
    with conversion_report.collect() as report:
        a.create_objects_from_fem()
    assert sorted(b.name for b in p.beams) == ["bm1", "bm2"]
    (finding,) = [f for f in report.of_kind(conversion_report.OMITTED) if f.keyword == ZERO_LENGTH_KEYWORD]
    assert finding.subject == "3"


def test_the_model_streams_to_genie_xml_without_the_element_with_no_length(tmp_path):
    """FEM to GeniE XML, the beams fused straight from the mesh one at a time."""
    a = ada.Assembly("a") / _model()
    xml = tmp_path / "out.xml"
    a.to_genie_xml(xml, streaming=True)
    text = xml.read_text()
    assert 'name="bm1"' in text and 'name="bm2"' in text
    assert 'name="bm3"' not in text
