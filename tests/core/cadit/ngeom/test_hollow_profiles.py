"""A profile with a void gives a hollow solid in the NGEOM mesher, whichever way its loops run."""

import numpy as np
import pytest

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.cadit.ngeom import serialize, serialize_geometries
from ada.geom.placement import Axis2Placement3D, Direction


def _square(width, ccw):
    h = width / 2
    points = [(-h, -h), (h, -h), (h, h), (-h, h)][:: 1 if ccw else -1]
    return cu.PolyLine([*points, points[0]])


def _solid(kind, outline_ccw, void_ccw):
    profile = su.ArbitraryProfileDef(su.ProfileType.AREA, _square(1.0, outline_ccw), [_square(0.5, void_ccw)])
    place = Axis2Placement3D((0, 0, 0), (0, 0, 1), (1, 0, 0))
    if kind == "extruded":
        return so.ExtrudedAreaSolid(profile, place, 2.0, Direction(0, 0, 1))
    path = cu.PolyLine([(0, 0, 0), (0, 0, 1), (0, 0, 2)])
    return so.FixedReferenceSweptAreaSolid(profile, place, path, Direction(1, 0, 0))


@pytest.mark.parametrize("void_ccw", [True, False])
@pytest.mark.parametrize("outline_ccw", [True, False])
@pytest.mark.parametrize("track", ["libtess2", "cdt"])
@pytest.mark.parametrize("kind", ["extruded", "swept"])
def test_a_void_is_cut_out_and_open_at_both_ends(kind, track, outline_ccw, void_ccw):
    cad = pytest.importorskip("adacpp").cad
    trimesh = pytest.importorskip("trimesh")
    blob = serialize_geometries([("tube", _solid(kind, outline_ccw, void_ccw))])
    got = cad.tessellate_stream(blob, pipeline=track)
    mesh = trimesh.Trimesh(
        np.asarray(got.positions, float).reshape(-1, 3), np.asarray(got.indices).reshape(-1, 3), process=True
    )
    mesh.merge_vertices()
    assert mesh.is_watertight
    assert mesh.volume == pytest.approx((1.0 - 0.25) * 2.0, rel=1e-6)  # positive: the faces look outwards
    # A bore sealed off at the ends would have the same volume, and more area.
    assert mesh.area == pytest.approx(4 * 1.0 * 2.0 + 4 * 0.5 * 2.0 + 2 * 0.75, rel=1e-6)


@pytest.mark.parametrize("version, booleans", [("0.62.0", 1), ("0.63.1", 0), ("0.64.0", 0), (None, 0)])
def test_only_an_older_kernel_gets_a_void_as_a_boolean(monkeypatch, version, booleans):
    """It gives a swept void no walls. A newer one does, and a boolean would take its mesher about 15 times as long."""
    import importlib.metadata

    def installed(name):
        if version is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return version

    kinds = []
    add = serialize._Encoder._add
    monkeypatch.setattr(
        serialize._Encoder, "_add", lambda self, kind, body: kinds.append(kind) or add(self, kind, body)
    )
    monkeypatch.setattr(importlib.metadata, "version", installed)
    serialize._kernel_walls_swept_voids.cache_clear()
    try:
        serialize_geometries([("tube", _solid("swept", True, True))])
    finally:
        serialize._kernel_walls_swept_voids.cache_clear()
    assert kinds.count(serialize._BOOLEAN_RESULT) == booleans


def test_a_bent_box_section_stays_hollow_in_native_ifc(tmp_path):
    """Written as one swept body with a void. As a boolean of two sweeps, ifcopenshell read it with its bore filled."""
    ifcopenshell = pytest.importorskip("ifcopenshell")
    pytest.importorskip("ifcopenshell.geom")
    from ada import Assembly, BeamSweep, Part
    from ada.cadit.ifc.write.native_ifc_writer import native_ifc_writer_available

    if not native_ifc_writer_available():
        pytest.skip("needs the native IFC writer")
    if not serialize._kernel_walls_swept_voids():
        pytest.skip("an older kernel gets the void as a boolean")
    radius, s = 5.0, 0.5**0.5
    path = cu.ArcLine((0, 0, 0), (radius * s, 0, radius * (1 - s)), (radius, 0, radius))
    beam = BeamSweep("bend", path, "BOX300x200x10x10", up=(0, 1, 0))
    (Assembly("a") / (Part("p") / beam)).to_ifc(tmp_path / "bend.ifc", writer="native")

    model = ifcopenshell.open(tmp_path / "bend.ifc")
    assert not model.by_type("IfcBooleanResult")
    shape = ifcopenshell.geom.create_shape(ifcopenshell.geom.settings(), model.by_type("IfcBeam")[0]).geometry
    p, t = np.array(shape.verts).reshape(-1, 3), np.array(shape.faces).reshape(-1, 3)
    volume = np.einsum("ij,ij->i", p[t[:, 0]], np.cross(p[t[:, 1]], p[t[:, 2]])).sum() / 6
    assert volume == pytest.approx(beam.section.properties.Ax * radius * np.pi / 2, rel=0.01)
