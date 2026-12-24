"""Shared checks of what the native (adacpp) STEP writers wrote."""

from __future__ import annotations

import functools
import math
import pathlib
import re
import tempfile

#: A profile definition is an IFC entity: STEP states a swept area as a bounded surface.
_IFC_ENTITY = re.compile(rb"=\s*([A-Z_]*_PROFILE_DEF[A-Z_]*)\s*\(")
_CHUNK = 4 * 1024 * 1024
_OVERLAP = 128


def ifc_entity_in_step(path: str | pathlib.Path) -> str | None:
    """The name of the first entity in a STEP file that only IFC has, or None.

    An EXTRUDED_AREA_SOLID or REVOLVED_AREA_SOLID over a profile definition has IFC's attributes, not those the
    STEP schema gives it. A reader that goes by the schema finds no solid there, and says nothing."""
    tail = b""
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            if found := _IFC_ENTITY.search(window):
                return found.group(1).decode()
            tail = window[-_OVERLAP:]
    return None


def require_complete_native_output(stats: dict, label: str, source) -> None:
    """Raise ``RuntimeError`` when a native writer's audit ``stats`` show it left geometry behind.

    Incomplete means any dropped face / recorded drop reason, or fewer solids written than read. The
    callers catch the error and fall back to the complete (per-solid Python / OCC) path rather than
    hand out a silently partial file.
    """
    solids_in = stats.get("solids_in")
    solids_out = stats.get("solids_out", 0)
    faces_dropped = stats.get("faces_dropped", 0)
    reasons = stats.get("drop_reasons")
    short = solids_in is not None and solids_out < solids_in
    if faces_dropped or reasons or short:
        raise RuntimeError(
            f"native {label} incomplete for {source} (solids_in={solids_in}, solids_out={solids_out}, "
            f"faces_dropped={faces_dropped}, reasons={reasons})"
        )


@functools.lru_cache(maxsize=1)
def native_step_to_step_fault() -> str | None:
    """What is wrong with the STEP file the installed adacpp writes from a STEP file, or None when a CAD kernel
    finds every solid in it.

    Asked of the build itself, once a process, with a small file of its own: its writer counts a solid it has
    written as loose faces as written, and no version number says which builds do that."""
    try:
        return _step_to_step_fault()
    except Exception as exc:  # noqa: BLE001 - a build without one of the entry points, or one that fails
        return f"{type(exc).__name__}: {exc}"


def _step_to_step_fault() -> str | None:
    import adacpp

    import ada.geom.solids as so
    import ada.geom.surfaces as su
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
    from ada.geom.curves import Circle, Edge, IndexedPolyCurve
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis1Placement, Axis2Placement3D
    from ada.geom.points import Point

    corners = [Point(*p) for p in ((1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0))]
    square = IndexedPolyCurve([Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
    square = su.ArbitraryProfileDef(su.ProfileType.AREA, square, [])
    disk = su.ArbitraryProfileDef(su.ProfileType.AREA, Circle(Axis2Placement3D(Point(1.0, 0.0, 0.0)), 0.25), [])
    axis = Axis1Placement(Point(0.0, 0.0, 0.0), Direction(0.0, 1.0, 0.0))
    moved = (1.0, 0.0, 0.0, 9.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    quarter = 1.5 * math.pi / 2.0
    # name -> (solid, volume of each instance, placements)
    made = {
        "quarter": (so.RevolvedAreaSolid(square, Axis2Placement3D(), axis, 90.0), quarter, [None, moved]),
        "ring": (so.RevolvedAreaSolid(disk, Axis2Placement3D(), axis, 360.0), 2.0 * math.pi**2 / 16.0, [None]),
        "ball": (so.Sphere(Point(0.0, 5.0, 0.0), 0.5), math.pi / 6.0, [None]),
    }
    with tempfile.TemporaryDirectory() as folder:
        source, copy = pathlib.Path(folder) / "source.stp", pathlib.Path(folder) / "copy.stp"
        with open(source, "w") as fh, Ap242StreamWriter(fh) as writer:
            for name, (solid, _, placements) in made.items():
                writer.add_solid_instances(solid, name=name, instances=[(m, None) for m in placements])
        adacpp.cad.stream_step_to_step(str(source), str(copy), deflection=1.0, angular_deg=20.0, num_threads=1)
        return _not_read_back(copy, [volume for _, volume, placements in made.values() for _ in placements])


def _not_read_back(path: pathlib.Path, wanted: list[float]) -> str | None:
    """What a CAD kernel misses in a STEP file that has solids of the ``wanted`` volumes, or None."""
    import adacpp

    read = adacpp.cad.read_step_shapes(path.read_bytes(), "M")
    found = sorted(adacpp.cad.volume(s) for r in read for s in adacpp.cad.solids(r.shape))
    wanted = sorted(wanted)
    if len(found) != len(wanted):
        return f"{len(found)} of {len(wanted)} solids read back"
    if any(abs(a - b) > 1e-6 * b for a, b in zip(found, wanted)):
        return "solids read back with another volume"
    return None


@functools.lru_cache(maxsize=1)
def native_ngeom_to_step_fault() -> str | None:
    """What is wrong with the STEP file the installed adacpp writes from geometry records, or None when a CAD
    kernel finds every solid in it. Asked as ``native_step_to_step_fault`` is; what a file states in IFC's form is
    looked for in each file (``ifc_entity_in_step``)."""
    try:
        return _ngeom_to_step_fault()
    except Exception as exc:  # noqa: BLE001 - as above
        return f"{type(exc).__name__}: {exc}"


def _ngeom_to_step_fault() -> str | None:
    import adacpp

    import ada
    import ada.geom.solids as so
    from ada.cadit.ngeom.export import collect_ngeom_records
    from ada.geom import Geometry
    from ada.geom.curves import Edge, IndexedPolyCurve
    from ada.geom.points import Point
    from ada.geom.sweep_brep import extrusion_to_shell

    block = extrusion_to_shell(
        ada.PrimExtrude("block", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0).solid_geom().geometry
    ).outer
    path = IndexedPolyCurve([Edge(Point(5.0, 0.0, 0.0), Point(5.0, 0.0, 2.0))])
    made = {
        "block": (block, 6.0),
        "ball": (so.Sphere(Point(0.0, 5.0, 0.0), 0.5), math.pi / 6.0),
        "rod": (so.SweptDiskSolid(path, 0.1), math.pi * 0.02),
    }
    part = ada.Part("p") / [ada.Shape(name, Geometry(name, solid)) for name, (solid, _) in made.items()]
    records, _ = collect_ngeom_records(part)
    with tempfile.TemporaryDirectory() as folder:
        written = pathlib.Path(folder) / "written.stp"
        adacpp.cad.stream_ngeom_to_step(records, str(written), unit_scale=1.0)
        return _not_read_back(written, [volume for _, volume in made.values()])
