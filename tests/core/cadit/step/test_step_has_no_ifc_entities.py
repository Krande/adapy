"""No route writes IFC's form of a solid (an extrusion over a profile definition) to a STEP file. Each file is read
back by the CAD kernel, and every solid held against the source: such a file reads as one without solids."""

from __future__ import annotations

import math

import pytest

import ada
from ada.cad import active_backend
from ada.cadit.step._native_audit import ifc_entity_in_step

VOLUMES = {"box": 1.0, "tall": 2.0, "plate": 0.02}


def _model():
    plate = ada.Plate("plate", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(6, 0, 0))
    boxes = [ada.PrimBox("box", (0, 0, 0), (1, 1, 1)), ada.PrimBox("tall", (3, 0, 0), (4, 1, 2))]
    return ada.Assembly("a") / (ada.Part("p") / [*boxes, plate])


def _solids(path):
    backend = active_backend()
    read = backend.read_step_shapes(path.read_bytes(), "M")
    return sorted(backend.volume(s) for d in read for s in backend.solids(d.shape))


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("#1=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#2);", "ARBITRARY_CLOSED_PROFILE_DEF"),
        ("#1 = ARBITRARY_PROFILE_DEF_WITH_VOIDS (.AREA.,'',#2,(#3));", "ARBITRARY_PROFILE_DEF_WITH_VOIDS"),
        ("#1=MANIFOLD_SOLID_BREP('A_PROFILE_DEF(',#2);", None),
    ],
)
def test_ifc_entities_are_told_apart(tmp_path, monkeypatch, text, found):
    import ada.cadit.step._native_audit as audit

    path = tmp_path / "a.stp"
    path.write_text(
        "ISO-10303-21;\n" + "#9=DIRECTION('',(0.,0.,1.));\n" * 40 + text + "\n" + "#8=LINE('',#1,#2);\n" * 40
    )
    for chunk in (4096, 150, 131):  # an entity may lie across two chunks
        monkeypatch.setattr(audit, "_CHUNK", chunk)
        assert ifc_entity_in_step(path) == found


@pytest.mark.adacpp
@pytest.mark.parametrize("writer", ["stream", "occ"])
def test_a_model_keeps_its_solids(tmp_path, writer):
    out = tmp_path / "out.stp"
    _model().to_stp(out, writer=writer)

    assert _solids(out) == pytest.approx(sorted(VOLUMES.values()), rel=1e-6)
    assert ifc_entity_in_step(out) is None


@pytest.mark.adacpp
def test_an_ifc_file_keeps_its_solids(tmp_path):
    from ada.comms.rest.converters.step_stream import _via_ifc_to_step

    _model().to_ifc(tmp_path / "in.ifc")
    out = _via_ifc_to_step(tmp_path / "in.ifc", lambda *a: None)
    try:
        assert _solids(out) == pytest.approx(sorted(VOLUMES.values()), rel=1e-6)
        assert ifc_entity_in_step(out) is None
    finally:
        out.unlink()


@pytest.mark.adacpp
def test_a_genie_xml_file_keeps_its_solids(tmp_path):
    from ada.comms.rest.converters.mesh_step import _via_ada_to_step

    beam = ada.Beam("beam", (0, 0, 0), (2, 0, 0), "TUB300x20")
    plate = ada.Plate("plate", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(6, 0, 0))
    source = ada.Assembly("a") / (ada.Part("p") / [beam, plate])
    source.to_genie_xml(tmp_path / "in.xml")
    out = _via_ada_to_step(tmp_path / "in.xml", ".xml", lambda *a: None)
    try:
        tube = math.pi * (0.3**2 - 0.28**2) * 2.0  # stated by its radius
        assert _solids(out) == pytest.approx(sorted([tube, 0.02]), rel=1e-6)
        assert ifc_entity_in_step(out) is None
    finally:
        out.unlink()
