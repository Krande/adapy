"""The beams of an equipment with a simplified representation are not written to Genie XML, and that is reported."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

import ada
from ada.api.spatial.eq_types import EquipRepr
from ada.fem.formats import conversion_report

SIMPLIFIED = [r for r in EquipRepr if r != EquipRepr.AS_IS]


def _write(tmp_path, streaming: bool, eq_repr: EquipRepr, n_beams: int):
    eq = ada.Equipment("eq", 500.0, (0, 0, 0.5), (1, 1, 0), 1, 1, 1, eq_repr=eq_repr, load_case_ref="lc1")
    for i in range(n_beams):
        eq.add_beam(ada.Beam(f"eq_bm{i}", (0, i, 0), (1, i, 0), "IPE100"))
    part = ada.Part("P") / [eq]
    part.add_beam(ada.Beam("deck_bm", (0, 0, -1), (1, 0, -1), "IPE100"))
    xml_file = tmp_path / "model.xml"

    with conversion_report.collect() as report:
        (ada.Assembly("A") / part).to_genie_xml(xml_file, streaming=streaming)

    beams = {el.get("name") for el in ET.parse(xml_file).getroot().iter("straight_beam")}
    return beams, [f for f in report.findings if f.keyword == "Equipment"]


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("eq_repr", SIMPLIFIED)
def test_the_beams_of_a_simplified_equipment_are_reported_once(tmp_path, streaming, eq_repr):
    beams, findings = _write(tmp_path, streaming, eq_repr, 3)

    assert beams == {"deck_bm"}
    assert [(f.kind, f.subject, f.count, f.details) for f in findings] == [("omitted", "eq", 1, {"beams": 3})]


@pytest.mark.parametrize("streaming", [False, True])
def test_the_beams_of_an_as_is_equipment_are_written(tmp_path, streaming):
    beams, findings = _write(tmp_path, streaming, EquipRepr.AS_IS, 2)

    assert beams == {"deck_bm", "eq_bm0", "eq_bm1"}
    assert findings == []


@pytest.mark.parametrize("streaming", [False, True])
def test_a_simplified_equipment_without_beams_is_not_reported(tmp_path, streaming):
    beams, findings = _write(tmp_path, streaming, EquipRepr.FOOTPRINT_MASS, 0)

    assert beams == {"deck_bm"}
    assert findings == []
