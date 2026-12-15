"""Changing a Shape's units scales its kernel-free geometry, under any CAD backend.

The native exporters read ``solid_geom()`` / the stored NGEOM buffer, never a kernel
body, so a units change that only rescaled a pythonocc body left them writing the
model at the old size (and failed outright without pythonocc)."""

import importlib.util

import numpy as np
import pytest

import ada
from ada.api.shapes import ShapeProxy
from ada.base.units import Units
from ada.config import Config
from ada.geom import Geometry
from ada.geom.placement import Axis2Placement3D
from ada.geom.solids import Box

STEP_MM = "step_files/flat_plate_abaqus_10x10_mm.stp"


def _native_mesh_bounds(part, tmp_path) -> np.ndarray:
    """Bounds (metres) of the adacpp native STL export of ``part``."""
    from ada.cadit.ngeom.export import native_mesh_writers_available, native_to_mesh

    if not native_mesh_writers_available():
        pytest.skip("adacpp native mesh writers not available")
    trimesh = pytest.importorskip("trimesh")
    out = tmp_path / "out.stl"
    native_to_mesh(part, out, "stl")
    return np.asarray(trimesh.load(out).bounds)


@pytest.fixture
def eager_shapes(monkeypatch):
    monkeypatch.setenv("ADA_CAD_LAZY_SHAPE_STORE", "false")
    Config().reload_config()
    yield
    monkeypatch.delenv("ADA_CAD_LAZY_SHAPE_STORE")
    Config().reload_config()


def test_units_change_scales_solid_geom_and_drops_kernel_body():
    shp = ada.Shape("box", Geometry("box", Box(Axis2Placement3D((1, 0, 0)), 1.0, 2.0, 3.0)))
    shp._occ_cache = object()  # a stale body from the old unit
    shp.units = Units.MM
    g = shp.solid_geom().geometry
    assert (g.x_length, g.y_length, g.z_length) == (1000.0, 2000.0, 3000.0)
    assert np.allclose(g.position.location, (1000, 0, 0))
    assert shp._occ_cache is None


def test_native_export_size_survives_units_change(tmp_path):
    p = ada.Part("p") / ada.Shape("box", Geometry("box", Box(Axis2Placement3D(), 1.0, 2.0, 3.0)))
    before = _native_mesh_bounds(p, tmp_path)
    p.units = Units.MM  # the native mesh export is in metres whatever the model unit
    after = _native_mesh_bounds(p, tmp_path)
    assert np.allclose(before, [[0, 0, 0], [1, 2, 3]], atol=1e-6)
    assert np.allclose(after, before, atol=1e-6)


@pytest.mark.parametrize("lazy", [True, False], ids=["proxy", "eager"])
def test_from_step_source_units_mm_under_adacpp(example_files, tmp_path, request, lazy):
    if importlib.util.find_spec("adacpp") is None:
        pytest.skip("adacpp not installed")
    from ada.cad import active_backend
    from ada.cad.adacpp_backend import AdacppBackend

    if not isinstance(active_backend(), AdacppBackend):
        pytest.skip("adacpp is not the active CAD backend")
    if not lazy:
        request.getfixturevalue("eager_shapes")

    a_m = ada.from_step(example_files / STEP_MM, source_units=Units.M)
    a_mm = ada.from_step(example_files / STEP_MM, source_units=Units.MM)
    (shp,) = list(a_mm.get_all_physical_objects())
    assert isinstance(shp, ShapeProxy) is lazy
    assert shp.units == Units.M

    b_m = _native_mesh_bounds(a_m, tmp_path)
    b_mm = _native_mesh_bounds(a_mm, tmp_path)
    assert np.ptp(b_m, axis=0).max() > 1.0
    assert np.allclose(b_mm, b_m * 0.001, atol=1e-9)
