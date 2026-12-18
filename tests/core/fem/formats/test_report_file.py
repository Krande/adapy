"""``from_fem`` / ``to_fem`` with ``report_file``: the conversion report written where asked.

A library caller gets the same structured record ``ada convert`` writes -- every keyword the
reader left unread, every construct the writer could not express -- without running the CLI or
opening a collector themselves.
"""

from __future__ import annotations

import json

import pytest

import ada
from ada.fem.formats import conversion_report
from ada.fem.formats.conversion_report import STATUS_COMPLETED, STATUS_WITH_OMISSIONS

DECK = """*Heading
a deck with one keyword no reader handles
*Node
1, 0., 0., 0.
2, 1., 0., 0.
3, 1., 1., 0.
*Element, type=S3, elset=plate
1, 1, 2, 3
*Material, name=steel
*Elastic
2.1e11, 0.3
*Density
7850.,
*Shell Section, elset=plate, material=steel
0.01, 5
*Radiation View Factor
"""


def _deck(tmp_path):
    path = tmp_path / "deck.inp"
    path.write_text(DECK)
    return path


def _read(path):
    return json.loads(path.read_text())


def test_from_fem_writes_what_the_reader_left_out(tmp_path):
    report = tmp_path / "out" / "read.json"
    ada.from_fem(_deck(tmp_path), "abaqus", report_file=report)

    data = _read(report)
    assert data["status"] == STATUS_WITH_OMISSIONS
    assert data["input"] == [str((tmp_path / "deck.inp").resolve())]
    assert any(f["keyword"] == "*RADIATION VIEW FACTOR" for f in data["findings"])


def test_to_fem_writes_what_the_writer_left_out(tmp_path):
    a = ada.from_fem(_deck(tmp_path), "abaqus")
    a.get_all_parts_in_assembly()[0].fem.sections[0].thickness = 0.0  # no Abaqus form
    report = tmp_path / "write.json"
    a.to_fem("m", "abaqus", scratch_dir=tmp_path, overwrite=True, report_file=report)

    data = _read(report)
    assert data["to_format"] == "abaqus"
    assert any(f["kind"] == "omitted" and f["stage"] == "abaqus writer" for f in data["findings"])


def test_a_clean_conversion_still_writes_a_report_saying_so(tmp_path):
    a = ada.from_fem(_deck(tmp_path), "abaqus")
    report = tmp_path / "clean.json"
    a.to_fem("m", "calculix", scratch_dir=tmp_path, overwrite=True, report_file=report)
    data = _read(report)
    assert data["status"] == STATUS_COMPLETED
    assert not [f for f in data["findings"] if f["kind"] != "note"]


def test_an_enclosing_collector_still_sees_the_findings(tmp_path):
    """``ada convert`` collects around the whole conversion; a report file must not take the
    findings away from it."""
    with conversion_report.collect() as outer:
        ada.from_fem(_deck(tmp_path), "abaqus", report_file=tmp_path / "r.json")
    assert any(f.keyword == "*RADIATION VIEW FACTOR" for f in outer.findings)


def test_a_conversion_that_fails_still_writes_what_it_found(tmp_path):
    bad = tmp_path / "bad.inp"
    bad.write_text(
        DECK.replace("*Element, type=S3, elset=plate\n1, 1, 2, 3", "*Element, type=S3, elset=plate\n1, 1, 2, 99")
    )
    report = tmp_path / "bad.json"
    with pytest.raises(Exception):
        ada.from_fem(bad, "abaqus", report_file=report)
    data = _read(report)
    assert "99" in data["error"]  # the element's missing node, as the exception said it
    assert isinstance(data["findings"], list)


def test_a_reused_run_still_writes_a_report_saying_so(tmp_path, monkeypatch):
    """With ``overwrite=False`` and the result of a finished run in place, to_fem reads that result
    back. The report is written on that path too, replacing whatever an earlier call left there."""
    from ada.api.spatial.assembly import FemJob
    from ada.fem.formats.general import FEATypes
    from ada.fem.formats.utils import default_fem_res_path

    a = ada.from_fem(_deck(tmp_path), "abaqus")
    res_path = default_fem_res_path("m", scratch_dir=tmp_path)[FEATypes.ABAQUS]
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_bytes(b"a finished run's result")  # Abaqus runs are not judged before reuse
    reused = object()
    monkeypatch.setattr(FemJob, "read", lambda self, executed: reused)

    report = tmp_path / "reused.json"
    report.write_text('{"status": "stale"}')
    assert a.to_fem("m", "abaqus", scratch_dir=tmp_path, overwrite=False, report_file=report) is reused

    data = _read(report)
    assert data["status"] != "stale"
    assert data["to_format"] == "abaqus"
    (note,) = [f for f in data["findings"] if f["keyword"] == "reused result"]
    assert note["kind"] == "note"


def _beam_model():
    a = ada.Assembly("A")
    p = ada.Part("P")
    a.add_part(p)
    bm = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE300")
    p.add_beam(bm)
    p.fem = bm.to_fem_obj(0.5, "line")
    return a


def test_to_fem_records_a_refused_format_in_the_report(tmp_path):
    report = tmp_path / "write.json"
    report.write_text('{"stale": true}')
    with pytest.raises(ValueError, match="No FEM writer"):
        _beam_model().to_fem("m", "xdmf", scratch_dir=tmp_path, report_file=report)
    data = _read(report)
    assert "stale" not in data
    assert "No FEM writer" in data["error"]


def test_to_fem_records_a_failed_earlier_run_in_the_report(tmp_path, monkeypatch):
    from ada.fem.exceptions.fea_execution import FEASolveFailed
    from ada.fem.formats import execute as execute_module
    from ada.fem.formats.utils import default_fem_res_path

    res = default_fem_res_path("m", scratch_dir=tmp_path)[ada.fem.formats.general.FEATypes.CALCULIX]
    res.parent.mkdir(parents=True)
    res.write_text("partial")

    def failed(name, fem_format, scratch_dir):
        raise FEASolveFailed("calculix", "spooles_singular", res)

    monkeypatch.setattr(execute_module, "check_previous_run", failed)
    report = tmp_path / "write.json"
    report.write_text('{"stale": true}')
    with pytest.raises(FEASolveFailed):
        _beam_model().to_fem("m", "calculix", scratch_dir=tmp_path, report_file=report)
    data = _read(report)
    assert "stale" not in data
    assert "spooles_singular" in data["error"]
