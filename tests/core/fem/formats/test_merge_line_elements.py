"""Line elements in line become one beam where one beam is what they are, their end offsets included."""

import numpy as np
import pytest

import ada
from ada import Node, Part, Section
from ada.fem import Elem, FemSection, FemSet
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.formats import conversion_report
from ada.fem.formats.utils import ZERO_LENGTH_KEYWORD
from ada.fem.shapes.definitions import LineShapes
from ada.materials import Material


def _part(points, elements, section="IPE300", up=(0, 0, 1)) -> Part:
    """``points``: ``{node id: xyz}``. ``elements``: ``(node 1, node 2, offset 1, offset 2)``, numbered from 1; an
    offset is a vector or None."""
    p = Part("p")
    fem = p.fem
    nodes = {i: fem.nodes.add(Node(xyz, i)) for i, xyz in points.items()}
    els = []
    for i, (n1, n2, o1, o2) in enumerate(elements, 1):
        el = Elem(i, [nodes[n1], nodes[n2]], LineShapes.LINE)
        if o1 is not None or o2 is not None:
            el.eccentricity = Eccentricity(
                None if o1 is None else EccPoint(nodes[n1], np.asarray(o1, dtype=float)),
                None if o2 is None else EccPoint(nodes[n2], np.asarray(o2, dtype=float)),
            )
        fem.elements.add(el)
        els.append(el)
    fs = fem.sets.add(FemSet("all", els, FemSet.TYPES.ELSET, parent=fem))
    sec = Section("sec", from_str=section)
    fem.add_section(FemSection("fs", "line", fs, Material("mat"), sec, local_z=up))
    return p


def _merged(p: Part) -> list:
    (ada.Assembly("a") / p).create_objects_from_fem(merge=True)
    return list(p.beams)


def _axis(bm) -> tuple[np.ndarray, np.ndarray]:
    """Where the centroid line of the beam runs from and to."""
    offset = bm.offset_helper.curve_offset_local()
    return tuple(
        np.asarray(n.p) + sum(o * np.asarray(v) for o, v in zip(off, (bm.xvec, bm.yvec, bm.up)))
        for n, off in ((bm.n1, offset.end1), (bm.n2, offset.end2))
    )


ROW = {i: (float(i), 0.0, 0.0) for i in range(5)}
UP = (0.0, 0.0, 0.2)


def test_elements_without_offsets_become_a_beam_without():
    (bm,) = _merged(_part(ROW, [(i, i + 1, None, None) for i in range(4)]))
    assert bm.name == "bm1_m" and bm.e1 is None and bm.e2 is None
    np.testing.assert_allclose([bm.n1.p, bm.n2.p], [ROW[0], ROW[4]])


@pytest.mark.parametrize("section", ["IPE300", "HP180x10"])
def test_one_offset_all_along_is_the_offset_of_the_beam(section):
    (bm,) = _merged(_part(ROW, [(i, i + 1, UP, UP) for i in range(4)], section))
    np.testing.assert_allclose(_axis(bm), [(0, 0, 0.2), (4, 0, 0.2)], atol=1e-12)


def test_the_ends_keep_their_own_offsets_when_elements_run_against_each_other():
    """The offset goes from 0.1 at x = 0 to 0.5 at x = 4, and every second element from right to left."""

    def at(i):
        return (0.0, 0.0, 0.1 + 0.1 * i)

    elements = [(i, i + 1, at(i), at(i + 1)) if i % 2 else (i + 1, i, at(i + 1), at(i)) for i in range(4)]
    (bm,) = _merged(_part(ROW, elements))
    axis = sorted(map(tuple, _axis(bm)))
    np.testing.assert_allclose(axis, [(0, 0, 0.1), (4, 0, 0.5)], atol=1e-12)


def test_an_offset_along_the_axis_at_a_free_end_only_moves_that_end():
    elements = [(0, 1, (0.3, 0, 0), None), (1, 2, None, None), (2, 3, None, (-0.1, 0, 0))]
    (bm,) = _merged(_part(ROW, elements))
    np.testing.assert_allclose(_axis(bm), [(0.3, 0, 0), (2.9, 0, 0)], atol=1e-12)


def test_an_angle_with_an_offset_at_one_end_only_keeps_its_centroid_on_the_node_at_the_other():
    elements = [(0, 1, (0.3, 0, 0), None), (1, 2, None, None)]
    (bm,) = _merged(_part(ROW, elements, "HP180x10"))
    np.testing.assert_allclose(_axis(bm), [(0.3, 0, 0), (2, 0, 0)], atol=1e-12)


def test_an_angle_element_with_an_offset_at_one_end_has_its_centroid_on_the_node_at_the_other():
    (bm,) = _merged(_part(ROW, [(0, 1, (0, 0, 0.1), None)], "HP180x10"))
    np.testing.assert_allclose(_axis(bm), [(0, 0, 0.1), (1, 0, 0)], atol=1e-12)


@pytest.mark.parametrize(
    "elements, names",
    [
        ([(0, 1, UP, UP), (1, 2, None, None)], ["bm1", "bm2"]),
        ([(0, 1, UP, UP), (1, 2, (0, 0, 0.3), (0, 0, 0.3))], ["bm1", "bm2"]),
        ([(0, 1, UP, UP), (1, 2, UP, UP), (2, 3, UP, None), (3, 4, None, None)], ["bm1_m", "bm3", "bm4"]),
        ([(0, 1, None, (-0.1, 0, 0)), (1, 2, (0.1, 0, 0), None)], ["bm1", "bm2"]),
    ],
    ids=["one-with-one-without", "a-step", "a-kink", "a-gap"],
)
def test_elements_whose_offsets_are_not_one_beams_stay_apart(elements, names):
    beams = _merged(_part(ROW, elements))
    assert [b.name for b in beams] == names
    for bm in beams:
        if not bm.name.endswith("_m"):
            n1, n2, o1, o2 = elements[int(bm.name[2:]) - 1]
            want = [np.add(ROW[n], (0, 0, 0) if o is None else o) for n, o in ((n1, o1), (n2, o2))]
            np.testing.assert_allclose(_axis(bm), want, atol=1e-12)


def test_an_offset_that_bends_a_little_at_each_joint_is_not_made_straight():
    """Each joint is within the tolerance of a straight line, the chain of them isn't: 5e-7 a joint, 2.5e-5 m in all."""
    n = 20
    points = {i: (float(i), 0.0, 0.0) for i in range(n + 1)}
    elements = [(i, i + 1, (0, 0, 5e-7 * i**2), (0, 0, 5e-7 * (i + 1) ** 2)) for i in range(n)]
    assert len(_merged(_part(points, elements))) == n


def test_a_chain_is_one_beam_built_once(monkeypatch):
    """Not a beam per element that is dropped again: most line elements of a mesh are in a chain."""
    built = []
    init = ada.Beam.__init__
    monkeypatch.setattr(
        ada.Beam, "__init__", lambda self, name, *a, **k: (built.append(name), init(self, name, *a, **k))[1]
    )
    n = 30
    points = {i: (float(i), 0.0, 0.0) for i in range(n + 1)} | {100: (3.0, 5.0, 0.0), 101: (4.0, 5.0, 0.0)}
    p = _part(points, [(i, i + 1, UP, UP) for i in range(n)] + [(100, 101, None, None)])
    beams = _merged(p)
    assert built == ["bm1_m", "bm31"] == [b.name for b in beams]
    # nothing is left of others in what they would have been registered on
    (sec,) = {b.section for b in beams}
    assert [r.name for r in sec.refs if isinstance(r, ada.Beam)] == built


def test_a_chain_takes_its_elements_in_the_order_of_their_beams_names():
    """It has the name of the first, and starts at the first end of the chain there is in that order."""
    points = {i: (float(i), 0.0, 0.0) for i in range(12)}
    elements = [(i + 1, i, None, None) if i >= 8 else (i, i + 1, None, None) for i in range(11)]
    p = _part(points, elements)
    for el in p.fem.elements:
        el.id = el.id + 7  # 8 to 18: "bm10" is the first name, and not the first number
    (bm,) = _merged(p)
    assert bm.name == "bm10_m"
    np.testing.assert_allclose([bm.n1.p, bm.n2.p], [points[11], points[0]])  # "bm18" is before "bm8"


def test_an_element_whose_length_is_its_offset_is_merged_as_what_it_is():
    """Its nodes are one point, from which the end offset reaches 1 m on, to where the next element starts."""
    points = {
        0: (0.0, 0, 0),
        1: (0.0, 0, 0.0000001),
        2: (1.0, 0, 0),
        3: (3.0, 0, 0),
        9: (7.0, 0, 0),
        10: (7.0, 0, 1e-10),
    }
    p = Part("p")
    fem = p.fem
    nodes = {i: fem.nodes.add(Node(xyz, i), allow_coincident=True) for i, xyz in points.items() if i != 1}
    first = Elem(1, [nodes[0], nodes[0]], LineShapes.LINE)
    first.eccentricity = Eccentricity(end2=EccPoint(nodes[0], (1.0, 0.0, 0.0)))
    none = Elem(3, [nodes[9], nodes[10]], LineShapes.LINE)
    els = [first, Elem(2, [nodes[2], nodes[3]], LineShapes.LINE), none]
    for el in els:
        fem.elements.add(el)
    fs = fem.sets.add(FemSet("all", els, FemSet.TYPES.ELSET, parent=fem))
    fem.add_section(FemSection("fs", "line", fs, Material("mat"), Section("sec", from_str="IPE300"), local_z=(0, 0, 1)))
    with conversion_report.collect() as report:
        (bm,) = _merged(p)
    np.testing.assert_allclose(_axis(bm), [(0, 0, 0), (3, 0, 0)], atol=1e-12)
    assert [(f.keyword, f.subject) for f in report.findings] == [(ZERO_LENGTH_KEYWORD, "3")]


@pytest.mark.parametrize("seed", range(6))
def test_merged_beams_are_where_the_beams_of_the_elements_are(seed):
    """Rows of elements whose offsets go on, step and bend at random: every element's axis is on a merged beam's, and
    the merged beams together are as long as the elements."""
    rng = np.random.default_rng(seed)
    points, elements = {}, []
    for row in range(8):
        vectors = [None, (0, 0, 0.2), (0, 0.1, 0.1), (0.05, 0, 0)]
        for i in range(9):
            points[100 * row + i] = (float(i), 2.0 * row, 0.0)
        for i in range(8):
            o1, o2 = (
                (vectors[rng.integers(4)],) * 2 if rng.random() < 0.8 else [vectors[k] for k in rng.integers(4, size=2)]
            )
            ends = (100 * row + i, 100 * row + i + 1, o1, o2)
            elements.append(ends if rng.random() < 0.7 else (ends[1], ends[0], o2, o1))
    section = "HP180x10" if seed % 2 else "IPE300"

    def axes(merge):
        p = _part(points, elements, section)
        (ada.Assembly("a") / p).create_objects_from_fem(merge=merge)
        return [_axis(b) for b in p.beams]

    single, merged = axes(False), axes(True)
    assert len(merged) < len(single) == len(elements)
    for a, b in single:
        assert any(
            np.allclose(np.cross(q - p, x - p), 0, atol=1e-9)
            and -1e-9 <= np.dot(x - p, q - p) <= np.dot(q - p, q - p) + 1e-9
            for p, q in merged
            for x in [a]
            if np.allclose(np.cross(q - p, b - p), 0, atol=1e-9)
        )
    length = [sum(np.linalg.norm(b - a) for a, b in ax) for ax in (single, merged)]
    assert length[0] == pytest.approx(length[1])


def test_a_chain_is_turned_as_the_beam_of_its_first_element():
    """To the last digit: a beam rounds its up vector, and a merged one takes the rounded one."""
    rng = np.random.default_rng(1)
    elements = [(0, 1, None, None), (1, 2, None, None)]
    for _ in range(100):
        axis, up = rng.normal(size=(2, 3))
        points = {i: tuple(i * axis) for i in range(3)}
        up = tuple(np.cross(axis, up) / np.linalg.norm(np.cross(axis, up)))
        p = _part(points, elements, up=up)
        (bm,) = _merged(p)
        first = ada.Beam("first", points[0], points[1], bm.section, up=up)
        expected = ada.Beam("chain", points[0], points[2], bm.section, up=first.up)
        assert (bm.up.tolist(), bm.yvec.tolist()) == (expected.up.tolist(), expected.yvec.tolist())
