"""The corners between web and flange of an I, a T, a channel and an angle, rounded with the section's ``r``."""

import math

import pytest

import ada
from ada.api.beams.geom_beams import section_to_arbitrary_profile_def_with_voids
from ada.geom.curves import ArcLine
from ada.sections.profiles import clear_profile_caches, drawn_fillet_radius

TYPES = ada.Section.TYPES
CORNERS = {TYPES.IPROFILE: 4, TYPES.TPROFILE: 2, TYPES.CHANNEL: 2, TYPES.ANGULAR: 1}


def _section(sec_type, r=None, w=0.1):
    w_btn = 0.01 if sec_type == TYPES.TPROFILE else w
    return ada.Section("s", sec_type, h=0.2, w_top=w, w_btn=w_btn, t_w=0.01, t_ftop=0.02, t_fbtn=0.02, r=r)


def _arcs(sec):
    return [s for s in section_to_arbitrary_profile_def_with_voids(sec).outer_curve.segments if isinstance(s, ArcLine)]


@pytest.mark.parametrize("sec_type", CORNERS)
@pytest.mark.parametrize("whole", [False, True], ids=["part of the flange", "the whole flange"])
def test_each_inner_corner_is_one_arc_of_the_radius(sec_type, whole):
    overhang = 0.09 if sec_type == TYPES.ANGULAR else 0.045
    if sec_type == TYPES.CHANNEL:
        overhang = 0.08  # its web has room for two of that
    r = overhang if whole else 0.02
    arcs = _arcs(_section(sec_type, r))
    assert len(arcs) == CORNERS[sec_type]
    for arc in arcs:
        chord = math.dist(arc.start[:2], arc.end[:2])
        sagitta = math.dist([(a + b) / 2 for a, b in zip(arc.start[:2], arc.end[:2])], arc.midpoint[:2])
        assert chord**2 / (8 * sagitta) + sagitta / 2 == pytest.approx(r)


@pytest.mark.parametrize("sec_type", CORNERS)
def test_a_radius_without_room_leaves_the_corners_sharp_and_says_so(sec_type, caplog):
    clear_profile_caches()
    sec = _section(sec_type, 0.095)
    assert drawn_fillet_radius(sec) is None
    with caplog.at_level("WARNING", logger="ada"):
        ada.config.logger.addHandler(caplog.handler)
        try:
            assert _arcs(sec) == []
        finally:
            ada.config.logger.removeHandler(caplog.handler)
    assert "does not fit" in caplog.text


@pytest.mark.parametrize("sec_type", CORNERS)
def test_the_section_properties_are_those_of_the_plates(sec_type):
    """The formulas have no term for the fillets, of the others as of an I."""
    assert _section(sec_type, 0.02).properties == _section(sec_type).properties


@pytest.mark.parametrize("sec_str", ["IPE300", "HEA200", "TG200x100x10x15", "UNP200x10", "HP200x10", "L100x10"])
def test_a_section_of_the_catalogue_has_sharp_corners(sec_str):
    sec = ada.Section.from_str(sec_str)
    assert sec.r is None and _arcs(sec) == []


@pytest.mark.parametrize("sec_type", CORNERS)
def test_the_extent_searched_for_fe_nodes_is_that_of_the_section(sec_type):
    from ada.fem.concept.to_fem import _section_half_extents

    beam = ada.Beam("bm", (0, 0, 0), (1, 0, 0), _section(sec_type, 0.02))
    assert _section_half_extents(beam) == pytest.approx((0.1, 0.05))
