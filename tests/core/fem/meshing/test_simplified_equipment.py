"""An equipment with a simplified representation (anything but ``AS_IS``) stands for its body, so the body is not meshed.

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
