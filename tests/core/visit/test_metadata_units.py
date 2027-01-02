"""Viewer metadata (:mod:`ada.api.object_metadata`) and design statistics
(:mod:`ada.visit.scene_handling.scene_from_part`) emit section dimensions, plate thicknesses, and
weld sizes in metres (SI) and material values in SI (Pa, kg/m^3), matching ``ObjectMetadataPanel``."""

from __future__ import annotations

import json

import pytest

import ada
from ada.api.connections import Connection
from ada.api.connections.library import _joint_properties
from ada.api.curves import CurvePoly2d
from ada.api.member_dict import beam_from_metadata, section_from_dict
from ada.api.object_metadata import beam_metadata, plate_metadata, section_to_dict
from ada.base.units import Units
from ada.sections.categories import BaseTypes
from ada.visit.scene_handling.scene_from_part import (
    _build_design_stats,
    _weld_metadata,
    build_design_data_extension,
)


def _rounded_poly_box(scale: float, units: str) -> ada.Section:
    w, h, t, r = 0.2 * scale, 0.3 * scale, 0.01 * scale, 0.02 * scale
    hw, hh = w / 2, h / 2
    iw, ih = hw - t, hh - t
    outer = CurvePoly2d(
        [(-hw, -hh, r), (hw, -hh, r), (hw, hh, r), (-hw, hh, r)],
        origin=(0, 0, 0),
        xdir=(1, 0, 0),
        normal=(0, 0, 1),
    )
    inner = CurvePoly2d(
        [(-iw, -ih, r - t), (iw, -ih, r - t), (iw, ih, r - t), (-iw, ih, r - t)],
        origin=(0, 0, 0),
        xdir=(1, 0, 0),
        normal=(0, 0, 1),
    )
    return ada.Section("RHS_poly", sec_type=BaseTypes.POLY, outer_poly=outer, inner_poly=inner, units=units)


def test_section_to_dict_emits_metres_for_mm_sections():
    sec_m = ada.Section("s", "BOX", h=0.3, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.012, t_fbtn=0.012, r=0.018)
    sec_m.r_inner = 0.01
    sec_mm = sec_m.copy_to("s")
    sec_mm.units = "mm"

    dm = section_to_dict(sec_m)
    dmm = section_to_dict(sec_mm)
    for key in ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "r_inner"):
        assert dmm[key] == pytest.approx(dm[key], rel=1e-6)

    ipe_m = ada.Section("IPE300", from_str="IPE300")
    ipe_mm = ada.Section("IPE300", from_str="IPE300", units=ada.Units.MM)
    assert section_to_dict(ipe_mm)["h"] == pytest.approx(section_to_dict(ipe_m)["h"], rel=1e-6)
    assert section_to_dict(ipe_mm)["h"] == pytest.approx(0.3, rel=1e-6)


def test_poly_section_to_dict_emits_metres_and_roundtrips_for_mm():
    sec_m = _rounded_poly_box(1.0, "m")
    sec_mm = _rounded_poly_box(1000.0, "mm")

    dm = section_to_dict(sec_m)
    dmm = section_to_dict(sec_mm)
    for key in ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r"):
        assert dmm[key] == pytest.approx(dm[key], rel=1e-6)
    assert dmm["outer"] == dm["outer"]
    assert dmm["inner"] == dm["inner"]

    rebuilt = section_from_dict(dmm)
    assert float(rebuilt.properties.Ax) == pytest.approx(float(sec_m.properties.Ax), rel=1e-4)


def test_plate_and_weld_metadata_emit_metres_for_mm_objects():
    pl_mm = ada.Plate("pl1", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, units="mm")
    pm = plate_metadata(pl_mm.name, pl_mm.t, pl_mm.material, units=pl_mm.units)
    assert pm["thickness"] == pytest.approx(0.01, rel=1e-6)

    bm1 = ada.Beam("a", (0, 0, 0), (2000, 0, 0), "IPE300", units="mm")
    bm2 = ada.Beam("b", (2000, 0, 0), (2000, 0, 1000), "IPE300", units="mm")
    w = ada.Weld(
        "w1",
        p1=(2000, 0, 0),
        p2=(2000, 0, 500),
        weld_type="FILLET",
        members=[bm1, bm2],
        throat=5.0,
        xdir=(0, 1, 0),
        units="mm",
    )
    wm = _weld_metadata(w)
    assert wm["throat"] == pytest.approx(0.005, rel=1e-6)
    assert wm["length"] == pytest.approx(0.5, rel=1e-6)
    assert wm["at"] == pytest.approx([2000.0, 0.0, 250.0])


def test_design_extension_metadata_and_stats_match_between_m_and_mm():
    def _make(units: str) -> ada.Assembly:
        s = 1000.0 if units == "mm" else 1.0
        bm = ada.Beam("bm1", (0, 0, 0), (2 * s, 0, 0), "IPE300", mat="S355", units=units)
        pl = ada.Plate("pl1", [(0, 0), (1 * s, 0), (1 * s, 1 * s), (0, 1 * s)], 0.01 * s, mat="S355", units=units)
        return ada.Assembly("a", units=units) / (ada.Part("p", units=units) / [bm, pl])

    ext_m = build_design_data_extension(_make("m"), face_nodes=[])
    ext_mm = build_design_data_extension(_make("mm"), face_nodes=[])

    # Beam metadata: section in metres, material in SI, mass in kg
    bm_m = ext_m.object_metadata["bm1"]
    bm_mm = ext_mm.object_metadata["bm1"]
    assert bm_mm["section"]["h"] == pytest.approx(bm_m["section"]["h"], rel=1e-6)
    assert bm_mm["material"]["E"] == pytest.approx(2.1e11)
    assert bm_mm["material"]["sig_y"] == pytest.approx(355e6)
    assert bm_mm["material"]["rho"] == pytest.approx(7850.0)
    assert bm_mm["mass"] == pytest.approx(bm_m["mass"], rel=1e-4)

    # Plate metadata: thickness in metres, material in SI, mass in kg
    pl_m = ext_m.object_metadata["pl1"]
    pl_mm = ext_mm.object_metadata["pl1"]
    assert pl_mm["thickness"] == pytest.approx(0.01, rel=1e-6)
    assert pl_mm["mass"] == pytest.approx(pl_m["mass"], rel=1e-4)

    # Design stats: total mass in kg matches m model; COG in model coordinates
    assert ext_mm.stats.cog_mass.total_mass == pytest.approx(ext_m.stats.cog_mass.total_mass, rel=1e-6)
    assert ext_mm.stats.cog_mass.x == pytest.approx(ext_m.stats.cog_mass.x * 1000.0, rel=1e-6)
    assert ext_mm.stats.cog_mass.y == pytest.approx(ext_m.stats.cog_mass.y * 1000.0, rel=1e-6)
    assert ext_mm.stats.cog_mass.z == pytest.approx(ext_m.stats.cog_mass.z * 1000.0, rel=1e-6)


def test_mm_beam_metadata_roundtrips_through_beam_from_metadata():
    bm_m = ada.Beam("bm_m", (0, 0, 0), (2, 0, 0), "IPE300")
    assert "units" not in beam_metadata(bm_m.name, bm_m.section, bm_m.material, beam=bm_m)

    sec = ada.Section(
        "BOX300x200",
        "BOX",
        h=300.0,
        w_top=200.0,
        w_btn=200.0,
        t_w=10.0,
        t_ftop=12.0,
        t_fbtn=12.0,
        units=Units.MM,
    )
    bm = ada.Beam("bm_mm", (0, 0, 0), (2000, 0, 0), sec, mat="S355", units="mm")
    cut = ada.PrimBox("cut1", (500, -150, -150), (1000, 150, 150), units="mm")
    bm.add_boolean(cut)

    meta = beam_metadata(bm.name, bm.section, bm.material, beam=bm)
    assert meta["units"] == "mm"
    assert meta["section"]["h"] == pytest.approx(0.3, rel=1e-6)
    assert meta["axis"]["n2"] == [2000.0, 0.0, 0.0]

    rebuilt = beam_from_metadata(json.loads(json.dumps(meta)))
    assert rebuilt.units == Units.MM
    assert rebuilt.length == pytest.approx(2000.0, rel=1e-6)
    assert rebuilt.section.units == Units.MM
    assert rebuilt.section.h == pytest.approx(300.0, rel=1e-6)
    assert rebuilt.get_mass() == pytest.approx(bm.get_mass(), rel=1e-6)
    assert len(rebuilt.booleans) == 1
    b = rebuilt.booleans[0]
    assert b.units == Units.MM
    assert b.primitive.units == Units.MM
    assert b.primitive.p1.tolist() == pytest.approx([500.0, -150.0, -150.0])
    assert b.primitive.p2.tolist() == pytest.approx([1000.0, 150.0, 150.0])


def test_joint_properties_emits_metres_for_mm_connection():
    conn = Connection("conn_mm", units="mm")
    bm = ada.Beam("sample_beam", (0, 0, 0), (2000, 0, 0), "IPE300", units="mm")
    pl = ada.Plate("sample_plate", [(0, 0), (500, 0), (500, 500), (0, 500)], 10.0, units="mm")
    conn.add_beam(bm)
    conn.add_plate(pl)

    props = _joint_properties(conn, ["beam", "plate"], {})
    by_name = {m["name"]: m for m in props["members"]}
    assert by_name["sample_beam"]["length"] == pytest.approx(2.0, rel=1e-6)
    assert by_name["sample_beam"]["section"]["h"] == pytest.approx(0.3, rel=1e-6)
    assert by_name["sample_plate"]["thickness"] == pytest.approx(0.01, rel=1e-6)


def test_design_stats_volume_is_cubic_metres_for_mm_and_mixed_units():
    pl_mm = ada.Plate("pl_mm", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, mat="S355", units="mm")
    a_mm = ada.Assembly("a_mm", units="mm") / (ada.Part("p_mm", units="mm") / pl_mm)
    stats_mm = _build_design_stats(a_mm)
    assert stats_mm.cog_volume.total_volume == pytest.approx(0.01, rel=1e-6)
    assert stats_mm.cog_volume.x == pytest.approx(500.0, rel=1e-6)
    assert stats_mm.cog_volume.y == pytest.approx(500.0, rel=1e-6)
    assert stats_mm.cog_mass.total_mass == pytest.approx(78.5, rel=1e-6)

    # Mixed-unit assembly: two plates of identical physical volume (0.01 m^3 each),
    # one in m and one in mm, must be weighted 1:1 by m^3 volume (not 1:1e9).
    p_m = ada.Part("p_m", units="m")
    p_m.add_plate(ada.Plate("pl_m", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, mat="S355", units="m"))
    p_mm = ada.Part("p_mm", units="mm")
    p_mm.add_plate(ada.Plate("pl_mm", [(1000, 0), (2000, 0), (2000, 1000), (1000, 1000)], 10.0, mat="S355", units="mm"))
    mixed = ada.Assembly("mixed")
    mixed.parts[p_m.name] = p_m
    mixed.parts[p_mm.name] = p_mm
    p_m.parent = mixed
    p_mm.parent = mixed

    stats_mixed = _build_design_stats(mixed)
    assert stats_mixed.cog_volume.total_volume == pytest.approx(0.02, rel=1e-6)
    assert stats_mixed.cog_volume.x == pytest.approx((0.5 + 1500.0) / 2.0, rel=1e-6)
    assert stats_mixed.cog_mass.total_mass == pytest.approx(157.0, rel=1e-6)
