"""A T, a channel and an I with two different flanges, upright and turned by half a turn, off the line they are extruded
along. Every one is compared with the body ifcopenshell builds from the same file: its volume, its centroid, its box, and
the area and the second moments of area its mesh has in the axes of the beam that was read."""

from __future__ import annotations

import os
from typing import NamedTuple

import numpy as np
import pytest
from tests.core.cadit.ifc.read.beams.test_outline_turned import (
    _along_an_arc,
    _both_sides,
    _profile,
)
from tests.core.cadit.ifc.read.beams.test_profile_place import (
    ROLLED,
    _by_ifcopenshell,
    _by_member_scan,
    _File,
)

import ada
from ada.api.beams.justification import section_centroid_offset_local
from ada.cad import shape_cache
from ada.cadit.ifc.native_caps import native_writes_typed
from ada.config import Config

ENV = "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE"
LENGTH = 2.0
#: Of 300 mm height: a T, a channel, and an I with a flange of 200 x 20 above one of 100 x 12
STATED = {
    "T": ("IfcTShapeProfileDef", dict(Depth=0.3, FlangeWidth=0.2, WebThickness=0.01, FlangeThickness=0.02)),
    "channel": ("IfcUShapeProfileDef", dict(Depth=0.3, FlangeWidth=0.1, WebThickness=0.01, FlangeThickness=0.02)),
    "unequal I": (
        "IfcAsymmetricIShapeProfileDef",
        dict(OverallDepth=0.3, WebThickness=0.01, TopFlangeWidth=0.2, TopFlangeThickness=0.02)
        | dict(BottomFlangeWidth=0.1, BottomFlangeThickness=0.012),
    ),
}
POINTS = {
    "T": _both_sides([(0.005, -0.15), (0.005, 0.13), (0.1, 0.13), (0.1, 0.15)]),
    "channel": [(-0.05, -0.15), (0.05, -0.15), (0.05, -0.13), (-0.04, -0.13)]
    + [(-0.04, 0.13), (0.05, 0.13), (0.05, 0.15), (-0.05, 0.15)],
    "unequal I": _both_sides(
        [(0.05, -0.15), (0.05, -0.138), (0.005, -0.138), (0.005, 0.13), (0.1, 0.13), (0.1, 0.15)],
    ),
}
TYPES = {
    "T": ada.Section.TYPES.TPROFILE,
    "channel": ada.Section.TYPES.CHANNEL,
    "unequal I": ada.Section.TYPES.IPROFILE,
}
SECTIONS = {
    "T": dict(h=0.3, w_top=0.2, w_btn=0.01, t_w=0.01, t_ftop=0.02, t_fbtn=0.02),
    "channel": dict(h=0.3, w_top=0.1, w_btn=0.1, t_w=0.01, t_ftop=0.02, t_fbtn=0.02),
    "unequal I": dict(h=0.3, w_top=0.2, w_btn=0.1, t_w=0.01, t_ftop=0.02, t_fbtn=0.012),
}
#: An I is the same section with its flanges swapped. An outline of one that is turned is read so, and is not turned.
SWAPPED_I = SECTIONS["unequal I"] | dict(w_top=0.1, w_btn=0.2, t_ftop=0.012, t_fbtn=0.02)
WAYS = {"upright": 1, "turned": -1}
#: Where the middle of the box of the profile is from the line: its top centre on it (cardinal point 8), its left bottom
#: corner (1), and neither
PLACES = {"top centre": (0.0, -0.15), "corner": (-0.05, 0.15), "anywhere": (0.03, 0.07)}


class Body(NamedTuple):
    volume: float
    centroid: np.ndarray
    box: np.ndarray
    #: The integral of x x^T over the volume, about the centroid
    moments: np.ndarray


def _seen(path) -> Body:
    """The one beam of the file, as ifcopenshell builds it"""
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.shape as shape

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    f = ifcopenshell.open(str(path))  # kept: the kernel reads it
    (beam,) = f.by_type("IfcBeam")
    geometry = ifcopenshell.geom.create_shape(settings, beam).geometry
    points = shape.get_vertices(geometry)
    middle = points.mean(axis=0)
    corners = (points - middle)[shape.get_faces(geometry)]  # a tetrahedron to the middle for each triangle
    volumes = np.linalg.det(corners) / 6
    volume = volumes.sum()
    sums = corners.sum(axis=1)
    centroid = volumes @ sums / 4 / volume
    about_middle = np.einsum("t,tki,tkj->ij", volumes, corners, corners) + np.einsum("t,ti,tj->ij", volumes, sums, sums)
    moments = about_middle / 20 - volume * np.outer(centroid, centroid)
    return Body(volume, middle + centroid, np.array([points.min(axis=0), points.max(axis=0)]), moments)


def _assert_body(beam, body: Body, backend, near=1e-6) -> None:
    shape_cache.invalidate(beam.guid)  # a beam read back has the guid, and so the kept body, of the one written
    solid = beam.shape_global()
    assert backend.volume(solid) == pytest.approx(body.volume, rel=near)
    np.testing.assert_allclose(np.ravel(backend.mass_props([solid]).centroids), body.centroid, atol=near)
    box = backend.bbox(solid, optimal=True, use_mesh=False)
    np.testing.assert_allclose(np.reshape(box, (2, 3)), body.box, atol=near)


@pytest.fixture(params=["centroid", "origin"])
def reference(request):
    """What a beam without an offset has on its line"""
    before = os.environ.get(ENV)
    Config().update_config_globally("geom_beam_no_offset_reference", request.param)
    yield request.param
    os.environ.pop(ENV, None)
    if before is not None:
        os.environ[ENV] = before
    Config().reload_config()


@pytest.fixture
def assert_is(pinned_backend):
    def check(beam: ada.Beam, kind: str, body: Body, sizes: dict | None = None) -> None:
        sizes = sizes or SECTIONS[kind]
        assert type(beam) is ada.Beam
        assert beam.section.type == TYPES[kind]
        assert {k: getattr(beam.section, k) for k in sizes} == pytest.approx(sizes)

        _assert_body(beam, body, pinned_backend)
        up, across = (_global(beam, v) for v in (beam.up, beam.yvec))
        properties = beam.section.properties
        assert properties.Ax == pytest.approx(body.volume / LENGTH, rel=1e-6)
        assert properties.Iy == pytest.approx(up @ body.moments @ up / LENGTH, rel=1e-5)
        assert properties.Iz == pytest.approx(across @ body.moments @ across / LENGTH, rel=1e-5)

    return check


def _assert_mesh_is_on(beam: ada.Beam, body: Body) -> None:
    """The elements have their centroids on that of the body, and the z axis of their section up as the beam has it"""
    part = beam.parent
    ends = []
    for el in part.to_fem_obj(5.0, "line").elements.lines:
        ecc = el.eccentricity
        for node, end in ((el.nodes[0], ecc and ecc.end1), (el.nodes[-1], ecc and ecc.end2)):
            ends.append(np.asarray(node.p, dtype=float) + (end.ecc_vector if end else np.zeros(3)))
        np.testing.assert_allclose(el.fem_sec.local_z, _global(beam, beam.up), atol=1e-9)
    np.testing.assert_allclose(np.mean(ends, axis=0), body.centroid, atol=1e-6)


def _global(beam, v) -> np.ndarray:
    return np.asarray(beam.placement.get_absolute_placement().rot_matrix).T @ np.asarray(v, dtype=float)


def _only_one(of):
    def one(path):
        (obj,) = of(path).get_all_physical_objects()
        return obj

    return one


READERS = {"ifcopenshell": _only_one(_by_ifcopenshell), "member scan": _only_one(_by_member_scan)}


@pytest.fixture(params=READERS)
def read(request):
    return READERS[request.param]


@pytest.fixture(params=["native", "ifcopenshell"])
def writer(request):
    if request.param == "native" and not native_writes_typed():
        pytest.skip("the installed adacpp has no complete IFC writer")
    return request.param


def _assert_same(body: Body, other: Body) -> None:
    for name, value in body._asdict().items():
        np.testing.assert_allclose(value, getattr(other, name), atol=1e-6, err_msg=name)


def _file(path, kind, stated_as, way, at):
    made, turn = _File(), WAYS[way]
    if stated_as == "profile":
        name, dimensions = STATED[kind]
        place = made.f.createIfcAxis2Placement2D(made.point(*at), made.direction(turn, 0))
        profile = made.f.create_entity(name, "AREA", "prof", place, **dimensions)
    else:
        profile = _profile(made, [(at[0] + turn * x, at[1] + turn * y) for x, y in POINTS[kind]])
    return made.write(path, made.extruded(profile, **ROLLED))


#: What is read as the section it is. A channel given by its points is kept as an outline.
READ = [("T", "profile"), ("T", "outline"), ("channel", "profile"), ("unequal I", "profile"), ("unequal I", "outline")]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind,stated_as", READ)
def test_a_file_is_read_as_it_is(tmp_path, read, assert_is, reference, kind, stated_as, way, place):
    path = _file(tmp_path / "a.ifc", kind, stated_as, way, PLACES[place])
    if (kind, stated_as) == ("unequal I", "profile") and read is not READERS["ifcopenshell"]:
        with pytest.raises(ValueError, match="the scan does not say where"):
            read(path)
        return

    beam, body = read(path), _seen(path)

    assert_is(beam, kind, body, SWAPPED_I if (kind, stated_as, way) == ("unequal I", "outline", "turned") else None)
    if kind != "unequal I":
        _assert_mesh_is_on(beam, body)


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("way", WAYS)
def test_the_points_of_a_channel_stay_where_they_are(tmp_path, read, way, place, pinned_backend):
    path = _file(tmp_path / "a.ifc", "channel", "outline", way, PLACES[place])
    _assert_body(read(path), _seen(path), pinned_backend)


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind,stated_as", READ)
def test_written_again_it_has_the_same_body(tmp_path, writer, read, assert_is, reference, kind, stated_as, way):
    path = _file(tmp_path / "a.ifc", kind, stated_as, way, PLACES["anywhere"])
    body = _seen(path)
    _by_ifcopenshell(path).to_ifc(tmp_path / "b.ifc", writer=writer)

    _assert_same(_seen(tmp_path / "b.ifc"), body)
    if kind == "unequal I" and read is not READERS["ifcopenshell"]:
        return  # refused, as above
    swapped = (kind, stated_as, way) == ("unequal I", "outline", "turned")
    beam = read(tmp_path / "b.ifc")
    assert_is(beam, kind, body, SWAPPED_I if swapped else None)
    if kind != "unequal I":
        _assert_mesh_is_on(beam, body)


#: From the line to the origin of the section it is the other way round: ``e1`` runs from that origin to the node
OFFSETS = {"none": {}, "across and up": dict(e1=(0, 0.03, 0.1), e2=(0, 0.03, 0.1))}


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("kind", STATED)
def test_a_beam_and_its_offset_come_back(tmp_path, writer, read, assert_is, reference, kind, way, offset):
    """The offset is in the axes of the model. Turning the section turns what is drawn about its origin, not the offset:
    the centroid is on the other side of the origin, and the origin stays."""
    section = ada.Section("sec", TYPES[kind], **SECTIONS[kind])
    beam = ada.Beam("bm", (0, 0, 0), (LENGTH, 0, 0), section, up=(0, 0, WAYS[way]), **OFFSETS[offset])
    (ada.Assembly("a") / (ada.Part("p") / beam)).to_ifc(tmp_path / "a.ifc", writer=writer)
    body = _seen(tmp_path / "a.ifc")

    assert_is(beam, kind, body)
    _, y, z = section_centroid_offset_local(section)
    if kind == "unequal I":
        z = (0.004 * 0.14 - 0.0012 * 0.144 - 0.00268 * 0.004) / 0.00788  # drawn about the middle of its height
    from_origin = WAYS[way] * np.array([0, y, z])
    if offset != "none":
        np.testing.assert_allclose(body.centroid, [1, 0, 0] - np.array(OFFSETS[offset]["e1"]) + from_origin, atol=1e-6)
    elif kind != "unequal I" and reference == "centroid":
        np.testing.assert_allclose(body.centroid, [1, 0, 0], atol=1e-6)
    else:
        np.testing.assert_allclose(body.centroid, [1, 0, 0] + from_origin, atol=1e-6)

    if kind == "unequal I" and read is not READERS["ifcopenshell"]:
        return  # refused, as above
    again = read(tmp_path / "a.ifc")
    assert_is(again, kind, body)
    if kind != "unequal I":
        _assert_mesh_is_on(beam, body)
        _assert_mesh_is_on(again, body)


# -- a channel with its centroid on the line, which is how one that is tapered or on a curved path is drawn ------------ #
def _channel_on_line(made: _File, way, name="prof", **more):
    wide = STATED["channel"][1] | more
    flanges, web = 2 * wide["FlangeWidth"] * 0.02, 0.26 * 0.01
    centroid = (flanges * wide["FlangeWidth"] / 2 + web * 0.005) / (flanges + web)
    at = made.point(WAYS[way] * (wide["FlangeWidth"] / 2 - centroid), 0)
    place = made.f.createIfcAxis2Placement2D(at, made.direction(WAYS[way], 0))
    return made.f.create_entity("IfcUShapeProfileDef", "AREA", name, place, **wide)


@pytest.mark.parametrize("way", WAYS)
def test_a_tapered_channel(tmp_path, reference, way, pinned_backend):
    made = _File()
    solid = made.extruded(_channel_on_line(made, way), **ROLLED)
    end = _channel_on_line(made, way, "end", FlangeWidth=0.2)
    path = made.write(tmp_path / "a.ifc", made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], end))

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamTapered
    shape_cache.invalidate(beam.guid)
    solid = beam.shape_global()
    # the width grows evenly. The mesh of ifcopenshell has the right box, but not the volume of a taper.
    assert pinned_backend.volume(solid) == pytest.approx(LENGTH * (2 * 0.15 * 0.02 + 0.26 * 0.01), rel=1e-5)
    box = np.reshape(pinned_backend.bbox(solid, optimal=True, use_mesh=False), (2, 3))
    np.testing.assert_allclose(box, _seen(path).box, atol=1e-5)


def test_a_tapered_channel_with_its_end_the_other_way_round_is_a_shape(tmp_path):
    made = _File()
    solid = made.extruded(_channel_on_line(made, "upright"), **ROLLED)
    end = _channel_on_line(made, "turned", "end")
    path = made.write(tmp_path / "a.ifc", made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], end))
    (obj,) = _by_ifcopenshell(path).get_all_physical_objects()
    assert not isinstance(obj, ada.Beam)


@pytest.mark.parametrize("way", WAYS)
def test_a_channel_swept_along_an_arc(tmp_path, reference, way, pinned_backend):
    made = _File()
    solid, curve = _along_an_arc(made, POINTS["channel"])
    solid.SweptArea = _channel_on_line(made, way)
    path = made.write(tmp_path / "a.ifc", solid)
    (axis,) = [r for r in made.f.by_type("IfcShapeRepresentation") if r.RepresentationIdentifier == "Axis"]
    axis.Items = [curve]
    made.f.write(str(path))

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamSweep
    _assert_body(beam, _seen(path), pinned_backend, near=2e-3)


@pytest.mark.parametrize("way", WAYS)
def test_a_revolved_channel(tmp_path, reference, way, pinned_backend):
    made = _File()
    about = made.f.createIfcAxis1Placement(made.point(-3, 0, 0), made.direction(0, 1, 0))
    solid = made.f.createIfcRevolvedAreaSolid(_channel_on_line(made, way), made.place(), about, 0.5)
    path = made.write(tmp_path / "a.ifc", solid)

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamRevolve
    shape_cache.invalidate(beam.guid)
    solid = beam.shape_global()
    assert pinned_backend.volume(solid) == pytest.approx(0.0066 * 0.5 * 3.0, rel=1e-6)  # Pappus
    box = np.reshape(pinned_backend.bbox(solid, optimal=True, use_mesh=False), (2, 3))
    np.testing.assert_allclose(box, _seen(path).box, atol=1e-3)
