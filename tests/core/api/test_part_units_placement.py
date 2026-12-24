"""``Assembly.units = MM`` converts Part (and Shape) placements along with the geometry.

The units setters scaled every object's geometry but left each Part's placement origin --
a length in its parent's frame -- in the old unit, so a millimetre model placed its
sub-parts at metre offsets: STEP/IFC/GLB exports came out scrambled after a unit change.
The default STEP writer also declared metres whatever the model's units."""

import numpy as np
import pytest

import ada
from ada.base.units import Units


def _model() -> ada.Assembly:
    inner = ada.Part("inner", placement=ada.Placement(origin=(0.5, 0.25, 1.0)))
    inner.add_shape(ada.PrimBox("box_in", (0, 0, 0), (1, 2, 0.5)))
    inner.add_shape(ada.PrimBox("box_off", (0, 0, 0), (0.3, 0.3, 0.3), origin=(-1.0, -2.0, 0.5)))
    inner.add_beam(ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE300"))
    inner.add_plate(ada.Plate("pl_off", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.02, origin=(0, 0, -2.0)))
    mid = ada.Part("mid", placement=ada.Placement(origin=(3.0, 0.0, 0.0)))
    mid.add_plate(ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.02))
    mid.add_part(inner)
    top = ada.Part("top", placement=ada.Placement(origin=(0.0, 10.0, 0.0)))
    top.add_shape(ada.PrimCyl("cyl", (0, 0, 0), (0, 0, 1), 0.2))
    top.add_part(mid)
    return ada.Assembly("a") / top


def _object_bounds(a: ada.Assembly, scale: float = 1.0) -> dict[str, np.ndarray]:
    return {
        o.name: np.asarray(a.to_trimesh_scene(filter_by_guids=[o.guid]).bounds) * scale
        for o in a.get_all_physical_objects()
    }


def test_units_change_scales_part_and_shape_placements():
    a = _model()
    a.units = Units.MM
    assert np.allclose(a.get_by_name("inner").placement.origin, (500.0, 250.0, 1000.0))
    assert np.allclose(a.get_by_name("mid").placement.origin, (3000.0, 0.0, 0.0))
    assert np.allclose(a.get_by_name("top").placement.origin, (0.0, 10000.0, 0.0))
    box_off = a.get_by_name("box_off")
    assert np.allclose(box_off.placement.origin, (-1000.0, -2000.0, 500.0))
    # the world position of every object moves with the unit, not just its size
    box_in = a.get_by_name("box_in")
    assert np.allclose(box_in.placement.get_absolute_placement().origin, (3500.0, 10250.0, 1000.0))
    # a second assignment of the same unit is a no-op
    a.units = Units.MM
    assert np.allclose(a.get_by_name("inner").placement.origin, (500.0, 250.0, 1000.0))
    # and the round trip restores metres
    a.units = Units.M
    assert np.allclose(box_in.placement.get_absolute_placement().origin, (3.5, 10.25, 1.0))


def test_shared_placement_scaled_once():
    shared = ada.Placement(origin=(1.0, 2.0, 3.0))
    a = ada.Assembly("a") / [ada.Part("p1", placement=shared), ada.Part("p2", placement=shared)]
    a.units = Units.MM
    for name in ("p1", "p2"):
        assert np.allclose(a.get_by_name(name).placement.origin, (1000.0, 2000.0, 3000.0))


def test_view_bounds_follow_units_change():
    ref = _object_bounds(_model())
    a = _model()
    a.units = Units.MM
    got = _object_bounds(a, 0.001)
    assert ref.keys() == got.keys()
    for name in ref:
        assert np.allclose(got[name], ref[name], atol=1e-6), name


def _solids_read_back(path) -> list[float]:
    from ada.cad import active_backend

    backend = active_backend()
    shapes = backend.read_step_shapes(path.read_bytes(), "M")
    return sorted(backend.volume(s) for d in shapes for s in backend.solids(d.shape))


@pytest.mark.parametrize("writer", ["occ", "native", "stream"])
def test_step_round_trip_after_units_change(tmp_path, writer):
    """STEP written in metres and after ``units = MM`` reads back (``from_step`` honours the
    file's unit) to the same metre bounds, solid by solid, and a CAD kernel finds the same solids in both."""
    m_file, mm_file = tmp_path / "m.stp", tmp_path / "mm.stp"
    a = _model()
    a.units = Units.MM
    if writer == "native":
        from ada.cadit.ngeom.export import (
            NativeExportUnsupported,
            native_mesh_writers_available,
        )

        if not native_mesh_writers_available():
            pytest.skip("adacpp native writer not available")
        try:
            _model().to_stp(m_file, writer=writer)
        except NativeExportUnsupported as exc:
            # A build whose solids no STEP reader finds: no file then, in either unit, and the reason.
            assert "STEP readers find no solid" in str(exc) or "do not read back" in str(exc)
            with pytest.raises(NativeExportUnsupported):
                a.to_stp(mm_file, writer=writer)
            assert list(tmp_path.iterdir()) == []
            return
    else:
        _model().to_stp(m_file, writer=writer)
    a.to_stp(mm_file, writer=writer)
    solids = _solids_read_back(m_file)
    assert len(solids) == len(list(a.get_all_physical_objects()))
    assert _solids_read_back(mm_file) == pytest.approx(solids, rel=1e-6)
    ref, got = _object_bounds(ada.from_step(m_file)), _object_bounds(ada.from_step(mm_file))
    assert len(ref) == len(got) > 0
    ref_sorted = sorted(ref.values(), key=lambda b: tuple(np.round(b.ravel(), 3)))
    got_sorted = sorted(got.values(), key=lambda b: tuple(np.round(b.ravel(), 3)))
    for r, g in zip(ref_sorted, got_sorted):
        # tessellation of the curved faces differs a little between the two unit scales
        assert np.allclose(g, r, atol=5e-3), f"{writer}: {g.tolist()} != {r.tolist()}"


def test_ifc_round_trip_after_units_change(tmp_path):
    def model():  # no beam: an IFC re-read of a millimetre beam profile is a separate issue
        a = _model()
        bm = a.get_by_name("bm")
        bm.parent.beams.remove(bm)
        return a

    model().to_ifc(tmp_path / "m.ifc")
    a = model()
    a.units = Units.MM
    a.to_ifc(tmp_path / "mm.ifc")
    a_m, a_mm = ada.from_ifc(tmp_path / "m.ifc"), ada.from_ifc(tmp_path / "mm.ifc")
    ref = _object_bounds(a_m)
    got = _object_bounds(a_mm, 0.001 if a_mm.units == Units.MM else 1.0)
    assert ref.keys() == got.keys()
    for name in ref:
        assert np.allclose(got[name], ref[name], atol=5e-3), name


def test_glb_after_units_change(tmp_path):
    trimesh = pytest.importorskip("trimesh")
    _model().to_gltf(tmp_path / "m.glb")
    a = _model()
    a.units = Units.MM
    a.to_gltf(tmp_path / "mm.glb")
    ref = trimesh.load(tmp_path / "m.glb").bounds
    got = trimesh.load(tmp_path / "mm.glb").bounds
    assert np.allclose(got, ref, atol=1e-5)
