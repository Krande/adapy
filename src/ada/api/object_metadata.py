"""Per-object metadata as plain dicts: a beam's section, material and axis, a plate's thickness.

What the viewer's Properties panel shows for a clicked beam or plate, what a connection library
records for its members, and what FEM writers put in their sidecars. Model -> dict only, so the
model and FEM layers can use it without importing the viewer's server package
(``ada.comms.msg_handling.object_metadata`` re-exports them for older imports).

The serialization pattern mirrors ``ada.fem.formats.code_aster.write.beams_sidecar``
(profile fields walked via ``getattr(..., None)`` then float-coerced) but
broadened to also cover plates and to drop the GENBEAM filter -- the viewer
still wants to show what data exists even if the section can't be tessellated.

Beam/plate/shape metadata also carries an optional ``mass`` (kg) and ``cog`` ([x, y, z] m) --
see :func:`_mass_cog_fields` -- when the caller resolved them at compile time (a procedural
model's own GLB export, :mod:`ada.visit.scene_handling.scene_from_part`). The viewer's mass
overlay reads these two keys to total and locate the selection's mass without a server
round-trip; a metadata dict built without them leaves the two keys unset.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ada.base.units import Units
from ada.config import logger

if TYPE_CHECKING:
    from ada.materials import Material
    from ada.sections import Section


def _maybe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _scaled_float(value: Any, scale: float) -> float | None:
    v = _maybe_float(value)
    if v is None:
        return None
    return v if scale == 1.0 else v * scale


def section_to_dict(section: Section | None) -> dict | None:
    """Flatten a :class:`ada.Section` into a JSON-friendly dict with dimensions in metres (SI).

    ``None`` in → ``None`` out. Unknown attributes silently become ``None``
    so callers don't need to discriminate I-profile vs tubular vs box at
    serialization time."""
    if section is None:
        return None
    scale = Units.get_scale_factor(getattr(section, "units", Units.M), Units.M)
    sec_type = getattr(section, "type", None)
    if sec_type is None:
        type_name = None
    elif hasattr(sec_type, "value"):
        type_name = sec_type.value
    else:
        type_name = str(sec_type)
    out = {
        "name": getattr(section, "name", None),
        "type": type_name,
        "h": _scaled_float(getattr(section, "h", None), scale),
        "w_top": _scaled_float(getattr(section, "w_top", None), scale),
        "w_btn": _scaled_float(getattr(section, "w_btn", None), scale),
        "t_w": _scaled_float(getattr(section, "t_w", None), scale),
        "t_ftop": _scaled_float(getattr(section, "t_ftop", None), scale),
        "t_fbtn": _scaled_float(getattr(section, "t_fbtn", None), scale),
        "r": _scaled_float(getattr(section, "r", None), scale),
        "wt": _scaled_float(getattr(section, "wt", None), scale),
    }
    # The inner corner radius (IfcRectangleHollowProfileDef.InnerFilletRadius) only where it is set: None means
    # ``r`` less the wall, and the metadata stays compact for every section that does not have one.
    r_inner = _scaled_float(getattr(section, "r_inner", None), scale)
    if r_inner is not None:
        out["r_inner"] = r_inner
    # A section given only as an outline (a polygon section) says nothing by name, but an outline
    # that is a rectangle, square-cornered or with four equal round corners, is a box's: fill the
    # box's keys from it where the section does not carry them itself.
    for key, value in outline_box_dims(section).items():
        if out.get(key) is None:
            out[key] = value
    # A polygon section is its outline: written (``outer``, and ``inner`` for a void) so that the section can be
    # made again from the metadata (``member_dict.section_from_dict``). Only for POLY: any other section is its
    # name and dimensions, and a large model's metadata stays small.
    from ada.api.member_dict import section_outline

    out.update(section_outline(section))
    return out


def _seg_xy(p) -> tuple[float, float]:
    return float(p[0]), float(p[1])


def _circle_through(a, b, c) -> tuple[tuple[float, float], float] | None:
    """Centre and radius of the circle through three 2D points, or None when they are in a line."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-15:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return (ux, uy), ((ax - ux) ** 2 + (ay - uy) ** 2) ** 0.5


def _arc_circle(seg) -> tuple[tuple[float, float], float] | None:
    mid = getattr(seg, "midpoint", None)
    if mid is not None:
        circle = _circle_through(_seg_xy(seg.p1), _seg_xy(mid), _seg_xy(seg.p2))
        if circle is not None:
            return circle
    center, radius = getattr(seg, "center", None), getattr(seg, "radius", None)
    if center is not None and radius is not None:
        return _seg_xy(center), float(radius)
    return None


def outline_rectangle(curve, tol: float = 1e-6) -> tuple[float, float, float, float, float] | None:
    """``(xmin, xmax, ymin, ymax, r)`` when a closed 2D outline is an axis-aligned rectangle whose
    corners are all square (``r`` 0) or all quarter circles of one radius ``r``; else None.

    Read from the outline's segments: its straight edges must each be horizontal or vertical and lie
    on the bounding box, and each arc must be centred ``r`` in from a distinct corner of it."""
    from ada.api.curves import ArcSegment

    try:
        segments = list(curve.segments)
    except Exception:  # noqa: BLE001 - an outline that cannot be read describes no box
        return None
    if not segments:
        return None
    arcs = [s for s in segments if isinstance(s, ArcSegment)]
    lines = [s for s in segments if not isinstance(s, ArcSegment)]
    if arcs and len(arcs) != 4:
        return None

    pts = [_seg_xy(s.p1) for s in segments] + [_seg_xy(s.p2) for s in segments]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    if xmax - xmin <= tol or ymax - ymin <= tol:
        return None

    def on_box_edge(a, b) -> bool:
        (x1, y1), (x2, y2) = a, b
        if abs(x1 - x2) <= tol:
            return abs(x1 - xmin) <= tol or abs(x1 - xmax) <= tol
        if abs(y1 - y2) <= tol:
            return abs(y1 - ymin) <= tol or abs(y1 - ymax) <= tol
        return False

    for line in lines:
        a, b = _seg_xy(line.p1), _seg_xy(line.p2)
        if abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol:
            continue  # a zero-length edge
        if not on_box_edge(a, b):
            return None

    if not arcs:
        corners = {(x, y) for x in (xmin, xmax) for y in (ymin, ymax)}
        found = {c for c in corners if any(abs(c[0] - p[0]) <= tol and abs(c[1] - p[1]) <= tol for p in pts)}
        return (xmin, xmax, ymin, ymax, 0.0) if len(found) == 4 else None

    circles = [_arc_circle(a) for a in arcs]
    if any(c is None for c in circles):
        return None
    r = circles[0][1]
    if r <= tol or any(abs(c[1] - r) > tol for c in circles):
        return None
    seen = set()
    for (cx, cy), _ in circles:
        sx = -1 if abs(cx - (xmin + r)) <= tol else (1 if abs(cx - (xmax - r)) <= tol else 0)
        sy = -1 if abs(cy - (ymin + r)) <= tol else (1 if abs(cy - (ymax - r)) <= tol else 0)
        if sx == 0 or sy == 0:
            return None
        seen.add((sx, sy))
    if len(seen) != 4:
        return None
    return xmin, xmax, ymin, ymax, r


def outline_box_dims(section) -> dict[str, float]:
    """The box keys (in metres) a polygon section's outlines give: ``h``, ``w_top``, ``w_btn`` and ``r`` (the
    outer corner radius, 0 for square corners) from an outer outline that :func:`outline_rectangle`
    reads as a rectangle, and ``t_w``, ``t_ftop``, ``t_fbtn`` from an inner one inside it. Empty for
    a section with no such outline."""
    outer_curve = getattr(section, "poly_outer", None)
    if outer_curve is None:
        return {}
    scale = Units.get_scale_factor(getattr(section, "units", Units.M), Units.M)
    tol = 1e-6 / scale
    outer = outline_rectangle(outer_curve, tol=tol)
    if outer is None:
        return {}
    oxmin, oxmax, oymin, oymax, r = outer
    dims = {"h": oymax - oymin, "w_top": oxmax - oxmin, "w_btn": oxmax - oxmin, "r": r}
    inner_curve = getattr(section, "poly_inner", None)
    inner = outline_rectangle(inner_curve, tol=tol) if inner_curve is not None else None
    if inner is not None:
        ixmin, ixmax, iymin, iymax, _ = inner
        if oxmin < ixmin < ixmax < oxmax and oymin < iymin < iymax < oymax:
            dims["t_w"] = ((ixmin - oxmin) + (oxmax - ixmax)) / 2.0
            dims["t_ftop"] = oymax - iymax
            dims["t_fbtn"] = iymin - oymin
    return {k: float(v) if scale == 1.0 else float(v) * scale for k, v in dims.items()}


def material_to_dict(material: Material | None) -> dict | None:
    """Flatten an :class:`ada.Material` (+ its ``.model``) into a JSON dict.

    The numeric properties live on ``material.model`` (a CarbonSteel/Metal
    instance). Older Material entries built from FEA-side dumps may have
    ``model=None`` — return name-only in that case rather than crashing the
    metadata lookup."""
    if material is None:
        return None
    out: dict[str, Any] = {"name": getattr(material, "name", None)}
    model = getattr(material, "model", None)
    if model is None:
        return out
    out.update(
        {
            "E": _maybe_float(getattr(model, "E", None)),
            "rho": _maybe_float(getattr(model, "rho", None)),
            "sig_y": _maybe_float(getattr(model, "sig_y", None)),
            "sig_u": _maybe_float(getattr(model, "sig_u", None)),
            "v": _maybe_float(getattr(model, "v", None)),
        }
    )
    return out


def beam_axis(beam) -> dict | None:
    """Where a beam lies: its two end points and its up direction, in the model's coordinates.

    ``{"n1": [x, y, z], "n2": [x, y, z], "up": [x, y, z]}``, or None for something that does not say (a
    FEM line element's section has no axis of its own here). With the section this is all of a straight
    member: enough for a viewer to tell which end of one member meets another, and for a member to be
    made again from its metadata."""
    try:
        n1, n2, up = beam.n1.p, beam.n2.p, beam.up
        return {
            "n1": [float(v) for v in n1],
            "n2": [float(v) for v in n2],
            "up": [float(v) for v in up],
        }
    except Exception:  # noqa: BLE001 - metadata never fails a scene for what it cannot say
        return None


def _mass_cog_fields(mass_kg: float | None, cog) -> dict:
    """``{"mass": <kg>, "cog": [x, y, z]}`` (rounded, small), or ``{}`` when either is unknown.

    Shared by every object_metadata producer below so the viewer's mass overlay (which reads
    these two keys off any object_metadata entry, whatever its ``type``) sees the same shape for
    a beam, a plate or an equipment placeholder. Mass is kg (matching
    :func:`ada.topo_model.takeoff.model_takeoff`'s own accumulators, which this must stay
    consistent with); cog is metres in model coordinates. Values that cannot be read (no
    material/density, a degenerate section, ...) are left out rather than written as zero, so the
    overlay can tell "no mass" from "this object truly weighs nothing"."""
    if mass_kg is None or cog is None:
        return {}
    try:
        mass_val = float(mass_kg)
        cog_val = [round(float(v), 4) for v in cog]
    except (TypeError, ValueError):
        return {}
    if len(cog_val) != 3:
        return {}
    return {"mass": round(mass_val, 3), "cog": cog_val}


def beam_metadata(
    name: str,
    section: Section | None,
    material: Material | None,
    beam=None,
    *,
    mass_kg: float | None = None,
    cog=None,
) -> dict:
    """``beam``, when given, adds ``axis`` (:func:`beam_axis`): its end points and up direction, and
    ``booleans`` where it has any: its cuts, in the frame of its end points
    (:func:`ada.api.member_dict.booleans_to_list`). With them the beam can be made again from its
    metadata (:func:`ada.api.member_dict.beam_from_metadata`). ``mass_kg``/``cog``
    (:func:`_mass_cog_fields`), when the caller resolved them (compiled models only -- a loaded FEM/IFC
    beam has none), feed the viewer's mass overlay without a second compile-time pass over the model."""
    meta = {
        "type": "Beam",
        "name": name,
        "section": section_to_dict(section),
        "material": material_to_dict(material),
    }
    if beam is not None:
        beam_units = getattr(beam, "units", Units.M)
        if isinstance(beam_units, str):
            beam_units = Units.from_str(beam_units)
        if beam_units != Units.M:
            meta["units"] = beam_units.value
    axis = beam_axis(beam) if beam is not None else None
    if axis is not None:
        meta["axis"] = axis
    if beam is not None and getattr(beam, "booleans", None):
        from ada.api.member_dict import booleans_to_list

        try:
            meta["booleans"] = booleans_to_list(beam)
        except Exception as exc:  # noqa: BLE001 - metadata never fails a scene for what it cannot say
            logger.debug(f"object_metadata: the booleans of {name!r} are not written: {exc}")
    meta.update(_mass_cog_fields(mass_kg, cog))
    return meta


def curved_plate_metadata(
    name: str,
    thickness: float | None,
    material: Material | None,
    *,
    mass_kg: float | None = None,
    cog=None,
    units: Units | str = Units.M,
) -> dict:
    """Info-panel metadata for a ``PlateCurved``. Mirrors :func:`plate_metadata`
    (thickness in metres + SI material) so a curved plate surfaces the same properties a flat
    plate does; only the ``type`` discriminator differs so the panel can label
    it ``Curved Plate``."""
    scale = Units.get_scale_factor(units, Units.M)
    meta = {
        "type": "PlateCurved",
        "name": name,
        "thickness": _scaled_float(thickness, scale),
        "material": material_to_dict(material),
    }
    meta.update(_mass_cog_fields(mass_kg, cog))
    return meta


def plate_metadata(
    name: str,
    thickness: float | None,
    material: Material | None,
    *,
    mass_kg: float | None = None,
    cog=None,
    units: Units | str = Units.M,
) -> dict:
    scale = Units.get_scale_factor(units, Units.M)
    meta = {
        "type": "Plate",
        "name": name,
        "thickness": _scaled_float(thickness, scale),
        "material": material_to_dict(material),
    }
    meta.update(_mass_cog_fields(mass_kg, cog))
    return meta


def shape_metadata(
    name: str,
    *,
    mass_kg: float | None = None,
    cog=None,
) -> dict:
    """Info-panel / mass-overlay metadata for an equipment placeholder or other mass-carrying
    :class:`ada.Shape` that is neither a Beam nor a Plate. Mass-only: a generic Shape has no
    section/material the Properties panel shows today, so this stays a thin ``{type, name, mass,
    cog}`` dict -- enough for the mass overlay's "Equipment" / "Other" buckets, nothing more."""
    meta = {"type": "Shape", "name": name}
    meta.update(_mass_cog_fields(mass_kg, cog))
    return meta
