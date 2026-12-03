"""A product the native reader reads as a shape keeps the property sets and material the file states.

The member scan returns property sets for every product, not only for the beams and plates it
rebuilds; a proxy read natively used to come back with empty metadata. Callers that look a shape
up by its ``Properties`` set (the topology read of a procedural model) need them."""

from __future__ import annotations

import pytest

import ada
from ada.api.shapes import ShapeProxy
from ada.cadit.ifc import backend as ib
from ada.cadit.ifc.read.native_members import native_members_available

pytestmark = pytest.mark.skipif(
    not ib.NativeIfcBackend().available() or not native_members_available(),
    reason="adacpp without the native IFC reader / member scan",
)


def _model():
    a = ada.Assembly("ShapePsets")
    p = a.add_part(ada.Part("Deck"))
    p.add_beam(ada.Beam("bm1", (0, 0, 0), (2, 0, 0), "IPE300", metadata={"props": {"FUNCTION": "primary"}}))
    p.add_shape(
        ada.PrimBox("box1", (3, 0, 0), (4, 1, 1), metadata={"Properties": {"FUNCTION": "eq", "NAME": "pump room"}})
    )
    return a


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_native_read_attaches_scan_psets_to_shapes(tmp_path, writer):
    if writer == "ifcopenshell":
        pytest.importorskip("ifcopenshell")
    path = tmp_path / f"shape_psets_{writer}.ifc"
    _model().to_ifc(path, file_obj_only=False, writer=writer)

    b = ada.from_ifc(path, reader="native")
    box = b.get_by_name("box1")
    assert isinstance(box, ShapeProxy)
    from ada.cadit.ifc.native_caps import writer_records_version

    if writer == "native" and writer_records_version() < 1:
        pytest.xfail("the native writer writes property sets on member records only (adacpp step 3)")
    assert box.metadata.get("Properties") == {"FUNCTION": "eq", "NAME": "pump room"}
    # The rebuilt member keeps its sets as before.
    assert b.get_by_name("bm1").metadata.get("props") == {"FUNCTION": "primary"}
