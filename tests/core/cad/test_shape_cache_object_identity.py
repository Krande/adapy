"""Two objects that share a GlobalId keep independent bodies, shells and distances, and drop them on GC."""

from __future__ import annotations

import copy
import gc
import pickle

import pytest

import ada
from ada.cad import shape_cache

SHARED_GUID = "1a2b3c4d5e6f7g8h9i0j1k"
SQUARE = [(0, 0), (1, 0), (1, 1), (0, 1)]


@pytest.fixture(autouse=True)
def empty_cache():
    shape_cache.clear_all()
    yield
    shape_cache.clear_all()


def _write_box_ifc(path, height: float, guid: str = SHARED_GUID) -> None:
    box = ada.PrimBox("box", (0, 0, 0), (1, 1, height), guid=guid)
    (ada.Assembly("model") / (ada.Part("p") / box)).to_ifc(path, file_obj_only=False)


def _write_plate_ifc(path, side: float, guid: str = SHARED_GUID) -> None:
    pl = ada.Plate("pl", [(0, 0), (side, 0), (side, 1), (0, 1)], 0.02, guid=guid)
    (ada.Assembly("model") / (ada.Part("p") / pl)).to_ifc(path, file_obj_only=False)


def _only_shape(asm: ada.Assembly):
    objs = list(asm.get_all_physical_objects())
    assert len(objs) == 1
    return objs[0]


@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_second_ifc_revision_builds_its_own_solid(tmp_path, pinned_backend, reader):
    p1 = tmp_path / "rev1.ifc"
    p2 = tmp_path / "rev2.ifc"
    _write_box_ifc(p1, 1.0)
    _write_box_ifc(p2, 3.0)

    a1 = ada.from_ifc(p1, reader=reader)
    s1 = _only_shape(a1).solid_occ()
    assert pinned_backend.volume(s1) == pytest.approx(1.0, rel=1e-4)

    a2 = ada.from_ifc(p2, reader=reader)
    s2 = _only_shape(a2).solid_occ()
    assert pinned_backend.volume(s2) == pytest.approx(3.0, rel=1e-4)
    # First model still retains its own volume while both are open.
    assert pinned_backend.volume(_only_shape(a1).solid_occ()) == pytest.approx(1.0, rel=1e-4)


def test_second_ifc_revision_to_stp_writes_its_own_height(tmp_path, pinned_backend):
    from ada.cad.doc import reset_active_doc_backend

    p1 = tmp_path / "rev1.ifc"
    p2 = tmp_path / "rev2.ifc"
    stp2 = tmp_path / "rev2.stp"
    _write_box_ifc(p1, 1.0)
    _write_box_ifc(p2, 3.0)

    reset_active_doc_backend()
    try:
        a1 = ada.from_ifc(p1)
        assert pinned_backend.volume(_only_shape(a1).solid_occ()) == pytest.approx(1.0, rel=1e-4)

        a2 = ada.from_ifc(p2)
        a2.to_stp(stp2)

        shapes = pinned_backend.read_step_shapes(stp2.read_bytes())
        assert len(shapes) == 1
        raw = getattr(shapes[0], "shape", shapes[0])
        xmin, ymin, zmin, xmax, ymax, zmax = pinned_backend.bbox(raw, optimal=True)
        # STEP length unit may be read as m or mm depending on backend; compare height/width ratio.
        assert (zmax - zmin) / (xmax - xmin) == pytest.approx(3.0, rel=1e-4)
    finally:
        reset_active_doc_backend()


@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_second_ifc_revision_builds_its_own_shell(tmp_path, pinned_backend, reader):
    p1 = tmp_path / "pl1.ifc"
    p2 = tmp_path / "pl2.ifc"
    _write_plate_ifc(p1, 1.0)
    _write_plate_ifc(p2, 3.0)

    a1 = ada.from_ifc(p1, reader=reader)
    obj1 = _only_shape(a1)
    if reader == "native" and not isinstance(obj1, ada.Plate):
        pytest.skip("installed native IFC reader returned a proxy without shell_occ()")
    sh1 = obj1.shell_occ()
    bb1 = pinned_backend.bbox(sh1, optimal=True)
    assert bb1[3] - bb1[0] == pytest.approx(1.0, abs=1e-4)

    a2 = ada.from_ifc(p2, reader=reader)
    obj2 = _only_shape(a2)
    sh2 = obj2.shell_occ()
    bb2 = pinned_backend.bbox(sh2, optimal=True)
    assert bb2[3] - bb2[0] == pytest.approx(3.0, abs=1e-4)
    # First model's cached shell was neither overwritten nor evicted.
    assert obj1.shell_occ() is sh1
    assert obj2.shell_occ() is sh2


def test_shells_with_same_guid_do_not_collide(pinned_backend):
    # Same nodes and section -> identical _shared_inputs(), different eccentricity e2 (length 1.0 vs 3.0).
    bm1 = ada.Beam("bm1", (0, 0, 0), (1, 0, 0), "IPE200", guid=SHARED_GUID)
    bm2 = ada.Beam("bm2", (0, 0, 0), (1, 0, 0), "IPE200", e2=(2, 0, 0), guid=SHARED_GUID)

    sh1 = bm1.shell_occ()
    sh2 = bm2.shell_occ()
    assert sh1 is not sh2
    bb1 = pinned_backend.bbox(sh1, optimal=True)
    bb2 = pinned_backend.bbox(sh2, optimal=True)
    assert bb1[3] - bb1[0] == pytest.approx(1.0, abs=1e-4)
    assert bb2[3] - bb2[0] == pytest.approx(3.0, abs=1e-4)
    assert bm1.shell_occ() is sh1
    assert bm2.shell_occ() is sh2


def test_get_solid_distance_with_shared_guid(pinned_backend):
    # Two live objects with the same guid separated by 2.0 m along X.
    b1 = ada.PrimBox("b1", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    b2 = ada.PrimBox("b2", (3, 0, 0), (4, 1, 1), guid=SHARED_GUID)

    assert shape_cache.get_solid_distance(b1, b2) == pytest.approx(2.0, abs=1e-5)
    assert shape_cache.get_solid_distance(b2, b1) == pytest.approx(2.0, abs=1e-5)

    # Second revision of b2 at X = [5, 6] sharing the same guid: distance must be 4.0, not 2.0.
    b2_rev2 = ada.PrimBox("b2", (5, 0, 0), (6, 1, 1), guid=SHARED_GUID)
    assert shape_cache.get_solid_distance(b1, b2_rev2) == pytest.approx(4.0, abs=1e-5)


def test_prebuild_solids_with_shared_guid(pinned_backend):
    b1 = ada.PrimBox("b1", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    b2 = ada.PrimBox("b2", (0, 0, 0), (1, 1, 3), guid=SHARED_GUID)

    errors = shape_cache.prebuild_solids([b1, b2, b1])
    assert errors == [None, None, None]

    s1 = b1.solid_occ()
    s2 = b2.solid_occ()
    assert s1 is not s2
    assert pinned_backend.volume(s1) == pytest.approx(1.0, rel=1e-4)
    assert pinned_backend.volume(s2) == pytest.approx(3.0, rel=1e-4)


def test_same_object_builds_solid_and_shell_once(pinned_backend, monkeypatch):
    calls = []
    real_build = type(pinned_backend).build
    monkeypatch.setattr(type(pinned_backend), "build", lambda self, geom: calls.append(1) or real_build(self, geom))

    pl = ada.Plate("pl", SQUARE, 0.02, guid=SHARED_GUID)
    s1 = pl.solid_occ()
    s2 = pl.solid_occ()
    assert s1 is s2
    assert len(calls) == 1

    sh1 = pl.shell_occ()
    sh2 = pl.shell_occ()
    assert sh1 is sh2
    assert len(calls) == 2


def test_gc_evicts_solid_shell_built_from_and_distances(pinned_backend):
    def _populate() -> None:
        pl1 = ada.Plate("pl1", SQUARE, 0.01, orientation=ada.Placement((0, 0, 0)))
        pl2 = ada.Plate("pl2", SQUARE, 0.01, orientation=ada.Placement((0, 0, 0.05)))
        pl1.solid_occ()
        pl1.shell_occ()
        pl2.solid_occ()
        pl2.shell_occ()
        assert shape_cache.get_solid_distance(pl1, pl2) == pytest.approx(0.04, abs=1e-5)
        assert len(shape_cache.occ_solid_cache) == 2
        assert len(shape_cache.occ_shell_cache) == 2
        assert len(shape_cache._built_from) == 2
        assert len(shape_cache._distances) == 2

    _populate()
    gc.collect()

    assert len(shape_cache.occ_solid_cache) == 0
    assert len(shape_cache.occ_shell_cache) == 0
    assert len(shape_cache._built_from) == 0
    assert len(shape_cache._distances) == 0
    assert len(shape_cache._live_objects) == 0
    assert len(shape_cache._guid_tokens) == 0
    assert len(shape_cache._token_to_oid) == 0


def test_gc_of_one_sibling_keeps_other_with_same_guid(pinned_backend):
    b1 = ada.PrimBox("b1", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    b2 = ada.PrimBox("b2", (0, 0, 0), (1, 1, 3), guid=SHARED_GUID)
    b1.solid_occ()
    s2 = b2.solid_occ()
    assert len(shape_cache.occ_solid_cache) == 2

    del b1
    gc.collect()

    assert len(shape_cache.occ_solid_cache) == 1
    assert b2.solid_occ() is s2
    assert shape_cache.cached_solid_by_guid(SHARED_GUID) is s2


def test_plates_with_equal_guid_keep_independent_solids_and_distances(pinned_backend):
    from ada.core.clash_distance import plates_min_distance

    # Plate.__eq__ / __hash__ compare by guid; the cache must still key by object identity.
    pl1 = ada.Plate("pl1", SQUARE, 0.01, orientation=ada.Placement((0, 0, 0.0)), guid=SHARED_GUID)
    pl2 = ada.Plate("pl2", SQUARE, 0.03, orientation=ada.Placement((0, 0, 0.05)), guid=SHARED_GUID)
    assert pl1 == pl2

    assert pinned_backend.volume(pl1.solid_occ()) == pytest.approx(0.01, rel=1e-4)
    assert pinned_backend.volume(pl2.solid_occ()) == pytest.approx(0.03, rel=1e-4)
    assert plates_min_distance(pl1, pl2, tol=1.0) == pytest.approx(0.04, abs=1e-5)


def test_guid_rebind_and_invalidation(pinned_backend):
    box = ada.PrimBox("b", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    s1 = box.solid_occ()
    new_guid = "9z8y7x6w5v4u3t2s1r0q9p"
    box.guid = new_guid

    # Immediate lookup and invalidation under new_guid work without an intervening solid_occ().
    assert shape_cache.cached_solid_by_guid(new_guid) is s1
    with pytest.raises(KeyError):
        shape_cache.cached_solid_by_guid(SHARED_GUID)

    shape_cache.invalidate(new_guid)
    assert not shape_cache.occ_solid_cache
    assert box.solid_occ() is not s1


def test_guid_rebind_followed_by_mutation_rebuilds_body(pinned_backend):
    pl = ada.Plate("pl", SQUARE, 0.02, guid=SHARED_GUID)
    assert pinned_backend.volume(pl.solid_occ()) == pytest.approx(0.02, rel=1e-4)

    pl.guid = "9z8y7x6w5v4u3t2s1r0q9p"
    pl.t = 0.08
    assert pinned_backend.volume(pl.solid_occ()) == pytest.approx(0.08, rel=1e-4)


def test_mutating_sibling_with_same_guid_does_not_evict_other(pinned_backend):
    pl1 = ada.Plate("pl1", SQUARE, 0.02, guid=SHARED_GUID)
    pl2 = ada.Plate("pl2", SQUARE, 0.02, guid=SHARED_GUID)
    s1 = pl1.solid_occ()
    s2 = pl2.solid_occ()
    assert s1 is not s2

    pl2.t = 0.08
    assert pl1.solid_occ() is s1
    assert pinned_backend.volume(pl1.solid_occ()) == pytest.approx(0.02, rel=1e-4)
    assert pl2.solid_occ() is not s2
    assert pinned_backend.volume(pl2.solid_occ()) == pytest.approx(0.08, rel=1e-4)


def test_evict_callback_is_noop_during_interpreter_shutdown(pinned_backend, monkeypatch):
    box = ada.PrimBox("b", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    box.solid_occ()
    ref, evictor = shape_cache._live_objects[id(box)]

    monkeypatch.setattr(shape_cache, "_is_finalizing", lambda: True)
    evictor(ref)
    assert len(shape_cache.occ_solid_cache) == 1


def test_pickle_and_deepcopy_do_not_alias_cached_bodies(pinned_backend):
    orig = ada.Plate("pl", SQUARE, 0.02, guid=SHARED_GUID)
    orig_solid = orig.solid_occ()
    orig_shell = orig.shell_occ()
    assert pinned_backend.volume(orig_solid) == pytest.approx(0.02, rel=1e-4)

    cloned = copy.deepcopy(orig)
    unpickled = pickle.loads(pickle.dumps(orig))

    assert cloned.guid == orig.guid
    assert unpickled.guid == orig.guid
    assert cloned.solid_occ() is not orig_solid
    assert unpickled.solid_occ() is not orig_solid
    assert cloned.shell_occ() is not orig_shell
    assert unpickled.shell_occ() is not orig_shell

    # Mutating a copy does not corrupt the original's geometry.
    cloned.t = 0.08
    unpickled.t = 0.12
    assert pinned_backend.volume(orig.solid_occ()) == pytest.approx(0.02, rel=1e-4)
    assert pinned_backend.volume(cloned.solid_occ()) == pytest.approx(0.08, rel=1e-4)
    assert pinned_backend.volume(unpickled.solid_occ()) == pytest.approx(0.12, rel=1e-4)


def test_invalidate_by_guid_and_by_object(pinned_backend):
    b1 = ada.PrimBox("b1", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    b2 = ada.PrimBox("b2", (3, 0, 0), (4, 1, 3), guid=SHARED_GUID)

    s1 = b1.solid_occ()
    s2 = b2.solid_occ()
    shape_cache.get_solid_distance(b1, b2)

    # Invalidating one object instance leaves the sibling with the same guid cached.
    shape_cache.invalidate(b1)
    assert shape_cache._key(b1) not in shape_cache.occ_solid_cache
    assert shape_cache._key(b2) in shape_cache.occ_solid_cache
    assert not shape_cache._distances
    assert b2.solid_occ() is s2
    assert b1.solid_occ() is not s1

    # Invalidating by guid string evicts every live object sharing that guid.
    shape_cache.get_solid_distance(b1, b2)
    shape_cache.invalidate(SHARED_GUID)
    assert not shape_cache.occ_solid_cache
    assert not shape_cache._distances
    assert not shape_cache._built_from


def test_cached_solid_by_guid_single_and_ambiguous(pinned_backend):
    with pytest.raises(KeyError):
        shape_cache.cached_solid_by_guid(SHARED_GUID)

    b1 = ada.PrimBox("b1", (0, 0, 0), (1, 1, 1), guid=SHARED_GUID)
    s1 = b1.solid_occ()
    assert shape_cache.cached_solid_by_guid(SHARED_GUID) is s1

    b2 = ada.PrimBox("b2", (0, 0, 0), (1, 1, 3), guid=SHARED_GUID)
    b2.solid_occ()
    with pytest.raises(KeyError):
        shape_cache.cached_solid_by_guid(SHARED_GUID)
