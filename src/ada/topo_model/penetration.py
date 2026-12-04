"""Penetration details where routed systems cross walls/floors.

The generic crossing geometry (:class:`~ada.topology.design_rules.Penetration`
and :func:`~ada.topology.design_rules.find_face_crossings`) lives in
``ada.topology`` and is re-exported here for backward compatibility.

This module supplies the *detail standard*: ``standard_penetration_modeller``
turns a crossing into a detail part keyed on the routing type — a process (pipe)
run gets a round sleeve + circular hole; a cable-tray/duct run gets a RECTANGULAR
frame + hole sized to the run's cross-section (width x height) plus a per-side
tolerance, oriented width along the lateral axis and height along the vertical —
and cuts the through-hole in the crossed face's built wall plate
(``face.associated_part``). ``standard_design_rules`` bundles it into a ready
:class:`~ada.topology.design_rules.DesignRules` for the engine.

``PenetrationBlueprintBase`` / ``StandardPenetrations`` remain as the subclass-
based scaffold for callers that build penetrations directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

import ada
from ada.topology import BlueprintBase
from ada.topology.design_rules import DesignRules, Penetration, find_face_crossings

from ._geometry import frame_axes

if TYPE_CHECKING:
    from ada.api.systems.base import System
    from ada.topology.graph import GraphFace

__all__ = [
    "Penetration",
    "PipePenetrationDetail",
    "PlateCrossing",
    "find_plate_crossings",
    "pipe_penetration",
    "plate_penetrations",
    "PenetrationBlueprintBase",
    "StandardPenetrations",
    "find_face_crossings",
    "standard_penetration_modeller",
    "standard_design_rules",
]

# Standard detail dimensions (metres). Kept module-level so both the modeller
# function and StandardPenetrations share one source of truth.
_SLEEVE_CLEARANCE = 0.02
_SLEEVE_WT = 8e-3
_DEPTH = 0.3
_CABLE_BLOCK_SIZE = 0.3
_DUCT_FRAME_SIZE = 0.45
# Per-side tolerance (metres) added around a tray/duct's true cross-section when
# cutting its RECTANGULAR through-hole (width + 2*tol by height + 2*tol). Module
# level so callers can override the default via the modeller/ruleset kwargs.
_TRAY_DUCT_CLEARANCE = 0.02
# Visible transit-frame rim (metres) grown around the rectangular hole so the
# detail part reads as a framed opening rather than sitting flush with the cut.
_FRAME_RIM = 0.05


def _rect_section_wh(system) -> tuple[float, float]:
    """The routed run's rectangular cross-section ``(width, height)`` in metres:
    a duct uses ``duct_width/duct_height``; a cable/electrical tray uses
    ``tray_width/tray_height``. Falls back to the legacy fixed block/frame size
    when a section attribute is absent."""
    from ada.api.systems.base import DuctSystem

    if isinstance(system, DuctSystem):
        w = float(getattr(system, "duct_width", _DUCT_FRAME_SIZE))
        h = float(getattr(system, "duct_height", _DUCT_FRAME_SIZE))
    else:  # CableSystem / ElectricalSystem tray
        w = float(getattr(system, "tray_width", _CABLE_BLOCK_SIZE))
        h = float(getattr(system, "tray_height", _CABLE_BLOCK_SIZE))
    return w, h


def _crossing_legs(routed_path, point) -> tuple:
    """``(tangent, feed_dir)`` for a crossing: the unit direction of the polyline
    segment the point lies on (the run's travel through the face), and the unit
    direction of the horizontal leg *feeding* that segment. The feed leg is the
    nearest horizontal segment walking OUTWARD from the crossing segment in path
    order — NOT the globally nearest by midpoint, which can pick a parallel leg
    elsewhere in the run. On a riser through a deck the tray/duct is framed off this
    adjacent leg (routes are twist-free, so both sides of the riser share it), so it
    fixes both the cut orientation and the profile-centroid shift. Either element is
    ``None`` when the path is empty / has no horizontal leg."""
    if not routed_path:
        return None, None
    pts = [np.asarray(tuple(p), dtype=float) for p in routed_path]
    x = np.asarray(tuple(point), dtype=float)
    segs = list(zip(pts[:-1], pts[1:]))

    ci, t, best = None, None, float("inf")
    for i, (a, b) in enumerate(segs):
        d = b - a
        length = float(np.linalg.norm(d))
        if length < 1e-9:
            continue
        u = float(np.clip((x - a) @ d / (d @ d), 0.0, 1.0))
        dist = float(np.linalg.norm(a + u * d - x))
        if dist < best:
            best, ci, t = dist, i, d / length
    if ci is None:
        return None, None

    def _hdir(seg):
        d = seg[1] - seg[0]
        if abs(d[2]) <= 1e-6 and np.linalg.norm(d[:2]) > 1e-9:
            return d / np.linalg.norm(d)
        return None

    feed = _hdir(segs[ci])  # the crossing segment itself, if it's horizontal (a wall)
    if feed is None:  # a riser: take the nearest horizontal leg adjacent in path order
        for off in range(1, len(segs) + 1):
            for j in (ci - off, ci + off):
                if 0 <= j < len(segs):
                    h = _hdir(segs[j])
                    if h is not None:
                        feed = h
                        break
            if feed is not None:
                break
    return t, feed


def _feed_axis(routed_path, point) -> int | None:
    """The dominant horizontal axis (0=X, 1=Y) of the leg feeding the crossing. On a
    riser the tray keeps its width (lateral) perpendicular to this leg and its
    opening/height along it, so the deck cutout is oriented from it. ``None`` when
    the run has no horizontal leg."""
    _t, feed = _crossing_legs(routed_path, point)
    return None if feed is None else int(np.argmax(np.abs(feed[:2])))


def _crossing_up(system, point) -> np.ndarray:
    """The run's profile local +y (its "up" / opening direction) at a crossing,
    computed like the sweep framing (``dir_x = tangent x world-up``,
    ``dir_y = dir_x x tangent``; on a vertical riser the lateral comes from the
    feeding horizontal leg). Used to shift a cut onto the profile centroid — an open
    cable tray sits ENTIRELY on the +y side of its directrix (web on the route,
    opening up), so its hole must move half a tray-height that way to line up with
    the tray body. Falls back to +Z."""
    up = np.array([0.0, 0.0, 1.0])
    t, feed = _crossing_legs(getattr(system, "routed_path", None), point)
    if t is None:
        return up
    lat = np.cross(t, up)
    if np.linalg.norm(lat) < 1e-6:  # vertical (deck) crossing: lateral from the feed leg
        if feed is None:
            return up
        lat = np.cross(feed, up)
    lat = lat / np.linalg.norm(lat)
    dy = np.cross(lat, t)
    ndy = float(np.linalg.norm(dy))
    return dy / ndy if ndy > 1e-9 else up


def _rect_axes(n: np.ndarray, feed_axis: int | None = None) -> tuple[int, int]:
    """The rectangular hole's ``(width_axis, height_axis)`` from the (axis-aligned)
    face normal: WIDTH along the horizontal lateral axis, HEIGHT along the vertical
    (so a tray/duct opening is wider than tall). On a floor/roof crossing (vertical
    normal) the run travels through the deck, so its HEIGHT/opening follows the
    feeding horizontal leg (``feed_axis``); see :func:`ada.topo_model._geometry.frame_axes`."""
    return frame_axes(int(np.argmax(np.abs(n))), feed_axis)


def _cut_wall_hole(pen: Penetration, hole: ada.Shape) -> None:
    """Cut the through-opening in the crossed face's built wall plate(s), when
    the face carries one (``face.associated_part``)."""
    wall_part = pen.face.associated_part
    if wall_part is None:
        return
    for pl in wall_part.get_all_physical_objects(by_type=ada.Plate):
        pl.add_boolean(hole)


@dataclass(frozen=True)
class PipePenetrationDetail:
    """How a pipe passes through a steel plate (a deck or a bulkhead): a round hole, a welded
    sleeve (spigot) through it and, for a larger hole, a compensation collar (an annular doubler
    welded round the sleeve) -- the usual detail for a pipe through stiffened plating.

    All lengths in metres. ``None`` derives the value from the pipe and the plate:

    * hole radius = pipe outside radius + ``clearance``;
    * sleeve wall = the plate thickness, at least 6 mm; it stands ``sleeve_projection`` proud of
      each face of the plate;
    * collar (only for a hole of diameter >= ``collar_min_hole``): width = half the hole diameter,
      at least 50 mm, thickness = the plate thickness, on the plate's stiffened side (so the other
      face -- a floor's walking surface -- stays flush).
    """

    clearance: float = 0.02
    sleeve: bool = True
    sleeve_wt: float | None = None
    sleeve_projection: float = 0.05
    collar_min_hole: float = 0.1
    collar_width: float | None = None
    collar_thickness: float | None = None

    @classmethod
    def from_options(cls, options: dict | None) -> "PipePenetrationDetail":
        """From ``doc["penetration"]``: the fields above by name; anything else is ignored."""
        if not isinstance(options, dict):
            return cls()
        names = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in options.items() if k in names})

    def hole_radius(self, pipe_radius: float) -> float:
        return float(pipe_radius) + float(self.clearance)

    def sleeve_wall(self, plate_t: float) -> float:
        return float(self.sleeve_wt) if self.sleeve_wt is not None else max(float(plate_t), 0.006)

    def has_collar(self, pipe_radius: float) -> bool:
        return 2.0 * self.hole_radius(pipe_radius) >= float(self.collar_min_hole)

    def collar_outer_radius(self, pipe_radius: float, plate_t: float) -> float:
        hole_r = self.hole_radius(pipe_radius)
        inner = hole_r + (self.sleeve_wall(plate_t) if self.sleeve else 0.0)
        width = float(self.collar_width) if self.collar_width is not None else max(0.05, hole_r)
        return inner + width

    def footprint_radius(self, pipe_radius: float, plate_t: float) -> float:
        """How far from the pipe's axis the detail reaches in the plate's plane."""
        if self.has_collar(pipe_radius):
            return self.collar_outer_radius(pipe_radius, plate_t)
        return self.hole_radius(pipe_radius) + (self.sleeve_wall(plate_t) if self.sleeve else 0.0)


def _ring(name: str, p1, p2, r_out: float, r_in: float, color: str) -> ada.Shape:
    """A hollow cylinder (tube or flat ring) between ``p1`` and ``p2``."""
    a = np.asarray(p1, dtype=float)
    b = np.asarray(p2, dtype=float)
    d = (b - a) / max(float(np.linalg.norm(b - a)), 1e-9)
    ring = ada.PrimCyl(name, tuple(a), tuple(b), r_out, color=color)
    ring.add_boolean(ada.PrimCyl(f"{name}_bore", tuple(a - d * 0.01), tuple(b + d * 0.01), r_in))
    return ring


def pipe_penetration(
    name: str,
    point,
    normal,
    pipe_radius: float,
    plate_t: float,
    detail: PipePenetrationDetail | None = None,
    *,
    face_low: float | None = None,
    stiffened_side: int = 1,
) -> tuple[ada.Part, ada.PrimCyl]:
    """The detail of one pipe through one plate, and the hole to cut in it.

    ``point`` is where the pipe's axis meets the plate and ``normal`` the plate's normal. The plate
    spans ``face_low .. face_low + plate_t`` along ``normal`` measured from ``point`` (default:
    centred on it). ``stiffened_side`` (+1 or -1, along ``normal``) is the face the collar goes on.
    Returns ``(Part(name) / [sleeve, collar], hole)``; the caller cuts ``hole`` in the plate.
    """
    detail = detail or PipePenetrationDetail()
    n = np.asarray(tuple(normal), dtype=float)
    n /= np.linalg.norm(n)
    c = np.asarray(tuple(point), dtype=float)
    t = float(plate_t)
    lo = -t / 2.0 if face_low is None else float(face_low)
    hi = lo + t
    hole_r = detail.hole_radius(pipe_radius)
    wall = detail.sleeve_wall(t)

    reach = max(abs(lo), abs(hi)) + detail.sleeve_projection + 0.05
    hole = ada.PrimCyl(f"{name}_hole", tuple(c - n * reach), tuple(c + n * reach), hole_r)

    shapes: list[ada.Shape] = []
    if detail.sleeve:
        p1 = c + n * (lo - detail.sleeve_projection)
        p2 = c + n * (hi + detail.sleeve_projection)
        shapes.append(_ring(f"{name}_sleeve", p1, p2, hole_r + wall, hole_r, "red"))
    if detail.has_collar(pipe_radius):
        ct = float(detail.collar_thickness) if detail.collar_thickness is not None else t
        r_in = hole_r + (wall if detail.sleeve else 0.0)
        face = hi if stiffened_side >= 0 else lo
        sign = 1.0 if stiffened_side >= 0 else -1.0
        p1 = c + n * face
        p2 = c + n * (face + sign * ct)
        shapes.append(_ring(f"{name}_collar", p1, p2, detail.collar_outer_radius(pipe_radius, t), r_in, "red"))
    part = ada.Part(name) / shapes
    part.metadata["penetration"] = {
        "hole_diameter": round(2 * hole_r, 6),
        "sleeve_wall": round(wall, 6) if detail.sleeve else None,
        "collar_outer_diameter": (
            round(2 * detail.collar_outer_radius(pipe_radius, t), 6) if detail.has_collar(pipe_radius) else None
        ),
        "plate_thickness": round(t, 6),
    }
    return part, hole


def standard_penetration_modeller(
    pen: Penetration,
    name: str,
    *,
    sleeve_clearance: float = _SLEEVE_CLEARANCE,
    sleeve_wt: float = _SLEEVE_WT,
    depth: float = _DEPTH,
    cable_block_size: float = _CABLE_BLOCK_SIZE,
    duct_frame_size: float = _DUCT_FRAME_SIZE,
    tray_duct_clearance: float = _TRAY_DUCT_CLEARANCE,
    pipe_detail: PipePenetrationDetail | None = None,
) -> ada.Part:
    """Build the detail part for one crossing and cut the matching hole in the
    crossed wall plate. A pipe run gets a round sleeve + circular hole; a
    cable-tray/duct run gets a RECTANGLE sized to the run's cross-section
    (width x height) plus ``tray_duct_clearance`` on each side, oriented width
    along the lateral axis and height along the vertical. A
    :class:`~ada.topology.design_rules.PenetrationModeller`."""
    from ada.api.systems.base import CableSystem, PipingSystem

    n = np.asarray(tuple(pen.normal), dtype=float)
    n /= np.linalg.norm(n)
    x = np.asarray(tuple(pen.point), dtype=float)

    if isinstance(pen.system, PipingSystem):
        # The pipe detail of a deck/bulkhead: hole, sleeve and (for a larger hole) a collar, sized
        # from the pipe and the crossed plate (see PipePenetrationDetail).
        wall_part = pen.face.associated_part
        plates = list(wall_part.get_all_physical_objects(by_type=ada.Plate)) if wall_part is not None else []
        plate_t = max((float(pl.t) for pl in plates), default=0.01)
        if pipe_detail is None:
            pipe_detail = PipePenetrationDetail(clearance=sleeve_clearance)
        part, hole = pipe_penetration(name, pen.point, n, pen.system.pipe_radius, plate_t, pipe_detail)
        _cut_wall_hole(pen, hole)
        return part
    else:
        # Rectangular cut sized to the tray/duct section + tolerance each side.
        sec_w, sec_h = _rect_section_wh(pen.system)
        # For a deck (vertical normal) the in-plane orientation follows the run's
        # travel, so the rectangle isn't rotated 90 deg against the tray.
        feed_axis = _feed_axis(getattr(pen.system, "routed_path", None), pen.point)
        width_axis, height_axis = _rect_axes(n, feed_axis)
        # A cable tray's open channel sits on the +y (opening) side of its directrix,
        # so its body centre is half a tray-height off the route — shift the cut and
        # frame there so they line up with the tray rather than hanging half off it.
        # A duct's box profile is centred on the route (no shift).
        center = x.copy()
        if isinstance(pen.system, CableSystem):
            center = x + (sec_h / 2.0) * _crossing_up(pen.system, pen.point)
        hole_half = np.zeros(3)
        hole_half[width_axis] = sec_w / 2 + tray_duct_clearance
        hole_half[height_axis] = sec_h / 2 + tray_duct_clearance
        # Cut fully through the plate along the normal (±depth); the visible frame
        # spans ±depth/2 and grows a rim in-plane so it reads as a framed opening.
        thru = np.abs(n) * depth
        lo_h = center - hole_half - thru
        hi_h = center + hole_half + thru
        hole = ada.PrimBox(f"{name}_hole", tuple(lo_h), tuple(hi_h))

        frame_half = hole_half.copy()
        frame_half[width_axis] += _FRAME_RIM
        frame_half[height_axis] += _FRAME_RIM
        lo = center - frame_half - np.abs(n) * depth / 2
        hi = center + frame_half + np.abs(n) * depth / 2
        detail = ada.PrimBox(f"{name}_frame", tuple(lo), tuple(hi), color="red")

    _cut_wall_hole(pen, hole)
    return ada.Part(name) / detail


def standard_design_rules(
    *,
    sleeve_clearance: float = _SLEEVE_CLEARANCE,
    sleeve_wt: float = _SLEEVE_WT,
    depth: float = _DEPTH,
    cable_block_size: float = _CABLE_BLOCK_SIZE,
    duct_frame_size: float = _DUCT_FRAME_SIZE,
    tray_duct_clearance: float = _TRAY_DUCT_CLEARANCE,
    pipe_detail: PipePenetrationDetail | None = None,
) -> DesignRules:
    """A :class:`~ada.topology.design_rules.DesignRules` with default routing and
    the standard penetration detail (:func:`standard_penetration_modeller`).
    This is the ruleset the demo and the viewer compile use. ``pipe_detail``
    sets how a pipe passes through a plate (default :class:`PipePenetrationDetail`)."""

    def model_penetration(pen: Penetration, name: str) -> ada.Part:
        return standard_penetration_modeller(
            pen,
            name,
            sleeve_clearance=sleeve_clearance,
            sleeve_wt=sleeve_wt,
            depth=depth,
            cable_block_size=cable_block_size,
            duct_frame_size=duct_frame_size,
            tray_duct_clearance=tray_duct_clearance,
            pipe_detail=pipe_detail,
        )

    return DesignRules(model_penetration=model_penetration)


@dataclass
class PlateCrossing:
    """One routed run through one plate: where its axis meets the plate's mid-plane."""

    system: object
    plate: ada.Plate
    point: np.ndarray
    normal: np.ndarray
    #: Signed distance of the plate's faces from ``point`` along ``normal``.
    face_low: float
    #: Beams (stiffeners/girders) the detail's footprint overlaps -- empty when the run passes
    #: through a plate field between them.
    hits: list = None  # type: ignore[assignment]


def _plate_frame(plate: ada.Plate):
    outline, normal = plate.outline_global()
    pts = np.asarray(outline, dtype=float)
    n = np.asarray(tuple(normal), dtype=float)
    n /= np.linalg.norm(n)
    u = pts[1] - pts[0] if len(pts) > 1 else np.array([1.0, 0.0, 0.0])
    u = u - n * (u @ n)
    u /= max(float(np.linalg.norm(u)), 1e-12)
    v = np.cross(n, u)
    uv = np.column_stack(((pts - pts[0]) @ u, (pts - pts[0]) @ v))
    return pts[0], n, u, v, uv, pts.min(axis=0), pts.max(axis=0)


def _inside_polygon(x: float, y: float, poly: np.ndarray) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-30) + xi:
            inside = not inside
        j = i
    return inside


def find_plate_crossings(
    systems: list,
    plates: list[ada.Plate],
    beams: list | None = None,
    detail: PipePenetrationDetail | None = None,
) -> list[PlateCrossing]:
    """Every place a routed run's axis passes through one of ``plates`` (decks, bulkheads), in
    run order. A run that lies IN a plate's plane is not a crossing. ``beams`` are checked against
    each crossing's detail footprint (see :attr:`PlateCrossing.hits`)."""
    from ada.topology.routing import system_route_polylines

    frames = [(pl, _plate_frame(pl)) for pl in plates]
    beam_boxes = [(bm, *_aabb(bm)) for bm in beams or []]
    out: list[PlateCrossing] = []
    for system in systems:
        for poly in system_route_polylines(system):
            pts = [np.asarray([float(v) for v in p]) for p in poly or []]
            for a, b in zip(pts, pts[1:]):
                seg_lo, seg_hi = np.minimum(a, b), np.maximum(a, b)
                d = b - a
                length = float(np.linalg.norm(d))
                if length < 1e-9:
                    continue
                for pl, (p0, n, u, v, uv, bb_lo, bb_hi) in frames:
                    t = float(pl.t)
                    if np.any(seg_hi < bb_lo - t - 1e-6) or np.any(seg_lo > bb_hi + t + 1e-6):
                        continue
                    if abs(d @ n) / length < 0.5:  # along the plate, not through it
                        continue
                    mid = t / 2.0
                    d0, d1 = (a - p0) @ n - mid, (b - p0) @ n - mid
                    if d0 * d1 > 0 or d0 == d1:
                        continue
                    x = a + d * (d0 / (d0 - d1))
                    if not _inside_polygon(float((x - p0) @ u), float((x - p0) @ v), uv):
                        continue
                    out.append(PlateCrossing(system, pl, x, n, -mid, []))
    for cr in out:
        reach = (detail or PipePenetrationDetail()).footprint_radius(
            getattr(cr.system, "pipe_radius", 0.05), float(cr.plate.t)
        )
        for bm, lo, hi in beam_boxes:
            # The beam's box grown by the detail's reach in the plate's plane and by the plate's
            # thickness across it: the crossing inside it means the hole or collar cuts the beam.
            grow = np.full(3, reach) * (1.0 - np.abs(cr.normal)) + np.abs(cr.normal) * float(cr.plate.t)
            if np.all(cr.point >= lo - grow) and np.all(cr.point <= hi + grow):
                cr.hits.append(bm)
    return out


def _aabb(obj) -> tuple[np.ndarray, np.ndarray]:
    """The world box of a beam's solid (see :func:`ada.topo_model._grid.beam_boxes` for why not
    :meth:`ada.Beam.bbox`), falling back to its line-centred box without a solid kernel."""
    from ada.cad import active_backend

    try:
        b = active_backend().bbox(obj.solid_occ())
        return np.asarray(b[:3], dtype=float), np.asarray(b[3:], dtype=float)
    except Exception:  # noqa: BLE001
        bb = obj.bbox()
        return np.asarray([float(v) for v in bb.p1]), np.asarray([float(v) for v in bb.p2])


def _stiffened_side(crossing: PlateCrossing, beams: list) -> int:
    """+1 or -1 along the plate normal: the side of the plate its nearest beams are on (where the
    collar goes, leaving the other face flush); +1 when no beam is near."""
    best, side = float("inf"), 1
    for bm in beams:
        lo, hi = _aabb(bm)
        c = (lo + hi) / 2.0
        rel = c - crossing.point
        along = float(rel @ crossing.normal)
        if abs(along) < 1e-6:
            continue
        dist = float(np.linalg.norm(rel - crossing.normal * along))
        if dist < best and abs(along) < 1.5:
            best, side = dist, (1 if along > 0 else -1)
    return side


def plate_penetrations(
    systems: list,
    plates: list[ada.Plate],
    beams: list | None = None,
    detail: PipePenetrationDetail | None = None,
) -> tuple[list[ada.Part], list[PlateCrossing]]:
    """Penetration details where piping runs pass through ``plates``, for a structure that has no
    topology cell graph to say which faces are built (an external engine's plates): a hole cut in
    the plate, a sleeve and, for a larger hole, a collar on the stiffened side (``detail``). A
    crossing whose detail overlaps a beam is still detailed, and the run gets a
    :class:`~ada.topology.routing.RunWarning` naming the beam -- the router keeps runs clear of
    beams where it is told about them, so this is the case it could not avoid.

    Returns ``(detail parts, crossings)``. Non-piping runs are skipped (a tray or duct transit is
    not this detail)."""
    from ada.api.systems.base import PipingSystem
    from ada.topology.routing import RunWarning

    detail = detail or PipePenetrationDetail()
    beams = list(beams or [])
    piping = [s for s in systems if isinstance(s, PipingSystem)]
    crossings = find_plate_crossings(piping, plates, beams, detail)
    parts: list[ada.Part] = []
    counts: dict[str, int] = {}
    for cr in crossings:
        i = counts.get(cr.system.name, 0)
        counts[cr.system.name] = i + 1
        name = f"{cr.system.name}_pen_{i:02d}"
        part, hole = pipe_penetration(
            name,
            cr.point,
            cr.normal,
            cr.system.pipe_radius,
            float(cr.plate.t),
            detail,
            face_low=cr.face_low,
            stiffened_side=_stiffened_side(cr, beams),
        )
        cr.plate.add_boolean(hole)
        part.metadata["penetration"]["plate"] = cr.plate.name
        if cr.hits:
            names = sorted({bm.name for bm in cr.hits})
            part.metadata["penetration"]["cuts"] = names
            warnings = getattr(cr.system, "route_warnings", None)
            if warnings is None:
                warnings = []
                cr.system.route_warnings = warnings
            warnings.append(
                RunWarning(
                    position=tuple(float(v) for v in cr.point),
                    message=f"penetration through {cr.plate.name} cuts {', '.join(names)}",
                    suggestion="move the run or the equipment so it passes between the stiffeners",
                )
            )
        parts.append(part)
    return parts, crossings


class PenetrationBlueprintBase(BlueprintBase):
    """Blueprint scaffold: crossings of ``systems`` x ``faces`` become detail
    parts, grouped per system. Subclasses implement ``build_penetration``."""

    def __init__(self, systems: list[System], faces: list[GraphFace]):
        super().__init__()
        self.systems = list(systems)
        self.faces = list(faces)
        self.penetrations: list[Penetration] = []

    def _group_prefix(self) -> str:
        return "Penetrations"

    def find_penetrations(self) -> list[Penetration]:
        out: list[Penetration] = []
        for system in self.systems:
            out.extend(find_face_crossings(system, self.faces))
        return out

    def build_penetration(self, pen: Penetration, name: str) -> ada.Part:
        raise NotImplementedError("subclasses implement the penetration detail")

    def build(self) -> ada.Part:
        self.output_part = ada.Part("Penetrations")
        self.penetrations = self.find_penetrations()
        counts: dict[str, int] = {}
        for pen in self.penetrations:
            i = counts.get(pen.system.name, 0)
            counts[pen.system.name] = i + 1
            self.add_to_area(pen.system.name, self.build_penetration(pen, f"{pen.system.name}_pen_{i:02d}"))
        self.load_parts_from_area_map()
        return self.output_part


class StandardPenetrations(PenetrationBlueprintBase):
    """Reference detail standard by routing type (see module docstring).
    Thin wrapper over :func:`standard_penetration_modeller`."""

    def __init__(
        self,
        systems: list[System],
        faces: list[GraphFace],
        sleeve_clearance: float = _SLEEVE_CLEARANCE,
        sleeve_wt: float = _SLEEVE_WT,
        depth: float = _DEPTH,
        cable_block_size: float = _CABLE_BLOCK_SIZE,
        duct_frame_size: float = _DUCT_FRAME_SIZE,
        tray_duct_clearance: float = _TRAY_DUCT_CLEARANCE,
    ):
        super().__init__(systems, faces)
        self.sleeve_clearance = sleeve_clearance
        self.sleeve_wt = sleeve_wt
        self.depth = depth
        self.cable_block_size = cable_block_size
        self.duct_frame_size = duct_frame_size
        self.tray_duct_clearance = tray_duct_clearance

    def build_penetration(self, pen: Penetration, name: str) -> ada.Part:
        return standard_penetration_modeller(
            pen,
            name,
            sleeve_clearance=self.sleeve_clearance,
            sleeve_wt=self.sleeve_wt,
            depth=self.depth,
            cable_block_size=self.cable_block_size,
            duct_frame_size=self.duct_frame_size,
            tray_duct_clearance=self.tray_duct_clearance,
        )
