"""Material properties stay in SI (Pa, kg/m^3) regardless of model length units, and mass
calculations convert density from SI into the object's or mesh's length unit."""

from __future__ import annotations

import logging

import numpy as np
import pytest

import ada
from ada.base.units import Units
from ada.fem import Elem, FemSection, FemSet
from ada.materials.metals import CarbonSteel, Metal
from ada.materials.metals.plasticity_models import PlasticityModel
from ada.materials.unit_values import density, looks_non_si


def test_plate_and_beam_mass_unchanged_between_m_and_mm():
    pl = ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01)
    bm = ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300")
    a = ada.Assembly("a") / (ada.Part("p") / [pl, bm])

    cog_m = a.calculate_cog()
    pl_kg_m = pl.get_mass()
    bm_kg_m = bm.get_mass()
    assert pl_kg_m == pytest.approx(78.5, rel=1e-6)
    assert bm_kg_m == pytest.approx(bm.section.properties.Ax * 2.0 * 7850.0, rel=1e-6)

    a.units = "mm"
    cog_mm = a.calculate_cog()
    assert cog_mm.tot_mass == pytest.approx(cog_m.tot_mass, rel=1e-6)
    assert cog_mm.pl_mass == pytest.approx(pl_kg_m, rel=1e-6)
    assert cog_mm.bm_mass == pytest.approx(bm_kg_m, rel=1e-6)
    assert pl.get_mass() == pytest.approx(pl_kg_m, rel=1e-6)
    assert bm.get_mass() == pytest.approx(bm_kg_m, rel=1e-6)
    assert np.allclose(cog_mm.p, np.asarray(cog_m.p) * 1000.0, rtol=1e-6, atol=1e-6)

    # Round-trip back to metres
    a.units = "m"
    cog_back = a.calculate_cog()
    assert cog_back.tot_mass == pytest.approx(cog_m.tot_mass, rel=1e-6)
    assert np.allclose(cog_back.p, cog_m.p, rtol=1e-6, atol=1e-6)


def test_model_built_directly_in_mm_matches_m_model():
    pl_m = ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01)
    bm_m = ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300")
    mp_m = ada.MassPoint("mp", (0.5, 0.5, 0.5), 120.0)
    a_m = ada.Assembly("am") / (ada.Part("pm") / [pl_m, bm_m, mp_m])

    pl_mm = ada.Plate("pl", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, units="mm")
    bm_mm = ada.Beam("bm", (0, 0, 0), (2000, 0, 0), "IPE300", units="mm")
    mp_mm = ada.MassPoint("mp", (500, 500, 500), 120.0, units="mm")
    a_mm = ada.Assembly("amm", units="mm") / (ada.Part("pmm", units="mm") / [pl_mm, bm_mm, mp_mm])

    cog_m = a_m.calculate_cog()
    cog_mm = a_mm.calculate_cog()
    assert cog_mm.tot_mass == pytest.approx(cog_m.tot_mass, rel=1e-6)
    assert np.allclose(cog_mm.p, np.asarray(cog_m.p) * 1000.0, rtol=1e-6, atol=1e-6)


def test_material_properties_stay_si_when_units_change():
    pm = PlasticityModel(eps_p=[0.0, 0.02, 0.1], sig_p=[355e6, 400e6, 480e6])
    model = CarbonSteel("S355", plasticity_model=pm, sig_u=510e6)
    mat = ada.Material("S355_nl", mat_model=model)
    e_therm_before = list(model.E_therm)
    sigy_therm_before = list(model.sigy_therm)

    mat.units = "mm"
    assert mat.units == Units.MM
    assert model.E == 2.1e11
    assert model.sig_y == 355e6
    assert model.sig_u == 510e6
    assert model.rho == 7850
    assert model.plasticity_model.sig_p == [355e6, 400e6, 480e6]
    assert model.E_therm == e_therm_before
    assert model.sigy_therm == sigy_therm_before

    model.units = "mm"
    assert model.units == Units.MM
    assert model.E == 2.1e11
    assert model.sig_y == 355e6
    assert model.sig_u == 510e6
    assert model.rho == 7850

    mat.units = "m"
    model.units = "m"
    assert mat.units == Units.M
    assert model.units == Units.M
    assert (model.E, model.sig_y, model.sig_u, model.rho) == (2.1e11, 355e6, 510e6, 7850)


def test_shared_material_in_m_and_mm_models_keeps_both_masses_accurate():
    shared_mat = ada.Material("SharedSteel", mat_model=CarbonSteel("S355"))

    pl_m = ada.Plate("pl_m", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, mat=shared_mat)
    a_m = ada.Assembly("am") / (ada.Part("pm") / pl_m)

    pl_mm = ada.Plate("pl_mm", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, mat=shared_mat, units="mm")
    a_mm = ada.Assembly("amm", units="mm") / (ada.Part("pmm", units="mm") / pl_mm)

    assert pl_m.material is pl_mm.material
    assert a_m.calculate_cog().tot_mass == pytest.approx(78.5, rel=1e-6)
    assert a_mm.calculate_cog().tot_mass == pytest.approx(78.5, rel=1e-6)
    assert shared_mat.model.rho == 7850
    assert shared_mat.model.E == 2.1e11


def test_density_warns_on_mm_tonne_values_without_skipping_conversion(caplog, monkeypatch):
    from ada.config import logger as ada_logger

    monkeypatch.setattr(ada_logger, "handlers", [*ada_logger.handlers, caplog.handler])

    mm_mat = ada.Material(
        "HandTypedMM",
        mat_model=Metal(E=2.1e5, rho=7.85e-9, sig_y=355.0, sig_u=510.0, v=0.3, zeta=0.03, alpha=1.2e-5),
    )
    assert looks_non_si(mm_mat.model)

    with caplog.at_level(logging.WARNING, logger=ada_logger.name):
        rho_mm = density(mm_mat, Units.MM)

    # Always converts unconditionally (no silent heuristic skip) and warns.
    assert rho_mm == pytest.approx(7.85e-9 * 1e-9)
    assert any("HandTypedMM" in r.message and "SI" in r.message for r in caplog.records)

    caplog.clear()
    si_mat = ada.Material("SI_Steel")
    assert not looks_non_si(si_mat.model)
    with caplog.at_level(logging.WARNING, logger=ada_logger.name):
        assert density(si_mat, Units.MM) == pytest.approx(7.85e-6)
        assert density(si_mat, Units.M) == pytest.approx(7850.0)
    assert not caplog.records


def _build_simple_mesh(units: str) -> ada.Part:
    s = 1000.0 if units == "mm" else 1.0
    part = ada.Part("p", units=units)
    mat = part.add_material(ada.Material("S355"))
    sec = part.add_section(
        ada.Section(
            "s",
            "BOX",
            h=0.2 * s,
            w_top=0.2 * s,
            w_btn=0.2 * s,
            t_w=0.01 * s,
            t_ftop=0.01 * s,
            t_fbtn=0.01 * s,
            units=units,
        )
    )
    # 1 m x 1 m shell quad (thickness 10 mm) + 1 m beam line along x
    n1 = part.fem.nodes.add(ada.Node((0, 0, 0), 1))
    n2 = part.fem.nodes.add(ada.Node((1 * s, 0, 0), 2))
    n3 = part.fem.nodes.add(ada.Node((1 * s, 1 * s, 0), 3))
    n4 = part.fem.nodes.add(ada.Node((0, 1 * s, 0), 4))
    sh = part.fem.add_elem(Elem(1, [n1, n2, n3, n4], "QUAD"))
    bm = part.fem.add_elem(Elem(2, [n1, n2], "LINE"))
    sh_set = part.fem.add_set(FemSet("sh", [sh], "elset"))
    bm_set = part.fem.add_set(FemSet("bm", [bm], "elset"))
    part.fem.add_section(FemSection("fs_sh", "shell", sh_set, mat, thickness=0.01 * s))
    part.fem.add_section(FemSection("fs_bm", "line", bm_set, mat, sec, local_z=(0, 0, 1)))
    return part


def test_fem_calc_cog_matches_between_m_and_mm_and_after_part_unit_change():
    part_m = _build_simple_mesh("m")
    part_mm = _build_simple_mesh("mm")

    cog_m = part_m.fem.elements.calc_cog()
    cog_mm = part_mm.fem.elements.calc_cog()

    assert cog_mm.tot_mass == pytest.approx(cog_m.tot_mass, rel=1e-6)
    assert cog_mm.sh_mass == pytest.approx(78.5, rel=1e-6)
    assert cog_mm.bm_mass == pytest.approx(cog_m.bm_mass, rel=1e-6)
    assert np.allclose(cog_mm.p, np.asarray(cog_m.p) * 1000.0, rtol=1e-6, atol=1e-6)

    # A mesh made in m whose part is later converted to mm keeps its own unit (m),
    # so calc_cog must still produce the original mass and metre COG.
    part_m.units = "mm"
    assert part_m.fem.units == Units.M
    cog_after = part_m.fem.elements.calc_cog()
    assert cog_after.tot_mass == pytest.approx(cog_m.tot_mass, rel=1e-6)
    assert cog_after.sh_mass == pytest.approx(cog_m.sh_mass, rel=1e-6)
    assert cog_after.bm_mass == pytest.approx(cog_m.bm_mass, rel=1e-6)
    assert np.allclose(cog_after.p, cog_m.p, rtol=1e-6, atol=1e-6)


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_ifc_mm_roundtrip_keeps_material_values_and_model_unit_si(tmp_path, writer: str, reader: str):
    pl = ada.Plate("pl", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, mat="S355", units="mm")
    a = ada.Assembly("mm_ifc", units="mm") / (ada.Part("p", units="mm") / pl)
    ifc_path = tmp_path / f"mm_{writer}.ifc"
    a.to_ifc(ifc_path, writer=writer)

    loaded = ada.from_ifc(ifc_path, units="mm", reader=reader)
    plates = list(loaded.get_all_physical_objects(by_type=ada.Plate))
    assert len(plates) == 1
    mat = plates[0].material
    assert mat.model.E == pytest.approx(2.1e11, rel=1e-6)
    assert mat.model.sig_y == pytest.approx(355e6, rel=1e-6)
    assert mat.model.rho == pytest.approx(7850.0, rel=1e-6)
    assert mat.model.units == Units.M
    assert plates[0].get_mass() == pytest.approx(78.5, rel=1e-6)


def test_mm_part_and_plate_to_fem_obj_keep_mm_units_and_mass():
    pl = ada.Plate("pl", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, mat="S355", units="mm")
    fem_pl = pl.to_fem_obj(500.0, "shell")
    assert fem_pl.units == Units.MM
    assert fem_pl.elements.calc_cog().tot_mass == pytest.approx(78.5, rel=1e-4)

    asm = pl.to_fem(500.0, "shell", "pl_mm", "abaqus", return_assembly=True)
    assert asm.units == Units.MM
    sub = asm.get_part("pl_mm")
    assert sub.units == Units.MM
    assert sub.fem.units == Units.MM
    assert sub.fem.elements.calc_cog().tot_mass == pytest.approx(78.5, rel=1e-4)

    part = ada.Part("p_mm", units="mm") / ada.Plate(
        "pl2", [(0, 0), (1000, 0), (1000, 1000), (0, 1000)], 10.0, mat="S355", units="mm"
    )
    fem_part = part.to_fem_obj(500.0, pl_repr="shell")
    assert fem_part.units == Units.MM
    assert fem_part.elements.calc_cog().tot_mass == pytest.approx(78.5, rel=1e-4)


def test_standalone_mm_beam_string_section_and_mismatched_section_mass():
    bm_m = ada.Beam("bm_m", (0, 0, 0), (2, 0, 0), "IPE300")
    bm_mm = ada.Beam("bm_mm", (0, 0, 0), (2000, 0, 0), "IPE300", units="mm")

    assert bm_mm.section.units == Units.MM
    assert bm_mm.section.h == pytest.approx(300.0, rel=1e-6)
    assert bm_mm.get_mass() == pytest.approx(bm_m.get_mass(), rel=1e-6)
    assert bm_mm.get_cog_and_mass()[1] == pytest.approx(bm_m.get_mass(), rel=1e-6)

    # Assigning a metre section onto a mm beam still yields the exact volume and mass.
    sec_m = ada.Section("IPE300_m", from_str="IPE300")
    bm_mm.section = sec_m
    assert bm_mm.section.units == Units.M
    assert bm_mm.get_mass() == pytest.approx(bm_m.get_mass(), rel=1e-6)
    assert bm_mm.get_cog_and_mass()[1] == pytest.approx(bm_m.get_mass(), rel=1e-6)

    # Tapered beams created directly in mm interpret both sections in mm too.
    taper_mm = ada.BeamTapered("tap_mm", (0, 0, 0), (2000, 0, 0), "IPE300", "IPE200", units="mm")
    assert taper_mm.section.units == Units.MM
    assert taper_mm.taper.units == Units.MM
    assert taper_mm.section.h == pytest.approx(300.0, rel=1e-6)
    assert taper_mm.taper.h == pytest.approx(200.0, rel=1e-6)
