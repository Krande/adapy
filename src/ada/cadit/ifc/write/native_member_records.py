"""A beam or plate as the MEMBER description adacpp's native IFC writer writes a model member from.

The native writer was handed only geometry -- a solid's NGEOM blob -- and so wrote every member as
an IfcBuildingElementProxy with an approximated solid: no class, no axis, no section, no material,
no property sets, and a half-space cut lowered to a finite box. A reader of that file can draw the
member and cannot rebuild it. This module describes the member the way the ifcopenshell writer
writes it (``write_beams``, ``write_plates``, ``write_sections``, ``create_ifc_openings``,
``write_material``, the property sets), in the record form adacpp's ``stream_ngeom_to_ifc`` takes
as a record's sixth element, so a file written natively reads back -- through ifcopenshell or the
native member scan -- into the same Beam or Plate.

Free of ifcopenshell: the native writer runs where it is not installed.

The record (lengths in model units, the file states the unit)::

    {"ifc_class": "IfcBeam" | "IfcPlate", "guid", "name", "description", "object_type",
     "placement": 16 floats, the world matrix column-major,
     "axis": (p1, p2) | None,
     "profile": {"kind": "curves" | "circle" | "circle_hollow", "name", "outer": curve,
                 "inners": [curve], "radius", "wall_thickness", "properties": {set: {k: v}}},
     "extrusion": {"origin", "axis", "ref", "direction", "depth"},
     "cuts": [{"origin", "normal", "xdir", "agreement"}],        # in the order applied
     "openings": [{"name", "guid", "blob": NGEOM bytes, "placement": 16 floats}],  # other booleans; a round one has
                  # a "body" instead of the blob, and becomes a product of its own before adacpp gets it
     "material": {"name", "category", "properties_name", "properties": [(name, value, type)]},
     "psets": {set: {k: v}}, "color": rgba | None}

    curve = {"kind": "polyline" | "indexed", "points": [(x, y[, z])],
             "segments": [("line" | "arc", (1-based indices))] | None}
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.cadit.ifc.plan.mirrored import (
    axis_ends,
    body_geometry,
    cutting_half_space,
    is_mirrored,
)
from ada.config import logger

if TYPE_CHECKING:
    from ada import Beam, Plate, Section

__all__ = ["member_record", "section_profile_record"]


def _xy(p) -> tuple[float, float]:
    return float(p[0]), float(p[1])


def _closed(points: list) -> list:
    if points and tuple(points[0]) != tuple(points[-1]):
        return [*points, points[0]]
    return points


def _polyline(points, close: bool = False) -> dict:
    pts = [_xy(p) for p in points]
    return {"kind": "polyline", "points": _closed(pts) if close else pts, "segments": None}


def section_profile_record(section: Section, parametric: bool = False) -> dict | None:
    """The profile the ifcopenshell writer writes for ``section`` (``write_sections``), with the
    section's parameter bag (``sections_props.section_param_props``) attached; None for a section
    type that writer has no profile for. ``parametric``: the installed adacpp reads a parametric
    profile (writer records >= 2), so an I / T / channel section is written as the parametric
    profile ``plan.profiles.parametric_profile`` decides on, as the ifcopenshell writer does. One with a ``Position``
    needs an adacpp that reads entity values (writer records >= 4), and is written from its outline without."""
    from ada.cadit.ifc.native_caps import writer_records_version
    from ada.cadit.ifc.plan.profiles import parametric_profile, profile_position
    from ada.cadit.ifc.sections_props import ADA_SECTION_PSET, section_param_props
    from ada.sections.categories import BaseTypes
    from ada.sections.profiles import drawn_fillet_radius

    def indexed(poly) -> dict:
        pts = [tuple(float(c) for c in p[:3]) for p in poly.seg_global_points]
        segs = [("arc" if len(i) == 3 else "line", tuple(int(k) for k in i)) for i in poly.seg_index]
        return {"kind": "indexed", "points": pts, "segments": segs}

    st = section.type
    rec: dict = {"kind": "curves", "name": section.name, "inners": []}
    param = parametric_profile(section) if parametric else None
    position = profile_position(section) if param is not None else None
    if position is not None and writer_records_version() < 4:
        param = None
    if param is not None:
        attributes = dict(param[1])
        if position is not None:
            location = {"ifc_class": "IfcCartesianPoint", "attributes": {"Coordinates": position}}
            attributes["Position"] = {"ifc_class": "IfcAxis2Placement2D", "attributes": {"Location": location}}
        rec = {"kind": "parametric", "ifc_class": param[0], "name": section.name, "attributes": attributes}
    elif drawn_fillet_radius(section) is not None:
        rec["outer"] = indexed(section.get_section_profile(True).outer_curve)
    elif st in (BaseTypes.IPROFILE, BaseTypes.TPROFILE, BaseTypes.CHANNEL, BaseTypes.FLATBAR):
        rec["outer"] = _polyline(section.get_section_profile(True).outer_curve.points2d)
    elif st == BaseTypes.ANGULAR:
        rec["outer"] = _polyline(section.get_section_profile(True).outer_curve.points2d, close=True)
    elif st == BaseTypes.BOX:
        prof = section.get_section_profile(True)
        rec["outer"] = _polyline(prof.outer_curve.points2d, close=True)
        rec["inners"] = [_polyline(prof.inner_curve.points2d, close=True)]
    elif st == BaseTypes.POLY:
        rec["outer"] = indexed(section.poly_outer)
        if section.poly_inner is not None:
            rec["inners"] = [indexed(section.poly_inner)]
    elif st == BaseTypes.CIRCULAR:
        rec = {"kind": "circle", "name": section.name, "radius": float(section.r)}
    elif st == BaseTypes.TUBULAR:
        rec = {
            "kind": "circle_hollow",
            "name": section.name,
            "radius": float(section.r),
            "wall_thickness": float(section.wt),
        }
    elif st == BaseTypes.GENERAL:
        import numpy as np

        rec = {"kind": "circle", "name": section.name, "radius": float(np.sqrt(section.properties.Ax / np.pi))}
    else:
        return None
    params = section_param_props(section)
    if params:
        rec["properties"] = {ADA_SECTION_PSET: params}
    return rec


def _curve_record(curve) -> dict | None:
    """An ``ada.geom`` profile curve as the ifcopenshell writer writes it (``write.geom.curves``):
    an IndexedPolyCurve with its segments where it has arcs (or the config asks for segments), else
    its points; None for a curve that writer would not write as a polyline (a spline, a conic)."""
    from ada.config import Config
    from ada.geom import curves as geo_cu

    if isinstance(curve, geo_cu.PolyLine):
        return {"kind": "polyline", "points": [_xy(p) for p in curve.points], "segments": None}
    if not isinstance(curve, geo_cu.IndexedPolyCurve):
        return None
    if any(not isinstance(s, (geo_cu.Edge, geo_cu.ArcLine)) for s in curve.segments):
        return None
    has_arcs = any(isinstance(s, geo_cu.ArcLine) for s in curve.segments)
    if has_arcs or getattr(Config(), "ifc_use_index_poly_curve_segments", False):
        unique_pts, seg_idx = curve.get_unique_points_and_segment_indices()
        segs = [
            ("arc" if isinstance(s, geo_cu.ArcLine) else "line", tuple(int(k) for k in idx))
            for s, idx in zip(curve.segments, seg_idx)
        ]
        return {"kind": "indexed", "points": [_xy(p) for p in unique_pts], "segments": segs}
    return {"kind": "indexed", "points": [_xy(p) for p in curve.get_points()], "segments": None}


def _v3(v) -> tuple[float, float, float]:
    return float(v[0]), float(v[1]), float(v[2])


def _extrusion(eas) -> dict:
    pos = eas.position
    return {
        "origin": _v3(pos.location),
        "axis": _v3(pos.axis),
        "ref": _v3(pos.ref_direction),
        "direction": _v3(eas.extruded_direction),
        "depth": float(eas.depth),
    }


def opening_records(product) -> list[dict] | None:
    """A plan product's openings (``plan.model.ExportOpening``) as the writer records them: each
    with the boolean's own GlobalId, its solid as an NGEOM ``blob``, or as the ``body`` keys of a product, pickled,
    where the blob would make a polygon of it (``exact_bodies``), placed by the primitive's world matrix (of a mirrored one:
    ``plan.mirrored``). None when an opening's solid does not encode."""
    import pickle

    from ada.cadit.ifc.write.exact_bodies import body_form

    out = []
    for op in product.openings:
        try:
            form = body_form(op.geometry(), op.name)
        except Exception as exc:  # noqa: BLE001 - not encodable: leave the object to its solid
            logger.debug(f"native IFC writer: opening {op.name} of {product.name} not encodable ({exc})")
            return None
        op.sampled = form.sampled
        # Pickled: the keys are some 30 objects for each hole, held until the whole model is described
        solid = {"body": pickle.dumps(form.keys, pickle.HIGHEST_PROTOCOL)} if form.keys else {"blob": form.blob}
        out.append({"name": op.name, "guid": op.guid, **solid, "placement": op.placement})
    return out


def _cut_records(product) -> list[dict]:
    """A plan product's half-space booleans as clipping cuts, in the order applied."""
    cuts = []
    for pen in product.cuts:
        hs = cutting_half_space(pen, product.source, product.mirrored)
        pos = hs.base_surface.position
        cuts.append(
            {
                "origin": _v3(pos.location),
                "normal": _v3(pos.axis),
                "xdir": _v3(pos.ref_direction),
                "agreement": bool(hs.agreement_flag),
            }
        )
    return cuts


def _material(material) -> dict | None:
    from ada.cadit.ifc.plan.model import material_record

    rec = material_record(material)
    if rec is not None:
        rec.pop("guid", None)  # member records name a material; they do not identify it
    return rec


def _common(obj, product=None) -> dict | None:
    from ada.base.ifc_types import IFC_ENTITY_KEY
    from ada.cadit.ifc.plan.model import element_psets

    meta = obj.metadata or {}
    if IFC_ENTITY_KEY in meta or meta.get("segment_ifc_class"):
        return None  # an entity choice the schema decides on: the ifcopenshell writer's business
    if product is None:
        from ada.cadit.ifc.plan.model import _product

        product = _product(obj, _schema(), getattr(getattr(obj, "parent", None), "guid", None))
    openings = opening_records(product)
    if openings is None:
        return None
    return {
        "guid": product.guid,
        "name": product.name,
        "placement": list(product.placement),
        "cuts": _cut_records(product),
        "openings": openings,
        "material": _material(getattr(obj, "material", None)),
        "psets": element_psets(meta, flat_only=True),
        "color": product.color,
    }


def _mirrored(obj, product) -> bool:
    return is_mirrored(obj) if product is None else product.mirrored


def _schema():
    from ada.cadit.ifc.plan.classes import PassThroughSchemaInfo

    return PassThroughSchemaInfo()


def _beam_record(beam: Beam, product=None, parametric: bool = False) -> dict | None:
    from ada import Beam
    from ada.geom import solids as geo_so

    if type(beam) is not Beam:
        return None  # swept, revolved, curved, tapered: not a straight extrusion
    geo = body_geometry(beam, True, _mirrored(beam, product)).geometry
    if not isinstance(geo, geo_so.ExtrudedAreaSolid):
        return None
    profile = section_profile_record(beam.section, parametric=parametric)
    common = _common(beam, product)
    if profile is None or common is None:
        return None
    return {
        **common,
        "ifc_class": "IfcBeam",
        "description": beam.section.sec_str,
        "object_type": "Beam",
        "axis": tuple(_v3(p) for p in axis_ends(beam, geo, _mirrored(beam, product))),
        "profile": profile,
        "extrusion": _extrusion(geo),
    }


def _plate_record(plate: Plate, product=None) -> dict | None:
    from ada import Plate
    from ada.api.curves import SplineSegment
    from ada.geom import solids as geo_so
    from ada.geom import surfaces as geo_su

    if type(plate) is not Plate:
        return None
    if any(isinstance(s, SplineSegment) for s in plate.poly.segments3d):
        return None  # written as an analytic B-rep by the ifcopenshell writer
    geo = body_geometry(plate, mirrored=_mirrored(plate, product)).geometry
    if not isinstance(geo, geo_so.ExtrudedAreaSolid) or not isinstance(geo.swept_area, geo_su.ArbitraryProfileDef):
        return None
    outer = _curve_record(geo.swept_area.outer_curve)
    inners = [_curve_record(c) for c in geo.swept_area.inner_curves]
    common = _common(plate, product)
    if outer is None or any(c is None for c in inners) or common is None:
        return None
    return {
        **common,
        "ifc_class": "IfcPlate",
        "description": plate.name,
        "object_type": None,
        "axis": None,
        "profile": {"kind": "curves", "name": geo.swept_area.profile_name, "outer": outer, "inners": inners},
        "extrusion": _extrusion(geo),
    }


def _area_record(area) -> dict | None:
    """An ``ArbitraryProfileDef`` as a ``curves`` profile record, None where a loop is not a
    polyline / indexed curve."""
    from ada.geom import surfaces as geo_su

    if not isinstance(area, geo_su.ArbitraryProfileDef):
        return None
    outer = _curve_record(area.outer_curve)
    inners = [_curve_record(c) for c in (area.inner_curves or [])]
    if outer is None or any(c is None for c in inners):
        return None
    return {"kind": "curves", "name": getattr(area, "profile_name", None), "outer": outer, "inners": inners}


def _tapered_record(beam, product=None) -> dict | None:
    """A ``BeamTapered`` as a member with ``extrusion.end_profile`` (adacpp writer records >= 1:
    IfcExtrudedAreaSolidTapered, as the ifcopenshell writer writes it)."""
    from ada.geom import solids as geo_so

    geo = body_geometry(beam, mirrored=_mirrored(beam, product)).geometry
    if not isinstance(geo, geo_so.ExtrudedAreaSolidTapered):
        return None
    start, end = _area_record(geo.swept_area), _area_record(geo.end_swept_area)
    common = _common(beam, product)
    if start is None or end is None or common is None:
        return None
    if beam.section.type == beam.section.TYPES.CHANNEL and not _mirrored(beam, product):
        # its outline is not recognised as a channel when it is read
        from ada.cadit.ifc.sections_props import ADA_SECTION_PSET, section_param_props

        start["properties"] = {ADA_SECTION_PSET: section_param_props(beam.section)}
        end["properties"] = {ADA_SECTION_PSET: section_param_props(beam.taper)}
    return {
        **common,
        "ifc_class": "IfcBeam",
        "description": beam.section.sec_str,
        "object_type": "Beam",
        "axis": tuple(_v3(p) for p in axis_ends(beam, geo, _mirrored(beam, product))),
        "profile": start,
        "extrusion": {**_extrusion(geo), "end_profile": end},
    }


def _curve3d_record(curve) -> dict | None:
    """A 3D directrix as a curve record: an indexed curve with its line / arc segments, or a
    polyline; None for any other curve kind."""
    from ada.geom import curves as geo_cu

    if isinstance(curve, geo_cu.PolyLine):
        return {"kind": "polyline", "points": [_v3(p) for p in curve.points], "segments": None}
    if not isinstance(curve, geo_cu.IndexedPolyCurve):
        return None
    if any(not isinstance(s, (geo_cu.Edge, geo_cu.ArcLine)) for s in curve.segments):
        return None
    pts, idx = curve.get_unique_points_and_segment_indices()
    segs = [
        ("arc" if isinstance(s, geo_cu.ArcLine) else "line", tuple(int(k) for k in i))
        for s, i in zip(curve.segments, idx)
    ]
    return {"kind": "indexed", "points": [_v3(p) for p in pts], "segments": segs}


def sweep_record(frs) -> dict | None:
    """A fixed-reference sweep as the ``sweep`` body of an adacpp product record (writer records
    >= 1): the IFC statement of it (``plan.sweeps``), profile and directrix as curve records. None
    where a curve is not expressible (the blob is written instead)."""
    from ada.cadit.ifc.plan.sweeps import ifc_fixed_reference_sweep

    ifc = ifc_fixed_reference_sweep(frs)
    if ifc.position is not None:
        return None  # an alignment / placed-profile sweep: left to the blob
    profile = _area_record(ifc.swept_area)
    directrix = _curve3d_record(ifc.directrix)
    if profile is None or directrix is None:
        return None
    return {"profile": profile, "directrix": directrix, "fixed_reference": tuple(ifc.fixed_reference)}


def pipe_body_record(seg, parametric: bool = False) -> dict | None:
    """A pipe segment's body as an adacpp product record body (writer records >= 1), from the
    section's profile as the ifcopenshell writer writes it (``get_profile_def(section)``): a
    straight segment as ``profile`` + ``extrusion``, an elbow as ``revolve`` (its axis in the
    revolution's own frame, as ``IfcRevolvedAreaSolid`` states it). None for a segment with
    booleans or a section with no profile record."""
    import math

    import numpy as np

    from ada import PipeSegElbow, PipeSegStraight
    from ada.geom import solids as geo_so

    if getattr(seg, "booleans", None):
        return None
    profile = section_profile_record(seg.section, parametric=parametric)
    if profile is None:
        return None
    geo = body_geometry(seg, keep_profile=True).geometry
    if isinstance(seg, PipeSegStraight) and isinstance(geo, geo_so.ExtrudedAreaSolid):
        return {"profile": profile, "extrusion": _extrusion(geo)}
    if isinstance(seg, PipeSegElbow) and isinstance(geo, geo_so.RevolvedAreaSolid):
        pos = geo.position
        z = np.array(pos.axis, dtype=float)
        x = np.array(pos.ref_direction, dtype=float)
        z = z / (np.linalg.norm(z) or 1.0)
        x = x / (np.linalg.norm(x) or 1.0)
        rot = np.column_stack([x, np.cross(z, x), z])
        loc = rot.T @ (np.asarray(geo.axis.location, dtype=float) - np.asarray(pos.location, dtype=float))
        direction = rot.T @ np.asarray(geo.axis.axis, dtype=float)
        return {
            "revolve": {
                "profile": profile,
                "axis": (_v3(loc), _v3(direction)),
                "angle": math.radians(float(geo.angle)),
                "position": {"origin": _v3(pos.location), "axis": _v3(pos.axis), "ref": _v3(pos.ref_direction)},
            }
        }
    return None


def member_record(obj, product=None, tapered: bool = False, parametric: bool = False) -> dict | None:
    """The member description of a straight ``Beam`` or a flat ``Plate``, or None for anything the
    native writer should write from its solid instead. ``product``: the object's entry in the
    export plan (``plan.model.ExportProduct``), built here when not given. ``tapered``: also a
    ``BeamTapered`` (``extrusion.end_profile``, adacpp writer records >= 1). ``parametric``: a
    section's parametric profile (writer records >= 2)."""
    from ada import Beam, BeamTapered, Plate

    try:
        if tapered and type(obj) is BeamTapered:
            return _tapered_record(obj, product)
        if isinstance(obj, Beam):
            return _beam_record(obj, product, parametric=parametric)
        if isinstance(obj, Plate):
            return _plate_record(obj, product)
    except Exception as exc:  # noqa: BLE001 - a member this cannot describe is still written, as a solid
        logger.debug(f"native IFC writer: {obj.name} ({type(obj).__name__}) not described as a member: {exc}")
    return None
