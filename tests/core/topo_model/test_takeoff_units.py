"""Quantity take-off (:mod:`ada.topo_model.takeoff`) always reports metres, m^2, tonnes, and
millimetre size labels (e.g. ``PL10``, ``Ø60 mm``) regardless of the model's length unit."""

from __future__ import annotations

import pytest

import ada
from ada.topo_model import build_topo_model
from ada.topo_model.build import build_topo_model_with_systems
from ada.topo_model.takeoff import model_takeoff


def test_steel_takeoff_is_identical_in_m_and_mm():
    a_m = build_topo_model()
    t_m = model_takeoff(a_m, source_name="Demo")

    a_mm = build_topo_model()
    a_mm.units = "mm"
    t_mm = model_takeoff(a_mm, source_name="Demo")

    assert t_mm["units"] == {"length": "m", "mass": "tonne", "area": "m2"}
    assert t_mm["total_mass"] == pytest.approx(t_m["total_mass"], rel=1e-4)
    assert t_mm["total_cog"] == pytest.approx(t_m["total_cog"], abs=1e-3)
    assert t_mm["bbox"] == pytest.approx(t_m["bbox"], abs=1e-3)
    assert t_mm["structural"]["mass"] == pytest.approx(t_m["structural"]["mass"], rel=1e-4)
    assert [r["label"] for r in t_mm["structural"]["plates"]] == [r["label"] for r in t_m["structural"]["plates"]]
    for row_mm, row_m in zip(t_mm["structural"]["plates"], t_m["structural"]["plates"]):
        assert row_mm["thickness"] == pytest.approx(row_m["thickness"], abs=1e-6)
        assert row_mm["area"] == pytest.approx(row_m["area"], rel=1e-4)
        assert row_mm["mass"] == pytest.approx(row_m["mass"], rel=1e-4)
    for row_mm, row_m in zip(t_mm["structural"]["beams"], t_m["structural"]["beams"]):
        assert row_mm["section"] == row_m["section"]
        assert row_mm["length"] == pytest.approx(row_m["length"], rel=1e-4)
        assert row_mm["mass"] == pytest.approx(row_m["mass"], rel=1e-4)


def test_systems_takeoff_is_identical_in_m_and_mm():
    a_m = build_topo_model_with_systems()
    t_m = model_takeoff(a_m, source_name="Systems")

    a_mm = build_topo_model_with_systems()
    a_mm.units = "mm"
    t_mm = model_takeoff(a_mm, source_name="Systems")

    assert t_mm["total_mass"] == pytest.approx(t_m["total_mass"], rel=1e-4)
    assert t_mm["total_cog"] == pytest.approx(t_m["total_cog"], abs=1e-3)
    assert t_mm["bbox"] == pytest.approx(t_m["bbox"], abs=1e-3)

    for disc_mm, disc_m in zip(t_mm["disciplines"], t_m["disciplines"]):
        assert disc_mm["key"] == disc_m["key"]
        assert disc_mm["mass"] == pytest.approx(disc_m["mass"], rel=1e-4)
        assert disc_mm["cog"] == pytest.approx(disc_m["cog"], abs=1e-3)

    assert [r["size"] for r in t_mm["piping"]["segments"]] == [r["size"] for r in t_m["piping"]["segments"]]
    assert [r["size"] for r in t_mm["hvac"]["segments"]] == [r["size"] for r in t_m["hvac"]["segments"]]
    assert [r["size"] for r in t_mm["electrical"]["trays"]] == [r["size"] for r in t_m["electrical"]["trays"]]


def _build_mixed_model(units: str) -> ada.Assembly:
    s = 1000.0 if units == "mm" else 1.0
    p = ada.Part("P", units=units)
    p.add_beam(ada.Beam("bm1", (0, 0, 0), (2 * s, 0, 0), "IPE300", units=units))
    p.add_plate(ada.Plate("pl1", [(0, 0), (1 * s, 0), (1 * s, 1 * s), (0, 1 * s)], 0.01 * s, units=units))

    pipe_sec = ada.Section("P60", "TUB", r=0.03 * s, wt=0.003 * s, units=units)
    p.add_pipe(ada.Pipe("pipe1", [(0, 0, 1 * s), (2 * s, 0, 1 * s), (2 * s, 1 * s, 1 * s)], pipe_sec, units=units))

    duct_sec = ada.Section(
        "DUCT",
        "BOX",
        h=0.2 * s,
        w_top=0.4 * s,
        w_btn=0.4 * s,
        t_w=0.002 * s,
        t_ftop=0.002 * s,
        t_fbtn=0.002 * s,
        units=units,
    )
    duct = ada.Beam(
        "duct1",
        (0, 1 * s, 0),
        (3 * s, 1 * s, 0),
        duct_sec,
        metadata={"segment_ifc_class": "IfcDuctSegment"},
        units=units,
    )
    p.add_beam(duct)

    tray_sec = ada.Section(
        "TRAY",
        "BG",
        h=0.3 * s,
        w_top=0.05 * s,
        w_btn=0.05 * s,
        t_w=0.002 * s,
        t_ftop=0.002 * s,
        t_fbtn=0.002 * s,
        units=units,
    )
    tray = ada.Beam(
        "tray1",
        (0, 2 * s, 0),
        (2 * s, 2 * s, 0),
        tray_sec,
        metadata={"segment_ifc_class": "IfcCableSegment"},
        units=units,
    )
    p.add_beam(tray)

    eq = ada.PrimBox("eq1", (0, 0, 0), (1 * s, 1 * s, 1 * s), mass=500.0, cog=(0.5 * s, 0.5 * s, 0.5 * s), units=units)
    p.add_shape(eq)
    p.add_mass(ada.MassPoint("mp1", (1 * s, 2 * s, 3 * s), 250.0, units=units))

    return ada.Assembly("Mixed", units=units) / p


def test_model_built_in_mm_takeoff_labels_and_quantities_match_m():
    t_m = model_takeoff(_build_mixed_model("m"), source_name="Mixed")
    t_mm = model_takeoff(_build_mixed_model("mm"), source_name="Mixed")

    assert t_mm["structural"]["plates"][0]["label"] == "PL10"
    assert t_mm["structural"]["plates"][0]["thickness"] == pytest.approx(0.01)
    assert t_mm["structural"]["plates"][0]["area"] == pytest.approx(1.0)
    assert t_mm["piping"]["segments"][0]["size"] == "Ø60 mm"
    assert t_mm["hvac"]["segments"][0]["size"] == "400×200"
    assert t_mm["electrical"]["trays"][0]["size"] == "300 mm"

    assert t_mm["total_mass"] == pytest.approx(t_m["total_mass"], rel=1e-4)
    assert t_mm["total_cog"] == pytest.approx(t_m["total_cog"], abs=1e-3)
    assert t_mm["bbox"] == pytest.approx(t_m["bbox"], abs=1e-3)
    assert t_mm["hvac"]["segments"][0]["area"] == pytest.approx(t_m["hvac"]["segments"][0]["area"], rel=1e-4)
    for nd_mm, nd_m in zip(t_mm["non_discipline"], t_m["non_discipline"]):
        assert nd_mm["mass"] == pytest.approx(nd_m["mass"], rel=1e-4)
        assert nd_mm["cog"] == pytest.approx(nd_m["cog"], abs=1e-3)
