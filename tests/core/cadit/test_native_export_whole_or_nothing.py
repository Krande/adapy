"""A native NGEOM export that cannot write everything leaves nothing at the destination.

The adacpp emitters write the file and report what they left out afterwards; a skipped solid fails
the native path so the caller can fall back to the Python writer. Written in place, the partial
file stayed at the destination (``Part.to_stp(dest, writer="native")`` left it there)."""

from __future__ import annotations

import pytest

import ada
from ada.cadit.ngeom import export
from ada.cadit.step import _native_audit

adacpp = pytest.importorskip("adacpp")
if not export.native_ngeom_writers_available():
    pytest.skip("adacpp NGEOM writers not available", allow_module_level=True)


def _part() -> ada.Part:
    return ada.Part("p") / ada.PrimBox("b", (0, 0, 0), (1, 1, 1))


def _partial_emitter(*a, **kw):
    path = next(x for x in a if isinstance(x, str) and "partial" in x)
    with open(path, "w") as fh:
        fh.write("half a file")
    return {"solids_skipped": 1, "faces_dropped": 0, "drop_reasons": {"test": 1}}


@pytest.mark.parametrize(
    "call, emitter",
    [
        (lambda p, out: export.native_to_stp(p, out / "m.stp"), "stream_ngeom_to_step"),
        (lambda p, out: export.native_to_ifc(p, out / "m.ifc"), "stream_ngeom_to_ifc"),
        (lambda p, out: export.native_to_glb(p, out / "m.glb"), "stream_ngeom_to_glb"),
        (lambda p, out: export.native_to_mesh(p, out / "m.stl", "stl"), "stream_ngeom_to_mesh"),
    ],
    ids=["step", "ifc", "glb", "stl"],
)
def test_a_skipped_solid_leaves_no_file(tmp_path, monkeypatch, call, emitter):
    if not hasattr(adacpp.cad, emitter):
        pytest.skip(f"adacpp has no {emitter}")
    monkeypatch.setattr(adacpp.cad, emitter, _partial_emitter)
    with pytest.raises(export.NativeExportUnsupported, match="skipped 1 solid"):
        call(_part(), tmp_path)
    assert list(tmp_path.iterdir()) == [], "neither the destination nor the temporary is left"


def test_an_existing_destination_is_kept_when_the_export_fails(tmp_path, monkeypatch):
    dest = tmp_path / "m.stp"
    dest.write_text("the last good export")
    monkeypatch.setattr(adacpp.cad, "stream_ngeom_to_step", _partial_emitter)
    with pytest.raises(export.NativeExportUnsupported):
        export.native_to_stp(_part(), dest)
    assert dest.read_text() == "the last good export"


def _b_rep_part() -> ada.Part:
    """A block as faces, the one form adacpp's emitter has never written as IFC does."""
    from ada.geom import Geometry
    from ada.geom.sweep_brep import extrusion_to_shell

    shell = extrusion_to_shell(ada.PrimExtrude("b", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0).solid_geom().geometry).outer
    return ada.Part("p") / ada.Shape("b", Geometry("b", shell))


def _solid_volumes(path) -> list[float]:
    return [
        adacpp.cad.volume(s)
        for r in adacpp.cad.read_step_shapes(path.read_bytes(), "M")
        for s in adacpp.cad.solids(r.shape)
    ]


def test_a_complete_export_lands_at_the_destination(tmp_path, monkeypatch):
    """With adacpp's own emitter. What the file is worth to a CAD kernel is asked of the build apart from this."""
    fault = _native_audit.native_ngeom_to_step_fault()
    monkeypatch.setattr(_native_audit, "native_ngeom_to_step_fault", lambda: None)
    dest = tmp_path / "out" / "m.stp"
    stats = export.native_to_stp(_b_rep_part(), dest)
    assert stats["solids_out"] == 1
    assert "MANIFOLD_SOLID_BREP(" in dest.read_text()
    if fault is None:
        assert _solid_volumes(dest) == pytest.approx([6.0])
    assert not stats.get("solids_skipped")
    assert dest.read_bytes().startswith(b"ISO-10303-21")
    assert [p.name for p in dest.parent.iterdir()] == ["m.stp"]


def test_solids_that_do_not_read_back_are_refused(tmp_path):
    """Either a CAD kernel finds the solid, or there is no file and an error that says why."""
    dest = tmp_path / "m.stp"
    try:
        export.native_to_stp(_b_rep_part(), dest)
    except export.NativeExportUnsupported as exc:
        assert "do not read back" in str(exc)
        assert list(tmp_path.iterdir()) == []
    else:
        assert _solid_volumes(dest) == pytest.approx([6.0])


def test_a_step_file_in_ifc_s_form_is_refused(tmp_path, monkeypatch):
    """An extrusion over a profile definition is IFC: OCC reads that file without a word and finds no solid. adacpp
    0.63.1 writes it so, a later one writes its faces, which are taken when the build is not refused for others."""
    from ada.cadit.step import _native_audit

    monkeypatch.setattr(_native_audit, "native_ngeom_to_step_fault", lambda: None)
    dest = tmp_path / "m.stp"
    dest.write_text("the last good export")
    try:
        export.native_to_stp(_part(), dest)
    except export.NativeExportUnsupported as exc:
        assert "PROFILE_DEF" in str(exc)
        assert dest.read_text() == "the last good export"
    else:
        assert _solid_volumes(dest) == pytest.approx([1.0])


def _ifc_writer():
    from ada.cadit.ifc.write import native_ifc_writer

    if not native_ifc_writer.native_ifc_writer_available():
        pytest.skip("adacpp IFC writer not available")
    return native_ifc_writer


def test_the_native_ifc_writer_refuses_a_model_it_cannot_write_whole(tmp_path, monkeypatch):
    """It used to skip such an object with a debug line and write the rest, and to_ifc(writer=
    "native") has no fallback: the IFC came out short with no error."""
    writer = _ifc_writer()
    part = ada.Part("p") / [ada.PrimBox("keep", (0, 0, 0), (1, 1, 1)), ada.PrimCyl("lost", (3, 0, 0), (3, 0, 1), 0.5)]

    def no_geometry(self):
        raise ValueError("no parametric geometry")

    monkeypatch.setattr(ada.PrimCyl, "solid_geom", no_geometry)
    dest = tmp_path / "m.ifc"
    with pytest.raises(export.NativeExportUnsupported, match=r"1 object\(s\).*lost \(PrimCyl\)"):
        writer.native_write_ifc(ada.Assembly("a") / part, dest)
    assert list(tmp_path.iterdir()) == []


def test_the_native_ifc_writer_checks_what_the_emitter_left_out(tmp_path, monkeypatch):
    writer = _ifc_writer()
    if not hasattr(adacpp.cad, "stream_ngeom_to_ifc"):
        pytest.skip("adacpp has no stream_ngeom_to_ifc")
    monkeypatch.setattr(adacpp.cad, "stream_ngeom_to_ifc", _partial_emitter)
    with pytest.raises(export.NativeExportUnsupported, match="left out 1 solid"):
        writer.native_write_ifc(ada.Assembly("a") / _part(), tmp_path / "m.ifc")
    assert list(tmp_path.iterdir()) == []


def test_the_native_ifc_writer_still_writes_a_model_it_can(tmp_path):
    writer = _ifc_writer()
    dest = tmp_path / "m.ifc"
    writer.native_write_ifc(ada.Assembly("a") / _part(), dest)
    assert dest.read_bytes().startswith(b"ISO-10303-21")
    assert [p.name for p in tmp_path.iterdir()] == ["m.ifc"]


def _refusing_ifc_emitter(monkeypatch) -> list[str]:
    if not hasattr(adacpp.cad, "stream_ngeom_to_ifc"):
        pytest.skip("adacpp has no stream_ngeom_to_ifc")
    calls: list[str] = []

    def emitter(records, out_path, *args, **kwargs):
        calls.append(out_path)
        return _partial_emitter(records, out_path, *args, **kwargs)

    monkeypatch.setattr(adacpp.cad, "stream_ngeom_to_ifc", emitter)
    return calls


def test_a_default_to_ifc_falls_back_to_ifcopenshell_when_the_native_writer_refuses(tmp_path, monkeypatch):
    """The native writer is the default writer: a model it would write only in part is written
    whole by the ifcopenshell writer instead, not refused."""
    _ifc_writer()
    pytest.importorskip("ifcopenshell")
    monkeypatch.delenv("ADAPY_IFC_BACKEND", raising=False)
    calls = _refusing_ifc_emitter(monkeypatch)
    dest = tmp_path / "m.ifc"
    (ada.Assembly("a") / _part()).to_ifc(dest)
    if not calls:
        pytest.skip("the native writer is not this model's default writer here")
    assert dest.read_bytes().startswith(b"ISO-10303-21")


def test_an_explicit_native_to_ifc_refuses_and_writes_nothing(tmp_path, monkeypatch):
    _ifc_writer()
    calls = _refusing_ifc_emitter(monkeypatch)
    dest = tmp_path / "m.ifc"
    with pytest.raises(export.NativeExportUnsupported, match="left out 1 solid"):
        (ada.Assembly("a") / _part()).to_ifc(dest, writer="native")
    assert calls
    assert not dest.exists()
