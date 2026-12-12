"""The native IFC reader says what it left out.

``IfcNgeomStream`` counts the products it could not turn into geometry (``products_skipped``); the
reader never read the count, so a model read natively could be short of products with no sign."""

from __future__ import annotations

import pytest

import ada
from ada.cadit.ifc.read import native_reader
from ada.fem.formats import conversion_report

adacpp = pytest.importorskip("adacpp")
if not native_reader.native_adacpp_ifc_available():
    pytest.skip("adacpp IfcNgeomStream not available", allow_module_level=True)


class _SkippingStream:
    """A stream that read a file of 3 products and could build none of them."""

    unit_scale = 1.0
    products_total = 3
    products_skipped = 3

    def __init__(self, path):
        self.path = path

    def __iter__(self):
        return iter(())


def test_skipped_products_are_reported_and_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(adacpp.cad, "IfcNgeomStream", _SkippingStream)
    a = ada.Assembly("a")
    with conversion_report.collect() as report:
        native_reader.native_read_ifc_into(a, tmp_path / "m.ifc", members=False)
    (finding,) = [f for f in report.findings if f.stage == "native IFC reader"]
    assert finding.kind == conversion_report.OMITTED
    assert finding.count == 3
    assert "3 of 3 product(s) not read" in finding.reason
    assert a._native_ifc_read_stats == {"products_total": 3, "products_skipped": 3, "undecodable": 0}


def test_a_complete_read_reports_nothing(tmp_path):
    from ada.cadit.ifc.write.native_ifc_writer import (
        native_ifc_writer_available,
        native_write_ifc,
    )

    if not native_ifc_writer_available():
        pytest.skip("adacpp IFC writer not available")
    src = tmp_path / "m.ifc"
    native_write_ifc(ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("b", (0, 0, 0), (1, 1, 1))), src)
    a = ada.Assembly("read")
    with conversion_report.collect() as report:
        n = native_reader.native_read_ifc_into(a, src, members=False)
    assert n == 1
    assert not [f for f in report.findings if f.stage == "native IFC reader"]
    assert a._native_ifc_read_stats["products_skipped"] == 0
