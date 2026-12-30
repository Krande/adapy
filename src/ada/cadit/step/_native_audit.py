"""Shared checks of what the native (adacpp) STEP writers wrote."""

from __future__ import annotations

import functools
import math
import pathlib
import re
import tempfile
from collections import Counter
from typing import Callable, Sequence

from ada.config import logger

from . import _not_kept
from ._ifc_sweeps import Kind, curved_sweeps, may_have_curved_sweeps, sample

#: A profile definition is an IFC entity: STEP states a swept area as a bounded surface.
_IFC_ENTITY = re.compile(rb"=\s*([A-Z_]*_PROFILE_DEF[A-Z_]*)\s*\(")
#: adacpp's name for a face its STEP reader passes over: it has no surface for the face (none is stated, or one of a
#: kind it does not read), and the boundary spans no area to fit a plane to.
FACES_WITHOUT_AREA = "face:degenerate-skipped(read)"
#: Of what adacpp counts as ``not_exact``, the one entry without a loss of shape: the outlines of an extrusion touch
#: each other or themselves, and its faces are written exactly. Compared as a whole, so any other entry is refused.
_OUTLINES_TOUCH = "extrusion:outlines-touch"
_CHUNK = 4 * 1024 * 1024
_OVERLAP = 128
_RED, _GREEN, _BLUE = (0.8, 0.2, 0.1), (0.1, 0.6, 0.3), (0.2, 0.4, 0.8)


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


def _solids_not_brep(stats: dict) -> int:
    """How many solids a native writer wrote as a definition (a swept area, a boolean), not as faces. adacpp gives
    their number by entity type; a build without ``not_brep`` says nothing of them."""
    not_brep = stats.get("not_brep") or 0
    return sum(not_brep.values()) if isinstance(not_brep, dict) else not_brep


def _nothing_else_missing(stats: dict, not_read: dict[str, int], allowed: set[str]) -> bool:
    """Whether the ``allowed`` drop reasons, and the solids of ``not_read``, are all that is missing. Not when the
    stats do not say that every other solid, and every face that was read, was written."""
    reasons = {why for why in stats.get("drop_reasons") or {} if why.partition("not-read:")[2] not in not_read}
    solids_in = stats.get("solids_in")
    if not reasons <= allowed or stats.get("faces_dropped") != 0 or solids_in is None:
        return False
    return bodies_out(stats) + sum(not_read.values()) >= solids_in


def bodies_out(stats: dict) -> int:
    """How many bodies a native writer wrote: ``solids_out``, and beside it ``surfaces_out``, the bodies with an open
    surface, where a build has that."""
    return (stats.get("solids_out") or 0) + (stats.get("surfaces_out") or 0)


def surfaces_as_solids(stats: dict, surfaces: int) -> int:
    """How many of the ``surfaces`` in the source are solids in the native result. A build that does not count the
    surfaces it writes (``surfaces_out``) makes a solid of every one."""
    return max(surfaces - (stats.get("surfaces_out") or 0), 0)


def surface_count_unclear(stats: dict, surfaces: int, placed_often: Callable[[], bool]) -> str | None:
    """Why ``surfaces_out`` does not tell whether the ``surfaces`` of the source were written as such; None when it
    does, or a build has no such count. ``placed_often`` says whether something in the source may have several
    places: it is not known whether a surface then counts once or for each."""
    if not surfaces or stats.get("surfaces_out") is None:
        return None
    if stats["surfaces_out"] > surfaces:
        return f"it counts {stats['surfaces_out']} surfaces of {surfaces}"
    if (read := stats.get("solids_in")) is None or bodies_out(stats) > read:
        return f"it counts {bodies_out(stats)} bodies written of {read} read"
    return "a surface may have several places" if placed_often() else None


_WITHOUT_AREA = "no surface that could be read, and a boundary that spans no area"


class BodiesLeftOut(RuntimeError):
    """A native writer left out whole solids or surface bodies that another route may write, or made solids of
    surfaces, and nothing else is wrong with its output: where the other route fails, or writes fewer, the output is
    still the best there is. Raised only after every check that refuses an output for good."""

    def __init__(self, message: str, written: int):
        super().__init__(message)
        #: The bodies in the refused output, each counted once however often it is placed, without the surfaces that
        #: are solids there. Those written as a
        #: definition are counted only when no body is missing: few readers find them, but nothing is lost.
        self.written = written


def report_what_is_missing(stats: dict, label: str, source, *, census: dict[str, int] | None = None) -> None:
    """Report what an output that is kept lacks or states as something else: one WARNING with kinds and counts, and
    findings in the conversion report when one is being collected. ``census`` as for
    :func:`require_complete_native_output`, which must have accepted the output. Raises nothing."""
    without_area = (stats.get("drop_reasons") or {}).get(FACES_WITHOUT_AREA, 0)
    missing = _not_kept.left_out(stats, census)
    _not_kept.report(stats, label, source, missing, faces_without_area=without_area, why_no_area=_WITHOUT_AREA)


def require_complete_native_output(
    stats: dict,
    label: str,
    source,
    *,
    allow_faces_without_area: bool = False,
    refuse_open_shells: bool = False,
    census: dict[str, int] | None = None,
    next_routes: Sequence[_not_kept.NextRoute] = (_not_kept.NextRoute(),),
    refuse_missing_bodies: bool = True,
    allow_definitions: bool = False,
    surfaces: int = 0,
    placed_often: Callable[[], bool] = lambda: False,
    report: bool = True,
) -> None:
    """Raise ``RuntimeError`` when a native writer's audit ``stats`` show it left geometry behind, wrote solids
    in a form many STEP readers do not open, or with flat faces for round ones; ``BodiesLeftOut``, which is one,
    when all that is wrong is that whole bodies are missing.

    Incomplete means any dropped face / recorded drop reason, fewer solids written than read, or a solid or surface
    body left out that the caller's other route may write (``_not_kept.worth_another_route``). The callers catch
    the error and fall back to the complete (per-solid Python / OCC) path rather than hand out a silently partial
    file. Lost links, colours, properties and curves are reported, and the output is kept; so are bodies the other
    route loses too. An entry a build does not have is no reason for anything.

    ``allow_faces_without_area`` is for the writers that read STEP: faces the reader passed over as
    ``FACES_WITHOUT_AREA`` are then reported and the output is kept, if nothing else is missing. The per-solid
    Python writers read through the same resolver, so falling back leaves out the same faces.

    ``refuse_open_shells`` is for the routes whose fallback writes a surface as a surface: one that became a closed
    solid is then a reason too, else it is reported. Those a build counts as surfaces (``surfaces_out``) became none.

    ``census`` is that of the STEP file that was converted (``_solid_source.file_census``), for the writers that read
    STEP: it tells what a build passed over without counting it, and what the Python route would lose as well.
    ``next_routes`` tells what the routes that may follow lack: the output is refused only when one of them adds more
    bodies than it loses.

    ``refuse_missing_bodies`` False is for a caller without another route, or whose other route has failed: what is
    left out is then reported.

    ``allow_definitions`` has a solid that is written as a definition (``not_brep``) refused only where another route
    may write its faces, as a missing one is, and reported otherwise. An output that has every body, some of them as
    a definition, is refused only for a route that loses none. Without it, any such solid is refused.

    ``surfaces`` is the number of surface models in the source, for a caller whose other route writes them as such: a
    result in which one is a solid is then refused as one is that lacks bodies, and so is one whose count of them is
    not clear (:func:`surface_count_unclear`, also for ``placed_often``).

    ``report`` False leaves the reporting to the caller, who has more to check first
    (:func:`report_what_is_missing`).
    """
    solids_in = stats.get("solids_in")
    solids_out = stats.get("solids_out", 0)
    faces_dropped = stats.get("faces_dropped", 0)
    reasons = stats.get("drop_reasons")
    short = solids_in is not None and bodies_out(stats) < solids_in
    missing = _not_kept.left_out(stats, census)
    not_read = _not_kept.not_read(stats) if census is not None else {}
    allowed = {FACES_WITHOUT_AREA} if allow_faces_without_area else set()
    incomplete = ""
    if (faces_dropped or reasons or short) and not (reasons and _nothing_else_missing(stats, not_read, allowed)):
        nothing_made = _not_kept.no_geometry(stats)
        only_those = census is not None and _nothing_else_missing(
            stats, {**not_read, **nothing_made}, allowed | nothing_made.keys()
        )
        incomplete = (
            f"native {label} incomplete for {source} (solids_in={solids_in}, solids_out={solids_out}, "
            f"faces_dropped={faces_dropped}, reasons={reasons})"
        )
        if not only_those:
            raise RuntimeError(incomplete)
    no_brep = _solids_not_brep(stats)
    if no_brep and not (allow_definitions and isinstance(stats["not_brep"], dict)):
        raise RuntimeError(
            f"native {label} wrote solids of {source} that are no B-rep (not_brep={stats['not_brep']}): many STEP "
            "readers find no solid in those"
        )
    not_exact = _not_kept.counts(stats, "not_exact")
    if not_exact.keys() - {_OUTLINES_TOUCH}:
        raise RuntimeError(
            f"native {label} did not write the exact shape of every solid of {source} (not_exact={not_exact}): an "
            "outline that is read as a polygon gives flat faces for round ones"
        )
    shells = _not_kept.counts(stats, "shell_notes")
    open_shells = sum(shells.get(note, 0) for note in _not_kept.WRITTEN_AS_SOLID)
    if refuse_open_shells and (unclear := surface_count_unclear(stats, open_shells, placed_often)):
        raise RuntimeError(f"native {label} may not have kept every open surface of {source}: {unclear}")
    if refuse_open_shells and surfaces_as_solids(stats, open_shells):
        raise RuntimeError(f"native {label} wrote open surfaces of {source} as closed solids (shell_notes={shells})")
    # From here on the result is fit to be kept, should no other route give more.
    changed = surfaces_as_solids(stats, surfaces)
    right = max(bodies_out(stats) - changed, 0)
    if incomplete and refuse_missing_bodies:
        raise BodiesLeftOut(incomplete, right - no_brep)
    if changed and refuse_missing_bodies:
        message = f"native {label} wrote {changed} of {surfaces} surface models of {source} as solids"
        raise BodiesLeftOut(message, right - no_brep)
    if unclear := surface_count_unclear(stats, surfaces, placed_often):
        message = f"native {label} may not have kept every surface of {source}: {unclear}"
        if refuse_missing_bodies:
            raise BodiesLeftOut(message, max((stats.get("solids_out") or 0) - no_brep, 0))
        logger.warning(message)
    # Last: it may have to look into the file.
    wanted = Counter(missing)
    if no_brep:
        wanted.update(_not_kept.counts(stats, "not_brep"))
    has_every_body = bool(no_brep) and not _not_kept.as_skipped(stats, source, census)
    for route in next_routes if refuse_missing_bodies else ():
        if has_every_body and _not_kept.lost_by(route, source, census):
            continue
        if bodies := _not_kept.worth_another_route(wanted, source, census, route):
            message = f"native {label} incomplete for {source}: it left out {_not_kept.in_words(bodies)}"
            if no_brep:
                message += f", counting those that are a definition and no B-rep (not_brep={stats['not_brep']})"
            raise BodiesLeftOut(message, right if has_every_body else right - no_brep)
    if report:
        report_what_is_missing(stats, label, source, census=census)


def _unreported():
    """A context for a check of the build: what is found in the check's own file is no finding of the conversion that
    asks for the check first."""
    from ada.fem.formats import conversion_report

    return conversion_report.collect()


@functools.lru_cache(maxsize=1)
def native_step_to_step_fault() -> str | None:
    """What is wrong with the STEP file the installed adacpp writes from a STEP file, or None when a CAD kernel
    finds every solid in it, whole, with its colour, its name and the assembly it is in.

    Asked of the build itself, once a process, with a small file of its own: a writer counts a solid it has
    written as loose faces, or without its cavity, as written, and says nothing of a lost colour, name or
    assembly."""
    try:
        with _unreported():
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
    hole = Circle(Axis2Placement3D(Point(1.0, 0.0, 0.0)), 0.125)
    tube = su.ArbitraryProfileDef(su.ProfileType.AREA, disk.outer_curve, [hole])
    quarter, ring = 1.5 * math.pi / 2.0, 2.0 * math.pi**2 / 16.0
    # name -> (solid, volume of each instance, colour, placements). The hollow ring's cavity is a ring too.
    made = {
        "quarter": (so.RevolvedAreaSolid(square, Axis2Placement3D(), axis, 90.0), quarter, _RED, [None, moved]),
        "ring": (so.RevolvedAreaSolid(disk, Axis2Placement3D(), axis, 360.0), ring, _GREEN, [None]),
        "hollow": (so.RevolvedAreaSolid(tube, Axis2Placement3D(), axis, 360.0), 0.75 * ring, _BLUE, [None]),
        "ball": (so.Sphere(Point(0.0, 5.0, 0.0), 0.5), math.pi / 6.0, _RED, [None]),
    }
    inside = {"hollow": "assembly"}  # the others are at the top
    with tempfile.TemporaryDirectory() as folder:
        source, copy = pathlib.Path(folder) / "source.stp", pathlib.Path(folder) / "copy.stp"
        with open(source, "w") as fh, Ap242StreamWriter(fh) as writer:
            for name, (solid, _, colour, placements) in made.items():
                path = [(1, inside[name])] if name in inside else None
                writer.add_solid_instances(solid, name=name, color=colour, instances=[(m, path) for m in placements])
        stats = adacpp.cad.stream_step_to_step(str(source), str(copy), deflection=1.0, angular_deg=20.0, num_threads=1)
        wanted = [(volume, colour) for _, volume, colour, placements in made.values() for _ in placements]
        if fault := _not_read_back(copy, [v for v, _ in wanted], [c for _, c in wanted]):
            return fault
        if fault := _names_lost(copy, {name: inside.get(name) for name in made}):
            return fault
        require_complete_native_output(stats, "STEP->STEP", "the check's own file", report=False)
        return None


@functools.lru_cache(maxsize=1)
def native_ifc_to_step_fault() -> str | None:
    """What is wrong with the STEP file the installed adacpp writes from an IFC file, or None when a CAD kernel
    finds every solid in it, with its colour. Asked as ``native_step_to_step_fault`` is."""
    try:
        with _unreported():
            return _ifc_to_step_fault()
    except Exception as exc:  # noqa: BLE001 - as above
        return f"{type(exc).__name__}: {exc}"


def _written_from_ifc(source: pathlib.Path, written: pathlib.Path) -> dict:
    """The installed adacpp's own IFC to STEP writer, on a small file of a check."""
    import adacpp

    return adacpp.cad.stream_ifc_to_step(str(source), str(written), deflection=1.0, angular_deg=20.0)


def _ifc_to_step_fault() -> str | None:
    import ada
    from ada.geom import Geometry
    from ada.geom.sweep_brep import extrusion_to_shell

    # A body with exact faces (IfcAdvancedBrep) and two swept ones (IfcExtrudedAreaSolid), each in a colour of its own
    block = extrusion_to_shell(
        ada.PrimExtrude("block", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0).solid_geom().geometry
    ).outer
    beam = ada.Beam("beam", (5, 0, 0), (9, 0, 0), "IPE300", color=(0.2, 0.4, 0.8))
    sec = beam.section
    area = sec.w_top * sec.t_ftop + sec.w_btn * sec.t_fbtn + (sec.h - sec.t_ftop - sec.t_fbtn) * sec.t_w
    made = [
        (ada.Shape("block", Geometry("block", block), color=(0.8, 0.2, 0.1)), 6.0),
        (ada.PrimBox("box", (0, 5, 0), (1, 7, 4), color=(0.1, 0.6, 0.3)), 8.0),
        (beam, 4.0 * area),
    ]
    model = ada.Assembly("check") / (ada.Part("part") / [obj for obj, _ in made])
    with tempfile.TemporaryDirectory() as folder:
        source, written = pathlib.Path(folder) / "source.ifc", pathlib.Path(folder) / "written.stp"
        model.to_ifc(source)
        stats = _written_from_ifc(source, written)
        if fault := _not_read_back(written, [v for _, v in made], [tuple(obj.color.rgb) for obj, _ in made]):
            return fault
        require_complete_native_output(stats, "IFC->STEP", "the check's own file", report=False)
        return None


@functools.lru_cache(maxsize=None)
def native_ifc_sweep_fault(kind: Kind) -> str | None:
    """What is wrong with the STEP solid the installed adacpp writes from an IFC sweep of ``kind``, or None when a
    CAD kernel finds it with its exact volume. Asked of the build once a process for each kind that is met: round
    faces stated as flat ones, and corners left sharp, are in none of the writer's own counts."""
    try:
        with _unreported(), tempfile.TemporaryDirectory() as folder:
            source, written = pathlib.Path(folder) / "source.ifc", pathlib.Path(folder) / "written.stp"
            volume = sample(kind, source)
            if volume is None:
                return "not checked"
            stats = _written_from_ifc(source, written)
            require_complete_native_output(stats, "IFC->STEP", "the check's own file", report=False)
            return _not_read_back(written, [volume])
    except Exception as exc:  # noqa: BLE001 - as above
        return f"{type(exc).__name__}: {exc}"


def ifc_sweeps_not_kept(ifc_path: str | pathlib.Path) -> dict[Kind, str]:
    """The kinds of curved sweeps in an IFC file that the installed adacpp does not write as they are, each with
    what is wrong. A file without any is not opened, only its text is looked through."""
    if not may_have_curved_sweeps(ifc_path):
        return {}
    from ada.cadit.ifc.store import open_ifc_file

    faults = {kind: native_ifc_sweep_fault(kind) for kind in curved_sweeps(open_ifc_file(ifc_path))}
    return {kind: fault for kind, fault in faults.items() if fault}


def _names_lost(path: pathlib.Path, wanted: dict[str, str | None]) -> str | None:
    """What a STEP file lacks of the ``wanted`` solids, by name, and the assemblies that hold one of them alone, or
    None. By the file's text: a CAD kernel's reader does not say in which assembly a solid is."""
    from ada.cad.step_members import StepText

    found = {solid.product: solid.names for solid in StepText(path.read_text()).solids()}
    if lost := [name for name in wanted if name not in found]:
        return f"{len(lost)} of {len(wanted)} solids read back without their name"
    if lost := [level for name, level in wanted.items() if level is not None and level not in found[name]]:
        return f"the assembly of {len(lost)} solid(s) is not in the file"
    return None


def _not_read_back(path: pathlib.Path, wanted: list[float], colours: list[tuple] | None = None) -> str | None:
    """What a CAD kernel misses in a STEP file that has solids of the ``wanted`` volumes, or None. ``colours``: the
    colour of each, where that is asked for too; solids of the same volume then have the same."""
    import adacpp

    read = adacpp.cad.read_step_shapes(path.read_bytes(), "M")
    solids = sorted(((adacpp.cad.volume(s), r.color) for r in read for s in adacpp.cad.solids(r.shape)), key=_first)
    found = [volume for volume, _ in solids]
    order = sorted(range(len(wanted)), key=wanted.__getitem__)
    wanted = [wanted[i] for i in order]
    if len(found) != len(wanted):
        return f"{len(found)} of {len(wanted)} solids read back"
    if any(abs(a - b) > 1e-6 * b for a, b in zip(found, wanted)):
        return "solids read back with another volume"
    if colours is not None:
        from .ifc_to_step_check import same_colour

        lost = sum(not (has and same_colour(tuple(has)[:3], colours[i])) for (_, has), i in zip(solids, order))
        if lost:
            return f"{lost} of {len(wanted)} solids read back without their colour"
    return None


def _first(pair: tuple):
    return pair[0]


@functools.lru_cache(maxsize=1)
def native_ngeom_to_step_fault() -> str | None:
    """What is wrong with the STEP file the installed adacpp writes from geometry records, or None when a CAD
    kernel finds every solid in it. Asked as ``native_step_to_step_fault`` is; what a file states in IFC's form is
    looked for in each file (``ifc_entity_in_step``)."""
    try:
        with _unreported():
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
