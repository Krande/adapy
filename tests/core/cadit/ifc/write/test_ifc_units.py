"""IFC write unit declarations and sizes across every write route and unit state."""

from __future__ import annotations

import re

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.unit
import numpy as np
import pytest

import ada
from ada.base.types import GeomRepr
from ada.base.units import Units
from ada.cadit.ifc.plan.units import IFC_SCALED_UNIT_TYPES

_BOX_SIDE_M = 1.0
_BOX_VOLUME_M3 = _BOX_SIDE_M**3
_BEAM_LEN_M = 2.0
_BEAM_W_M = 0.15
_BEAM_H_M = 0.30
# IPE300 nominal cross-section area (~5.38e-3 m^2) * 2 m length
_BEAM_VOLUME_M3 = 0.01076


def _mesh_box_and_volume(f: ifcopenshell.file, name: str | None = None) -> tuple[np.ndarray, float]:
    """World-coordinate bounding box (2x3, metres) and closed-mesh volume (m^3) via ifcopenshell."""
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    all_verts = []
    total_vol = 0.0
    for prod in f.by_type("IfcProduct"):
        if prod.Representation is None or prod.is_a("IfcOpeningElement"):
            continue
        if name is not None and prod.Name != name:
            continue
        geom = ifcopenshell.geom.create_shape(settings, prod).geometry
        verts = np.asarray(geom.verts, dtype=float).reshape(-1, 3)
        faces = np.asarray(geom.faces, dtype=int).reshape(-1, 3)
        all_verts.append(verts)
        tris = verts[faces]
        total_vol += float(abs(np.sum(np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2]))) / 6.0))
    pts = np.concatenate(all_verts, axis=0)
    return np.array([pts.min(axis=0), pts.max(axis=0)]), total_vol


def _assert_si_units(f: ifcopenshell.file, expected_mm: bool, *, require_all_three: bool) -> None:
    expected_prefix = "MILLI" if expected_mm else None
    si_by_type = {u.UnitType.upper(): u for u in f.by_type("IFCSIUNIT")}
    assert "LENGTHUNIT" in si_by_type
    assert si_by_type["LENGTHUNIT"].Prefix == expected_prefix
    for unit_type in IFC_SCALED_UNIT_TYPES:
        if require_all_three:
            assert unit_type in si_by_type, f"Missing {unit_type} in IFC file"
        if unit_type in si_by_type:
            assert si_by_type[unit_type].Prefix == expected_prefix, f"{unit_type} has wrong prefix"
    expected_scale = 0.001 if expected_mm else 1.0
    assert ifcopenshell.util.unit.calculate_unit_scale(f) == pytest.approx(expected_scale)


def _build_box_and_beam(
    build_units: Units | str,
    convert_to: Units | str | None = None,
    *,
    with_fem: bool = False,
) -> tuple[ada.Assembly, ada.PrimBox, ada.Beam]:
    u = Units.from_str(build_units) if isinstance(build_units, str) else build_units
    s = 1000.0 if u == Units.MM else 1.0
    box = ada.PrimBox("bx", (0.0, 0.0, 0.0), (_BOX_SIDE_M * s, _BOX_SIDE_M * s, _BOX_SIDE_M * s), units=build_units)
    beam = ada.Beam(
        "bm",
        (0.0, 2.0 * s, 0.0),
        (_BEAM_LEN_M * s, 2.0 * s, 0.0),
        "IPE300",
        mat="S355",
        units=build_units,
        metadata={"props": {"tag": "B1", "count": 3}},
    )
    part = ada.Part("p", units=build_units) / [box, beam]
    if with_fem:
        part.fem = beam.to_fem_obj(0.5 * s, "line")
    a = ada.Assembly("a", units=build_units) / part
    if convert_to is not None:
        a.units = convert_to
    return a, box, beam


def _write_route(a: ada.Assembly, box: ada.PrimBox, route: str, tmp_path) -> tuple[ifcopenshell.file, object]:
    dest = tmp_path / f"{route}.ifc"
    if route == "default":
        a.to_ifc(dest)
        return ifcopenshell.open(str(dest)), dest
    if route == "native":
        a.to_ifc(dest, writer="native")
        return ifcopenshell.open(str(dest)), dest
    if route == "ifcopenshell":
        a.to_ifc(dest, writer="ifcopenshell")
        return ifcopenshell.open(str(dest)), dest
    if route == "streaming":
        a.to_ifc(dest, streaming=True)
        return ifcopenshell.open(str(dest)), dest
    if route == "include_fem":
        a.to_ifc(dest, include_fem=True)
        return ifcopenshell.open(str(dest)), dest
    if route == "file_obj_only":
        f = a.to_ifc(file_obj_only=True)
        assert f is not None
        return f, None
    if route == "geom_repr_override":
        a.to_ifc(dest, geom_repr_override={box.guid: GeomRepr.SOLID})
        return ifcopenshell.open(str(dest)), dest
    raise ValueError(f"Unknown route: {route}")


_UNIT_CASES = [
    pytest.param("mm", None, True, id="built-mm-str"),
    pytest.param(Units.MM, None, True, id="built-mm-enum"),
    pytest.param("m", None, False, id="built-m-str"),
    pytest.param(Units.M, None, False, id="built-m-enum"),
    pytest.param("m", "mm", True, id="m-to-mm-str"),
    pytest.param(Units.M, Units.MM, True, id="m-to-mm-enum"),
    pytest.param("mm", "m", False, id="mm-to-m-str"),
    pytest.param(Units.MM, Units.M, False, id="mm-to-m-enum"),
]

_ALL_ROUTES = [
    "default",
    "native",
    "ifcopenshell",
    "streaming",
    "include_fem",
    "file_obj_only",
    "geom_repr_override",
]


@pytest.mark.parametrize("route", _ALL_ROUTES)
@pytest.mark.parametrize("build_units,convert_to,expect_mm", _UNIT_CASES)
def test_ifc_write_units_and_size_all_routes(tmp_path, route, build_units, convert_to, expect_mm):
    a, box, _ = _build_box_and_beam(build_units, convert_to, with_fem=(route == "include_fem"))
    f, _ = _write_route(a, box, route, tmp_path)

    _assert_si_units(f, expect_mm, require_all_three=(route not in ("default", "native")))

    box_bb, box_vol = _mesh_box_and_volume(f, "bx")
    np.testing.assert_allclose(box_bb[0], [0.0, 0.0, 0.0], atol=1e-4)
    np.testing.assert_allclose(box_bb[1], [_BOX_SIDE_M, _BOX_SIDE_M, _BOX_SIDE_M], atol=1e-4)
    assert box_vol == pytest.approx(_BOX_VOLUME_M3, rel=1e-3)

    bm_bb, bm_vol = _mesh_box_and_volume(f, "bm")
    bm_extents = bm_bb[1] - bm_bb[0]
    np.testing.assert_allclose(bm_extents, [_BEAM_LEN_M, _BEAM_W_M, _BEAM_H_M], atol=2e-3)
    assert bm_vol == pytest.approx(_BEAM_VOLUME_M3, rel=0.05)


def test_ifc_write_mm_non_geometry_and_fem(tmp_path):
    """Sections, custom property sets, materials, and FE node coordinates match the mm file unit."""
    a, _, beam = _build_box_and_beam(Units.MM, with_fem=True)
    orig_e = beam.material.model.E
    dest = tmp_path / "mm_full.ifc"
    a.to_ifc(dest, include_fem=True)

    f = ifcopenshell.open(str(dest))
    _assert_si_units(f, expected_mm=True, require_all_three=True)

    # FE structural curve member endpoints are in file units (mm) -> scale to metres gives [0, 2, 0]..[2, 2, 0]
    scale = ifcopenshell.util.unit.calculate_unit_scale(f)
    curve_members = f.by_type("IfcStructuralCurveMember")
    assert len(curve_members) > 0
    xs = []
    for cm in curve_members:
        for rep in cm.Representation.Representations:
            for item in rep.Items:
                for v in (item.EdgeStart, item.EdgeEnd):
                    xs.append(v.VertexGeometry.Coordinates[0] * scale)
    assert min(xs) == pytest.approx(0.0, abs=1e-4)
    assert max(xs) == pytest.approx(_BEAM_LEN_M, abs=1e-4)

    # Read back into mm and into m: section dims, metadata props, and material properties are preserved
    read_mm = ada.from_ifc(dest, units=Units.MM, reader="ifcopenshell")
    bm_mm = read_mm.get_by_name("bm")
    assert bm_mm.section.h == pytest.approx(300.0, rel=1e-3)
    assert bm_mm.section.w_top == pytest.approx(150.0, rel=1e-3)
    assert bm_mm.metadata["props"]["tag"] == "B1"
    assert bm_mm.metadata["props"]["count"] == 3
    assert bm_mm.material.model.E == pytest.approx(orig_e, rel=1e-3)

    read_m = ada.from_ifc(dest, units=Units.M, reader="ifcopenshell")
    bm_m = read_m.get_by_name("bm")
    assert bm_m.section.h == pytest.approx(0.30, rel=1e-3)
    assert bm_m.section.w_top == pytest.approx(0.15, rel=1e-3)


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_ifc_mm_roundtrip_both_readers_and_step(tmp_path, writer, reader, pinned_backend):
    """A model built in mm reads back at the same size and place with both readers, and exports to STEP."""
    a, _, _ = _build_box_and_beam(Units.MM)
    ifc_path = tmp_path / f"mm_{writer}.ifc"
    a.to_ifc(ifc_path, writer=writer)

    read_a = ada.from_ifc(ifc_path, reader=reader)
    to_m = 0.001 if read_a.units == Units.MM else 1.0
    objs = {obj.name: obj for obj in read_a.get_all_physical_objects()}
    assert "bx" in objs and "bm" in objs

    box_solid = objs["bx"].shape_global()
    assert pinned_backend.volume(box_solid) * (to_m**3) == pytest.approx(_BOX_VOLUME_M3, rel=1e-3)
    box_bb = np.asarray(pinned_backend.bounding_box(box_solid), dtype=float).reshape(2, 3) * to_m
    np.testing.assert_allclose(box_bb[0], [0.0, 0.0, 0.0], atol=1e-3)
    np.testing.assert_allclose(box_bb[1], [_BOX_SIDE_M, _BOX_SIDE_M, _BOX_SIDE_M], atol=1e-3)

    if writer == "ifcopenshell" and reader == "ifcopenshell":
        stp_path = tmp_path / "from_read.stp"
        read_a.to_stp(stp_path)
        stp_shapes = pinned_backend.read_step_shapes(stp_path.read_bytes(), "M")
        assert len(stp_shapes) == 2
        vols = sorted(pinned_backend.volume(s.shape) for s in stp_shapes)
        assert vols[0] == pytest.approx(_BEAM_VOLUME_M3, rel=0.05)
        assert vols[1] == pytest.approx(_BOX_VOLUME_M3, rel=1e-3)


def test_ifc_mixed_unit_child_converted_on_add(tmp_path):
    """Adding an object in m to an Assembly in mm converts it to mm and writes the right size."""
    box_m = ada.PrimBox("bx", (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), units=Units.M)
    a = ada.Assembly("a", units=Units.MM) / (ada.Part("p", units=Units.MM) / box_m)
    assert box_m.units == Units.MM

    dest = tmp_path / "mixed.ifc"
    a.to_ifc(dest, writer="ifcopenshell")
    f = ifcopenshell.open(str(dest))
    _assert_si_units(f, expected_mm=True, require_all_three=True)
    bb, vol = _mesh_box_and_volume(f, "bx")
    np.testing.assert_allclose(bb[1] - bb[0], [1.0, 1.0, 1.0], atol=1e-4)
    assert vol == pytest.approx(1.0, rel=1e-3)


def _normalize_spf(text: str) -> list[str]:
    """Strip entity ids, GUIDs, timestamps, and file names so two SPF files can be compared structurally."""
    lines = []
    for line in text.splitlines():
        if line.startswith(("FILE_NAME(", "/*", "ISO-10303", "HEADER;", "ENDSEC;", "DATA;", "END-ISO")):
            continue
        norm = re.sub(r"#\d+", "#N", line)
        norm = re.sub(r"'[0-9A-Za-z_$]{22}'", "'GUID'", norm)
        norm = re.sub(r"\b1[6789]\d{8}\b", "TIMESTAMP", norm)
        lines.append(norm)
    return sorted(lines)


def test_ifc_metre_model_unchanged_between_str_and_enum(tmp_path):
    """Metre models produce identical SI units and structure whether units are given as 'm' or Units.M."""
    a_str, _, _ = _build_box_and_beam("m")
    a_enum, _, _ = _build_box_and_beam(Units.M)

    p_str = tmp_path / "m_str.ifc"
    p_enum = tmp_path / "m_enum.ifc"
    a_str.to_ifc(p_str, writer="ifcopenshell")
    a_enum.to_ifc(p_enum, writer="ifcopenshell")

    assert _normalize_spf(p_str.read_text(encoding="utf-8")) == _normalize_spf(p_enum.read_text(encoding="utf-8"))
