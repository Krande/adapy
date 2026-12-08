"""A feed run's input as one STEP or IFC file, its bodies named: "Download input as STEP / IFC" in
the partition mode. DEV ONLY, like the feed (:mod:`.partition_feed`).

The geometry is the run's own exact STEP, never re-tessellated:

* without the ignored bodies (the partition input): ``input_regularised.step`` when the run has it
  (what the engine partitioned), else ``input.step``;
* with them: ``input_all.step``, every input body including the ones the excludes leave out. A run
  without it cannot export them: the run folder has no exact geometry for an ignored body (only
  ``input.glb``'s triangles), so the request is refused rather than faked.

The names come from the JSON beside the STEP (``input_regularised.json`` / ``input_all.json``:
``{"bodies": [{"index", "name"}]}``, ``index`` = the solid's place in the file, the order a STEP
reader returns them in) and are written into the STEP products; ``input.step`` has no such list, so
its solids keep the names the file gives them. A name used by several solids (a body split by the
regularisation) gets ``_2``, ``_3``... on the later ones.

IFC goes through adapy's own reader and writer: the named STEP is read kernel-free into an
:class:`ada.Assembly` and written with ``to_ifc`` (an ``IfcAdvancedBrep`` per body, its name kept).
"""

from __future__ import annotations

import pathlib
import re
import tempfile
from typing import Literal

from .partition_feed import FeedError, _read_json, _run_dir

ExportFormat = Literal["step", "ifc"]
Ignored = Literal["include", "exclude"]
FORMATS = ("step", "ifc")
IGNORED = ("include", "exclude")
MEDIA = {"step": "model/step", "ifc": "application/x-step"}
#: (STEP, names JSON) per choice, in order of preference.
SOURCES: dict[str, tuple[tuple[str, str | None], ...]] = {
    "exclude": (("input_regularised.step", "input_regularised.json"), ("input.step", None)),
    "include": (("input_all.step", "input_all.json"),),
}

_STATEMENT = re.compile(r"#(\d+)\s*=\s*([A-Z0-9_]+)\s*\((.*?)\)\s*;", re.S)
_REF = re.compile(r"#(\d+)")


def export_name(run_id: str, fmt: str, ignored: str) -> str:
    """``<run>_input[_with_ignored].step|ifc``."""
    return f"{run_id}_input{'_with_ignored' if ignored == 'include' else ''}.{fmt}"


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


def export_input(root: pathlib.Path, run_id: str, fmt: str, ignored: str) -> tuple[bytes, str, str]:
    """The run's input as ``fmt``: ``(content, file name, media type)``."""
    if fmt not in FORMATS:
        raise FeedError(f"format must be one of {FORMATS}")
    if ignored not in IGNORED:
        raise FeedError(f"ignored must be one of {IGNORED}")
    run_dir = _run_dir(root, run_id)
    source = next(((s, n) for s, n in SOURCES[ignored] if (run_dir / s).is_file()), None)
    if source is None:
        if ignored == "include":
            raise FeedError(
                f"run {run_id!r} has no input_all.step: its folder holds exact geometry only for the "
                "bodies it partitioned, so the ignored bodies cannot be exported",
                status=409,
            )
        raise FeedError(f"run {run_id!r} has no input STEP", status=404)
    step_file, names_file = source
    text = (run_dir / step_file).read_text(encoding="utf-8", errors="surrogateescape")
    names = _names(run_dir, names_file)
    if names is not None:
        text = name_solids(text, names)
    step = text.encode("utf-8", errors="surrogateescape")
    if fmt == "step":
        return step, export_name(run_id, fmt, ignored), MEDIA[fmt]
    return _to_ifc(step, run_id), export_name(run_id, fmt, ignored), MEDIA[fmt]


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
