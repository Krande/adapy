"""An object the CAD backend cannot build still reaches the B-rep writer's STEP file, beside the objects it can
build, and one that no writer covers is named and counted."""

import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.cad import active_backend
from ada.config import logger
from ada.geom import Geometry
from ada.geom.placement import Axis2Placement3D


class _Unbuildable(ada.Shape):
    """A shape the CAD backend has no builder for."""

    def solid_occ(self):
        raise NotImplementedError("no builder")


def _bar(name="bar"):
    return _Unbuildable(name, geom=Geometry(name, so.Box.from_xyz_and_dims(0, 0, 0, 4.0, 0.2, 0.1)))


def _nobodys(name="nobodys"):
    ring = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]
    outline = cu.IndexedPolyCurve([cu.Edge(ring[i], ring[(i + 1) % 3]) for i in range(3)])
    profile = su.ArbitraryProfileDef(su.ProfileType.AREA, outline, [])
    solid = so.FixedReferenceSweptAreaSolid(profile, Axis2Placement3D(), cu.GeometricCurveSet([]))
    return _Unbuildable(name, geom=Geometry(name, solid))


@pytest.fixture
def warnings_visible(monkeypatch, caplog):
    monkeypatch.setattr(logger, "propagate", True)  # caplog listens on the root logger
    with caplog.at_level("WARNING", logger=logger.name):
        yield caplog


def _volumes(path):
    be = active_backend()
    return {d.name: be.volume(s) for d in be.read_step_shapes(path.read_bytes(), "M") for s in be.solids(d.shape)}


@pytest.mark.parametrize("units", ["m", "mm"])
def test_the_unbuilt_object_is_added_to_the_same_file(tmp_path, warnings_visible, units):
    out = tmp_path / "mixed.stp"
    part = ada.Part("p") / [ada.PrimBox("box", (0, 5, 0), (1, 6, 1)), _bar()]
    model = ada.Assembly("a") / part
    model.units = units
    stats = model.to_stp(out, writer="occ")

    assert stats["emitted"] == 2 and stats["skipped"] == 0
    assert _volumes(out) == pytest.approx({"box": 1.0, "bar": 0.2 * 0.1 * 4.0}, rel=1e-9)
    assert out.read_text().count("MANIFOLD_SOLID_BREP") == 2
    assert "bar" in warnings_visible.text


def test_an_object_no_writer_covers_is_named_and_counted(tmp_path, warnings_visible):
    out = tmp_path / "short.stp"
    model = ada.Assembly("a") / (ada.Part("p") / [ada.PrimBox("box", (0, 0, 0), (1, 1, 1)), _nobodys()])
    stats = model.to_stp(out, writer="occ")

    assert (stats["emitted"], stats["skipped"]) == (1, 1)
    assert stats["skipped_names"] == ["nobodys"]
    assert sum(stats["reasons"].values()) == 1
    assert "nobodys" in warnings_visible.text
    assert _volumes(out) == pytest.approx({"box": 1.0}, rel=1e-9)


def test_a_model_the_backend_builds_whole_reports_nothing_else(tmp_path):
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
    assert model.to_stp(tmp_path / "box.stp", writer="occ") == {"emitted": 1, "skipped": 0}
    assert _volumes(tmp_path / "box.stp") == pytest.approx({"box": 1.0}, rel=1e-9)


def test_a_file_without_a_solid_is_written_again_whole_and_says_so(monkeypatch, tmp_path, warnings_visible):
    from ada.comms.rest.converters.mesh_step import write_step_leaving_nothing_out

    # A backend that cannot read the kernel-free writer's B-rep back leaves the first file empty.
    monkeypatch.setattr("ada.cadit.step.write.unbuilt_solids._stream_shapes", lambda obj, units: ([], False))
    out = tmp_path / "again.stp"
    stats = write_step_leaving_nothing_out(ada.Assembly("a") / (ada.Part("p") / _bar()), out)
    assert stats["emitted"] == 1
    assert stats["writer"] == "stream"
    assert _volumes(out) == pytest.approx({"bar": 0.08}, rel=1e-9)
    assert "writing all 1 object(s) again" in warnings_visible.text


def test_a_swept_disk_solid_counts_as_a_solid(tmp_path):
    from ada.comms.rest.converters.mesh_step import _step_has_solids

    path = tmp_path / "disk.stp"
    path.write_text("#1=SWEPT_DISK_SOLID('',#2,0.1,$,0.,1.);\n")
    assert _step_has_solids(path)


def test_the_solid_roots_are_those_of_the_reader():
    from ada.cadit.step.write._solid_source import NATIVE_ROOT_KINDS
    from ada.comms.rest.converters.mesh_step import _STEP_SOLID_ROOTS

    assert {k.decode() for k in _STEP_SOLID_ROOTS} == NATIVE_ROOT_KINDS
