"""What a native (adacpp) writer did not keep of its source: which of it another route may write, and one report.

``not_kept`` of a writer's statistics counts, by entity type, what the source has and the written file has not.
``shell_notes`` counts the shells that were written though they do not close. adacpp before 0.63.1 has neither, and
0.63.1 has only some types in the first: what else its STEP reader passes over is told by the census of the roots of
the source (``_solid_source.step_root_census``). Later builds, which have ``not_exact``, count every solid."""

from __future__ import annotations

import mmap
import pathlib
import re
from typing import Collection, NamedTuple

from ada.cadit.step.write._solid_source import FACE_SETS, MESH_SET
from ada.config import logger

#: The entity types that are no solid and no surface body. A type that is not here counts as a body, so that one
#: nobody thought of is not lost without a word.
NO_BODY = frozenset(
    """
    PRODUCT NEXT_ASSEMBLY_USAGE_OCCURRENCE

    STYLED_ITEM OVER_RIDING_STYLED_ITEM CONTEXT_DEPENDENT_OVER_RIDING_STYLED_ITEM IFCSTYLEDITEM
    PRESENTATION_LAYER_ASSIGNMENT INVISIBILITY

    CAMERA_MODEL_D2 CAMERA_MODEL_D3 CAMERA_MODEL_D3_WITH_HLHSR CAMERA_MODEL_D3_MULTI_CLIPPING
    CAMERA_IMAGE CAMERA_IMAGE_2D_WITH_SCALE CAMERA_IMAGE_3D_WITH_SCALE
    DRAUGHTING_MODEL DRAUGHTING_CALLOUT PRESENTATION_AREA PRESENTATION_VIEW PLANAR_BOX PLANAR_EXTENT
    ANNOTATION_OCCURRENCE ANNOTATION_CURVE_OCCURRENCE ANNOTATION_TEXT_OCCURRENCE ANNOTATION_SYMBOL_OCCURRENCE
    ANNOTATION_FILL_AREA ANNOTATION_FILL_AREA_OCCURRENCE ANNOTATION_PLANE ANNOTATION_PLACEHOLDER_OCCURRENCE
    ANNOTATION_TEXT ANNOTATION_SYMBOL TEXT_LITERAL DEFINED_SYMBOL TESSELLATED_ANNOTATION_OCCURRENCE

    PROPERTY_DEFINITION GENERAL_PROPERTY MATERIAL_DESIGNATION DIMENSIONAL_SIZE DIMENSIONAL_LOCATION
    DATUM DATUM_FEATURE DATUM_TARGET DATUM_SYSTEM COMMON_DATUM PLACED_DATUM_TARGET_FEATURE
    SHAPE_ASPECT COMPOSITE_SHAPE_ASPECT COMPOSITE_GROUP_SHAPE_ASPECT CENTRE_OF_SYMMETRY DERIVED_SHAPE_ASPECT
    ALL_AROUND_SHAPE_ASPECT
    MEASURE_REPRESENTATION_ITEM DESCRIPTIVE_REPRESENTATION_ITEM VALUE_REPRESENTATION_ITEM
    INTEGER_REPRESENTATION_ITEM REAL_REPRESENTATION_ITEM BOOLEAN_REPRESENTATION_ITEM
    COMPOUND_REPRESENTATION_ITEM QUALIFIED_REPRESENTATION_ITEM
    DOCUMENT DOCUMENT_FILE SECURITY_CLASSIFICATION APPROVAL PERSON_AND_ORGANIZATION

    CARTESIAN_POINT POINT_ON_CURVE POINT_ON_SURFACE DEGENERATE_PCURVE VERTEX_POINT DIRECTION VECTOR
    AXIS1_PLACEMENT AXIS2_PLACEMENT_2D AXIS2_PLACEMENT_3D

    CURVE BOUNDED_CURVE LINE CIRCLE ELLIPSE HYPERBOLA PARABOLA POLYLINE TRIMMED_CURVE COMPOSITE_CURVE
    COMPOSITE_CURVE_ON_SURFACE B_SPLINE_CURVE B_SPLINE_CURVE_WITH_KNOTS RATIONAL_B_SPLINE_CURVE BEZIER_CURVE
    UNIFORM_CURVE QUASI_UNIFORM_CURVE SURFACE_CURVE BOUNDED_SURFACE_CURVE INTERSECTION_CURVE SEAM_CURVE
    PCURVE BOUNDED_PCURVE OFFSET_CURVE_2D OFFSET_CURVE_3D CURVE_REPLICA
    EDGE_CURVE ORIENTED_EDGE EDGE_LOOP POLY_LOOP VERTEX_LOOP PATH OPEN_PATH ORIENTED_PATH CONNECTED_EDGE_SET
    WIRE_SHELL VERTEX_SHELL EDGE_BASED_WIREFRAME_MODEL SHELL_BASED_WIREFRAME_MODEL GEOMETRIC_CURVE_SET
    TESSELLATED_CURVE_SET TESSELLATED_POINT_SET TESSELLATED_WIRE TESSELLATED_EDGE TESSELLATED_CONNECTING_EDGE
    TESSELLATED_VERTEX COORDINATES_LIST

    PLANE
    """.split()  # a PLANE by itself has no edge: a plane to work from, no body
)
#: The parts of a complex record that every item has: they do not tell what it is.
_GENERAL = frozenset({"REPRESENTATION_ITEM", "GEOMETRIC_REPRESENTATION_ITEM", "TOPOLOGICAL_REPRESENTATION_ITEM"})

#: The types that may be a body or may not: what the file has in them, or where it uses them, decides.
_SETS = frozenset({"GEOMETRIC_SET", MESH_SET})
_LINKED = frozenset({"TESSELLATED_SOLID", "TESSELLATED_SHELL"})
_MAPPED = "MAPPED_ITEM"
#: The meshes that no STEP writer after the native one writes: the Python one has no form for them, and the B-rep
#: writer leaves them out without a word.
MESHES_NO_WRITER_HAS = FACE_SETS | {MESH_SET}
#: The bodies the pure-Python reader takes and the Python STEP writer has no form for.
PYTHON_STEP_WRITER_LACKS = MESHES_NO_WRITER_HAS | {"FACETED_BREP", "GEOMETRIC_SET"}
#: The solids and surfaces the B-rep writer copies: the CAD kernel's STEP reader passes over every other kind.
BREP_WRITER_HAS = frozenset(
    """
    MANIFOLD_SOLID_BREP BREP_WITH_VOIDS FACETED_BREP SHELL_BASED_SURFACE_MODEL FACE_BASED_SURFACE_MODEL
    GEOMETRIC_SET TESSELLATED_SOLID
    """.split()
)
#: How later builds count a solid that is not read, among the ``drop_reasons``: ``not-read:<type>``.
_NOT_READ = "not-read:"
#: How all builds count a solid of a kind they read and could make nothing of, among the ``drop_reasons``.
NO_GEOMETRY = "root:no-geometry"
#: Builds may say instead what is wrong with the solid: ``extrusion:<why>``, ``revolve:<why>``, ... By the start of
#: such a reason, the types it may be of beside BOOLEAN_RESULT, which gives the reason of its operand. Any other
#: reason is taken for a part that is missing in a solid.
_NOTHING_MADE = {
    "extrusion:": ("EXTRUDED_AREA_SOLID", "EXTRUDED_FACE_SOLID"),
    "revolve:": ("REVOLVED_AREA_SOLID", "REVOLVED_FACE_SOLID"),
    "sweep:": ("SWEPT_DISK_SOLID",),
    "sphere:": ("SPHERE",),
    "boolean:": (),
    "solid:": (),
}

#: What is said of the solids that ``not_brep`` counts.
_DEFINITION = "as an exact definition, not as faces: few STEP readers find a solid in it"
#: What a shell note of adacpp means.
_SHELL_NOTES = {
    "shell:open": "an open surface, written as a closed solid",
    "shell:edge-of-more-than-two-faces": "more than two faces meet at an edge; written as a closed solid",
    "shell:faces-turned-against-each-other": "a closed shell of which some faces look inwards",
    "shell:nesting-unknown": "a shell that may be a cavity, written as a solid of its own",
}
#: The notes on a surface that does not close and is a solid in the written file. An open surface with an edge of
#: three faces, as where one plate stands on another, is counted under the second name only.
WRITTEN_AS_SOLID = ("shell:open", "shell:edge-of-more-than-two-faces")


def counts(stats: dict, entry: str) -> dict[str, int]:
    """What ``entry`` of a writer's statistics counts, without the zeros; empty when the build has no such entry."""
    return {kind: n for kind, n in sorted((stats.get(entry) or {}).items()) if n}


def in_words(found: dict[str, int]) -> str:
    return ", ".join(f"{n} {kind}" for kind, n in found.items())


def is_no_body(kind: str) -> bool:
    """Whether ``kind``, an entity type or the types of a complex record joined by ``+``, is known to be no body."""
    parts = [part for part in kind.split("+") if part not in _GENERAL]
    return bool(parts) and all(part in NO_BODY or part.endswith("_TOLERANCE") for part in parts)


def not_read(stats: dict) -> dict[str, int]:
    """The solids later builds count among the reasons as not read, by type."""
    reasons = stats.get("drop_reasons") or {}
    return {why[len(_NOT_READ) :]: n for why, n in reasons.items() if why.startswith(_NOT_READ)}


def no_geometry(stats: dict) -> dict[str, int]:
    """How many solids of a kind that is read gave nothing, by the reason among the ``drop_reasons``."""
    reasons = stats.get("drop_reasons") or {}
    return {why: n for why, n in reasons.items() if why == NO_GEOMETRY or why.startswith(tuple(_NOTHING_MADE))}


def left_out(stats: dict, census: dict[str, int] | None = None) -> dict[str, int]:
    """What the source has and the written file has not, by type, whichever entry of ``stats`` says so.

    ``census`` is that of the STEP file that was converted. A build without ``not_exact`` is held against it, as its
    own list lacks most types. What two entries both count is taken once, by the larger number."""
    found = counts(stats, "not_kept")
    for kind, n in not_read(stats).items():
        found[kind] = max(n, found.get(kind, 0))
    for kind, n in getattr(census, "in_meshes", {}).items():
        # Not beside the set or the tessellated solid that holds them, which is counted.
        if kind in found and (left := min(found.pop(kind), census.get(kind, 0) - n)) > 0:
            found[kind] = left
    if census is not None and "not_exact" not in stats:
        if getattr(census, "exact", True):
            found.pop("CSG_SOLID", None)  # it is counted also when what it wraps was written
            for kind, n in _by_census(stats, census).items():
                found[kind] = max(n, found.get(kind, 0))
        else:
            logger.info("whether every solid was read is unknown: a BOOLEAN_RESULT is too long to read its operands")
    # Those of a kind that is read, but which the reader made nothing of.
    for why, n in no_geometry(stats).items() if census is not None else ():
        kind = _one_of_those_read(census, why)
        found[kind] = found.get(kind, 0) + n
    return dict(sorted(found.items()))


def _one_of_those_read(census: dict[str, int], why: str) -> str:
    """The kinds in ``census`` that a solid without geometry may be of, for the reason ``why``: the statistics do not
    say which it is. The reason itself where ``census`` has none of them."""
    from ada.cadit.step.write._solid_source import NATIVE_ROOT_KINDS

    may_be = NATIVE_ROOT_KINDS
    if why != NO_GEOMETRY:
        may_be = {"BOOLEAN_RESULT", *_NOTHING_MADE[why.partition(":")[0] + ":"]}
    return " or ".join(sorted(kind for kind, n in census.items() if n and kind in may_be)) or why


def _by_census(stats: dict, census: dict[str, int]) -> dict[str, int]:
    from ada.cadit.step.write._solid_source import (
        NATIVE_ROOT_KINDS,
        left_out_by_native,
        roots_passed_over,
    )

    lost = left_out_by_native(census)
    known = sum(n for kind, n in census.items() if kind in NATIVE_ROOT_KINDS)
    more = (stats.get("solids_in") or 0) - known
    solids = {kind: n for kind, n in lost.items() if kind != _MAPPED and not is_no_body(kind)}
    others = {kind: n for kind, n in lost.items() if kind not in solids}
    return {**others, **roots_passed_over(solids, more)}


class NextRoute(NamedTuple):
    """What is known of a route that would replace a native result, by entity type."""

    #: Has no form for these, beside those no reader takes.
    lacks: Collection[str] = ()
    #: Would lose these, which the native writer writes.
    loses: Collection[str] = ()
    #: Writes a body at each place a MAPPED_ITEM gives it, which adacpp up to 0.63.1 does at none.
    maps: bool = False


def worth_another_route(
    missing: dict[str, int],
    source: str | pathlib.Path,
    census: dict[str, int] | None,
    route: NextRoute = NextRoute(),
) -> dict[str, int]:
    """The solids and surface bodies of ``missing`` (:func:`left_out`) that the route the caller falls back to may
    write: those are a reason to refuse the native result. Any other kind is lost there too, only later. Empty also
    when they are no more than the bodies that ``route`` would lose in turn.

    ``census`` is that of the STEP file that was converted, None for another source: what the Python route does not
    write is known only for STEP. It has no form for the kinds that neither reader takes, nor for a set of meshes, nor
    for the kinds in ``route.lacks``, nor, unless ``route.maps``, for what a MAPPED_ITEM places once more.
    A type that is not known counts as a body it may write.
    It gives nothing at all of a file with a CSG_SOLID around an unread primitive, a TESSELLATED_SOLID or a
    TESSELLATED_SHELL: the reader raises at the faces of a mesh, and the CAD kernel's may end the process.

    ``source`` is opened only for the types that may be a body or may not. What cannot be looked up is one."""
    from ada.cadit.step.write._solid_source import in_csg_and_unread, is_unread

    mapped = missing.get(_MAPPED, 0)
    if census is not None:
        if in_csg_and_unread(census) or any(census.get(kind) for kind in _LINKED):
            return {}
        missing = {
            kind: n
            for kind, n in missing.items()
            if not all(k in (_MAPPED, MESH_SET) or k in route.lacks or is_unread(k) for k in kind.split(" or "))
        }
    bodies = bodies_of(missing, source)
    if route.maps and (n := min(mapped, getattr(census, "mapped_bodies", 0))):
        bodies[_MAPPED] = n
    lost_in_turn = sum((census or {}).get(kind, 0) for kind in route.loses)
    return bodies if sum(bodies.values()) > lost_in_turn else {}


def lost_by(route: NextRoute, source: str | pathlib.Path, census: dict[str, int] | None) -> dict[str, int]:
    """The bodies of a STEP file that ``route`` would lose, by type, going by its ``census``. The kinds that only
    later builds read (``is_unread``) are among them where a root of another kind needs the pure-Python reader: else
    the Python writer gets them from the native one. ``source`` as for :func:`worth_another_route`."""
    from ada.cadit.step.write._solid_source import (
        is_unread,
        roots_but,
        what_native_cannot_read,
    )

    by_python = what_native_cannot_read(census) is not None
    roots = roots_but(census, frozenset())
    lost = {k: n for k, n in roots.items() if k in route.loses or k in route.lacks or (by_python and is_unread(k))}
    return bodies_of(lost, source)


def bodies_of(missing: dict[str, int], source: str | pathlib.Path) -> dict[str, int]:
    """The solids and surface bodies of ``missing``, by type. ``source`` as for :func:`worth_another_route`."""
    bodies = {kind: n for kind, n in missing.items() if n and not is_no_body(kind)}
    if unclear := bodies.keys() & (_SETS | FACE_SETS | _LINKED):
        in_file = _bodies_in(source, unclear)
        bodies.update((kind, min(bodies[kind], in_file.get(kind, bodies[kind]))) for kind in unclear)
    return {kind: n for kind, n in bodies.items() if n}


def left_out_by_brep_writer(source: str | pathlib.Path) -> dict[str, int]:
    """The roots of a STEP file that the B-rep writer leaves out, by type, which it does not say itself. It does
    place what a MAPPED_ITEM places. Raises nothing: for a file that cannot be read it is empty."""
    from ada.cadit.step.write._solid_source import file_census, roots_but

    return dict(sorted(roots_but(file_census(source), BREP_WRITER_HAS).items()))


def bodies_for_brep_writer(source: str | pathlib.Path) -> int | None:
    """How many bodies of a STEP file, placements aside, the B-rep writer can copy; None when that is not known."""
    from ada.cadit.step.write._solid_source import file_census, roots_but

    census = file_census(source)
    if census is None or not census.exact:
        return None
    return sum(n for kind, n in bodies_of(roots_but(census, frozenset()), source).items() if kind in BREP_WRITER_HAS)


#: The roots the Python STEP writer has no form for, by the reason it gives for one.
_NO_FORM = {
    "geometry:FacetedBrep": ("FACETED_BREP",),
    "geometry:GeometricCurveSet": ("GEOMETRIC_SET", "GEOMETRIC_CURVE_SET"),
    "geometry:TriangulatedFaceSet": (*sorted(FACE_SETS | _LINKED), MESH_SET),
}


def left_out_by_python_writer(stats: dict, source: str | pathlib.Path) -> dict[str, int]:
    """The roots that ``stats`` of the Python STEP writer count as skipped, by type where the file tells it, else by
    the writer's reason. A mesh in a set, or in a tessellated solid or shell, is counted as what holds it.
    Raises nothing."""
    from ada.cadit.step.write._solid_source import file_census, roots_but

    census = file_census(source)
    roots = roots_but(census, frozenset())
    if MESH_SET in roots:
        roots[MESH_SET] -= census.unread_mesh_sets  # the reader gave nothing for those
    found: dict[str, int] = {}
    for why, n in stats["reasons"].items():
        for kind in _NO_FORM.get(why, ()):
            if took := min(n, roots.get(kind, 0)):
                found[kind] = took
                n -= took
        if why == "geometry:TriangulatedFaceSet":
            n -= sum(getattr(census, "in_meshes", {}).values())
        if n > 0:
            found[why] = found.get(why, 0) + n
    return dict(sorted(found.items()))


def no_solids(source: str | pathlib.Path, found: int) -> dict[str, int]:
    """How many of the B-reps of a STEP file are no solid where a CAD kernel ``found`` so many, under the name of
    their kinds. One that is placed several times may be found as often, and then hides another."""
    from ada.cadit.step.write._solid_source import file_census

    census = file_census(source) or {}
    b_reps = {k: census[k] for k in ("BREP_WITH_VOIDS", "FACETED_BREP", "MANIFOLD_SOLID_BREP") if census.get(k)}
    short = sum(b_reps.values()) - found
    return {" or ".join(b_reps): short} if short > 0 else {}


def as_skipped(stats: dict, source: str | pathlib.Path, census: dict[str, int] | None) -> dict:
    """``skipped``, ``total`` and ``reasons`` as the Python writers' statistics have them, for a native result that is
    kept: the bodies it lacks, by type. Empty when it lacks none, whatever else is not in it. A solid written as a
    definition is not among them: it is in the file, exactly, and only the conversion report says that few readers
    find it.

    A MAPPED_ITEM counts by its name. A build with ``not_exact`` tells those that place a solid from the others; for
    an earlier one it is not known here what each places."""
    missing = left_out(stats, census)
    if "not_exact" in stats:
        missing[_MAPPED] = not_read(stats).get(_MAPPED, 0)
    if not (bodies := bodies_of(missing, source)):
        return {}
    from ada.cadit.step._native_audit import bodies_out

    skipped = sum(bodies.values())
    return {"skipped": skipped, "total": bodies_out(stats) + skipped, "reasons": bodies}


def _why_left_out(kind: str) -> str:
    from ada.cadit.step.write._solid_source import is_unread

    if kind == _MAPPED:
        return "what a mapped item places once more is not in the result"
    if " or " in kind:
        return "a solid that is not read, of one of these kinds"
    if kind == NO_GEOMETRY or kind.startswith(tuple(_NOTHING_MADE)):
        return "a solid the native reader or writer made nothing of"
    if is_unread(kind):
        return "no reader takes this kind of solid or surface"
    return "the native writer does not write this"


def report_surfaces_as_solids(stage: str, label: str, source, kind: str, n: int) -> None:
    """Say that a result has solids for ``n`` surface models (``kind``) of its source, in one WARNING and
    in the conversion report when one is being collected."""
    from ada.fem.formats import conversion_report

    why = "a surface model, written as a closed solid"
    logger.warning("%s: %d %s of %s: %s", label, n, kind, source, why)
    if conversion_report.is_collecting():
        conversion_report.current().approximated(stage, kind, str(source), why, count=n)


def report(
    stats: dict, label: str, source, missing: dict[str, int], *, faces_without_area: int = 0, why_no_area: str = ""
) -> None:
    """Say what a result that is kept lacks (``missing``, by type), or states as something else: one WARNING with
    kinds and counts, and a finding for each kind in the conversion report when one is being collected. Silent for a
    complete file. A solid written as a definition is exact, so it is told as that, not as left out."""
    shells, definitions = counts(stats, "shell_notes"), counts(stats, "not_brep")
    if not (faces_without_area or missing or shells or definitions):
        return
    parts = [f"{faces_without_area} face(s) ({why_no_area})"] if faces_without_area else []
    parts += [in_words(missing)] if missing else []
    said = ["left out " + ", ".join(parts)] if parts else []
    if shells:
        notes = (f"{n} {kind} ({_SHELL_NOTES.get(kind, 'a shell')})" for kind, n in shells.items())
        said.append("wrote shells that are not as they should be: " + ", ".join(notes))
    if definitions:
        said.append(f"wrote {in_words(definitions)} {_DEFINITION}")
    logger.warning("native %s %s; in %s", label, "; and ".join(said), source)

    from ada.fem.formats import conversion_report

    if not conversion_report.is_collecting():
        return
    found, subject = conversion_report.current(), str(source)
    if faces_without_area:
        found.omitted("native step reader", "STEP face", subject, why_no_area, count=faces_without_area)
    for kind, n in missing.items():
        found.omitted("native step writer", kind, subject, _why_left_out(kind), count=n)
    for kind, n in shells.items():
        why = _SHELL_NOTES.get(kind, "a note of the native writer on a shell")
        found.approximated("native step writer", kind, subject, why, count=n)
    for kind, n in definitions.items():
        found.approximated("native step writer", kind, subject, _DEFINITION, count=n)


# ---------------------------------------------------------------------------------------- what the file holds

_STRING = re.compile(rb"'[^']*'")
_REF = re.compile(rb"#(\d+)")
_NAME = re.compile(rb"([A-Z][A-Z0-9_]*)\s*\(")
#: A statement up to its semicolon, which may also be in a string.
_STATEMENT = re.compile(rb"(?:[^;']++|'[^']*+')*+")
#: An annotation, also one in a complex record: what it refers to is a drawing.
_ANNOTATION = re.compile(rb"ANNOTATION_(?:[A-Z]+_)*OCCURRENCE\s*\(")
#: The link at the end of a TESSELLATED_SOLID or TESSELLATED_SHELL to the B-rep it is a mesh of.
_LINK = re.compile(rb",\s*#\d+\s*\)\s*\Z")
#: Up to so many statements are looked for by their number, more by going through all of them.
_FEW = 64


def _rest(data, at: int) -> bytes:
    """The statement from ``at`` on, without its strings."""
    return _STRING.sub(b"", _STATEMENT.match(data, at).group())


def _refs(statement: bytes) -> list[int]:
    return [int(ref) for ref in _REF.findall(statement)]


def _types(data, ids: set[int]) -> dict[int, str]:
    """The types of the statements ``#id=...`` of ``ids``; those of a complex one joined by ``+``."""
    if not ids:
        return {}
    number = b"|".join(b"%d" % i for i in ids) if len(ids) <= _FEW else rb"\d+"
    found = {}
    for m in re.finditer(rb"#(" + number + rb")\s*=\s*", data):
        if int(m.group(1)) in ids:
            statement = _rest(data, m.end())
            names = [name.decode("ascii") for name in _NAME.findall(statement)]
            found[int(m.group(1))] = "+".join(names) if statement.startswith(b"(") else (names or [""])[0]
    return found


def _bodies_in(source: str | pathlib.Path, kinds: set[str]) -> dict[str, int]:
    """How many statements of each of ``kinds`` are a body; nothing for a file that cannot be read.

    A set is one when it has a surface with a boundary or a mesh in it and no annotation draws it. A mesh in a set, a
    tessellated solid or a shell is counted with what holds it.
    A tessellated solid or shell is one when it is not a mesh of a B-rep in the same file.
    """
    from ada.cadit.step.write._solid_source import _statement_id

    try:
        with open(source, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as data:
            holders = _SETS | _LINKED if kinds & FACE_SETS else _SETS if kinds & _SETS else frozenset()
            wanted = kinds | holders
            of: dict[str, list[tuple[int | None, bytes]]] = {kind: [] for kind in wanted}
            names = b"|".join(kind.encode("ascii") for kind in wanted)
            for m in re.finditer(rb"=\s*(" + names + rb")\s*\(", data):
                statement = _rest(data, m.end())
                of[m.group(1).decode("ascii")].append((_statement_id(data, m.start()), statement))
            held = {ref for kind in holders for _, statement in of[kind] for ref in _refs(statement)}
            types = _types(data, held if kinds & _SETS else set())
            drawn: set[int] = set()
            if kinds & (FACE_SETS | {MESH_SET}):
                drawn = {ref for m in _ANNOTATION.finditer(data) for ref in _refs(_rest(data, m.end()))}
    except (OSError, ValueError):
        return {}

    def is_body(kind: str, number: int | None, statement: bytes) -> bool:
        if kind in _LINKED:
            return not _LINK.search(statement)
        if number in drawn:
            return False
        if kind in FACE_SETS:
            return number not in held
        return any(not is_no_body(types.get(ref, "")) for ref in _refs(statement))

    return {kind: sum(is_body(kind, *found) for found in of[kind]) for kind in kinds}
