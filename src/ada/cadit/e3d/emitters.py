"""How an object is written into an E3D macro, by convention.

:class:`~ada.cadit.e3d.write_mac.E3DWriter` writes a beam as one GENSEC and a plate as one PANEL with
its PLOOP. Some objects have more than one faithful E3D form, and which one a project uses is its own
convention: a tapered member as a GENSEC of its start section, as stepped GENSECs, or as the plates a
fabricated girder is made of; a hole in a plate as a negative primitive under the PANEL, or as a
catalogue fitting. An **emitter** writes one object one way, and the writer picks it per **kind**:

=================  ===============================================  =============================
kind               the object                                       built-in conventions
=================  ===============================================  =============================
``beam``           a straight beam of one section                   (none: the writer's GENSEC)
``tapered_beam``   a beam whose end section differs (a taper)       ``start_section`` (default),
                                                                    ``segments``
``plate``          a plate                                          (none: the writer's PANEL)
``plate_boolean``  one boolean (a cut) of a plate                   ``negatives`` (default),
                                                                    ``none``
``beam_boolean``   one boolean (a cut) of a beam                    ``fixing`` (default),
                                                                    ``none``
=================  ===============================================  =============================

An emitter is ``emitter(obj, ctx) -> None | str | list``:

- ``None``: the writer's own form (a convention may decline an object it cannot write);
- a ``str``: the PML lines for the object, written as they are;
- a ``list`` of adapy objects (beams, plates): the object is written as those, each named by the
  writer's namer and written by the emitter of its own kind. :func:`ada.cadit.e3d.needs.e3d_needs`
  given the writer lists what those objects need from the catalogue, so a convention that writes a
  girder as plates asks for the plate thicknesses.

:func:`register_emitter` adds a convention (a project's own lives in the project's code, not here);
``E3DWriter.conventions`` picks one per kind, ``E3DWriter.emitters`` gives an emitter directly.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

from ada.base.units import Units

if TYPE_CHECKING:
    from ada import Beam, Plate
    from ada.cadit.e3d.write_mac import E3DWriter

Emitter = Callable[[Any, "E3DEmitContext"], "str | Sequence[Beam | Plate] | None"]

KINDS = ("beam", "tapered_beam", "plate", "plate_boolean", "beam_boolean")

#: The convention used for a kind :attr:`E3DWriter.conventions` does not name.
DEFAULT_CONVENTIONS: dict[str, str] = {
    "tapered_beam": "start_section",
    "plate_boolean": "negatives",
    "beam_boolean": "fixing",
}

_REGISTRY: dict[tuple[str, str], Emitter] = {}

_MM = 1_000.0


@dataclass
class E3DEmitContext:
    """What an emitter may use besides the object: the writer (its maps, its ``create_*_pml``), the
    E3D element the object goes under and the name the writer gives it (both None when the writer
    only asks what the object needs, :func:`~ada.cadit.e3d.needs.e3d_needs`), for a
    ``plate_boolean`` the plate it cuts, and for a ``beam_boolean`` the beam it cuts with its cuts'
    frame (:func:`member_cut_frame`, columns X, Y, Z)."""

    writer: E3DWriter
    owner: str | None = None
    name: str | None = None
    plate: Plate | None = None
    beam: Beam | None = None
    frame: np.ndarray | None = None

    def note(self, key: str, text: str) -> None:
        """A line for the macro's header (once per ``key``)."""
        self.writer._orient_notes.setdefault(key, text)


def register_emitter(kind: str, convention: str, emitter: Emitter | None = None):
    """Make ``emitter`` the ``convention`` for ``kind``; usable as a decorator."""
    if kind not in KINDS:
        raise ValueError(f"unknown E3D emitter kind {kind!r}; one of {', '.join(KINDS)}")

    def add(fn: Emitter) -> Emitter:
        _REGISTRY[(kind, convention)] = fn
        return fn

    return add if emitter is None else add(emitter)


def conventions_for(kind: str) -> list[str]:
    """The conventions registered for ``kind``."""
    return sorted(c for k, c in _REGISTRY if k == kind)


def resolve_emitter(
    kind: str, conventions: dict[str, str] | None, emitters: dict[str, Emitter] | None
) -> Emitter | None:
    """The emitter for ``kind``: one given directly, else the convention's (named, else the default);
    None when neither names one. An unknown convention is an error, not a silent default."""
    if emitters and emitters.get(kind) is not None:
        return emitters[kind]
    name = (conventions or {}).get(kind) or DEFAULT_CONVENTIONS.get(kind)
    if name is None:
        return None
    fn = _REGISTRY.get((kind, name))
    if fn is None:
        have = ", ".join(conventions_for(kind)) or "none"
        raise ValueError(f"no E3D convention {name!r} for {kind} (registered: {have})")
    return fn


def is_tapered(beam) -> bool:
    """The beam's end section differs from its start section."""
    taper = getattr(beam, "taper", None)
    return taper is not None and taper is not beam.section and getattr(taper, "name", None) != beam.section.name


# ------------------------------------------------------------------------------- tapered_beam


@register_emitter("tapered_beam", "start_section")
def _start_section(beam, ctx: E3DEmitContext):
    """One GENSEC of the start section along the whole member (the writer's own form): the taper is
    lost, and the header says so."""
    ctx.note(
        f"{beam.section.name}->{beam.taper.name}",
        f"WARNING: tapered {beam.section.name} -> {beam.taper.name} is written with its START section along its "
        "whole length: a GENSEC draws one profile, so the taper is lost (convention tapered_beam=start_section)",
    )
    return None


@register_emitter("tapered_beam", "segments")
def _segments(beam, ctx: E3DEmitContext):
    """Two GENSECs, stepped: the first half of the member in its start section, the second half in its
    end section, offsets taken halfway. Both are catalogue sections the import already maps."""
    from ada import Beam

    p1 = np.asarray(beam.n1.p, dtype=float)
    p2 = np.asarray(beam.n2.p, dtype=float)
    mid = (p1 + p2) / 2
    e1 = None if beam.e1 is None else np.asarray(beam.e1, dtype=float)
    e2 = None if beam.e2 is None else np.asarray(beam.e2, dtype=float)
    em = (
        None
        if e1 is None and e2 is None
        else ((np.zeros(3) if e1 is None else e1) + (np.zeros(3) if e2 is None else e2)) / 2
    )
    common = dict(mat=beam.material, up=beam.up, units=beam.units)
    just = getattr(beam, "justification", None)
    if just is not None:
        common["justification"] = just
    ctx.note(
        f"{beam.section.name}->{beam.taper.name}",
        f"NOTE: tapered {beam.section.name} -> {beam.taper.name} is written as two stepped GENSECs, half each "
        "(convention tapered_beam=segments)",
    )
    return [
        Beam(f"{beam.name}-S1", p1, mid, sec=beam.section, e1=e1, e2=em, **common),
        Beam(f"{beam.name}-S2", mid, p2, sec=beam.taper, e1=em, e2=e2, **common),
    ]


# ------------------------------------------------------------------------------ plate_boolean


@register_emitter("plate_boolean", "none")
def _no_booleans(boolean, ctx: E3DEmitContext):
    ctx.note("plate_boolean=none", "NOTE: plate cut-outs are not written (convention plate_boolean=none)")
    return ""


def _plate_frame(plate):
    """(to_local(p_world) -> plate-local mm, rotation world -> local) of the PANEL the writer writes."""
    origin = np.asarray(plate.poly.origin, dtype=float)
    rot = np.asarray(plate.poly.orientation.get_matrix4x4(), dtype=float)[:3, :3]  # columns: local axes
    inv_world = None
    mp = plate.world_matrix()
    if mp is not None:
        inv_world = np.linalg.inv(np.asarray(mp, dtype=float))
    scale = _MM if plate.units == Units.M else 1.0

    def point(p_world):
        p = np.asarray(p_world, dtype=float)
        if inv_world is not None:
            p = (inv_world @ np.append(p, 1.0))[:3]
        return rot.T @ (p - origin) * scale

    def direction(d_world):
        d = np.asarray(d_world, dtype=float)
        if inv_world is not None:
            d = inv_world[:3, :3] @ d
        d = rot.T @ d
        return d / np.linalg.norm(d)

    return point, direction


def _ori(x: np.ndarray, z: np.ndarray) -> str:
    from ada.cadit.e3d.write_mac import matrix_to_orientation_str

    z = z / np.linalg.norm(z)
    x = x - np.dot(x, z) * z
    if np.linalg.norm(x) < 1e-9:
        x = np.array([1.0, 0.0, 0.0]) if abs(z[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        x = x - np.dot(x, z) * z
    x = x / np.linalg.norm(x)
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2] = x, np.cross(z, x), z
    return matrix_to_orientation_str(m)


def _pos(p: np.ndarray) -> str:
    from ada.cadit.e3d.write_mac import fmt_mm

    return f"E {fmt_mm(p[0])}mm N {fmt_mm(p[1])}mm U {fmt_mm(p[2])}mm"


@register_emitter("plate_boolean", "negatives")
def _negatives(boolean, ctx: E3DEmitContext):
    """A cut as E3D's negative primitive under the PANEL, the solid exactly as modelled: a cylinder
    as NCYL, a box as NBOX, an extrusion as NXTR with its LOOP. Positions and orientations are in the
    PANEL's own frame, which is what an element under a PANEL is placed in."""
    plate = ctx.plate
    if not _cut_written(boolean, plate.name, ctx):
        return ""
    point, direction = _plate_frame(plate)
    return _negative_pml(boolean.primitive, point, direction, _MM if plate.units == Units.M else 1.0)


def _cut_written(boolean, host: str, ctx: E3DEmitContext) -> bool:
    """The boolean is a cut E3D has a negative primitive for; else the header says why it is left out."""
    from ada import PrimBox, PrimCyl, PrimExtrude
    from ada.geom.booleans import BoolOpEnum

    prim = boolean.primitive
    what = f"{host}: {type(prim).__name__} {prim.name}"
    if boolean.bool_op != BoolOpEnum.DIFFERENCE:
        ctx.note(
            f"bool:{what}", f"WARNING: {what} is a {boolean.bool_op} boolean: only cuts are written; it is left out"
        )
        return False
    from ada import PrimRevolve

    if isinstance(prim, PrimRevolve) and abs(float(prim.revolve_angle) - 360.0) > 1e-6:
        ctx.note(
            f"bool:{what}", f"WARNING: {what}: a revolve of less than a full turn is not written; the cut is left out"
        )
        return False
    if not isinstance(prim, (PrimCyl, PrimBox, PrimExtrude, PrimRevolve)):
        ctx.note(f"bool:{what}", f"WARNING: {what}: no E3D negative for this primitive; the cut is left out")
        return False
    return True


def _negative_pml(prim, point, direction, scale: float, pos_suffix: str = "", extra: tuple[str, ...] = ()) -> str:
    """The negative primitive for ``prim`` (a PrimCyl, PrimBox or PrimExtrude): ``point`` maps a model
    point to the position written (mm), ``direction`` a model direction to the frame the ORI is
    written in; ``pos_suffix`` follows the position (``WRT /*``), ``extra`` are further attribute
    lines. Ends back at the owner."""
    from ada import PrimBox, PrimCyl, PrimRevolve
    from ada.cadit.e3d.write_mac import fmt_mm

    if isinstance(prim, PrimRevolve):
        return _negative_revolution(prim, point, direction, scale, pos_suffix, extra)
    g = prim.solid_geom().geometry
    m = prim.world_matrix()

    def world(p):
        p = np.asarray(p, dtype=float)
        return p if m is None else (np.asarray(m, dtype=float) @ np.append(p, 1.0))[:3]

    def wdir(d):
        d = np.asarray(d, dtype=float)
        return d if m is None else np.asarray(m, dtype=float)[:3, :3] @ d

    loc = np.asarray(g.position.location, dtype=float)
    z_w = np.asarray(g.position.axis, dtype=float)
    x_w = np.asarray(g.position.ref_direction, dtype=float)
    z_l, x_l = direction(wdir(z_w)), direction(wdir(x_w))
    extra_lines = [f"  {e}" for e in extra]
    if isinstance(prim, PrimCyl):
        h = float(g.height)
        centre = point(world(loc + z_w / np.linalg.norm(z_w) * h / 2))
        return "\n".join([
            "new NCYL",
            f"  DIAM {fmt_mm(2 * float(g.radius) * scale)}mm",
            f"  HEIG {fmt_mm(h * scale)}mm",
            *extra_lines,
            f"  ORI {_ori(x_l, z_l)}",
            f"  POS {_pos(centre)}{pos_suffix}",
            "END",
        ])  # fmt: skip
    if isinstance(prim, PrimBox):
        zn = z_w / np.linalg.norm(z_w)
        xn = x_w / np.linalg.norm(x_w)
        yn = np.cross(zn, xn)
        lx, ly, lz = float(g.x_length), float(g.y_length), float(g.z_length)
        centre = point(world(loc + xn * lx / 2 + yn * ly / 2 + zn * lz / 2))
        return "\n".join([
            "new NBOX",
            f"  XLEN {fmt_mm(lx * scale)}mm",
            f"  YLEN {fmt_mm(ly * scale)}mm",
            f"  ZLEN {fmt_mm(lz * scale)}mm",
            *extra_lines,
            f"  ORI {_ori(x_l, z_l)}",
            f"  POS {_pos(centre)}{pos_suffix}",
            "END",
        ])  # fmt: skip
    # PrimExtrude: its profile in its own frame (origin, xdir, normal), extruded along the normal
    lines = [
        "new NXTR",
        f"  HEIG {fmt_mm(float(prim.extrude_depth) * scale)}mm",
        *extra_lines,
        f"  ORI {_ori(x_l, z_l)}",
        f"  POS {_pos(point(world(loc)))}{pos_suffix}",
        "new LOOP",
    ]
    for p in prim.poly.points2d:
        lines += [
            "new VERT",  # a LOOP's vertex (a PLOOP's is a PAVERT)
            f"  POS E {fmt_mm(float(p[0]) * scale)}mm N {fmt_mm(float(p[1]) * scale)}mm U 0mm",
            *([f"  FRAD {fmt_mm(float(p[2]) * scale)}mm"] if len(p) > 2 and p[2] else []),
            "END",
        ]
    lines += ["END", "END"]
    return "\n".join(lines)


def _negative_revolution(
    prim, point, direction, scale: float, pos_suffix: str = "", extra: tuple[str, ...] = ()
) -> str:
    """A full-turn PrimRevolve as E3D's NREV: its LOOP's outline (x ALONG the NREV's local X, y out
    from it) revolved about local X. adapy's profile lies in its plane (``xdir`` radial, ``normal x
    xdir`` along the axis it turns about), so the NREV's X is that axis, its Y the profile's xdir, and
    each vertex ``(u, v)`` of the profile is written ``(v, u)``."""
    from ada.cadit.e3d.write_mac import fmt_mm

    poly = prim.poly
    m = prim.world_matrix()
    rot = np.eye(3) if m is None else np.asarray(m, dtype=float)[:3, :3]

    def world(p):
        p = np.asarray(p, dtype=float)
        return p if m is None else (np.asarray(m, dtype=float) @ np.append(p, 1.0))[:3]

    xdir = rot @ np.asarray(poly.xdir, dtype=float)
    normal = rot @ np.asarray(poly.normal, dtype=float)
    axis = np.cross(normal, xdir)
    x_l, y_l = direction(axis), direction(xdir)
    z_l = np.cross(x_l, y_l)
    lines = [
        "new NREV",
        "  ANGL 360",
        *[f"  {e}" for e in extra],
        f"  ORI {_ori(x_l, z_l)}",
        f"  POS {_pos(point(world(poly.origin)))}{pos_suffix}",
        "new LOOP",
    ]
    for p in poly.points2d:
        lines += [
            "new VERT",
            f"  POS E {fmt_mm(float(p[1]) * scale)}mm N {fmt_mm(float(p[0]) * scale)}mm U 0mm",
            "END",
        ]
    lines += ["END", "END"]
    return "\n".join(lines)


# ------------------------------------------------------------------------------- beam_boolean

#: The attributes a member cut's negative primitive carries. ``NAPP 2`` is what makes the negative cut
#: the GENSEC two levels above its template (the FIXING's datum chain); without it the cut is stored
#: but no geometry is cut. ``OBST 2`` and ``LEVE 0 10``: a hard obstruction, drawn at every level.
MEMBER_CUT_ATTRIBUTES = ("LEVE 0 10", "OBST 2", "NAPP 2")


def member_cut_frame(spine_start, spine_end, ydir) -> np.ndarray:
    """The frame a member cut's FIXING (and its TMPL) has under a GENSEC, as columns (X, Y, Z):
    Y along the member (first POINSP to second), Z the spine's YDIR made square to it (the member's
    roll, BANG, does not turn it), X = Y x Z. A negative's ORI is written in this frame."""
    y = np.asarray(spine_end, dtype=float) - np.asarray(spine_start, dtype=float)
    y = y / np.linalg.norm(y)
    z = np.asarray(ydir, dtype=float)
    z = z - np.dot(z, y) * y
    if np.linalg.norm(z) < 1e-9:  # YDIR along the member: any square direction will do
        z = np.array([0.0, 0.0, 1.0]) if abs(y[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        z = z - np.dot(z, y) * y
    z = z / np.linalg.norm(z)
    return np.column_stack([np.cross(y, z), y, z])


@register_emitter("beam_boolean", "none")
def _no_member_cuts(boolean, ctx: E3DEmitContext):
    ctx.note("beam_boolean=none", "NOTE: member cuts are not written (convention beam_boolean=none)")
    return ""


@register_emitter("beam_boolean", "fixing")
def _member_cut(boolean, ctx: E3DEmitContext):
    """A cut of a member as the negative primitive E3D cuts a GENSEC with: under a TMPL of a FIXING
    on the member's datum chain (JLDATU > PLDATU > FIXING > TMPL, which the writer opens once per
    member), with :data:`MEMBER_CUT_ATTRIBUTES`. Its position is written in world coordinates
    (``WRT /*``), its orientation in the FIXING's frame (:func:`member_cut_frame`)."""
    beam = ctx.beam
    if not _cut_written(boolean, beam.name, ctx):
        return ""
    rot = ctx.frame
    inv_world = None
    mb = beam.world_matrix()
    if mb is not None:
        inv_world = np.linalg.inv(np.asarray(mb, dtype=float))
    scale = _MM if beam.units == Units.M else 1.0

    def point(p_world):
        p = np.asarray(p_world, dtype=float)
        if inv_world is not None:
            p = (inv_world @ np.append(p, 1.0))[:3]
        return p * scale

    def direction(d_world):
        d = np.asarray(d_world, dtype=float)
        if inv_world is not None:
            d = inv_world[:3, :3] @ d
        d = rot.T @ d
        return d / np.linalg.norm(d)

    return _negative_pml(boolean.primitive, point, direction, scale, " WRT /*", MEMBER_CUT_ATTRIBUTES)
