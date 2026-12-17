"""A body the ACIS converter cannot convert is recorded in the conversion report, not just logged."""

import pytest

import ada
from ada.cadit.sat.parser.converter import AcisToAdaConverter
from ada.fem.formats import conversion_report


@pytest.fixture
def plate_sat(tmp_path):
    from ada.cadit.sat.write.writer import part_to_sat_writer

    p = tmp_path / "plate.sat"
    part_to_sat_writer(ada.Part("p") / ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01)).write(p)
    return p


def _acis_findings(report):
    return [f for f in report.of_kind(conversion_report.OMITTED) if f.stage == "ACIS reader"]


def test_a_failing_face_body_is_recorded(plate_sat, monkeypatch):
    def boom(self, body):
        raise ValueError("garbled shell")

    monkeypatch.setattr(AcisToAdaConverter, "convert_body", boom)
    with conversion_report.collect() as report:
        a = ada.from_acis(plate_sat)

    findings = _acis_findings(report)
    assert len(findings) >= 1
    assert findings[0].keyword == "ACIS body"
    assert "ValueError: garbled shell" in findings[0].reason
    assert findings[0].details["body_index"] is not None
    assert not [p for p in a.parts.values() if p.shapes]


def test_a_failing_wire_body_is_recorded_on_the_from_acis_path(plate_sat, monkeypatch):
    def boom(self, body):
        raise RuntimeError("broken wire chain")

    monkeypatch.setattr(AcisToAdaConverter, "_collect_body_wire_polylines", boom)
    with conversion_report.collect() as report:
        ada.from_acis(plate_sat)

    wire = [f for f in _acis_findings(report) if f.keyword == "ACIS wire body"]
    assert wire and "RuntimeError: broken wire chain" in wire[0].reason


def test_a_clean_import_records_nothing(plate_sat):
    with conversion_report.collect() as report:
        ada.from_acis(plate_sat)
    assert _acis_findings(report) == []


def test_wire_only_import_still_works(example_files):
    with conversion_report.collect() as report:
        a = ada.from_acis(example_files / "sat_files/single_beam_sesam.sat")
    assert _acis_findings(report) == []
    assert any(p.shapes for p in a.parts.values())
