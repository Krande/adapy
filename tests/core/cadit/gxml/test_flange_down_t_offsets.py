"""A T with its flange down and a curve offset in numbers: its centroid is at the node plus the stated offset.

Such a T is stored flange up, and its beam's up and local y are the file's local z and y negated. The file states a
local offset in its own axes, whichever way the flange points: a T with its flange up, an I and an angle are placed
by the same numbers."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import h5py
import numpy as np
import pytest

import ada
from ada.api.beams.geom_beams import straight_beam_frame
from ada.fem.formats.sesam.read import cards
from ada.geom.curves import Circle
from ada.geom.placement import Axis2Placement3D

from .test_segmented_beam_offsets import (
    CUTS,
    END,
    START,
    _axes,
    _bent,
    _centroids,
    _offset,
    _on_line,
    _part,
    _read,
    _segment,
)

DOWN, UP = "T_DOWN", "TG300x500x20x32"

#: T_DOWN is 1 m high: flange 400 x 30, web 25 wide. Its centroid above the flange's outer face.
_AF, _AW = 0.4 * 0.03, 0.97 * 0.025
CENTROID_FROM_FLANGE = (_AF * 0.015 + _AW * 0.515) / (_AF + _AW)
#: from the centroid to the middle of the flange, along the file's local z
TO_FLANGE = 0.015 - CENTROID_FROM_FLANGE

CONSTANT = {
    "zero": (0.0, 0.0, 0.0),
    "down": (0.0, 0.0, -0.2),
    "up": (0.0, 0.0, 0.3),
    "sideways": (0.0, 0.1, 0.0),
    "both": (0.0, -0.07, 0.12),
    "web tip on the node": (0.0, 0.0, CENTROID_FROM_FLANGE - 1.0),
}
SYSTEMS = pytest.mark.parametrize("local", [True, False], ids=["local", "global"])


def _outline(bm: ada.Beam) -> np.ndarray:
    """The corners of the drawn section, in the axes of the solid."""
    curve = bm.solid_geom().geometry.swept_area.outer_curve
    points = [s.start for s in curve.segments] if hasattr(curve, "segments") else curve.points
    return np.array([[*p][:2] for p in points], dtype=float)


def _drawn(bm: ada.Beam) -> tuple[np.ndarray, np.ndarray]:
    """The drawn section's centroid and the middle of its flange, each at both ends: two arrays of two points."""
    pts = _outline(bm)
    x, y = pts.T
    x2, y2 = np.roll(x, -1), np.roll(y, -1)
    cross = x * y2 - x2 * y
    centroid = np.array([((x + x2) * cross).sum(), ((y + y2) * cross).sum()]) / (3.0 * cross.sum())
    corners = pts[np.abs(x) > 0.45 * np.ptp(x)]
    flange = (corners.min(axis=0) + corners.max(axis=0)) / 2

    solid = bm.solid_geom().geometry
    axis, ref = (np.asarray(v, dtype=float) for v in (solid.position.axis, solid.position.ref_direction))
    origin, side = np.asarray(solid.position.location, dtype=float), np.cross(axis, ref)
    ends = (origin, origin + solid.depth * axis)
    return tuple(np.array([o + p[0] * ref + p[1] * side for o in ends]) for p in (centroid, flange))


@pytest.mark.parametrize("n", [1, 2, 3])
@SYSTEMS
@pytest.mark.parametrize("name", CONSTANT)
def test_the_drawn_t_is_at_the_stated_offset_with_its_flange_down(name, local, n):
    axes = np.array(_axes(START, END))
    want = np.array(CONSTANT[name]) @ axes
    o = np.array(CONSTANT[name]) if local else want
    segs = _on_line(n, _offset(o, o, local), (DOWN,))
    assert len(segs) == n
    for seg in segs:
        nodes = np.array([seg.n1.p, seg.n2.p], dtype=float)
        centroid, flange = _drawn(seg)
        np.testing.assert_allclose(centroid, nodes + want, atol=1e-7)
        np.testing.assert_allclose(flange, nodes + want + TO_FLANGE * axes[2], atol=1e-7)


@pytest.mark.parametrize("n", [1, 2, 3])
@SYSTEMS
def test_a_varying_offset_is_met_at_every_segment_end(n, local):
    o1, o2 = np.array((0.0, 0.05, -0.2)), np.array((0.0, -0.1, 0.35))
    axes = np.array(_axes(START, END)) if local else np.eye(3)
    for seg, s1, s2 in zip(_on_line(n, _offset(o1, o2, local), (DOWN,)), CUTS[n], CUTS[n][1:]):
        want = np.array([((1 - s) * o1 + s * o2) @ axes for s in (s1, s2)])
        nodes = np.array([seg.n1.p, seg.n2.p], dtype=float)
        np.testing.assert_allclose(np.array(_centroids(seg)), nodes + want, atol=1e-7)

        # the drawn section is square to the line between its ends, which leans by the difference of the offsets
        centroid, _ = _drawn(seg)
        x = straight_beam_frame(seg).xvec
        off = centroid - nodes - want
        np.testing.assert_allclose(off - np.outer(off @ x, x), 0.0, atol=1e-3)


@SYSTEMS
def test_flange_up_and_flange_down_take_the_same_numbers(local):
    o1, o2 = (0.0, 0.05, -0.2), (0.0, -0.1, 0.35)
    (down,), (up,) = (_on_line(1, _offset(o1, o2, local), (sec,)) for sec in (DOWN, UP))
    np.testing.assert_allclose(_centroids(down), _centroids(up), atol=1e-7)
    z = _axes(START, END)[2]
    sides = [(np.array(flange) - centroid) @ z for centroid, flange in (_drawn(down), _drawn(up))]
    assert np.all(sides[0] < -0.03) and np.all(sides[1] > 0.03)


@SYSTEMS
def test_segments_with_the_flange_up_and_down_have_their_centroids_on_one_line(local):
    o = np.array((0.0, 0.05, -0.2))
    axes = np.array(_axes(START, END)) if local else np.eye(3)
    segs = _on_line(3, _offset(o, o, local), (UP, DOWN, "IPE300"))
    for seg in segs:
        nodes = np.array([seg.n1.p, seg.n2.p], dtype=float)
        np.testing.assert_allclose(np.array(_centroids(seg)), nodes + o @ axes, atol=1e-7)


# --- arcs: the ends of the centroid line (the solid of an arc is drawn without the offset of any section) ------------


def _all_flange_down(monkeypatch) -> None:
    from . import test_segmented_beam_offsets as segmented

    def segment(index, p1, p2, section=DOWN, **kwargs):
        return _segment(index, p1, p2, section, **kwargs)

    monkeypatch.setattr(segmented, "_segment", segment)


@pytest.mark.parametrize("vertical", [False, True], ids=["in plan", "upwards"])
@SYSTEMS
def test_an_arc_between_straight_segments_is_at_the_stated_offset(monkeypatch, local, vertical):
    _all_flange_down(monkeypatch)
    o1, o2 = np.array((0.0, 0.05, -0.2)), np.array((0.0, -0.1, 0.35))
    beams, nodes, tangents, fractions = _bent(50.0, vertical, _offset(o1, o2, local))

    assert [type(b) for b in beams] == [ada.Beam, ada.BeamRevolve, ada.Beam]
    assert {b.section.name for b in beams} == {DOWN}
    for i, bm in enumerate(beams):
        for k, got in zip((i, i + 1), _centroids(bm)):
            axes = np.array(_axes(np.zeros(3), tangents[k])) if local else np.eye(3)
            o = (1 - fractions[k]) * o1 + fractions[k] * o2
            np.testing.assert_allclose(got, nodes[k] + o @ axes, atol=1e-6)


@SYSTEMS
def test_a_beam_of_one_arc_is_at_the_stated_offset(local):
    """Local offsets are in the axes at each end, x along the arc there, as with every other section."""
    p1, p2, o = np.zeros(3), np.array([2.0, 2.0, 0.0]), np.array((0.0, 0.1, -0.2))
    arc = Circle(Axis2Placement3D((0.0, 2.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)), 2.0)
    turned = np.array(_axes(np.zeros(3), (0.0, 1.0, 0.0))) if local else np.eye(3)
    for section in (DOWN, UP):
        segs = [_segment(1, p1, p2, section, edge="E1")]
        (bm,) = _read(segs, _offset(o, o, local), np.eye(3), resolver={"E1": arc}.get)
        assert type(bm) is ada.BeamRevolve
        np.testing.assert_allclose(_centroids(bm), [p1 + o, p2 + o @ turned], atol=1e-7)


# --- flush alignment ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "alignment, centroid", [("flush_top", CENTROID_FROM_FLANGE - 1.0), ("flush_bottom", CENTROID_FROM_FLANGE)]
)
def test_flush_alignment_puts_the_named_edge_on_the_node_line(alignment, centroid):
    """Top is the web tip, bottom the flange's outer face."""
    xml = f'<curve_offset><aligned_curve_offset alignment="{alignment}" constant_value="0"/></curve_offset>'
    (bm,) = _on_line(1, xml, (DOWN,))
    z, nodes = _axes(START, END)[2], np.array([START, END])
    got, flange = _drawn(bm)
    np.testing.assert_allclose(got, nodes + centroid * z, atol=1e-7)
    np.testing.assert_allclose(flange, nodes + (centroid + TO_FLANGE) * z, atol=1e-7)


# --- written to Genie XML and read again -------------------------------------------------------------------------------


def _local_offsets_in_global(bm_el: ET.Element) -> np.ndarray:
    """The two end offsets a written beam states, as global vectors by the axes written with them."""
    axes = {v.get("dir"): [float(v.get(c)) for c in "xyz"] for v in bm_el.findall("./local_system/vector")}
    basis = np.array([axes[d] for d in "xyz"])
    offset = bm_el.find("curve_offset")
    assert all(el.get("use_local_system") == "true" for el in offset)
    const, ends = offset.find(".//constant_offset"), [offset.find(f".//offset_end{i}") for i in (1, 2)]
    return np.array([[float(el.get(c)) for c in "xyz"] for el in (ends if const is None else (const, const))]) @ basis


@pytest.mark.parametrize("streaming", [False, True], ids=["tree", "streaming"])
@pytest.mark.parametrize("n", [1, 3])
@pytest.mark.parametrize("ends", [((0, 0.05, -0.2), (0, 0.05, -0.2)), ((0, 0.05, -0.2), (0, -0.1, 0.35))])
def test_written_and_read_again_it_is_in_the_same_place(tmp_path, ends, n, streaming):
    part = _part()
    segs = _on_line(n, _offset(*ends, True), (DOWN,), part=part)
    for seg in segs:
        part.add_beam(seg)
    path = tmp_path / "out.xml"
    (ada.Assembly("a") / part).to_genie_xml(path, streaming=streaming)

    o1, o2 = (np.array(o) @ np.array(_axes(START, END)) for o in ends)
    written = {el.get("name"): el for el in ET.parse(path).getroot().iter("straight_beam")}
    again = {b.name: b for b in ada.from_genie_xml(path).get_all_physical_objects(by_type=ada.Beam)}
    assert sorted(written) == sorted(again) == sorted(s.name for s in segs)
    for seg, s1, s2 in zip(segs, CUTS[n], CUTS[n][1:]):
        want = np.array([(1 - s) * o1 + s * o2 for s in (s1, s2)])
        np.testing.assert_allclose(_local_offsets_in_global(written[seg.name]), want, atol=1e-7)
        for got, before in zip(_drawn(again[seg.name]), _drawn(seg)):
            np.testing.assert_allclose(got, before, atol=1e-6)


# --- the eccentricity in the FEM formats -------------------------------------------------------------------------------

OFFSET = np.array((0.0, 0.1, -0.2))


def _meshed() -> tuple[ada.Assembly, ada.Part]:
    """One beam along x in one element, so that the file's local axes are the global ones."""
    part = _part()
    xml = _segment(1, (0, 0, 0), (4, 0, 0), DOWN)
    (bm,) = _read([xml], _offset(OFFSET, OFFSET, True), np.eye(3), part=part)
    part.add_beam(bm)
    part.fem = part.to_fem_obj(5.0, "line")
    return ada.Assembly("a") / part, part


def test_the_sesam_deck_has_the_stated_offset_as_eccentricity(tmp_path):
    a, _ = _meshed()
    a.to_fem("m", fem_format="sesam", scratch_dir=tmp_path, overwrite=True)
    text = (tmp_path / "m" / "mT1.FEM").read_text()
    vectors = [[float(m.groupdict()[k]) for k in ("ex", "ey", "ez")] for m in cards.re_geccen.finditer(text)]
    np.testing.assert_allclose(vectors, [OFFSET], atol=1e-6)


def test_the_abaqus_deck_ties_the_profile_origin_at_the_stated_offset(tmp_path):
    """The T's origin is at half its height: from the centroid, towards the web tip, which points up."""
    a, part = _meshed()
    a.to_fem("m", fem_format="abaqus", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    assert "*MPC" in "".join(f.read_text() for f in (tmp_path / "m").rglob("*.inp"))

    tied = [c.m_set.members[0].p for c in part.fem.constraints.values() if c.type == c.TYPES.MPC]
    origin = OFFSET + (0.0, 0.0, 0.5 - CENTROID_FROM_FLANGE)
    want = [origin, origin + (4.0, 0.0, 0.0)]
    np.testing.assert_allclose(sorted(np.array(tied, dtype=float).tolist()), want, atol=1e-6)


def test_code_aster_has_its_offset_nodes_at_the_stated_offset(tmp_path):
    a, _ = _meshed()
    a.to_fem("m", fem_format="code_aster", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    with h5py.File(tmp_path / "m" / "m.med", "r") as f:
        step = next(iter(f["ENS_MAA"]["m"].values()))
        nodes = np.asarray(step["NOE"]["COO"]).reshape(3, -1).T
        lines = np.asarray(step["MAI"]["SE2"]["NOD"]).reshape(2, -1).T
    ends = sorted(nodes[np.unique(lines) - 1].tolist())
    np.testing.assert_allclose(ends, [OFFSET, OFFSET + (4.0, 0.0, 0.0)], atol=1e-6)
