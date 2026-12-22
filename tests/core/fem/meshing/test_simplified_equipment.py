"""An equipment with a simplified representation (anything but ``AS_IS``) stands for its body, so the body -- its solid
shapes without a mass, at any depth below it -- is not meshed. Its beams and plates are.

``Part.to_fem_obj`` used to mesh it: the equipment's box became solid or shell elements with no connection to the
structure below, while the Genie XML writer left the same body out. Shapes with a mass are point masses and stay.
"""

from __future__ import annotations

import pytest

import ada
from ada.api.mass import MassPoint
from ada.api.spatial.eq_types import EquipRepr
from ada.fem import Mass
from ada.fem.formats import conversion_report
from ada.fem.utils import node_is_held

SIMPLIFIED = [r for r in EquipRepr if r != EquipRepr.AS_IS]


def _deck_with_equipment(eq_repr: EquipRepr) -> ada.Part:
    eq = ada.Equipment("eq", 500.0, (0, 0, 0.5), (1, 1, 0), 1, 1, 1, eq_repr=eq_repr)
    eq.add_shape(ada.PrimBox("body", (0.5, 0.5, 0.5), (1.5, 1.5, 1.5)))
    eq.add_mass(MassPoint("eq_mass", (0.9, 1.1, 0), 500.0))
    p = ada.Part("P")
    p.add_plate(ada.Plate("deck", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.01))
    p.add_part(eq)
    return p


def _mesh(eq_repr: EquipRepr):
    with conversion_report.collect() as rep:
        fem = _deck_with_equipment(eq_repr).to_fem_obj(0.5)
    return fem, [f for f in rep.findings if f.keyword == "Equipment"]


@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
def test_the_body_of_a_simplified_equipment_is_not_meshed(eq_repr):
    fem, findings = _mesh(eq_repr)

    assert max(n.z for n in fem.nodes) == pytest.approx(0.0)  # the deck alone, not the box standing over it
    assert [(f.kind, f.subject) for f in findings] == [("omitted", "eq")]


@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
def test_a_point_mass_of_a_simplified_equipment_is_kept(eq_repr):
    fem, _ = _mesh(eq_repr)

    assert [el.mass for el in fem.elements if isinstance(el, Mass)] == [500.0]


def test_the_body_of_an_as_is_equipment_is_meshed():
    fem, findings = _mesh(EquipRepr.AS_IS)

    assert max(n.z for n in fem.nodes) > 1.0
    assert findings == []


def _equipment(name: str, eq_repr: EquipRepr) -> ada.Equipment:
    return ada.Equipment(name, 500.0, (0, 0, 0.5), (1, 1, 0), 1, 1, 1, eq_repr=eq_repr)


def _deck() -> ada.Part:
    p = ada.Part("P")
    p.add_plate(ada.Plate("deck", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.01))
    return p


def _box(name: str) -> ada.PrimBox:
    return ada.PrimBox(name, (0.5, 0.5, 0.5), (1.5, 1.5, 1.5))


@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
@pytest.mark.parametrize(
    "child",
    [
        lambda eq_repr: ada.Part("sub"),
        lambda eq_repr: _equipment("sub", EquipRepr.AS_IS),
        lambda eq_repr: _equipment("sub", eq_repr),
    ],
    ids=["part", "as_is_equipment", "simplified_equipment"],
)
def test_a_body_further_down_in_a_simplified_equipment_is_not_meshed(eq_repr, child):
    p = _deck()
    eq = p.add_part(_equipment("eq", eq_repr))
    eq.add_shape(_box("body"))
    sub = eq.add_part(child(eq_repr))
    sub.add_shape(_box("sub_body"))

    with conversion_report.collect() as rep:
        fem = p.to_fem_obj(0.5)

    assert max(n.z for n in fem.nodes) == pytest.approx(0.0)
    findings = [(f.kind, f.subject, f.count) for f in rep.findings if f.keyword == "Equipment"]
    assert findings == [("omitted", "eq", 1)]  # the outermost simplified equipment, not one per level


@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
def test_the_frame_of_a_simplified_equipment_is_meshed_and_holds_its_mass(eq_repr):
    p = _deck()
    eq = p.add_part(_equipment("eq", eq_repr))
    apex = (1.0, 1.0, 1.0)
    for i, foot in enumerate([(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)]):
        eq.add_beam(ada.Beam(f"leg{i}", foot, apex, "IPE100"))
    eq.add_mass(MassPoint("eq_mass", apex, 500.0))

    with conversion_report.collect() as rep:
        fem = p.to_fem_obj(0.5)

    (mass,) = [el for el in fem.elements if isinstance(el, Mass)]
    (node,) = mass.nodes
    assert tuple(node.p) == pytest.approx(apex)
    assert node_is_held(node)
    assert [f for f in rep.findings if f.keyword == "Equipment"] == []


@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
def test_a_simplified_equipment_meshed_itself_has_its_body(eq_repr):
    eq = _deck().add_part(_equipment("eq", eq_repr))
    eq.add_shape(_box("body"))

    with conversion_report.collect() as rep:
        fem = eq.to_fem_obj(0.5)

    assert max(n.z for n in fem.nodes) == pytest.approx(1.5)
    assert [f for f in rep.findings if f.keyword == "Equipment"] == []
