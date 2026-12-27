"""A feed run's input as one STEP or IFC file, its bodies named: "Download input as STEP / IFC" in
the partition mode. DEV ONLY, like the feed (:mod:`.partition_feed`).

The geometry is the run's own exact STEP, never re-tessellated, in one of two modes
(:func:`_plan`):

* ``adjusted`` (default): ``input_regularised.step`` when the run has it (the bodies after the
  algorithmic adjustments -- reconstruction, snapping, projection, refit, sketch fill... -- as the
  engine partitioned them), else ``input.step``;
* ``raw``: the bodies as given, ``input_all.step`` without the ignored ones (on a reconstructed
  run ``input.step`` is already the reconstructed input);
* with the ignored bodies, in either mode: they are never adjusted, so they come from
  ``input_all.step`` as given. A run without it cannot export them: the run folder has no exact
  geometry for an ignored body (only ``input.glb``'s triangles), so the request is refused rather
  than faked.

The names come from the JSON beside the STEP (``input_regularised.json`` / ``input_all.json``:
``{"bodies": [{"index", "name"}]}``, ``index`` = the solid's place in the file, the order a STEP
reader returns them in) and are written into the STEP products; ``input.step`` has no such list, so
its solids keep the names the file gives them. A name used by several solids (a body split by the
regularisation) gets ``_2``, ``_3``... on the later ones.

The STEP is not served as the run wrote it: the publisher's healed copy (``<file>.healed.step``)
is taken when the run has one, and :func:`_cached` writes it again through OCCT's XCAF writer
(adacpp only, no gmsh) -- a declared schema (AP214), metres labelled metres, one named product
per body, every body as it is, the run, mode and unit in the header -- and checks every body
(:func:`body_check`: closed solid, valid, faceted, short edges, repeated faces; replaced by
``report.json`` ``input_validity`` when the run has it). The IFC is made from that same clean
STEP, so both are in metres. The clean file and
the check are cached per run, mode, choice and source files under ``<feed>/cache/export/``; the check is
served on its own (``.../export/check``) for the download dialog.

IFC goes through adapy's own reader and writer: the named STEP is read kernel-free into an
:class:`ada.Assembly` and written with ``to_ifc`` (an ``IfcAdvancedBrep`` per body, its name kept).
"""

from __future__ import annotations

import contextlib
import pathlib
import re
import tempfile
from collections import Counter
from typing import Iterable, Iterator, Literal, Mapping

from ada.config import logger

from .partition_feed import DONE, FeedError, _read_json, _run_dir
from .partition_trace import algorithm_of_kind

ExportFormat = Literal["step", "ifc", "sat"]
Ignored = Literal["include", "exclude"]
FORMATS = ("step", "ifc", "sat")
IGNORED = ("include", "exclude")
MEDIA = {"step": "model/step", "ifc": "application/x-step", "sat": "text/plain"}
Geometry = Literal["adjusted", "raw", "partitioned"]
GEOMETRIES = ("adjusted", "raw", "partitioned")
REGULARISED, INPUT, INPUT_ALL = "input_regularised.step", "input.step", "input_all.step"
PARTITION_SAT, PARTITION_STEP = "partition.sat", "partition.step"
#: The names JSON beside each STEP.
NAMES_FILE = {REGULARISED: "input_regularised.json", INPUT_ALL: "input_all.json", INPUT: None}

_STATEMENT = re.compile(r"#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*?)\)\s*;", re.S)
_REF = re.compile(r"#(\d+)")


def export_name(run_id: str, fmt: str, ignored: str, geometry: str = "adjusted") -> str:
    """``<run>_input_<adjusted|raw>[_with_ignored].step|ifc`` or ``<run>_partitioned_cells.sat``."""
    if geometry == "partitioned" or fmt == "sat":
        return f"{run_id}_partitioned_cells.{fmt}"
    return f"{run_id}_input_{geometry}{'_with_ignored' if ignored == 'include' else ''}.{fmt}"


def _step_string(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "''") + "'"


def _unique(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for n in names:
        seen[n] = seen.get(n, 0) + 1
        out.append(n if seen[n] == 1 else f"{n}_{seen[n]}")
    return out


def solid_products(text: str) -> list[tuple[int, int]]:
    """The spans of the PRODUCT statements that own a solid, in the order a STEP reader returns
    the solids (the assembly's components in ``NEXT_ASSEMBLY_USAGE_OCCURRENCE`` order; a file
    with no assembly, its products in file order)."""
    ents: dict[int, tuple[str, str, tuple[int, int]]] = {}
    for m in _STATEMENT.finditer(text):
        ents[int(m.group(1))] = (m.group(2), m.group(3), m.span())

    def refs(i: int) -> list[int]:
        return [int(r) for r in _REF.findall(ents[i][1])] if i in ents else []

    def of_type(t: str) -> list[int]:
        return [i for i, e in ents.items() if e[0] == t]

    solid_reps = {
        i
        for i in of_type("ADVANCED_BREP_SHAPE_REPRESENTATION") + of_type("SHAPE_REPRESENTATION")
        if any(ents.get(r, ("",))[0] == "MANIFOLD_SOLID_BREP" for r in refs(i))
    }
    # A SHAPE_REPRESENTATION may reach its solids through a relationship.
    for i in of_type("SHAPE_REPRESENTATION_RELATIONSHIP"):
        a, b = (refs(i) + [0, 0])[:2]
        if b in solid_reps:
            solid_reps.add(a)
        elif a in solid_reps:
            solid_reps.add(b)
    pd_of_pds = {i: refs(i)[0] for i in of_type("PRODUCT_DEFINITION_SHAPE") if refs(i)}
    solid_pds = set()
    for i in of_type("SHAPE_DEFINITION_REPRESENTATION"):
        r = refs(i)
        if len(r) >= 2 and r[1] in solid_reps and r[0] in pd_of_pds:
            solid_pds.add(pd_of_pds[r[0]])
    pdf_of_pd = {i: refs(i)[0] for i in of_type("PRODUCT_DEFINITION") if refs(i)}
    product_of_pdf = {
        i: refs(i)[0]
        for t in ("PRODUCT_DEFINITION_FORMATION", "PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE")
        for i in of_type(t)
        if refs(i)
    }
    children = [refs(i)[1] for i in sorted(of_type("NEXT_ASSEMBLY_USAGE_OCCURRENCE")) if len(refs(i)) >= 2]
    order = [pd for pd in children if pd in solid_pds] or sorted(solid_pds)
    out = []
    for pd in dict.fromkeys(order):
        product = product_of_pdf.get(pdf_of_pd.get(pd, -1))
        if product in ents and ents[product][0] == "PRODUCT":
            out.append(ents[product][2])
    return out


def name_solids(text: str, names: list[str]) -> str:
    """``text`` with the k-th solid's PRODUCT named ``names[k]`` (its id and name)."""
    spans = solid_products(text)
    if len(spans) != len(names):
        raise FeedError(f"the STEP has {len(spans)} solids but its body list names {len(names)}", status=409)
    parts, at = [], 0
    for (start, end), name in zip(spans, _unique(names)):
        stmt = text[start:end]
        m = re.match(r"(#\d+\s*=\s*PRODUCT\s*\()\s*'(?:[^']|'')*'\s*,\s*'(?:[^']|'')*'", stmt, re.S)
        if not m:
            continue
        parts += [text[at:start], m.group(1), _step_string(name), ",", _step_string(name), stmt[m.end() :]]
        at = end
    parts.append(text[at:])
    return "".join(parts)


def flatten(text: str) -> str:
    """``text`` without its assembly structure: every ``NEXT_ASSEMBLY_USAGE_OCCURRENCE`` and what
    refers to it (the placement and its context-dependent representation) dropped, so every product
    is a root. A reader then hands back each body without a location, and OCAF's writer writes it
    as one plain product (a located body comes out as a stray extra assembly). Only for files whose
    placements are identities, as the publisher's are."""
    stmts = {int(m.group(1)): (m.group(2), m.group(3), m.span()) for m in _STATEMENT.finditer(text)}
    drop = {i for i, s in stmts.items() if s[0] == "NEXT_ASSEMBLY_USAGE_OCCURRENCE"}
    refs = {i: {int(r) for r in _REF.findall(s[1])} for i, s in stmts.items()}
    grew = bool(drop)
    while grew:
        more = {i for i, r in refs.items() if i not in drop and r & drop}
        drop |= more
        grew = bool(more)
    spans = sorted(stmts[i][2] for i in drop)
    parts, at = [], 0
    for start, end in spans:
        parts.append(text[at:start])
        at = end
    parts.append(text[at:])
    return "".join(parts)


def _names(run_dir: pathlib.Path, names_file: str | None) -> list[str] | None:
    if not names_file or not (run_dir / names_file).is_file():
        return None
    doc = _read_json(run_dir / names_file)
    bodies = doc.get("bodies") if isinstance(doc, dict) else None
    if not isinstance(bodies, list):
        return None
    rows = sorted(
        (int(b["index"]), str(b["name"])) for b in bodies if isinstance(b, dict) and "index" in b and b.get("name")
    )
    return [n for _, n in rows]


def _verbatim_unit(text: str) -> str:
    """The unit to read ``text`` in so its numbers come through unscaled: its own length unit."""
    m = re.search(r"LENGTH_UNIT\(\)[^;]*?SI_UNIT\(\s*(\$|\.(\w+)\.)\s*,\s*\.METRE\.\s*\)", text)
    return _OCC_UNIT.get(m.group(2) if m and m.group(2) else None, "M")


_OCC_UNIT = {None: "M", "MILLI": "MM", "CENTI": "CM", "KILO": "KM", "MICRO": "UM"}


def _tolerance(text: str) -> float:
    """The file's stated length uncertainty (its own units), 1e-7 when it states none."""
    m = re.search(r"UNCERTAINTY_MEASURE_WITH_UNIT\s*\(\s*LENGTH_MEASURE\s*\(\s*([-+0-9.Ee]+)\s*\)", text)
    try:
        return float(m.group(1)) if m else 1e-7
    except ValueError:
        return 1e-7


def body_check(c, shape, tol: float = 1e-7) -> dict:
    """One body's health: ``solid`` (holds a closed solid, not just surfaces), ``valid``
    (BRepCheck: also what gaps between edges/vertices and their faces beyond tolerance fail),
    ``faceted`` (a triangulation turned into B-rep: many planar triangles, or a body of hundreds
    of planar faces), ``short_edges`` (open edges whose ends are closer than ``tol``) and
    ``duplicate_faces`` (faces repeated: same area and centre)."""
    import math

    faces = c.faces(shape)
    kinds = [c.face_surface_type(f) for f in faces]
    planes = [f for f, k in zip(faces, kinds) if k == "plane"]
    tris = sum(1 for f in planes if len(c.edges(f)) == 3)
    n = len(faces)
    faceted = (tris >= FACETED_TRIANGLES and tris >= 0.3 * n) or (n >= FACETED_FACES and len(planes) >= 0.95 * n)
    short = 0
    for e in c.edges(shape):
        pts = c.vertex_points(e)
        if len(pts) == 2 and math.dist(pts[0], pts[1]) < tol:
            short += 1
    seen: dict[tuple, int] = {}
    for f in faces:
        key = (round(c.area(f), 12), *(round(v, 9) for v in c.center_of_mass(f)))
        seen[key] = seen.get(key, 0) + 1
    return {
        "kind": c.shape_type(shape),
        "solid": bool(c.solids(shape)),
        "valid": bool(c.is_valid(shape)),
        "faceted": bool(faceted),
        "faces": n,
        "planar_triangles": tris,
        "short_edges": short,
        "duplicate_faces": sum(k - 1 for k in seen.values()),
    }


#: A body with this many planar triangles (and they are >= 30 % of its faces) is faceted...
FACETED_TRIANGLES = 12
#: ...as is one with this many faces, >= 95 % of them planar.
FACETED_FACES = 200


def summarise(rows: list[dict]) -> dict:
    """``{"bodies", "faceted", "invalid", "surfaces", "short_edges", "duplicate_faces", "rows"}``:
    the body count, the names of the bodies with each issue and every body's :func:`body_check`
    row."""
    return {
        "bodies": len(rows),
        "faceted": [r["name"] for r in rows if r["faceted"]],
        "invalid": [r["name"] for r in rows if r["solid"] and not r["valid"]],
        "surfaces": [r["name"] for r in rows if not r["solid"]],
        "short_edges": [r["name"] for r in rows if r.get("short_edges")],
        "duplicate_faces": [r["name"] for r in rows if r.get("duplicate_faces")],
        "rows": rows,
    }


def _read(c, text: str, unit: str | None = None) -> list:
    """The bodies of ``text`` with faces, in ``unit`` (default: its own, the numbers as written)."""
    data = text.encode("utf-8", errors="surrogateescape")
    return [d for d in c.read_step_shapes(data, unit or _verbatim_unit(text)) if c.faces(d.shape)]


def _boxes(c, shapes) -> list[tuple[float, ...]]:
    return sorted(tuple(round(v, 6) for v in c.bbox(d.shape, False)) for d in shapes)


def _read_flat(c, text: str, unit: str | None = None) -> list:
    """The bodies of ``text`` (as :func:`_read`), read from its :func:`flatten` ed form so they
    carry no location -- unless that moves any of them (a placement that is not an identity), then
    as the file places them."""
    flat = _read(c, flatten(text), unit)
    if "NEXT_ASSEMBLY_USAGE_OCCURRENCE" not in text:
        return flat
    placed = _read(c, text, unit)
    return flat if _boxes(c, flat) == _boxes(c, placed) else placed


def _extent(c, shapes) -> float:
    """The largest side of the bodies' common bounding box."""
    if not shapes:
        return 0.0
    boxes = [c.bbox(d.shape, False) for d in shapes]
    return max(max(b[k + 3] for b in boxes) - min(b[k] for b in boxes) for k in range(3))


#: Below this extent (m), a model read in the millimetres it declares holds metre numbers.
_MISLABEL_EXTENT = 0.05


def _read_bodies(c, text: str, metres: bool | None) -> tuple[list, bool]:
    """The bodies of ``text`` in metres, and whether its numbers were taken as metres.

    ``metres``: True, the numbers are metres whatever the file declares (the old gmsh writes
    labelled their metres millimetres); False, the declared unit holds; None, it holds unless the
    model, read so, is under 5 cm across while it declares a smaller unit than the metre."""
    if metres:
        return _read_flat(c, text), True
    shapes = _read_flat(c, text, "M")
    if metres is None and _verbatim_unit(text) != "M" and 0 < _extent(c, shapes) < _MISLABEL_EXTENT:
        return _read_flat(c, text), True
    return shapes, False


_UNIT_M = {"M": 1.0, "MM": 1e-3, "CM": 1e-2, "KM": 1e3, "UM": 1e-6}

#: Bump when the rewrite or the check changes: the cached exports are keyed on it.
_CACHE_VERSION = 7


class _Part:
    """One source file's share of an export: ``keep`` None = every body, else ``(True, names)``
    only those, ``(False, names)`` all but those."""

    def __init__(self, file: str, keep: tuple[bool, frozenset[str]] | None = None):
        self.file, self.keep = file, keep

    def wants(self, name: str) -> bool:
        return self.keep is None or ((name in self.keep[1]) == self.keep[0])


def _report(run_dir: pathlib.Path) -> dict:
    path = run_dir / "report.json"
    try:
        doc = _read_json(path) if path.is_file() else {}
    except FeedError:
        doc = {}
    return doc if isinstance(doc, dict) else {}


def _excluded(run_dir: pathlib.Path, report: dict) -> frozenset[str]:
    """The ignored bodies' names: ``input_all.json``'s ``excluded`` flags, else ``report.json``
    ``bodies`` with ``status: "excluded"``."""
    path = run_dir / NAMES_FILE[INPUT_ALL]
    doc = _read_json(path) if path.is_file() else {}
    rows = doc.get("bodies") if isinstance(doc, dict) else None
    if isinstance(rows, list) and any(isinstance(b, dict) and "excluded" in b for b in rows):
        return frozenset(str(b["name"]) for b in rows if isinstance(b, dict) and b.get("excluded"))
    bodies = report.get("bodies")
    return frozenset(
        str(b["name"])
        for b in (bodies if isinstance(bodies, list) else [])
        if isinstance(b, dict) and b.get("status") == "excluded" and b.get("name")
    )


def _plan(run_dir: pathlib.Path, run_id: str, geometry: str, ignored: str, report: dict) -> list[_Part]:
    """Which files, and which of their bodies, make the export.

    * adjusted: ``input_regularised.step`` (else ``input.step``), the bodies as the partition used
      them;
    * raw: ``input_all.step`` without the ignored bodies -- on a reconstructed run ``input.step``
      is already the reconstructed input, so only a run that was not reconstructed falls back to it;
    * with the ignored bodies: they are never adjusted, so they come from ``input_all.step`` in both
      modes; a run without it cannot export them (no exact geometry), and says so."""
    has = {f: (run_dir / f).is_file() for f in (REGULARISED, INPUT, INPUT_ALL)}
    include = ignored == "include"
    if include and not has[INPUT_ALL]:
        raise FeedError(
            f"run {run_id!r} has no input_all.step: its folder holds exact geometry only for the "
            "bodies it partitioned, so the ignored bodies cannot be exported",
            status=409,
        )
    excluded = _excluded(run_dir, report)
    if geometry == "adjusted":
        base = REGULARISED if has[REGULARISED] else INPUT if has[INPUT] else None
        if base is None:
            raise FeedError(f"run {run_id!r} has no input STEP", status=404)
        return [_Part(base)] + ([_Part(INPUT_ALL, (True, excluded))] if include else [])
    if has[INPUT_ALL]:
        return [_Part(INPUT_ALL, None if include else (False, excluded))]
    if report.get("input") == "reconstructed" or not has[INPUT]:
        raise FeedError(
            f"run {run_id!r} has no raw input geometry: no input_all.step, and its input.step is the "
            "reconstructed input",
            status=409,
        )
    return [_Part(INPUT)]


def _member_data(members: list[dict], bodies: list[str]) -> dict[str, dict]:
    """``{body name: its member data}``, by the product the data is on: the member's own name can be longer than
    its product's, and all pieces of a member share it. A name that several members or several bodies have
    gets none, as nothing tells them apart."""
    products, names = Counter(m["product"] for m in members), Counter(bodies)
    return {m["product"]: m for m in members if products[m["product"]] == names[m["product"]] == 1}


def _load(c, run_dir: pathlib.Path, part: _Part, validity: dict) -> dict:
    """``part``'s bodies in metres: the publisher's healed copy (``<file>.healed.step``, true units,
    AP214) when there is one and it lines up with the names, else the file; named from its JSON;
    those ``part`` keeps."""
    src = run_dir / part.file
    entry = validity.get(part.file) if isinstance(validity.get(part.file), dict) else None
    names = _names(run_dir, NAMES_FILE[part.file])
    healed = src.with_name(f"{src.stem}.healed.step")
    text = None
    if healed.is_file():
        try:
            text = healed.read_text(encoding="utf-8", errors="surrogateescape")
            text = name_solids(text, names) if names is not None else text
            used, metres = healed, False
        except FeedError:  # the healed copy does not line up with the names: use the original
            text = None
    if text is None:
        text = src.read_text(encoding="utf-8", errors="surrogateescape")
        if names is not None:
            text = name_solids(text, names)
        used, metres = src, (bool(entry.get("unit_mismatch")) if entry else None)
    shapes, as_metres = _read_bodies(c, text, metres)
    tol = _tolerance(text) * (1.0 if as_metres else _UNIT_M[_verbatim_unit(text)])
    from ada.cad.step_members import StepText

    # Read after the products are named from the JSON, so product and body have the same name. Matched over all
    # bodies: the data of one this part leaves out is not lost.
    try:
        stated = StepText(text).members()
    except Exception as exc:  # noqa: BLE001 - an extra, not worth the export
        logger.warning("%s: its member data is not readable (%s: %s)", used, type(exc).__name__, exc)
        stated = []
    members = _member_data(stated, [d.name for d in shapes])
    if len(members) < len(stated):
        logger.warning("%s: the member data of %d bodies has no body in the export", used, len(stated) - len(members))
    shapes = [d for d in shapes if part.wants(d.name)]
    return {"used": used, "shapes": shapes, "tol": tol, "entry": entry, "as_metres": as_metres, "members": members}


def _validity_lists(loaded: list[tuple[_Part, dict]]) -> dict[str, list[str]] | None:
    """The publisher's issue lists (``input_validity``) over the exported bodies, when every part
    has them; a part that keeps only some bodies contributes only theirs."""
    if not loaded or any(ld["entry"] is None for _, ld in loaded):
        return None
    out: dict[str, list[str]] = {k: [] for k in _VALIDITY_LISTS}
    for part, ld in loaded:
        names = {d.name for d in ld["shapes"]}
        for key, fields in _VALIDITY_LISTS.items():
            for f in fields:
                vals = ld["entry"].get(f)
                for n in vals if isinstance(vals, list) else []:
                    if part.keep is None or str(n) in names:
                        out[key].append(str(n))
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


def _adjustments(report: dict) -> dict | None:
    """The geometric adjustments in the adjusted input (``report.json`` ``adjustments``): the ones
    applied to the geometry -- not the mesh-only ones, not skipped or failed -- and the largest
    move (m)."""
    rows = report.get("adjustments")
    if not isinstance(rows, list):
        return None
    geo = [
        a
        for a in rows
        if isinstance(a, dict)
        and "mesh only" not in str(a.get("status") or "")
        and str(a.get("status") or "") not in ("skipped", "failed")
    ]
    moves = [float(a.get("max_move") or 0.0) for a in geo]
    user = sum(1 for a in geo if _is_user_edit(a))
    by_algorithm: dict[str, int] = {}
    for a in geo:
        if not _is_user_edit(a):
            alg = str(a.get("algorithm") or algorithm_of_kind(str(a.get("kind") or "")))
            by_algorithm[alg] = by_algorithm.get(alg, 0) + 1
    return {
        "count": len(geo),
        "algorithmic": len(geo) - user,
        "by_algorithm": by_algorithm,
        "user": user,
        "largest_move_m": max(moves, default=0.0),
    }


def _is_user_edit(row: dict) -> bool:
    """An adjustment that came from the user's own journal edits rather than the algorithm:
    ``added_by``/``source`` "user" (or a journal source), or a ``journal_applied`` kind/flag."""
    tags = {str(row.get(k) or "").lower() for k in ("added_by", "source", "kind", "status")}
    return bool(row.get("journal_applied")) or bool(tags & {"user", "journal", "journal_applied"})


def _header(text: str, file_name: str, description: str) -> str:
    """``text`` (a STEP / IFC part 21 file) with ``FILE_NAME``'s name and ``FILE_DESCRIPTION``'s
    description set."""
    text = re.sub(r"FILE_NAME\s*\(\s*'(?:[^']|'')*'", lambda m: f"FILE_NAME({_step_string(file_name)}", text, count=1)
    # Inside the description's list a STEP string ``'it''s'`` is matched as the adjacent runs
    # ``'it'`` ``'s'``, and a bare quote is not text: each input splits one way only, so a run of
    # quotes cannot make the pattern backtrack exponentially.
    return re.sub(
        r"FILE_DESCRIPTION\s*\(\s*\((?:[^()']|'[^']*')*\)",
        lambda m: f"FILE_DESCRIPTION(({_step_string(description)})",
        text,
        count=1,
    )


def _describe(run_id: str, geometry: str, ignored: str) -> str:
    what = "with the algorithmic adjustments" if geometry == "adjusted" else "raw, as given"
    ign = "; ignored bodies included, as given" if ignored == "include" else ""
    return f"partition run {run_id} input, {what}{ign}; unit: metre"


def _cached(root: pathlib.Path, run_id: str, geometry: str, ignored: str) -> tuple[pathlib.Path, pathlib.Path]:
    """The clean STEP and its check for the run (built once per run, geometry, choice and source
    files): ``(step path, check json path)`` under ``<feed>/cache/export/<run>/``.

    Written through OCCT's XCAF writer (adacpp only: no gmsh, no pythonocc), every body as it is:
    AP214, metres labelled metres, one named product per body, the run, the mode and the unit in
    the header. Nothing is healed here; what is wrong with a body is reported. The check's issue
    lists come from ``report.json`` ``input_validity`` when the run has it, else from
    :func:`body_check`."""
    import hashlib
    import json

    try:
        from adacpp import cad as c
    except ImportError as e:
        raise FeedError(f"the STEP export needs adacpp: {e}", status=501) from None
    run_dir = _run_dir(root, run_id)
    report = _report(run_dir)
    parts = _plan(run_dir, run_id, geometry, ignored, report)
    validity = (report.get("input_validity") or {}) if isinstance(report.get("input_validity"), dict) else {}
    vfiles = validity.get("files") if str(validity.get("schema", "")).startswith("input_validity@") else None
    vfiles = vfiles if isinstance(vfiles, dict) else {}
    srcs = [run_dir / p.file for p in parts] + [run_dir / f"{(run_dir / p.file).stem}.healed.step" for p in parts]
    srcs += [run_dir / n for n in ("report.json", "input_all.json", "input_regularised.json")]
    stamps = "|".join(f"{s.name}:{s.stat().st_size}-{s.stat().st_mtime_ns}" for s in srcs if s.is_file())
    stamps += "|" + "|".join(f"{p.file}:{p.keep[0] if p.keep else '*'}" for p in parts) + f"|v{_CACHE_VERSION}"
    key = f"{geometry}.{ignored}.{hashlib.sha1(stamps.encode(), usedforsecurity=False).hexdigest()[:16]}"
    folder = root / "cache" / "export" / run_id
    step_out, check_out = folder / f"{key}.step", folder / f"{key}.check.json"
    if step_out.is_file() and check_out.is_file():
        return step_out, check_out

    loaded = [(p, _load(c, run_dir, p, vfiles)) for p in parts]
    bodies = [(d, ld["tol"]) for _, ld in loaded for d in ld["shapes"]]
    shapes = [d for d, _ in bodies]
    names = _unique([d.name for d in shapes])
    rows = [{"name": n, **body_check(c, d.shape, tol)} for n, (d, tol) in zip(names, bodies)]
    with tempfile.TemporaryDirectory(prefix="ada-feed-export-") as tmp:
        out = pathlib.Path(tmp) / "input.step"
        c.write_step(
            [d.shape for d in shapes],
            names,
            [list(d.color) if d.has_color else [0.7, 0.7, 0.7] for d in shapes],
            str(out),
            unit="m",
            schema="AP214",
        )
        text = out.read_text(encoding="utf-8", errors="surrogateescape")
    from ada.cad.step_members import with_members, with_solid_names, with_written_names

    text = with_written_names(text, names)
    # The writer keeps names only: what each member is, is written again beside its body.
    said = [ld["members"].get(d.name) for _, ld in loaded for d in ld["shapes"]]
    try:
        text = with_members(with_solid_names(text), {n: m for n, m in zip(names, said) if m is not None})
    except Exception as exc:  # noqa: BLE001 - an extra, not worth the export
        logger.warning("run %s: exported without its member data (%s: %s)", run_id, type(exc).__name__, exc)
    text = _header(text, export_name(run_id, "step", ignored, geometry), _describe(run_id, geometry, ignored))
    summary = summarise(rows)
    summary.update(
        geometry=geometry,
        extent_m=_extent(c, shapes),
        numbers_taken_as_metres=any(ld["as_metres"] for _, ld in loaded),
        source_files=[ld["used"].name for _, ld in loaded],
        ignored_raw=ignored == "include",
    )
    if geometry == "adjusted":
        summary["adjustments"] = _adjustments(report)
    lists = _validity_lists(loaded)
    if lists is not None:
        summary.update(lists, source="report")
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(f"{geometry}.{ignored}.*"):
        old.unlink(missing_ok=True)
    _atomic_write(step_out, text.encode("utf-8", errors="surrogateescape"))
    _atomic_write(check_out, json.dumps(summary).encode())
    return step_out, check_out


#: ``input_validity`` per-file lists -> the summary's.
_VALIDITY_LISTS = {
    "faceted": ("faceted",),
    "invalid": ("invalid",),
    "surfaces": ("not_solid", "open"),
    "short_edges": ("short_edges",),
    "duplicate_faces": ("faces_used_twice",),
    "edge_gaps": ("edge_gaps",),
}


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _cached_partition_sat(root: pathlib.Path, run_id: str) -> tuple[pathlib.Path, pathlib.Path]:
    """The partitioned model as a single ACIS 2000 cellular topology ``.sat`` file (importable into
    Abaqus/CAE with all cells and shared internal faces intact) and its check JSON, cached under
    ``<feed>/cache/export/<run>/``.

    Uses ``partition.sat`` directly when the run already published it; otherwise reads the solids of
    ``partition.step``, glues shared internal faces via ``non_manifold_merge(..., glue=True)``, and
    writes cellular ACIS 2000 ``.sat`` via :func:`ada.cadit.sat.write.cellular.export_cellular_sat`.
    """
    import hashlib
    import json

    run_dir = _run_dir(root, run_id)
    sat_src = run_dir / PARTITION_SAT
    step_src = run_dir / PARTITION_STEP
    if not sat_src.is_file() and not step_src.is_file():
        raise FeedError(
            f"run {run_id!r} has no partitioned model (no {PARTITION_SAT} or {PARTITION_STEP})",
            status=404,
        )
    src = sat_src if sat_src.is_file() else step_src
    stamps = f"{src.name}:{src.stat().st_size}-{src.stat().st_mtime_ns}|sat|v{_CACHE_VERSION}"
    key = f"partitioned.exclude.{hashlib.sha1(stamps.encode(), usedforsecurity=False).hexdigest()[:16]}"
    folder = root / "cache" / "export" / run_id
    sat_out, check_out = folder / f"{key}.sat", folder / f"{key}.check.json"
    if sat_out.is_file() and check_out.is_file():
        return sat_out, check_out

    if sat_src.is_file():
        data = sat_src.read_bytes()
        text = data.decode("utf-8", errors="replace")
        n_cells = len(re.findall(r"(?m)^(?:-?\d+\s+)?cell3d-cell\b", text))
        n_shared = len(re.findall(r"(?m)^(?:-?\d+\s+)?face\b.*\b(?:forward|reversed)\s+double\s+in\b", text))
        n_boundary = len(re.findall(r"(?m)^(?:-?\d+\s+)?face\b.*\b(?:forward|reversed)\s+single\b", text))
        summary = {
            "bodies": n_cells,
            "cells": n_cells,
            "shared_internal_faces": n_shared,
            "boundary_faces": n_boundary,
            "faceted": [],
            "invalid": [],
            "surfaces": [],
            "short_edges": [],
            "duplicate_faces": [],
            "rows": [],
            "geometry": "partitioned",
            "source_files": [PARTITION_SAT],
            "ignored_raw": False,
        }
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("partitioned.exclude.*"):
            old.unlink(missing_ok=True)
        _atomic_write(sat_out, data)
        _atomic_write(check_out, json.dumps(summary).encode())
        return sat_out, check_out

    try:
        from adacpp import cad as c

        from ada.cad.adacpp_backend import AdacppBackend
        from ada.cadit.sat.write.cellular import export_cellular_sat
    except ImportError as e:
        raise FeedError(f"the cellular ACIS export needs adacpp and cadit: {e}", status=501) from None

    step_text = step_src.read_text(encoding="utf-8", errors="surrogateescape")
    shapes, _ = _read_bodies(c, step_text, None)
    bk = AdacppBackend()
    # read_step_shapes may return both the root compound and each individual solid; deduplicate to
    # single-solid entries (falling back to unpacking the compound when only one compound is returned).
    solids = [bk.solids(d.shape)[0] for d in shapes if len(bk.solids(d.shape)) == 1]
    if not solids:
        solids = [s for d in shapes for s in bk.solids(d.shape)]
    if not solids:
        raise FeedError(f"run {run_id!r} {PARTITION_STEP} holds no solids", status=409)

    merged = None
    last_err: Exception | None = None
    for tol_m in (0.0, 1e-6, 1e-5):
        try:
            cand = bk.non_manifold_merge(solids, tolerance=tol_m, glue=True)
            if len(bk.solids(cand)) >= len(solids):
                merged = cand
                break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    if merged is None:
        raise FeedError(f"failed to glue {PARTITION_STEP} cells for ACIS export: {last_err}", status=500)

    with tempfile.TemporaryDirectory(prefix="ada-feed-sat-") as tmp:
        tmp_sat = pathlib.Path(tmp) / "partition.sat"
        try:
            rec = export_cellular_sat(bk, merged, tmp_sat, unit="m")
        except Exception as exc:  # noqa: BLE001
            raise FeedError(f"failed to write cellular ACIS SAT: {exc}", status=500) from None
        data = tmp_sat.read_bytes()

    boxes = [c.bbox(s, False) for s in solids]
    extent = max(max(b[k + 3] for b in boxes) - min(b[k] for b in boxes) for k in range(3)) if boxes else 0.0
    summary = {
        "bodies": int(rec["cells"]),
        "cells": int(rec["cells"]),
        "shared_internal_faces": int(rec["shared_internal_faces"]),
        "boundary_faces": int(rec["boundary_faces"]),
        "faceted": [],
        "invalid": [],
        "surfaces": [],
        "short_edges": [],
        "duplicate_faces": [],
        "rows": [],
        "extent_m": extent,
        "geometry": "partitioned",
        "source_files": [PARTITION_STEP],
        "ignored_raw": False,
    }
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("partitioned.exclude.*"):
        old.unlink(missing_ok=True)
    _atomic_write(sat_out, data)
    _atomic_write(check_out, json.dumps(summary).encode())
    return sat_out, check_out


def _validate(fmt: str | None, ignored: str, geometry: str) -> None:
    if fmt is not None and fmt not in FORMATS:
        raise FeedError(f"format must be one of {FORMATS}")
    if ignored not in IGNORED:
        raise FeedError(f"ignored must be one of {IGNORED}")
    if geometry not in GEOMETRIES:
        raise FeedError(f"geometry must be one of {GEOMETRIES}")
    if fmt == "sat" and geometry != "partitioned":
        raise FeedError("ACIS (.sat) export is available for partitioned geometry only")
    if geometry == "partitioned" and fmt is not None and fmt != "sat":
        raise FeedError("partitioned cellular export uses ACIS (.sat) format")


def export_check(root: pathlib.Path, run_id: str, ignored: str, geometry: str = "adjusted") -> dict:
    """The bodies' health for the export: :func:`summarise`'s dict plus ``geometry``,
    ``extent_m``, ``source_files``, ``adjustments`` (adjusted) and, from ``report.json``,
    ``source: "report"``."""
    import json

    _validate(None, ignored, geometry)
    if geometry == "partitioned":
        return json.loads(_cached_partition_sat(root, run_id)[1].read_text(encoding="utf-8"))
    return json.loads(_cached(root, run_id, geometry, ignored)[1].read_text(encoding="utf-8"))


def export_input(
    root: pathlib.Path, run_id: str, fmt: str, ignored: str, geometry: str = "adjusted"
) -> tuple[bytes, str, str]:
    """The run's input as ``fmt``: ``(content, file name, media type)``. Both STEP/IFC come from the
    clean STEP (:func:`_cached`); cellular ACIS ``sat`` comes from :func:`_cached_partition_sat`."""
    _validate(fmt, ignored, geometry)
    if fmt == "sat":
        sat_path = _cached_partition_sat(root, run_id)[0]
        return sat_path.read_bytes(), export_name(run_id, "sat", "exclude", "partitioned"), MEDIA["sat"]
    step = _cached(root, run_id, geometry, ignored)[0].read_bytes()
    name = export_name(run_id, fmt, ignored, geometry)
    if fmt == "step":
        return step, name, MEDIA[fmt]
    ifc = _to_ifc(step, run_id).decode("utf-8", errors="surrogateescape")
    ifc = re.sub(r"FILE_NAME\s*\(\s*'(?:[^']|'')*'", lambda m: f"FILE_NAME({_step_string(name)}", ifc, count=1)
    return ifc.encode("utf-8", errors="surrogateescape"), name, MEDIA[fmt]


def stored_run_files(names: Iterable[str], geometry: str) -> list[str]:
    """Which of a run's files (``names``) its export in ``geometry`` reads."""
    if geometry == "partitioned":
        # The published ACIS is served as it is; the STEP is only its source when there is none.
        wanted = (PARTITION_SAT,) if PARTITION_SAT in names else (PARTITION_STEP,)
    else:
        wanted = (REGULARISED, INPUT, INPUT_ALL, NAMES_FILE[REGULARISED], NAMES_FILE[INPUT_ALL], "report.json")
    return [n for n in wanted if n in names]


@contextlib.contextmanager
def stored_run(run_id: str, files: Mapping[str, bytes]) -> Iterator[pathlib.Path]:
    """A finished run that is not in a feed folder, laid out as one for as long as it is read: the
    root to give :func:`export_input` / :func:`export_check`."""
    with tempfile.TemporaryDirectory(prefix="ada-run-export-") as tmp:
        root = pathlib.Path(tmp)
        folder = root / "runs" / run_id
        folder.mkdir(parents=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)
        (folder / DONE).touch()
        yield root


def _to_ifc(step: bytes, run_id: str) -> bytes:
    import ada

    with tempfile.TemporaryDirectory(prefix="ada-feed-export-") as tmp:
        src = pathlib.Path(tmp) / "input.step"
        src.write_bytes(step)
        part = ada.Part("input")
        part.read_step_file(src, reader="kernel_free")
        a = ada.Assembly(re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)) / part
        out = pathlib.Path(tmp) / "input.ifc"
        a.to_ifc(out)
        return out.read_bytes()
