"""The curve offset of a Genie beam in several segments.

The file states the offset at the two ends of the whole beam. Every segment has it at its own two ends, varying
linearly with the length along the beam: a beam in several segments lies where the same beam in one piece lies.
In a wrapper (``reparameterized_beam_curve_offset``, ``curve_end_offset``) it lies on the same line, but the joints
do not shift along it."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
from ada.api.beams import BeamCurved
from ada.api.beams.geom_beams import straight_beam_frame
from ada.cadit.gxml.read.read_beams import el_to_beam
from ada.cadit.gxml.read.read_sections import unsymm_isec
from ada.geom.curves import (
    BSplineCurveFormEnum,
    BSplineCurveWithKnots,
    Circle,
    KnotType,
)
from ada.geom.placement import Axis2Placement3D

SECTIONS = ("IPE300", "TG300x500x20x32", "HP220x10", "T_DOWN")
#: a beam along a slanting line, cut at these fractions of its length
START, END = np.array([1.0, 2.0, 0.5]), np.array([7.0, 5.0, 2.5])
CUTS = {1: (0.0, 1.0), 2: (0.0, 0.2, 1.0), 3: (0.0, 0.15, 0.7, 1.0)}
OFFSETS = {"constant": ((0.0, 0.03, -0.2), (0.0, 0.03, -0.2)), "varying": ((0.0, 0.05, -0.2), (0.0, -0.1, 0.35))}


def _part() -> ada.Part:
    part = ada.Part("p")
    for name in SECTIONS[:3]:
        part.add_section(ada.Section.from_str(name))
    attrib = dict(h="1.0", bfbot="0.4", bftop="0.025", tw="0.025", tftop="0.0001", tfbot="0.03")
    down = unsymm_isec("T_DOWN", ET.Element("unsymmetrical_i_section", attrib=attrib))
    assert down.metadata["gxml_flange_down"] is True
    part.add_section(down)
    part.add_material(ada.Material("S355"))
    return part


def _xyz(tag: str, v, **attrib) -> str:
    more = "".join(f' {k}="{a}"' for k, a in attrib.items())
    return f'<{tag} x="{float(v[0])!r}" y="{float(v[1])!r}" z="{float(v[2])!r}"{more}/>'


def _axes(p1, p2) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    x = (np.asarray(p2, dtype=float) - p1) / np.linalg.norm(np.asarray(p2, dtype=float) - p1)
    y = np.cross((0.0, 0.0, 1.0), x)
    y /= np.linalg.norm(y)
    return x, y, np.cross(x, y)


def _segment(index: int, p1, p2, section: str = "IPE300", edge: str | None = None, material: str = "S355") -> str:
    tag = "straight_segment" if edge is None else "curved_segment"
    sat = "" if edge is None else f'<sat_reference><edge edge_ref="{edge}"/></sat_reference>'
    return (
        f'<{tag} index="{index}" section_ref="{section}" material_ref="{material}"><geometry><wire>'
        f'<guide>{_xyz("position", p1, end=1)}{_xyz("position", p2, end=2)}</guide>{sat}</wire></geometry></{tag}>'
    )


def _offset(o1, o2, local: bool, keep: tuple[bool, bool] | str | None = None) -> str:
    """``keep``: the flags of a ``curve_end_offset`` around the offset, "rep" for a reparameterized one."""
    sys = f'use_local_system="{str(local).lower()}"'
    if np.array_equal(o1, o2):
        inner = f'<constant_curve_offset {sys}>{_xyz("constant_offset", o1)}</constant_curve_offset>'
    else:
        ends = _xyz("offset_end1", o1) + _xyz("offset_end2", o2)
        inner = f"<linear_varying_curve_offset {sys}>{ends}</linear_varying_curve_offset>"
    if keep == "rep":
        tag = "reparameterized_beam_curve_offset"
        inner = f"<{tag}><curve_offset>{inner}</curve_offset></{tag}>"
    elif keep is not None:
        flags = " ".join(f'keep_axial_eccentricity_at_end{i}="{str(k).lower()}"' for i, k in enumerate(keep, 1))
        inner = f"<curve_end_offset {flags}><curve_offset>{inner}</curve_offset></curve_end_offset>"
    return f"<curve_offset>{inner}</curve_offset>"


def _read(segments: list[str], offset: str, axes, part=None, resolver=None, extra="", **kwargs) -> list[ada.Beam]:
    vectors = "".join(_xyz("vector", v, dir=d) for d, v in zip("xyz", axes))
    tag = "straight_beam" if resolver is None else "curved_beam"
    xml = (
        f'<{tag} name="bm"><local_system>{vectors}</local_system><segments>{"".join(segments)}</segments>'
        f"{offset}{extra}</{tag}>"
    )
    return el_to_beam(ET.fromstring(xml), part or _part(), edge_curve_resolver=resolver, **kwargs)


def _on_line(n: int, offset: str, sections=("IPE300",), part=None) -> list[ada.Beam]:
    """The straight beam in ``n`` segments."""
    cuts = CUTS[n]
    points = [START + s * (END - START) for s in cuts]
    segs = [_segment(i + 1, points[i], points[i + 1], sections[i % len(sections)]) for i in range(n)]
    return _read(segs, offset, _axes(START, END), part=part)


def _centroids(bm: ada.Beam) -> tuple[np.ndarray, np.ndarray]:
    o1, o2 = bm.offset_helper.curve_offset_global()
    return np.asarray(bm.n1.p, dtype=float) + o1, np.asarray(bm.n2.p, dtype=float) + o2


def _assert_lies_in(segs: list[ada.Beam], whole: ada.Beam, cuts) -> None:
    """Each segment's centroid line and drawn profile are the stretch of ``whole`` between its two cuts."""
    c1, c2 = _centroids(whole)
    frame = straight_beam_frame(whole)
    assert len(segs) == len(cuts) - 1
    for seg, s1, s2 in zip(segs, cuts, cuts[1:]):
        got, got_frame = _centroids(seg), straight_beam_frame(seg)
        for s, centroid, origin in zip((s1, s2), got, (got_frame.origin, got_frame.end)):
            np.testing.assert_allclose(centroid, c1 + s * (c2 - c1), atol=1e-7)
            np.testing.assert_allclose(origin, frame.origin + s * (frame.end - frame.origin), atol=1e-7)
        np.testing.assert_allclose(got_frame.up, frame.up, atol=1e-6)
        np.testing.assert_allclose(got_frame.yvec, frame.yvec, atol=1e-6)


@pytest.mark.parametrize("section", SECTIONS)
@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
@pytest.mark.parametrize("kind", sorted(OFFSETS))
@pytest.mark.parametrize("n", [1, 2, 3])
def test_a_beam_in_segments_lies_where_the_same_beam_in_one_piece_lies(n, kind, local, section):
    offset = _offset(*OFFSETS[kind], local)
    (whole,) = _on_line(1, offset, (section,))
    _assert_lies_in(_on_line(n, offset, (section,)), whole, CUTS[n])


@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
@pytest.mark.parametrize("kind", sorted(OFFSETS))
@pytest.mark.parametrize("n", [1, 2, 3])
def test_the_offset_at_every_segment_end_is_the_stated_one_at_that_length(n, kind, local):
    """Against the numbers of the file, not against another read."""
    o1, o2 = (np.array(o) for o in OFFSETS[kind])
    axes = np.array(_axes(START, END)) if local else np.eye(3)
    for seg, s1, s2 in zip(_on_line(n, _offset(o1, o2, local)), CUTS[n], CUTS[n][1:]):
        for s, got in zip((s1, s2), seg.offset_helper.curve_offset_global()):
            np.testing.assert_allclose(got, ((1 - s) * o1 + s * o2) @ axes, atol=1e-7)


AXIAL = (np.array((0.3, 0.05, -0.2)), np.array((-0.1, -0.1, 0.35)))
WRAPPERS = [None, "rep", (True, True), (True, False), (False, True), (False, False)]


@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
@pytest.mark.parametrize("keep", WRAPPERS, ids=str)
@pytest.mark.parametrize("n", [1, 3])
def test_where_the_segment_ends_are_on_an_offset_curve_that_is_not_square_to_the_beam(n, keep, local):
    """The ends of the beam have the offset as stated, its part along the beam too, but where a curve_end_offset
    does not keep it. In a wrapper every other point is square off the offset curve from its joint."""
    axes = np.array(_axes(START, END)) if local else np.eye(3)
    c1, c2 = START + AXIAL[0] @ axes, END + AXIAL[1] @ axes
    line = (c2 - c1) / np.linalg.norm(c2 - c1)
    stated = {None: (True, True), "rep": (True, True)}.get(keep, keep)

    for seg, s1, s2 in zip(_on_line(n, _offset(*AXIAL, local, keep)), CUTS[n], CUTS[n][1:]):
        for s, got in zip((s1, s2), _centroids(seg)):
            want = c1 + s * (c2 - c1)
            if not (keep is None or (s == 0.0 and stated[0]) or (s == 1.0 and stated[1])):
                joint = START + s * (END - START)
                want = c1 + np.dot(joint - c1, line) * line
            np.testing.assert_allclose(got, want, atol=1e-7)


@pytest.mark.parametrize(
    "keep, want",
    [
        (None, [(0.3, 0.05, -0.2), (0.24, 0.0275, -0.1175), (0.02, -0.055, 0.185), (-0.1, -0.1, 0.35)]),
        ("rep", [(0.3, 0.05, -0.2), (0.008, 0.0311, -0.1308), (-0.0113, -0.0545, 0.1832), (-0.1, -0.1, 0.35)]),
        ((True, True), [(0.3, 0.05, -0.2), (0.008, 0.0311, -0.1308), (-0.0113, -0.0545, 0.1832), (-0.1, -0.1, 0.35)]),
        (
            (False, False),
            [
                (0.0133, 0.0545, -0.2164),
                (0.008, 0.0311, -0.1308),
                (-0.0113, -0.0545, 0.1832),
                (-0.0219, -0.1012, 0.3545),
            ],
        ),
    ],
    ids=str,
)
def test_the_offsets_are_those_of_genies_own_mesh(keep, want):
    """10 m along x in three segments. ``want``: the eccentricities GeniE V9.3-00 gives the nodes at the joints."""
    points = [np.array([10.0 * s, 0.0, 0.0]) for s in CUTS[3]]
    segs = [_segment(i + 1, points[i], points[i + 1]) for i in range(3)]
    beams = _read(segs, _offset(*AXIAL, True, keep), np.eye(3))
    for i, bm in enumerate(beams):
        np.testing.assert_allclose(bm.offset_helper.curve_offset_global(), want[i : i + 2], atol=6e-5)


@pytest.mark.parametrize("section", ["IPE300", "T_DOWN"])
@pytest.mark.parametrize("keep", WRAPPERS, ids=str)
@pytest.mark.parametrize("n", [1, 3])
def test_a_local_offset_is_in_the_axes_of_the_file_also_where_x_runs_against_the_beam(n, keep, section):
    """GeniE writes the axes of a beam turned half round about its z like that. A positive x at end 2 then
    shortens the beam, and y is on the other side."""
    x, y, z = _axes(START, END)
    turned = np.array([-x, -y, z])
    points = [START + s * (END - START) for s in CUTS[n]]
    segs = [_segment(i + 1, points[i], points[i + 1], section) for i in range(n)]
    local = _read(segs, _offset(*AXIAL, True, keep), turned)
    as_global = _read(segs, _offset(*(o @ turned for o in AXIAL), False, keep), turned)
    for a, b in zip(local, as_global):
        np.testing.assert_allclose(_centroids(a), _centroids(b), atol=1e-7)


def test_a_changing_section_keeps_its_centroid_on_the_one_offset_line():
    """The step from the offset (to the centroid) to e1 / e2 (to the profile origin) is per section."""
    offset = _offset(*OFFSETS["varying"], True)
    (whole,) = _on_line(1, offset)
    c1, c2 = _centroids(whole)
    segs = _on_line(3, offset, SECTIONS[:3])
    assert [s.section.name for s in segs] == list(SECTIONS[:3])
    for seg, s1, s2 in zip(segs, CUTS[3], CUTS[3][1:]):
        for s, centroid in zip((s1, s2), _centroids(seg)):
            np.testing.assert_allclose(centroid, c1 + s * (c2 - c1), atol=1e-7)


def test_a_segment_that_gives_no_beam_still_counts_in_the_length():
    """The material of the middle one was not read, so it is left out; the others stay where they are."""
    points = [START + s * (END - START) for s in CUTS[3]]
    offset = _offset(*OFFSETS["varying"], True)
    middle = _segment(2, points[1], points[2], material="unread")
    segs = _read(
        [_segment(1, points[0], points[1]), middle, _segment(3, points[2], points[3])], offset, _axes(START, END)
    )
    (whole,) = _on_line(1, offset)
    assert [b.name for b in segs] == ["bm", "bm_E3"]
    _assert_lies_in(segs[:1], whole, CUTS[3][:2])
    _assert_lies_in(segs[1:], whole, CUTS[3][2:])


# --- straight, arc, straight -----------------------------------------------------------------------------------------

RADIUS = 2.0


def _bent(turn_deg: float, vertical: bool, offset: str, extra: str = "", **kwargs):
    """3 m straight, an arc of ``turn_deg``, 2 m straight; the arc comes last in the file. Returns the segments,
    the nodes, the tangents there and each node's fraction of the length."""
    a = math.radians(turn_deg)
    side = np.array([0.0, 0.0, 1.0]) if vertical else np.array([0.0, 1.0, 0.0])
    x = np.array([1.0, 0.0, 0.0])
    p0, p1 = np.zeros(3), 3.0 * x
    p2 = p1 + RADIUS * (math.sin(a) * x + (1 - math.cos(a)) * side)
    t2 = math.cos(a) * x + math.sin(a) * side
    p3 = p2 + 2.0 * t2
    arc = Circle(Axis2Placement3D(p1 + RADIUS * side, np.cross(x, side), x), RADIUS)
    segs = [_segment(1, p0, p1), _segment(3, p2, p3), _segment(2, p1, p2, edge="E1")]
    part = _part()
    beams = _read(segs, offset, np.eye(3), part=part, resolver={"E1": arc}.get, extra=extra, **kwargs)
    lengths = np.cumsum([0.0, 3.0, RADIUS * a, 2.0])
    return beams, (p0, p1, p2, p3), (x, x, t2, t2), lengths / lengths[-1]


@pytest.mark.parametrize("vertical", [False, True], ids=["in plan", "upwards"])
@pytest.mark.parametrize("kind", sorted(OFFSETS))
def test_local_offsets_follow_the_curve_between_straight_segments(kind, vertical):
    o1, o2 = (np.array(o) for o in OFFSETS[kind])
    beams, nodes, tangents, fractions = _bent(50.0, vertical, _offset(o1, o2, True))

    assert [type(b) for b in beams] == [ada.Beam, ada.BeamRevolve, ada.Beam]
    assert [b.name for b in beams] == ["bm", "bm_E2", "bm_E3"]
    for i, bm in enumerate(beams):
        for k, got in zip((i, i + 1), _centroids(bm)):
            axes = np.array(_axes(np.zeros(3), tangents[k]))
            o = (1 - fractions[k]) * o1 + fractions[k] * o2
            np.testing.assert_allclose(got, nodes[k] + o @ axes, atol=1e-6)


@pytest.mark.parametrize("backwards", [False, True])
def test_local_offsets_follow_a_spline_segment(backwards):
    """The curve of the edge may run against the beam."""
    ctrl = np.array([(3.0, 0.0, 0.0), (4.0, 0.0, 0.0), (4.8, 0.6, 0.0)])
    t = np.linspace(0, 1, 20001)[:, None]
    bezier = (1 - t) ** 2 * ctrl[0] + 2 * t * (1 - t) * ctrl[1] + t**2 * ctrl[2]
    length = np.linalg.norm(np.diff(bezier, axis=0), axis=1).sum()
    points = [tuple(p) for p in (ctrl[::-1] if backwards else ctrl)]
    form, spec = BSplineCurveFormEnum.UNSPECIFIED, KnotType.UNSPECIFIED
    curve = BSplineCurveWithKnots(2, points, form, False, False, [3, 3], [0.0, 1.0], spec)
    t2 = np.array([0.8, 0.6, 0.0])
    nodes = (np.zeros(3), ctrl[0], ctrl[2], ctrl[2] + 2 * t2)
    tangents = (np.eye(3)[0], np.eye(3)[0], t2, t2)
    fractions = np.array([0.0, 3.0, 3.0 + length, 5.0 + length]) / (5.0 + length)
    o1, o2 = (np.array(o) for o in OFFSETS["varying"])
    segs = [_segment(i + 1, nodes[i], nodes[i + 1], edge="E1" if i == 1 else None) for i in range(3)]
    beams = _read(segs, _offset(o1, o2, True), np.eye(3), resolver={"E1": curve}.get)

    assert type(beams[1]) is BeamCurved
    for i, bm in enumerate(beams):
        for k, got in zip((i, i + 1), _centroids(bm)):
            o = (1 - fractions[k]) * o1 + fractions[k] * o2
            np.testing.assert_allclose(got, nodes[k] + o @ np.array(_axes(np.zeros(3), tangents[k])), atol=1e-5)


def test_global_offsets_on_a_bent_beam_are_the_same_vector_everywhere():
    o = np.array((0.1, 0.04, -0.2))
    beams, nodes, _, _ = _bent(50.0, False, _offset(o, o, False))
    for i, bm in enumerate(beams):
        for k, got in zip((i, i + 1), _centroids(bm)):
            np.testing.assert_allclose(got, nodes[k] + o, atol=1e-6)


@pytest.mark.parametrize("local", [True, False], ids=["local", "global"])
def test_a_wrapped_offset_on_a_bent_beam_is_as_stated_at_its_two_ends(local):
    beams, nodes, tangents, _ = _bent(60.0, False, _offset(*AXIAL, local, "rep"))
    for o, node, t, got in (
        (AXIAL[0], nodes[0], tangents[0], _centroids(beams[0])[0]),
        (AXIAL[1], nodes[-1], tangents[-1], _centroids(beams[-1])[1]),
    ):
        axes = np.array(_axes(np.zeros(3), t)) if local else np.eye(3)
        np.testing.assert_allclose(got, node + o @ axes, atol=1e-6)


def test_the_end_hinges_are_on_the_two_ends_of_the_beam():
    """The last segment in the file is the arc in the middle."""
    from ada.api.beams.base_bm import BeamHinge, BeamHingeDofType

    hinge = BeamHinge("H", [BeamHingeDofType(d, "fixed") for d in ("dx", "dy", "dz", "rx", "ry", "rz")])
    ends = '<end1 hinge_ref="H"/><end2 hinge_ref="H"/>'
    beams, *_ = _bent(50.0, False, "", extra=ends, hinges={"H": hinge})
    got = {b.name: (b.hinge1 is hinge, b.hinge2 is hinge) for b in beams}
    assert got == {"bm": (True, False), "bm_E2": (False, False), "bm_E3": (False, True)}


# --- written and read again ------------------------------------------------------------------------------------------


def _written_and_read(part: ada.Part, segs: list[ada.Beam], path) -> None:
    for seg in segs:
        part.add_beam(seg)
    (ada.Assembly("a") / part).to_genie_xml(path, embed_sat=True)
    kinds = (ada.Beam, ada.BeamRevolve, BeamCurved)
    again = {b.name: b for b in ada.from_genie_xml(path).get_all_physical_objects(by_type=kinds)}

    assert sorted(again) == sorted(s.name for s in segs)
    for seg in segs:
        back = again[seg.name]
        np.testing.assert_allclose(_centroids(back), _centroids(seg), atol=1e-6)
        if type(seg) is ada.Beam:
            got, want = straight_beam_frame(back), straight_beam_frame(seg)
            np.testing.assert_allclose([got.origin, got.end, got.up], [want.origin, want.end, want.up], atol=1e-6)


@pytest.mark.parametrize("section", SECTIONS)
@pytest.mark.parametrize("kind", [*sorted(OFFSETS), "axial"])
def test_segments_keep_their_position_when_written_and_read_again(kind, section, tmp_path):
    part = _part()
    offset = _offset(*AXIAL, True, "rep") if kind == "axial" else _offset(*OFFSETS[kind], True)
    _written_and_read(part, _on_line(3, offset, (section,), part=part), tmp_path / "out.xml")


@pytest.mark.parametrize("vertical", [False, True], ids=["in plan", "upwards"])
def test_a_bent_beam_keeps_its_position_when_written_and_read_again(vertical, tmp_path):
    """The ends of every segment, the arc between the straight ones too."""
    beams, *_ = _bent(50.0, vertical, _offset(*OFFSETS["varying"], True))
    _written_and_read(beams[0].parent, beams, tmp_path / "out.xml")
