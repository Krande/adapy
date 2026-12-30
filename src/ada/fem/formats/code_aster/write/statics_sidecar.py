"""What acts on the model in each linear static case, for the ``statics`` block of the ``<name>.adapy_fem.json`` sidecar.

A ``.rmed`` holds the reactions and none of the input: no density, no load. This writes both as the deck gives them to
Code_Aster (:mod:`.write_sections`, :mod:`.write_masses`, :mod:`.write_loads`), so that a reader of the result
(:mod:`..read.statics`) can add up what acts on a part of the model.

Code_Aster numbers the elements of its result anew, but keeps the cells of each MED type in their order (measured,
18.1.7), so cells are named by ``[MED type, rows]``. Rows and nodes are strings of ranges, ``"0-19,24"``: rows count
from 0, node ids from 1. ``cells`` has each type's number of cells and a checksum of their nodes, so that a result of
another mesh is recognised.

``cells``    ``{MED type: [count, crc32]}``
``mass``     ``{"on": [[type, rows], ...], "per": x}``: mass per length, area or volume; a later entry replaces an
             earlier one, as Code_Aster's sections do
``no_mass``  cells of the writer's own and of discretes: they carry no mass themselves
``added``    ``{"on", "per"}`` or ``{"on", "total"}``: non-structural mass, on top of ``mass``
``points``   ``{"nodes", "mass": [mx, my, mz]}``: point masses
``ties``     ``[[nodes, ...]]``: the nodes each constraint ties to one another; ``offsets``: ``{offset node: node}``
``left_out`` / a case's ``left_out``: ``{"kind", "count", "why"}``
``cases``    one per load case of each linear static step: ``result`` and ``order`` in the MED file, ``name``,
             ``acceleration``, ``held`` (nodes with a support), and ``nodal`` ``{"nodes", "force": [6]}``, ``line``
             ``{"on", "q": [3]}`` (force per length), ``pressure`` ``{"on", "c", "gradient"}`` (``c + g . x``, positive
             along the right-hand normal of the cell's nodes) and ``traction`` ``{"on", "q": [3]}`` (force per area)
``refused``  steps that are no linear static ones: ``{"name", "reason"}``
"""

from __future__ import annotations

import zlib
from collections import defaultdict
from typing import TYPE_CHECKING, Iterable

import numpy as np

from ada.config import logger

if TYPE_CHECKING:
    from ada.api.spatial import Assembly, Part
    from ada.fem import Load

    from .write_eccentricity import EccentricMesh
    from .write_masses import Discretes
    from .write_skins import Skins


def ranges(numbers: Iterable[int]) -> str:
    """``[4, 1, 2, 3, 9]`` -> ``"1-4,9"``; each number once."""
    values = np.unique(np.fromiter(numbers, dtype=np.int64))
    if not len(values):
        return ""
    cuts = np.flatnonzero(np.diff(values) != 1) + 1
    firsts, lasts = values[np.r_[0, cuts]], values[np.r_[cuts - 1, len(values) - 1]]
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in zip(firsts.tolist(), lasts.tolist()))


def cell_checksum(nodes: np.ndarray) -> int:
    """Of the node ids (from 1) of one MED type's cells, ``(cells, nodes per cell)``."""
    return zlib.crc32(np.ascontiguousarray(nodes, dtype="<i8").tobytes())


def _ids(fem_set) -> list[int]:
    ids = getattr(fem_set, "_member_ids", None)
    return [int(i) for i in ids] if ids is not None else [int(m.id) for m in fem_set.members]


class _Cells:
    """Where each element is in the MED file."""

    def __init__(self, part: Part, extra: list, ecc: EccentricMesh | None) -> None:
        from ..common import ada_to_med_type
        from .write_med import cell_node_ids, element_groups

        self.at: dict[int, tuple[str, int]] = {}
        self.table: dict[str, list[int]] = {}
        for el_type, elements in element_groups(part, extra):
            med_type = ada_to_med_type(el_type)
            nodes = []
            for row, el in enumerate(elements):
                self.at[int(el.id)] = (med_type, row)
                ids = cell_node_ids(el)
                nodes.append(ids if ecc is None else ecc.element_nodes(int(el.id), ids))
            self.table[med_type] = [len(nodes), cell_checksum(np.array(nodes, dtype=np.int64))]

    def on(self, element_ids: Iterable[int]) -> list[list[str]]:
        rows = defaultdict(list)
        for i in element_ids:
            med_type, row = self.at[i]
            rows[med_type].append(row)
        return [[med_type, ranges(rows[med_type])] for med_type in sorted(rows)]


# ------------------------------------------------------------------------------------------------------- the masses
def _section_mass(part: Part, cells: _Cells, left_out: list) -> list[dict]:
    from .write_fibres import fibre_beams

    fibred = {id(fs) for fs in fibre_beams(part)}
    sections = part.fem.sections
    sized = [(fs, fs.thickness) for fs in sections.shells]
    sized += [(fs, None if id(fs) in fibred else fs.area) for fs in sections.lines]
    sized += [(fs, 1.0) for fs in sections.solids]
    out = []
    for fs, size in sized:
        rho = getattr(getattr(fs.material, "model", None), "rho", None)
        members = _ids(fs.elset)
        if rho is None or size is None:
            left_out.append(
                {
                    "kind": "element mass",
                    "count": len(members),
                    "why": "a section of fibres" if rho is not None else "a material without a density",
                    "mass_only": True,
                }
            )
            continue
        out.append({"on": cells.on(members), "per": float(rho) * float(size)})
    return out


def _discretes(part: Part, cells: _Cells, left_out: list) -> tuple[list[dict], list[dict]]:
    """``(point masses, added masses)`` of the discretes the deck has (:func:`.write_masses.point_masses`)."""
    from ada.fem.shapes.definitions import MassTypes, SpringTypes

    from .write_masses import point_masses
    from .write_med import _mass_or_spring_attach_id

    points, added, to_ground = [], [], 0
    for discrete in point_masses(part):
        obj = discrete.obj
        if obj.type == SpringTypes.SPRING1:
            to_ground += 1
        elif obj.type == MassTypes.MASS:
            value = obj.mass
            xyz = [float(v) for v in value] if isinstance(value, (list, tuple)) else [float(value)] * 3
            for el in obj.elset.members:
                points.append({"nodes": str(_mass_or_spring_attach_id(el)), "mass": xyz})
        elif obj.type == MassTypes.NONSTRUCTURAL:
            raw = obj._mass
            value = float(raw[0] if isinstance(raw, (list, tuple)) else raw)
            if discrete.mass_rep:
                total = str(obj.units or "TOTAL").strip().upper() == "TOTAL"
                added.append({"on": cells.on(_ids(obj.fem_set)), "total" if total else "per": value})
            else:
                nodes = _ids(obj.fem_set)
                points.append({"nodes": ranges(nodes), "mass": [value / len(nodes)] * 3})
    if to_ground:
        left_out.append(
            {
                "kind": "spring to ground",
                "count": to_ground,
                "why": "what it holds the model with is not in the result",
            }
        )
    return points, added


# -------------------------------------------------------------------------------------------------------- the loads
class _Case:
    def __init__(self, part: Part, cells: _Cells, skins: Skins) -> None:
        self.part, self.cells, self.skins = part, cells, skins
        self.acceleration: np.ndarray | None = None
        self.parts: dict[str, list[dict]] = {"nodal": [], "line": [], "pressure": [], "traction": []}
        self.left_out: list[dict] = []

    def add(self, load: Load) -> None:
        types = load.TYPES
        {
            types.GRAVITY: self._gravity,
            types.ACC: self._gravity,
            types.FORCE: self._point,
            types.LINE: self._line,
            types.PRESSURE: self._pressure,
            types.TRACTION: self._traction,
        }.get(load.type, self._other)(load)

    def _other(self, load: Load) -> None:
        self.left_out.append({"kind": f"{load.type} load", "count": 1, "why": "not a kind of load the file has"})

    def _gravity(self, load: Load) -> None:
        from ada.fem.loads import acceleration_vector

        if load.fem_set is not None and not set(self.cells.at) <= set(_ids(load.fem_set)):
            self.left_out.append(
                {"kind": f"{load.type} load", "count": 1, "why": "an acceleration of a part of the model only"}
            )
            return
        vector = np.asarray(acceleration_vector(load), dtype=float)
        self.acceleration = vector if self.acceleration is None else self.acceleration + vector

    def _nodal(self, nodes: Iterable[int], force) -> None:
        self.parts["nodal"].append({"nodes": ranges(nodes), "force": [float(f or 0.0) for f in force]})

    def _point(self, load: Load) -> None:
        self._nodal(_ids(load.fem_set), load.forces_global)

    def _line(self, load: Load) -> None:
        from .write_loads import _line_load_groups

        elsets, nsets = _line_load_groups(load)
        for _, elements, q in elsets:
            self.parts["line"].append({"on": self.cells.on(int(el.id) for el in elements), "q": [float(x) for x in q]})
        for _, nodes, force in nsets:
            self._nodal((int(n.id) for n in nodes), force)

    def _faces(self, load: Load) -> list[tuple[list[int], str]]:
        """The cells a surface load is written on and the side each is loaded from, ``"skin"`` for the face cells made
        for it. In one charge a cell's later item replaces its earlier one."""
        from ada.fem.surfaces import pressure_elsets

        region = load.surface if getattr(load, "surface", None) is not None else load.fem_set
        skin = self.skins.group(load)
        items = [
            (_ids(fem_set), side)
            for fem_set, side in pressure_elsets(region)
            if skin is None or not self.skins.covers(load, fem_set, side)
        ]
        out, seen = [], set()
        for ids, side in reversed(items):
            out.append(([i for i in ids if i not in seen], side))
            seen.update(ids)
        if skin is not None:
            out.append((_ids(skin), "skin"))
        return [(ids, side) for ids, side in out if ids]

    def _pressure(self, load: Load) -> None:
        from .write_loads import _pressure_sign, nettable_pressure, pressure_rows

        # PRES pushes against a cell's normal, on a shell and on a face cell alike (write_loads.PRESSURE_SIGN).
        if nettable_pressure(load):  # overlapping sets are written as their sum
            rows = [(_ids(fem_set), -float(pres), None) for _, fem_set, pres in pressure_rows(load)]
        else:
            gradient = getattr(load, "gradient", None)
            rows = []
            for ids, side in self._faces(load):
                sign = -1.0 if side == "skin" else -_pressure_sign(side)
                slope = None if gradient is None else [sign * float(g) for g in gradient]
                rows.append((ids, sign * float(load.magnitude), slope))
        for ids, value, slope in rows:
            entry = {"on": self.cells.on(ids), "c": value}
            if slope is not None:
                entry["gradient"] = slope
            self.parts["pressure"].append(entry)

    def _traction(self, load: Load) -> None:
        for ids, _ in self._faces(load):
            self.parts["traction"].append({"on": self.cells.on(ids), "q": [float(v) for v in load.traction]})

    def payload(self) -> dict:
        out = {key: entries for key, entries in self.parts.items() if entries}
        out["acceleration"] = None if self.acceleration is None else [float(a) for a in self.acceleration]
        if self.left_out:
            out["left_out"] = self.left_out
        return out


def _held(bcs) -> str:
    nodes: list[int] = []
    for bc in bcs:
        if getattr(bc, "dofs", None):
            nodes += _ids(bc.fem_set)
    return ranges(nodes)


def _set_nodes(ref) -> list[int]:
    """The nodes of a constraint's side: a node, a node or element set, or a surface."""
    from ada.fem.surfaces import Surface, surface_nodes

    if ref is None:
        return []
    if isinstance(ref, Surface):
        return [int(n.id) for n in surface_nodes(ref)]
    members = getattr(ref, "members", None)
    if members is None:
        return [int(ref.id)]
    return [int(n.id) for m in members for n in (getattr(m, "nodes", None) or [m])]


def _ties(part: Part) -> list[str]:
    from .write_constraints import get_couplings, get_links

    out = []
    for con in [*get_couplings(part), *get_links(part)]:
        nodes = _set_nodes(con.m_set) + _set_nodes(con.s_set)
        for ref, _, _ in getattr(con, "equation_terms", None) or ():
            nodes += _set_nodes(ref)
        out.append(ranges(nodes))
    return out


def _step_cases(steps, part: Part, cells: _Cells, skins: Skins) -> tuple[list[dict], list[dict]]:
    from ada.fem.exceptions.model_definition import UnsupportedLoadType
    from ada.fem.formats.carried_loads import general_step_loads

    from .steps.static import solved_nonlinearly
    from .steps.static_lin import step_cases
    from .write_constraints import step_charges
    from .write_loads import STAGE
    from .write_steps import result_names
    from .write_temperature import mechanical

    cases, refused = [], []
    applied = general_step_loads(steps, STAGE)
    for step, result in zip(steps, result_names(steps)):
        if step.type != step.TYPES.STATIC:
            refused.append({"name": step.name, "reason": f'a step of type "{step.type}"'})
            continue
        loads = applied.get(id(step)) or []
        if solved_nonlinearly(step, part, loads):
            refused.append({"name": step.name, "reason": "a nonlinear static step: its results are increments"})
            continue
        try:
            bcs = step_charges(part, step).bcs
            held = _held(bcs)
            of_step = []
            for order, (name, case_loads) in enumerate(step_cases(step, loads, bcs), start=1):
                case = _Case(part, cells, skins)
                for load in mechanical(case_loads):
                    case.add(load)
                of_step.append({"result": result, "order": order, "name": name, "held": held, **case.payload()})
        except UnsupportedLoadType as why:  # refused, by name, where the deck is written
            refused.append({"name": step.name, "reason": str(why)})
            continue
        cases += of_step
    return cases, refused


def statics_payload(
    assembly: Assembly, part: Part, skins: Skins, discretes: Discretes, ecc: EccentricMesh | None = None
) -> dict:
    """The ``statics`` block (see the module) of the deck being written, with the cells its MED file has.

    Returns ``{"not_covered": reason}`` when it cannot be made: it is an extra beside the deck, and no reason to
    write none."""
    from ada.fem.formats import conversion_report

    from .write_masses import deck as discretes_deck
    from .write_skins import deck as skins_deck
    from .write_steps import all_steps

    try:
        # The writers report what they leave out; here they are only asked.
        with conversion_report.collect(), skins_deck(skins), discretes_deck(discretes):
            cells = _Cells(part, skins.elements + discretes.elements, ecc)
            left_out: list[dict] = []
            points, added = _discretes(part, cells, left_out)
            cases, refused = _step_cases(all_steps(assembly), part, cells, skins)
            own = [el.id for el in skins.elements + discretes.elements]
            own += [el.id for el in [*part.fem.elements.masses, *part.fem.springs.values()] if el.id in cells.at]
            return {
                "cells": cells.table,
                "mass": _section_mass(part, cells, left_out),
                "no_mass": cells.on(own),
                "added": added,
                "points": points,
                "ties": _ties(part),
                "offsets": {} if ecc is None else {str(a): int(r) for a, r in ecc.ref_of.items()},
                "left_out": left_out,
                "cases": cases,
                "refused": refused,
            }
    except Exception as why:  # noqa: BLE001 - see above: whatever stops this must not stop the deck
        logger.warning("code_aster writer: no loads and masses in the sidecar: %s", why, exc_info=True)
        return {"not_covered": f"the writer could not describe them: {type(why).__name__}: {why}"}


__all__ = ["cell_checksum", "ranges", "statics_payload"]
