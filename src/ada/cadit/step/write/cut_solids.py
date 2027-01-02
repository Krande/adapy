"""Solids with boolean operations, evaluated for the kernel-free STEP writer.

STEP has an entity for a boolean result, but readers of B-rep files rarely take it, and the writer has no
kernel to cut with. When a CAD backend is there it makes the cut, and its result comes back as faces the
writer can state exactly. Without one, or when the result cannot be taken over whole, the solid is refused:
it must not go out as if nothing had been cut from it.
"""

from __future__ import annotations

import io
import os
import tempfile

import ada.geom.surfaces as su
from ada.config import logger
from ada.geom.booleans import BooleanResult, BoolOpEnum
from ada.geom.sweep_brep import SweepUnsupported, swept_solid_to_shell

#: What a reader makes of a solid: its faces, known to close or not.
SHELLS = (su.ClosedShell, su.ConnectedFaceSet)


class CutNotEvaluated(RuntimeError):
    """The boolean operations of a solid could not be carried out; the message says why."""


def has_cuts(geom) -> bool:
    return bool(getattr(geom, "bool_operations", None)) or isinstance(geom.geometry, BooleanResult)


def cut_solid_to_shells(geom) -> list[su.ClosedShell]:
    """The solids ``geom`` leaves after its boolean operations, each as one shell of exact faces."""
    try:
        from ada.cad import active_backend

        backend = active_backend()
    except Exception as exc:  # noqa: BLE001 - no backend installed
        raise CutNotEvaluated("boolean operations need a CAD backend") from exc
    try:
        solids = backend.solids(built_solid(geom, backend))
        found = [_solid_to_shell(s, backend) for s in solids]
    except CutNotEvaluated:
        raise
    except SweepUnsupported as exc:
        raise CutNotEvaluated(f"boolean operations on {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - whatever the backend cannot do leaves the solid out, counted
        raise CutNotEvaluated(f"boolean operations failed ({type(exc).__name__}: {exc})") from exc
    if not found:
        raise CutNotEvaluated("boolean operations left no solid")
    return found


def built_solid(geom, backend):
    """The backend shape of ``geom`` with its boolean operations carried out, sweeps from their own B-rep."""
    from ada.geom import Geometry

    g = geom.geometry if isinstance(geom, Geometry) else geom
    if isinstance(g, BooleanResult):
        shape = backend.boolean(
            g.operator, built_solid(g.first_operand, backend), built_solid(g.second_operand, backend)
        )
    else:
        shape = shell_solid(g, backend) if isinstance(g, SHELLS) else None
        if shape is None:
            swept = swept_solid_to_shell(g)
            shape = backend.build(Geometry("solid", g)) if swept is None else swept_shape(g, backend)
    return with_cuts(shape, getattr(geom, "bool_operations", None), backend)


def with_cuts(shape, bool_operations, backend):
    """``shape`` after ``bool_operations``, sweeps among the operands from their own B-rep."""
    from ada.cad.unite import apply_operations

    return apply_operations(backend, shape, bool_operations, lambda operand: built_solid(operand, backend))


def shell_solid(g, backend, thickened=False, as_stated=False):
    """The backend solid inside a shell that a reader made of one, its cavities included; None when the shell is open.

    The readers keep the faces only, and faces sewn together are a shell to a CAD kernel. Stated as a solid they
    come back as one when they close, and as loose faces when they do not. ``thickened``: ``g`` is a face with the
    thickness of a plate (``face_to_thick_shell``) and not from a file. ``as_stated``: only a solid that these faces
    make as they are written counts, not one the kernel finds between them."""
    from ada.cadit.ngeom.deserialize import connected_face_set_is_closed
    from ada.geom import Geometry
    from ada.geom.solids import AdvancedBrep

    from .solid_shells import solids_of

    ((outer, voids),), _ = solids_of(g)

    # The volume takes as long as the rest. The kernel turns the faces of a thickened face outwards by itself, unless an
    # edge is there for more than two of them: an outline that goes in and back out along a line.
    turned = thickened and connected_face_set_is_closed(outer)

    enclosed = []

    def stated():
        shape = swept_shape(outer, backend, voids, closed_edge_flags=True)
        enclosed.append(shape)
        return shape

    def built(how):
        try:
            solids = backend.solids(how())
            good = len(solids) == 1 and backend.is_valid(solids[0]) and (turned or backend.volume(solids[0]) > 0.0)
            # A shell more than was stated is a cavity of no volume, between faces that lie on each other. Written to a
            # file it comes back as another solid, or turns this one inside out.
            good = good and len(backend.shells(solids[0])) == 1 + len(voids)
            return solids[0] if good else None
        except Exception as exc:  # noqa: BLE001 - the next way, or the shell as it is
            logger.debug("no solid from the faces of a shell: %s", exc)
            return None

    solid = built(stated)
    if solid is None and enclosed and not as_stated and isinstance(g, su.ClosedShell):
        # Its edges do not match up to the last digit: the kernel finds the volume between the faces.
        def between():
            shape, *cavities = (backend.build(Geometry("solid", AdvancedBrep(shell))) for shell in (outer, *voids))
            for cavity in cavities:
                shape = backend.boolean(BoolOpEnum.DIFFERENCE, shape, cavity)
            return shape

        solid = built(between)
        if solid is not None:
            # Of two volumes that a bridge of no width joins, it gives one alone.
            volume = abs(backend.volume(enclosed[0]))
            if abs(backend.volume(solid) - volume) > 1e-4 * volume:
                solid = None
    return solid


def swept_shape(g, backend, voids=(), closed_edge_flags=False):
    """The backend shape of a sweep's exact or smooth B-rep, as the backend's own may be facets; or of a shell, with
    the shells of its cavities. ``closed_edge_flags``: see the writer; for the shells a STEP reader makes."""
    from .ap242_stream import Ap242StreamWriter

    fh = io.StringIO()
    with Ap242StreamWriter(fh, assembly=False) as writer:
        writer.closed_edge_flags = closed_edge_flags
        writer.add_brep(g, name="solid", voids=voids)
        if writer.refusal or writer.faceted_solids:
            raise SweepUnsupported(writer.refusal)
    shapes = backend.read_step_shapes(fh.getvalue().encode(), "M")
    if len(shapes) != 1:
        raise CutNotEvaluated("boolean operations on a swept solid the CAD backend cannot read")
    return shapes[0].shape


def _solid_to_shell(solid, backend) -> su.ClosedShell:
    from ada.cadit.step.read.stream_reader import stream_read_step

    if len(backend.shells(solid)) != 1:
        raise CutNotEvaluated("boolean operations left a closed cavity")
    fd, path = tempfile.mkstemp(suffix=".stp")
    os.close(fd)  # write_step opens by path
    try:
        backend.write_step([solid], ["solid"], [(0.6, 0.6, 0.6)], path, "m", "AP242")
        shells = [g.geometry for g in stream_read_step(path, local_pool=False, tolerant=True)]
    finally:
        os.remove(path)
    faces = [f for s in shells for f in getattr(s, "cfs_faces", [])]
    if len(shells) != 1 or len(faces) != len(backend.faces(solid)) or not all(f.bounds for f in faces):
        raise CutNotEvaluated("boolean operations left faces that have no exact form here")
    shell = su.ClosedShell(faces)
    # An outline through the pole of a sphere can come back round the other side of it: the piece cut away.
    written, volume = swept_shape(shell, backend, closed_edge_flags=True), backend.volume(solid)
    if not backend.is_valid(written) or abs(backend.volume(written) - volume) > 1e-6 * abs(volume):
        raise CutNotEvaluated("boolean operations left faces that read back as another solid")
    return shell
