"""Streaming STEP → STEP (AP242) re-export — per-solid, no full Assembly.

Large CAD STEP assemblies (a multi-GB reference assembly) OOM-kill / time out through the
full-OCC ``ada.from_step`` → ``to_stp`` path: OCC builds the whole compound + an
XCAF document in memory before writing. This streams instead — the native NGEOM
reader yields one ``ada.geom.Geometry`` per solid (analytic B-rep incl. B-spline
surfaces/curves and swept surfaces, plus colour + world-placement transforms +
assembly path), and each is hand-authored straight to STEP Part-21 text by
:class:`Ap242StreamWriter`. Peak memory is O(one solid), never the whole model.

No tessellation: the analytic B-rep is preserved end-to-end. A solid whose
geometry uses a surface/curve the writer can't emit kernel-free is counted in
``skipped`` (with the offending type) rather than silently dropped.
"""

from __future__ import annotations

import pathlib
from collections import Counter
from typing import Callable

from ada.config import logger

ProgressFn = Callable[[str, float], None]


def _unsupported_kind(gi) -> str:
    """Best-effort name of the first surface/curve type the writer can't emit,
    for the skip log — so 'no geometry left behind' has a concrete target."""
    import ada.geom.curves as cu
    import ada.geom.surfaces as su

    emittable_surf = (
        su.Plane,
        su.CylindricalSurface,
        su.ConicalSurface,
        su.SphericalSurface,
        su.ToroidalSurface,
        su.BSplineSurfaceWithKnots,
        su.SurfaceOfLinearExtrusion,
        su.SurfaceOfRevolution,
    )
    emittable_curve = (cu.Line, cu.Circle, cu.Ellipse, cu.BSplineCurveWithKnots)
    faces = getattr(gi, "cfs_faces", None) or ([gi] if hasattr(gi, "face_surface") else [])
    for f in faces:
        s = getattr(f, "face_surface", None)
        if s is not None and not isinstance(s, emittable_surf):
            return f"surface:{type(s).__name__}"
        for fb in getattr(f, "bounds", []):
            loop = fb.bound
            for oe in getattr(loop, "edge_list", []):
                ec = getattr(oe, "edge_element", oe)
                eg = getattr(ec, "edge_geometry", None)
                if eg is not None and not isinstance(eg, emittable_curve):
                    return f"curve:{type(eg).__name__}"
    return f"geometry:{type(gi).__name__}"


#: Metres per unit -> the SI prefix that states it.
_SI_PREFIXES = {1.0: "", 1e3: "KILO", 1e-1: "DECI", 1e-2: "CENTI", 1e-3: "MILLI", 1e-6: "MICRO"}


def _si_prefix(scale: float) -> str | None:
    """The SI prefix of a length unit of ``scale`` metres, "" for the metre; None when it has none."""
    return next((p for s, p in _SI_PREFIXES.items() if abs(scale / s - 1.0) < 1e-9), None)


def _report_surfaces_as_solids(src_path: str | pathlib.Path, told: int) -> None:
    """Say how many surface models of a file the native reader read are written as closed solids: it gives the faces
    of a solid and of a surface alike. It reads them only where the pure-Python reader, which tells them apart and
    gave ``told`` of them, stops at something else in the file (``surfaces_python_tells``)."""
    from ada.cadit.step._not_kept import report_surfaces_as_solids
    from ada.cadit.step.write._solid_source import SURFACE_MODEL, file_census

    if (n := (file_census(src_path) or {}).get(SURFACE_MODEL, 0) - told) > 0:
        report_surfaces_as_solids("python step writer", "stream_step_to_step", src_path, SURFACE_MODEL, n)


def _report_mesh_sets(src_path: str | pathlib.Path) -> dict[str, int]:
    """Say how many TESSELLATED_GEOMETRIC_SETs have nothing in them that a reader takes, and return it by type."""
    from ada.cadit.step.write._solid_source import MESH_SET, file_census
    from ada.fem.formats import conversion_report

    if not (n := getattr(file_census(src_path), "unread_mesh_sets", 0)):
        return {}
    why = "no reader takes what is in the set"
    logger.warning("stream_step_to_step: left out %d %s of %s: %s", n, MESH_SET, src_path, why)
    conversion_report.current().omitted("python step reader", MESH_SET, str(src_path), why, count=n)
    return {MESH_SET: n}


def stream_step_to_step(
    src_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    *,
    schema: str = "AP242",
    on_progress: ProgressFn | None = None,
) -> dict:
    """Stream a STEP file to a new AP242 STEP file, one solid at a time.

    Returns stats ``{emitted, skipped, total, instances, total_instances, reasons}``.
    ``emitted``/``skipped``/``total`` count *solids*; ``instances`` is the number of
    placed instances written (one NAUO placement per occurrence — a mapped solid used
    N times counts N) and ``total_instances`` every placed instance seen in the source
    (emitted + skipped). The instance counts are the cross-format parity metric, so a
    caller never has to re-parse the output to count it. ``reasons`` maps the first
    unsupported surface/curve type to its skip count. ``not_read`` counts, by entity type, what the reader did not
    give, which is in none of the other numbers.

    A surface stays a surface, open or closed, and a solid a solid. A solid in another length unit than that of the
    file is written in the one of the file.

    What the reader does not take (``report_python_losses``) and surface models that become solids, as in a file the
    pure-Python reader stops at, are reported in a warning and in the conversion report.

    The file declares the length unit of the source; one in another unit than an SI one (inches) is
    written in metres.
    """
    import numpy as np

    import ada.geom.surfaces as su
    from ada.cadit.step.read.stream_reader import detect_step_length_unit_scale
    from ada.cadit.step.write._solid_source import MESH_SET, read_solids
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
    from ada.cadit.step.write.solid_shells import solids_of
    from ada.fem.formats import conversion_report
    from ada.geom.scaling import scale_apart, scale_geometry, scale_item

    prog = on_progress or (lambda *_: None)
    emitted = skipped = total = 0
    instances = total_instances = 0
    native_read = False
    surfaces = 0
    reasons: Counter = Counter()

    unit = detect_step_length_unit_scale(src_path)
    prefix = _si_prefix(unit)
    # The fast native reader first, and the pure-Python one for a file the native one does not read as it is.
    source = read_solids(src_path, tell_surfaces=True)
    if prefix is None:
        source = (scale_geometry(geom, unit) for geom in source)

    prog("streaming-step", 0.1)
    with conversion_report.collect() as of_reader, open(out_path, "w") as fh:
        writer = Ap242StreamWriter(fh, schema=schema, assembly=True, length_prefix=prefix or None)
        writer.closed_edge_flags = True  # the readers keep the direction of a full circle there
        with writer:
            for geom in source:
                total += 1
                gi = geom.geometry.geometry if hasattr(geom.geometry, "geometry") else geom.geometry
                native_read = native_read or type(gi) is su.ConnectedFaceSet
                surfaces += type(gi) is su.ShellBasedSurfaceModel
                color = geom.color.rgb if geom.color is not None else None
                # True instancing: emit the solid's geometry ONCE (local coords), then
                # one placement+NAUO per instance. transforms[k] is the world 4x4 (None
                # => identity); instance_paths[k][:-1] is the nesting breadcrumb.
                mats = geom.transforms if geom.transforms else [None]
                paths = geom.instance_paths if geom.instance_paths else None
                base_name = str(geom.id) if geom.id not in (None, "") else f"solid_{total}"
                by_scale: dict[float, list] = {}  # STEP placements do not scale: that goes into the geometry
                for k, m in enumerate(mats):
                    scale, tf = scale_apart(None if m is None else [float(v) for v in np.asarray(m).reshape(-1)])
                    pp = list(paths[k][:-1]) if (paths and k < len(paths) and paths[k]) else None
                    by_scale.setdefault(scale, []).append((tf, pp))
                total_instances += len(mats)
                solids, why_not = solids_of(geom)
                placed = []
                for scale, inst in by_scale.items():
                    for g, voids in solids:
                        if scale != 1.0:
                            g, voids = scale_item(g, scale), [scale_item(void, scale) for void in voids]
                        placed.append(
                            writer.add_solid_instances(g, name=base_name, color=color, instances=inst, voids=voids)
                        )
                if placed and all(placed):
                    emitted += 1
                    instances += len(mats)
                else:
                    skipped += 1
                    reasons[why_not or _unsupported_kind(gi)] += 1
                if total % 500 == 0:
                    prog(f"streaming-step {total}", 0.1 + 0.8 * min(0.99, total / 10000.0))

    # The readers say what they leave out in the report only.
    not_read: Counter = Counter()
    for f in of_reader.of_kind(conversion_report.OMITTED):
        not_read[f.keyword] += f.count
    conversion_report.current().absorb(of_reader)
    if MESH_SET not in not_read:
        not_read.update(_report_mesh_sets(src_path))
    if native_read:
        _report_surfaces_as_solids(src_path, surfaces)
    if skipped:
        logger.warning("stream_step_to_step: %d/%d solids skipped (unsupported): %s", skipped, total, dict(reasons))
    prog("ready", 1.0)
    return {
        "emitted": emitted,
        "skipped": skipped,
        "total": total,
        "instances": instances,
        "total_instances": total_instances,
        "reasons": dict(reasons),
        "not_read": dict(not_read),
    }
