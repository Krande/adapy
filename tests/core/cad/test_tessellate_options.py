"""``CadBackend.tessellate``: its options on every kernel, and that a body is meshed by its own one."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import numpy as np
import pytest

import ada
from ada.geom.booleans import BoolOpEnum
from ada.visit import tessellate as visit_tessellate
from ada.visit.tessellate import tessellate_shape


def _count(mesh) -> int:
    return len(mesh.indices) // 3


def _is_occ(backend) -> bool:
    return backend.name == "pythonocc-core"


def _empty(backend):
    return backend.boolean(BoolOpEnum.DIFFERENCE, backend.make_box(1, 1, 1), backend.make_box(1, 1, 1))


@pytest.fixture
def no_density_settings(monkeypatch):
    for name in ("LINEAR_DEFLECTION", "ANGULAR_DEG", "RELATIVE"):
        monkeypatch.delenv(f"ADA_OCC_TESS_{name}", raising=False)


@pytest.fixture
def warnings_of_tessellate(monkeypatch):
    visit_tessellate._warn_once.cache_clear()
    said = []
    monkeypatch.setattr(visit_tessellate.logger, "warning", said.append)
    yield said
    visit_tessellate._warn_once.cache_clear()


def test_a_body_is_meshed_by_the_backend_that_made_it(both_backends, monkeypatch):
    """Whichever backend is active: a shape is only readable by its own kernel."""
    asked = []
    for backend in both_backends:

        def spy(self, *args, _real=type(backend).tessellate, **kwargs):
            asked.append(self.name)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(type(backend), "tessellate", spy)

    try:
        for active in ("occ", "adacpp"):
            monkeypatch.setenv("ADAPY_CAD_BACKEND", active)
            ada.cad.reset_active_backend()
            for backend in both_backends:
                asked.clear()
                mesh = tessellate_shape(backend.make_box(1.0, 2.0, 3.0))
                assert asked == [backend.name]
                assert _count(mesh) == 12
    finally:
        ada.cad.reset_active_backend()


def test_the_default_mesh_has_unit_normals_for_every_vertex(pinned_backend, no_density_settings):
    mesh = tessellate_shape(pinned_backend.make_cylinder(1.0, 2.0))
    normals = np.asarray(mesh.normals).reshape(-1, 3)
    assert normals.size == mesh.positions.size > 0
    assert np.allclose(np.linalg.norm(normals, axis=1), 1.0, atol=1e-5)
    assert mesh.indices is mesh.faces


def test_the_plain_call_gives_the_mesh_of_tessellate_shape(pinned_backend, no_density_settings):
    plain = pinned_backend.tessellate(pinned_backend.make_cylinder(1.0, 2.0))
    shaped = tessellate_shape(pinned_backend.make_cylinder(1.0, 2.0))
    assert np.array_equal(np.asarray(plain.positions), shaped.positions)
    assert np.array_equal(np.asarray(plain.indices), shaped.faces)


def test_an_angle_makes_the_mesh_finer_or_is_refused(backend):
    def mesh(**options):
        return backend.tessellate(backend.make_cylinder(1.0, 2.0), 0.5, **options)

    if not _is_occ(backend):
        with pytest.raises(NotImplementedError, match="angular_deflection"):
            mesh(angular_deflection=0.1)
        return
    assert _count(mesh(angular_deflection=0.1)) > _count(mesh(angular_deflection=0.5)) == _count(mesh())


def test_a_relative_deflection_does_not_depend_on_the_size_or_is_refused(backend):
    def count(radius, **options):
        return _count(backend.tessellate(backend.make_cylinder(radius, 2 * radius), 0.001, **options))

    if not _is_occ(backend):
        with pytest.raises(NotImplementedError, match="relative"):
            count(1.0, relative=True)
        return
    assert count(1.0, relative=True) == count(100.0, relative=True)
    assert count(1.0) < count(100.0)


def test_quality_scales_the_default_density_or_is_refused(backend, no_density_settings):
    def count(**options):
        return _count(backend.tessellate(backend.make_sphere(1.0), **options))

    if not _is_occ(backend):
        with pytest.raises(NotImplementedError, match="quality"):
            count(quality=0.25)
        return
    assert count(quality=0.25) > count() == count(quality=1.0)


def test_edges_are_given_as_points_or_refused(backend, no_density_settings):
    if not _is_occ(backend):
        with pytest.raises(NotImplementedError, match="edges"):
            backend.tessellate(backend.make_box(1.0, 1.0, 1.0), edges=True)
        return
    mesh = backend.tessellate(backend.make_box(1.0, 1.0, 1.0), edges=True)
    assert mesh.edges and all(e.ndim == 2 and e.shape[1] == 3 and len(e) >= 2 for e in mesh.edges)
    assert np.allclose(np.abs(np.concatenate(mesh.edges)), 0.5)
    assert backend.tessellate(backend.make_box(1.0, 1.0, 1.0)).edges is None


@pytest.mark.parametrize(
    "options",
    [{"angular_deflection": 0.1}, {"relative": True}, {"linear_deflection": 0.1, "quality": 0.5}],
)
def test_options_that_say_nothing_together_are_an_error(backend, options):
    with pytest.raises(ValueError, match="tessellate"):
        backend.tessellate(backend.make_box(1.0, 1.0, 1.0), **options)


@pytest.mark.parametrize("deflection", [-1.0, 0.1])
def test_nothing_to_mesh_gives_an_empty_mesh_when_asked(backend, deflection):
    mesh = backend.tessellate(_empty(backend), deflection, empty_ok=True)
    assert len(mesh.positions) == len(mesh.indices) == 0


def test_a_mesh_without_a_refused_option_is_given_with_one_warning(
    pinned_backend, no_density_settings, warnings_of_tessellate
):
    meshes = [tessellate_shape(pinned_backend.make_sphere(1.0), quality=0.25) for _ in range(2)]
    plain = tessellate_shape(pinned_backend.make_sphere(1.0))
    if _is_occ(pinned_backend):
        assert _count(meshes[0]) > _count(plain)
        assert warnings_of_tessellate == []
    else:
        assert np.array_equal(meshes[0].positions, plain.positions)
        assert len(warnings_of_tessellate) == 1 and "quality" in warnings_of_tessellate[0]


def test_the_density_settings_win_over_quality_with_a_warning(occ_backend, monkeypatch, warnings_of_tessellate):
    monkeypatch.setenv("ADA_OCC_TESS_LINEAR_DEFLECTION", "0.01")
    with pytest.raises(NotImplementedError, match="occ_tess"):
        occ_backend.tessellate(occ_backend.make_sphere(1.0), quality=0.25)
    scaled = tessellate_shape(occ_backend.make_sphere(1.0), quality=0.25)
    assert np.array_equal(scaled.positions, tessellate_shape(occ_backend.make_sphere(1.0)).positions)
    assert len(warnings_of_tessellate) == 1


def test_the_moved_names_still_import_and_load_no_kernel():
    """Also that importing the module, and taking such a name from it, loads neither kernel."""
    code = (
        "import sys, ada, ada.cad, ada.visit.tessellate\n"
        "assert not [m for m in sys.modules if m.startswith('ada.occ')]\n"
        "from ada.visit.tessellate import (_drop_runaway_triangles, _edge_hull_box, _has_meshable_extent,\n"
        "    _tessellate_brepmesh, _vertex_normals, TriangleMesh, tessellate_advanced_face)\n"
        "from ada.occ.tessellating import tessellate_advanced_face as old\n"
        "assert old is tessellate_advanced_face\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in ('OCC', 'adacpp')]\n"
        "assert not loaded, loaded\n"
    )
    package = str(pathlib.Path(ada.__file__).resolve().parent.parent)
    path = os.pathsep.join(p for p in (package, os.environ.get("PYTHONPATH", "")) if p)
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": path}
    )
    assert done.returncode == 0, done.stderr
