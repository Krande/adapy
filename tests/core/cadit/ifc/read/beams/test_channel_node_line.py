"""The node line of a channel in IFC: where the file has it, how the offset of the body is stated, and how a file is read
whose channels have the back of the web on the line instead of the centroid.

UNP200x10: 200 x 75 mm, its centroid 22.0101 mm from the back of the web."""

from __future__ import annotations

import os

import ifcopenshell
import numpy as np
import pytest

import ada
from ada.api.beams.justification import Justification
from ada.cad import shape_cache
from ada.config import Config

from .test_profile_place import _by_ifcopenshell, _by_member_scan, _seen_by_ifcopenshell

ENV = "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE"
BACK = 0.0220101
OFFSETS = {
    "none": {},
    "flush top": dict(justification=Justification.FLUSH_TOP),
    "flush bottom": dict(justification=Justification.FLUSH_BOTTOM),
    "web back": dict(e1=(0, 0, 0), e2=(0, 0, 0)),
    "constant": dict(e1=(0, 0.03, 0.05), e2=(0, 0.03, 0.05)),
    "varying": dict(e1=(0, 0.03, 0.05), e2=(0, 0, 0.1)),
}
PARTS = {
    "plain": lambda: ada.Placement(),
    "turned": lambda: ada.Placement((1, 2, 3), xdir=(1, 1, 0), zdir=(0, 0, 1)),
    "upright": lambda: ada.Placement((1, 2, 3), xdir=(0, 0, 1), zdir=(1, 0, 0)),
}
ENDS = {"level": (2, 0, 0), "inclined": (1, 1, 1)}


@pytest.fixture(params=["native", "ifcopenshell"])
def writer(request):
    if request.param == "native":
        from ada.cadit.ifc.native_caps import native_writes_typed

        if not native_writes_typed():
            pytest.skip("the installed adacpp has no complete IFC writer")
    return request.param


@pytest.fixture(params=[_by_ifcopenshell, _by_member_scan], ids=["by ifcopenshell", "by member scan"])
def read(request):
    return lambda path: {bm.name: bm for bm in request.param(path).get_all_physical_objects()}


@pytest.fixture
def origin_on_line():
    """Write with the back of the web on the line of a beam without an offset, as every channel once was."""
    before = os.environ.get(ENV)
    config = Config()

    def write(model, path, **kw):
        config.update_config_globally("geom_beam_no_offset_reference", "origin")
        try:
            model.to_ifc(path, **kw)
        finally:
            reset()
        f = ifcopenshell.open(str(path))
        for usage in f.by_type("IfcMaterialProfileSetUsage"):
            usage.CardinalPoint = 5
        f.write(str(path))

    def reset():
        if before is None:
            os.environ.pop(ENV, None)
            config.reload_config()
        else:
            config.update_config_globally("geom_beam_no_offset_reference", before)

    yield write
    reset()


def _beam(name="bm", start=(0, 0, 0), end=(2, 0, 0), section="UNP200x10", **offset) -> ada.Beam:
    return ada.Beam(name, start, end, section, up=(0, 0, 1), **offset)


def _model(*beams, part="plain", **kw) -> ada.Assembly:
    return ada.Assembly("a", **kw) / (ada.Part("p", placement=PARTS[part]()) / list(beams))


def _node(bm, node) -> np.ndarray:
    m = bm.world_matrix()
    return np.asarray(node.p, dtype=float) if m is None else (np.asarray(m) @ [*node.p, 1.0])[:3]


def _body(bm, backend) -> np.ndarray:
    shape_cache.invalidate(bm.guid)
    return np.reshape(backend.bbox(bm.shape_global(), optimal=True, use_mesh=False), (2, 3))


@pytest.mark.parametrize("end", ENDS)
@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("offset", OFFSETS)
def test_body_line_and_offset_come_back(tmp_path, writer, read, offset, part, end, pinned_backend):
    bm = _beam(end=ENDS[end], **OFFSETS[offset])
    _model(bm, part=part).to_ifc(tmp_path / "a.ifc", writer=writer)
    body = _body(bm, pinned_backend)
    np.testing.assert_allclose(_seen_by_ifcopenshell(tmp_path / "a.ifc")[1], body, atol=1e-4)

    again = read(tmp_path / "a.ifc")["bm"]

    assert again.section.type == bm.section.type
    np.testing.assert_allclose(_body(again, pinned_backend), body, atol=1e-6)
    np.testing.assert_allclose(_node(again, again.n1), _node(bm, bm.n1), atol=1e-7)
    np.testing.assert_allclose(_node(again, again.n2), _node(bm, bm.n2), atol=1e-7)
    np.testing.assert_allclose(again.get_cog(), bm.get_cog(), atol=1e-6)
    assert (again.e1 is None) == (offset == "none")


@pytest.mark.parametrize("offset", ["none", "flush top", "constant", "varying"])
def test_an_offset_that_is_read_is_the_one_that_was_stated(tmp_path, writer, read, offset):
    bm = _beam(**OFFSETS[offset])
    _model(bm).to_ifc(tmp_path / "a.ifc", writer=writer)
    again = read(tmp_path / "a.ifc")["bm"]
    for got, want in zip(again.offset_helper.curve_offset_global(), bm.offset_helper.curve_offset_global()):
        np.testing.assert_allclose(got, want, atol=1e-6)


@pytest.mark.parametrize(
    "offset,point",
    [
        ("none", 10),  # geometric centroid
        ("flush top", 14),  # top, in line with the centroid
        ("flush bottom", 11),  # bottom, in line with the centroid
        ("web back", 6),  # mid-depth right: x of a profile points to its left
        ("constant", None),  # none of the points
    ],
)
def test_the_cardinal_point_is_where_the_line_is(tmp_path, writer, offset, point):
    """Any other point, 5 for one, would be in the middle of the bounding box, 15.5 mm from the centroid."""
    _model(_beam(**OFFSETS[offset])).to_ifc(tmp_path / "a.ifc", writer=writer)
    (usage,) = ifcopenshell.open(str(tmp_path / "a.ifc")).by_type("IfcMaterialProfileSetUsage")
    assert usage.CardinalPoint == point


@pytest.mark.parametrize("section,point", [("IPE300", 5), ("UNP200x10", 10)])
def test_only_a_channel_has_another_point(tmp_path, writer, section, point):
    _model(_beam(section=section)).to_ifc(tmp_path / "a.ifc", writer=writer)
    (usage,) = ifcopenshell.open(str(tmp_path / "a.ifc")).by_type("IfcMaterialProfileSetUsage")
    assert usage.CardinalPoint == point


@pytest.mark.parametrize("part", PARTS)
def test_a_file_with_the_web_on_the_line_keeps_body_and_joint(
    tmp_path, writer, read, origin_on_line, part, pinned_backend
):
    """The nodes stay where the other beams meet them, and the body where it was; the offset says the difference."""
    channel, other = _beam("u"), _beam("i", end=(0, 2, 0), section="IPE300")
    model = _model(channel, other, part=part)
    origin_on_line(model, tmp_path / "old.ifc", writer=writer)
    seen = _seen_channel(tmp_path / "old.ifc")

    beams = read(tmp_path / "old.ifc")

    np.testing.assert_allclose(_body(beams["u"], pinned_backend), seen, atol=1e-4)
    np.testing.assert_allclose(_node(beams["u"], beams["u"].n1), _node(beams["i"], beams["i"].n1), atol=1e-7)
    np.testing.assert_allclose(_node(beams["u"], beams["u"].n1), _node(channel, channel.n1), atol=1e-7)
    np.testing.assert_allclose([beams["u"].e1, beams["u"].e2], 0.0, atol=1e-7)  # from the back of the web to the node
    assert beams["i"].e1 is None


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4X3_ADD2"])
def test_such_a_file_is_told_by_its_axis_in_every_schema(tmp_path, read, origin_on_line, schema, pinned_backend):
    from ada.cadit.ifc.native_caps import native_writes_typed

    if not native_writes_typed():
        pytest.skip("the installed adacpp has no complete IFC writer")
    origin_on_line(_model(_beam(), schema=schema), tmp_path / "old.ifc", writer="native")
    again = read(tmp_path / "old.ifc")["bm"]
    np.testing.assert_allclose(_body(again, pinned_backend)[:, 1], (0.0, 0.075), atol=1e-6)
    np.testing.assert_allclose(again.e1, 0.0, atol=1e-7)


def test_written_out_again_such_a_file_does_not_move(tmp_path, writer, read, origin_on_line):
    origin_on_line(_model(_beam()), tmp_path / "old.ifc", writer=writer)
    bm = read(tmp_path / "old.ifc")["bm"]
    again = ada.Beam("bm", bm.n1.p, bm.n2.p, "UNP200x10", up=bm.up, e1=bm.e1, e2=bm.e2)
    _model(again).to_ifc(tmp_path / "new.ifc", writer=writer)
    old, new = (_seen_by_ifcopenshell(tmp_path / name)[1] for name in ("old.ifc", "new.ifc"))
    np.testing.assert_allclose(new, old, atol=1e-6)
    (usage,) = ifcopenshell.open(str(tmp_path / "new.ifc")).by_type("IfcMaterialProfileSetUsage")
    assert usage.CardinalPoint == 6


def _seen_channel(path) -> np.ndarray:
    """The body of the one channel of a file as another program builds it"""
    f = ifcopenshell.open(str(path))
    f.remove(next(b for b in f.by_type("IfcBeam") if b.Name != "u"))
    f.write(str(path.with_name("one.ifc")))
    return _seen_by_ifcopenshell(path.with_name("one.ifc"))[1]


@pytest.mark.parametrize("offset", ["none", "constant"])
def test_a_file_of_another_program_keeps_its_body_and_the_line_it_is_extruded_along(
    tmp_path, read, offset, pinned_backend
):
    """Nothing tells what its Axis is meant to be: the line of the extrusion counts, here the back of the web, and not
    the Axis beside it."""
    bm = _beam(**OFFSETS[offset])
    _model(bm).to_ifc(tmp_path / "a.ifc", writer="ifcopenshell")
    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    for props in f.by_type("IfcProfileProperties"):
        f.remove(props)
    for app in f.by_type("IfcApplication"):
        app.ApplicationFullName = app.ApplicationIdentifier = "another"
    for org in f.by_type("IfcOrganization"):
        org.Name = "another"
    f.write(str(tmp_path / "b.ifc"))

    again = read(tmp_path / "b.ifc")["bm"]

    body = _body(bm, pinned_backend)
    np.testing.assert_allclose(_body(again, pinned_backend), body, atol=1e-6)
    np.testing.assert_allclose(_node(again, again.n1), (0.0, body[0, 1], body[:, 2].mean()), atol=1e-6)
    np.testing.assert_allclose(again.e1, 0.0, atol=1e-7)


@pytest.fixture
def setting():
    """Set ``geom_beam_no_offset_reference``, for the length of the test"""
    before = os.environ.get(ENV)
    yield lambda value: Config().update_config_globally("geom_beam_no_offset_reference", value)
    os.environ.pop(ENV, None)
    if before is not None:
        os.environ[ENV] = before
    Config().reload_config()


REFERENCES = ("centroid", "origin")


@pytest.mark.parametrize("reading", REFERENCES)
@pytest.mark.parametrize("writing", REFERENCES)
@pytest.mark.parametrize("offset", OFFSETS)
def test_a_tapered_channel_comes_back_under_each_setting(
    tmp_path, writer, offset, writing, reading, setting, pinned_backend
):
    """The writer has the centroids of the two sections on the line of the extrusion, whatever the setting says."""
    setting(writing)
    bm = ada.BeamTapered("bm", (0, 0, 0), (2, 0, 0), "UNP200x10", "UNP300x10", up=(0, 0, 1), **OFFSETS[offset])
    _model(bm).to_ifc(tmp_path / "a.ifc", writer=writer)
    body, cog = _body(bm, pinned_backend), bm.get_cog()

    setting(reading)
    (again,) = _by_ifcopenshell(tmp_path / "a.ifc").get_all_physical_objects()

    assert type(again) is ada.BeamTapered
    np.testing.assert_allclose(_body(again, pinned_backend), body, atol=1e-6)
    np.testing.assert_allclose(again.get_cog(), cog, atol=1e-6)
    np.testing.assert_allclose([again.n1.p, again.n2.p], [(0, 0, 0), (2, 0, 0)], atol=1e-7)
    # what is on the line is read as no offset where the setting says the same of a beam without one
    on_line = writing if offset == "none" else {"web back": "origin"}.get(offset)
    assert (again.e1 is None) == (on_line == reading)


@pytest.mark.parametrize("writing", REFERENCES)
def test_a_swept_channel_is_read_the_same_under_each_setting(tmp_path, writing, setting, pinned_backend):
    """It has its centroid on its path, as its cog and its mesh have. It states no offset, so a file could not say that
    it has the back of its web there. Read under the other setting it was a shape 2 m away."""
    setting(writing)
    bm = ada.BeamSweep("bm", curve=[(0, 0, 0), (2, 0, 0), (2, 2, 0)], sec="UNP200x10")
    model = _model(bm)
    np.testing.assert_allclose(_body(bm, pinned_backend)[:, 1], (-BACK, 2.0), atol=1e-6)
    np.testing.assert_allclose(bm.get_cog(), (1, 1, 0), atol=1e-9)
    assert all(el.eccentricity is None for el in bm.parent.to_fem_obj(0.5, bm_repr="line").elements.lines)
    model.to_ifc(tmp_path / "a.ifc", writer="ifcopenshell")

    boxes = []
    for reading in REFERENCES:
        setting(reading)
        (again,) = _by_ifcopenshell(tmp_path / "a.ifc").get_all_physical_objects()
        assert type(again) is ada.BeamSweep and again.section.type == bm.section.type
        boxes.append(_body(again, pinned_backend))
    np.testing.assert_allclose(boxes[0], boxes[1], atol=1e-9)
