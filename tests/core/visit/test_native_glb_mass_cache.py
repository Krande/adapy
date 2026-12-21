"""One COG / mass solve per beam and plate for a whole native GLB export.

The take-off (``model_stats``), the per-object ``mass``/``cog`` metadata and the design stats all
read the same beam and plate COGs and masses. ``_finish_native`` shares one
:class:`ada.api.mass_cache.MassCache` between them, so each object is solved once, and what they
write is the same as without it. Also: ``gltf_asset_extras_dict`` keeps the record writer.
"""

from __future__ import annotations

import io
import json

import pytest

import ada
from ada.api.mass_cache import FAILED, MassCache, mass_props
from ada.materials.metals import CarbonSteel
from ada.topo_model.takeoff import model_takeoff
from ada.visit.scene_handling.scene_from_part import build_design_data_extension


def _model() -> ada.Assembly:
    no_density = ada.Material("no_density", CarbonSteel(rho=None))
    plain = ada.Part("plain") / [
        ada.Beam("bm_a", (0, 0, 0), (2, 0, 0), "IPE300"),
        ada.Beam("bm_b", (2, 0, 0), (2, 0, 1.5), "HP220x10", up=(1, 0, 0)),
        ada.Beam("bm_nodens", (0, 1, 0), (2, 1, 0), "IPE300", mat=no_density),
        ada.Plate("pl_a", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(0, 2, 0)),
    ]
    moved = ada.Part("moved", placement=ada.Placement((5.0, -1.0, 2.0))) / [
        ada.Beam("bm_c", (0, 0, 0), (0, 3, 0), "IPE300"),
        ada.Plate("pl_b", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02, origin=(0, 0, 1)),
    ]
    turned = ada.Part("turned", placement=ada.Placement.from_axis_angle([0, 0, 1], 30.0, origin=(1, 2, 3))) / [
        ada.Beam("bm_d", (0, 0, 0), (1, 1, 0), "IPE300", e1=(0, 0, 0.1), e2=(0, 0, 0.2)),
        ada.Plate("pl_c", [(0, 0), (1, 0), (0, 1)], 0.015, origin=(0, 0, 0.5)),
    ]
    shape = ada.Part("other") / [ada.PrimBox("box", (0, 0, 0), (1, 1, 1))]
    return ada.Assembly("asm") / [plain, moved, turned, shape]


@pytest.fixture
def solves(monkeypatch):
    """Count the geometry solves behind a COG / volume / mass, per object name."""
    from ada.api.beams.justification import OffsetHelper

    counts: dict[str, int] = {}

    def counting(cls, name, key):
        orig = getattr(cls, name)

        def wrapper(self, *args, **kwargs):
            obj = key(self)
            counts[obj.name] = counts.get(obj.name, 0) + 1
            return orig(self, *args, **kwargs)

        monkeypatch.setattr(cls, name, wrapper)

    for name in ("get_cog_and_length", "get_cog", "get_effective_length"):
        counting(OffsetHelper, name, lambda h: h.beam)
    counting(ada.Plate, "get_cog", lambda pl: pl)
    return counts


def _dump(ext) -> str:
    return json.dumps(ext.model_dump(mode="json", exclude_none=True), sort_keys=True)


def test_takeoff_metadata_and_design_stats_are_identical_with_the_cache():
    a = _model()
    plain_takeoff = model_takeoff(a, source_name=a.name)
    plain_design = _dump(build_design_data_extension(a, face_nodes=[]))

    cache = MassCache()
    cached_takeoff = model_takeoff(a, source_name=a.name, mass_cache=cache)
    cached_design = _dump(build_design_data_extension(a, face_nodes=[], mass_cache=cache))

    assert json.dumps(cached_takeoff, sort_keys=True, default=str) == json.dumps(
        plain_takeoff, sort_keys=True, default=str
    )
    assert cached_design == plain_design
    meta = json.loads(cached_design)["object_metadata"]
    assert meta["bm_a"]["mass"] > 0 and meta["pl_c"]["mass"] > 0


def test_each_object_is_solved_once_with_a_shared_cache(solves):
    a = _model()
    cache = MassCache()
    model_takeoff(a, source_name=a.name, mass_cache=cache)
    build_design_data_extension(a, face_nodes=[], mass_cache=cache)
    names = {o.name for o in a.get_all_physical_objects() if isinstance(o, (ada.Beam, ada.Plate))}
    assert solves == {n: 1 for n in names}


def test_a_beam_without_density_has_no_mass_but_counts_in_the_volume_cog():
    a = _model()
    bm = a.get_by_name("bm_nodens")
    props = mass_props(bm)
    assert props.mass is FAILED and props.cog is not FAILED and props.volume > 0

    cache = MassCache()
    takeoff = model_takeoff(a, source_name=a.name, mass_cache=cache)
    ext = build_design_data_extension(a, face_nodes=[], mass_cache=cache)
    # Left out of the take-off and without mass / cog metadata ...
    assert "bm_nodens" not in {row["name"] for row in takeoff["major_items"]}
    assert len(takeoff["major_items"]) == 7  # the other beams and plates
    assert "mass" not in ext.object_metadata["bm_nodens"]
    # ... but its volume still weighs in the volume COG, and the mass COG is withheld.
    total = sum(
        float(mass_props(o).volume) for o in a.get_all_physical_objects() if isinstance(o, (ada.Beam, ada.Plate))
    )
    assert ext.stats.cog_volume.total_volume == pytest.approx(total)
    assert ext.stats.cog_mass is None


def test_a_failing_object_does_not_blank_the_model(monkeypatch):
    a = _model()

    def boom(self):
        raise RuntimeError("no geometry")

    monkeypatch.setattr(ada.Plate, "get_cog", boom)
    cache = MassCache()
    takeoff = model_takeoff(a, source_name=a.name, mass_cache=cache)
    ext = build_design_data_extension(a, face_nodes=[], mass_cache=cache)
    assert takeoff["total_mass"] > 0
    assert "mass" not in ext.object_metadata["pl_a"]
    assert ext.object_metadata["bm_a"]["mass"] > 0
    assert ext.stats.cog_volume is not None


# --- through the record writer ----------------------------------------------------------------


def _export(model, params=None) -> tuple[dict, str]:
    pytest.importorskip("adacpp")
    from ada.geom_compare import glb as g
    from ada.visit.glb_export import export_glb, last_report

    buf = io.BytesIO()
    export_glb(model, buf, params=params, glb_tess_engine="libtess2", meshopt=False)
    js, _ = g.parse_glb(buf.getvalue())
    return js, last_report().writer


def test_a_native_export_solves_each_object_once(solves):
    a = ada.Assembly("asm") / [p for p in _model().parts.values() if p.name != "other"]
    js, writer = _export(a)
    assert writer == "native"
    names = {o.name for o in a.get_all_physical_objects() if isinstance(o, (ada.Beam, ada.Plate))}
    assert solves == {n: 1 for n in names}

    extras = js["asset"]["extras"]
    design = js["extensions"]["ADA_EXT_data"]["design_objects"][0]
    assert extras["model_stats"] == json.loads(json.dumps(model_takeoff(a, source_name=a.name)))
    plain = json.loads(_dump(build_design_data_extension(a, face_nodes=[])))
    assert design["stats"] == plain["stats"]
    assert design["object_metadata"] == plain["object_metadata"]


def test_asset_extras_keep_the_record_writer():
    from ada.visit.render_params import RenderParams

    a = ada.Assembly("asm") / (ada.Part("p") / ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300"))
    js, writer = _export(a, RenderParams(gltf_asset_extras_dict={"made_by": "test", "rev": 3}))
    assert writer == "native"
    extras = js["asset"]["extras"]
    assert extras["made_by"] == "test" and extras["rev"] == 3
    assert "model_stats" in extras
