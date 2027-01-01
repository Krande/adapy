import dataclasses
import math
from dataclasses import dataclass
from typing import NamedTuple

from ada.api.curves import CurveOpen2d, CurvePoly2d
from ada.config import get_logger
from ada.core.utils import roundoff as rd
from ada.sections.categories import BaseTypes

from .concept import Section, SectionParts

logger = get_logger()


@dataclass
class SectionProfile:
    sec: Section
    is_solid: bool
    outer_curve: CurvePoly2d = None
    inner_curve: CurvePoly2d = None
    outer_curve_disconnected: list[CurveOpen2d] = None
    inner_curve_disconnected: list[CurveOpen2d] = None
    disconnected: bool = None
    shell_thickness_map: list[tuple[str, float]] = None


def build_section_profile(sec: Section, is_solid) -> SectionProfile:
    if sec.type in [BaseTypes.TUBULAR, BaseTypes.CIRCULAR, BaseTypes.GENERAL]:
        logger.info("Tubular profiles do not need curve representations")
        return SectionProfile(sec, is_solid)

    build_map = {
        BaseTypes.ANGULAR: angular,
        BaseTypes.IPROFILE: iprofiles,
        BaseTypes.TPROFILE: tprofiles,
        BaseTypes.BOX: box,
        BaseTypes.FLATBAR: flatbar,
        BaseTypes.CHANNEL: channel,
    }

    section_builder = build_map.get(sec.type, None)

    if section_builder is None and sec.poly_outer is None:
        raise ValueError("Currently geometry build is unsupported for profile type {ptype}".format(ptype=sec.type))

    if section_builder is not None:
        section_profile = section_builder(sec, is_solid)
    else:
        section_profile = SectionProfile(
            sec,
            outer_curve=sec.poly_outer,
            inner_curve=sec.poly_inner,
            is_solid=is_solid,
            disconnected=False,
        )

    return section_profile


build_props = dict(origin=(0, 0, 0), xdir=(1, 0, 0), normal=(0, 0, 1))


#: Every section value an outline builder reads. The outline cache is keyed on these VALUES (and the
#: units), never on the section object: sections parsed from one string share a GlobalId, and a unit
#: conversion scales a section's dimensions in place, so an object-keyed cache handed a model the
#: outline another model's (or the same section's unconverted) dimensions had built.
_OUTLINE_KEYS = ("type", "units", "h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "r_inner", "wt")

_OUTLINES: dict[tuple, SectionProfile] = {}


def _outline_key(builder, sec: Section, return_solid) -> tuple:
    return (builder.__name__, bool(return_solid), *(getattr(sec, k, None) for k in _OUTLINE_KEYS))


def _outline_cache(builder):
    """Cache an outline builder on the section's values. The cached profile is shared between the
    sections with those values and must not be mutated; each call gets it bound to its own section."""
    import functools

    @functools.wraps(builder)
    def cached(sec: Section, return_solid=False) -> SectionProfile:
        key = _outline_key(builder, sec, return_solid)
        prof = _OUTLINES.get(key)
        if prof is None:
            prof = _OUTLINES[key] = builder(sec, return_solid)
        return prof if prof.sec is sec else dataclasses.replace(prof, sec=sec)

    return cached


def clear_profile_caches() -> None:
    """Forget every cached outline (memory only: the cache is keyed on the section values, so a
    changed dimension never meets a stale outline)."""
    _OUTLINES.clear()


def build_disconnected(input_curve: list[tuple[tuple, tuple]]) -> list[CurveOpen2d]:
    return [CurveOpen2d(x, **build_props) for x in input_curve]


def build_joined(input_curve: list[tuple]) -> CurvePoly2d:
    return CurvePoly2d(input_curve, **build_props)


@_outline_cache
def angular(sec: Section, return_solid) -> SectionProfile:
    h = sec.h
    wbtn = sec.w_btn
    p1 = (0.0, 0.0)
    p2 = (0.0, -h)
    p3 = (wbtn, -h)

    outer_curve_disconnected = None
    outer_curve = None
    shell_thick_map = None

    if return_solid is False:
        disconnected = True
        outer_curve_disconnected = build_disconnected([(p1, p2), (p2, p3)])
        shell_thick_map = [(SectionParts.WEB, sec.t_w), (SectionParts.BTN_FLANGE, sec.t_fbtn)]
    else:
        disconnected = False
        tf = sec.t_fbtn
        tw = sec.t_w
        p4 = (wbtn, -h + tf)
        p5 = (tw, -h + tf)
        p6 = (tw, 0.0)
        (p5,) = _rounded(sec, p5)  # IfcLShapeProfileDef.FilletRadius
        outer_curve = build_joined([p1, p2, p3, p4, p5, p6])

    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        outer_curve_disconnected=outer_curve_disconnected,
        disconnected=disconnected,
        shell_thickness_map=shell_thick_map,
    )


#: Shortest segment `CurvePoly2d` will keep (its `_points_to_segments` default).
#: A feature smaller than this cannot survive into the curve at all, so a flange
#: thinner than it is not geometry — it is a placeholder for "no flange".
CURVE_SEGMENT_TOL = 1e-3


def _flange_is_absent(width, tw, thickness) -> bool:
    """Is an I-section's flange a placeholder rather than a flange?

    True only when it contributes nothing that could be built: no overhang
    beyond the web on either side, AND a thickness below the curve tolerance.
    A genuinely thin but wide flange keeps both tests from firing, so it is
    still drawn.
    """
    if width is None or tw is None or thickness is None:
        return False
    return (width - tw) / 2 <= CURVE_SEGMENT_TOL and thickness <= CURVE_SEGMENT_TOL


def drop_coincident(points, tol=1e-9):
    """Drop consecutive duplicate vertices from a closed outline.

    A zero-length edge is not something OCCT will build a face from: it fails
    the whole profile with ``StdFail_NotDone: BRep_API: command not done``, and
    since the profile is what a beam is swept from, one degenerate vertex pair
    costs the entire member rather than the millimetre it describes.

    This is reachable from real data. Sesam's ``GIORH`` card has no T variant,
    so a T-bar is written as an I-section whose top flange IS the web: flange
    width equal to the web thickness, flange thickness a near-zero sentinel. The
    two upper web/flange junctions then land exactly on the two top-flange
    corners, and the outline carries two zero-length edges.

    Points may be ``(x, y)`` or ``(x, y, fillet_radius)``; only the position
    decides coincidence, and the first of a coincident run is the one kept, so
    a fillet radius on the survivor is preserved.
    """
    kept = []
    for point in points:
        if kept and abs(point[0] - kept[-1][0]) <= tol and abs(point[1] - kept[-1][1]) <= tol:
            continue
        kept.append(point)
    # Closed outline: the last point may also coincide with the first.
    while len(kept) > 1 and abs(kept[-1][0] - kept[0][0]) <= tol and abs(kept[-1][1] - kept[0][1]) <= tol:
        kept.pop()
    return kept


def radii_fit(corners: list[tuple]) -> bool:
    """Whether each edge of a closed outline has room for the radii at its ends. ``corners``: ``(x, y)`` or
    ``(x, y, radius)``, all of them right angles."""
    radii = [c[2] if len(c) == 3 else 0.0 for c in corners]
    return min(radii) >= 0.0 and all(
        radii[i - 1] + radii[i] <= math.dist(corners[i - 1][:2], corners[i][:2]) * (1.0 + 1e-9)
        for i in range(len(corners))
    )


def drawn_fillet_radius(sec: Section) -> float | None:
    """The radius the corners between web and flange of an I, a T, a channel or an angle are drawn with: ``Section.r`` where
    the flanges and the web have room for it, else None, and the corners are sharp. The outline and the IFC writers
    both ask here, so that a file states the radius the solid has."""
    r = sec.r
    if not r or r < 0.0:
        return None
    if sec.type == BaseTypes.IPROFILE:
        w_btn, t_fbtn = _bottom_flange(sec)
        if _flange_is_absent(sec.w_top, sec.t_w, sec.t_ftop) or _flange_is_absent(w_btn, sec.t_w, t_fbtn):
            return None
        beside_web = (min(sec.w_top, w_btn) - sec.t_w) / 2
        along_web = (sec.h - sec.t_ftop - t_fbtn) / 2
    elif sec.type == BaseTypes.TPROFILE:
        beside_web, along_web = (sec.w_top - sec.t_w) / 2, sec.h - sec.t_ftop
    elif sec.type == BaseTypes.CHANNEL:
        w_top, t_ftop, w_btn, t_fbtn = flanges(sec)
        beside_web, along_web = min(w_top, w_btn) - sec.t_w, (sec.h - t_ftop - t_fbtn) / 2
    elif sec.type == BaseTypes.ANGULAR:
        beside_web, along_web = sec.w_btn - sec.t_w, sec.h - sec.t_fbtn
    else:
        return None
    return r if r <= min(beside_web, along_web) * (1.0 + 1e-9) else None


def _rounded(sec: Section, *corners: tuple) -> list[tuple]:
    """The corners between web and flange with the fillet radius of ``sec``, which ``CurvePoly2d`` draws as an arc."""
    r = drawn_fillet_radius(sec)
    if r is not None:
        return [(x, y, r) for x, y in corners]
    if sec.r:
        logger.warning(f"Section {sec.name!r}: its fillet radius {sec.r:g} does not fit, the corners are drawn sharp")
    return list(corners)


@_outline_cache
def iprofiles(sec: Section, return_solid) -> SectionProfile:
    h = sec.h
    wtop = sec.w_top
    wbtn, tfbtn = _bottom_flange(sec)

    outer_curve = None
    outer_curve_disconnected = None
    shell_thick_map = None
    if return_solid is False:
        disconnected = True
        c1 = (-wtop / 2, h / 2)
        c2 = (wtop / 2, h / 2)
        p3 = (0.0, h / 2)
        p4 = (0.0, -h / 2)
        c3 = (-wbtn / 2, -h / 2)
        c4 = (wbtn / 2, -h / 2)
        input_curve = [(c1, c2), (p3, p4), (c3, c4)]
        outer_curve_disconnected = build_disconnected(input_curve)
        shell_thick_map = [
            (SectionParts.TOP_FLANGE, sec.t_ftop),
            (SectionParts.WEB, sec.t_w),
            (SectionParts.BTN_FLANGE, tfbtn),
        ]
    else:
        disconnected = False
        tftop = sec.t_ftop
        tw = sec.t_w
        if _flange_is_absent(wtop, tw, tftop):
            # A T-bar stated as an I-section whose top flange is a placeholder
            # (width at the web thickness and thickness near zero) would leave
            # zero-length or sub-tolerance edges at the web/flange junctions.
            # Clamp it onto the web so the outline is a clean T.
            wtop = tw
            tftop = 0.0
        if _flange_is_absent(wbtn, tw, tfbtn):
            wbtn = tw
            tfbtn = 0.0
        c1 = (-wtop / 2, h / 2)
        c2 = (wtop / 2, h / 2)
        c3 = (-wbtn / 2, -h / 2)
        c4 = (wbtn / 2, -h / 2)
        p3 = (wtop / 2, h / 2 - tftop)
        p4 = (tw / 2, h / 2 - tftop)
        p5 = (tw / 2, -h / 2 + tfbtn)
        p6 = (wbtn / 2, -h / 2 + tfbtn)
        p7 = (-wbtn / 2, -h / 2 + tfbtn)
        p8 = (-tw / 2, -h / 2 + tfbtn)
        p9 = (-tw / 2, h / 2 - tftop)
        p10 = (-wtop / 2, h / 2 - tftop)
        # The four web/flange junctions, rounded when the section carries a fillet radius
        # (IfcIShapeProfileDef.FilletRadius, stored in ``r``).
        p4, p5, p8, p9 = _rounded(sec, p4, p5, p8, p9)
        input_curve = drop_coincident([c1, c2, p3, p4, p5, p6, c4, c3, p7, p8, p9, p10])
        outer_curve = build_joined(input_curve)

    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        outer_curve_disconnected=outer_curve_disconnected,
        disconnected=disconnected,
        shell_thickness_map=shell_thick_map,
    )


@_outline_cache
def tprofiles(sec: Section, return_solid) -> SectionProfile:
    h = sec.h
    wtop = sec.w_top

    # top flange
    c1 = (-wtop / 2, h / 2)
    c2 = (wtop / 2, h / 2)
    # web
    p3 = (0.0, h / 2)
    p4 = (0.0, -h / 2)

    outer_curve = None
    outer_curve_disconnected = None
    shell_thick_map = None
    if return_solid is False:
        disconnected = True
        input_curve = [(c1, c2), (p3, p4)]
        outer_curve_disconnected = build_disconnected(input_curve)
        shell_thick_map = [(SectionParts.TOP_FLANGE, sec.t_ftop), (SectionParts.WEB, sec.t_w)]
    else:
        disconnected = False
        tftop = sec.t_ftop
        tw = sec.t_w
        p3 = (wtop / 2, h / 2 - tftop)
        p4 = (tw / 2, h / 2 - tftop)
        p5 = (tw / 2, -h / 2)
        p8 = (-tw / 2, -h / 2)
        p9 = (-tw / 2, h / 2 - tftop)
        p10 = (-wtop / 2, h / 2 - tftop)
        p4, p9 = _rounded(sec, p4, p9)  # IfcTShapeProfileDef.FilletRadius
        input_curve = [c1, c2, p3, p4, p5, p8, p9, p10]
        outer_curve = build_joined(input_curve)

    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        outer_curve_disconnected=outer_curve_disconnected,
        disconnected=disconnected,
        shell_thickness_map=shell_thick_map,
    )


@_outline_cache
def box(sec: Section, return_solid) -> SectionProfile:
    h = sec.h
    wtop = sec.w_top
    wbtn = sec.w_btn

    p1 = (rd(-wtop / 2), rd(h / 2))
    p2 = (rd(wtop / 2), rd(h / 2))
    p3 = (rd(wbtn / 2), rd(-h / 2))
    p4 = (rd(-wbtn / 2), rd(-h / 2))

    inner_curve = None
    if return_solid is False:
        outer_curve = build_joined([p1, p2, p3, p4])
    else:
        # t_ftop, not t_fbtn. Read from the bottom, an asymmetric box came back
        # with its BOTTOM flange thickness on both faces -- invisible on every
        # RHS/SHS, where the wall is uniform, and wrong by the difference on a
        # welded box girder, whose flanges are separate plates: a 35 mm top over
        # a 25 mm bottom came out 25/25.
        tftop = sec.t_ftop
        tfbtn = sec.t_fbtn
        tw = sec.t_w
        p5 = (rd(-wtop / 2 + tw), rd(h / 2 - tftop))
        p6 = (rd(wtop / 2 - tw), rd(h / 2 - tftop))
        p7 = (rd(wbtn / 2 - tw), rd(-h / 2 + tfbtn))
        p8 = (rd(-wbtn / 2 + tw), rd(-h / 2 + tfbtn))

        # Rounded corners when the section carries a corner radius in ``r`` -- the outer one, as
        # IfcRectangleHollowProfileDef.OuterFilletRadius (and as ``r`` is the I-section's fillet
        # radius). The inner one is ``r_inner`` (InnerFilletRadius) where given -- a hot-finished
        # section (EN 10210) is 1.5 t outside, 1.0 t inside -- else the outer radius less the wall,
        # as on a cold-formed one (EN 10219). A radius that won't fit (>= half its outline) is
        # skipped, and an inner one that comes to nothing leaves the inside sharp.
        r = getattr(sec, "r", None)
        wall = max(tw, tftop, tfbtn)
        if r and 0 < r < min(wtop, wbtn, h) / 2:
            p1, p2, p3, p4 = ((x, y, r) for x, y in (p1, p2, p3, p4))
            r_inner = sec.r_inner if sec.r_inner is not None else r - wall
            if 0 < r_inner < min(wtop - 2 * tw, h - tftop - tfbtn) / 2:
                p5, p6, p7, p8 = ((x, y, r_inner) for x, y in (p5, p6, p7, p8))

        outer_curve = build_joined([p1, p2, p3, p4])
        inner_curve = build_joined([p5, p6, p7, p8])

    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        inner_curve=inner_curve,
        disconnected=False,
    )


@_outline_cache
def flatbar(sec: Section, return_solid=False) -> SectionProfile:
    if return_solid is False:
        outer_curve = build_disconnected([((0, sec.h / 2), (sec.w_top / 2, -sec.h / 2))])
        return SectionProfile(
            sec,
            return_solid,
            outer_curve_disconnected=outer_curve,
            disconnected=True,
        )

    input_curve = [
        (-sec.w_top / 2, sec.h / 2),
        (sec.w_top / 2, sec.h / 2),
        (sec.w_top / 2, -sec.h / 2),
        (-sec.w_top / 2, -sec.h / 2),
    ]
    outer_curve = build_joined(input_curve)
    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        disconnected=False,
    )


class Flanges(NamedTuple):
    w_top: float
    t_ftop: float
    w_btn: float
    t_fbtn: float


def flanges(sec: Section) -> Flanges:
    """The widths and thicknesses of both flanges of ``sec``. What is not stated of one is as of the other."""
    w_top, w_btn, t_ftop, t_fbtn = sec.w_top, sec.w_btn, sec.t_ftop, sec.t_fbtn
    return Flanges(
        w_top if w_top is not None else w_btn,
        t_ftop if t_ftop is not None else t_fbtn,
        w_btn if w_btn is not None else w_top,
        t_fbtn if t_fbtn is not None else t_ftop,
    )


def _bottom_flange(sec: Section) -> tuple[float, float]:
    return flanges(sec)[2:]


@_outline_cache
def channel(sec: Section, return_solid=False) -> SectionProfile:
    w_top, t_ftop, w_btn, t_fbtn = flanges(sec)
    # top flange outer
    p1 = (w_top, sec.h / 2)  # right corner
    # web
    p2 = (0, sec.h / 2)  # top of web
    p3 = (0, -sec.h / 2)  # bottom of web
    # bottom flange outer
    p4 = (w_btn, -sec.h / 2)  # right corner

    if return_solid is False:
        input_curve = [(p1, p2), (p2, p3), (p3, p4)]
        outer_curve = build_disconnected(input_curve)
        return SectionProfile(
            sec,
            return_solid,
            outer_curve_disconnected=outer_curve,
            disconnected=True,
        )

    # IfcUShapeProfileDef.FilletRadius
    inner = _rounded(sec, (sec.t_w, -sec.h / 2 + t_fbtn), (sec.t_w, sec.h / 2 - t_ftop))
    input_curve = [
        p1,
        p2,
        p3,
        p4,
        (w_btn, -sec.h / 2 + t_fbtn),
        *inner,
        (w_top, sec.h / 2 - t_ftop),
    ]
    outer_curve = build_joined(input_curve)
    return SectionProfile(
        sec,
        return_solid,
        outer_curve=outer_curve,
        disconnected=False,
    )
