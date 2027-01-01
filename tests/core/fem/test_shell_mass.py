"""Mass, volume and centre of gravity of shell elements: each by its own corners in space."""

import numpy as np
import pytest

import ada
from ada.api.mesh.containers import to_array_backed
from ada.api.nodes import Node
from ada.fem import Elem, FemSection, FemSet
from ada.fem.formats import conversion_report
from ada.fem.shapes import shells
from ada.fem.shapes.definitions import ShellShapes

T = 0.01
RHO = 7850.0


@pytest.fixture(params=["objects", "arrays"])
def cog(request):
    """``cog(points, [(type, node numbers from 0), ...])``: calc_cog of these shells in one section."""

    def _cog(points, elements):
        fem = ada.Part("p").fem
        nodes = [fem.nodes.add(Node(p, i + 1)) for i, p in enumerate(points)]
        els = [fem.add_elem(Elem(i + 1, [nodes[n] for n in at], kind)) for i, (kind, at) in enumerate(elements)]
        elset = fem.add_set(FemSet("shells", els, "elset"))
        fem.add_section(FemSection("plate", "shell", elset, ada.Material("steel"), thickness=T))
        if request.param == "arrays":
            to_array_backed(fem)
        return fem.elements.calc_cog()

    return _cog


def check(got, area, centre):
    assert got.tot_vol == pytest.approx(area * T, rel=1e-12)
    assert got.tot_mass == pytest.approx(area * T * RHO, rel=1e-12)
    assert got.sh_mass == pytest.approx(got.tot_mass, rel=1e-12)
    np.testing.assert_allclose(got.p, centre, atol=1e-12)


def with_midsides(corners):
    """The corners, then the middle of each edge."""
    corners = np.asarray(corners, dtype=float)
    return [*corners, *(0.5 * (corners + np.roll(corners, -1, axis=0)))]


SQUARE = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
# 4 wide below, 2 above, 3 high: area (4 + 2) / 2 * 3 = 9. By a 2 x 3 rectangle (area 6, centre (1, 1.5)) and a
# triangle (area 3, centre (2 + 2 / 3, 1)): x = (6 * 1 + 3 * 8 / 3) / 9 = 14 / 9, y = (6 * 1.5 + 3 * 1) / 9 = 4 / 3.
TRAPEZIUM = [(0, 0, 0), (4, 0, 0), (2, 3, 0), (0, 3, 0)]


def test_two_plates_at_right_angles_in_one_section(cog):
    points = [*SQUARE, (1, 0, 1), (1, 1, 1)]
    got = cog(points, [("QUAD", (0, 1, 2, 3)), ("QUAD", (1, 4, 5, 2))])
    check(got, 2.0, (0.75, 0.5, 0.25))
    assert got.tot_mass == pytest.approx(157.0)


def test_a_strip_folded_by_45_degrees(cog):
    # 1 x 1 flat, then 1 up the slope of 45 degrees: 1 / sqrt(2) on and up.
    c = 2**-0.5
    points = [*SQUARE, (1 + c, 0, c), (1 + c, 1, c)]
    got = cog(points, [("QUAD", (0, 1, 2, 3)), ("QUAD", (1, 4, 5, 2))])
    check(got, 2.0, ((0.5 + 1 + c / 2) / 2, 0.5, c / 4))


def test_a_closed_box_of_six_plates(cog):
    # 2 x 3 x 4: faces 2 * (6 + 8 + 12) = 52, and its middle by symmetry.
    points = [(x, y, z) for z in (0, 4) for x, y in ((0, 0), (2, 0), (2, 3), (0, 3))]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    check(cog(points, [("QUAD", f) for f in faces]), 52.0, (1.0, 1.5, 2.0))


def test_triangles_and_quadrilaterals_in_one_section(cog):
    # The square, and a triangle of area 1 standing on its edge x = 1: centre (1, 1 / 3, 2 / 3).
    points = [*SQUARE, (1, 0, 2)]
    got = cog(points, [("QUAD", (0, 1, 2, 3)), ("TRIANGLE", (1, 2, 4))])
    check(got, 2.0, (0.75, (0.5 + 1 / 3) / 2, 1 / 3))


@pytest.mark.parametrize("kind, n", [("QUAD", 4), ("QUAD8", 8), ("QUAD9", 9)])
def test_a_trapezium(cog, kind, n):
    points = [*with_midsides(TRAPEZIUM), np.mean(TRAPEZIUM, axis=0)][:n]
    check(cog(points, [(kind, range(n))]), 9.0, (14 / 9, 4 / 3, 0.0))


@pytest.mark.parametrize("kind, n", [("TRIANGLE", 3), ("TRIANGLE6", 6), ("TRIANGLE7", 7)])
def test_a_triangle(cog, kind, n):
    # Legs of 2 and 3, standing in the plane x = 5.
    corners = [(5, 0, 0), (5, 2, 0), (5, 0, 3)]
    points = [*with_midsides(corners), np.mean(corners, axis=0)][:n]
    check(cog(points, [(kind, range(n))]), 3.0, (5.0, 2 / 3, 1.0))


def test_a_midside_node_off_the_middle_of_a_straight_edge_changes_nothing(cog):
    points = with_midsides(SQUARE)
    points[4] = (0.3, 0, 0)
    check(cog(points, [("QUAD8", range(8))]), 1.0, (0.5, 0.5, 0.0))


def test_a_quadrilateral_with_a_reentrant_corner(cog):
    # An arrow head: the triangle (0, 0) (4, 0) (0, 4) of area 8 less the triangle (4, 0) (0, 4) (1, 1) of area 4.
    got = cog([(0, 0, 0), (4, 0, 0), (1, 1, 0), (0, 4, 0)], [("QUAD", (0, 1, 2, 3))])
    x = (8 * 4 / 3 - 4 * 5 / 3) / 4
    check(got, 4.0, (x, x, 0.0))


def test_a_warped_quadrilateral_has_the_area_of_its_bilinear_surface(cog):
    # z = h x y on the unit square: the area is the integral of sqrt(1 + h^2 (x^2 + y^2)).
    h = 0.2
    s = (np.arange(400) + 0.5) / 400
    exact = np.sqrt(1 + h**2 * (s[:, None] ** 2 + s[None, :] ** 2)).mean()
    got = cog([(0, 0, 0), (1, 0, 0), (1, 1, h), (0, 1, 0)], [("QUAD", (0, 1, 2, 3))])
    assert exact > 1.01
    assert got.tot_vol / T == pytest.approx(exact, rel=1e-5)


def test_curved_edges_are_taken_by_their_chords(cog):
    # A quarter of a cylinder of radius 1 and height 1, in three elements of 30 degrees each.
    def on(degrees, z):
        return np.cos(np.radians(degrees)), np.sin(np.radians(degrees)), z

    points, elements = [], []
    for a in (0, 30, 60):
        at = range(len(points), len(points) + 8)
        b, m = a + 30, a + 15
        points += [on(a, 0), on(b, 0), on(b, 1), on(a, 1), on(m, 0), on(b, 0.5), on(m, 1), on(a, 0.5)]
        elements.append(("QUAD8", at))
    got = cog(points, elements)
    assert got.tot_vol / T == pytest.approx(3 * 2 * np.sin(np.radians(15)), rel=1e-12)
    assert got.tot_vol / T / (np.pi / 2) - 1 == pytest.approx(-np.radians(30) ** 2 / 24, rel=0.01)


def test_a_shell_type_without_known_corners_is_reported(cog, monkeypatch):
    monkeypatch.delitem(shells.shell_edges, ShellShapes.TRI)
    with conversion_report.collect() as report:
        got = cog([*SQUARE, (1, 0, 2)], [("QUAD", (0, 1, 2, 3)), ("TRIANGLE", (1, 2, 4))])
    check(got, 1.0, (0.5, 0.5, 0.0))
    (finding,) = report.findings
    assert (finding.kind, finding.keyword, finding.count) == ("omitted", "TRIANGLE", 1)
