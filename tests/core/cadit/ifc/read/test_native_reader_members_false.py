"""Reading IFC natively with ``members=False`` preserves property sets and materials on all products.

When ``native_read_ifc_into(..., members=False)`` keeps every product as a shape, both non-member
products (such as ``IfcBuildingElementProxy``) and structural members read as shapes must keep
their scanned IFC property sets (``metadata``) and ``material``, including when the member scan
returns incomplete records lacking ``cuts``.
"""

from __future__ import annotations

import pytest

import ada
from ada.api.primitives import Shape
from ada.api.shapes import ShapeProxy
from ada.cadit.ifc import backend as ib
from ada.cadit.ifc.native_caps import writer_records_version
from ada.cadit.ifc.read import native_members
from ada.cadit.ifc.read.native_reader import native_read_ifc_into
from ada.config import Config
from ada.materials.metals import CarbonSteel

pytestmark = pytest.mark.skipif(
    not ib.NativeIfcBackend().available() or not native_members.native_members_available(),
    reason="adacpp without the native IFC reader / member scan",
)


def _model() -> ada.Assembly:
    a = ada.Assembly("MembersFalseMetadata")
    p = a.add_part(ada.Part("Deck"))
    beam_mat = ada.Material("S420", CarbonSteel("S420"))
    box_mat = ada.Material("MatBox", CarbonSteel("S420", rho=2700.0))
    p.add_beam(
        ada.Beam(
            "bm1",
            (0, 0, 0),
            (2, 0, 0),
            "IPE300",
            mat=beam_mat,
            metadata={"props": {"FUNCTION": "primary"}},
        )
    )
    p.add_shape(
        ada.PrimBox(
            "box1",
            (3, 0, 0),
            (4, 1, 1),
            material=box_mat,
            metadata={"Properties": {"FUNCTION": "eq", "NAME": "pump room"}},
        )
    )
    return a


@pytest.fixture(params=[True, False], ids=["lazy", "eager"])
def lazy(request):
    before = Config().cad_lazy_shape_store
    Config().update_config_globally("cad_lazy_shape_store", request.param)
    try:
        yield request.param
    finally:
        Config().update_config_globally("cad_lazy_shape_store", before)


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_members_false_preserves_metadata_and_material(tmp_path, writer, lazy):
    if writer == "ifcopenshell":
        pytest.importorskip("ifcopenshell")
    if writer == "native" and writer_records_version() < 1:
        pytest.skip("native IFC writer does not write product property sets and materials")

    path = tmp_path / f"members_false_{writer}.ifc"
    _model().to_ifc(path, file_obj_only=False, writer=writer)

    asm_shapes = ada.Assembly("ShapesOnly")
    native_read_ifc_into(asm_shapes, path, members=False)

    box = asm_shapes.get_by_name("box1")
    beam = asm_shapes.get_by_name("bm1")
    if lazy:
        assert isinstance(box, ShapeProxy)
        assert isinstance(beam, ShapeProxy)
    else:
        assert type(box) is Shape
        assert type(beam) is Shape

    # Both non-member and member products keep their IFC property sets and named materials.
    assert box.metadata.get("Properties") == {"FUNCTION": "eq", "NAME": "pump room"}
    assert box.material.name == "MatBox"
    assert box.material.model.rho == pytest.approx(2700.0)
    assert beam.metadata.get("props") == {"FUNCTION": "primary"}
    assert beam.material.name == "S420"

    # IFC classes are still recorded for all scanned products.
    assert asm_shapes._native_ifc_classes[box.guid] == "IFCBUILDINGELEMENTPROXY"
    assert asm_shapes._native_ifc_classes[beam.guid] == "IFCBEAM"

    # Parity with members=True on the native reader (and with ifcopenshell when available).
    asm_members = ada.from_ifc(path, reader="native")
    ref_box = asm_members.get_by_name("box1")
    ref_beam = asm_members.get_by_name("bm1")
    assert box.metadata == ref_box.metadata
    assert box.material.name == ref_box.material.name
    assert beam.metadata == ref_beam.metadata
    assert beam.material.name == ref_beam.material.name

    if ib.IfcOpenShellBackend().available():
        asm_ios = ada.from_ifc(path, reader="ifcopenshell")
        assert box.metadata == asm_ios.get_by_name("box1").metadata
        assert beam.metadata == asm_ios.get_by_name("bm1").metadata
        assert beam.material.name == asm_ios.get_by_name("bm1").material.name


def test_members_false_incomplete_scan_preserves_metadata_and_material(tmp_path, monkeypatch):
    if writer_records_version() < 1:
        pytest.importorskip("ifcopenshell")
        writer = "ifcopenshell"
    else:
        writer = "native"

    path = tmp_path / "incomplete_scan.ifc"
    _model().to_ifc(path, file_obj_only=False, writer=writer)

    real_scan = native_members.scan_ifc_members

    def _scan_without_cuts(ifc_file):
        for rec in real_scan(ifc_file):
            stripped = dict(rec)
            stripped.pop("cuts", None)
            yield stripped

    monkeypatch.setattr(native_members, "scan_ifc_members", _scan_without_cuts)

    asm = ada.Assembly("IncompleteScan")
    native_read_ifc_into(asm, path, members=False)

    box = asm.get_by_name("box1")
    beam = asm.get_by_name("bm1")
    assert isinstance(box, ShapeProxy)
    assert isinstance(beam, ShapeProxy)
    assert box.metadata.get("Properties") == {"FUNCTION": "eq", "NAME": "pump room"}
    assert box.material.name == "MatBox"
    assert box.material.model.rho == pytest.approx(2700.0)
    assert beam.metadata.get("props") == {"FUNCTION": "primary"}
    assert beam.material.name == "S420"
