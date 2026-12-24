from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Iterable

import ada
from ada import Units
from ada.base.types import GeomRepr
from ada.cad.exceptions import (
    UnableToCreateSolidOCCGeom,
    UnableToCreateSurfaceOCCGeom,
    UnableToTransformOCCShape,
)
from ada.config import Config, logger
from ada.visit.colors import Color

if TYPE_CHECKING:
    from OCC.Core.TopoDS import TopoDS_Shape

    from ada.base.physical_objects import BackendGeom
    from ada.occ.step.store import StepStore
    from ada.occ.step.writer import StepWriter


def _apply_world_placement(occ_geom, obj_, name_ref):
    """Move a backend body, built in the local system of ``obj_``, to the world by the absolute placement of
    ``obj_``. Returns None (logged) on failure when general_occ_silent_fail is set."""
    from ada.cad import active_backend

    try:
        matrix = obj_.world_matrix()
        if matrix is None:
            return occ_geom
        # Routed through the active backend, as occ_geom is a backend handle, not necessarily a raw TopoDS_Shape
        return active_backend().transform(occ_geom, matrix, True)
    except (RuntimeError, BaseException) as e:
        exc = traceback.format_exc()
        err_msg = f"Failed to transform geometry for {obj_.name} due to {e} from {name_ref} in {exc}"
        if Config().general_occ_silent_fail:
            logger.warning(err_msg)
            return None
        raise UnableToTransformOCCShape(err_msg)


def _instance_matrices(obj_) -> list | None:
    """The world matrices that take the placed body of ``obj_`` to each of its instances, flat, or None when it has
    only the one. A matrix is None where the instance is not a rigid, uniformly scaled copy."""
    transforms = getattr(getattr(obj_, "geom", None), "transforms", None)
    if not transforms:
        return None
    import numpy as np

    from ada.geom.scaling import rigid_and_scale

    world = obj_.world_matrix()
    world = np.eye(4) if world is None else np.asarray(world, dtype=float)
    # The instance's matrix comes before the object's own placement, which the body has already.
    back = np.linalg.inv(world)
    moves = [world @ np.asarray(m, dtype=float) @ back for m in transforms]
    return [m.ravel().tolist() if rigid_and_scale(m) is not None else None for m in moves]


def _array(flat):
    import numpy as np

    return np.asarray(flat, dtype=float).reshape(4, 4)


class OCCStore:
    @staticmethod
    def get_step_writer(schema: str | None = None) -> StepWriter:
        from ada.occ.step.writer import StepSchema, StepWriter

        if schema:
            return StepWriter("AdaStep", schema=StepSchema(schema.upper()))
        return StepWriter("AdaStep")

    @staticmethod
    def get_reader(step_filepath) -> StepStore:
        from ada.occ.step.store import StepStore

        return StepStore(step_filepath)

    @staticmethod
    def shape_iterator(
        part: ada.Part | BackendGeom | StepStore,
        geom_repr: GeomRepr = GeomRepr.SOLID,
        render_override: dict[str, GeomRepr] = None,
        skipped: list | None = None,
        solid_of=None,
    ) -> tuple[BackendGeom, TopoDS_Shape]:
        """The backend shape of every physical object of ``part``, placed in the world.

        An object the backend cannot build is passed over with a warning. ``skipped``, a list, collects them as
        ``(object, reason)``, for a caller that writes them another way or counts them, and an object with
        several instances (``Geometry.transforms``) then gives one shape for each. ``solid_of(object)`` may
        give another body than the backend's own, in the local system of the object, or None to leave it at that.
        """

        def skip(obj_, reason) -> None:
            if skipped is not None:
                skipped.append((obj_, str(reason)))

        # StepStore lives behind the OCC kernel; under a pure-adacpp env (no
        # pythonocc) it is unimportable. It is only needed for the
        # ``isinstance(part, StepStore)`` branch below — the per-object handle
        # path is backend-neutral — so degrade gracefully when OCC is absent.
        try:
            from ada.occ.step.store import StepStore
        except ImportError:
            StepStore = None

        if render_override is None:
            render_override = {}

        if isinstance(geom_repr, str):
            geom_repr = GeomRepr.from_str(geom_repr)

        def safe_geom(obj_, name_ref=None):
            geo_repr = render_override.get(obj_.guid, geom_repr)
            if geo_repr == GeomRepr.SOLID:
                # A Shape carrying a bare curve geometry (sectionless SAT wire body, open
                # wireframe) has no solid to build — export the wire itself rather than
                # silently dropping the object (mirrors the tessellator's SOLID->LINE
                # downgrade). STEP carries wires natively (GEOMETRIC_CURVE_SET).
                from ada.geom.curves import CURVE_GEOM_TUPLE

                _g = getattr(obj_, "geom", None)
                if _g is not None and isinstance(getattr(_g, "geometry", None), CURVE_GEOM_TUPLE):
                    try:
                        from ada.cad import active_backend

                        occ_geom = active_backend().build(_g)
                    except (NotImplementedError, ImportError) as e:
                        logger.warning(f"Skipping {getattr(obj_, 'name', obj_)!r} in STEP export: {e}")
                        skip(obj_, e)
                        return None
                    return _apply_world_placement(occ_geom, obj_, name_ref)
                try:
                    occ_geom = solid_of(obj_) if solid_of is not None else None
                    if occ_geom is None:
                        occ_geom = obj_.solid_occ()
                except NotImplementedError as e:
                    # No renderable geometry on this shape — skip it rather than abort the
                    # whole export (a geometry-less object should never be fatal).
                    logger.warning(f"Skipping {getattr(obj_, 'name', obj_)!r} in STEP export: {e}")
                    skip(obj_, e)
                    return None
                except (RuntimeError, BaseException) as e:
                    exc = traceback.format_exc()
                    # obj_, not the enclosing loop's obj: a lone object (not a Part) has no loop,
                    # and naming obj there raised a NameError that hid the real build error.
                    err_msg = f'Failed to add shape {getattr(obj_, "name", obj_)} due to "{e}" from {name_ref} in {exc}'
                    if Config().general_occ_silent_fail:
                        logger.warning(err_msg)
                        skip(obj_, e)
                        return None
                    raise UnableToCreateSolidOCCGeom(err_msg)
            elif geo_repr == GeomRepr.SHELL:
                try:
                    occ_geom = obj_.shell_occ()
                except NotImplementedError as e:
                    logger.warning(f"Skipping {getattr(obj_, 'name', obj_)!r} in STEP export: {e}")
                    skip(obj_, e)
                    return None
                except (RuntimeError, BaseException) as e:
                    exc = traceback.format_exc()
                    err_msg = (
                        f"Failed to create shell geometry for {getattr(obj_, 'name', obj_)} due to {e} "
                        f"from {name_ref} in {exc}"
                    )
                    if Config().general_occ_silent_fail:
                        logger.warning(err_msg)
                        skip(obj_, e)
                        return None
                    raise UnableToCreateSurfaceOCCGeom(err_msg)
            else:
                raise ValueError(f"Invalid geometry representation {geo_repr}")

            return _apply_world_placement(occ_geom, obj_, name_ref)

        if StepStore is not None and isinstance(part, StepStore):
            for shape in part.iter_all_shapes(include_colors=True):
                yield shape

        if isinstance(part, (ada.Part, ada.Assembly)):
            for obj in part.get_all_physical_objects(pipe_to_segments=True):
                if isinstance(geom_repr, str):
                    geom_repr = GeomRepr.from_str(geom_repr)

                if issubclass(type(obj), ada.Shape):
                    geom = safe_geom(obj, part.name)
                elif isinstance(obj, (ada.Beam, ada.Plate, ada.PlateCurved, ada.Wall)):
                    geom = safe_geom(obj, part.name)
                elif isinstance(obj, (ada.PipeSegStraight, ada.PipeSegElbow)):
                    geom = safe_geom(obj, part.name)
                else:
                    logger.error(f"Geometry type {type(obj)} not yet implemented")
                    skip(obj, f"{type(obj).__name__} is not implemented")
                    geom = None

                if geom is None:
                    continue

                matrices = _instance_matrices(obj) if skipped is not None else None
                if matrices is None:
                    yield obj, geom
                elif None in matrices:
                    skip(obj, "a placement that stretches, shears or mirrors it")
                else:
                    from ada.cad import active_backend

                    for matrix in matrices:
                        yield obj, active_backend().transform(geom, _array(matrix), True)

        else:
            yield part, safe_geom(part)

    @staticmethod
    def to_gltf(
        gltf_file_path,
        occ_shape_iterable: Iterable[OccShape],
        line_defl: float = None,
        angle_def: float = None,
        export_units: Units | str = Units.M,
        progress_callback: Callable[[int, int], None] = None,
        source_units: Units | str = Units.M,
    ):
        from .gltf_writer import to_gltf

        to_gltf(
            gltf_file_path,
            occ_shape_iterable,
            line_defl,
            angle_def,
            export_units,
            progress_callback,
            source_units=source_units,
        )


@dataclass
class OccShape:
    shape: TopoDS_Shape
    color: Color | None = None
    num_tot_entities: int = 0
    name: str | None = None
