"""What acts on the model in each static case of a ``.rmed`` (:class:`ada.fem.results.artefacts.statics.Statics`).

The reactions come from the result (``REAC_NODA``, the force on the structure: measured, 18.1.7: a plate loaded by
1 kN downwards has 1 kN upwards there); masses and loads from the ``statics`` block of the sidecar adapy writes beside the deck
(:mod:`..write.statics_sidecar`). Without that block the file has the reactions alone, and says what is missing.

``REAC_NODA`` is what the elements at a node leave unbalanced, so a node of a rigid link, a coupling or a tie has the
constraint's own force there, which is no force from outside. The nodes a constraint ties are therefore taken together:
moved to the one node of them that is held, their sum is the support's reaction; with none held it is nothing (and
listed if it is not); with more than one held it cannot be shared out, and those supports are left out.
"""

from __future__ import annotations

import json
import pathlib
from collections import Counter, defaultdict

import numpy as np

from ada.fem.formats.code_aster.read.beams_sidecar import _sidecar_path_for
from ada.fem.results.artefacts.specs import MeshGeometry
from ada.fem.results.artefacts.statics import (
    ROUNDING,
    LeftOut,
    StaticCase,
    Statics,
    corner_pressures,
    element_geometry,
)

_UNITS = {"m": {"length": "m", "force": "N", "length_to_si": 1.0, "force_to_si": 1.0}}


def _numbers(text: str) -> np.ndarray:
    """``"1-4,9"`` -> ``[1, 2, 3, 4, 9]`` (:func:`..write.statics_sidecar.ranges`)."""
    out = []
    for part in filter(None, text.split(",")):
        first, _, last = part.partition("-")
        out.append(np.arange(int(first), int(last or first) + 1))
    return np.concatenate(out) if out else np.zeros(0, dtype=np.int64)


class _Mesh:
    """Rows of the bake's elements by MED type and cell."""

    def __init__(self, geom: MeshGeometry, cells: dict[str, list[int]]) -> None:
        from ada.fem.formats.code_aster.read.med_reader import _MED_SHORT_TO_STR
        from ada.fem.formats.code_aster.write.statics_sidecar import cell_checksum

        self.points = np.asarray(geom.points, dtype=float)
        self.start: dict[str, int] = {}
        self.refs: dict[str, np.ndarray] = {}
        short = {name: key for key, name in _MED_SHORT_TO_STR.items()}
        at, lines, line_rows = 0, [], []
        for block in geom.cell_blocks:
            med_type, refs = short[str(block.cell_type)], np.asarray(block.data, dtype=np.int64)
            self.start[med_type], self.refs[med_type] = at, refs
            if med_type.startswith("SE"):  # MED: both ends, then the middle
                lines.append(self.points[refs[:, :2]].reshape(-1, 6))
                line_rows.append(np.arange(at, at + len(refs)))
            at += len(refs)
        self.n = at
        self.line_ends = np.concatenate(lines) if lines else np.zeros((0, 6))
        self.line_elements = np.concatenate(line_rows) if line_rows else np.zeros(0, dtype=np.int64)
        self.line_of = np.full(at, -1, dtype=np.int64)
        self.line_of[self.line_elements] = np.arange(len(self.line_elements))
        self.geometry = element_geometry(geom, self.line_ends)
        for med_type, (count, checksum) in cells.items():
            refs = self.refs.get(med_type)
            if med_type == "PO1" and refs is not None:
                refs = refs[:count]  # Code_Aster adds one for each coupling's reference point, after the deck's
            if refs is None or len(refs) != count or cell_checksum(refs + 1) != checksum:
                raise ValueError(f"the file beside the result describes another mesh ({med_type} cells differ)")

    def rows(self, on: list[list[str]]) -> np.ndarray:
        parts = [self.start[med_type] + _numbers(rows) for med_type, rows in on]
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.int64)


class _Faces:
    """The loaded faces, one row for each element that carries a surface load."""

    def __init__(self, mesh: _Mesh) -> None:
        self.mesh = mesh
        self.row_of = np.full(mesh.n, -1, dtype=np.int64)
        self.elements: list[np.ndarray] = []
        self.nodes: list[np.ndarray] = []
        self.n = 0

    def add(self, med_type: str, cells: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """``(rows, corner nodes (n, 3 or 4))`` of the faces of ``cells``."""
        corners = self.mesh.refs[med_type][cells][:, : 3 if med_type.startswith("TR") else 4]
        elements = self.mesh.start[med_type] + cells
        new = self.row_of[elements] < 0
        if new.any():
            self.row_of[elements[new]] = self.n + np.arange(int(new.sum()))
            self.n += int(new.sum())
            self.elements.append(elements[new])
            self.nodes.append(corners[new][:, [0, 1, 2, -1]])
        return self.row_of[elements], corners


def _element_mass(block: dict, mesh: _Mesh) -> np.ndarray:
    measure = mesh.geometry.measure
    mass = np.full(mesh.n, np.nan)
    for entry in block["mass"]:
        rows = mesh.rows(entry["on"])
        mass[rows] = entry["per"] * measure[rows]
    mass[mesh.rows(block["no_mass"])] = 0.0
    if "PO1" in mesh.refs:  # what a point weighs is in ``points``
        mass[mesh.start["PO1"] : mesh.start["PO1"] + len(mesh.refs["PO1"])] = 0.0
    for entry in block["added"]:
        rows = mesh.rows(entry["on"])
        per = entry["per"] if "per" in entry else entry["total"] / measure[rows].sum()
        mass[rows] += per * measure[rows]
    return mass


def _left_out(entries) -> list[LeftOut]:
    return [LeftOut(e["kind"], e["count"], e["why"], e.get("mass_only", False)) for e in entries]


def _loads(entry: dict, case: StaticCase, mesh: _Mesh, faces: _Faces) -> None:
    nodes, values = [], []
    for load in entry.get("nodal", ()):
        at = _numbers(load["nodes"]) - 1
        nodes.append(at)
        values.append(np.tile(np.asarray(load["force"], dtype=float), (len(at), 1)))
    if nodes:
        case.load_nodes, case.load_values = np.concatenate(nodes), np.concatenate(values)

    rows, values = [], []
    for load in entry.get("line", ()):
        at = mesh.line_of[mesh.rows(load["on"])]
        rows.append(at)
        values.append(np.tile(np.asarray(load["q"] * 2, dtype=float), (len(at), 1)))
    if rows:
        case.line_rows, case.line_values = np.concatenate(rows), np.concatenate(values)

    rows, values = [], []
    for load in entry.get("pressure", ()):
        for med_type, cells in load["on"]:
            row, corners = faces.add(med_type, _numbers(cells))
            value = np.full(corners.shape, float(load["c"]))
            if "gradient" in load:
                value += mesh.points[corners] @ np.asarray(load["gradient"], dtype=float)
            rows.append(row)
            values.append(corner_pressures(value))
    if rows:
        case.pressure_faces, case.pressure_values = np.concatenate(rows), np.concatenate(values)

    rows, values = [], []
    for load in entry.get("traction", ()):
        for med_type, cells in load["on"]:
            row, _ = faces.add(med_type, _numbers(cells))
            rows.append(row)
            values.append(np.tile(np.asarray(load["q"], dtype=float), (len(row), 4, 1)))
    if rows:
        case.traction_faces, case.traction_values = np.concatenate(rows), np.concatenate(values)


def _tied(block: dict) -> list[np.ndarray]:
    """The nodes (from 0) that constraints tie to one another, one array per connected lot."""
    parent: dict[int, int] = {}

    def root(n: int) -> int:
        parent.setdefault(n, n)
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    lots = [(_numbers(text) - 1).tolist() for text in block["ties"]]
    lots += [[int(a) - 1, int(b) - 1] for a, b in block["offsets"].items()]
    for lot in lots:
        for n in lot[1:]:
            parent[root(n)] = root(lot[0])
    groups = defaultdict(list)
    for n in list(parent):
        groups[root(n)].append(n)
    return [np.array(sorted(g)) for g in groups.values() if len(g) > 1]


def _reactions(noda: np.ndarray, held: np.ndarray, tied: list[np.ndarray], points: np.ndarray, case: StaticCase):
    """Set the case's reactions from ``REAC_NODA`` ``(nodes, 6)``: see the module."""
    values = np.nan_to_num(noda)
    is_held = np.zeros(len(points), dtype=bool)
    is_held[held] = True
    keep = is_held.copy()
    shared = 0
    loose = []  # the sums of constraints with no held node
    gross_force, gross_moment = np.linalg.norm(values[held, :3], axis=1).sum(), 0.0
    for nodes in tied:
        force = values[nodes, :3].copy()
        supports = nodes[is_held[nodes]]
        to = supports[0] if len(supports) else nodes[0]
        lever = np.cross(points[nodes] - points[to], force)
        gross_force += np.linalg.norm(force, axis=1).sum()
        gross_moment += np.linalg.norm(values[nodes, 3:], axis=1).sum() + np.linalg.norm(lever, axis=1).sum()
        total = np.concatenate((force.sum(axis=0), (values[nodes, 3:] + lever).sum(axis=0)))
        if len(supports) > 1:
            keep[supports] = False
            shared += len(supports)
        elif len(supports):
            values[to] = total
        else:
            loose.append(total)
    unbalanced = sum(
        np.linalg.norm(total[:3]) > ROUNDING * gross_force or np.linalg.norm(total[3:]) > ROUNDING * gross_moment
        for total in loose
    )
    if shared:
        why = "a constraint ties held nodes to one another: the result does not say which holds how much"
        case.left_out.append(LeftOut("reaction", shared, why))
    if unbalanced:
        case.left_out.append(LeftOut("constraint", int(unbalanced), "its forces do not balance in themselves"))
    case.reaction_nodes = np.flatnonzero(keep)
    case.reaction_values = values[keep]


def _reaction_steps(reader) -> dict[tuple[str, int], tuple[str, int]]:
    """``{(result concept, order number): (MED field, step index)}`` of the result's nodal reactions."""
    from ada.fem.formats.code_aster.results.analysis_kind import concept_of

    out = {}
    for spec in reader.field_specs():
        if spec.category == "reaction" and spec.support == "nodal" and spec.name.endswith("REAC_NODA"):
            for index, order in enumerate(reader.order_numbers(spec.name)):
                out[concept_of(spec.name), order] = (spec.name, index)
    return out


def _steps(reader, names) -> dict[tuple[str, int], dict]:
    """``StaticCase.step`` of every step ``(MED field, index)`` of the fields ``names``: Code_Aster gives every load
    case the same step value."""
    out = {}
    for spec in reader.field_specs():
        if spec.name in names:
            before = Counter()
            for index, value in enumerate(float(v) for v in spec.step_values):
                fields = spec.name.removesuffix("REAC_NODA")
                out[spec.name, index] = {"fields": fields, "value": value, "k": before[value]}
                before[value] += 1
    return out


def _wrenches(reader, wanted: dict[str, set[int]]) -> dict[tuple[str, int], np.ndarray]:
    """``{(MED field, step index): (nodes, 6)}``: forces, and moments where the field has them (a model of solids has
    none)."""
    names = ("DX", "DY", "DZ", "DRX", "DRY", "DRZ")
    specs = {spec.name: spec for spec in reader.field_specs()}
    out = {}
    for name, steps in wanted.items():
        components = list(specs[name].components)
        for step in reader.iter_field_steps(name):
            if step.step_index in steps:
                values = np.zeros((len(step.values), 6))
                for k, c in enumerate(names):
                    if c in components:
                        values[:, k] = step.values[:, components.index(c)]
                out[name, step.step_index] = values
    return out


def _from_the_result_alone(reader, geom: MeshGeometry, reactions: dict, why: str) -> Statics:
    """The reactions of a static result with nothing beside it, and the parts that are missing."""
    kinds = {spec.analysis_kind for spec in reader.field_specs()}
    if kinds & {"eigen", "transient"} and "static" not in kinds:
        eigen = "eigen" in kinds
        reason = "an eigenvalue analysis: a mode has no size of its own" if eigen else "a result of time steps"
        return Statics(not_covered=reason)
    static = {spec.name for spec in reader.field_specs() if spec.analysis_kind == "static"}
    reactions = {key: at for key, at in reactions.items() if at[0] in static}
    if not reactions:
        return Statics(not_covered=f"no reactions in the result, and {why}")
    wanted = defaultdict(set)
    for name, index in reactions.values():
        wanted[name].add(index)
    values = _wrenches(reader, wanted)
    statics = Statics(
        element_mass=np.full(sum(len(b.data) for b in geom.cell_blocks), np.nan),
        left_out=[
            LeftOut("masses", 1, why),
            LeftOut("applied loads", 1, why),
            LeftOut("held nodes", 1, f"{why}; a constraint's own forces may be among the reactions"),
        ],
    )
    steps = _steps(reader, wanted)
    one_concept = len({concept for concept, _ in reactions}) == 1
    for n, (key, at) in enumerate(sorted(reactions.items()), start=1):
        found = values[at]
        size = np.nan_to_num(np.abs(found)).max(axis=1)
        nodes = np.flatnonzero(size > ROUNDING * max(size.max(initial=0.0), 1e-300))
        case = StaticCase(key[1] if one_concept else n, f"{key[0]} {key[1]}")
        case.reaction_nodes, case.reaction_values = nodes, np.nan_to_num(found[nodes])
        case.step = steps[at]
        statics.cases.append(case)
    return statics


def read_statics(reader, rmed_path: pathlib.Path, geom: MeshGeometry) -> Statics:
    """The masses, loads and reactions of every linear static case of the result ``reader`` (a ``RmedStreamReader``)
    has open.

    Without the block in the sidecar (a run of another tool, or of an earlier version) the cases have their reactions,
    and ``left_out`` names the rest. ``not_covered`` for a result with no linear static case. Raises ``ValueError``
    when the sidecar describes another mesh than the result's."""
    path = _sidecar_path_for(pathlib.Path(rmed_path))
    reactions = _reaction_steps(reader)
    if not path.is_file():
        return _from_the_result_alone(reader, geom, reactions, "no file of the model beside the result")
    sidecar = json.loads(path.read_text())
    block = sidecar.get("statics")
    if block is None or "not_covered" in block:
        why = "the file of the model beside the result does not have them"
        return _from_the_result_alone(reader, geom, reactions, why if block is None else block["not_covered"])
    if not block["cases"]:
        reasons = sorted({r["reason"] for r in block["refused"]})
        return Statics(not_covered="; ".join(reasons) or "the analysis has no step")

    mesh = _Mesh(geom, block["cells"])
    faces = _Faces(mesh)
    statics = Statics(
        units=_UNITS.get(sidecar.get("units")),
        element_mass=_element_mass(block, mesh),
        line_elements=mesh.line_elements,
        line_ends=mesh.line_ends,
        n_axes=len(mesh.line_elements),
        left_out=_left_out(block["left_out"]),
    )
    points = [(_numbers(p["nodes"]) - 1, p["mass"]) for p in block["points"]]
    if points:
        statics.mass_nodes = np.concatenate([nodes for nodes, _ in points])
        statics.mass_values = np.concatenate([np.tile(np.asarray(m, float), (len(nodes), 1)) for nodes, m in points])
    unknown = int(np.isnan(statics.element_mass[mesh.geometry.kind > 0]).sum())
    unknown -= sum(item.count for item in statics.left_out if item.kind == "element mass")
    if unknown > 0:
        statics.left_out.append(LeftOut("element mass", unknown, "an element of no section", mass_only=True))

    of_result = defaultdict(list)
    for concept, order in reactions:
        of_result[concept].append(order)
    n_cases = Counter(entry["result"] for entry in block["cases"])
    several = len(n_cases) > 1
    found: list[tuple[StaticCase, dict, tuple | None]] = []
    for n, entry in enumerate(block["cases"], start=1):
        order = entry["order"]
        orders = of_result.get(entry["result"], [])
        if len(orders) == 1 and n_cases[entry["result"]] == 1:
            order = orders[0]  # one case: its order number is whatever the solver gave it
        case = StaticCase(n if several else order, entry["name"], left_out=_left_out(entry.get("left_out", ())))
        case.acceleration = tuple(entry["acceleration"]) if entry["acceleration"] is not None else None
        _loads(entry, case, mesh, faces)
        statics.cases.append(case)
        found.append((case, entry, reactions.get((entry["result"], order))))
    statics.face_elements = np.concatenate(faces.elements) if faces.elements else statics.face_elements
    statics.face_nodes = np.concatenate(faces.nodes) if faces.nodes else statics.face_nodes

    wanted = defaultdict(set)
    for _, _, at in found:
        if at is not None:
            wanted[at[0]].add(at[1])
    tied = _tied(block)
    values = _wrenches(reader, wanted)
    steps = _steps(reader, wanted)
    for case, entry, at in found:
        if at is not None:
            case.step = steps[at]
            _reactions(values[at], _numbers(entry["held"]) - 1, tied, mesh.points, case)
    statics.refused = [{"n": len(found) + i, **r} for i, r in enumerate(block["refused"], start=1)]
    return statics


__all__ = ["read_statics"]
