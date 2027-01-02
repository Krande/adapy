"""The properties of a channel whose flanges differ, worked out by hand.

300 mm high, top flange 80 x 12, bottom flange 140 x 20, web 10 mm. In mm, from the back of the web and the bottom, each
part as its width, its height and the place of its centroid."""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.sections.categories import BaseTypes

PARTS = ((140, 20, 70, 10), (10, 268, 5, 154), (80, 12, 40, 294))

AREA = 2800 + 2680 + 960  # 6440
Y = (2800 * 70 + 2680 * 5 + 960 * 40) / AREA  # 38.478
Z = (2800 * 10 + 2680 * 154 + 960 * 294) / AREA  # 112.261, which is 37.739 below mid-height

#: The values of the same sums to seven digits
WANT = {
    "Ax": 6440e-6,
    "Cgy": 38.47826e-3,
    "Cgz": 112.26087e-3,
    "Iy": 8.180287e-5,
    "Iz": 1.089575e-5,
    "Iyz": -1.250504e-5,
    # 1.12 / 3 * (140 * 20^3 + 80 * 12^3 + 268 * 10^3)
    "Ix": 5.697963e-7,
    # what is above the centroid: 960 * (294 - Z) of the flange and 10 * (288 - Z)^2 / 2 of the web
    "Sy": (960 * (294 - Z) + 10 * (288 - Z) ** 2 / 2) * 1e-9,
    # what is beyond it towards the tips: t * (width - Y)^2 / 2 of both flanges
    "Sz": (20 * (140 - Y) ** 2 / 2 + 12 * (80 - Y) ** 2 / 2) * 1e-9,
}


def _channel(w_top=0.08, t_ftop=0.012, w_btn=0.14, t_fbtn=0.02, t_w=0.01, **kw) -> ada.Section:
    return ada.Section("C", "UNP", h=0.3, w_top=w_top, w_btn=w_btn, t_w=t_w, t_ftop=t_ftop, t_fbtn=t_fbtn, **kw)


def test_the_hand_sums_are_what_is_expected():
    a, b, c = (np.array([p[i] for p in PARTS], dtype=float) for i in (0, 1, 2))
    d, s = np.array([p[3] for p in PARTS], dtype=float), a * b
    assert (s.sum(), Y, Z) == pytest.approx((AREA, WANT["Cgy"] * 1e3, WANT["Cgz"] * 1e3), rel=1e-6)
    assert np.sum(s * (b**2 / 12 + (d - Z) ** 2)) * 1e-12 == pytest.approx(WANT["Iy"], rel=1e-6)
    assert np.sum(s * (a**2 / 12 + (c - Y) ** 2)) * 1e-12 == pytest.approx(WANT["Iz"], rel=1e-6)
    assert np.sum(s * (c - Y) * (d - Z)) * 1e-12 == pytest.approx(WANT["Iyz"], rel=1e-6)


@pytest.mark.parametrize("name", WANT)
def test_a_property_is_the_one_worked_out_by_hand(name):
    assert getattr(_channel().properties, name) == pytest.approx(WANT[name], rel=1e-6)


def test_the_shear_areas_follow_from_the_first_moments():
    p = _channel().properties
    assert p.Sharz == pytest.approx(WANT["Iy"] / WANT["Sy"] * 0.010, rel=1e-5)
    assert p.Shary == pytest.approx(WANT["Iz"] / WANT["Sz"] * (0.020 + 0.012), rel=1e-5)


def _shear_centre(bt=80.0, tt=12.0, bb=140.0, tb=20.0, tw=10.0, h=300.0) -> np.ndarray:
    """The shear centre from the corner of the centrelines of web and bottom flange: where the shear flow of a force has
    its resultant, by adding up the flow along the walls in small steps."""
    n, d = 20000, h - (tb + tt) / 2
    b1, b2 = bb - tw / 2, bt - tw / 2
    mid = (np.arange(n) + 0.5) / n
    walls = [  # from the tip of the bottom flange to that of the top one
        (b1 * (1 - mid), 0 * mid, (-1, 0), b1, tb),
        (0 * mid, d * mid, (0, 1), d, tw),
        (b2 * mid, 0 * mid + d, (1, 0), b2, tt),
    ]
    y, z = (np.concatenate([w[k] for w in walls]) for k in (0, 1))
    way = np.concatenate([np.tile(w[2], (n, 1)) for w in walls]).astype(float)
    ds, t = (np.repeat([w[k] for w in walls], n) for k in (3, 4))
    ds = ds / n
    da = ds * t
    yc, zc = (np.sum(v * da) / da.sum() for v in (y, z))
    yy, zz = y - yc, z - zc
    inertia = np.array([[np.sum(yy * yy * da), np.sum(yy * zz * da)], [np.sum(yy * zz * da), np.sum(zz * zz * da)]])
    moments = []
    for force in ((1, 0), (0, 1)):
        ky, kz = np.linalg.solve(inertia, force)
        step = (ky * yy + kz * zz) * da
        flow = -(np.cumsum(step) - step / 2) * ds
        np.testing.assert_allclose(np.sum(flow[:, None] * way, axis=0), force, atol=2e-3)
        moments.append(np.sum(flow * (y * way[:, 1] - z * way[:, 0])))
    # the moment of a force (Fy, Fz) at the shear centre about the corner is y * Fz - z * Fy
    return np.array([moments[1], -moments[0]])


def test_the_shear_centre_is_where_the_shear_flow_has_its_resultant():
    p = _channel().properties
    got = np.array([p.Shceny + p.Cgy - 0.005, p.Shcenz + p.Cgz - 0.010]) * 1e3
    np.testing.assert_allclose(got, _shear_centre(), atol=0.05)


def test_turned_upside_down_it_is_mirrored():
    p, q = _channel().properties, _channel(w_top=0.14, t_ftop=0.02, w_btn=0.08, t_fbtn=0.012).properties
    for name in ("Ax", "Ix", "Iy", "Iz", "Sy", "Sz", "Shary", "Sharz", "Cgy", "Shceny"):
        assert getattr(q, name) == pytest.approx(getattr(p, name), rel=1e-9), name
    for name in ("Iyz", "Shcenz"):
        assert getattr(q, name) == pytest.approx(-getattr(p, name), rel=1e-9), name
    assert q.Cgz == pytest.approx(0.3 - p.Cgz)


def test_two_equal_flanges_have_the_values_they_had():
    """UNP200x10 with sharp corners. The limit of two flanges that hardly differ is the same."""
    sec = ada.Section("U", from_str="UNP200x10")
    p = sec.properties
    want = dict(Ax=3.2295e-3, Iy=1.9270167e-5, Iz=1.7060945e-6, Iyz=0.0, Cgz=0.1, Shcenz=0.0)
    for name, value in want.items():
        assert getattr(p, name) == pytest.approx(value, rel=1e-6, abs=1e-15), name

    near = ada.Section(
        "N",
        "UNP",
        h=sec.h,
        w_top=sec.w_top,
        w_btn=sec.w_btn * (1 + 1e-9),
        t_w=sec.t_w,
        t_ftop=sec.t_ftop,
        t_fbtn=sec.t_fbtn,
    ).properties
    for name in ("Ax", "Ix", "Iy", "Iz", "Cgy", "Cgz", "Sy", "Sz", "Shary", "Sharz", "Shceny"):
        assert getattr(near, name) == pytest.approx(getattr(p, name), rel=1e-6), name


@pytest.mark.parametrize("r", [None, 0.012])
def test_the_centroid_of_the_outline_is_that_of_the_solid(r, pinned_backend):
    """With root fillets it is not that of the sharp corners."""
    from ada.sections.properties import channel_centroid

    sec = _channel(r=r)
    assert sec.type == BaseTypes.CHANNEL
    bm = ada.Beam("bm", (0, 0, 0), (1, 0, 0), sec, up=(0, 0, 1), e1=(0, 0, 0), e2=(0, 0, 0))
    ada.Assembly("a") / (ada.Part("p") / bm)
    centroid = np.ravel(pinned_backend.mass_props([bm.solid_occ()]).centroids)[1:]
    np.testing.assert_allclose(channel_centroid(sec), centroid, atol=1e-8)
    if r is None:
        np.testing.assert_allclose(centroid * 1e3, (Y, Z - 150), atol=1e-4)


WIDE, THICK = 0.08, 0.012
STATED = {
    "top": dict(w_top=WIDE, t_ftop=THICK),
    "bottom": dict(w_btn=WIDE, t_fbtn=THICK),
    "no width of the bottom": dict(w_top=WIDE, t_ftop=THICK, t_fbtn=THICK),
    "no thickness of the bottom": dict(w_top=WIDE, w_btn=WIDE, t_ftop=THICK),
    "the width of one and the thickness of the other": dict(w_top=WIDE, t_fbtn=THICK),
}


def _beam_of(stated) -> ada.Beam:
    bm = ada.Beam("bm", (0, 0, 0), (1, 0, 0), ada.Section("C", "UNP", h=0.2, t_w=0.01, **stated), up=(0, 0, 1))
    ada.Assembly("a") / (ada.Part("p") / bm)
    return bm


@pytest.mark.parametrize("stated", STATED)
def test_what_is_not_stated_of_one_flange_is_as_of_the_other(stated, pinned_backend):
    """In the properties, the centroid, the outline and the parametric profile of IFC."""
    from ada.cadit.ifc.plan.profiles import parametric_profile, profile_position
    from ada.sections.properties import channel_centroid

    bm = _beam_of(STATED[stated])
    full = ada.Section("F", "UNP", h=0.2, t_w=0.01, w_top=WIDE, w_btn=WIDE, t_ftop=THICK, t_fbtn=THICK)
    for name in ("Ax", "Ix", "Iy", "Iz", "Iyz", "Cgy", "Cgz", "Shary", "Sharz", "Shceny", "Sy", "Sz"):
        assert getattr(bm.section.properties, name) == getattr(full.properties, name), name
    assert channel_centroid(bm.section) == channel_centroid(full)
    assert parametric_profile(bm.section) == parametric_profile(full)
    assert profile_position(bm.section) == profile_position(full)
    volume = pinned_backend.mass_props([bm.solid_occ()]).volumes
    assert np.ravel(volume)[0] == pytest.approx(2 * WIDE * THICK + (0.2 - 2 * THICK) * 0.01, rel=1e-9)


@pytest.mark.parametrize("fem_format", ["abaqus", "sesam", "code_aster", "calculix", "usfos"])
@pytest.mark.parametrize("stated", STATED)
def test_a_deck_of_it_is_written(stated, fem_format, tmp_path):
    part = _beam_of(STATED[stated]).parent
    part.fem = part.to_fem_obj(5.0, "line")
    part.parent.to_fem("m", fem_format, scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    assert any((tmp_path / "m").iterdir())


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize("stated", STATED)
def test_ifc_has_both_flanges_of_it(stated, writer, tmp_path):
    ifcopenshell = pytest.importorskip("ifcopenshell")
    if writer == "native":
        from ada.cadit.ifc.native_caps import native_writes_typed

        if not native_writes_typed():
            pytest.skip("the installed adacpp has no complete IFC writer")
    _beam_of(STATED[stated]).parent.parent.to_ifc(tmp_path / "a.ifc", writer=writer)
    (profile,) = ifcopenshell.open(str(tmp_path / "a.ifc")).by_type("IfcUShapeProfileDef")
    assert (profile.FlangeWidth, profile.FlangeThickness) == pytest.approx((WIDE, THICK))
