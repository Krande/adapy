"""Arbitrary (POLY) section outlines with real edges shorter than the 1 mm point tolerance.

The segment builder used to drop every edge under its point tolerance. On a thin or small profile those
are real edges -- the chamfers of a plate strip, or all four sides of a profile a millimetre across -- so
the outline either kept a gap OCC could not make a face of (``BRep_API: command not done``) or collapsed
to a curve with no area, and the member was missing from the STEP export.
"""

import numpy as np
import pytest

import ada
from ada.api.beams.geom_beams import section_to_arbitrary_profile_def_with_voids
from ada.api.curves import CurvePoly2d, LineSegment
from ada.core.curve_utils import build_polycurve
from ada.sections.categories import BaseTypes

#: 12 x 300 mm strip with 0.5 mm chamfers, in metres
T, W, C = 0.012, 0.3, 0.0005
CHAMFERED_STRIP = [(C, 0), (W - C, 0), (W, C), (W, T - C), (W - C, T), (C, T), (0, T - C), (0, C)]
#: a 0.8 x 0.6 mm profile, in metres
TINY = [(0, 0), (0.0008, 0), (0.0008, 0.0006), (0, 0.0006)]
#: a 0.6 mm thick sheet, 300 mm wide: two edges under the tolerance, two over
SHEET = [(0, 0), (0.3, 0), (0.3, 0.0006), (0, 0.0006)]
#: a 1 x 61 mm flat bar: its short sides exactly the 1 mm default tolerance (collapsed to a line before)
AT_TOL_BAR = [(0, 0), (0.001, 0), (0.001, 0.061), (0, 0.061)]
#: the same bar about its centre, as a section outline is written
AT_TOL_BAR_CENTRED = [(-0.0005, -0.0305), (0.0005, -0.0305), (0.0005, 0.0305), (-0.0005, 0.0305)]
#: just over the tolerance (1.5 mm): still within allclose's reach at 1 mm
NEAR_TOL_BAR = [(0, 0), (0.0015, 0), (0.0015, 0.061), (0, 0.061)]


def _poly_area(segments) -> float:
    pts = np.array([np.asarray(s.p1, dtype=float)[:2] for s in segments])
    x, y = pts[:, 0], pts[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _assert_closed_chain(segments):
    for a, b in zip(segments, segments[1:] + segments[:1]):
        assert np.allclose(np.asarray(a.p2, float)[:2], np.asarray(b.p1, float)[:2], atol=1e-12)


@pytest.mark.parametrize(
    "points, n_edges",
    [(CHAMFERED_STRIP, 8), (TINY, 4), (SHEET, 4), (AT_TOL_BAR, 4), (AT_TOL_BAR_CENTRED, 4), (NEAR_TOL_BAR, 4)],
    ids=[
        "chamfered-strip",
        "tiny",
        "thin-sheet",
        "edge-at-tolerance",
        "edge-at-tolerance-centred",
        "edge-near-tolerance",
    ],
)
def test_build_polycurve_keeps_real_short_edges(points, n_edges):
    segments = build_polycurve(points)
    assert len(segments) == n_edges
    assert all(isinstance(s, LineSegment) for s in segments)
    _assert_closed_chain(segments)
    x, y = np.array(points).T
    expected = 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
    assert _poly_area(segments) == pytest.approx(expected, rel=1e-9)


def test_build_polycurve_still_merges_repeated_points():
    # A vertex written twice (float noise far below any real feature) is one vertex.
    pts = [(0, 0), (0.3, 0), (0.3, 1e-12), (0.3, 0.012), (0, 0.012)]
    segments = build_polycurve(pts)
    assert len(segments) == 4
    _assert_closed_chain(segments)


def test_build_polycurve_unchanged_when_every_edge_is_over_tolerance():
    pts = [(0, 0), (0.3, 0), (0.3, 0.012), (0, 0.012)]
    assert len(build_polycurve(pts)) == 4


def test_build_polycurve_without_area_still_raises():
    with pytest.raises(ValueError, match="no area"):
        build_polycurve([(0, 0), (1e-13, 0), (0, 1e-13)])


def _poly_section(name, points, inner=None):
    kw = dict(origin=(0, 0, 0), xdir=(1, 0, 0), normal=(0, 0, 1))
    return ada.Section(
        name,
        sec_type=BaseTypes.POLY,
        outer_poly=CurvePoly2d(points, **kw),
        inner_poly=CurvePoly2d(inner, **kw) if inner else None,
    )


@pytest.mark.parametrize("points", [CHAMFERED_STRIP, TINY, SHEET], ids=["chamfered-strip", "tiny", "thin-sheet"])
def test_section_profile_def_of_thin_and_small_outlines(points):
    profile = section_to_arbitrary_profile_def_with_voids(_poly_section("thin", points))
    assert len(profile.outer_curve.segments) == len(points)


def test_section_profile_def_keeps_a_small_void():
    outer = [(0, 0), (0.004, 0), (0.004, 0.003), (0, 0.003)]
    inner = [(0.001, 0.001), (0.003, 0.001), (0.003, 0.0018), (0.001, 0.0018)]
    profile = section_to_arbitrary_profile_def_with_voids(_poly_section("small-void", outer, inner))
    assert len(profile.inner_curves) == 1
    assert len(profile.inner_curves[0].segments) == 4


def test_unbuildable_outline_falls_back_to_its_convex_hull(monkeypatch):
    # Whatever still defeats the segment builder costs the member its exact outline, not the member.
    sec = _poly_section("broken", CHAMFERED_STRIP)
    ada.Beam("bm_broken", (0, 0, 0), (1, 0, 0), sec)

    def fail(*args, **kwargs):
        raise ValueError("synthetic failure")

    warnings = []
    monkeypatch.setattr("ada.api.curves.build_polycurve", fail)
    monkeypatch.setattr("ada.api.beams.geom_beams.logger.warning", warnings.append)
    profile = section_to_arbitrary_profile_def_with_voids(sec)
    assert len(profile.outer_curve.segments) == 8  # the strip is convex: its hull is itself
    assert len(warnings) == 1 and "bm_broken" in warnings[0] and "convex hull" in warnings[0]


def test_outline_with_no_area_is_not_papered_over(monkeypatch):
    sec = _poly_section("flat", [(0, 0), (0.3, 0), (0.3, 0.012), (0, 0.012)])

    def fail(*args, **kwargs):
        raise ValueError("synthetic failure")

    monkeypatch.setattr("ada.api.curves.build_polycurve", fail)
    # every point on one line: a hull with no area is no fallback
    sec.poly_outer._points2d = [ada.Point(x, 0.0) for x in (0.0, 0.1, 0.2, 0.3)]
    with pytest.raises(ValueError, match="synthetic failure"):
        section_to_arbitrary_profile_def_with_voids(sec)


def test_beam_with_chamfered_strip_section_exports_to_step(tmp_path):
    a = ada.Assembly() / (
        ada.Part("p")
        / [
            ada.Beam("bm_strip", (0, 0, 0), (1, 0, 0), _poly_section("strip", CHAMFERED_STRIP)),
            ada.Beam("bm_tiny", (0, 1, 0), (1, 1, 0), _poly_section("tiny", TINY)),
        ]
    )
    out = tmp_path / "thin_profiles.stp"
    a.to_stp(out)
    text = out.read_text(errors="ignore")
    assert text.count("MANIFOLD_SOLID_BREP") >= 2
