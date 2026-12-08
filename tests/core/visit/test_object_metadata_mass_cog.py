"""object_metadata's ``mass``/``cog`` on a compiled model (:mod:`ada.visit.scene_handling.scene_from_part`)
-- the data the viewer's mass overlay totals and locates a selection with, without a server
round-trip. Pinned against the same canonical steel demo ``test_takeoff.py`` uses, so the two stay
consistent with each other as the demo (or the mass maths) changes."""

from __future__ import annotations

import pytest

import ada
from ada.topo_model import build_topo_model
from ada.topo_model.takeoff import model_takeoff
from ada.visit.scene_handling.scene_from_part import build_design_data_extension

KG_PER_TONNE = 1000.0


def _approx(expected):
    return pytest.approx(expected, abs=1e-2)


def _object_metadata(assembly: ada.Assembly) -> dict:
    ext = build_design_data_extension(assembly, face_nodes=[])
    return ext.object_metadata or {}


def test_every_beam_and_plate_carries_mass_and_cog():
    a = build_topo_model()
    meta = _object_metadata(a)

    beams = [bm for bm in a.get_all_physical_objects(by_type=ada.Beam)]
    plates = [pl for pl in a.get_all_physical_objects(by_type=ada.Plate)]
    assert beams and plates  # the demo always has both -- a vacuous pass would hide a real bug

    for bm in beams:
        entry = meta[bm.name]
        assert entry["type"] == "Beam"
        assert entry["mass"] > 0.0
        assert len(entry["cog"]) == 3

    for pl in plates:
        entry = meta[pl.name]
        assert entry["type"] == "Plate"
        assert entry["mass"] > 0.0
        assert len(entry["cog"]) == 3


def test_object_metadata_mass_total_matches_model_takeoff():
    """The sum of every beam/plate's object_metadata mass (kg) must equal model_takeoff's
    total_mass (tonne) for the structural discipline -- same model, same mass maths
    (Beam.get_cog_and_mass / Plate.get_mass), read two different ways."""
    a = build_topo_model()
    meta = _object_metadata(a)
    takeoff = model_takeoff(a, source_name="TopoModelDemo")

    structural_names = {bm.name for bm in a.get_all_physical_objects(by_type=ada.Beam)} | {
        pl.name for pl in a.get_all_physical_objects(by_type=ada.Plate)
    }
    meta_mass_t = sum(meta[name]["mass"] for name in structural_names) / KG_PER_TONNE

    assert meta_mass_t == _approx(takeoff["structural"]["mass"])
    assert meta_mass_t == _approx(takeoff["total_mass"])  # the demo is structural-only


def test_mass_point_is_not_double_counted_between_object_metadata_and_its_glyph():
    """A MassPoint must contribute to the mass overlay's total exactly once: as its own
    MassGlyph (``fem_concepts.masses``), never also as an object_metadata entry. Regression
    for the bug where ``build_design_data_extension`` wrote mass/cog for every mass-carrying
    Shape, MassPoint included, while ``build_mass_glyphs`` already carried the same point."""
    a = build_topo_model()
    mass_point = ada.MassPoint("overlay-mass-1", (1.0, 2.0, 3.0), 400.0)
    a.add_mass(mass_point)

    ext = build_design_data_extension(a, face_nodes=[])
    meta = ext.object_metadata or {}

    assert "overlay-mass-1" not in meta  # no object_metadata entry for the mass point itself

    glyphs = (ext.fem_concepts.masses or []) if ext.fem_concepts else []
    glyph_by_name = {g.name: g for g in glyphs}
    assert "overlay-mass-1" in glyph_by_name
    assert glyph_by_name["overlay-mass-1"].mass == _approx(400.0)

    # The viewer's mass overlay totals object_metadata entries (beams/plates/other shapes) plus
    # every glyph; reproduce that sum here and pin it against model_takeoff's own total, which
    # counts the same mass point through a completely different code path (takeoff.py).
    structural_names = {bm.name for bm in a.get_all_physical_objects(by_type=ada.Beam)} | {
        pl.name for pl in a.get_all_physical_objects(by_type=ada.Plate)
    }
    overlay_total_kg = sum(meta[name]["mass"] for name in structural_names)
    overlay_total_kg += sum(g.mass for g in glyphs)

    takeoff = model_takeoff(a, source_name="TopoModelDemo")
    assert overlay_total_kg / KG_PER_TONNE == _approx(takeoff["total_mass"])


def test_object_metadata_cog_matches_model_takeoff():
    """The mass-weighted COG of the object_metadata entries must equal model_takeoff's total_cog."""
    a = build_topo_model()
    meta = _object_metadata(a)
    takeoff = model_takeoff(a, source_name="TopoModelDemo")

    structural_names = {bm.name for bm in a.get_all_physical_objects(by_type=ada.Beam)} | {
        pl.name for pl in a.get_all_physical_objects(by_type=ada.Plate)
    }
    mass = 0.0
    moment = [0.0, 0.0, 0.0]
    for name in structural_names:
        entry = meta[name]
        m = entry["mass"]
        mass += m
        for i in range(3):
            moment[i] += entry["cog"][i] * m
    cog = [v / mass for v in moment]

    assert cog == _approx(takeoff["total_cog"])
