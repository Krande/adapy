from __future__ import annotations

from typing import TYPE_CHECKING, Union

import numpy as np

from ada.config import get_logger

from .categories import SectionCat
from .concept import GeneralProperties

if TYPE_CHECKING:
    from ada.sections.concept import Section

logger = get_logger()


# List of documents the various formulas are based upon
#
#   * StructX.com (https://www.structx.com/geometric_properties.html)
#   * DNVGL. (2011). Appendix B Section properties & consistent units Table of Contentsec. I.
#   * W. Beitz, K.H. KÃ¼ttner: "Dubbel, Taschenbuch fÃ¼r den Maschinenbau" 17. Auflage (17th ed.)
#     Springer-Verlag 1990
#   * Arne Selberg: "StÃ¥lkonstruksjoner" Tapir 1972
#   * sec. Timoshenko: "Strength of Materials, Part I, Elementary Theory and Problems" Third Edition 1995 D.
#     Van Nostrand Company Inc.


def normalize_general_properties(sec: Section, p: GeneralProperties) -> GeneralProperties:
    if p is None:
        return p

    # Symmetric sections: centroid and shear center coincide
    if sec.type in {SectionCat.BASETYPES.TUBULAR, SectionCat.BASETYPES.CIRCULAR}:
        if p.Cy is None:
            p.Cy = 0.0
        if p.Cz is None:
            p.Cz = 0.0
        if p.Cgy is None:
            p.Cgy = 0.0
        if p.Cgz is None:
            p.Cgz = 0.0

    # Doubly and mono-symmetric sections
    elif sec.type in {
        SectionCat.BASETYPES.IPROFILE,
        SectionCat.BASETYPES.TPROFILE,
        SectionCat.BASETYPES.BOX,
        SectionCat.BASETYPES.FLATBAR,
    }:
        calc_p = calculate_general_properties(sec)
        if p.Cy is None:
            p.Cy = calc_p.Cy
        if p.Cz is None:
            p.Cz = calc_p.Cz
        if p.Cgy is None:
            p.Cgy = calc_p.Cgy
        if p.Cgz is None:
            p.Cgz = calc_p.Cgz

    # Unsymmetric sections
    elif sec.type in {SectionCat.BASETYPES.CHANNEL, SectionCat.BASETYPES.ANGULAR}:
        try:
            calc_p = calculate_general_properties(sec)
        except ValueError as e:
            # An "angle" with no second leg (calc_angular refuses it by name). The properties given
            # (a file's GBEAMG) stand; only the centroid and shear centre, which they lack, stay
            # unknown -- a reader must not lose the whole model to one section.
            from ada.fem.formats import conversion_report

            conversion_report.current().suspect(
                "section properties", "Section", sec.name, f"{e}; Cy/Cz/Cgy/Cgz left unset", type=sec.type
            )
            return p
        if p.Cy is None:
            p.Cy = calc_p.Cy
        if p.Cz is None:
            p.Cz = calc_p.Cz
        if p.Cgy is None:
            p.Cgy = calc_p.Cgy
        if p.Cgz is None:
            p.Cgz = calc_p.Cgz

    # Poly sections
    # elif sec.type in {SectionCat.BASETYPES.POLY}:
    #    #  todo testing hardcoded fix setting values to 0
    #    if p.Cy is None:
    #        p.Cy = 0.0
    #    if p.Cz is None:
    #        p.Cz = 0.0
    #    if p.Cgy is None:
    #        p.Cgy = 0.0
    #    if p.Cgz is None:
    #        p.Cgz = 0.0

    return p


def calculate_general_properties(
    section: Section, sfy: float = 1.0, sfz: float = 1.0
) -> Union[None, GeneralProperties]:
    """Calculations of cross section properties are based on different sources of information.

    ``sfy``/``sfz`` are the Sesam shear factors (89-7012, GIORH/GBOX/GPIPE/GLSEC/GCHAN/GBARM: the
    shear area calculated by the preprocessor is multiplied by SFY for SHARY, by SFZ for SHARZ,
    measured so in GeniE V8.13-02). The returned ``Shary``/``Sharz`` include them, and ``Sfy``/``Sfz``
    record them -- as a GBEAMG beside its profile card does."""
    bt = SectionCat.BASETYPES
    section_map = {
        bt.CIRCULAR: calc_circular,
        bt.IPROFILE: calc_isec,
        bt.BOX: calc_box,
        bt.TUBULAR: calc_tubular,
        bt.ANGULAR: calc_angular,
        bt.CHANNEL: calc_channel,
        bt.FLATBAR: calc_flatbar,
        bt.TPROFILE: calc_isec,
        bt.POLY: calc_poly,
    }

    if section.type == bt.GENERAL:
        logger.debug("Skipping re-calculating a general section as it makes no sense")
        return None

    calc_func = section_map.get(section.type, None)

    if calc_func is None:
        raise Warning(f'Section type "{section.type}" is not yet supported in the cross section parameter calculations')

    props = calc_func(section)
    if (sfy, sfz) != (1.0, 1.0):
        props.Shary *= sfy
        props.Sharz *= sfz
        props.Sfy, props.Sfz = sfy, sfz
    return props


def calc_box(sec: Section) -> GeneralProperties:
    """Calculate box cross section properties"""

    sfy = 1.0
    sfz = 1.0

    Ax = sec.w_btn * sec.t_fbtn + sec.w_top * sec.t_ftop + sec.t_w * (sec.h - (sec.t_fbtn + sec.t_ftop)) * 2

    by = sec.w_top
    tt = sec.t_ftop
    tb = sec.t_fbtn
    ty = sec.t_w
    hz = sec.h

    a = tb / 2
    b = (hz + tb - tt) / 2
    c = hz - tt / 2
    d = sec.h - sec.t_fbtn - sec.t_ftop
    e = by * tb
    f = by * tt
    g = ty * d

    area = e + f + 2 * g
    h = (e * a + f * c + 2 * b * g) / area
    ha = sec.h - (sec.t_fbtn + sec.t_ftop) / 2.0
    hb = sec.w_top - sec.t_w

    # Bredt, each wall at its own thickness: 4 Am^2 / (closed integral of ds / t), Am = ha hb
    Ix = 4 * (ha * hb) ** 2 / (hb / tb + hb / tt + 2 * ha / ty)
    Iy = (by * (tb**3 + tt**3) + 2 * ty * d**3) / 12 + e * (h - a) ** 2 + f * (c - h) ** 2 + 2 * g * (b - h) ** 2

    Iz = ((sec.t_fbtn + sec.t_ftop) * sec.w_top**3 + 2 * d * sec.t_w**3) / 12 + (g * hb**2) / 2
    Iyz = 0
    Wxmin = Ix * (hb + ha) / (ha * hb)
    Wymin = Iy / max(sec.h - h, h)
    Wzmin = 2 * Iz / sec.w_top
    Sy = e * (h - a) + ty * (h - tb) ** 2
    Sz = (sec.t_fbtn + sec.t_ftop) * sec.w_top**2 / 8 + g * hb / 2
    # y-shear is carried by the two flanges (the cut y = 0 crosses them), z-shear by the two webs
    Shary = (Iz / Sz) * (tb + tt) * sfy
    Sharz = (Iy / Sy) * 2 * ty * sfz
    Shceny = 0
    Shcenz = c - h - sec.t_fbtn * ha / (sec.t_fbtn + sec.t_ftop)
    Cy = sec.w_top / 2
    Cz = h
    Cgy = Cy
    Cgz = Cz
    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=sfy,
        Sfz=sfz,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def t_bottom_slot_area(h, w_top, t_ftop, t_w, w_btn, t_fbtn) -> tuple[float, float]:
    """``(area the bottom-flange slots of a T hold past its web, area of the T)``. Up to 1e-6 of the
    T's area the slots are a placeholder (GeniE's 0.001 mm flange, adapy's web-wide stub)."""
    return max(w_btn - t_w, 0.0) * t_fbtn, w_top * t_ftop + t_w * (h - t_ftop)


def _t_without_bottom_flange(sec: Section) -> tuple[float, float]:
    """A TPROFILE is a T: flange ``w_top`` x ``t_ftop`` on a web ``t_w`` running to the full height.

    adapy keeps a T in the I-section fields with a placeholder in the bottom-flange slots -- a stub
    as wide as the web (``string_to_section``, ``from_geometry``, the IFC reader), GeniE's
    paper-thin flange (the gxml reader), or nothing (``geom_beams``). A stub as wide as the web is
    the web, so the geometry never depended on it, but the I formulas count it as a second flange
    in SHARY (doubling it), in IX and in the shear centre. GeniE has no T section; its own T
    library (Libraries/tbar.xml) writes every T as an unsymmetrical I whose absent flange is
    0.001 mm thick and 0.001 mm wider than the web, and that is the T computed here: bottom width
    the web thickness, bottom thickness 0. Returns ``(bb, tb)``."""
    ty = sec.t_w
    if sec.w_btn is not None and sec.t_fbtn is not None:
        overhang, area = t_bottom_slot_area(sec.h, sec.w_top, sec.t_ftop, ty, sec.w_btn, sec.t_fbtn)
        if overhang > 1e-6 * area:
            logger.warning(
                f'Section "{sec.name}" is a TPROFILE whose bottom-flange slots ({sec.w_btn} x {sec.t_fbtn}) '
                f"reach {overhang:.4g} past the web; a T has no bottom flange, so its properties leave that "
                f"area out ({overhang / area:.2%} of the T). Use an I-profile for a section with two flanges."
            )
    return ty, 0.0


def _neutral_axis_in_a_flange(sec: Section, flange: str, z, z0, z1, sy, first_moment, sharz) -> None:
    """Say that SY/SHARZ follow GeniE rather than mechanics when the neutral axis lies in a flange.

    The thin-walled formulas GeniE writes (SY with the web reaching the neutral axis, SHARZ =
    IY TY / SY through the web) assume the axis cuts the web. When it cuts a flange GeniE keeps
    them (measured, V8.13-02), and so does adapy, since that is what Sestra receives from a GeniE
    model; but SY is then not the first moment at the axis and SHARZ is not a shear area of the
    section (a T 100 high with a 300 x 50 flange on a 5 mm web: SHARZ 1.378e-3, energy-consistent
    8.2e-3 from sectionproperties). Filed as an approximation in the conversion report (and logged) with both values."""
    from ada.fem.formats import conversion_report

    conversion_report.current().approximated(
        "section properties",
        "Section",
        sec.name,
        f"the neutral axis lies in the {flange}, outside the thin-walled shear formulas: Sy and Sharz "
        "are GeniE's (the web taken as reaching the axis), not the first moment and shear area there",
        neutral_axis=z,
        flange_from=z0,
        flange_to=z1,
        Sy=sy,
        first_moment_at_axis=first_moment,
        Sharz=sharz,
    )


def calc_isec(sec: Section) -> GeneralProperties:
    """Calculate I/H cross section properties"""

    sfy = 1.0
    sfz = 1.0
    hz = sec.h
    bt = sec.w_top
    tt = sec.t_ftop
    ty = sec.t_w
    # Default the bottom flange dims to the top values when the
    # section was declared without an asymmetric profile (IFC
    # imports of symmetric I-sections leave ``w_btn`` /
    # ``t_fbtn`` ``None``). Falling back to the top values
    # produces the right answer for the symmetric case and
    # avoids a ``TypeError: NoneType + float`` that previously
    # aborted the whole solid_geom path.
    bb = sec.w_btn if sec.w_btn is not None else bt
    tb = sec.t_fbtn if sec.t_fbtn is not None else tt
    if sec.type == SectionCat.BASETYPES.TPROFILE:
        bb, tb = _t_without_bottom_flange(sec)

    Ax = bt * tt + ty * (hz - (tb + tt)) + bb * tb
    hw = hz - tt - tb
    a = tb + hw + tt / 2
    b = tb + hw / 2
    c = tb / 2

    z = (bt * tt * a + hw * ty * b + bb * tb * c) / Ax

    tra = (bt * tt**3) / 12 + bt * tt * (hz - tt / 2 - z) ** 2
    trb = (ty * hw**3) / 12 + ty * hw * (tb + hw / 2 - z) ** 2
    trc = (bb * tb**3) / 12 + bb * tb * (tb / 2 - z) ** 2

    if tt == ty and tt == tb:
        Ix = (tt**3) * (hw + bt + bb - 1.2 * tt) / 3
        Wxmin = Ix / tt
    else:
        Ix = 1.3 * (bt * tt**3 + hw * ty**3 + bb * tb**3) / 3
        Wxmin = Ix / max(tt, ty, tb)

    Iy = tra + trb + trc
    Iz = (tb * bb**3 + hw * ty**3 + tt * bt**3) / 12
    Iyz = 0
    Wymin = Iy / max(hz - z, z)
    Wzmin = 2 * Iz / max(bb, bt)

    # Static moments and shear areas I t / S (t: the web for z, the two flanges for y) as GeniE
    # writes them to GBEAMG. Sy is the first moment about the neutral axis of the top flange and
    # of the web from the neutral axis up, the web taken as reaching the neutral axis even when
    # that lies in a flange (measured, GeniE V8.13-02: a T with the axis in its flange).
    Sy = bt * tt * (hz - tt / 2 - z) + ty * (hz - tt - z) ** 2 / 2
    Sz = (tt * bt**2 + tb * bb**2 + hw * ty**2) / 8
    Shary = (Iz / Sz) * (tb + tt) * sfy
    Sharz = (Iy / Sy) * ty * sfz
    if z > hz - tt:
        _neutral_axis_in_a_flange(sec, "top flange", z, hz - tt, hz, Sy, bt * (hz - z) ** 2 / 2, Sharz)
    elif z < tb:
        _neutral_axis_in_a_flange(sec, "bottom flange", z, 0.0, tb, Sy, bb * z**2 / 2, Sharz)
    Shceny = 0
    Shcenz = ((hz - tt / 2) * tt * bt**3 + (tb**2) * (bb**3) / 2) / (tt * bt**3 + tb * bb**3) - z
    Cy = bb / 2
    Cz = z

    Cgy = Cy
    Cgz = Cz

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=1,
        Sfz=1,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def calc_angular(sec: Section) -> GeneralProperties:
    """Calculate L cross section properties"""

    # rectangle A properties (web)
    a_w = sec.t_w
    a_h = sec.h - sec.t_fbtn
    a_dy = a_w / 2
    a_dz = sec.t_fbtn + a_h / 2
    a_area = a_w * a_h

    # rectangle B properties (flange)
    b_w = sec.w_btn
    b_h = sec.t_fbtn
    b_dy = b_w / 2
    b_dz = b_h / 2
    b_area = b_h * b_w

    # Find centroid
    c_y = (a_area * a_dy + b_area * b_dy) / (a_area + b_area)
    c_z = (a_area * a_dz + b_area * b_dz) / (a_area + b_area)

    # c_z_opp = sec.h - c_z

    a_dcy = a_dy - c_y
    b_dcy = b_dy - c_y

    a_dcz = a_dz - c_z
    b_dcz = b_dz - c_z

    # Iz_a + A_a*dcy_a**2

    Iz_a = (1 / 12) * a_h * a_w**3 + a_area * a_dcy**2
    Iz_b = (1 / 12) * b_h * b_w**3 + b_area * b_dcy**2
    Iz = Iz_a + Iz_b

    Iy_a = (1 / 12) * a_w * a_h**3 + a_area * a_dcz**2
    Iy_b = (1 / 12) * b_w * b_h**3 + b_area * b_dcz**2
    Iy = Iy_a + Iy_b

    posweb = False

    r = 0

    hz = sec.h
    ty = sec.t_w
    tz = sec.t_fbtn
    by = sec.w_btn
    if hz <= tz or by <= ty:
        # Roark's formula divides by the shorter leg's free length; with none the section is a
        # rectangle, not an angle, and the numbers would be the formula's, not the section's.
        raise ValueError(
            f'Section "{sec.name}" is not an angle: h {hz} must exceed the flange thickness {tz} and the '
            f'flange width {by} the web thickness {ty} (angle strings are "L<h>x<t>" and "L<h>x<b>x<t>")'
        )

    sfy = 1.0
    sfz = 1.0
    hw = hz - tz
    b = tz + hw / 2.0  # height of the web's centroid (was tz - hw / 2, which put z below the heel)
    c = tz / 2.0
    piqrt = np.arctan(1.0)
    Ax = ty * hw + by * tz + (1 - piqrt) * r**2
    y = (hw * ty**2 + tz * by**2) / (2 * Ax)
    z = (hw * b * ty + tz * by * c) / Ax
    d = 6 * r + 2 * (ty + tz - np.sqrt(4 * r * (2 * r + ty + tz) + 2 * ty * tz))
    e = hw + tz - z
    f = hw - e
    ri = y - ty
    rj = by - y
    rk = ri + 0.5 * ty
    rl = z - c

    # Roark's torsion constant of an L-section, as GeniE writes it: the thicker leg (length la,
    # thickness ta) runs through the corner, the other (lc, tc) ends at it, plus the corner term
    # alpha d^4 with d the diameter of the circle inscribed in the corner
    if tz >= ty:
        la, ta, lc, tc = by, tz, hz - tz, ty
    else:
        la, ta, lc, tc = hz, ty, by - ty, tz
    k1 = la * ta**3 * (1 / 3 - 0.21 * (ta / la) * (1 - ta**4 / (12 * la**4)))
    k2 = lc * tc**3 * (1 / 3 - 0.105 * (tc / lc) * (1 - tc**4 / (192 * lc**4)))
    Ix = k1 + k2 + (tc / ta) * (0.07 + 0.076 * r / ta) * d**4
    Iyz = (rl * tz / 2) * (y**2 - rj**2) - (rk * ty / 2) * (e**2 - f**2)

    Wxmin = Ix / d
    Wymin = Iy / max(z, hz - z)
    Wzmin = Iz / max(y, rj)
    # Static moments and shear areas as GeniE writes them to GBEAMG: Sy is the web above the
    # neutral axis (the web taken as reaching the axis even when that lies in the flange), and
    # z-shear is carried by the web, y-shear by the flange. ``z`` above is not the centroid
    # (``b`` has the wrong sign); ``c_z`` is.
    Sy = ty * (hz - c_z) ** 2 / 2
    Sz = (tz * rj**2) / 2
    Shary = (Iz * tz / Sz) * sfy
    Sharz = (Iy * ty / Sy) * sfz
    if c_z < tz:
        _neutral_axis_in_a_flange(sec, "flange", c_z, 0.0, tz, Sy, by * c_z**2 / 2, Sharz)

    if posweb:
        Iyz = -Iyz
        Shceny = rk
        Cy = by - y
    else:
        Shceny = -rk
        Cy = y
    Shcenz = -rl
    Cz = z

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=1,
        Sfz=1,
        Cy=Cy,  # shear center not centroid!
        Cz=Cz,  # shear center not centroid!
        Cgy=c_y,
        Cgz=c_z,
        parent=sec,
    )


def calc_tubular(sec: Section) -> GeneralProperties:
    """Calculate Tubular cross section properties"""
    t = sec.wt
    sfy = 1.0
    sfz = 1.0

    dy = sec.r * 2
    di = dy - 2 * t
    Ax = np.pi * sec.r**2 - np.pi * (sec.r - t) ** 2
    Ix = 0.5 * np.pi * ((dy / 2) ** 4 - (di / 2) ** 4)
    Iy = Ix / 2
    Iz = Iy
    Iyz = 0
    Wxmin = 2 * Ix / dy
    Wymin = 2 * Iy / dy
    Wzmin = 2 * Iz / dy
    Sy = (dy**3 - di**3) / 12
    Sz = Sy
    Shary = (2 * Iz * t / Sy) * sfy
    Sharz = (2 * Iy * t / Sz) * sfz
    Shceny = 0
    Shcenz = 0
    Cy = 0.0
    Cz = 0.0

    Cgy = 0.0
    Cgz = 0.0

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=1,
        Sfz=1,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def calc_circular(sec: Section) -> GeneralProperties:
    Sfy = 1.0
    Sfz = 1.0
    Iyz = 0.0

    Ax = np.pi * sec.r**2
    Iy = (np.pi * sec.r**4) / 4
    Iz = Iy
    Ix = 0.5 * np.pi * sec.r**4
    Wymin = 0.25 * np.pi * sec.r**3
    Wzmin = Wymin

    Wxmin = Ix / sec.r

    # The tubular formulas with the wall reaching the centre (t = r), as GeniE writes a solid
    # round: Sy = 2 r^3 / 3, Shary = Iz 2r / Sy = 3/4 pi r^2.
    t = sec.r
    dy = sec.r * 2
    Sy = dy**3 / 12
    Sz = Sy
    Shary = (2 * Iz * t / Sy) * Sfy
    Sharz = (2 * Iy * t / Sz) * Sfz
    Shceny = 0
    Shcenz = 0
    Cy = 0.0
    Cz = 0.0
    Cgy = Cy
    Cgz = Cz

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=Sfy,
        Sfz=Sfz,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def calc_flatbar(sec: Section) -> GeneralProperties:
    """Flatbar (not supporting unsymmetric profile)"""
    w = sec.w_btn
    hz = sec.h

    a = 0.0
    h = hz * w / (2 * w)
    b = w / 2
    d = 0

    Sfy = 1.0
    Sfz = 1.0

    Ax = w * hz
    Iy = w * hz**3 / 12
    Iz = hz * w**3 / 12

    # Rectangle b x t (b >= t), n = b / t: J = (1 - 0.63/n + 0.052/n^5)/3 b t^3 and the torsional
    # modulus J / (1 - 0.63/(1 + n^3)) / t, as GeniE writes them (square: 0.141 a^4, 0.208 a^3)
    bm = w
    Wymin = Iy / max(h, d)
    Wzmin = 2 * Iz / max(w, w)
    Iyz = 0.0
    if hz == bm:
        ca = 0.141
        cb = 0.208
        Ix = ca * hz**4
        Wxmin = cb * hz**3
    elif hz < bm:
        cn = bm / hz
        ca = (1 - 0.63 / cn + 0.052 / cn**5) / 3
        cb = ca / (1 - 0.63 / (1 + cn**3))
        Ix = ca * bm * hz**3
        Wxmin = cb * bm * hz**2
    else:
        cn = hz / bm
        ca = (1 - 0.63 / cn + 0.052 / cn**5) / 3
        cb = ca / (1 - 0.63 / (1 + cn**3))
        Ix = ca * hz * bm**3
        Wxmin = cb * hz * bm**2

    Sy = (w * h**2) / 2 + (b - w / 2) * (h**2) / 3
    Sz = hz * ((w**2) / 8 + a * (w / 4 + a / 6))

    Shary = Iz * hz * Sfy / Sz
    Sharz = 2 * Iy * b * Sfz / Sy

    Shceny = 0.0
    Shcenz = 0.0
    Cy = w / 2
    Cz = hz

    Cgy = Cy
    Cgz = Cz

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=Sfy,
        Sfz=Sfz,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def _channel_parts(sec: Section) -> list[tuple[float, float, float, float]]:
    """The bottom flange, the web between the flanges and the top flange of a channel as ``(y1, y2, z1, z2)``, from the
    back of its web and the bottom."""
    from .profiles import flanges

    h, tw = sec.h, sec.t_w
    b_top, t_top, b_btn, t_btn = flanges(sec)
    if None in (h, tw, b_top, t_top):
        raise ValueError(f"Section '{sec.name}': a channel needs its height, its web and a flange")
    return [(0.0, b_btn, 0.0, t_btn), (0.0, tw, t_btn, h - t_top), (0.0, b_top, h - t_top, h)]


#: :func:`channel_centroid` by what it depends on: it is asked for several times for every beam of a model
_CHANNEL_CENTROIDS: dict[tuple, tuple[float, float]] = {}


def channel_centroid(sec: Section) -> tuple[float, float]:
    """The centroid of the outline a channel is drawn with, from the origin of that: the back of its web, at
    mid-height. Sideways towards the flanges, and up.

    The fillets between web and flanges count where they are drawn. ``GeneralProperties.Cgy``/``Cgz`` are those of the
    channel with sharp corners, as all its properties are."""
    key = (sec.h, sec.t_w, sec.w_top, sec.w_btn, sec.t_ftop, sec.t_fbtn, sec.r)
    found = _CHANNEL_CENTROIDS.get(key)
    if found is None:
        found = _centroid_of_channel(sec)
        if len(_CHANNEL_CENTROIDS) >= 1024:
            _CHANNEL_CENTROIDS.clear()
        _CHANNEL_CENTROIDS[key] = found
    return found


def _centroid_of_channel(sec: Section) -> tuple[float, float]:
    from .profiles import drawn_fillet_radius, flanges

    parts = _channel_parts(sec)
    patches = [((y2 - y1) * (z2 - z1), (y1 + y2) / 2, (z1 + z2) / 2) for y1, y2, z1, z2 in parts]
    r = drawn_fillet_radius(sec)
    if r is not None:
        # The square of side r less its quarter circle, and how far its centroid is from the corner
        area, off = (1 - np.pi / 4) * r**2, r * (10 - 3 * np.pi) / (3 * (4 - np.pi))
        _, tw, z_btn, z_top = parts[1]
        patches += [(area, tw + off, z_btn + off), (area, tw + off, z_top - off)]
    total = sum(a for a, _, _ in patches)
    y = sum(a * y for a, y, _ in patches) / total
    z = sum(a * z for a, _, z in patches) / total
    w_top, t_ftop, w_btn, t_fbtn = flanges(sec)
    if w_top == w_btn and t_ftop == t_fbtn:
        return float(y), 0.0
    return float(y), float(z - sec.h / 2)


def _calc_channel_unequal(sec: Section) -> GeneralProperties:
    """A channel whose flanges differ, with sharp corners. The torsion constant, the shear areas and the shear centre are
    by the formulas of :func:`calc_channel`, stated for two flanges: the shear centre is that of the walls' centrelines.
    """
    from .profiles import flanges

    parts = _channel_parts(sec)
    bt, tt, bb, tb = flanges(sec)
    h, tw = sec.h, sec.t_w
    a = h - tt - tb

    areas = [bb * tb, a * tw, bt * tt]
    ys = [bb / 2, tw / 2, bt / 2]
    zs = [tb / 2, tb + a / 2, h - tt / 2]
    Ax = sum(areas)
    y = sum(s * c for s, c in zip(areas, ys)) / Ax
    z = sum(s * c for s, c in zip(areas, zs)) / Ax
    Iy = sum(s * (d**2 / 12 + (c - z) ** 2) for s, d, c in zip(areas, (tb, a, tt), zs))
    Iz = sum(s * (d**2 / 12 + (c - y) ** 2) for s, d, c in zip(areas, (bb, tw, bt), ys))
    Iyz = sum(s * (c - y) * (d - z) for s, c, d in zip(areas, ys, zs))

    if tt == tb == tw:
        Ix = tw**3 * (bb + bt + a - 2.6 * tw) / 3
    else:
        Ix = 1.12 * (bb * tb**3 + bt * tt**3 + a * tw**3) / 3

    # The first moment of what is above the centroid, and of what is beyond it towards the tips of the flanges
    Sy = Sz = 0.0
    for y1, y2, z1, z2 in parts:
        above, beyond = max(z1, z), max(y1, y)
        Sy += (y2 - y1) * (z2 - above) * ((z2 + above) / 2 - z) if z2 > above else 0.0
        Sz += (z2 - z1) * (y2 - beyond) * ((y2 + beyond) / 2 - y) if y2 > beyond else 0.0
    cut = (tb if bb > y else 0.0) + (tt if bt > y else 0.0)

    # The shear centre, from the corner of the centrelines of the web and the bottom flange: the pole whose sectorial
    # coordinate has no moment about either axis. About that corner it is zero but for -d * y on the top flange.
    b1, b2, d = bb - tw / 2, bt - tw / 2, h - (tb + tt) / 2
    lines = [(b1 * tb, b1 / 2, 0.0), (d * tw, 0.0, d / 2), (b2 * tt, b2 / 2, d)]
    total = sum(s for s, _, _ in lines)
    yc, zc = (sum(s * c[k] for s, *c in lines) / total for k in (0, 1))
    i_yy = tb * b1**3 / 3 + tt * b2**3 / 3 - total * yc**2
    i_zz = tw * d**3 / 3 + b2 * tt * d**2 - total * zc**2
    i_yz = b2 * tt * b2 / 2 * d - total * yc * zc
    w_y = -d * tt * (b2**3 / 3 - yc * b2**2 / 2)
    w_z = -d * tt * (d - zc) * b2**2 / 2
    det = i_yy * i_zz - i_yz**2
    dy = (i_yy * w_z - i_yz * w_y) / det
    dz = (i_yz * w_z - i_zz * w_y) / det

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Ix / max(tt, tb, tw),
        Wymin=Iy / max(z, h - z),
        Wzmin=Iz / max(y, max(bb, bt) - y),
        Shary=(Iz / Sz) * cut,
        Sharz=(Iy / Sy) * tw,
        Shceny=tw / 2 + dy - y,
        Shcenz=tb / 2 + dz - z,
        Sy=Sy,
        Sz=Sz,
        Sfy=1.0,
        Sfz=1.0,
        Cy=max(bb, bt) - y,
        Cz=z,
        Cgy=y,
        Cgz=z,
        parent=sec,
    )


def calc_channel(sec: Section) -> GeneralProperties:
    """Calculate section properties of a channel profile"""
    from .profiles import flanges

    w_top, t_ftop, by, tz = flanges(sec)
    if w_top != by or t_ftop != tz:
        return _calc_channel_unequal(sec)
    posweb = False
    hz = sec.h
    ty = sec.t_w
    sfy = 1.0
    sfz = 1.0

    a = hz - 2 * tz
    Ax = 2 * by * tz + a * ty
    y = (2 * tz * by**2 + a * ty**2) / (2 * Ax)
    Iy = (ty * a**3) / 12 + 2 * ((by * tz**3) / 12 + by * tz * ((a + tz) / 2) ** 2)

    if tz == ty:
        Ix = ty**3 * (2 * by + a - 2.6 * ty) / 3
        Wxmin = Ix / ty
    else:
        Ix = 1.12 * (2 * by * tz**3 + a * ty**3) / 3
        Wxmin = Ix / max(tz, ty)

    Iz = 2 * ((tz * by**3) / 12 + tz * by * (by / 2 - y) ** 2) + (a * ty**3) / 12 + a * ty * (y - ty / 2) ** 2
    Iyz = 0
    Wymin = 2 * Iy / hz
    Wzmin = Iz / max(by - y, y)
    Sy = by * tz * (tz + a) / 2 + (ty * a**2) / 8
    Sz = tz * (by - y) ** 2

    Shary = (Iz / Sz) * (2 * tz) * sfy
    Sharz = (Iy / Sy) * ty * sfz

    if tz == ty:
        # web centreline to shear centre, b'^2 h'^2 tf / (4 Iy)
        q = ((by - ty / 2) ** 2) * ((hz - tz) ** 2) * tz / (4 * Iy)
    else:
        q = ((by - ty / 2) ** 2) * tz / (2 * (by - ty / 2) * tz + (hz - tz) * ty / 3)

    if posweb:
        Shceny = y - ty / 2 + q
        Cy = by
    else:
        Shceny = -(y - ty / 2 + q)
        Cy = by - y

    Cz = hz / 2
    Shcenz = 0

    # --- geometric centroid (from outer corner y=0 at web outside, z=0 at bottom) ---
    a = hz - 2 * tz

    A_web = ty * a
    y_web = ty / 2.0

    A_fl = by * tz
    y_fl = by / 2.0

    A_tot = A_web + 2.0 * A_fl

    Cgy = (A_web * y_web + 2.0 * A_fl * y_fl) / A_tot
    Cgz = hz / 2.0

    return GeneralProperties(
        Ax=Ax,
        Ix=Ix,
        Iy=Iy,
        Iz=Iz,
        Iyz=Iyz,
        Wxmin=Wxmin,
        Wymin=Wymin,
        Wzmin=Wzmin,
        Shary=Shary,
        Sharz=Sharz,
        Shceny=Shceny,
        Shcenz=Shcenz,
        Sy=Sy,
        Sz=Sz,
        Sfy=sfy,
        Sfz=sfz,
        Cy=Cy,
        Cz=Cz,
        Cgy=Cgy,
        Cgz=Cgz,
        parent=sec,
    )


def calc_poly(sec: Section) -> GeneralProperties:
    # todo implement
    logger.warning(
        f"Section properties not implemented for POLY section types, all section properties set to 0. Triggered by section: {sec.name}"
    )
    return GeneralProperties(
        Ax=0,
        Ix=0,
        Iy=0,
        Iz=0,
        Iyz=0,
        Wxmin=0,
        Wymin=0,
        Wzmin=0,
        Shary=0,
        Sharz=0,
        Shceny=0,
        Shcenz=0,
        Sy=0,
        Sz=0,
        Sfy=0,
        Sfz=0,
        Cy=0,
        Cz=0,
        Cgy=0,
        Cgz=0,
        parent=sec,
    )
