"""A Sesam SIN's input concepts -- supports, point masses and load scenarios -- as the viewer's ``fem_concepts``.

A SIN keeps the deck it was solved from next to the results, so the Simulation > Model tab can be filled from the
result file alone. :func:`read_fem_concepts` turns the records of one superelement into the dict
:class:`ada.extension.fem_concepts_schema.FemConcepts` describes (the bake drops it into
``fea.manifest.json.fem_concepts``). Only the records it needs are read -- no model is built -- so it costs about
what reading those record types does, not what a model build does.

The reader is the inverse of the Sesam writer (``sesam/write``); each record's layout is the writer's, and a record
that is not exactly one the writer emits, or the real-file variants checked below, is counted and left out rather
than guessed at. Words are the record's data words (``NFIELD`` stripped), as ``SinFile.iter_records`` yields them.

``BNBCD    NODENO NDOF FIX1..FIXndof`` (``write_bcs.bnbcd_str``): FIX 1 fixed, 2 prescribed (its value is a
    ``BNDISPL``, not read here: the glyph marks the dof), 3 dependent and 4 retained are not supports and are not
    drawn.
``BNMASS   NODENO NDOF M1..Mndof`` (``write_masses.mass_str``): the nodal mass. The glyph's mass is the mean of the
    translational components.
``BNLOAD   LLC LOTYP COMPLX 0 / NODENO NDOF F1..Fndof`` (``write_loads.load_force``): a nodal force and, with 6
    dofs, a moment, in global axes. LOTYP 0 as the writer writes it, 1 as GeniE does; COMPLX 1 (a phase) is left out.
``BGRAV    LLC 0 0 0 / AX AY AZ`` (``write_loads.load_gravity``): the acceleration field, one per case.
``BELLO2   LLC LOTYP COMPLX LAYER / ELNO NDOF INTNO LINE / SIDE R1..Rndof`` (``write_loads.load_line``): a line
    load, the global components at each node of the loaded line. ``LINE >= 1`` is the writer's shell edge (corner
    ``LINE`` to the next, two nodes, NDOF 6); ``LINE = 0`` is the whole beam, one component triple per element node
    (measured on a GeniE-made deck, BTSS: NDOF 9, nodes end / middle / end).
``BEUSLO   LLC LOTYP COMPLX LAYER / ELNO NDOF INTNO SIDE / R1..Rndof`` (``write_loads.load_pressure``,
    ``read.read_loads``): LOTYP 1, one intensity per element node, positive along the element's *positive normal*
    (the right-hand rule on its node order) whatever SIDE is (``structural.read_shell_pressures``). The glyph's
    direction is the way the load pushes -- the normal, flipped for a negative intensity -- and its magnitude the
    mean intensity's size.

Coordinates are ``GCOORD``'s, which is where the viewer draws this deck's mesh (``Sif2Mesh`` keeps them as they
are). Nodes and elements are the INTERNAL numbers every record refers to; names show the external ones.

Load combinations are superposed here, as the viewer cannot: a combination's loads are summed per node, element and
edge over its terms, so a combination is one glyph per loaded place, not one per term.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ada.config import logger

#: ELTYP -> (corner slots in GELMNT1 order, node count). The corners of SCQS (28) are every other slot (Sesam
#: interleaves its mid-side nodes, see ``sesam.node_order``); the others have their corners first.
_SHELLS: dict[int, tuple[tuple[int, ...], int]] = {
    24: ((0, 1, 2, 3), 4),
    25: ((0, 1, 2), 3),
    26: ((0, 1, 2), 6),
    28: ((0, 2, 4, 6), 8),
}
#: Beam elements and their node counts (BEAS, BEAS, BTSS: end, middle, end).
_BEAMS: dict[int, int] = {2: 2, 15: 2, 23: 3}

_FIXED, _PRESCRIBED = 1, 2
_ROUND = 5  # decimals kept in positions: coordinates are float32, and the digits past this are noise


def _r(value: float) -> float:
    return round(float(value), _ROUND) + 0.0


def _vec(values) -> list[float]:
    return [_r(v) for v in values]


def _unit(v: np.ndarray) -> tuple[list[float] | None, float]:
    n = float(np.linalg.norm(v))
    if n == 0.0 or not math.isfinite(n):
        return None, 0.0
    return [_r(c) for c in v / n], n


# --------------------------------------------------------------------------------------------- model lookups
class _Model:
    """The coordinates and element connectivity the load records are placed with, read once and only as needed."""

    def __init__(self, sin) -> None:
        self.sin = sin
        self._ids: np.ndarray | None = None
        self._xyz: np.ndarray | None = None
        self._external_nodes: dict[int, int] | None = None
        self.elements: dict[int, tuple[int, int, tuple[int, ...]]] = {}  # internal -> (external, eltyp, nodes)

    def _load_nodes(self) -> None:
        if self._ids is not None:
            return
        rows = self.sin.gather_records("GCOORD") if "GCOORD" in self.sin.type_blocks else None
        if rows is not None and len(rows):
            ids, xyz = rows[:, 1].astype(np.int64), rows[:, 2:5].astype(float)
        else:
            data = [r[:4] for r in self.sin.iter_records("GCOORD")] if "GCOORD" in self.sin.type_blocks else []
            arr = np.asarray(data, dtype=float).reshape(-1, 4)
            ids, xyz = arr[:, 0].astype(np.int64), arr[:, 1:4]
        order = np.argsort(ids, kind="stable")
        self._ids, self._xyz = ids[order], xyz[order]

    def points(self, nodes) -> np.ndarray | None:
        """``(n, 3)`` coordinates of internal node numbers, or ``None`` if any is not in the deck."""
        self._load_nodes()
        want = np.asarray(nodes, dtype=np.int64)
        if self._ids is None or not len(self._ids):
            return None
        at = np.clip(np.searchsorted(self._ids, want), 0, len(self._ids) - 1)
        if not np.all(self._ids[at] == want):
            return None
        return self._xyz[at]

    def external_node(self, node: int) -> int:
        if self._external_nodes is None:
            self._external_nodes = {}
            if "GNODE" in self.sin.type_blocks:
                for r in self.sin.iter_records("GNODE"):
                    if len(r) >= 2:
                        self._external_nodes[int(r[1])] = int(r[0])
        return self._external_nodes.get(int(node), int(node))

    def load_elements(self, wanted: set[int]) -> None:
        """Read the connectivity of the internal element numbers ``wanted``."""
        if not wanted or "GELMNT1" not in self.sin.type_blocks:
            return
        got = self.sin.gather_ragged_records("GELMNT1")
        if got is None:
            return
        n_data, words = got
        offsets = np.cumsum(n_data) - n_data
        usable = n_data >= 5
        elno = np.zeros(len(n_data), dtype=np.int64)
        elno[usable] = words[offsets[usable] + 1].astype(np.int64)
        hit = np.nonzero(usable & np.isin(elno, np.fromiter(wanted, dtype=np.int64)))[0]
        for i in hit:
            o = int(offsets[i])
            eltyp = int(round(float(words[o + 2])))
            count = _SHELLS.get(eltyp, (None, _BEAMS.get(eltyp, 0)))[1]
            if not count or int(n_data[i]) < 4 + count:
                continue
            nodes = tuple(int(round(float(w))) for w in words[o + 4 : o + 4 + count])
            self.elements[int(elno[i])] = (int(round(float(words[o]))), eltyp, nodes)


# ------------------------------------------------------------------------------------------------ the loads
@dataclass
class _CaseLoads:
    """One load case, in a form that superposes: sums per place."""

    points: dict[int, np.ndarray] = field(default_factory=dict)  # node -> [fx, fy, fz, mx, my, mz]
    accel: np.ndarray | None = None
    lines: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)  # (elem, line) -> q1, q2
    pressures: dict[int, float] = field(default_factory=dict)  # element -> intensity along its positive normal


def _case_names(sin) -> dict[int, str]:
    """``{LLC: name}`` from TDLOAD; the first LLC of a name keeps it, a later one is ``<name>_<LLC>`` (the deck
    reader's rule, ``read.read_loads.load_case_names``)."""
    names: dict[int, str] = {}
    if "TDLOAD" in sin.type_blocks:
        for prefix, text in sin.iter_text_records("TDLOAD"):
            name = str(text).strip() if text else ""
            if prefix and name:
                names[int(round(prefix[0]))] = name
    taken: set[str] = set()
    for llc in sorted(names):
        if names[llc] in taken:
            names[llc] = f"{names[llc]}_{llc}"
        taken.add(names[llc])
    return names


def _keyed(sin, name: str):
    """The records of ``name`` including the ones a two-dimensional table chains behind a slot."""
    if name not in sin.type_blocks:
        return ()
    keyed = getattr(sin, "iter_keyed_records", None)
    return keyed(name, (0, 4)) if keyed is not None else sin.iter_records(name)


def _read_loads(sin, model: _Model) -> tuple[dict[int, _CaseLoads], dict[str, int]]:
    """Every load case's loads, and ``{what: count}`` of the records left out."""
    cases: dict[int, _CaseLoads] = {}
    skipped: dict[str, int] = {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    def case(llc: int) -> _CaseLoads:
        return cases.setdefault(llc, _CaseLoads())

    for rec in _keyed(sin, "BNLOAD"):
        if len(rec) < 6:
            continue
        llc, lotyp, complx, node, ndof = int(rec[0]), int(rec[1]), int(rec[2]), int(rec[4]), int(rec[5])
        if lotyp not in (0, 1) or complx != 0 or ndof not in (3, 6) or len(rec) < 6 + ndof:
            skip("BNLOAD (not a real nodal force)")
            continue
        vec = np.zeros(6)
        vec[:ndof] = [float(x) for x in rec[6 : 6 + ndof]]
        cur = case(llc).points.get(node)
        case(llc).points[node] = vec if cur is None else cur + vec

    for rec in sin.iter_records("BGRAV") if "BGRAV" in sin.type_blocks else ():
        if len(rec) < 7:
            continue
        acc = np.array([float(x) for x in rec[4:7]])
        c = case(int(rec[0]))
        c.accel = acc if c.accel is None else c.accel + acc

    line_recs = [r for r in _keyed(sin, "BELLO2") if len(r) >= 10]
    shell_recs = [r for r in _keyed(sin, "BEUSLO") if len(r) >= 9]
    model.load_elements({int(r[4]) for r in line_recs} | {int(r[4]) for r in shell_recs})

    for rec in line_recs:
        llc, lotyp, complx, elno, ndof, line = (
            int(rec[0]),
            int(rec[1]),
            int(rec[2]),
            int(rec[4]),
            int(rec[5]),
            int(rec[7]),
        )
        el = model.elements.get(elno)
        if lotyp != 1 or complx != 0 or el is None or ndof % 3 or len(rec) < 9 + ndof:
            skip("BELLO2 (not a real line load on a known element)")
            continue
        _, eltyp, _ = el
        q = np.asarray([float(x) for x in rec[9 : 9 + ndof]]).reshape(-1, 3)
        if line == 0 and eltyp in _BEAMS and len(q) == _BEAMS[eltyp]:
            first, last = q[0], q[-1]
        elif line >= 1 and eltyp in (24, 25) and len(q) == 2 and line <= _SHELLS[eltyp][1]:
            first, last = q[0], q[1]
        else:
            skip("BELLO2 (a layout other than a beam's or a linear shell edge's)")
            continue
        key = (elno, line)
        table = case(llc).lines
        table[key] = (first, last) if key not in table else (table[key][0] + first, table[key][1] + last)

    for rec in shell_recs:
        llc, lotyp, complx, layer, elno = int(rec[0]), int(rec[1]), int(rec[2]), int(rec[3]), int(rec[4])
        ndof = int(rec[5])
        el = model.elements.get(elno)
        if lotyp != 1 or complx != 0 or layer != 0 or el is None or el[1] not in _SHELLS:
            skip("BEUSLO (not a real surface pressure on a known shell)")
            continue
        values = [float(x) for x in rec[8 : 8 + ndof]]
        if ndof != len(el[2]) or len(values) != ndof:
            skip("BEUSLO (intensities do not match the element's nodes)")
            continue
        table = case(llc).pressures
        table[elno] = table.get(elno, 0.0) + float(np.mean(values))
    return cases, skipped


# ------------------------------------------------------------------------------------------------ the glyphs
def _polygon(model: _Model, elno: int) -> tuple[list[list[float]], np.ndarray] | None:
    """The element's corner polygon and its positive unit normal (Newell, on the node order)."""
    external, eltyp, nodes = model.elements[elno]
    corners, _ = _SHELLS[eltyp]
    pts = model.points([nodes[i] for i in corners])
    if pts is None:
        return None
    normal = np.zeros(3)
    for a, b in zip(pts, np.roll(pts, -1, axis=0)):
        normal += np.cross(a, b)
    n = float(np.linalg.norm(normal))
    if n == 0.0:
        return None
    return [_vec(p) for p in pts], normal / n


def _glyphs(model: _Model, terms: list[tuple[int, float]], cases: dict[int, _CaseLoads]) -> list[dict]:
    """The load glyphs of a scenario: ``terms`` (load case, factor) superposed place by place."""
    points: dict[int, np.ndarray] = {}
    accel: np.ndarray | None = None
    lines: dict[tuple[int, int], list[np.ndarray]] = {}
    pressures: dict[int, float] = {}
    for llc, factor in terms:
        loads = cases.get(llc)
        if loads is None:
            continue
        for node, vec in loads.points.items():
            points[node] = points.get(node, 0.0) + factor * vec
        if loads.accel is not None:
            accel = factor * loads.accel if accel is None else accel + factor * loads.accel
        for key, (q1, q2) in loads.lines.items():
            cur = lines.get(key)
            lines[key] = [factor * q1, factor * q2] if cur is None else [cur[0] + factor * q1, cur[1] + factor * q2]
        for elno, p in loads.pressures.items():
            pressures[elno] = pressures.get(elno, 0.0) + factor * p

    out: list[dict] = []
    if points:
        nodes = sorted(points)
        xyz = model.points(nodes)
        for node, p in zip(nodes, xyz if xyz is not None else ()):
            vec = points[node]
            direction, mag = _unit(vec[:3])
            moment = _vec(vec[3:]) if np.any(vec[3:]) else None
            if direction is None and moment is None:
                continue
            glyph: dict[str, Any] = {
                "name": f"node {model.external_node(node)}",
                "type": "point",
                "position": _vec(p),
                "magnitude": _r(mag),
            }
            if direction is not None:
                glyph["direction"] = direction
            if moment is not None:
                glyph["moment"] = moment
            out.append(glyph)
    if accel is not None:
        direction, mag = _unit(accel)
        if direction is not None:
            out.append({"name": "acceleration", "type": "accel", "direction": direction, "magnitude": _r(mag)})
    for (elno, line), (q1, q2) in sorted(lines.items()):
        _, eltyp, nodes = model.elements[elno]
        ends = (nodes[0], nodes[-1]) if line == 0 else (nodes[line - 1], nodes[line % _SHELLS[eltyp][1]])
        xyz = model.points(ends)
        if xyz is None:
            continue
        direction, mag = _unit(q1)
        if direction is None:
            # Nothing at the start (a load rising from zero): the end gives the direction, as the concept builder does.
            direction, end_mag = _unit(q2)
            if direction is None:
                continue
        else:
            end_mag = float(np.dot(q2, direction))
        glyph = {
            "name": f"element {model.elements[elno][0]}",
            "type": "line",
            "position": _vec(xyz[0]),
            "end_position": _vec(xyz[1]),
            "direction": direction,
            "magnitude": _r(mag),
        }
        if abs(end_mag - mag) > 1e-9 * max(1.0, mag):
            glyph["end_magnitude"] = _r(end_mag)
        out.append(glyph)
    for elno, p in sorted(pressures.items()):
        if p == 0.0:
            continue
        poly = _polygon(model, elno)
        if poly is None:
            continue
        pts, normal = poly
        out.append(
            {
                "name": f"element {model.elements[elno][0]}",
                "type": "surface",
                "points": pts,
                # the way it pushes: the positive normal for a positive intensity
                "direction": _vec(normal if p > 0 else -normal),
                "magnitude": _r(abs(p)),
            }
        )
    return out


# ---------------------------------------------------------------------------------------- supports and masses
def _read_bcs(sin, model: _Model) -> list[dict]:
    """BNBCD grouped by (kind, held dofs): one glyph per group with every node of it."""
    groups: dict[tuple[str, tuple[int, ...]], list[int]] = {}
    if "BNBCD" in sin.type_blocks:
        for rec in sin.iter_records("BNBCD"):
            # A stale pointer can land a record of another type here (``export_fem._consistent_records``).
            if len(rec) < 3 or len(rec) != 2 + int(rec[1]) or not 1 <= int(rec[1]) <= 6:
                continue
            codes = [int(round(float(c))) for c in rec[2:]]
            for kind, code in (("fixed", _FIXED), ("prescribed", _PRESCRIBED)):
                dofs = tuple(i + 1 for i, c in enumerate(codes) if c == code)
                if dofs:
                    groups.setdefault((kind, dofs), []).append(int(rec[0]))
    out = []
    for (kind, dofs), nodes in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        xyz = model.points(nodes)
        if xyz is None:
            keep = [n for n in nodes if model.points([n]) is not None]
            xyz = model.points(keep) if keep else None
        if xyz is None:
            continue
        out.append(
            {
                "name": f"{kind} {''.join(str(d) for d in dofs)}",
                "positions": [_vec(p) for p in xyz],
                "dofs": list(dofs),
                "bc_type": kind,
            }
        )
    return out


def _read_masses(sin, model: _Model) -> list[dict]:
    out = []
    if "BNMASS" not in sin.type_blocks:
        return out
    for rec in sin.iter_records("BNMASS"):
        if len(rec) < 3 or int(rec[1]) < 3 or len(rec) < 2 + int(rec[1]):
            continue
        node = int(rec[0])
        translational = [float(x) for x in rec[2:5]]
        mass = float(np.mean(translational))
        xyz = model.points([node])
        if mass <= 0.0 or xyz is None:
            continue
        out.append({"name": f"node {model.external_node(node)}", "position": _vec(xyz[0]), "mass": _r(mass)})
    return out


# ------------------------------------------------------------------------------------------------ the scenarios
def _combination_terms(sin, cases: dict[int, _CaseLoads]) -> dict[int, list[tuple[int, float]]]:
    """``{result case: [(load case, factor)]}`` of the real combinations: RDRESCMB's terms over result cases taken
    to load cases through RBLODCMB. A combination with a phase, a complex term or a basic case that is no single
    load case is left out."""
    from ada.fem.formats.sesam.results.read_sin import read_result_combination_terms
    from ada.fem.formats.sesam.results.structural import read_load_case_map

    try:
        recipes = read_result_combination_terms(sin)
    except Exception:  # a deck whose recipes cannot be read has no combinations to draw
        return {}
    if not recipes:
        return {}
    load_of, _ = read_load_case_map(sin)
    out: dict[int, list[tuple[int, float]]] = {}
    for ires, recipe in sorted(recipes.items()):
        if recipe.complex or any(phase != 0.0 for _, _, phase in recipe.terms):
            continue
        terms = [(load_of.get(int(basic)), float(factor)) for basic, factor, _ in recipe.terms]
        if any(llc is None for llc, _ in terms):
            continue
        terms = [(llc, f) for llc, f in terms if llc in cases]  # a term with no loads adds nothing
        if terms:
            out[int(ires)] = terms
    return out


def _result_case_names(sin) -> dict[int, str]:
    from ada.fem.formats.sesam.results.case_names import result_case_names

    return result_case_names(sin) or {}


#: A combination is dropped once the combinations before it hold this many glyphs between them: each is a full
#: copy of every place it loads, and a deck of a hundred combinations over a pressure case would otherwise write
#: hundreds of thousands of surface outlines into the manifest.
MAX_COMBINATION_GLYPHS = 10_000


def read_fem_concepts(
    sin, *, combinations: bool = True, max_combination_glyphs: int = MAX_COMBINATION_GLYPHS
) -> dict | None:
    """``fem_concepts`` of the superelement ``sin`` has active, or ``None`` when it holds none of them.

    ``combinations``: also one scenario per real load combination (RDRESCMB), loads superposed; ``max_combination_glyphs``
    bounds the glyphs those add (see :data:`MAX_COMBINATION_GLYPHS`).
    """
    model = _Model(sin)
    bcs = _read_bcs(sin, model)
    masses = _read_masses(sin, model)
    cases, skipped = _read_loads(sin, model)
    names = _case_names(sin)

    scenarios: list[dict] = []
    for llc in sorted(cases):
        glyphs = _glyphs(model, [(llc, 1.0)], cases)
        if glyphs:
            scenarios.append({"name": names.get(llc) or f"LC{llc}", "kind": "case", "loads": glyphs})

    n_combinations = n_dropped = 0
    if combinations and cases:
        budget = max_combination_glyphs
        result_names = _result_case_names(sin)
        taken = {s["name"] for s in scenarios}
        for ires, terms in _combination_terms(sin, cases).items():
            if budget <= 0:
                n_dropped += 1
                continue
            glyphs = _glyphs(model, terms, cases)
            if not glyphs:
                continue
            budget -= len(glyphs)
            name = result_names.get(ires) or f"RC{ires}"
            if name in taken:
                name = f"{name}_{ires}"
            taken.add(name)
            scenarios.append({"name": name, "kind": "combination", "loads": glyphs})
            n_combinations += 1

    for why, n in sorted(skipped.items()):
        logger.info("SIN fem_concepts: %d record(s) left out: %s", n, why)
    if n_dropped:
        logger.info(
            "SIN fem_concepts: %d load combination(s) left out (glyph budget %d)", n_dropped, max_combination_glyphs
        )

    concepts: dict[str, Any] = {}
    if masses:
        concepts["masses"] = masses
    if bcs:
        concepts["bcs"] = bcs
    if scenarios:
        concepts["scenarios"] = scenarios
    return concepts or None


__all__ = ["MAX_COMBINATION_GLYPHS", "read_fem_concepts"]
