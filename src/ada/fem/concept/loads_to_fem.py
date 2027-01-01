"""Concept loads -> FE load cases of one static step on a meshed FEM.

Until this existed a part's concept loads (``Part.concept_fem.loads``, which the GeniE XML reader fills) reached no
FE model: meshing made no FE load of them and no step, the Sesam deck written from a GeniE model carried no load
record, and nothing said so. Each kind now becomes what GeniE meshes it into -- its own ``T1.FEM`` of the loads
fixture (``files/fem_files/sesam/genie_loads_all_kinds.xml`` and ``..._T1.FEM``) is the oracle, compared case by
case in ``tests/core/fem/test_concept_loads_to_fem.py``:

* a concept load case -> an FE :class:`~ada.fem.LoadCase` of the same name in one static step
  (:data:`CONCEPT_STEP_NAME`), in GeniE's order and carrying its number (``fem_loadcase_number``), which the Sesam
  writer writes it under when the numbers are distinct. The Sesam writer writes each as a TDLOAD,
  the Abaqus writer as a ``*Load Case`` of a linear perturbation step. A prescribed displacement stays with its
  support (:mod:`.to_fem`), which names its load case.
* :class:`LoadConceptPoint` -> a point force and moment on the mesh node at its position (GeniE: BNLOAD). Meshing
  makes that node (``embed_points``); GeniE instead wrote a point off its mesh nodes as a BELOAD1 LOTYP 2 over 5 mm.
* :class:`LoadConceptLine` -> a :class:`~ada.fem.LoadLine` on the beam elements under it, each a segment with the
  intensity at the start and end of its loaded stretch and the unloaded lengths L1, L2 at its ends (GeniE: BELOAD1
  per element, end values exactly linear, L1 = 0.3 and L2 = 0.1 on the end elements of a 1.3..2.9 m load). With no
  beam under it, on the shell element edges under it (GeniE: BELLO2). A line along a beam is the beam's, as GeniE
  resolves it.
* :class:`LoadConceptSurface` on a plate -> a :class:`~ada.fem.LoadPressure` on the plate's shell elements, each on
  the face that is the named side of the *plate*: ``front`` is the face on the plate's normal and a positive
  pressure pushes into it (GeniE: 1000 Pa front on a +z plate gave Fz = -4000 on 4 m2). An element wound against
  the plate's normal takes it on its own negative face.
* a varying pressure (``LoadConceptSurface.pressure_gradient``) -> the same, with the linear field carried in global
  axes on the :class:`~ada.fem.LoadPressure` (``gradient``); GeniE wrote its value at every element node.
* :class:`LoadConceptSurface` over a polygon (no plate) -> a :class:`~ada.fem.LoadPressure` on the shell elements in
  the polygon's plane, each with the pressure times the fraction of its area the polygon covers (GeniE: BEUSLO of
  500 Pa on the eight elements a 1000 Pa rectangle half-covers), along the polygon's own normal.
* :class:`LoadConceptAccelerationField` with self-weight -> a gravity load of that acceleration (GeniE: BGRAV).
* a :class:`LoadConceptCaseCombination` -> one more FE load case holding each of its cases' loads (and settlements)
  times its factor and the global scale factor: exact for the linear analysis both formats run. A support prescribed
  in several of its cases gets one value per dof, the factored sum. GeniE writes no record for a combination;
  Sestra solves this one as a case of its own.

Whatever does not become an FE load -- a rotational field, an acceleration without self-weight,
a line partly over nothing, a point with no node -- is a named finding in :mod:`ada.fem.formats.conversion_report`
under :data:`STAGE`, as is a part whose concept loads reach a writer without having been converted at all.

Each load is placed by the part it belongs to -- that of the load case it was made in -- as the GeniE XML writer
places it, not by the part of the case that now holds it: a case gathered on the assembly from several placed parts
holds loads in each part's own system.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.api.transforms import to_global_points, to_global_vectors
from ada.fem.concept.to_fem import STAGE, _element_nodes, report

if TYPE_CHECKING:
    from ada import FEM, Assembly, Part
    from ada.fem import Elem, Load
    from ada.fem.concept.loads import (
        LoadConceptCase,
        LoadConceptCaseCombination,
        LoadConceptLine,
        LoadConceptPoint,
        LoadConceptSurface,
    )
    from ada.fem.loads import LineLoadSegment

#: The static step the concept load cases become load cases of.
CONCEPT_STEP_NAME = "concept_loads"

#: ``Step.metadata`` key: ``{part name: [load case names]}`` the step was converted from, by the part that owns each
#: case (whose system its positions are in; :func:`_owner`).
CONVERTED_KEY = "concept_load_cases"

#: ``Step.metadata`` key: ``{part name: [load case names]}`` the step was converted from, by the part that holds each
#: (in whose ``concept_fem.loads`` it is), where that is not its owner: a case moved to another part.
CONVERTED_HELD_KEY = "concept_load_cases_held"


def concept_load_cases(part: Part) -> list[LoadConceptCase]:
    """The load cases of ``part`` and its sub-parts, in GeniE's order (``fem_loadcase_number``, then as read).

    A case held by two of them (one object in both) is listed once."""
    return [lc for _, lc in _held_cases(part)]


def _held_cases(part: Part) -> list[tuple[Part, LoadConceptCase]]:
    """``(holder, case)`` of the load cases of ``part`` and its sub-parts, each case once, in GeniE's order."""
    out, seen = [], set()
    for p in part.get_all_subparts(include_self=True):
        for lc in p.concept_fem.loads.load_cases.values():
            if id(lc) not in seen:
                seen.add(id(lc))
                out.append((p, lc))
    return sorted(out, key=lambda pc: pc[1].fem_loadcase_number)


def concept_load_points(part: Part) -> list[np.ndarray]:
    """The global position of every concept point load of ``part``, for a mesh node there."""
    from ada.fem.concept.loads import LoadConceptPoint

    out = []
    for lc in concept_load_cases(part):
        for ld in lc.loads:
            if isinstance(ld, LoadConceptPoint):
                out.append(to_global_points(_load_owner(ld, lc, part), ld.position))
    return out


def _case_owner(lc) -> Part | None:
    loads = getattr(lc, "parent", None)
    concept = getattr(loads, "parent_fem", None)
    return getattr(concept, "parent_part", None)


def _owner(lc: LoadConceptCase, part: Part) -> Part:
    """The part a load case belongs to (``part`` when it says none): its positions are in that part's local system."""
    return _case_owner(lc) or part


def _load_owner(load, lc: LoadConceptCase, part: Part) -> Part:
    """The part a load belongs to: that of the case it was made in (``load.parent``), which the GeniE XML writer
    places it by, else that of the case ``lc`` holding it. The two differ for a case that gathers loads of several
    parts (one case on the assembly for the loads of each placed sub-structure): placed by ``lc``'s part, every
    point and line load of another part landed off its own structure, by the difference of the two placements."""
    return _case_owner(getattr(load, "parent", None)) or _owner(lc, part)


def add_load_concepts_to_fem(part: Part, fem: FEM, tol: float = 1e-4) -> None:
    """Convert the concept load cases and combinations of ``part`` (and its sub-parts) into FE load cases of one
    static step on ``fem``, which ``part``'s geometry was meshed into. See the module docstring."""
    from ada.fem import LoadCase
    from ada.fem.loads.fe_loads import LOAD_CASE_NUMBER
    from ada.fem.steps import StepImplicitStatic

    held = _held_cases(part)
    cases = [lc for _, lc in held]
    # with the part that owns each: a sub-part's combination is recorded under that part, as its load cases are
    combinations = [
        (p, lcc)
        for p in part.get_all_subparts(include_self=True)
        for lcc in p.concept_fem.loads.load_case_combinations.values()
    ]
    if not cases and not combinations:
        return

    conv = _Converter(fem, tol)
    step = fem.add_step(StepImplicitStatic(CONCEPT_STEP_NAME))
    converted: dict[str, list[str]] = {}
    held_by: dict[str, list[str]] = {}
    fe_loads: dict[int, list[Load]] = {}
    for holder, lc in held:
        owner = _owner(lc, part)
        loads = [fe for load in lc.loads for fe in conv.load(load, lc, _load_owner(load, lc, part))]
        same = step.load_cases.get(lc.name)
        if same is None:
            step.add_loadcase(LoadCase(lc.name, None, loads=loads, metadata={LOAD_CASE_NUMBER: lc.fem_loadcase_number}))
        else:
            # Same-named cases of several parts are one load case, as the GeniE XML writer merges them
            # (LoadConcepts.get_global_load_concepts). A second LoadCase of the name replaced the first in the step,
            # whose loads were then reported as in no load case and not written.
            same.loads.extend(loads)
            step.add_loadcase(same)
            loads = same.loads
            report().note(
                STAGE,
                "LoadConceptCase",
                f"{lc.name} ({holder.name})",
                "load cases of this name in several parts are written as one load case holding the loads of each, "
                "as the GeniE XML writer merges them",
                part=holder.name,
            )
        fe_loads[id(lc)] = loads
        converted.setdefault(owner.name, []).append(lc.name)
        if holder is not owner:
            held_by.setdefault(holder.name, []).append(lc.name)
    # Every case of a merged name refers to its one FE load case, whichever part's case a combination names.
    for _holder, lc in held:
        fe_loads[id(lc)] = step.load_cases[lc.name].loads
    for name, fe_case in step.load_cases.items():
        if not fe_case.loads and not any(conv.settles(lc) for lc in cases if lc.name == name):
            # Sestra V11.3-00 makes no result case of it and says nothing: the user's model, 10 TDLOAD with three
            # empty, gave 7 result cases (FEM load case ids 1, 3, 4, 5, 8, 9, 10).
            report().note(
                STAGE,
                "LoadConceptCase",
                name,
                "a load case with no load in it is written empty; Sestra makes no result case of an empty load case",
            )

    for owner, lcc in combinations:
        loads = conv.combination(lcc, fe_loads)
        if loads is None:
            continue
        step.add_loadcase(LoadCase(lcc.name, None, loads=loads))
        converted.setdefault(owner.name, []).append(lcc.name)
        report().note(
            STAGE,
            "LoadConceptCaseCombination",
            lcc.name,
            "written as a load case of its own holding its cases' loads times their factors, which is the "
            "combination for a linear analysis; GeniE writes no record for a combination",
            factors={t.load_case.name: t.factor * lcc.global_scale_factor for t in lcc.load_cases},
        )
    step.metadata[CONVERTED_KEY] = converted
    if held_by:
        step.metadata[CONVERTED_HELD_KEY] = held_by


def report_unconverted_concept_loads(assembly: Assembly) -> None:
    """Name every concept load case that reaches a writer without having become an FE load case: a part whose FEM
    was not made by ``Part.to_fem_obj`` (or was made before its loads were added) carries none of them.

    A case counts as converted by the part that owns it (:func:`_owner`) or the part that held it when it was
    converted, as a step records them, so a case moved from one part to another (the assembly) after it was made is
    not reported omitted though converted, as it was when only the name of the part now holding it was looked up."""
    converted: set[tuple[str, str]] = set()
    for p in assembly.get_all_parts_in_assembly(include_self=True):
        for step in p.fem.steps:
            metadata = step.metadata or {}
            for key in (CONVERTED_KEY, CONVERTED_HELD_KEY):
                for owner, names in metadata.get(key, {}).items():
                    converted.update((owner, n) for n in names)
    for p in assembly.get_all_parts_in_assembly(include_self=True):
        concept = p.concept_fem.loads
        held = [(name, _owner(lc, p)) for name, lc in concept.load_cases.items()]
        # a combination has no back-reference to its part: it is recorded under the part that holds it
        held += [(name, p) for name in concept.load_case_combinations]
        for name, owner in held:
            if (p.name, name) in converted or (owner.name, name) in converted:
                continue
            details = {"part": p.name, "load_case": name}
            if owner is not p:
                details["owner"] = owner.name
            report().omitted(
                STAGE,
                "LoadConceptCase",
                f"{name} of part {p.name}",
                "a concept load case that no FE step carries -- the part's FEM was not meshed from it by "
                "Part.to_fem_obj -- so none of its loads is written",
                **details,
            )


class _Converter:
    def __init__(self, fem: FEM, tol: float):
        self.fem = fem
        self.tol = tol
        self.nodes = _element_nodes(fem)
        self.coords = np.array([n.p for n in self.nodes], dtype=float).reshape(-1, 3)
        self.names: set[str] = set()

    def _name(self, base: str) -> str:
        name, i = base, 2
        while name in self.names or name in self.fem.sets.nodes or name in self.fem.sets.elements:
            name, i = f"{base}_{i}", i + 1
        self.names.add(name)
        return name

    def settles(self, lc: LoadConceptCase) -> bool:
        from ada.fem.constraints import BC_LOAD_CASE

        return any((bc.metadata or {}).get(BC_LOAD_CASE) == lc.name for bc in self.fem.bcs)

    def load(self, load, lc: LoadConceptCase, owner: Part) -> list[Load]:
        from ada.fem.concept.loads import (
            LoadConceptAccelerationField,
            LoadConceptLine,
            LoadConceptPoint,
            LoadConceptPrescribedDisplacement,
            LoadConceptSurface,
        )

        subject = f"{load.name} in load case {lc.name}"
        if isinstance(load, LoadConceptPrescribedDisplacement):
            return []  # the support's, per load case (to_fem)
        if isinstance(load, LoadConceptPoint):
            return self.point(load, lc, owner, subject)
        if isinstance(load, LoadConceptLine):
            return self.line(load, lc, owner, subject)
        if isinstance(load, LoadConceptSurface):
            if load.plate_ref is None:
                return self.polygon(load, lc, owner, subject)
            return self.surface(load, lc, owner, subject)
        if isinstance(load, LoadConceptAccelerationField):
            return self.acceleration(load, lc, subject)
        report().omitted(STAGE, type(load).__name__, subject, "no FE load is made of this kind of concept load")
        return []

    # --- point --------------------------------------------------------------------------------------------------

    def point(self, load: LoadConceptPoint, lc: LoadConceptCase, owner: Part, subject: str) -> list[Load]:
        from ada.fem import FemSet, Load
        from ada.fem.concept.to_fem import _is_solid_only

        pos = to_global_points(owner, load.position)
        found = self._nodes_at(pos)
        if not found:
            loose = [n for n in self.fem.nodes.get_by_volume(pos, tol=self.tol) if n not in self.nodes]
            if loose:
                # GeniE V8.13-02 writes no load either: a point load at a rigid link's master point (master free or
                # fixed) left its load case empty, though GeniE meshes a node there.
                report().omitted(
                    STAGE,
                    "LoadConceptPoint",
                    subject,
                    "the only node at its position belongs to no element (a support's reference node, such as a rigid "
                    "link's master); GeniE writes no load for such a point load either, so it acts on nothing",
                    nodes=sorted(int(n.id) for n in loose),
                )
                return []
            report().omitted(
                STAGE, "LoadConceptPoint", subject, "the mesh has no node at its position, so it acts on nothing"
            )
            return []
        if len(found) > 1:
            report().suspect(
                STAGE,
                "LoadConceptPoint",
                subject,
                "the mesh has several unmerged nodes at its position; the load acts on the first",
                nodes=[n.id for n in found],
            )
        node = found[0]
        values = [float(v) for v in (*_vec(owner, load.force), *_vec(owner, load.moment))]
        if _is_solid_only(node) and any(values[3:]):
            report().omitted(
                STAGE,
                "LoadConceptPoint",
                subject,
                "a moment on a node of solid elements only, which has no rotation for it to act on; the force is kept",
                moment=values[3:],
            )
            values[3:] = [0.0, 0.0, 0.0]
        if not any(values):
            return []
        fem_set = self.fem.add_set(FemSet(self._name(f"{lc.name}_{load.name}"), [node], FemSet.TYPES.NSET))
        return [Load(f"{lc.name}_{load.name}", Load.TYPES.FORCE, 1.0, fem_set=fem_set, dof=values)]

    def _nodes_at(self, pos) -> list:
        if len(self.coords) == 0:
            return []
        dist = np.linalg.norm(self.coords - np.asarray(pos, dtype=float), axis=1)
        return sorted((self.nodes[i] for i in np.flatnonzero(dist <= self.tol)), key=lambda n: n.id)

    # --- line ---------------------------------------------------------------------------------------------------

    def line(self, load: LoadConceptLine, lc: LoadConceptCase, owner: Part, subject: str) -> list[Load]:
        from ada.fem import LoadLine

        start, end = to_global_points(owner, [load.start_point, load.end_point])
        q1, q2 = _vec(owner, load.intensity_start), _vec(owner, load.intensity_end)
        length = float(np.linalg.norm(end - start))
        if length <= self.tol:
            report().omitted(STAGE, "LoadConceptLine", subject, "a line load of zero length")
            return []

        bent: list[Elem] = []
        segments, covered = self._beam_segments(start, end, q1, q2, bent)
        on = "beam elements"
        if not segments:
            segments, covered, partial = self._edge_segments(start, end, q1, q2, bent)
            on = "shell element edges"
            if partial:
                report().omitted(
                    STAGE,
                    "LoadConceptLine",
                    subject,
                    "it ends inside a shell element edge, and a shell edge load (BELLO2) loads a whole edge; the "
                    "part of it on those edges is not written",
                    edges=partial,
                )
        # named only where the load is not placed: a beam left aside here may have a shell edge under it that takes it
        details = {"elements_with_middle_node_not_halfway": sorted({int(el.id) for el in bent})} if bent else {}
        if not segments:
            report().omitted(
                STAGE,
                "LoadConceptLine",
                subject,
                "no beam element or shell element edge lies along it in the mesh",
                **details,
            )
            return []
        missing = length - covered
        if missing > self.tol:
            report().omitted(
                STAGE,
                "LoadConceptLine",
                subject,
                f"part of its length has no {on} under it, and that part of the load is not written",
                length=length,
                not_covered=missing,
                **details,
            )
        return [LoadLine(f"{lc.name}_{load.name}", segments)]

    def _along(self, start, end, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Each point's position along ``start``..``end`` and whether it lies on that line."""
        axis = (end - start) / np.linalg.norm(end - start)
        rel = points - start
        s = rel @ axis
        dist = np.linalg.norm(rel - np.outer(s, axis), axis=1)
        return s, dist <= self.tol

    def _beam_segments(self, start, end, q1, q2, bent):
        from ada.fem.shapes.definitions import LineShapes

        # A three-node beam lists end, middle, end: the first and the last node are its ends, as of a two-node one.
        elems = [el for el in self.fem.elements if isinstance(el.type, LineShapes)]
        return self._segments(start, end, q1, q2, [(el, None, el.nodes[0], el.nodes[-1]) for el in elems], bent)

    def _edge_segments(self, start, end, q1, q2, bent):
        from ada.fem.loads.fe_loads import _corner_count
        from ada.fem.shapes.definitions import ShellShapes

        # Second-order shells too: their edges run corner to corner like a first-order one's, and the midside node
        # takes its share in the nodal loads (LoadLine.nodal_loads). Only TRI and QUAD were looked at, so a line load
        # along a plate meshed in 6- or 8-node shells became no load, reported as lying along no element edge.
        shells = (
            ShellShapes.TRI,
            ShellShapes.QUAD,
            ShellShapes.TRI6,
            ShellShapes.TRI7,
            ShellShapes.QUAD8,
            ShellShapes.QUAD9,
        )
        edges = []
        for el in self.fem.elements:
            if el.type not in shells:
                continue
            n = _corner_count(el)
            edges += [(el, i, el.nodes[i - 1], el.nodes[i % n]) for i in range(1, n + 1)]
        segments, covered = self._segments(start, end, q1, q2, edges, bent)
        whole = [s for s in segments if s.l1 == 0.0 and s.l2 == 0.0]
        partial = sorted(f"{s.elem.id}:{s.edge}" for s in segments if s.l1 != 0.0 or s.l2 != 0.0)
        covered -= sum(float(np.linalg.norm(np.subtract(*s.loaded_ends()))) for s in segments if s not in whole)
        return whole, covered, partial

    def _segments(self, start, end, q1, q2, candidates, bent) -> tuple[list[LineLoadSegment], float]:
        """The segments of the candidates ``(element, edge, node a, node b)`` lying along the line, one per node pair
        (the lowest element id where two share one: an interior plate edge), and the length they cover.

        An element whose middle node is not halfway between the two takes no segment -- it does not lie along the
        line, and its share of the load on its nodes is not known (``LoadLine.nodal_loads``) -- and is added to
        ``bent``."""
        from ada.fem.loads import LineLoadSegment

        if not candidates:
            return [], 0.0
        length = float(np.linalg.norm(end - start))
        pa = np.array([c[2].p for c in candidates], dtype=float)
        pb = np.array([c[3].p for c in candidates], dtype=float)
        sa, on_a = self._along(start, end, pa)
        sb, on_b = self._along(start, end, pb)

        def q_at(s: float) -> tuple[float, float, float]:
            t = s / length
            return tuple(float(v) for v in (1 - t) * q1 + t * q2)

        by_pair: dict[tuple[int, int], LineLoadSegment] = {}
        intervals = []
        for i in sorted(np.flatnonzero(on_a & on_b), key=lambda k: candidates[k][0].id):
            el, edge, na, nb = candidates[i]
            lo, hi = max(min(sa[i], sb[i]), 0.0), min(max(sa[i], sb[i]), length)
            pair = tuple(sorted((na.id, nb.id)))
            if hi - lo <= self.tol or pair in by_pair:
                continue
            if sa[i] <= sb[i]:
                l1, l2, qa, qb = lo - sa[i], sb[i] - hi, q_at(lo), q_at(hi)
            else:
                l1, l2, qa, qb = sa[i] - hi, lo - sb[i], q_at(hi), q_at(lo)
            l1 = 0.0 if l1 <= self.tol else float(l1)
            l2 = 0.0 if l2 <= self.tol else float(l2)
            segment = LineLoadSegment(el, qa, qb, l1, l2, edge)
            if segment.middle_node_offset() > 0.0:
                bent.append(el)
                continue
            by_pair[pair] = segment
            intervals.append((lo, hi))
        return sorted(by_pair.values(), key=lambda s: (s.elem.id, s.edge or 0)), _union_length(intervals)

    # --- surface ------------------------------------------------------------------------------------------------

    def surface(self, load: LoadConceptSurface, lc: LoadConceptCase, owner: Part, subject: str) -> list[Load]:
        from ada.fem import FemSet, LoadPressure, Surface
        from ada.fem.shapes.definitions import ShellShapes

        plate = load.plate_ref
        if load.side not in ("front", "back"):
            report().omitted(STAGE, "LoadConceptSurface", subject, f"side {load.side!r} is neither front nor back")
            return []
        if getattr(plate, "poly", None) is None:
            # A PlateCurved (GeniE's cylinder shells, plates with holes) has no one plate normal to tell front from
            # back by, and is not meshed (Part.to_fem_obj reports it); refused here rather than an AttributeError.
            report().omitted(
                STAGE,
                "LoadConceptSurface",
                subject,
                f"its plate is a {type(plate).__name__}, which has no single normal to say which side is the front; "
                "not written",
                plate=plate.name,
            )
            return []
        elems = [el for el in self.fem.elements if plate in el.refs and isinstance(el.type, ShellShapes)]
        if not elems:
            report().omitted(
                STAGE,
                "LoadConceptSurface",
                subject,
                "its plate has no shell element in the mesh, so the pressure acts on nothing",
                plate=plate.name,
            )
            return []

        normal = to_global_vectors(plate, plate.poly.normal)
        normal = normal / np.linalg.norm(normal)
        # The face on the plate's normal is its front; a positive pressure pushes into the face it names.
        want = 1.0 if load.side == "front" else -1.0
        groups: dict[int, list[Elem]] = {1: [], -1: []}
        crossways = []
        for el in sorted(elems, key=lambda e: e.id):
            d = float(np.dot(_shell_normal(el), normal))
            if abs(d) < 1e-6:
                crossways.append(el.id)
                continue
            groups[1 if d * want > 0 else -1].append(el)
        if crossways:
            report().omitted(
                STAGE,
                "LoadConceptSurface",
                subject,
                "elements of the plate whose own normal is across the plate's; which face is which is not known",
                elements=crossways[:10],
                n_elements=len(crossways),
            )
        base = f"{lc.name}_{load.name}"
        sets, sides = [], []
        for side, members in groups.items():
            if members:
                tag = "pos" if side == 1 else "neg"
                sets.append(self.fem.add_set(FemSet(self._name(f"{base}_{tag}"), members, FemSet.TYPES.ELSET)))
                sides.append(side)
        if not sets:
            return []
        surface = self.fem.add_surface(
            Surface(self._name(f"{base}_surf"), Surface.TYPES.ELEMENT, sets, el_face_index=sides, parent=self.fem)
        )
        if load.traction is not None:
            # a traction by components: the same faces, its components turned with the part into global axes
            from ada.fem import LoadSurfaceTraction

            return [LoadSurfaceTraction(base, tuple(_vec(owner, load.traction)), surface)]
        pressure, gradient = _global_pressure(owner, load)
        return [LoadPressure(base, pressure, surface, gradient=gradient)]

    # --- polygon pressure ---------------------------------------------------------------------------------------

    def polygon(self, load: LoadConceptSurface, lc: LoadConceptCase, owner: Part, subject: str) -> list[Load]:
        """A pressure over a polygon footprint, on the shell elements in the polygon's plane that it covers.

        GeniE's rule, read off ``genie_loads_all_kinds_T1.FEM`` (``LC_poly``: 1000 Pa over a 2 x 0.5 m rectangle
        across two rows of 0.5 m elements): each element the polygon covers gets a uniform pressure of the
        polygon's pressure times the fraction of the element's area it covers (eight BEUSLO of 500 Pa), so the
        total force is exact on any mesh and the footprint needs no matching mesh lines. The pressure acts along
        the polygon's own normal (right-hand rule on its points): a positive 1000 Pa on a polygon wound
        counter-clockwise seen from +z gave +1000 N in z on elements whose normal is +z -- the opposite sense of a
        plate's ``front`` pressure, which pushes into the plate. ``side="back"`` reverses it.

        A traction by components (``load.traction``) is smeared the same way: each covered element takes the traction
        times its covered share, so its total force is the traction times the polygon's area. It is in global
        components (turned with the part), so the side and the winding say nothing about its sense.
        """
        from ada.fem import FemSet, LoadPressure, Surface
        from ada.fem.shapes.definitions import ShellShapes

        if load.side not in ("front", "back"):
            report().omitted(STAGE, "LoadConceptSurface", subject, f"side {load.side!r} is neither front nor back")
            return []
        traction = None if load.traction is None else np.asarray(_vec(owner, load.traction), dtype=float)
        if traction is not None:
            if not np.any(traction):
                return []
        elif load.pressure is None or (float(load.pressure) == 0.0 and load.pressure_gradient is None):
            return []
        pts = np.asarray(to_global_points(owner, np.asarray(load.points, dtype=float)), dtype=float).reshape(-1, 3)
        frame = _polygon_frame(pts)
        if frame is None:
            report().omitted(
                STAGE, "LoadConceptSurface", subject, "its polygon has no area (fewer than 3 points, or collinear)"
            )
            return []
        origin, u, v, normal = frame
        poly2d = np.column_stack(((pts - origin) @ u, (pts - origin) @ v))
        span = float(np.ptp(poly2d, axis=0).max())
        plane_tol = self.tol + 1e-9 * span
        lo, hi = poly2d.min(axis=0) - plane_tol, poly2d.max(axis=0) + plane_tol

        # GeniE smears over whole elements: per element, the share of its own area the polygon covers.
        want = -1.0 if load.side == "front" else 1.0
        groups: dict[tuple[int, float], list] = {}
        covered = 0.0
        for el in sorted((e for e in self.fem.elements if isinstance(e.type, ShellShapes)), key=lambda e: e.id):
            corners = np.array([n.p for n in el.nodes[: _n_corners(el)]], dtype=float)
            rel = corners - origin
            if np.any(np.abs(rel @ normal) > plane_tol):
                continue
            e2d = np.column_stack((rel @ u, rel @ v))
            if np.any(e2d.max(axis=0) < lo) or np.any(e2d.min(axis=0) > hi):
                continue
            area = abs(_shoelace(e2d))
            if area <= 0.0:
                continue
            part_area = abs(_shoelace(_clip_convex(poly2d, e2d)))
            frac = min(part_area / area, 1.0)
            if frac <= 1e-9:
                continue
            covered += part_area
            side = 1 if float(np.dot(_shell_normal(el), normal)) * want > 0 else -1
            groups.setdefault((side, round(frac, 9)), []).append(el)

        if not groups:
            report().omitted(
                STAGE,
                "LoadConceptSurface",
                subject,
                "a load over a polygon that covers no shell element in its plane, so it acts on nothing",
            )
            return []
        poly_area = abs(_shoelace(poly2d))
        if poly_area - covered > 1e-6 * poly_area:
            report().omitted(
                STAGE,
                "LoadConceptSurface",
                subject,
                "part of the polygon lies over no shell element in its plane; that part's load acts on nothing",
                not_covered=poly_area - covered,
                area=poly_area,
            )

        if traction is None:
            pressure, gradient = _global_pressure(owner, load)
        base = f"{lc.name}_{load.name}"
        out = []
        for i, ((side, frac), members) in enumerate(sorted(groups.items(), key=lambda kv: (-kv[0][1], kv[0][0]))):
            tag = f"{base}_{i + 1}" if len(groups) > 1 else base
            fem_set = self.fem.add_set(
                FemSet(self._name(f"{tag}_{'pos' if side == 1 else 'neg'}"), members, FemSet.TYPES.ELSET)
            )
            surface = self.fem.add_surface(
                Surface(
                    self._name(f"{tag}_surf"), Surface.TYPES.ELEMENT, [fem_set], el_face_index=[side], parent=self.fem
                )
            )
            if traction is not None:
                from ada.fem import LoadSurfaceTraction

                out.append(LoadSurfaceTraction(tag, tuple(float(c) for c in traction * frac), surface))
                continue
            out.append(
                LoadPressure(tag, pressure * frac, surface, gradient=None if gradient is None else gradient * frac)
            )
        return out

    # --- acceleration -------------------------------------------------------------------------------------------

    def acceleration(self, load, lc: LoadConceptCase, subject: str) -> list[Load]:
        from ada.fem import Load

        out = []
        if load.rotational_field is not None:
            report().omitted(
                STAGE,
                "RotationalAccelerationField",
                subject,
                "a rotational acceleration field has no FE load here; only the translational field is written",
            )
        if not load.include_self_weight:
            report().omitted(
                STAGE,
                "LoadConceptAccelerationField",
                subject,
                "an acceleration that does not act on the structure's own mass; an FE gravity load acts on all mass, "
                "so it is not written",
            )
            return out
        acc = np.asarray(load.acceleration, dtype=float)
        magnitude = float(np.linalg.norm(acc))
        if magnitude == 0.0:
            return out
        out.append(
            Load(f"{lc.name}_{load.name}", Load.TYPES.GRAVITY, magnitude, dof=[float(a) for a in acc / magnitude])
        )
        return out

    # --- combinations -------------------------------------------------------------------------------------------

    def combination(self, lcc: LoadConceptCaseCombination, fe_loads: dict[int, list[Load]]) -> list[Load] | None:
        from ada.fem import Bc
        from ada.fem.constraints import BC_LOAD_CASE

        for term in lcc.load_cases:
            if term.phase not in (0, 0.0):
                report().omitted(
                    STAGE,
                    "LoadConceptCaseCombination",
                    lcc.name,
                    "a term with a phase angle combines complex load cases; a static FE load case has no phase",
                    load_case=term.load_case.name,
                    phase=term.phase,
                )
                return None
            if id(term.load_case) not in fe_loads:
                report().omitted(
                    STAGE,
                    "LoadConceptCaseCombination",
                    lcc.name,
                    "it combines a load case of another part, which is not converted with this FEM",
                    load_case=term.load_case.name,
                )
                return None
        loads = []
        # A support prescribed in several of the combined cases is prescribed once in the combination, its value the
        # factored sum: {set name: (set, base name, {dof: value})}. One Bc per term instead gave two values for one
        # dof in one case, of which the Sesam writer kept the last and the Abaqus writer the first.
        settled: dict[str, tuple] = {}
        for term in lcc.load_cases:
            factor = float(term.factor) * float(lcc.global_scale_factor)
            for fe in fe_loads[id(term.load_case)]:
                loads.append(_scaled(fe, factor, f"{lcc.name}_{fe.name}"))
            case = term.load_case.name
            for bc in [b for b in self.fem.bcs if (b.metadata or {}).get(BC_LOAD_CASE) == case]:
                base = bc.name[: -len(case) - 1] if bc.name.endswith(f"_{case}") else bc.name
                _, _, values = settled.setdefault(bc.fem_set.name, (bc.fem_set, base, {}))
                for dof, m in zip(bc.dofs, bc.magnitudes or [None] * len(bc.dofs)):
                    if m is not None:
                        values[dof] = values.get(dof, 0.0) + factor * float(m)
        for fem_set, base, values in settled.values():
            dofs = sorted(values)
            self.fem.add_bc(
                Bc(
                    f"{base}_{lcc.name}",
                    fem_set,
                    dofs,
                    magnitudes=[values[d] for d in dofs],
                    metadata={BC_LOAD_CASE: lcc.name},
                )
            )
        return loads


def _scaled(fe: Load, factor: float, name: str) -> Load:
    from ada.fem import Load, LoadLine, LoadPressure

    if isinstance(fe, LoadLine):
        return fe.scaled(factor, name)
    if isinstance(fe, LoadPressure):
        gradient = None if fe.gradient is None else [factor * g for g in fe.gradient]
        return LoadPressure(name, factor * float(fe.magnitude), fe.surface, fe.distribution, gradient=gradient)
    return Load(name, fe.type, factor * float(fe.magnitude), fem_set=fe.fem_set, dof=list(fe.dof))


def _global_pressure(owner: Part, load: LoadConceptSurface) -> tuple[float, np.ndarray | None]:
    """``(pressure at the global origin, global gradient)`` of a concept pressure given in ``owner``'s axes.

    ``p = c + g . x`` with ``x = R^T (X - t)`` in the global ``X``: the gradient turns with the part (``R g``) and
    the constant takes the part's offset, ``c - (R g) . t``."""
    if load.pressure_gradient is None:
        return float(load.pressure), None
    g = _vec(owner, load.pressure_gradient)
    t = np.asarray(to_global_points(owner, np.zeros(3)), dtype=float).reshape(3)
    return float(load.pressure) - float(g @ t), g


def _vec(owner: Part, v) -> np.ndarray:
    """A concept load's components (GeniE: in its own system, the identity when it has none) in global axes."""
    return np.asarray(to_global_vectors(owner, np.asarray(v, dtype=float)), dtype=float)


def _shell_normal(el: Elem) -> np.ndarray:
    """The element's own normal, by the right-hand rule on its node order."""
    p = [np.asarray(n.p, dtype=float) for n in el.nodes]
    if len(p) >= 4 and el.type.name.startswith("QUAD"):
        return np.cross(p[2] - p[0], p[3] - p[1])
    return np.cross(p[1] - p[0], p[2] - p[0])


def _n_corners(el: Elem) -> int:
    """Corner nodes of a shell element (mid-side nodes of a 6/8-node shell come after them)."""
    return 4 if el.type.name.startswith("QUAD") else 3


def _polygon_frame(pts: np.ndarray):
    """(origin, u, v, unit normal) of a planar polygon, the normal by the right-hand rule on its point order
    (Newell's method, so a non-convex polygon gets its own winding); None if it has no area."""
    if len(pts) < 3:
        return None
    nxt = np.roll(pts, -1, axis=0)
    n = np.array(
        [
            np.sum((pts[:, 1] - nxt[:, 1]) * (pts[:, 2] + nxt[:, 2])),
            np.sum((pts[:, 2] - nxt[:, 2]) * (pts[:, 0] + nxt[:, 0])),
            np.sum((pts[:, 0] - nxt[:, 0]) * (pts[:, 1] + nxt[:, 1])),
        ]
    )
    size = np.linalg.norm(n)
    if size <= 1e-12 * max(1.0, float(np.ptp(pts, axis=0).max()) ** 2):
        return None
    n = n / size
    u = pts[1] - pts[0]
    u = u - np.dot(u, n) * n
    if np.linalg.norm(u) <= 1e-12:
        u = np.cross(n, (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0))
    u = u / np.linalg.norm(u)
    return pts[0], u, np.cross(n, u), n


def _shoelace(p: np.ndarray) -> float:
    """Signed area of a 2D polygon (counter-clockwise positive); 0 for fewer than 3 points."""
    if len(p) < 3:
        return 0.0
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _clip_convex(subject: np.ndarray, clip: np.ndarray) -> np.ndarray:
    """Sutherland-Hodgman: ``subject`` (any simple polygon) clipped to the convex polygon ``clip``. The result's
    area is the area of their intersection (a non-convex subject may come back with zero-width bridges, which add
    no area)."""
    if _shoelace(clip) < 0:
        clip = clip[::-1]
    out = [np.asarray(q, dtype=float) for q in subject]
    for i in range(len(clip)):
        a, b = clip[i], clip[(i + 1) % len(clip)]
        edge = b - a

        def inside(q, a=a, edge=edge):
            return edge[0] * (q[1] - a[1]) - edge[1] * (q[0] - a[0]) >= -1e-12

        def cross(p1, p2, a=a, edge=edge):
            d = p2 - p1
            den = edge[0] * d[1] - edge[1] * d[0]
            t = (edge[0] * (a[1] - p1[1]) - edge[1] * (a[0] - p1[0])) / den if den else 0.0
            return p1 + t * d

        src, out = out, []
        if not src:
            break
        prev = src[-1]
        for cur in src:
            if inside(cur):
                if not inside(prev):
                    out.append(cross(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(cross(prev, cur))
            prev = cur
    return np.array(out).reshape(-1, 2)


def _union_length(intervals: list[tuple[float, float]]) -> float:
    total, cur = 0.0, None
    for lo, hi in sorted(intervals):
        if cur is None or lo > cur[1]:
            if cur is not None:
                total += cur[1] - cur[0]
            cur = [lo, hi]
        else:
            cur[1] = max(cur[1], hi)
    return total + (cur[1] - cur[0] if cur is not None else 0.0)
