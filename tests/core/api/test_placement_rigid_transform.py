"""A placement turned by an angle whose axes don't fit in the rounding precision is still moved rigidly by the CAD
kernel, while a matrix with a real stretch is still refused."""

import numpy as np
import pytest

import ada
from ada.core.vector_transforms import nearest_rigid_transform


def _skewed_box() -> ada.PrimBox:
    axis = np.array([1.0, 2.0, 3.0])
    axis /= np.linalg.norm(axis)
    xdir = np.cross(axis, [0.0, 0.0, 1.0])
    xdir /= np.linalg.norm(xdir)
    return ada.PrimBox("box", (0, 0, 0), (1, 0.5, 0.2), placement=ada.Placement((1, 2, 3), xdir=xdir, zdir=axis))


def test_a_skewed_placement_has_a_rigid_world_matrix():
    box = _skewed_box()
    # the rounded axes are off a true rotation by more than a kernel accepts
    rounded = box.placement.get_absolute_placement(include_rotations=True).rot_matrix
    assert np.abs(rounded.T @ rounded - np.eye(3)).max() > 1e-9

    m = box.world_matrix()
    rot = m[:3, :3]
    assert np.abs(rot.T @ rot - np.eye(3)).max() < 1e-12
    assert np.linalg.det(rot) == pytest.approx(1.0, abs=1e-12)
    np.testing.assert_allclose(rot, rounded, atol=1e-6)
    np.testing.assert_allclose(m[:3, 3], [1, 2, 3])


@pytest.fixture
def active(monkeypatch):
    """Make ``backend`` the active one (what to_stp moves the bodies with) for the test."""
    import ada.cad as cad

    def use(backend):
        monkeypatch.setenv("ADAPY_CAD_BACKEND", "occ" if backend.name == "pythonocc-core" else "adacpp")
        cad.reset_active_backend()

    yield use
    cad.reset_active_backend()


def test_a_skewed_box_exports_to_step(tmp_path, backend, active):
    active(backend)
    (ada.Assembly() / (ada.Part("p") / _skewed_box())).to_stp(tmp_path / "box.stp")
    assert (tmp_path / "box.stp").stat().st_size > 0


def test_a_uniform_scale_is_kept_and_snapped():
    rot = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    m = np.eye(4)
    m[:3, :3] = 2.0 * (rot + 1e-8)
    out = nearest_rigid_transform(m)
    lin = out[:3, :3]
    np.testing.assert_allclose(lin, 2.0 * rot, atol=1e-7)
    scale2 = np.trace(lin.T @ lin) / 3.0
    assert scale2 == pytest.approx(4.0, rel=1e-6)
    assert np.abs(lin.T @ lin / scale2 - np.eye(3)).max() < 1e-12


def test_a_rounded_reflection_stays_a_reflection():
    """Snapped to a rotation, a mirrored placement would put its members somewhere else."""
    x, y = np.array([0.6, 0.8, 0.0]), np.array([-0.8, 0.6, 0.0])
    m = np.eye(4)
    m[:3, :3] = np.column_stack([-x, y, (0.0, 0.0, 1.0)]) + 1e-8
    lin = nearest_rigid_transform(m)[:3, :3]
    np.testing.assert_allclose(lin, m[:3, :3], atol=1e-7)
    assert np.abs(lin.T @ lin - np.eye(3)).max() < 1e-12


def test_a_real_stretch_is_left_for_the_kernel_to_refuse():
    m = np.diag([1.0, 1.001, 1.0, 1.0])
    np.testing.assert_array_equal(nearest_rigid_transform(m), m)


def test_the_kernel_still_refuses_a_real_stretch(backend):
    if backend.name == "pythonocc-core":
        pytest.skip("the rigid-transform refusal is the adacpp kernel's")
    shape = backend.make_box(1.0, 1.0, 1.0)
    stretch = nearest_rigid_transform(np.diag([1.0, 2.0, 1.0, 1.0]))
    with pytest.raises(ValueError, match="rigid or uniform-scale"):
        backend.transform(shape, stretch, True)
