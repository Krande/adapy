"""``Config().geom_beam_no_offset_reference``: what a beam that states no offset has on its node line.

"centroid" (the default) puts the section's centroid there, as GeniE does; "origin" puts the profile origin
there -- an angle's or a bulb flat's web top, a T's mid-height, the back of a channel's web (which has tests of its own
in ``test_channel_centroid_line``). For an I or a box the two are one point. Every
consumer follows the one setting: the solid, the bounding box, the COG, the FEM eccentricity (and the Sesam
GECCEN it is written as) and the readers that bring a beam back.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

import ada
from ada.api.beams.geom_beams import straight_beam_frame
from ada.api.beams.justification import (
    beam_no_offset_reference,
    section_centroid_offset_local,
)
from ada.config import Config, ConfigError
from ada.fem.formats.sesam.read import cards
from ada.sections.categories import BaseTypes
from ada.sections.profiles import build_section_profile

ENV = "ADA_GEOM_BEAM_NO_OFFSET_REFERENCE"
#: An HP (bulb flat), an L, a T and an I and a box.
SECTIONS = ("HP220x10", "L100x10", "TG600x300x20x32", "IPE300", "SHS200x10")


def _set_reference(value: str | None) -> None:
    if value is None:
        os.environ.pop(ENV, None)
        Config().reload_config()
    else:
        Config().update_config_globally("geom_beam_no_offset_reference", value)


@pytest.fixture
def restore_reference():
    before = os.environ.get(ENV)
    try:
        yield
    finally:
        _set_reference(before)


@pytest.fixture(params=["centroid", "origin"])
def reference(request, restore_reference) -> str:
    _set_reference(request.param)
    return request.param


def _beam(sec: str, **kw) -> ada.Beam:
    return ada.Beam("bm", (0, 0, 0), (1.0, 0, 0), sec, up=(0, 0, 1), **kw)


def _shift(bm: ada.Beam) -> float:
    """Where the section's centroid sits against its profile origin, along ``up``."""
    return float(section_centroid_offset_local(bm.section)[2])


def _origin_z(bm: ada.Beam, reference: str) -> float:
    """Where the profile origin of a no-offset beam along +X with ``up`` +Z must be drawn."""
    return -_shift(bm) if reference == "centroid" else 0.0


def test_the_default_is_centroid(restore_reference):
    _set_reference(None)
    assert Config().geom_beam_no_offset_reference == "centroid"
    assert beam_no_offset_reference() == "centroid"


def test_the_env_var_sets_it(restore_reference):
    os.environ[ENV] = "Origin "
    Config().reload_config()
    assert beam_no_offset_reference() == "origin"


def test_an_unknown_value_is_a_clear_error(restore_reference):
    with pytest.raises(ConfigError, match="'neutral' is not one of 'centroid', 'origin'"):
        Config().update_config_globally("geom_beam_no_offset_reference", "neutral")


@pytest.mark.parametrize("sec", SECTIONS)
def test_the_solid_is_drawn_from_the_reference(sec, reference):
    from ada.visit.tessellate import BatchTessellator

    bm = _beam(sec)
    want = _origin_z(bm, reference)
    if bm.section.type in (BaseTypes.ANGULAR, BaseTypes.TPROFILE):
        assert abs(_shift(bm)) > 0.01  # the two references are not one point for this section

    frame = straight_beam_frame(bm)
    assert frame.origin[2] == pytest.approx(want, abs=1e-9)

    v = np.array([p[1] for p in build_section_profile(bm.section, True).outer_curve.points2d])
    ms = BatchTessellator().tessellate_geom(bm.solid_geom(), bm)
    z = np.asarray(ms.position, dtype=float).reshape(-1, 3)[:, 2]
    assert z.min() == pytest.approx(want + v.min(), abs=1e-6)
    assert z.max() == pytest.approx(want + v.max(), abs=1e-6)

    bb = bm.bbox()
    assert bb.p1[2] == pytest.approx(want + v.min(), abs=1e-4)
    assert bb.p2[2] == pytest.approx(want + v.max(), abs=1e-4)

    if reference == "origin" and bm.section.type == BaseTypes.ANGULAR:
        assert z.max() == pytest.approx(0.0, abs=1e-6)  # the web top on the node line
    if reference == "origin" and bm.section.type == BaseTypes.TPROFILE:
        assert z.min() + z.max() == pytest.approx(0.0, abs=1e-6)  # mid-height on the node line


@pytest.mark.parametrize("sec", SECTIONS)
def test_cog_and_eccentricity_follow_the_reference(sec, reference):
    bm = _beam(sec)
    # the centroid is the origin plus its shift
    centroid_z = _origin_z(bm, reference) + _shift(bm)

    cog = np.asarray(bm.offset_helper.get_cog(), dtype=float)
    assert np.allclose(cog, [0.5, 0.0, centroid_z], atol=1e-9)
    assert bm.offset_helper.get_effective_length() == pytest.approx(1.0)

    e1, e2 = bm.offset_helper.curve_offset_global()
    assert np.allclose(e1, [0.0, 0.0, centroid_z], atol=1e-9)
    assert np.allclose(e2, e1)
    local = bm.offset_helper.centroid_offset_local()
    assert (local is None) == (reference == "centroid")


@pytest.mark.parametrize("sec", SECTIONS)
def test_the_mesh_carries_the_centroid_shift_only_under_origin(sec, reference):
    bm = _beam(sec)
    fem = (ada.Part("p") / bm).to_fem_obj(0.25, bm_repr="line")
    lines = list(fem.elements.lines)
    assert lines
    shift = _shift(bm)
    if reference == "centroid" or shift == 0.0:
        assert all(el.eccentricity is None for el in lines)
        return
    for el in lines:
        for end in (el.eccentricity.end1, el.eccentricity.end2):
            assert np.allclose(end.ecc_vector, [0.0, 0.0, shift], atol=1e-9)


def _z_extent(bm: ada.Beam) -> tuple[float, float]:
    frame = straight_beam_frame(bm)
    v = np.array([p[1] for p in build_section_profile(bm.section, True).outer_curve.points2d])
    up = np.asarray(frame.up, dtype=float)
    z = frame.origin[2] + up[2] * v
    return float(z.min()), float(z.max())


@pytest.mark.parametrize("sec", ("HP220x10", "L100x10", "TG600x300x20x32", "IPE300"))
def test_a_genie_beam_with_no_offset_keeps_its_centroid_on_the_node_line(sec, restore_reference, tmp_path):
    """GeniE puts a beam with no curve offset on its centroid; read under "origin" it states that offset."""
    _set_reference("centroid")
    xml = tmp_path / "m.xml"
    (ada.Assembly("a") / (ada.Part("p") / _beam(sec))).to_genie_xml(xml)
    assert "constant_curve_offset" not in xml.read_text()  # no offset written: GeniE's own default

    for ref in ("centroid", "origin"):
        _set_reference(ref)
        back = list(ada.from_genie_xml(xml).get_all_physical_objects(by_type=ada.Beam))
        assert len(back) == 1
        assert np.asarray(back[0].offset_helper.get_cog(), dtype=float)[2] == pytest.approx(0.0, abs=1e-9), ref


@pytest.mark.parametrize("sec", ("HP220x10", "TG600x300x20x32", "IPE300"))
def test_a_genie_round_trip_keeps_the_beam_where_it_was(sec, reference, tmp_path):
    bm = _beam(sec)
    xml = tmp_path / "m.xml"
    (ada.Assembly("a") / (ada.Part("p") / bm)).to_genie_xml(xml)
    back = list(ada.from_genie_xml(xml).get_all_physical_objects(by_type=ada.Beam))
    assert len(back) == 1
    assert np.allclose(back[0].offset_helper.get_cog(), bm.offset_helper.get_cog(), atol=1e-6)
    assert _z_extent(back[0]) == pytest.approx(_z_extent(bm), abs=1e-6)


@pytest.mark.parametrize("sec", ("HP220x10", "TG600x300x20x32", "IPE300"))
def test_an_ifc_round_trip_keeps_the_solid_where_it_was(sec, reference, tmp_path):
    bm = _beam(sec)
    ifc = tmp_path / "m.ifc"
    (ada.Assembly("a") / (ada.Part("p") / bm)).to_ifc(ifc)
    back = list(ada.from_ifc(ifc).get_all_physical_objects(by_type=ada.Beam))
    assert len(back) == 1
    got = back[0]
    assert np.allclose(got.offset_helper.get_cog(), bm.offset_helper.get_cog(), atol=1e-6)
    lo, hi = _z_extent(bm)
    glo, ghi = _z_extent(got)
    assert (glo, ghi) == pytest.approx((lo, hi), abs=1e-6)


@pytest.mark.parametrize("sec", ("HP220x10", "TG600x300x20x32", "IPE300"))
def test_a_sesam_round_trip_keeps_the_beam_where_it_was(sec, reference, tmp_path):
    bm = _beam(sec)
    p = ada.Part("p") / bm
    a = ada.Assembly("a") / p
    p.fem = p.to_fem_obj(0.5, bm_repr="line")
    a.to_fem("m", fem_format="sesam", scratch_dir=tmp_path, overwrite=True)
    deck = (tmp_path / "m" / "mT1.FEM").read_text()

    geccen = [tuple(float(m.groupdict()[c]) for c in ("ex", "ey", "ez")) for m in cards.re_geccen.finditer(deck)]
    if reference == "origin" and _shift(bm) != 0.0:
        assert geccen and all(np.allclose(v, [0.0, 0.0, _shift(bm)], atol=1e-6) for v in geccen)
    else:
        assert not geccen

    b = ada.from_fem(tmp_path / "m" / "mT1.FEM", create_concept_objects=True)
    back = list(b.get_all_physical_objects(by_type=ada.Beam))
    assert back
    want = np.asarray(bm.offset_helper.get_cog(), dtype=float)
    for got in back:
        cog = np.asarray(got.offset_helper.get_cog(), dtype=float)
        # the elements split the beam along x; across it the centroid stays where it was
        assert cog[1:] == pytest.approx(want[1:], abs=1e-6)
