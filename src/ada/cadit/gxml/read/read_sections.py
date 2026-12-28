import math

from ada import Part, Section
from ada.api.containers import Sections
from ada.sections import GeneralProperties

#: Where GeniE defines its sections: the property table. A workspace that has been meshed also
#: holds ``<section section_ref="IB" id="1"/>`` under
#: ``analysis/activities/create_mesh/mirror_model/sections``, the mesh activity's record of which
#: sections it used. That element defines nothing and has no ``name``, so sweeping ``.//section``
#: picked it up and ``from_gnx`` failed with ``KeyError: 'name'`` on every meshed workspace.
SECTIONS_PATH = "./model/structure_domain/properties/sections/section"


def get_sections(xml_root, parent: Part) -> Sections:
    all_secs = xml_root.findall(SECTIONS_PATH)
    sections = [interpret_section_props(sec_el.attrib["name"], sec_el[0], parent) for sec_el in all_secs]
    return Sections(sections, parent=parent)


def interpret_section_props(name, sec_prop, parent: Part) -> Section:
    sec_map = dict(
        box_section=box_sec,
        i_section=isec,
        l_section=angular,
        unsymmetrical_i_section=unsymm_isec,  # Note identifies Genie unsymmetrical_i_section and create TPROFILE in ada, since Tprofile does not exist in Genie!
        pipe_section=pipe_section,
        channel_section=channel_section,
        bar_section=bar_section,
        general_section=general_section,
        cone_section=cone_section,
        pgb_section=pgb_section,
    )
    sec_interpreter = sec_map.get(sec_prop.tag, None)

    if sec_interpreter is None:
        raise ValueError(f"Missing property {sec_prop.tag}")

    section = sec_interpreter(name, sec_prop)
    section.parent = parent
    _apply_shear_factors(section, sec_prop)

    return section


def _apply_shear_factors(section: Section, sec_prop) -> None:
    """A parametric section's ``sfy``/``sfz`` (Sesam's SFY/SFZ: SHARY = calculated x SFY) go onto its
    properties, which GeniE computes with them. A general section carries them itself."""
    if section.type == Section.TYPES.GENERAL:
        return
    sfy, sfz = (float(sec_prop.attrib.get(k, 1.0)) for k in ("sfy", "sfz"))
    if (sfy, sfz) == (1.0, 1.0):
        return
    from ada.sections.properties import calculate_general_properties

    try:
        section._genprops = calculate_general_properties(section, sfy=sfy, sfz=sfz)
    except ValueError:  # not calculable (an angle without a second leg): refused by name when asked
        return
    section._genprops_normalized = False


def box_sec(name, sec_prop) -> Section:
    return Section(
        name=name,
        sec_type=Section.TYPES.BOX,
        sec_str=name,
        h=float(sec_prop.attrib["h"]),
        w_top=float(sec_prop.attrib["b"]),
        w_btn=float(sec_prop.attrib["b"]),
        t_w=float(sec_prop.attrib["tw"]),
        t_ftop=float(sec_prop.attrib["tftop"]),
        t_fbtn=float(sec_prop.attrib["tfbot"]),
    )


def angular(name, sec_prop) -> Section:
    """Genie ``l_section`` -> adapy ANGULAR (bulb flats and equal-leg angles alike).

    ``b``/``tf`` are mirrored onto *both* flange slots, the way ``isec``, ``box_sec``,
    ``channel_section`` and ``bar_section`` already mirror their single written
    width/thickness. Leaving ``w_top``/``t_ftop`` unset silently dropped them from every HP
    profile on the way back in: ``HP200x10`` is built by ``profile_db_collect`` with
    ``w_top == w_btn == 0.038`` and ``t_ftop == t_fbtn == 0.0224``, and read back as
    ``w_top=None, t_ftop=None``. Geometry never noticed -- ``calc_angular`` and
    ``sections.profiles.angular`` read only ``h``, ``w_btn``, ``t_w``, ``t_fbtn``, so every
    ``GeneralProperties`` value was already exact -- but ``unique_props()`` differed, and that
    is the only section comparison that survives a file boundary (``Section.__eq__`` is guid
    identity).

    ``l_section`` is what Genie itself writes for an HP, not an adapy invention: the
    GeniE V8.4-06 export in ``files/fem_files/sesam/xml_all_basic_props.xml`` carries
    ``<section name="HP140x8"><l_section h="0.14" b="0.019" tw="0.008" tf="0.0123" .../>``.
    Those four attributes are all the element has and all an ANGULAR shape needs, so the
    mirror here -- rather than a new attribute on the writer, which Genie would not read --
    is where the information belongs.
    """
    b = float(sec_prop.attrib["b"])
    tf = float(sec_prop.attrib["tf"])
    return Section(
        name=name,
        sec_type=Section.TYPES.ANGULAR,
        sec_str=name,
        h=float(sec_prop.attrib["h"]),
        w_top=b,
        w_btn=b,
        t_w=float(sec_prop.attrib["tw"]),
        t_ftop=tf,
        t_fbtn=tf,
    )


def isec(name, sec_prop) -> Section:
    return Section(
        name=name,
        sec_type=Section.TYPES.IPROFILE,
        sec_str=name,
        h=float(sec_prop.attrib["h"]),
        w_top=float(sec_prop.attrib["b"]),
        w_btn=float(sec_prop.attrib["b"]),
        t_w=float(sec_prop.attrib["tw"]),
        t_ftop=float(sec_prop.attrib["tf"]),
        t_fbtn=float(sec_prop.attrib["tf"]),
        r=float(sec_prop.attrib.get("fillet_radius", 0.0)) or None,
    )


_DEGENERATE_FLANGE_EPS = 1e-3  # 1 mm (sections stored in metres)


def _flange_absent(t_flange: float, w_flange: float, t_w: float) -> bool:
    """A flange counts as absent when it has no real overhang past the
    web or near-paper thickness. Captures the two Genie idioms for
    hiding a T-section inside an ``unsymmetrical_i_section``:

    * Adapy's TPROFILE round-trip: ``w_flange == t_w`` (flange flush
      with the web, zero overhang).
    * Manual T in Genie: ``t_flange`` ~ 0 with ``w_flange`` ~ ``t_w``
      (audit-#5256 dataset, ``t_ftop=0.0001, w_top=t_w``).
    """
    no_overhang = (w_flange - t_w) <= _DEGENERATE_FLANGE_EPS
    paper_thin = t_flange <= _DEGENERATE_FLANGE_EPS
    return no_overhang or paper_thin


def _t_bottom_slots(h, w_top, t_ftop, t_w, w_btn, t_fbtn) -> tuple[float, float]:
    """A T's absent flange as adapy keeps it -- the stub as wide as the web and as thick as the flange --
    when it is a placeholder (GeniE's 0.001 mm flange, which adapy's writer also writes), so a T reads
    back as the T written. A flange with area past the web is kept as read; the T's properties leave it
    out and say so by name."""
    from ada.sections.properties import t_bottom_slot_area

    overhang, area = t_bottom_slot_area(h, w_top, t_ftop, t_w, w_btn, t_fbtn)
    return (t_w, t_ftop) if overhang <= 1e-6 * area else (w_btn, t_fbtn)


def unsymm_isec(name, sec_prop) -> Section:

    h = float(sec_prop.attrib["h"])
    w_btn = float(sec_prop.attrib["bfbot"])
    w_top = float(sec_prop.attrib["bftop"])
    t_w = float(sec_prop.attrib["tw"])
    t_ftop = float(sec_prop.attrib["tftop"])
    t_fbtn = float(sec_prop.attrib["tfbot"])

    # Genie has no native T-section, so T-shapes are encoded as
    # ``unsymmetrical_i_section`` with one flange collapsed onto the
    # web. Two encodings show up in real data:
    #
    # 1. Top flange real, bottom collapsed — adapy's TPROFILE export
    #    pattern. Maps straight to adapy TPROFILE.
    # 2. Bottom flange real, top collapsed — flange-down T authored
    #    natively in Genie (audit-#5256 has 280 of these). Adapy has
    #    no flange-down orientation today, so we re-encode with the
    #    real flange swapped to the top. The rendered shape ends up
    #    visually flipped vs. the Genie source, but every beam now
    #    tessellates instead of getting silently dropped from the GLB
    #    because ``iprofiles`` produced duplicate vertices.
    #
    # Genuine asymmetric I (both flanges with real overhang) falls
    # through to IPROFILE unchanged.
    top_absent = _flange_absent(t_ftop, w_top, t_w)
    btn_absent = _flange_absent(t_fbtn, w_btn, t_w)

    if btn_absent and not top_absent:
        # Adapy convention — flange up.
        w_btn, t_fbtn = _t_bottom_slots(h, w_top, t_ftop, t_w, w_btn, t_fbtn)
        return Section(
            name=name,
            sec_type=Section.TYPES.TPROFILE,
            sec_str=name,
            h=h,
            w_btn=w_btn,
            w_top=w_top,
            t_w=t_w,
            t_ftop=t_ftop,
            t_fbtn=t_fbtn,
        )
    if top_absent and not btn_absent:
        # Inverted T — re-encode into adapy convention (flange-up)
        # AND mark the section so the beam reader flips the local-z
        # vector. The geometry then renders flange-down, matching
        # the Genie source. Without the flip every beam carrying an
        # inverted T would point its flange the wrong way — the
        # user would see them upside-down.
        w_absent, t_absent = _t_bottom_slots(h, w_btn, t_fbtn, t_w, w_top, t_ftop)
        return Section(
            name=name,
            sec_type=Section.TYPES.TPROFILE,
            sec_str=name,
            h=h,
            w_btn=w_absent,
            w_top=w_btn,
            t_w=t_w,
            t_ftop=t_fbtn,
            t_fbtn=t_absent,
            metadata={"gxml_flange_down": True},
        )
    return Section(
        name=name,
        sec_type=Section.TYPES.IPROFILE,
        sec_str=name,
        h=h,
        w_btn=w_btn,
        w_top=w_top,
        t_w=t_w,
        t_ftop=t_ftop,
        t_fbtn=t_fbtn,
    )


def pipe_section(name, sec_prop) -> Section:
    """Genie ``pipe_section`` -> adapy TUBULAR, or CIRCULAR when the wall is the radius (``th == od / 2``).

    ``PipeSection(D, D/2)`` has no bore: it is GeniE's solid round bar, and what the writer emits for a
    CIRCULAR section (the Sesam reader makes the same call for a GPIPE with DI = 0).
    """
    od = float(sec_prop.attrib["od"])
    th = float(sec_prop.attrib["th"])
    if math.isclose(th, od / 2, rel_tol=1e-9):
        return Section(name=name, sec_type=Section.TYPES.CIRCULAR, sec_str=name, r=od / 2)
    return Section(
        name=name,
        sec_type=Section.TYPES.TUBULAR,
        sec_str=name,
        r=od / 2,
        wt=th,
    )


def channel_section(name, sec_prop) -> Section:
    return Section(
        name=name,
        sec_type=Section.TYPES.CHANNEL,
        sec_str=name,
        h=float(sec_prop.attrib["h"]),
        w_top=float(sec_prop.attrib["b"]),
        w_btn=float(sec_prop.attrib["b"]),
        t_w=float(sec_prop.attrib["tw"]),
        t_ftop=float(sec_prop.attrib["tf"]),
        t_fbtn=float(sec_prop.attrib["tf"]),
    )


def bar_section(name, sec_prop) -> Section:
    return Section(
        name=name,
        sec_type=Section.TYPES.FLATBAR,
        sec_str=name,
        h=float(sec_prop.attrib["h"]),
        w_top=float(sec_prop.attrib["b"]),
        w_btn=float(sec_prop.attrib["b"]),
    )


def general_section(name, sec_prop) -> Section:
    return Section(
        name=name,
        sec_str=name,
        sec_type=Section.TYPES.GENERAL,
        genprops=GeneralProperties(
            Ax=float(sec_prop.attrib["area"]),
            Ix=float(sec_prop.attrib["ix"]),
            Iy=float(sec_prop.attrib["iy"]),
            Iz=float(sec_prop.attrib["iz"]),
            Iyz=float(sec_prop.attrib["iyz"]),
            Wxmin=float(sec_prop.attrib["wxmin"]),
            Wymin=float(sec_prop.attrib["wymin"]),
            Wzmin=float(sec_prop.attrib["wzmin"]),
            Shary=float(sec_prop.attrib["shary"]),
            Sharz=float(sec_prop.attrib["sharz"]),
            Shceny=float(sec_prop.attrib["shceny"]),
            Shcenz=float(sec_prop.attrib["shcenz"]),
            Sy=float(sec_prop.attrib["sy"]),
            Sz=float(sec_prop.attrib["sz"]),
            Sfy=float(sec_prop.attrib["sfy"]),
            Sfz=float(sec_prop.attrib["sfz"]),
        ),
    )


#: the metadata key of a section read from a ``cone_section``: the attributes the file states for it
CONE_METADATA = "gxml_cone"


def cone_section(name, sec_prop) -> Section:
    """Genie ``cone_section``: it has no dimensions. A segment with it runs from the pipe before it to the pipe
    after it, so ``read_beams`` makes the segment a ``BeamTapered`` between those two pipes. What stands in the
    section list is a GENERAL section with a nominal area; the writer writes it as the ``cone_section`` it was."""
    cone = {k: sec_prop.attrib[k] for k in ("th_parameter", "th_override") if k in sec_prop.attrib}
    return Section(
        name,
        sec_type=Section.TYPES.GENERAL,
        genprops=GeneralProperties(Ax=0.1),
        metadata={CONE_METADATA: cone},
    )


def pgb_section(name, sec_prop):
    # circ = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
    h, b, tw, otw, tf = [float(sec_prop.attrib[x]) for x in ("h", "b", "tw", "otw", "tf")]

    # ot = [(x * h / 2, y * b / 2) for x, y in circ]
    # it1 = [(x * h / 2 + otw, y * b / 2 + tf) for x, y in circ]
    # it2 = [(b / 2 + tw + x * h / 2 + otw, y * b / 2 + tf) for x, y in circ]

    return Section(name, Section.TYPES.BOX, h=h, w_btn=b, w_top=b, t_w=otw, t_fbtn=tf, t_ftop=tf)
