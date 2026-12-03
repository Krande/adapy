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
