"""Objects the CAD backend cannot build, or not well, in its STEP document all the same.

The B-rep writer (``Part.to_stp``) builds every object with the CAD backend and hands the shapes to
one document. An object the backend has no builder for was left out of the file. The kernel-free
AP242 writer has a B-rep for some of those (a sweep along an alignment curve): that B-rep is written
to memory, read back as a backend shape and added to the same document, so the objects the backend
did build keep the form it gave them.

Sweeps never go to the backend first (:class:`SolidsFirst`): along any path but lines and arcs it lofts
facets, along an alignment curve it can lose most of the solid, and a swept disk comes out beside its path.
Neither do the shells a reader makes of the solids of a STEP file: the backend sews their faces into a shell,
in which no reader finds a solid.
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

from ada.api.beams import BeamCurved, BeamSweep
from ada.api.plates import Plate, PlateCurved
from ada.api.primitives import PrimExtrude, PrimSweep
from ada.config import logger
from ada.geom.sweep_brep import SweepUnsupported

from .ap242_stream import (
    Ap242StreamWriter,
    StreamTally,
    name_list,
    step_length_unit,
    write_stream_object,
)

#: The objects without a stated geometry whose solid can be a sweep along a path.
_MAY_BE_SWEPT = (BeamCurved, BeamSweep, PrimSweep)


class SolidsFirst:
    """Builds the sweeps of one file from their exact or smooth B-rep; ``faceted`` names those that have none and
    that the backend therefore lofts. Closed shells become solids, where they bound one."""

    def __init__(self):
        self.faceted: list[str] = []
        self._last = None

    def solid_of(self, obj):
        """The backend shape of a swept object or of a closed shell, in its local system, or None for the backend
        to build it."""
        solid = self._solid_of(obj)
        self._last = None if solid is None else obj
        return solid

    def check(self, obj, shape) -> None:
        """Report ``shape``, as it is written of ``obj``, if it is from here and reads back as another solid."""
        if obj is self._last:
            report_misread(shape, obj.name)

    def _solid_of(self, obj):
        import ada.geom.solids as so
        from ada.cad import active_backend

        from .cut_solids import SHELLS, built_solid

        if isinstance(obj, PlateCurved):
            return self._solid_of_curved_plate(obj)
        geom = getattr(obj, "geom", None)
        if getattr(obj, "_occ_cache", None) is not None:
            return None
        if _has_spline_outline(obj, geom):
            return self._solid_of_spline_extrusion(obj)
        if geom is not None and isinstance(geom.geometry, SHELLS):
            return self._solid_of_shell(obj.solid_geom(), obj.name)
        swept = (so.FixedReferenceSweptAreaSolid, so.SweptDiskSolid)
        # No need to derive the geometry of an object that is no sweep: the backend does so again.
        if not isinstance(geom.geometry, swept) if geom is not None else not isinstance(obj, _MAY_BE_SWEPT):
            return None
        try:
            solid = obj.solid_geom()
        except Exception:  # noqa: BLE001 - the backend route reports what is wrong with it
            return None
        if not isinstance(solid.geometry, swept):
            return None
        try:
            return built_solid(solid, active_backend())
        except SweepUnsupported as exc:
            if isinstance(solid.geometry, so.SweptDiskSolid):
                raise NotImplementedError(f"no STEP form for SweptDiskSolid: {exc}") from exc
            logger.warning("STEP: %r is lofted, as it has no smooth form: %s", obj.name, exc)
            self.faceted.append(obj.name)
            return None

    def _solid_of_spline_extrusion(self, obj):
        """The backend extrudes points sampled on a B-spline in an outline: a flat face for each. The extrusion's own
        B-rep has the curve."""
        from ada.cad import active_backend

        from .cut_solids import shell_solid, with_cuts
        from .solid_shells import solids_of

        backend = active_backend()
        solid, why = None, "its faces bound no valid solid"
        try:
            geom = obj.solid_geom()
            uncut, reason = solids_of(geom.geometry)
            solid = shell_solid(uncut[0][0], backend) if len(uncut) == 1 else None
            if solid is not None:
                return with_cuts(solid, geom.bool_operations, backend)
            why = reason or why
        except Exception as exc:  # noqa: BLE001 - the backend route is left, and reports what is wrong with the object
            why = f"{type(exc).__name__}: {exc}"
        logger.warning("STEP: the spline edges of %r are written as flat faces: %s", obj.name, why)
        self.faceted.append(obj.name)
        return None

    def _solid_of_curved_plate(self, plate):
        """The thickness of a curved plate is stated as a closed shell. Its own body goes before that: one given from
        outside, or the face extruded by the backend."""
        from ada.cad import active_backend

        from .cut_solids import SHELLS, with_cuts

        geom = None if plate.has_own_body else plate.solid_geom()
        if geom is not None and isinstance(geom.geometry, SHELLS):
            solid = self._solid_of_shell(geom, plate.name, thickened=True)
            if solid is not None:
                return solid
        if not plate.booleans:
            return None
        return with_cuts(plate.solid_occ(), [b.operation(plate) for b in plate.booleans], active_backend())

    @staticmethod
    def _solid_of_shell(geom, name, thickened=False):
        import ada.geom.surfaces as su
        from ada.cad import active_backend

        from .cut_solids import shell_solid, with_cuts

        backend = active_backend()
        solid = shell_solid(geom.geometry, backend, thickened)
        if solid is None:
            if isinstance(geom.geometry, su.ClosedShell):
                logger.warning("STEP: %r is written as a shell: its faces close, but bound no valid solid", name)
            return None
        return with_cuts(solid, geom.bool_operations, backend)


def _has_spline_outline(obj, geom) -> bool:
    """Whether ``obj`` is an outline with a B-spline in it, extruded: a plate or a solid with such an outline, or a
    shape (``geom``) that states one."""
    import ada.geom.curves as cu
    import ada.geom.solids as so
    import ada.geom.surfaces as su
    from ada.api.curves import SplineSegment

    if geom is None:
        if not isinstance(obj, (Plate, PrimExtrude)):
            return False
        return any(isinstance(segment, SplineSegment) for segment in obj.poly.segments3d)
    g = geom.geometry
    if type(g) is not so.ExtrudedAreaSolid or not isinstance(g.swept_area, su.ArbitraryProfileDef):
        return False
    for curve in (g.swept_area.outer_curve, *(g.swept_area.inner_curves or [])):
        if any(isinstance(c, cu.BSplineCurveWithKnots) for c in getattr(curve, "segments", None) or [curve]):
            return True
    return False


def is_shell(shape, backend) -> bool:
    """Whether ``shape`` is faces that bound no solid: a CAD kernel finds none in what is written of it."""
    return not backend.solids(shape) and bool(backend.faces(shape))


def _shapes_once(read, backend) -> list:
    """The shapes of ``read_step_shapes``, each once: several solids of one object come as one compound, and then each
    once more."""
    shapes = [r.shape for r in read]
    compound = [shape for shape in shapes if len(backend.solids(shape)) > 1]
    return compound[:1] or shapes


def report_misread(shape, name) -> bool:
    """Whether a CAD kernel reads another volume from a file of the solids of ``shape`` than they have; a warning says
    so. Faces that bound no solid have no volume to compare.

    Only a shape with a surface of revolution is written and read for it. Where such a surface begins on the border of
    its face, a last digit decides between the face and the rest of the turn, and either makes a valid solid."""
    from ada.cad import active_backend

    backend = active_backend()
    try:
        solids = backend.solids(shape)
        if not any(backend.face_surface_type(f) == "revolution" for s in solids for f in backend.faces(s)):
            return False
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shape.stp"
            # Not write_step: it writes a shape that carries a location twice.
            n = len(solids)
            backend.write_step_solids(solids, ["solid"] * n, [(0.6, 0.6, 0.6)] * n, str(path))
            read = backend.read_step_shapes(path.read_bytes(), "M")
        found = [s for once in _shapes_once(read, backend) for s in backend.solids(once)]
        volume, stated = (sum(backend.volume(s) for s in some) for some in (found, solids))
    except Exception as exc:  # noqa: BLE001 - a check that cannot be made does not cost the file
        logger.debug("STEP: %r is not checked: %s", name, exc)
        return False
    if abs(volume - stated) <= 1e-4 * abs(stated):
        return False
    logger.warning("STEP: %r has a volume of %g, but a CAD kernel reads %g from the file", name, stated, volume)
    return True


def add_unbuilt_solids(
    step_writer,
    unbuilt: list,
    num_written: int,
    units,
    as_solids: bool = True,
    faceted: list | None = None,
    shells: list | None = None,
) -> dict:
    """Add the ``(object, reason)`` of ``unbuilt`` to ``step_writer`` and return the stats of the whole file
    (:meth:`StreamTally.stats`), ``num_written`` objects of it being there already, those named in ``faceted`` as facets
    and those in ``shells`` as shells. ``as_solids`` False (a file of shells) only counts them."""
    from ada.cad import active_backend

    tally = StreamTally(emitted=num_written, faceted=list(faceted or []), shells=list(shells or []))
    added = []
    backend = active_backend() if unbuilt else None
    for obj, reason in unbuilt:
        shapes, as_facets = _stream_shapes(obj, units) if as_solids else ([], False)
        for shape in shapes:
            report_misread(shape, obj.name)
            step_writer.add_shape(shape, obj.name, rgb_color=obj.color.rgb)
        if shapes:
            added.append(obj.name)
            if is_shell(shapes[0], backend):
                tally.shells.append(obj.name)
        tally.add(obj, bool(shapes), as_facets, reason)
    if added:
        logger.warning(
            "STEP: %d object(s) the CAD backend cannot build are written with the kernel-free writer: %s",
            len(added),
            name_list(added),
        )
    tally.log()
    return tally.stats()


def _stream_shapes(obj, units) -> tuple[list, bool]:
    """The backend shapes of what the kernel-free writer makes of ``obj``, and whether that is facets."""
    from ada.cad import active_backend

    length_unit, length_prefix = step_length_unit(units)
    fh = io.StringIO()
    try:
        # No assembly tree: a shape read from one carries its occurrence's location, and the document
        # writer then writes the shape a second time, for that location.
        writer = Ap242StreamWriter(fh, length_unit=length_unit, length_prefix=length_prefix, assembly=False)
        with writer:
            done, faceted, _ = write_stream_object(writer, obj, None)
        if not done:
            return [], False
        backend = active_backend()
        read = backend.read_step_shapes(fh.getvalue().encode(), str(getattr(units, "value", units)).upper())
    except Exception as exc:  # noqa: BLE001 - the object is counted as skipped, with its first reason
        logger.warning("STEP: the kernel-free writer cannot add %r either: %s", getattr(obj, "name", obj), exc)
        return [], False
    return _shapes_once(read, backend), faceted
