"""A product the export plan cannot describe makes the native IFC writer refuse the model (so
``to_ifc`` falls back to the ifcopenshell writer) unless the caller opts into a tolerant write,
which lists the left-out products in its report."""

from __future__ import annotations

import pytest

import ada
from ada.cadit.ifc.write.native_ifc_writer import native_ifc_writer_available
from ada.cadit.ngeom.export import NativeExportUnsupported

pytestmark = pytest.mark.skipif(not native_ifc_writer_available(), reason="adacpp without the native IFC writer")


def _model():
    box = ada.PrimBox("box", (0, 0, 0), (1, 1, 1))
    other = ada.PrimBox("other", (2, 2, 2), (3, 3, 3))
    return ada.Assembly("a") / (ada.Part("p") / [box, other])


@pytest.fixture
def plan_cannot_describe_other(monkeypatch):
    import ada.cadit.ifc.plan.model as plan_model

    real = plan_model._product

    def _product(obj, schema, parent_guid):
        if getattr(obj, "name", None) == "other":
            raise ValueError("cannot describe this one")
        return real(obj, schema, parent_guid)

    monkeypatch.setattr(plan_model, "_product", _product)


def _ifc_products(path) -> set[str]:
    ifcopenshell = pytest.importorskip("ifcopenshell")
    return {p.Name for p in ifcopenshell.open(str(path)).by_type("IfcBuildingElementProxy")}


def test_native_writer_refuses_a_model_with_plan_skips(tmp_path, plan_cannot_describe_other):
    from ada.cadit.ifc.write.native_ifc_writer import native_write_ifc

    dst = tmp_path / "m.ifc"
    with pytest.raises(NativeExportUnsupported, match="other: ValueError: cannot describe this one"):
        native_write_ifc(_model(), dst)
    assert not dst.exists()


def test_tolerant_write_reports_the_skips(tmp_path, plan_cannot_describe_other):
    from ada.cadit.ifc.write.native_ifc_writer import native_write_ifc

    dst = tmp_path / "m.ifc"
    stats = native_write_ifc(_model(), dst, tolerant=True)
    assert stats["plan_skipped"] == [{"name": "other", "reason": "ValueError: cannot describe this one"}]
    assert _ifc_products(dst) == {"box"}


def test_to_ifc_falls_back_to_the_ifcopenshell_writer(tmp_path, monkeypatch, plan_cannot_describe_other):
    from ada.cadit.ifc.backend import OP_WRITE, IfcOpenShellBackend, select_ifc_backend

    monkeypatch.delenv("ADAPY_IFC_BACKEND", raising=False)
    if select_ifc_backend(operation=OP_WRITE).name != "native" or not IfcOpenShellBackend().available():
        pytest.skip("needs the native writer as the default and ifcopenshell installed")

    dst = tmp_path / "m.ifc"
    _model().to_ifc(dst)
    assert _ifc_products(dst) == {"box", "other"}
