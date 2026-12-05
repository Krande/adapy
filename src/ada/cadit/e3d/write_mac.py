from __future__ import annotations

import re
from dataclasses import dataclass, field
from math import atan2, degrees, isclose, sqrt
from typing import TYPE_CHECKING, Callable, Iterable

import numpy as np

from ada.api.beams.justification import (
    Justification,
    beam_no_offset_reference,
    get_justification,
)
from ada.base.units import Units
from ada.cadit.e3d.placement import (
    E3DNamer,
    E3DPlacement,
    E3DRoot,
    e3d_name,
    placement_plan,
)
from ada.config import logger
from ada.sections.categories import BaseTypes

if TYPE_CHECKING:
    from ada import Beam, Node, Part, Plate, Point

_MM = 1_000.0  # m -> mm


#: Decimals the angles of a direction are written with: 0.001 degrees is 0.02 mm over a metre. Whole
#: degrees (the writer's old ``{:.0f}``) turned a skew YDIR or a sloped panel's ORI by up to 0.5
#: degrees, 9 mm over a metre.
DEG_DECIMALS = 3


def fmt_deg(value: float, decimals: int = DEG_DECIMALS) -> str:
    """An angle in degrees with ``decimals`` decimals, trailing zeros trimmed (``30``, ``26.565``)."""
    text = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def vector_to_orientation(v: np.ndarray, tol: float = 1e-6) -> str:
    """
    Turn a 3D vector v (in global coords) into an AVEVA E3D direction, spelled as E3D itself writes
    one (``U``, ``E``, ``E 26.565 N``, ``N 45 W 35.264 U``): each ``<angle> <axis>`` turns the direction
    so far that many degrees towards that axis.
     - Horizontal bearing from East=0°, anticlockwise through N, W, S.
     - Tilt above/below horizontal → U/D.
    Angles to :data:`DEG_DECIMALS` decimals; one that rounds to a cardinal is written as that cardinal.
    """
    x, y, z = (float(c) for c in v)
    n = sqrt(x * x + y * y + z * z)
    if n > 0:
        x, y, z = x / n, y / n, z / n
    h = sqrt(x * x + y * y)
    tilt = degrees(atan2(abs(z), h))

    # pure vertical (or within the written precision of it)
    if h < tol or float(fmt_deg(90.0 - tilt)) == 0.0:
        return "U" if z > 0 else "D"

    # bearing from East=0°, anticlockwise
    bearing = degrees(atan2(y, x)) % 360
    if float(fmt_deg(360.0 - bearing)) == 0.0:
        bearing = 0.0
    tol = 0.5 * 10.0**-DEG_DECIMALS

    # map cardinals to angles
    cardinal_angles = {
        "E": 0,
        "N": 90,
        "W": 180,
        "S": 270,
    }

    def horiz_str(b: float) -> str:
        # exact cardinal?
        for dir_, ang in cardinal_angles.items():
            if isclose(b, ang, abs_tol=tol):
                return dir_
        # inter-cardinal: find adjacent cardinals
        sorted_cards = sorted(cardinal_angles.items(), key=lambda kv: kv[1])
        sorted_cards.append(("E", 360))
        for (d1, a1), (d2, a2) in zip(sorted_cards, sorted_cards[1:]):
            if a1 < b < a2:
                delta = b - a1
                return f"{d1} {fmt_deg(delta)} {d2}"
        return "E"  # unreachable: every bearing is a cardinal or between two

    # horizontal only (or within the written precision of it)?
    if float(fmt_deg(tilt)) == 0.0:
        return horiz_str(bearing)

    # tilted
    vert = "U" if z > 0 else "D"
    return f"{horiz_str(bearing)} {fmt_deg(tilt)} {vert}"


def matrix_to_orientation_map(matrix: np.ndarray) -> dict[str, str]:
    """
    Given a 4×4 local-to-global transform, use its top-left 3×3: its COLUMNS are the directions of
    local X, Y, Z in global coords (``Placement.get_matrix4x4``: columns xdir, ydir, zdir).

    Reading the rows instead gives the transpose -- the same only for a symmetric rotation, which
    is why a deck plate with ydir E came out right and one with ydir W was placed a plate's width
    off (its local Y flipped).
    """
    if matrix.shape != (4, 4):
        raise ValueError("Expected a 4×4 matrix")
    R = matrix[:3, :3]
    axes = {
        "X": R[:, 0],
        "Y": R[:, 1],
        "Z": R[:, 2],
    }
    return {ax: vector_to_orientation(vec) for ax, vec in axes.items()}


def matrix_to_orientation_str(mat4: np.ndarray) -> str:
    """
    Returns: "Y is <ori> and Z is <ori>"
    """

    omap = matrix_to_orientation_map(mat4)

    return f"Y is {omap['Y']} and Z is {omap['Z']}"


#: Decimals a length in mm is written with: 0.01 mm, well below any modelling tolerance. Whole mm
#: (the writer's old ``{:.0f}``) turned a 7.7 mm plate into an 8 mm one and moved points by up to 0.5 mm.
MM_DECIMALS = 2


def fmt_mm(value: float, decimals: int = MM_DECIMALS) -> str:
    """A length in mm as the macro writes it: ``decimals`` places, trailing zeros trimmed
    (``7.7``, ``8``, ``-1300.25``), never ``-0``."""
    text = f"{float(value):.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _coord_e_n_u(pt: Node | Point, units: Units = Units.M) -> str:
    """convert coordinate (x,y,z) in [m] -> 'E ...mm N ...mm U ...mm'"""
    if len(pt) == 3:
        x, y, z = (c * _MM if units == Units.M else c for c in pt)
    elif len(pt) == 2:
        z = 0.0
        x, y = (c * _MM if units == Units.M else c for c in pt)
    else:
        raise ValueError(f"Invalid point {pt} with {len(pt)} coordinates")
    return f"E {fmt_mm(x)}mm N {fmt_mm(y)}mm U {fmt_mm(z)}mm"


#: E3D GTYPEs of the bulb flat (Holland profile) and of the angle. adapy draws both as its ANGULAR
#: outline; E3D's catalogues draw them differently (see :func:`gensec_orientation`).
BULB_FLAT_GTYPES = ("HP",)
ANGLE_GTYPES = ("L", "LEQ", "LUN", "ANGL")


@dataclass(frozen=True)
class GensecOrientation:
    """How a GENSEC is turned so E3D draws the profile where adapy does.

    ``ydir`` is the SPINE's YDIR (world), ``lmirr`` the GENSEC's LMIRR, ``jusline`` a JUSLINE the
    profile family needs (``None``: the beam's own justification decides)."""

    ydir: np.ndarray
    lmirr: bool = False
    jusline: str | None = None
    #: Where the spine runs, both ends (model units), when that is not the node points: the
    #: catalogue drawing's JUSLINE placed so the profile is drawn where adapy draws it
    #: (:func:`ada.cadit.e3d.gensec_profile.spine_points`). None: the node points.
    spine: tuple | None = None


def gensec_orientation(beam: Beam, gtype: str | None = None) -> GensecOrientation:
    """The FALLBACK orientation, by GTYPE, for a section whose catalogue drawing is not known.

    A catalogue entry's own drawing decides when there is one (:mod:`ada.cadit.e3d.gensec_profile`):
    catalogues draw one GTYPE opposite ways (a bulb flat's bulb at +Y in some, at -Y in others) and
    do not all have the p-lines named below, so this rule is right only for catalogues drawn as the
    ones it was measured on, and the macro's header says when it was used.

    E3D's section frame of a GENSEC (the POINSP's WTRANS rows): Z runs from the first POINSP to
    the second, Y is the SPINE's YDIR (square to Z) turned by BANG, and X = Y x Z. With LMIRR the
    profile is mirrored in X. adapy places a profile point (u, v) at ``u * yvec + v * up`` with
    ``yvec = up x xvec``, so YDIR = ``up`` at BANG 0 makes E3D's (X, Y) adapy's (yvec, up): a
    symmetric profile, a channel (web at -X, flanges to +X in both) and an angle need nothing else.

    adapy's ANGULAR outline (an angle and a bulb flat alike) has its web at u = 0..t_w and its
    flange / bulb at the -up end, reaching to +yvec. In E3D (measured on the outlines E3D's own
    geometry engine draws for some 27 000 angles and 5 800 bulb flats, in their WTRANS frame,
    LMIRR false; with LMIRR true each is the mirror image in X):

    - an angle's flange is at -Y and reaches to +X -- adapy's outline as it is: YDIR ``up``, and the
      line on the web tip at the back of the web, ``LTOP``;
    - a bulb flat's bulb is at +Y and reaches to +X -- adapy's outline reflected in depth, which no
      roll gives. YDIR ``-up`` puts the bulb at -up and X at -yvec; LMIRR mirrors it back to +yvec.
      The line on the web tip at the back of the web is then ``LBOT`` (an L / R line follows LMIRR).

    The ``bangle 180`` written for every ANGULAR profile before had the bulb flat's bulb at the
    right end but on the wrong side of the web, and an angle rolled 180 degrees.
    """
    up = np.asarray(beam.up, dtype=float)
    if beam.section.type != BaseTypes.ANGULAR:
        return GensecOrientation(ydir=up)
    g = (gtype or "").strip().upper()
    if g in BULB_FLAT_GTYPES:
        bulb = True
    elif g in ANGLE_GTYPES:
        bulb = False
    else:
        bulb = beam.section.name.strip().upper().startswith("HP")
    if bulb:
        return GensecOrientation(ydir=-up, lmirr=True, jusline="LBOT")
    return GensecOrientation(ydir=up, jusline="LTOP")


def _gtype_from_section(sec_key: str) -> str:
    """
    Extract the leading letters before the first digit. For example,
    "HEA220" --> "HEA", "IPE300" --> "IPE", "SHS150x10" --> "SHS"
    """
    return re.match(r"[A-Za-z]+", sec_key).group(0).upper()


#: The PLOOP justification the macro writes: the loop's plane is the plate's BOTTOM face (adapy's
#: plate occupies [0, t] along +normal from its outline). E3D's TOP / UTOP put the steel on the other
#: side of the plane, a whole thickness away.
PANEL_SJUS = "UBOT"


def _plate_vertices(plate: Plate) -> list[str]:
    """
    Return (list_of_E-N-U_strings, thickness_mm) for the given plate.
    """
    # vertices
    verts: list[Point] = plate.poly.points2d

    # enforce CCW order about the panel's Z (the plate's local 2D frame) so SJUS reads the same everywhere
    verts_ccw = list(verts) if _area_2d_z(verts) >= 0 else list(reversed(verts))

    return [_coord_e_n_u(v, plate.units) for v in verts_ccw]


def _plate_fillets(plate: Plate) -> list[float]:
    """Per vertex, in the order :func:`_plate_vertices` writes them, the rounding of the outline at
    that vertex (mm; 0 for a sharp corner): the plate's ``poly.radiis``, a vertex's arc as E3D's
    PAVERT ``FRAD`` (a negative one rounds the other way, as the source gave it). An outline with
    arcs written without them came out as the straight polygon of its vertices."""
    verts = plate.poly.points2d
    radii = getattr(plate.poly, "radiis", None) or {}
    scale = _MM if plate.units == Units.M else 1.0
    r = [float(radii.get(i, 0.0) or 0.0) * scale for i in range(len(verts))]
    return r if _area_2d_z(verts) >= 0 else list(reversed(r))


def _area_2d_z(nodes: list[Node | Point]) -> float:
    """Signed area of the polygon projected to the EN-plane."""
    a = 0.0
    for i, v in enumerate(nodes):
        x1, y1 = v[0], v[1]
        x2, y2 = nodes[(i + 1) % len(nodes)][0], nodes[(i + 1) % len(nodes)][1]
        a += x1 * y2 - x2 * y1
    return a / 2


def walk_hierarchy(part: Part) -> Iterable[Part]:
    yield part
    for child in getattr(part, "parts", {}).values():
        yield from walk_hierarchy(child)


def _geometry_children(node: Part):
    """Yield Beam/Plate objects that are **direct** children of *node*."""
    for beam in getattr(node, "beams", []):
        yield beam
    for plate in getattr(node, "plates", []):
        yield plate


def panel_section_key(plate: Plate) -> str:
    """The key a panel's SPREF is looked up by: ``PL<thickness in whole mm>``, e.g. ``PL10``."""
    pl_thick_mm = int(plate.t * _MM) if plate.units == Units.M else int(plate.t)
    return f"PL{pl_thick_mm:02d}"


@dataclass(frozen=True)
class E3DUnmapped:
    """A reference the strict writer could not resolve: no map entry and no catalogue ref.

    ``kind`` is ``beam_section``, ``beam_gtype``, ``panel_section``, ``beam_material`` or
    ``panel_material``; ``key`` is what the matching map is keyed by (section name, ``PL<mm>``,
    material name); ``example`` names the first object that needed it."""

    kind: str
    key: str
    example: str


class E3DUnmappedError(ValueError):
    """A strict :class:`E3DWriter` met references it could not resolve. ``unmapped`` lists each
    (kind, key) once, so a caller can ask for every missing override in one go."""

    def __init__(self, unmapped: list[E3DUnmapped]):
        self.unmapped = unmapped
        listed = ", ".join(f"{u.kind} {u.key!r}" for u in unmapped[:10])
        more = f" (+{len(unmapped) - 10} more)" if len(unmapped) > 10 else ""
        super().__init__(f"{len(unmapped)} unmapped E3D reference(s): {listed}{more}")


def _catalogue(obj) -> dict:
    """The ``metadata["catalogue"]`` an object built from a scope catalogue carries (``ada.catalogue``),
    or an empty dict."""
    meta = getattr(obj, "metadata", None) or {}
    entry = meta.get("catalogue") if isinstance(meta, dict) else None
    return entry if isinstance(entry, dict) else {}


def _lookup(mapping, key: str, obj, what: str) -> str | None:
    """A map's answer for ``obj``: a dict's entry for ``key`` (None when it has none), a callable's
    result, or None for no map."""
    if mapping is None:
        return None
    if isinstance(mapping, dict):
        return mapping.get(key)
    if callable(mapping):
        return mapping(obj)
    raise ValueError(f"{what} must be a dict or callable")


@dataclass
class E3DWriter:
    """Writes beams and plates as an E3D macro.

    SPREF / MATREF / GTYPE come, in this order, from the maps (a dict entry or a callable), from the
    catalogue ref an object built from a scope catalogue remembers (``ada.catalogue``: the exact
    reference and the profile's own GTYPE), and last from the object's name (a GTYPE guessed from
    the section name's leading letters). With every section and material from the catalogue, no map
    is needed.

    ``strict`` drops that last, name-based fallback: a reference neither a map nor the catalogue
    gives is collected, and :meth:`write_macro` raises :class:`E3DUnmappedError` listing every one
    of them instead of writing a macro that names specs and materials the project may not have.
    A beam whose SPREF comes from a map takes its GTYPE from ``beam_gtype_map`` (keyed by section
    name) or the catalogue, never from the name, in strict mode."""

    beam_spec_map: dict[str, str] | Callable[[Beam], str] | None = None
    panel_spec_map: dict[str, str] | Callable[[Plate], str] | None = None
    beam_material_map: dict[str, str] | Callable[[Beam], str] | None = None
    panel_material_map: dict[str, str] | Callable[[Plate], str] | None = None
    beam_gtype_map: dict[str, str] | Callable[[Beam], str] | None = None
    #: Per section name, the chosen catalogue entry's drawing of it (its ``geometry``: outline,
    #: p-line points, ``draws_solid``; see :mod:`ada.cadit.e3d.gensec_profile`). It decides YDIR,
    #: LMIRR and JUSLINE; a section without one is oriented by its GTYPE (:func:`gensec_orientation`)
    #: and the macro's header says so.
    beam_geometry_map: dict[str, dict] | Callable[[Beam], dict] | None = None
    strict: bool = False
    root: E3DRoot | None = None
    #: Names already used in the target project, which the macro must not reuse (E3D names are global).
    existing_names: tuple[str, ...] = ()
    #: The design database a SITE the macro creates goes into (``new site /X DB <db>``), e.g. a
    #: deferred database; ``None`` leaves it to E3D's current database. Only a new SITE needs it:
    #: everything below a SITE lives in that SITE's database.
    site_db: str | None = None
    #: Per kind (``tapered_beam``, ``plate_boolean``, ...), the convention an object of that kind is
    #: written by (:mod:`ada.cadit.e3d.emitters`); a kind not named takes the default convention.
    conventions: dict[str, str] = field(default_factory=dict)
    #: Per kind, an emitter given directly; it wins over :attr:`conventions`.
    emitters: dict[str, Callable] = field(default_factory=dict)
    _unmapped: dict[tuple[str, str], E3DUnmapped] = field(default_factory=dict, init=False, repr=False)
    #: Per section name, what the header says about how it was oriented (see :meth:`_orient`).
    _orient_notes: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def _resolve(self, kind: str, key: str, obj, mapped: str | None, catalogued: str | None, fallback: str) -> str:
        """The map's answer, else the catalogue's, else (strict) a recorded miss, else ``fallback``."""
        if mapped or catalogued:
            return mapped or catalogued
        if not self.strict:
            return fallback
        self._unmapped.setdefault((kind, key), E3DUnmapped(kind, key, getattr(obj, "name", "")))
        return f"<unmapped {kind} {key}>"

    def _get_beam_spec(self, beam: Beam) -> str:
        """The beam's SPREF: the map's, else its section's catalogue ref, else the section name."""
        sec_key = beam.section.name
        mapped = _lookup(self.beam_spec_map, sec_key, beam, "beam_spec_map")
        return self._resolve("beam_section", sec_key, beam, mapped, _catalogue(beam.section).get("ref"), sec_key)

    def _get_panel_spec(self, plate: Plate) -> str:
        """The panel's SPREF: the map's (keyed ``PL<thickness mm>``), else the plate's catalogue ref,
        else that key."""
        sec_key = panel_section_key(plate)
        mapped = _lookup(self.panel_spec_map, sec_key, plate, "panel_spec_map")
        return self._resolve("panel_section", sec_key, plate, mapped, _catalogue(plate).get("ref"), sec_key)

    def _get_beam_material(self, beam: Beam) -> str:
        """The beam's MATREF: the map's, else its material's catalogue ref, else the material name."""
        mat_key = beam.material.name
        mapped = _lookup(self.beam_material_map, mat_key, beam, "beam_material_map")
        return self._resolve("beam_material", mat_key, beam, mapped, _catalogue(beam.material).get("ref"), mat_key)

    def _get_panel_material(self, plate: Plate) -> str:
        """The panel's MATREF: the map's, else its material's catalogue ref, else the material name."""
        mat_key = plate.material.name
        mapped = _lookup(self.panel_material_map, mat_key, plate, "panel_material_map")
        return self._resolve("panel_material", mat_key, plate, mapped, _catalogue(plate.material).get("ref"), mat_key)

    def _get_beam_gtype(self, beam: Beam) -> str:
        """The profile's GTYPE: the map's, else as its catalogue states it (a square hollow section
        may well be RHS), else guessed from the section name's leading letters."""
        sec_key = beam.section.name
        mapped = _lookup(self.beam_gtype_map, sec_key, beam, "beam_gtype_map")
        catalogued = _catalogue(beam.section).get("gtype")
        if mapped or catalogued or not self.strict:
            return mapped or catalogued or _gtype_from_section(sec_key)
        return self._resolve("beam_gtype", sec_key, beam, None, None, "")

    def _beam_geometry(self, beam: Beam) -> dict | None:
        """The chosen catalogue entry's drawing of the beam's section: the map's, else the one its
        catalogue ref carries (``ada.catalogue``), else None."""
        sec_key = beam.section.name
        mapped = _lookup(self.beam_geometry_map, sec_key, beam, "beam_geometry_map")
        if isinstance(mapped, dict):
            return mapped
        cat = _catalogue(beam.section).get("geometry")
        return cat if isinstance(cat, dict) else None

    def _orient(self, beam: Beam, gtype: str, spref: str, own_jus: str) -> GensecOrientation:
        """YDIR, LMIRR and JUSLINE from the catalogue entry's drawing (:func:`.gensec_profile.fit_profile`),
        else from the GTYPE (:func:`gensec_orientation`). What was done is noted per section for the
        macro's header: a fallback, a JUSLINE off adapy's node line, an entry that draws nothing."""
        from ada.cadit.e3d.gensec_profile import CatalogueDrawing, fit_profile

        key = beam.section.name
        drawing = CatalogueDrawing.from_dict(self._beam_geometry(beam))
        if drawing is not None and drawing.draws_solid is False:
            self._orient_notes.setdefault(
                key,
                f"WARNING: {spref} draws no solid in E3D (wire lines only, or nothing): every {key} member is invisible",
            )
        fit = fit_profile(beam, drawing, preferred_jusline=own_jus) if drawing is not None else None
        if fit is None:
            if key not in self._orient_notes:
                self._orient_notes[key] = (
                    f"WARNING: {key} ({spref}) is oriented by its GTYPE {gtype}, not by the catalogue's drawing "
                    "(none was given): check its YDIR, LMIRR and JUSLINE in E3D"
                )
            ori = gensec_orientation(beam, gtype)
            if (
                ori.jusline is not None
                and not beam.offset_helper.has_offset_intent()
                and beam_no_offset_reference() == "centroid"
            ):
                # The GTYPE rule's line is the web tip, the profile ORIGIN; a beam that states no offset has
                # its centroid on the node line (``Config().geom_beam_no_offset_reference``): the neutral axis.
                ori = GensecOrientation(ydir=ori.ydir, lmirr=ori.lmirr, jusline="NA")
            if beam.section.type in (BaseTypes.TUBULAR, BaseTypes.CIRCULAR) and (ori.jusline in (None, "NA")):
                # A tube or a round bar is drawn about its centre, on its neutral axis: the spine is the
                # centre line adapy draws, offsets (e1 / e2, a justification) included.
                from ada.api.beams.geom_beams import straight_beam_frame

                frame = straight_beam_frame(beam)
                spine = (np.asarray(frame.origin, dtype=float), np.asarray(frame.end, dtype=float))
                nodes = (np.asarray(beam.n1.p, dtype=float), np.asarray(beam.n2.p, dtype=float))
                if max(float(np.linalg.norm(s - n)) for s, n in zip(spine, nodes)) > 1e-8:
                    ori = GensecOrientation(ydir=ori.ydir, lmirr=ori.lmirr, jusline="NA", spine=spine)
            return ori
        from ada.cadit.e3d.gensec_profile import spine_points

        up = np.asarray(beam.up, dtype=float)
        spine = spine_points(beam, drawing, fit)
        if spine is not None:
            nodes = (np.asarray(beam.n1.p, dtype=float), np.asarray(beam.n2.p, dtype=float))
            moved = max(float(np.linalg.norm(s - n)) for s, n in zip(spine, nodes))
            if moved * (1000.0 if beam.units == Units.M else 1.0) <= 0.01:
                spine = None  # on the node line: the macro keeps the node points as they are
            else:
                self._orient_notes.setdefault(
                    key,
                    f"NOTE: {key} ({spref}): a spine runs off its node line (JUSLINE {fit.jusline}; an offset, or a "
                    "line the catalogue has no p-line for) so the profile is drawn where adapy draws it",
                )
        elif fit.residual_mm is not None and fit.residual_mm > 1.0:
            self._orient_notes.setdefault(
                key,
                f"NOTE: {key} ({spref}): JUSLINE {fit.jusline} is {fit.residual_mm:.0f} mm from adapy's node line "
                "(the catalogue has no p-line there)",
            )
        if fit.jusline is None:
            self._orient_notes.setdefault(
                key, f"NOTE: {key} ({spref}): the catalogue states no p-lines; JUSLINE {own_jus}"
            )
        return GensecOrientation(ydir=fit.up_sign * up, lmirr=fit.lmirr, jusline=fit.jusline, spine=spine)

    def create_beam_pml(self, beam: Beam, name: str | None = None) -> str:
        from ada import Point

        gtype = self._get_beam_gtype(beam)

        matref = self._get_beam_material(beam)
        spref = self._get_beam_spec(beam)
        if hasattr(beam, "sweep_frames"):
            return self._create_sweep_pml(beam, name or e3d_name(beam.name), gtype, matref, spref)

        just = get_justification(beam)  # todo instead use beam.justification ?
        if just == Justification.TOS:
            own_jus = "CTOP"
        elif just == Justification.NA:
            own_jus = "NA"
        else:
            logger.info(f"Unknown Justification: {just}")
            own_jus = "NA"
        ori = self._orient(beam, gtype, spref, own_jus)
        jus_str = ori.jusline or own_jus
        # (A tapered beam reaches here under the ``start_section`` convention, which says so in the
        # header: a GENSEC draws one catalogue profile along its spine. See :mod:`.emitters`.)
        # The spine: the node points, or where the catalogue drawing's JUSLINE must run for the profile
        # to be drawn where adapy draws it (``GensecOrientation.spine``).
        s1, s2 = ori.spine if ori.spine is not None else (beam.n1.p, beam.n2.p)
        origin = _coord_e_n_u(Point(*s1), beam.units)
        start_pos = _coord_e_n_u(Point(0, 0, 0), beam.n1.units)
        end_pos = _coord_e_n_u(Point(*(np.asarray(s2, dtype=float) - np.asarray(s1, dtype=float))), beam.n1.units)

        # PML code to create beam
        lines = [
            f"new GENSEC {name or e3d_name(beam.name)}",
            f"GTYPE {gtype}",
            f"JUSLINE {jus_str}",
            f"MATREF {matref}",
            f"SPREF {spref}",
            f"POSITION {origin}",
            *(["LMIRR TRUE"] if ori.lmirr else []),
            "new SPINE",
            f"ydir {vector_to_orientation(ori.ydir)}",
            "new POINSP",
            f"  POSITION {start_pos}",
            "new POINSP",
            f"  POSITION {end_pos}",
            "\n",
        ]
        cuts = self._member_cuts(beam, name or e3d_name(beam.name), s1, s2, ori.ydir)
        if cuts:
            lines += [cuts, ""]
        return "\n".join(lines)

    def _create_sweep_pml(self, beam, name: str, gtype: str, matref: str, spref: str) -> str:
        """A swept (curved) member as a GENSEC whose spine runs through the sweep's stations
        (``BeamSweep.sweep_frames``: arcs sampled at most 5 degrees apart), one POINSP each. Its
        two ends alone made a straight chord of a bent bar. The profile keeps adapy's frame: on a
        planar path the section axis that is the plane's normal is the spine's YDIR -- its z (adapy's
        up) as it is, its y with the profile turned a quarter (BANG 90). A path that is not planar
        takes the start station's section z as YDIR and says so in the header."""
        from ada import Point

        origins, dir_x, dir_y = beam.sweep_frames()
        pts = np.asarray(origins, dtype=float)
        centred = pts - pts.mean(axis=0)
        _, sv, vt = np.linalg.svd(centred, full_matrices=False)
        span = float(np.linalg.norm(pts.max(0) - pts.min(0))) or 1.0
        planar = sv[-1] <= 1e-6 * span * len(pts) ** 0.5
        if planar:
            # On a planar path one of the section's axes is the plane's normal all along: the YDIR. The
            # section's z (adapy's up) on it: as it is; its y on it: the profile turned a quarter.
            normal = vt[-1]
            sx, sy = np.asarray(dir_x[0], dtype=float), np.asarray(dir_y[0], dtype=float)
            if abs(float(np.dot(sy, normal))) >= abs(float(np.dot(sx, normal))):
                ydir, bang = sy, []
            else:
                ydir, bang = sx, ["BANG 90"]
        else:
            ydir = np.asarray(dir_y[0], dtype=float)
            bang = []
            self._orient_notes.setdefault(
                f"sweep:{beam.name}",
                f"WARNING: {beam.name} is swept along a path that is not planar: its profile is turned by the "
                "start's frame only; check its roll along the path in E3D",
            )
        lines = [
            f"new GENSEC {name}",
            f"GTYPE {gtype}",
            "JUSLINE NA",
            f"MATREF {matref}",
            f"SPREF {spref}",
            f"POSITION {_coord_e_n_u(Point(*pts[0]), beam.units)}",
            *bang,
            "new SPINE",
            f"ydir {vector_to_orientation(ydir)}",
        ]
        for kind, p in self._spine_points(beam, pts):
            rel = f"  POSITION {_coord_e_n_u(Point(*(np.asarray(p, dtype=float) - pts[0])), beam.units)}"
            if kind == "THRU":
                # E3D's own arc: the CURVE's position is a point ON it, between the points around it
                lines += ["new CURVE", "  CURTYP THRU", rel]
            else:
                lines += ["new POINSP", rel]
        lines.append("\n")
        cuts = self._member_cuts(beam, name, pts[0], pts[-1], ydir, stations=pts)
        if cuts:
            lines += [cuts, ""]
        return "\n".join(lines)

    @staticmethod
    def _spine_points(beam, stations) -> list[tuple[str, tuple]]:
        """The spine as E3D draws one: ``("POINSP", p)`` at each leg's ends and ``("THRU", m)``, a
        CURVE at an arc's midpoint, between its two end points -- so E3D draws the exact arc, not
        chords with a mitre at each. The sweep's stations (``stations``, arcs sampled into chords)
        when the directrix is not a run of legs and circular arcs."""
        segs = getattr(getattr(beam, "directrix", None), "segments", None) or []
        names = {type(s).__name__ for s in segs}
        if not segs or not names <= {"Edge", "ArcLine"}:
            return [("POINSP", tuple(p)) for p in stations]
        tol = 1e-9

        def same(a, b) -> bool:
            return float(np.linalg.norm(np.asarray(a, dtype=float) - np.asarray(b, dtype=float))) <= tol

        out: list[tuple[str, tuple]] = [("POINSP", tuple(float(c) for c in segs[0].start))]
        for s in segs:
            if not same(s.start, out[-1][1]):
                out.append(("POINSP", tuple(float(c) for c in s.start)))
            if type(s).__name__ == "ArcLine":
                out.append(("THRU", tuple(float(c) for c in s.midpoint)))
            if not same(s.end, out[-1][1]):
                out.append(("POINSP", tuple(float(c) for c in s.end)))
        return out

    def _member_cuts(self, beam: Beam, name: str, s1, s2, ydir, stations=None) -> str:
        """The beam's cuts (its DIFFERENCE booleans) as the ``beam_boolean`` convention writes each, under
        one datum chain on the GENSEC: JLDATU halfway along the spine, PLDATU on its neutral axis,
        FIXING, TMPL (see :mod:`.emitters`). Empty when the beam has no cut written.

        ``stations``: a curved spine's points in order (a sweep's). E3D places the JLDATU ZDIS ALONG
        the spine and frames the FIXING by the spine's tangent there, so the datum goes at the station
        nearest half the spine's length and the frame takes the tangent at it -- the chord's direction
        turned a bent member's cuts by up to half its bend."""
        from ada.cadit.e3d.emitters import (
            E3DEmitContext,
            member_cut_frame,
            resolve_emitter,
        )

        booleans = getattr(beam, "booleans", None) or []
        if not booleans:
            return ""
        fn = resolve_emitter("beam_boolean", self.conventions, self.emitters)
        if fn is None:
            return ""
        scale = _MM if beam.units == Units.M else 1.0
        if stations is not None and len(stations) > 2:
            pts = np.asarray(stations, dtype=float)
            seg = np.linalg.norm(np.diff(pts, axis=0), axis=1)
            run = np.concatenate([[0.0], np.cumsum(seg)])
            k = int(np.argmin(np.abs(run - run[-1] / 2)))
            k = min(max(k, 1), len(pts) - 2)
            tangent = pts[k + 1] - pts[k - 1]  # the central difference: the arc's tangent at the station
            frame = member_cut_frame(pts[k], pts[k] + tangent, ydir)
            zdis = float(run[k]) * scale
        else:
            frame = member_cut_frame(s1, s2, ydir)
            zdis = float(np.linalg.norm(np.asarray(s2, dtype=float) - np.asarray(s1, dtype=float))) * scale / 2
        ctx = E3DEmitContext(self, name=name, beam=beam, frame=frame)
        negatives = [c for c in (fn(b, ctx) for b in booleans) if c]
        if not negatives:
            return ""
        return "\n".join(
            [
                name,  # back to the GENSEC: its datum chain carries the cuts
                "new JLDATU",
                f"  ZDIS {fmt_mm(zdis)}mm",
                "new PLDATU",
                "  POSL NA",
                "new FIXING",
                "  CUTP U",
                "new TMPL",
                *negatives,
                # back to the member's owner: a TMPL may own a GENSEC or a PANEL, so the next element
                # would otherwise be made inside it
                name,
                "END",
            ]
        )

    def create_plate_pml(self, plate: Plate, name: str | None = None) -> str:
        # Note that PANEL can be created under STRU/FRMW/SBFR level
        matref = self._get_panel_material(plate)
        spref = self._get_panel_spec(plate)
        pl_ori_str = matrix_to_orientation_str(plate.poly.orientation.get_matrix4x4())
        verts_enu = _plate_vertices(plate)

        panel_thick = plate.t * _MM if plate.units == Units.M else plate.t
        panel_pos = _coord_e_n_u(plate.poly.origin, plate.units)

        # PML code to create panel
        lines = [
            f"new PANEL {name or e3d_name(plate.name)}",
            f"POSITION {panel_pos}",
            f"ORI {pl_ori_str}",
            f"SPREF {spref}",
            f"MATREF {matref}",
            "new PLOOP",
            f"HEIG {fmt_mm(panel_thick)}mm",
            # adapy extrudes a plate from its outline along +normal: the steel is [0, t] above the
            # PLOOP's plane, i.e. the plane is the plate's BOTTOM face. E3D draws UTOP as [-t, 0] -- the
            # other side, a whole thickness off (seen in E3D's own RVM of an import: a 8 mm deck plate
            # drawn at z -1300..-1292 for a model plate at -1300..-1308, ORI Z down). UBOT is [0, t].
            f"SJUS {PANEL_SJUS}",
        ]

        fillets = _plate_fillets(plate)
        for i, v in enumerate(verts_enu, start=1):
            frad = fillets[i - 1] if i - 1 < len(fillets) else 0.0
            lines += [
                "NEW PAVERT",
                f"  POS {v}",
                *([f"  FRAD {fmt_mm(frad)}mm"] if abs(frad) > 1e-6 else []),
                "END",
                "",
            ]

        cuts = [c for c in (self._emit_boolean(b, plate) for b in getattr(plate, "booleans", None) or []) if c]
        if cuts:
            # Back from the PLOOP to the PANEL: its negatives are the PANEL's own members.
            lines += ["END", *cuts, ""]
        return "\n".join(lines)

    # ----- conventions (:mod:`ada.cadit.e3d.emitters`) ---------------------------------
    @staticmethod
    def kind_of(obj) -> str | None:
        """The emitter kind of ``obj``: ``beam``, ``tapered_beam`` or ``plate``."""
        from ada import Beam, Plate
        from ada.cadit.e3d.emitters import is_tapered

        if isinstance(obj, Beam):
            return "tapered_beam" if is_tapered(obj) else "beam"
        if isinstance(obj, Plate):
            return "plate"
        return None

    def emit(self, obj, owner: str | None = None, name: str | None = None):
        """What the convention for ``obj``'s kind makes of it: None (the writer's own form), PML text,
        or the adapy objects it is written as (see :mod:`ada.cadit.e3d.emitters`)."""
        from ada.cadit.e3d.emitters import E3DEmitContext, resolve_emitter

        kind = self.kind_of(obj)
        fn = resolve_emitter(kind, self.conventions, self.emitters) if kind else None
        if fn is None:
            return None
        return fn(obj, E3DEmitContext(self, owner=owner, name=name))

    def expanded(self, obj, depth: int = 0) -> list:
        """The objects ``obj`` is written as, after every convention that writes it as others."""
        out = self.emit(obj) if depth < 3 else None
        if isinstance(out, (list, tuple)):
            return [x for sub in out for x in self.expanded(sub, depth + 1)]
        return [obj]

    def _emit_boolean(self, boolean, plate) -> str:
        from ada.cadit.e3d.emitters import E3DEmitContext, resolve_emitter

        fn = resolve_emitter("plate_boolean", self.conventions, self.emitters)
        return (fn(boolean, E3DEmitContext(self, plate=plate)) or "") if fn else ""

    def _write_object(self, obj, name: str, owner: str, namer: E3DNamer, depth: int = 0) -> str:
        """``obj`` as its convention writes it; one written as other objects is marked in the macro
        (``--* <name> is written as ...: <names> *--``) so a reader can put it back together."""
        from ada import Beam, Plate

        out = self.emit(obj, owner=owner, name=name) if depth < 3 else None
        if isinstance(out, str):
            return out
        if isinstance(out, (list, tuple)):
            kind = self.kind_of(obj)
            from ada.cadit.e3d.emitters import DEFAULT_CONVENTIONS

            conv = self.conventions.get(kind) or DEFAULT_CONVENTIONS.get(kind) or "direct"
            names = [namer.take(sub.name, owner) for sub in out]
            parts = [self._write_object(sub, n, owner, namer, depth + 1) for sub, n in zip(out, names)]
            mark = f"--* {name} is written as {kind}={conv}: {' '.join(names)} *--"
            return "\n".join([mark, *parts])
        if isinstance(obj, Beam):
            return self.create_beam_pml(obj, name=name)
        if isinstance(obj, Plate):
            return self.create_plate_pml(obj, name=name)
        logger.warning(f"Unsupported object {type(obj)}")
        return ""

    # ----- hierarchy ----------------------------------------------------------------
    def create_hierarchy(self, placement: E3DPlacement) -> str:
        """Find-or-create one element of the plan, starting from its parent, and leave it as CE.

        The parent is navigated to explicitly, so an element never depends on where the previous
        block left the current element. The root (``create=False``) is only navigated to. A new
        SITE starts from the world and goes into :attr:`site_db` when one is given."""
        level, name = placement.level, placement.name
        if not placement.create:
            return f"--* === {level}: {name} (existing) === *--\n{name}\n\n"
        lvl = level.lower()
        go_parent = f"{placement.parent}\n" if placement.parent else ("/*\n" if level == "SITE" else "")
        within = f" FOR {placement.parent}" if placement.parent else ""
        in_db = f" DB {self.site_db}" if level == "SITE" and self.site_db else ""
        implicit = " (holds the geometry)" if placement.implicit else ""
        return (
            f"--* === {level}: {name}{implicit} === *--\n"
            f"{go_parent}"
            f"var !count COLLECT ALL {level} WITH ( NAME EQ '{name}' ){within}\n"
            "if (!count.Size() EQ 1) then\n"
            f"   $P {lvl} [{name}] exists: adding to it\n"
            f"   !{lvl} = !count[1]\n"
            f"else\n"
            f"   $P {lvl} [{name}] is new: creating it\n"
            f"   new {lvl} {name}{in_db}\n"
            f"   !{lvl} = {name}\n"
            f"endif\n\n"
            f"$!{lvl}\n\n"
        )

    # ----- Write Macro --------------------------------------------------------------

    def placement_plan(self, part: Part, namer: E3DNamer | None = None) -> list[E3DPlacement]:
        """The elements :meth:`write_macro` finds or creates for ``part``, in order (see
        :func:`ada.cadit.e3d.placement.placement_plan`)."""
        return placement_plan(part, self.root, namer=namer or E3DNamer(self.existing_names))

    def write_macro(self, part: Part) -> str:
        """
        Write a macro file for the assembly, element by element of its :meth:`placement_plan`, each
        element's beams and plates right after it. A strict writer raises
        :class:`E3DUnmappedError` with every unresolved reference instead of returning a macro.
        """
        from ada import Beam, Plate

        self._unmapped = {}
        self._orient_notes = {}
        parts_by_path: dict[str, Part] = {}

        def index(p: Part, path: str) -> None:
            parts_by_path[path] = p
            for child in getattr(p, "parts", {}).values():
                index(child, f"{path}/{child.name}" if path else child.name)

        index(part, "")
        where = f" under {e3d_name(self.root.name)}" if self.root else ""
        out: list[str] = [f"--* Macro generated from Assembly {part.name}{where} *--\n"]
        namer = E3DNamer(self.existing_names)
        plan = self.placement_plan(part, namer)
        # Element names share the project's one namespace with the hierarchy's: a name used by more
        # than one beam / plate is qualified by its holder's, like a repeated part name.
        counts: dict[str, int] = {}
        for p in plan:
            if p.beams or p.plates:
                for obj in _geometry_children(parts_by_path[p.path]):
                    counts[e3d_name(obj.name)] = counts.get(e3d_name(obj.name), 0) + 1
        namer.repeated |= {n for n, c in counts.items() if c > 1}
        for placement in plan:
            out.append(self.create_hierarchy(placement))
            if not (placement.beams or placement.plates):
                continue
            for obj in _geometry_children(parts_by_path[placement.path]):
                name = namer.take(obj.name, placement.name)
                if isinstance(obj, (Beam, Plate)):
                    out.append(self._write_object(obj, name, placement.name, namer))
                else:
                    logger.warning(f"Unsupported object {type(obj)}")
        if self._unmapped:
            raise E3DUnmappedError(list(self._unmapped.values()))
        if self._orient_notes:
            out[1:1] = [f"--* {note} *--" for _, note in sorted(self._orient_notes.items())] + [""]
        return "\n".join(out)
