"""The NGEOM blob cache of ``collect_ngeom_records`` and its per-Part world-transform reuse.

A cached blob must be the blob a fresh encode gives, and every input ``solid_geom()`` reads for a
cached object must be in the key: flipping one of them between two exports of the same model gives
the new blob, not the old one.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

import ada
from ada.cadit.ngeom.blob_cache import (
    NgeomBlobCache,
    clear_ngeom_blob_cache,
    ngeom_blob_cache,
)
from ada.cadit.ngeom.export import (
    _shared_world_transforms,
    _world_transforms,
    collect_ngeom_records,
)
from ada.config import Config

ENV = (
    "ADA_CAD_NGEOM_BLOB_CACHE",
    "ADA_CAD_NGEOM_BLOB_CACHE_MB",
    "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE",
    "ADA_GEOM_THICKNESS_ANCHOR",
)


@pytest.fixture(autouse=True)
def _clean_cache_and_config():
    saved = {k: os.environ.pop(k, None) for k in ENV}
    Config().reload_config()
    clear_ngeom_blob_cache()
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    Config().reload_config()
    clear_ngeom_blob_cache()


def _set(key: str, value) -> None:
    Config().update_config_globally(key, value)


def _model() -> ada.Assembly:
    beams = ada.Part("beams") / [
        ada.Beam("bm_i", (0, 0, 0), (3, 0, 0), "IPE300"),
        ada.Beam("bm_angle", (0, 1, 0), (3, 1, 0), "L100x10"),
        ada.Beam("bm_tube", (0, 2, 0), (0, 2, 3), "TUB200x10"),
    ]
    moved = ada.Part("moved", placement=ada.Placement((4.0, 1.0, -2.0))) / [
        ada.Beam("bm_moved", (0, 0, 0), (0, 3, 0), "HP220x10"),
        ada.Plate("pl_moved", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02, origin=(0, 0, 1)),
    ]
    plates = ada.Part("plates") / [
        ada.Plate("pl_a", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, origin=(0, 0, 3)),
    ]
    return ada.Assembly("asm") / [beams, moved, plates]


def _blobs(model) -> dict[str, bytes]:
    records, _ = collect_ngeom_records(model)
    return {r[0]: r[1] for r in records}


def _fresh(model) -> dict[str, bytes]:
    """The blobs a walk with the cache switched off gives."""
    _set("cad_ngeom_blob_cache", False)
    try:
        return _blobs(model)
    finally:
        os.environ.pop("ADA_CAD_NGEOM_BLOB_CACHE")
        Config().reload_config()


def test_a_cache_hit_is_byte_identical_to_a_fresh_encode():
    model = _model()
    first = _blobs(model)
    cache = ngeom_blob_cache()
    assert len(cache) == len(first)  # every object of this model is of a cached kind
    hits = cache.hits
    second = _blobs(model)
    assert cache.hits - hits == len(first)
    assert second == first == _fresh(model)


def test_kinds_counted_from_the_cache():
    model = _model()
    stats: dict = {}
    collect_ngeom_records(model, stats_out=stats)
    again: dict = {}
    collect_ngeom_records(model, stats_out=again)
    assert again["record_kinds"] == stats["record_kinds"] == {"ExtrudedAreaSolid": 6}


def test_the_no_offset_reference_is_in_the_key():
    model = _model()
    before = _blobs(model)
    _set("geom_beam_no_offset_reference", "origin")
    after = _blobs(model)
    # An angle with no offset moves by its centroid shift; an I does not.
    assert after["bm_angle"] != before["bm_angle"]
    assert after["bm_i"] == before["bm_i"]
    assert after == _fresh(model)


def test_the_alignment_metadata_is_in_the_key():
    model = _model()
    before = _blobs(model)
    model.get_by_name("bm_i").metadata["aligned_curve_offset_alignment"] = "flush_top"
    after = _blobs(model)
    assert after["bm_i"] != before["bm_i"]
    assert after == _fresh(model)


def test_the_thickness_anchor_is_in_the_key():
    model = _model()
    before = _blobs(model)
    _set("geom_thickness_anchor", "centerline")
    after = _blobs(model)
    assert after["pl_a"] != before["pl_a"]
    assert after["bm_i"] == before["bm_i"]
    assert after == _fresh(model)


def test_moved_nodes_and_a_new_thickness_are_in_the_key():
    model = _model()
    before = _blobs(model)
    model.get_by_name("bm_i").n2 = ada.Node((4, 0, 0))
    model.get_by_name("pl_a").t = 0.03
    after = _blobs(model)
    assert after["bm_i"] != before["bm_i"] and after["pl_a"] != before["pl_a"]
    assert after == _fresh(model)


def test_objects_the_cache_does_not_keep():
    rotated = ada.Placement.from_axis_angle([0, 0, 1], 30.0)
    poly_sec = ada.Section(
        "poly_sec", "POLY", outer_poly=ada.CurvePoly2d([(0, 0), (0.1, 0), (0.1, 0.2), (0, 0.2)], (0, 0, 0))
    )
    cut = ada.Beam("bm_cut", (0, 0, 0), (2, 0, 0), "IPE300")
    cut.add_boolean(ada.PrimBox("hole", (0.5, -0.5, -0.5), (0.7, 0.5, 0.5)))
    model = ada.Assembly("asm") / [
        ada.Part("turned", placement=rotated) / ada.Beam("bm_turned", (0, 0, 0), (2, 0, 0), "IPE300"),
        ada.Part("others")
        / [
            ada.Beam("bm_poly", (0, 1, 0), (2, 1, 0), poly_sec),
            cut,
            ada.Plate("pl_fillet", [(0, 0), (1, 0, 0.2), (1, 1), (0, 1)], 0.01, origin=(0, 0, 4)),
            ada.Beam("bm_plain", (0, 5, 0), (2, 5, 0), "IPE300"),
        ],
    ]
    first = _blobs(model)
    assert len(ngeom_blob_cache()) == 1  # bm_plain only
    assert _blobs(model) == first == _fresh(model)


def test_the_byte_cap_evicts_the_oldest_entries():
    cache = NgeomBlobCache(max_bytes=10)
    cache.put("a", b"1234", "k")
    cache.put("b", b"1234", "k")
    assert cache.get("a") == (b"1234", "k")  # a is now the most recently used
    cache.put("c", b"1234", "k")
    assert "b" not in cache and "a" in cache and "c" in cache
    assert cache.nbytes == 8
    cache.put("big", b"x" * 11, "k")  # larger than the cap: never kept
    assert "big" not in cache and len(cache) == 2
    cache.max_bytes = 4
    assert list(cache._entries) == ["c"]


def test_the_configured_cap_bounds_a_walk():
    model = _model()
    sizes = sorted(len(b) for b in _fresh(model).values())
    _set("cad_ngeom_blob_cache_mb", (sizes[-1] * 2) / (1024 * 1024))
    _blobs(model)
    cache = ngeom_blob_cache()
    assert cache.max_bytes == int(sizes[-1] * 2)
    assert 1 <= len(cache) < len(sizes) and cache.nbytes <= cache.max_bytes


def test_the_config_switch_bypasses_the_cache():
    _set("cad_ngeom_blob_cache", False)
    assert ngeom_blob_cache() is None
    _blobs(_model())
    os.environ.pop("ADA_CAD_NGEOM_BLOB_CACHE")
    Config().reload_config()
    assert len(ngeom_blob_cache()) == 0


# --- per-Part world transforms --------------------------------------------------------------------


def _placed_model() -> ada.Assembly:
    rot = ada.Placement.from_axis_angle([0, 1, 1], 25.0, origin=(1.0, -2.0, 0.5))
    inner = ada.Part("inner", placement=ada.Placement((0.5, 0.25, -1.0))) / [
        ada.Beam("bm_in_a", (0, 0, 0), (1, 0, 0), "IPE300"),
        ada.Beam("bm_in_b", (0, 1, 0), (1, 1, 0), "IPE300"),
    ]
    turned = ada.Part("turned", placement=rot) / [
        ada.Beam("bm_rot_a", (0, 0, 0), (1, 0, 0), "IPE300"),
        ada.Plate("pl_rot", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
        inner,
    ]
    moved = ada.Part("moved", placement=ada.Placement((10.0, 0.0, 3.0))) / [
        ada.Beam("bm_mv_a", (0, 0, 0), (1, 0, 0), "IPE300"),
        ada.Plate("pl_mv", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01),
    ]
    own = ada.Beam("bm_own", (0, 0, 0), (1, 0, 0), "IPE300")
    own.placement = ada.Placement((0.0, 5.0, 0.0), parent=own)  # its own, non-identity placement
    moved.add_beam(own)
    plain = ada.Part("plain") / [ada.Beam("bm_plain", (0, 0, 0), (1, 0, 0), "IPE300")]
    return ada.Assembly("asm") / [turned, moved, plain]


def test_shared_world_transforms_match_each_objects_own():
    model = _placed_model()
    memo: dict = {}
    for obj in model.get_all_physical_objects():
        assert _shared_world_transforms(obj, memo) == _world_transforms(obj), obj.name
    # One entry per Part that holds an object at the Part's own placement.
    assert {m[0].name for m in memo.values()} == {"inner", "turned", "moved", "plain"}


def test_records_carry_each_objects_world_transforms():
    model = _placed_model()
    stats: dict = {}
    records, _ = collect_ngeom_records(model, stats_out=stats)
    for rec, obj in zip(records, stats["objects"]):
        assert rec[3] == _world_transforms(obj), obj.name
    moved = {r[0]: r[3] for r in records}["bm_mv_a"]
    np.testing.assert_allclose(np.asarray(moved[0]).reshape(4, 4).T[:3, 3], (10.0, 0.0, 3.0))
