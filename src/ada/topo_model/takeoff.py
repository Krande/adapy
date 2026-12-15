"""Quantity take-off for a compiled :class:`ada.Part`/:class:`ada.Assembly`.

Turns the *structured* model (beams, plates, pipes, routed duct/cable-tray runs)
into a discipline-organised statistics document — the data behind the viewer's
"Stats" panel. The GLB carries only triangles, so these quantities (beam lengths
by section, plate areas by thickness, pipe/duct/tray segment lengths, per-
discipline mass + centre-of-gravity) can only come from the model itself, at
compile time.

Four disciplines are recognised, matching the viewer's four hues:

* ``structural`` — :class:`ada.Beam` (girders/columns/stringers) + :class:`ada.Plate`,
* ``piping``     — :class:`ada.Pipe` (round tube runs, ``IfcPipeSegment``),
* ``hvac``       — box duct runs (``IfcDuctSegment``),
* ``electrical`` — open cable-tray runs (``IfcCableSegment``).

Discipline is read from the routed geometry's ``segment_ifc_class`` metadata (the
tag that survives tessellation) with an object-type fallback, mirroring the
frontend ``classifyMedium``/``classifyEquipment`` heuristics.

Everything else -- equipment placeholders and :class:`ada.MassPoint` mass points --
is not a discipline, but still has a mass and a centre of gravity, so it is rolled
up separately (``non_discipline``, :data:`NON_DISCIPLINE_ORDER`) rather than left out
of ``total_mass``/``total_cog`` the way it used to be. A mass point's own
``metadata["mass_kind"]`` (set by the producer that placed it, e.g. a DESIGN_MASS
tuning mass) tells ``design_masses`` apart from a plain ``point_masses`` entry; a
Shape that is not a mass point (an equipment placeholder) is always ``equipment``.
This is the same split the viewer's mass overlay uses for its own per-contribution
breakdown (``fem_concepts.masses[].kind`` / ``object_metadata``), so the Stats
panel's total and the overlay's total agree.

The output is a plain JSON-able ``dict`` (see :func:`model_takeoff`); the compile
worker stores it gzip-at-rest as a ``.stats.json`` sibling of the procedural GLB.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import numpy as np

if TYPE_CHECKING:
    from ada import Part

# Discipline keys — kept in sync with the frontend's four hues.
Discipline = Literal["structural", "piping", "hvac", "electrical", "other"]

DISCIPLINE_NAMES: dict[str, str] = {
    "structural": "Structural",
    "piping": "Piping",
    "hvac": "HVAC",
    "electrical": "Electrical",
}
# The four disciplines shown, in card/legend order.
DISCIPLINE_ORDER: tuple[str, ...] = ("structural", "piping", "hvac", "electrical")

# segment_ifc_class -> discipline (the routed-geometry tag; survives tessellation).
_SEG_CLASS_DISCIPLINE: dict[str, str] = {
    "IfcPipeSegment": "piping",
    "IfcDuctSegment": "hvac",
    "IfcCableSegment": "electrical",
}

# Non-discipline mass categories -- the viewer mass overlay's own three (its other three,
# Beams/Plates, are the "structural" discipline above). Kept in sync with
# ada.extension.fem_concepts_builder's "equipment" | "design" | "point" MassGlyph.kind values.
NonDiscipline = Literal["equipment", "point_masses", "design_masses"]
NON_DISCIPLINE_NAMES: dict[str, str] = {
    "equipment": "Equipment",
    "point_masses": "Point masses",
    "design_masses": "Design masses",
}
NON_DISCIPLINE_ORDER: tuple[str, ...] = ("equipment", "point_masses", "design_masses")

_KG_PER_TONNE = 1000.0
# 3: total_mass/total_cog now include equipment/point/design masses (schema 2 left them out
# entirely); the new "non_discipline" roll-up carries their own mass/cog/count.
SCHEMA_VERSION = 3

# Fabrication-detail joint spec_name -> (slug, display name). The slug matches the
# Detailing engine's advertised joint-type slug (see detailing_catalog.py) so the
# viewer's per-type counts line up; ``adapy.<slug>`` is the connection spec_name.
_JOINT_DISPLAY: dict[str, str] = {
    "girder_gusset": "Girder gusset",
    "column_base_plate": "Column base plate",
    "box_to_box": "Box-to-box",
}


def _joint_slug(spec_name: str | None) -> str:
    """``"adapy.girder_gusset"`` -> ``"girder_gusset"`` (the detailing joint slug)."""
    if not spec_name:
        return "unknown"
    return spec_name.split(".", 1)[1] if "." in spec_name else spec_name


def _joints_takeoff(part: "Part") -> dict:
    """Per-joint overview from the compiled model's fabrication-detail connections.

    Walks every :class:`~ada.api.connections.joints.Connection` parked under the
    detailing stage's ``Part("Joints")`` and reads its ``connection_info`` record
    (name, spec_name, member roles, plate/weld names, centre). Returns a total
    count, a per-type roll-up (``by_type`` — slug/name/count, the data behind the
    Detailing tab's "N detected" badge) and a per-instance ``items`` table (the
    Joints overview). Empty when the model carries no detailing joints.
    """
    from ada.api.connections.joints import Connection

    items: list[dict] = []
    by_type: dict[str, dict] = {}
    for conn in part.get_all_parts_in_assembly(by_type=Connection):
        info = (getattr(conn, "metadata", None) or {}).get("connection_info") or {}
        spec_name = info.get("spec_name") or getattr(conn, "spec_name", None)
        slug = _joint_slug(spec_name)
        name = _JOINT_DISPLAY.get(slug, slug.replace("_", " ").title())
        roles = info.get("member_roles") or {}
        members = sorted({m for names in roles.values() for m in (names or [])})
        plate_names = list(info.get("plate_names") or [])
        weld_names = list(info.get("weld_names") or [])
        row = by_type.setdefault(slug, {"slug": slug, "name": name, "count": 0})
        row["count"] += 1
        items.append(
            {
                "name": info.get("name") or conn.name,
                "slug": slug,
                "type": name,
                "members": members,
                "plates": len(plate_names),
                "welds": len(weld_names),
                "centre": info.get("centre"),
            }
        )

    by_type_rows = sorted(by_type.values(), key=lambda r: r["count"], reverse=True)
    items.sort(key=lambda r: (r["slug"], r["name"]))
    return {"count": len(items), "by_type": by_type_rows, "items": items}


def classify_discipline(obj) -> Discipline:
    """Classify a physical object into one of the four disciplines (or ``other``).

    The routed-run ``segment_ifc_class`` metadata is authoritative (it is the
    discipline tag the router stamps on every duct/tray/pipe run); the object type
    is the fallback for structural steel and bare pipe segments.
    """
    from ada import Beam, Pipe, Plate
    from ada.api.piping.base_piping import PipeSegElbow, PipeSegStraight

    seg_class = (getattr(obj, "metadata", None) or {}).get("segment_ifc_class")
    if seg_class in _SEG_CLASS_DISCIPLINE:
        return _SEG_CLASS_DISCIPLINE[seg_class]  # type: ignore[return-value]

    if isinstance(obj, (Pipe, PipeSegStraight, PipeSegElbow)):
        return "piping"
    if isinstance(obj, Plate):
        return "structural"
    if isinstance(obj, Beam):  # exact Beam and any straight/curved structural beam
        return "structural"
    return "other"


def _rho(obj) -> float:
    """Material density (kg/m^3) for an object, defaulting to steel if absent."""
    mat = getattr(obj, "material", None)
    model = getattr(mat, "model", None)
    rho = getattr(model, "rho", None)
    return float(rho) if rho else 7850.0


def _section_area(section) -> float:
    """Cross-section steel area ``Ax`` (m^2); ``0.0`` if it cannot be resolved."""
    try:
        return float(section.properties.Ax)
    except Exception:
        return 0.0


def _pipe_size_label(section) -> str:
    """Nominal outer-diameter label for a round pipe section (e.g. ``"Ø60 mm"``)."""
    r = getattr(section, "r", None)
    if r:
        return f"Ø{round(float(r) * 2 * 1000):g} mm"
    return section.name


def _box_size_label(section) -> str:
    """``width×height`` label (mm) for a rectangular duct section."""
    w = float(getattr(section, "w_top", 0.0) or 0.0) * 1000
    h = float(getattr(section, "h", 0.0) or 0.0) * 1000
    return f"{w:g}×{h:g}"


def _tray_size_label(section) -> str:
    """Tray-width label (mm). The channel web height carries the tray width."""
    h = float(getattr(section, "h", 0.0) or 0.0) * 1000
    return f"{h:g} mm"


class _Acc:
    """Mass/COG accumulator (kg, mass-weighted position sum)."""

    __slots__ = ("mass", "moment", "count")

    def __init__(self) -> None:
        self.mass = 0.0
        self.moment = np.zeros(3)
        self.count = 0

    def add(self, cog, mass_kg: float) -> None:
        self.mass += mass_kg
        self.moment += np.asarray(cog, dtype=float) * mass_kg
        self.count += 1

    def cog(self) -> list[float]:
        if self.mass <= 1e-12:
            return [0.0, 0.0, 0.0]
        return [round(float(v), 4) for v in (self.moment / self.mass)]

    def mass_t(self) -> float:
        return round(float(self.mass) / _KG_PER_TONNE, 4)


def model_takeoff(part: "Part", *, source_name: str | None = None, mass_cache: dict | None = None) -> dict:
    """Compute the discipline-organised quantity take-off for ``part``.

    ``part`` is a compiled :class:`ada.Part`/:class:`ada.Assembly` (the procedural
    builder's output). Returns a plain JSON-able ``dict`` with total mass + COG +
    object count (now including equipment/point/design masses -- see
    :data:`NON_DISCIPLINE_ORDER`), a per-discipline mass/COG roll-up (``disciplines``)
    plus the non-discipline one (``non_discipline``), and per-discipline take-off
    tables (beams-by-section, plates-by-thickness, pipe/duct/tray segments by size,
    fittings, major items). All lengths are metres, areas m^2, masses tonnes.
    """
    import ada

    disc_acc: dict[str, _Acc] = {k: _Acc() for k in DISCIPLINE_ORDER}
    non_disc_acc: dict[str, _Acc] = {k: _Acc() for k in NON_DISCIPLINE_ORDER}

    bbox_min = np.full(3, np.inf)
    bbox_max = np.full(3, -np.inf)

    def _grow_bbox(*points) -> None:
        nonlocal bbox_min, bbox_max
        for p in points:
            arr = np.asarray(p, dtype=float)
            bbox_min = np.minimum(bbox_min, arr)
            bbox_max = np.maximum(bbox_max, arr)

    # Per-object mass for the "major items" table (name, discipline, mass_t, cog).
    major: list[tuple[str, str, float, list[float]]] = []

    # --- structural: beams by section -------------------------------------
    beams_by_section: dict[str, dict] = {}
    for bm in part.get_all_physical_objects(by_type=ada.Beam):
        try:
            cached = mass_cache.get(id(bm)) if mass_cache is not None else None
            if cached is not None:
                cog, _vol, mass_kg = cached
                if mass_kg is None:
                    continue
            else:
                cog, eff_len = bm.offset_helper.get_cog_and_length()
                vol = float(bm.section.properties.Ax) * float(eff_len)
                rho = bm.material.model.rho
                mass_kg = float(vol * rho)
                if mass_cache is not None:
                    mass_cache[id(bm)] = (cog, vol, mass_kg)
        except Exception:
            continue
        length = float(bm.length)
        sec = bm.section.name
        row = beams_by_section.setdefault(sec, {"section": sec, "count": 0, "length": 0.0, "mass": 0.0})
        row["count"] += 1
        row["length"] += length
        row["mass"] += mass_kg / _KG_PER_TONNE
        disc_acc["structural"].add(cog, mass_kg)
        _grow_bbox(bm.n1.p, bm.n2.p)
        major.append((bm.name, "structural", mass_kg / _KG_PER_TONNE, [round(float(v), 3) for v in cog]))

    # --- structural: plates by thickness ----------------------------------
    plates_by_thk: dict[float, dict] = {}
    for pl in part.get_all_physical_objects(by_type=ada.Plate):
        try:
            area = float(pl.poly.get_area())
            cached = mass_cache.get(id(pl)) if mass_cache is not None else None
            if cached is not None:
                cog, _vol, mass_kg = cached
                if mass_kg is None:
                    continue
            else:
                vol = float(pl.t) * area
                mass_kg = float(vol * pl.material.model.rho)
                cog = pl.get_cog()
                if mass_cache is not None:
                    mass_cache[id(pl)] = (cog, vol, mass_kg)
        except Exception:
            continue
        thk = round(float(pl.t), 6)
        label = f"PL{round(thk * 1000):g}"
        row = plates_by_thk.setdefault(thk, {"label": label, "thickness": thk, "count": 0, "area": 0.0, "mass": 0.0})
        row["count"] += 1
        row["area"] += area
        row["mass"] += mass_kg / _KG_PER_TONNE
        disc_acc["structural"].add(cog, mass_kg)
        for pt in pl.poly.points3d:
            _grow_bbox(pt)
        major.append((pl.name, "structural", mass_kg / _KG_PER_TONNE, [round(float(v), 3) for v in cog]))

    # --- piping: pipes -> segments by nominal size ------------------------
    pipe_by_size: dict[str, dict] = {}
    n_elbows = 0
    n_flanges = 0
    from ada.api.piping.base_piping import PipeSegElbow, PipeSegStraight

    for pipe in part.get_all_physical_objects(by_type=ada.Pipe):
        pipe_mass_kg = 0.0
        pipe_moment = np.zeros(3)
        for seg in pipe.segments:
            rho = _rho(seg)
            area = _section_area(seg.section)
            if isinstance(seg, PipeSegStraight):
                length = float(seg.length)
                mid = (np.asarray(seg.p1.p) + np.asarray(seg.p2.p)) / 2.0
                mass_kg = area * length * rho
                size = _pipe_size_label(seg.section)
                row = pipe_by_size.setdefault(size, {"size": size, "segments": 0, "length": 0.0, "mass": 0.0})
                row["segments"] += 1
                row["length"] += length
                row["mass"] += mass_kg / _KG_PER_TONNE
                disc_acc["piping"].add(mid, mass_kg)
                _grow_bbox(seg.p1.p, seg.p2.p)
            elif isinstance(seg, PipeSegElbow):
                n_elbows += 1
                p1 = np.asarray(seg.p1.p if hasattr(seg.p1, "p") else seg.p1)
                p3 = np.asarray(seg.p3.p if hasattr(seg.p3, "p") else seg.p3)
                length = float(np.linalg.norm(p3 - p1))
                mid = (p1 + p3) / 2.0
                mass_kg = area * length * rho
                disc_acc["piping"].add(mid, mass_kg)
            else:
                continue
            pipe_mass_kg += mass_kg
            pipe_moment += mid * mass_kg
        # flanged end connections ~ endpoints of each pipe run
        n_flanges += 2
        pipe_cog = (pipe_moment / pipe_mass_kg) if pipe_mass_kg > 1e-12 else np.zeros(3)
        major.append((pipe.name, "piping", pipe_mass_kg / _KG_PER_TONNE, [round(float(v), 3) for v in pipe_cog]))

    # --- hvac (duct) + electrical (cable tray): swept runs ----------------
    duct_by_size: dict[str, dict] = {}
    tray_by_size: dict[str, dict] = {}
    for obj in part.get_all_physical_objects():
        seg_class = (getattr(obj, "metadata", None) or {}).get("segment_ifc_class")
        if seg_class not in ("IfcDuctSegment", "IfcCableSegment"):
            continue
        n1 = getattr(obj, "n1", None)
        n2 = getattr(obj, "n2", None)
        if n1 is None or n2 is None:
            continue
        p1 = np.asarray(n1.p)
        p2 = np.asarray(n2.p)
        length = float(np.linalg.norm(p2 - p1))
        mid = (p1 + p2) / 2.0
        section = obj.section
        area_x = _section_area(section)
        rho = _rho(obj)
        mass_kg = area_x * length * rho
        _grow_bbox(p1, p2)
        if seg_class == "IfcDuctSegment":
            size = _box_size_label(section)
            w = float(getattr(section, "w_top", 0.0) or 0.0)
            h = float(getattr(section, "h", 0.0) or 0.0)
            surf = 2.0 * (w + h) * length
            row = duct_by_size.setdefault(size, {"size": size, "segments": 0, "length": 0.0, "area": 0.0, "mass": 0.0})
            row["segments"] += 1
            row["length"] += length
            row["area"] += surf
            row["mass"] += mass_kg / _KG_PER_TONNE
            disc_acc["hvac"].add(mid, mass_kg)
        else:  # IfcCableSegment
            size = _tray_size_label(section)
            row = tray_by_size.setdefault(size, {"size": size, "segments": 0, "length": 0.0, "mass": 0.0})
            row["segments"] += 1
            row["length"] += length
            row["mass"] += mass_kg / _KG_PER_TONNE
            disc_acc["electrical"].add(mid, mass_kg)

    # --- non-discipline objects: equipment placeholders and mass points ---
    from ada import MassPoint, Shape

    n_objects = 0
    for obj in part.get_all_physical_objects():
        n_objects += 1
        if classify_discipline(obj) != "other":
            continue
        mass = getattr(obj, "mass", None)
        if not (isinstance(obj, Shape) and mass):
            continue
        cog = getattr(obj, "cog_abs", None)
        if cog is None:
            continue
        if isinstance(obj, MassPoint):
            mass_kind = (getattr(obj, "metadata", None) or {}).get("mass_kind")
            if mass_kind == "design":
                key = "design_masses"
            elif mass_kind == "equipment":
                key = "equipment"
            else:
                key = "point_masses"  # unset or "point": a plain point mass
        else:
            key = "equipment"  # a non-MassPoint Shape with a mass: an equipment placeholder
        non_disc_acc[key].add(cog, float(mass))

    # --- roll-up ----------------------------------------------------------
    def _round_rows(rows: list[dict], numeric: tuple[str, ...]) -> list[dict]:
        out = []
        for r in rows:
            rr = dict(r)
            for c in numeric:
                if c in rr and isinstance(rr[c], (int, float)):
                    rr[c] = round(float(rr[c]), 4)
            out.append(rr)
        return out

    beams_rows = _round_rows(
        sorted(beams_by_section.values(), key=lambda r: r["length"], reverse=True), ("length", "mass")
    )
    plates_rows = _round_rows(
        sorted(plates_by_thk.values(), key=lambda r: r["area"], reverse=True), ("area", "mass", "thickness")
    )
    pipe_rows = _round_rows(sorted(pipe_by_size.values(), key=lambda r: r["length"], reverse=True), ("length", "mass"))
    duct_rows = _round_rows(
        sorted(duct_by_size.values(), key=lambda r: r["length"], reverse=True), ("length", "area", "mass")
    )
    tray_rows = _round_rows(sorted(tray_by_size.values(), key=lambda r: r["length"], reverse=True), ("length", "mass"))

    total = _Acc()
    for k in DISCIPLINE_ORDER:
        total.mass += disc_acc[k].mass
        total.moment += disc_acc[k].moment
        total.count += disc_acc[k].count
    for k in NON_DISCIPLINE_ORDER:
        total.mass += non_disc_acc[k].mass
        total.moment += non_disc_acc[k].moment
        total.count += non_disc_acc[k].count

    disciplines = []
    for k in DISCIPLINE_ORDER:
        acc = disc_acc[k]
        disciplines.append(
            {
                "key": k,
                "name": DISCIPLINE_NAMES[k],
                "mass": acc.mass_t(),
                "cog": acc.cog(),
                "count": acc.count,
            }
        )

    non_discipline = []
    for k in NON_DISCIPLINE_ORDER:
        acc = non_disc_acc[k]
        non_discipline.append(
            {
                "key": k,
                "name": NON_DISCIPLINE_NAMES[k],
                "mass": acc.mass_t(),
                "cog": acc.cog(),
                "count": acc.count,
            }
        )

    if not np.isfinite(bbox_min).all():
        bbox = [0.0, 0.0, 0.0]
    else:
        bbox = [round(float(v), 3) for v in (bbox_max - bbox_min)]

    major.sort(key=lambda t: t[2], reverse=True)
    major_items = [
        {"name": name, "discipline": disc, "mass": round(mass, 4), "cog": cog} for name, disc, mass, cog in major[:12]
    ]

    joints = _joints_takeoff(part)

    return {
        "schema_version": SCHEMA_VERSION,
        "source_name": source_name,
        "units": {"length": "m", "mass": "tonne", "area": "m2"},
        "objects": n_objects,
        "total_mass": total.mass_t(),
        "total_cog": total.cog(),
        "bbox": bbox,
        "disciplines": disciplines,
        "non_discipline": non_discipline,
        "structural": {
            "mass": disc_acc["structural"].mass_t(),
            "beams": beams_rows,
            "plates": plates_rows,
        },
        "piping": {
            "mass": disc_acc["piping"].mass_t(),
            "segments": pipe_rows,
            "fittings": [{"name": "Elbows", "count": n_elbows}, {"name": "Flanges", "count": n_flanges}],
        },
        "hvac": {
            "mass": disc_acc["hvac"].mass_t(),
            "segments": duct_rows,
            "fittings": [],
        },
        "electrical": {
            "mass": disc_acc["electrical"].mass_t(),
            "trays": tray_rows,
            "cables": [],
        },
        "joints": joints,
        "major_items": major_items,
    }


# The workbook / CSV writers live in ``ada.core.takeoff_tables`` (stdlib-only, shipped in the slim API image).
from ada.core.takeoff_tables import (  # noqa: E402,F401
    _EXPORT_TABS,
    _TAB_SHEET_NAMES,
    _TAB_TABLES,
    takeoff_to_csv,
    takeoff_to_xlsx_bytes,
)
