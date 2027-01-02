"""A face of a surface of revolution keeps its size in a STEP file that a CAD kernel writes again.

Such a surface begins at its generatrix. With a border of the face there, the last digit of a coordinate decides
whether an edge begins at 0 or just short of a full turn, and a kernel can read the rest of the turn as the face. The
nudges move the end of the path by less than any tolerance; each of them gave a wrong volume.
"""

from __future__ import annotations

import io
import math
import re

import pytest

import ada
import ada.geom.surfaces as su
from ada.api.curves import CurveOpen3d
from ada.cad import active_backend
from ada.cadit.step.write import unbuilt_solids
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
from ada.config import logger
from ada.geom import Geometry, revolution_seam
from ada.geom.sweep_brep import swept_solid_to_shell

pytestmark = pytest.mark.adacpp

NUDGED = [
    *((45.0, 0.4, nudge) for nudge in (0.0, 1e-14, -3e-14, -3e-13, 5e-12, 1e-11, -1e-10)),
    *((60.0, 0.35, nudge) for nudge in (0.0, -3e-13, -2e-12, 8e-12, -1e-11, 3e-11)),
]


def _model(angle, radius, nudge=0.0):
    turn = math.radians(angle)
    path = CurveOpen3d([(0, 0, 0), (1, 0, 0, radius), (1 + math.cos(turn) + nudge, math.sin(turn), 0)])
    return ada.Assembly("a") / (ada.Part("p") / ada.BeamSweep("m", curve=path, sec="IPE200"))


def _volume(angle, radius):
    turn = math.radians(angle)
    metre = ada.Beam("straight", (0, 0, 0), (1, 0, 0), "IPE200").solid_occ()
    return active_backend().volume(metre) * (2.0 - 2.0 * radius * math.tan(turn / 2.0) + radius * turn)


def _solid(path):
    backend = active_backend()
    (solid,) = [s for read in backend.read_step_shapes(path.read_bytes(), "M") for s in backend.solids(read.shape)]
    assert backend.is_valid(solid)
    return solid


def _check(path, angle, radius):
    backend, solid = active_backend(), _solid(path)
    assert backend.volume(solid) == pytest.approx(_volume(angle, radius), rel=1e-6)
    kinds = [backend.face_surface_type(f) for f in backend.faces(solid)]
    # 12 sides along two legs and the bend, and two ends. The rounded ends of the arc leave the profile a little beside
    # the plane through its axis: the sides for which that is too much are exact as surfaces of revolution only.
    revolved = {45.0: 2, 60.0: 4}[angle]
    assert len(kinds) == 38
    assert (kinds.count("revolution"), kinds.count("plane") + kinds.count("cylinder")) == (revolved, 38 - revolved)


@pytest.mark.parametrize(("angle", "radius", "nudge"), NUDGED)
def test_a_rounded_bend_keeps_its_volume(tmp_path, angle, radius, nudge):
    stats = _model(angle, radius, nudge).to_stp(tmp_path / "out.stp", writer="occ")

    assert stats == {"emitted": 1, "skipped": 0}
    _check(tmp_path / "out.stp", angle, radius)


@pytest.mark.parametrize(("angle", "radius", "nudge"), NUDGED)
def test_a_face_read_from_a_file_with_its_border_on_the_seam(tmp_path, monkeypatch, angle, radius, nudge):
    """The faces of a file can lie like that, and come to the writer as they are."""
    with monkeypatch.context() as as_stated:
        as_stated.setattr(revolution_seam, "with_seam_off_the_face", lambda surface, bounds: surface)
        _model(angle, radius, nudge).to_stp(tmp_path / "in.stp", writer="stream")

    ada.from_step(tmp_path / "in.stp", reader="auto").to_stp(tmp_path / "out.stp")

    _check(tmp_path / "out.stp", angle, radius)


@pytest.fixture
def warnings(monkeypatch, caplog):
    monkeypatch.setattr(logger, "propagate", True)  # caplog listens on the root logger
    caplog.set_level("WARNING", logger=logger.name)
    return caplog


def test_a_volume_that_does_not_read_back_is_reported(tmp_path, monkeypatch, warnings):
    """The kernel's answer to a border on the seam depends on the last digits, so the file read back is made up."""
    backend = active_backend()
    _model(45.0, 0.4).to_stp(tmp_path / "right.stp")
    assert "but a CAD kernel reads" not in warnings.text

    _model(60.0, 0.35).to_stp(tmp_path / "other.stp")
    other = backend.read_step_shapes((tmp_path / "other.stp").read_bytes(), "M")
    shape = _solid(tmp_path / "right.stp")
    assert not unbuilt_solids.report_misread(shape, "m")
    monkeypatch.setattr(type(backend), "read_step_shapes", lambda *_: other)
    assert unbuilt_solids.report_misread(shape, "m")
    assert "'m' has a volume of 0.0054027, but a CAD kernel reads 0.00534708 from the file" in warnings.text


def test_a_shape_without_such_a_surface_is_not_read_back(monkeypatch):
    backend = active_backend()
    monkeypatch.setattr(type(backend), "write_step_solids", lambda *_: pytest.fail("written for the check"))
    assert not unbuilt_solids.report_misread(ada.PrimCyl("c", (0, 0, 0), (0, 0, 1), 0.2).solid_occ(), "c")


def test_a_beam_cut_in_two_is_compared_solid_by_solid(tmp_path, monkeypatch, warnings):
    """Several solids are read as one compound, and each once more."""
    backend, model, path = active_backend(), _model(45.0, 0.4), tmp_path / "out.stp"
    next(model.get_all_physical_objects()).add_boolean(ada.PrimBox("cut", (0.3, -1, -1), (0.5, 1, 1)))

    model.to_stp(path, writer="occ")

    assert "but a CAD kernel reads" not in warnings.text
    metre = backend.volume(ada.Beam("straight", (0, 0, 0), (1, 0, 0), "IPE200").solid_occ())
    read = backend.read_step_shapes(path.read_bytes(), "M")
    (compound,) = [r.shape for r in read if len(backend.solids(r.shape)) == 2]
    volume = _volume(45.0, 0.4) - 0.2 * metre
    assert backend.volume(compound) == pytest.approx(volume, rel=1e-6)

    assert not unbuilt_solids.report_misread(compound, "m")
    _model(60.0, 0.35).to_stp(path)
    other = backend.read_step_shapes(path.read_bytes(), "M")
    monkeypatch.setattr(type(backend), "read_step_shapes", lambda *_: other)
    assert unbuilt_solids.report_misread(compound, "m")
    assert f"'m' has a volume of {volume:g}, but a CAD kernel reads 0.00534708 from the file" in warnings.text


def _open_shell():
    shell = swept_solid_to_shell(next(_model(45.0, 0.4).get_all_physical_objects()).solid_geom().geometry).outer
    return active_backend().build(Geometry("open", su.OpenShell(shell.cfs_faces[:-1])))


def test_a_shell_has_no_volume_to_compare(monkeypatch, warnings):
    backend, shell = active_backend(), _open_shell()
    assert "revolution" in {backend.face_surface_type(f) for f in backend.faces(shell)}
    assert not backend.solids(shell) and backend.volume(shell) > 1e-3

    monkeypatch.setattr(type(backend), "write_step_solids", lambda *_: pytest.fail("written for the check"))
    assert not unbuilt_solids.report_misread(shell, "m")
    assert "but a CAD kernel reads" not in warnings.text


def test_only_the_solids_of_a_shape_are_compared(tmp_path, warnings):
    """One representation of a solid and of loose faces is read as one compound."""
    backend, file = active_backend(), io.StringIO()
    with Ap242StreamWriter(file, assembly=False) as writer:
        for angle, radius in ((45.0, 0.4), (60.0, 0.35)):
            beam = next(_model(angle, radius).get_all_physical_objects())
            assert writer.add_brep(swept_solid_to_shell(beam.solid_geom().geometry).outer)
    text, n = re.subn(
        r"MANIFOLD_SOLID_BREP\(('.*?'),(#\d+)\)", r"SHELL_BASED_SURFACE_MODEL(\1,(\2))", file.getvalue(), count=1
    )
    assert n == 1
    shape = backend.read_step_shapes(text.encode(), "M")[0].shape
    (solid,) = backend.solids(shape)
    assert backend.volume(shape) > 1.5 * backend.volume(solid)

    assert not unbuilt_solids.report_misread(shape, "m")
    assert "but a CAD kernel reads" not in warnings.text
