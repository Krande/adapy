from itertools import chain
from typing import Union

import numpy as np

from ada.api.containers import Sections
from ada.api.mesh.proxies import ElemProxy
from ada.config import logger
from ada.core.vector_utils import unit_vector, vector_length
from ada.fem import FEM, Csys, Elem, FemSection, FemSet
from ada.fem.containers import FemSections
from ada.fem.formats.utils import str_to_int
from ada.fem.shapes import ElemType
from ada.fem.shapes import definitions as shape_def
from ada.sections import GeneralProperties
from ada.sections.concept import Section
from ada.sections.properties import normalize_general_properties

from . import cards


def get_elrefs(bulk_str, mass_elem: dict, spring_elem: dict) -> dict[int, dict]:
    """GELREF1 per structural element, ``{elno: record}``.

    A spring's or mass element's record is handed to it instead (``section_data``): it carries
    the MGSPRNG/MGMASS number, not a section. Split out of :func:`get_sections` so the springs,
    masses and sets can be read before the sections are, which need the sets.
    """
    elrefs = {}
    for m in cards.GELREF1.to_ff_re().finditer(bulk_str):
        d = m.groupdict()
        elno = str_to_int(d["elno"])
        if elno in spring_elem:
            spring_elem[elno]["section_data"] = d
        elif elno in mass_elem:
            mass_elem[elno]["section_data"] = d
        elif str_to_int(d["matno"]) != 0:
            # MATNO = 0 is "no material data attached" (manual 8.3.4): the element has no
            # section, and comes back without one.
            elrefs[elno] = d
    return elrefs


def get_sections(bulk_str, fem: FEM, elrefs: dict[int, dict]) -> FemSections:
    """The FemSections, one per element set the deck assigns properties to.

    GELREF1 gives every element its own material, geometry (GELTH / beam profile) and
    orientation; adapy groups elements under a section. They used to come back one section
    (and one generated set) per element -- ``sh1``, ``sh2``, ... -- so a model's sections, and
    every element's reference to one, changed on the way through a Sesam file. Now:

    1. A set whose TDSETNAM carries a ``SECTION: <name>`` comment (``write_sets.SECTION_TAG``,
       what adapy's writer puts on a section's set) is that section, by that name, when its
       members share one material, geometry and orientation.
    2. The remaining elements are grouped by the GELREF1 data they share, in element order. A
       named element set holding exactly a group is that group's set; otherwise the group gets
       a generated internal set, named as before after its first element (or its profile).

    ``fem.sets`` must already hold the deck's sets.
    """
    # Section Names
    sect_names = {sec_id: name for sec_id, name in map(get_section_names, cards.re_sectnames.finditer(bulk_str))}
    # Local Coordinate Systems
    lcsysd = {transno: vec for transno, vec in map(get_lcsys, cards.re_guniv_padded.finditer(bulk_str))}
    # Hinges
    hinges = {fixno: values for fixno, values in map(get_hinges, cards.re_belfix.finditer(bulk_str))}
    # Thickness'
    thick = {geono: t for geono, t in map(get_thicknesses, cards.GELTH.to_ff_re().finditer(bulk_str))}
    # Eccentricities
    ecc = {eccno: values for eccno, values in map(get_eccentricities, cards.re_geccen.finditer(bulk_str))}

    # SFY/SFZ of each profile card, by GEONO: GBEAMG's SHARY/SHARZ already include them (89-7012;
    # measured, GeniE V8.13-02), so they go onto the GBEAMG's properties as the factors applied.
    shear_factors: dict[int, tuple[float, float]] = {}
    profile_cards: dict[int, str] = {}

    def profiles(read, regex, card):
        for m in regex.finditer(bulk_str):
            d = m.groupdict()
            geono = str_to_int(d["geono"])
            shear_factors[geono] = tuple(1.0 if d.get(k) is None else float(d[k]) for k in ("sfy", "sfz"))
            profile_cards[geono] = card
            yield read(m, sect_names, fem)

    list_of_sections = chain(
        profiles(get_isection, cards.GIORH.to_ff_re(), "GIORH"),
        profiles(get_box_section, cards.GBOX.to_ff_re(), "GBOX"),
        profiles(get_tubular_section, cards.re_gpipe, "GPIPE"),
        profiles(get_angular_section, cards.GLSEC.to_ff_re(), "GLSEC"),
        profiles(get_channel_section, cards.GCHAN.to_ff_re(), "GCHAN"),
        profiles(get_flatbar, cards.re_gbarm, "GBARM"),
    )

    fem.parent._sections = Sections(list_of_sections, parent=fem.parent)
    with_gbeamg = {
        add_general_sections(m, fem, shear_factors, profile_cards) for m in cards.re_gbeamg.finditer(bulk_str)
    }
    for geono, (sfy, sfz) in shear_factors.items():
        if geono not in with_gbeamg and (sfy, sfz) != (1.0, 1.0):
            apply_shear_factors(fem.parent.sections.get_by_id(geono), sfy, sfz)

    builder = _SectionBuilder(fem, elrefs, lcsysd, hinges, ecc, thick)
    fem_sections = FemSections(builder.build(section_sets(bulk_str, fem)), fem_obj=fem)
    logger.info(f"Successfully imported {len(fem_sections)} FEM sections for {len(elrefs)} elements")
    return fem_sections


def section_sets(bulk_str, fem: FEM) -> list[tuple[FemSet, str]]:
    """``(element set, section name)`` for every TDSETNAM carrying a section comment."""
    from ..write.write_sets import SECTION_TAG
    from .read_sets import text_record

    out = []
    for m in cards.re_setnames.finditer(bulk_str):
        set_name, comments = text_record(m.groupdict(), "set_name")
        tagged = [c[len(SECTION_TAG) :].strip() for c in comments if c.startswith(SECTION_TAG)]
        if not tagged or set_name not in fem.sets.elements:
            continue
        out.append((fem.sets.get_elset_from_name(set_name), tagged[0]))
    return out


def element_transno(d: dict, n_nodes: int) -> int:
    """A beam's TRANSNO from its GELREF1 record.

    TRANSNO = -1 does not mean "none": like FIXNO and ECCNO it means "given per node", in the
    record's trailing list, which holds the per-node FIXNOs (when FIXNO is -1), then the per-node
    ECCNOs (when ECCNO is -1), then the per-node TRANSNOs. A beam is oriented by one vector, so
    its first node's is taken (they agree for a straight beam).
    """
    transno = str_to_int(d["transno"])
    if transno != -1:
        return transno
    members = [str_to_int(x) for x in (d.get("members") or "").replace("\n", " ").split()]
    start = (n_nodes if str_to_int(d["fixno"]) == -1 else 0) + (n_nodes if str_to_int(d["eccno"]) == -1 else 0)
    per_node = members[start : start + n_nodes]
    return next((t for t in per_node if t > 0), -1)


_UNRESOLVED_TRANSNO: set[int] = set()


def _cross(a, b) -> np.ndarray:
    """``np.cross`` for two 3-vectors, without its axis handling: called a few times per beam,
    np.cross was a third of building a 40k-beam deck's sections."""
    a0, a1, a2 = (float(x) for x in a)
    b0, b1, b2 = (float(x) for x in b)
    return np.array([a1 * b2 - a2 * b1, a2 * b0 - a0 * b2, a0 * b1 - a1 * b0])


def _reference_z(lcsysd: dict, transno: int, xvec: np.ndarray) -> np.ndarray:
    """The GUNIVEC vector a beam's TRANSNO names.

    A TRANSNO that no GUNIVEC answers to falls back to global Z as the reference, or global Y for
    a vertical beam, rather than refusing the whole file. (TRANSNO -1 is per-node, resolved by
    :func:`element_transno` before this; it only reaches here when the per-node list is empty.)
    """
    zvec = lcsysd.get(transno)
    if zvec is not None and np.linalg.norm(_cross(zvec, xvec)) > 1e-9:
        return zvec
    # A GUNIVEC parallel to the beam axis defines no orientation either (the cross product is
    # zero); it is handled the same way instead of failing the whole read.
    if transno not in _UNRESOLVED_TRANSNO:
        _UNRESOLVED_TRANSNO.add(transno)
        logger.warning(
            f"TRANSNO {transno} gives no usable GUNIVEC for some beam (missing or parallel to its axis); "
            "such beams get a default orientation"
        )
    return np.array([0.0, 1.0, 0.0]) if abs(xvec[2]) > 0.999 else np.array([0.0, 0.0, 1.0])


def _direction(elem: Elem) -> tuple[float, float, float]:
    """From an element's first node to its last."""
    if isinstance(elem, ElemProxy):  # off the mesh arrays: a Point for each node of every element is most of the time
        coords, row = elem._store.coords, elem._block.conn[elem._row]
        return tuple((coords[row[-1]] - coords[row[0]]).tolist())
    return tuple((elem.nodes[-1].p - elem.nodes[0].p).tolist())


class _SectionBuilder:
    """Builds the FemSections of :func:`get_sections` from the per-element GELREF1 records."""

    def __init__(self, fem: FEM, elrefs, lcsysd, hinges, ecc, thick):
        self.fem = fem
        self.elrefs = elrefs
        self.lcsysd = lcsysd
        self.hinges = hinges
        self.ecc = ecc
        self.thick = thick
        self._names: set[str] = set()
        self._set_names: set[str] = {fs.name for fs in fem.sets.sets}
        # The last suffix handed out per base name: thousands of groups share one profile's name,
        # and counting up from 1 for each was quadratic.
        self._next: dict[tuple[int, str], int] = {}
        # A beam's own axes follow from its direction and its TRANSNO, and a mesh has few directions for its
        # number of beams.
        self._axes: dict[tuple, tuple[np.ndarray, np.ndarray]] = {}

    def key(self, elno: int, orientation: bool) -> tuple:
        """What an element's section is made of. ``orientation`` adds a beam's own y axis,
        which follows from its direction and so differs between beams sharing a GUNIVEC."""
        d = self.elrefs[elno]
        elem = self.fem.elements.from_id(elno)
        matno, geono = str_to_int(d["matno"]), str_to_int(d["geono"])
        if isinstance(elem.type, shape_def.LineShapes):
            transno = element_transno(d, len(elem.nodes))
            # Without the orientation too: it is what warns of a beam whose GUNIVEC is of no use.
            _, yvec = self._local_axes(elem, transno)
            if not orientation:
                return ElemType.LINE, matno, geono, transno
            return ElemType.LINE, matno, geono, transno, tuple(yvec)
        if isinstance(elem.type, shape_def.ShellShapes):
            return ElemType.SHELL, matno, geono
        if isinstance(elem.type, shape_def.SolidShapes):
            return ElemType.SOLID, matno
        raise ValueError(f"Section not added to conversion: element {elno} of type {elem.type}")

    def _local_axes(self, elem: Elem, transno: int) -> tuple[np.ndarray, np.ndarray]:
        """A beam's x and y axis: its direction, and GUNIVEC's z crossed with it."""
        # The y axis used to be scaled by its largest component and rounded to 3 decimals, which is
        # only a unit vector for an axis-parallel beam.
        direction = _direction(elem)
        axes = self._axes.get((direction, transno))
        if axes is None:
            v = np.array(direction)
            xvec = np.array([1.0, 0.0, 0.0]) if vector_length(v) == 0.0 else unit_vector(v)
            axes = xvec, unit_vector(_cross(_reference_z(self.lcsysd, transno, xvec), xvec))
            self._axes[(direction, transno)] = axes
        return axes

    def build(self, tagged: list[tuple[FemSet, str]]) -> list[FemSection]:
        sections = []
        assigned: set[int] = set()
        used_sets: set[int] = set()
        for fs, name in tagged:
            ids = fs.member_ids
            if not ids or any(i not in self.elrefs or i in assigned for i in ids):
                continue
            if len({self.key(i, orientation=False) for i in ids}) != 1:
                logger.warning(f'Set "{fs.name}" names section "{name}", but its elements do not share one section')
                continue
            sections.append(self.section(fs, self._unique(name), ids))
            assigned.update(ids)
            used_sets.add(id(fs))

        groups: dict[tuple, list[int]] = {}
        for elno in sorted(self.elrefs):
            if elno not in assigned:
                groups.setdefault(self.key(elno, orientation=True), []).append(elno)

        exact: dict[frozenset, FemSet] = {}
        for fs in self.fem.sets.elements.values():
            exact.setdefault(frozenset(fs.member_ids), fs)

        for ids in groups.values():
            fs = exact.get(frozenset(ids))
            generated = self._generated_name(ids)
            if fs is None or id(fs) in used_sets:
                fs = FemSet(self._unique_set(generated), [], "elset", parent=self.fem, metadata=dict(internal=True))
                fs.add_members([self.fem.elements.from_id(i) for i in ids])
                self.fem.sets.add(fs)
            used_sets.add(id(fs))
            sections.append(self.section(fs, self._unique(generated), ids))
        return sections

    def _generated_name(self, ids: list[int]) -> str:
        elem = self.fem.elements.from_id(ids[0])
        if isinstance(elem.type, shape_def.LineShapes):
            return self.fem.parent.sections.get_by_id(str_to_int(self.elrefs[ids[0]]["geono"])).name
        if isinstance(elem.type, shape_def.ShellShapes):
            return f"sh{ids[0]}"
        return f"so{ids[0]}"

    def _unique(self, name: str) -> str:
        return self._take(self._names, name)

    def _unique_set(self, name: str) -> str:
        return self._take(self._set_names, name)

    def _take(self, taken: set[str], name: str) -> str:
        """``name``, or ``name_<n>`` with the smallest free ``n`` past those already handed out."""
        out, n = name, self._next.get((id(taken), name), 0)
        while out in taken:
            n += 1
            out = f"{name}_{n}"
        self._next[(id(taken), name)] = n
        taken.add(out)
        return out

    def section(self, fs: FemSet, name: str, ids: list[int]) -> FemSection:
        d = self.elrefs[ids[0]]
        elem = self.fem.elements.from_id(ids[0])
        mat = self.fem.parent.materials.get_by_id(str_to_int(d["matno"]))
        geono = str_to_int(d["geono"])
        if isinstance(elem.type, shape_def.LineShapes):
            for i in ids:
                self.read_line_element(self.fem.elements.from_id(i), self.elrefs[i])
            transno = element_transno(d, len(elem.nodes))
            xvec, yvec = self._local_axes(elem, transno)
            return FemSection(
                name=name,
                sec_type=ElemType.LINE,
                elset=fs,
                section=self.fem.parent.sections.get_by_id(geono),
                local_z=_reference_z(self.lcsysd, transno, np.array(xvec)),
                local_y=yvec,
                material=mat,
                parent=self.fem,
            )
        if isinstance(elem.type, shape_def.ShellShapes):
            return FemSection(
                name=name,
                sec_type=ElemType.SHELL,
                thickness=float(self.thick[geono]),
                elset=fs,
                material=mat,
                parent=self.fem,
            )
        # Solid (continuum) elements have no geometric cross-section -- the GELREF1 record
        # only binds a material (geono=0).
        return FemSection(name=name, sec_type=ElemType.SOLID, elset=fs, material=mat, parent=self.fem)

    def read_line_element(self, elem: Elem, d: dict) -> None:
        """A beam element's own GELREF1 data: its end releases (BELFIX) and eccentricities."""
        fix_data = str_to_int(d["fixno"])
        ecc_data = str_to_int(d["eccno"])

        members = None
        if d["members"] is not None and (fix_data == -1 or ecc_data == -1):
            members = [str_to_int(x) for x in d["members"].replace("\n", " ").split()]

        if fix_data == -1:
            xvec, yvec = self._local_axes(elem, element_transno(d, len(elem.nodes)))
            add_hinge_prop_to_elem(elem, members, self.hinges, xvec, yvec)

        if ecc_data == -1:  # Eccentricity per node
            add_ecc_to_elem(elem, members, self.ecc, fix_data)
        elif ecc_data > 0:  # Constant eccentricity
            from ada.fem.elements import Eccentricity, EccPoint

            ecc = self.ecc[ecc_data]
            elem.eccentricity = Eccentricity(EccPoint(elem.nodes[0], ecc), EccPoint(elem.nodes[-1], ecc))


#: A GIORH bottom flange this thin and reaching no further past the web is no flange (metres): the
#: Genie XML reader's threshold (``_flange_absent``) for GeniE's paper-thin T flanges.
_T_FLANGE_EPS = 1e-3


def get_isection(match, sect_names, fem) -> Section:
    """GIORH: an I, or a T when the bottom flange is GeniE's paper-thin placeholder.

    GeniE has no T section: its library T (and adapy's Sesam writer) is a GIORH whose bottom flange is
    0.001 mm thick and 0.001 mm wider than the web. Such a card is a TPROFILE, so a T comes back a T,
    with the properties its GBEAMG has. A bottom flange as wide as the web but as thick as a flange
    (BB = TY, TB = TT: what adapy wrote for a T before) stays an IPROFILE: that is what GeniE computes
    from it on import (SHARY with both flanges), so its GBEAMG describes the I."""
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    name = sect_names[sec_id]
    hz, ty, bt, tt, bb, tb = (float(d[k]) for k in ("hz", "ty", "bt", "tt", "bb", "tb"))
    is_t = tb <= _T_FLANGE_EPS and bb - ty <= _T_FLANGE_EPS
    if is_t:
        from ada.sections.properties import t_bottom_slot_area

        overhang, area = t_bottom_slot_area(hz, bt, tt, ty, bb, tb)
        if overhang <= 1e-6 * area:
            # the placeholder flange, kept as adapy keeps a T's (a stub as wide as the web and as
            # thick as the flange), so a T reads back as the T written
            bb, tb = ty, tt
    return Section(
        name=name,
        sec_id=sec_id,
        sec_type=Section.TYPES.TPROFILE if is_t else Section.TYPES.IPROFILE,
        h=hz,
        t_w=ty,
        w_top=bt,
        w_btn=bb,
        t_ftop=tt,
        t_fbtn=tb,
        parent=fem.parent,
    )


def get_box_section(match, sect_names, fem) -> Section:
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    return Section(
        name=sect_names[sec_id],
        sec_id=sec_id,
        sec_type=Section.TYPES.BOX,
        h=float(d["hz"]),
        w_top=float(d["by"]),
        w_btn=float(d["by"]),
        t_w=float(d["ty"]),
        t_ftop=float(d["tt"]),
        t_fbtn=float(d["tb"]),
        parent=fem.parent,
    )


def get_angular_section(match, sect_names, fem) -> Section:
    """GLSEC: an L -- a web and one flange (manual 7.3.19), one width and one thickness; K = 1
    (mirrored) is reported, see below.

    adapy carries an ANGULAR section's one flange in both flange slots: ``profile_db_collect``
    fills them for every HP and ``string_to_section`` for every L, so the card's ``BY``/``TZ``
    go into both, as the Genie XML reader does too. Filling only the bottom slot made every
    angle read back as a different profile from the one written. Nothing in the ANGULAR
    geometry reads the top slots (``calc_angular`` and ``profiles.angular`` use ``h``,
    ``w_btn``, ``t_w``, ``t_fbtn``), so this moves no property, only ``unique_props()``."""
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    if d.get("k") is not None and str_to_int(d["k"]) == 1:
        # K = 1: web towards +y, flange towards -y, the mirror of adapy's one angle outline
        from ada.fem.formats import conversion_report

        conversion_report.current().approximated(
            "sesam reader",
            "GLSEC",
            sect_names[sec_id],
            "K = 1 (flange towards -y) is read as adapy's angle, flange towards +y, as GeniE V8.13-02 "
            "reads it; the GBEAMG properties are kept. adapy wrote K = 1 for every angle before (its "
            "outline was always K = 0)",
            K=1,
        )
    return Section(
        name=sect_names[sec_id],
        sec_id=sec_id,
        sec_type=Section.TYPES.ANGULAR,
        h=float(d["hz"]),
        w_top=float(d["by"]),
        w_btn=float(d["by"]),
        t_w=float(d["ty"]),
        t_ftop=float(d["tz"]),
        t_fbtn=float(d["tz"]),
        parent=fem.parent,
    )


def get_channel_section(match, sect_names, fem) -> Section:
    """GCHAN: one width and one thickness for both flanges (manual 7.3.4)."""
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    return Section(
        name=sect_names[sec_id],
        sec_id=sec_id,
        sec_type=Section.TYPES.CHANNEL,
        h=float(d["hz"]),
        w_top=float(d["by"]),
        w_btn=float(d["by"]),
        t_w=float(d["ty"]),
        t_ftop=float(d["tz"]),
        t_fbtn=float(d["tz"]),
        parent=fem.parent,
    )


def get_flatbar(match, sect_names, fem) -> Section:
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    return Section(
        name=sect_names[sec_id],
        sec_id=sec_id,
        sec_type=Section.TYPES.FLATBAR,
        h=float(d["hz"]),
        w_top=float(d["bt"]),
        w_btn=float(d["bb"]),
        parent=fem.parent,
    )


def apply_shear_factors(sec: Section, sfy: float, sfz: float) -> None:
    """A profile card's SFY/SFZ with no GBEAMG beside it: the section's properties are its calculated
    ones times the factors (89-7012, SHARY = SHARY(calculated) x SFY), as GeniE computes them on
    import. Without this the factors were dropped (Sfy 1, unfactored Shary) and written back as 1.0.
    A section that cannot be calculated keeps no properties, and refuses by name when asked."""
    from ada.sections.properties import calculate_general_properties

    try:
        sec._genprops = calculate_general_properties(sec, sfy=sfy, sfz=sfz)
    except ValueError:
        return
    sec._genprops_normalized = False


def add_general_sections(
    match,
    fem,
    shear_factors: dict[int, tuple[float, float]] | None = None,
    profile_cards: dict[int, str] | None = None,
) -> int:
    """The GBEAMG record as the properties of the section of its GEONO (a GENERAL section when no
    profile card has that number). Returns the GEONO."""
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    sfy, sfz = (shear_factors or {}).get(sec_id, (1.0, 1.0))
    gen_props = GeneralProperties(
        Ax=float(d["area"]),
        Ix=float(d["ix"]),
        Iy=float(d["iy"]),
        Iz=float(d["iz"]),
        Iyz=float(d["iyz"]),
        Wxmin=float(d["wxmin"]),
        Wymin=float(d["wymin"]),
        Wzmin=float(d["wzmin"]),
        Shary=float(d["shary"]),
        Sharz=float(d["sharz"]),
        Shceny=float(d["shceny"]),
        Shcenz=float(d["shcenz"]),
        Sy=float(d["sy"]),
        Sz=float(d["sz"]),
        Sfy=sfy,
        Sfz=sfz,
    )

    if sec_id in fem.parent.sections.id_map.keys():
        sec = fem.parent.sections.get_by_id(sec_id)
        gen_props.parent = sec
        sec._genprops = normalize_general_properties(sec, gen_props)
        for factor, area, axis in ((sfy, gen_props.Shary, "Y"), (sfz, gen_props.Sharz, "Z")):
            if factor == 0.0 and area != 0.0:
                # 89-7012: SHAR(MOD) = SHAR(calculated) x SF, so SF = 0 is a zero shear area (shear
                # deformation not included), as GeniE V8.13-02 computes it on import
                from ada.fem.formats import conversion_report

                conversion_report.current().suspect(
                    "sesam reader",
                    (profile_cards or {}).get(sec_id, "GBEAMG"),
                    sec.name,
                    f"SF{axis} = 0 makes SHAR{axis} 0 (89-7012; GeniE recomputes it so on import), but the "
                    f"GBEAMG beside it has SHAR{axis} {area:.6g}, which Sestra uses; both are kept as read",
                    **{f"SF{axis}": factor, f"SHAR{axis}": area},
                )
    else:
        stype = Section.TYPES.GENERAL
        sec = Section(name=f"GB{sec_id}", sec_id=sec_id, sec_type=stype, genprops=gen_props, parent=fem.parent)
        gen_props.parent = sec
        fem.parent.sections.add(sec)
    return sec_id


def get_tubular_section(match, sect_names, fem) -> Section:
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    if sec_id not in sect_names:
        sec_name = f"TUB{sec_id}"
    else:
        sec_name = sect_names[sec_id]
    t = float(d["t"]) if d["t"] is not None else (float(d["dy"]) - float(d["di"])) / 2
    if d["di"] is not None and float(d["di"]) == 0.0:
        # A solid round bar: GeniE writes PipeSection(D, D/2) as GPIPE with DI = 0, and so does
        # adapy's writer for a CIRCULAR section.
        return Section(
            name=sec_name, sec_id=sec_id, sec_type=Section.TYPES.CIRCULAR, r=float(d["dy"]) / 2, parent=fem.parent
        )
    return Section(
        name=sec_name,
        sec_id=sec_id,
        sec_type=Section.TYPES.TUBULAR,
        r=float(d["dy"]) / 2,
        wt=t,
        parent=fem.parent,
    )


def get_thicknesses(match):
    d = match.groupdict()
    sec_id = str_to_int(d["geono"])
    t = d["th"]
    return sec_id, t


def get_hinges(match):
    d = match.groupdict()
    fixno = str_to_int(d["fixno"])
    opt = str_to_int(d["opt"])
    trano = str_to_int(d["trano"])
    a1 = str_to_int(d["a1"])
    a2 = str_to_int(d["a2"])
    a3 = str_to_int(d["a3"])
    a4 = str_to_int(d["a4"])
    a5 = str_to_int(d["a5"])
    try:
        a6 = str_to_int(d["a6"])
    except BaseException as e:
        logger.debug(e)
        a6 = 0
        pass
    return fixno, (opt, trano, a1, a2, a3, a4, a5, a6)


def get_eccentricities(match):
    d = match.groupdict()
    eccno = str_to_int(d["eccno"])
    ex = float(d["ex"])
    ey = float(d["ey"])
    ez = float(d["ez"])
    return eccno, (ex, ey, ez)


def get_section_names(m):
    from .read_sets import text_record

    d = m.groupdict()
    return str_to_int(d["geono"]), text_record(d, "set_name")[0]


def add_hinge_prop_to_elem(elem: Elem, members, hinges_global, xvec, yvec) -> None:
    """Add hinge property to element from sesam FEM file"""
    from ada.fem.elements import Hinge, HingeProp

    last = len(elem.nodes) - 1
    end1 = end2 = None
    for i, x in enumerate(members):
        if i >= len(elem.nodes):
            break
        if x == 0:
            continue
        if 0 < i < last:
            # A mid node of a higher-order beam: HingeProp has an end 1 and an end 2 only.
            from ada.fem.formats import conversion_report

            conversion_report.current().omitted(
                "sesam reader",
                "Hinge",
                f"element {elem.id}",
                "a release on the mid node of a beam with more than 2 nodes; hinges are kept at the two ends only",
            )
            continue
        if x not in hinges_global.keys():
            raise ValueError("fixno not found!")
        opt, trano, a1, a2, a3, a4, a5, a6 = hinges_global[x]
        n = elem.nodes[i]
        if trano > 0:
            csys = None
        else:
            csys = Csys(
                f"el{elem.id}_hinge{i + 1}_csys",
                coords=([unit_vector(xvec) + n.p, unit_vector(yvec) + n.p, n.p]),
                parent=elem.parent,
            )
        dofs_origin = [1, 2, 3, 4, 5, 6]
        dofs = [int(x) for x, i in zip(dofs_origin, (a1, a2, a3, a4, a5, a6)) if int(i) != 0]
        end = Hinge(retained_dofs=dofs, csys=csys, fem_node=n)
        if i == 0:
            end1 = end
        else:
            end2 = end
        elem.hinge_prop = HingeProp(end1=end1, end2=end2)


def add_ecc_to_elem(elem: Elem, members, eccentricities, fix_data) -> None:
    """Adds eccentricity to element from sesam FEM file"""
    from ada.fem.elements import Eccentricity, EccPoint

    # To the interpretation here
    # MEMBERS holds one entry per node: the releases first when the element has them
    # (FIXNO = -1), then the eccentricities. Anything beyond is record padding.
    n_nodes = len(elem.nodes)
    start = 0 if fix_data != -1 else n_nodes
    end = n_nodes - 1
    end1: Union[None, EccPoint] = None
    end2: Union[None, EccPoint] = None
    for i, x in enumerate(members[start : start + n_nodes]):
        if x == 0:
            continue
        n_offset = elem.nodes[i]
        ecc = eccentricities[x]
        if i == 0:
            end1 = EccPoint(n_offset, ecc)
        if i == end:
            end2 = EccPoint(n_offset, ecc)

    elem.eccentricity = Eccentricity(end1, end2)


def get_lcsys(m):
    d = m.groupdict()
    return str_to_int(d["transno"]), (
        float(d["unix"]),
        float(d["uniy"]),
        float(d["uniz"]),
    )
