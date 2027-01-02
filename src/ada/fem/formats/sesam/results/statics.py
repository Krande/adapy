"""A Sesam result's mass, applied loads and support reactions, for the ``fea.statics.bin`` artefact.

A SIN (or SIF) keeps the deck it was solved from beside the results, so everything that acts on the model in a linear
static case can be read from the one file. :func:`read_statics` turns it into a
:class:`~ada.fem.results.artefacts.statics.Statics`. A record that is not one of the layouts below is counted in its
case's ``left_out``, with the reason; so is every load record type this does not read (:func:`_unread_types`).

Mass (``GELREF1`` names each element's material and geometry): density (``MISOSEL``/``MORSMEL``) times thickness
(``GELTH``) times area, times area of the section (``GBEAMG``) times the length between the eccentric ends, or times
volume. A beam with an eccentricity (``ECCNO``, ``GECCEN``) weighs, and is loaded, between its eccentric ends. One on
a shell or a solid, and one that is not in the file, is not taken into account and is counted as left out. Point
masses are ``BNMASS`` and the mass elements' ``MGMASS``. It is the analysis mass: the weight of an
equipment is there only as the mass or the loads the deck has for it.

Loads, by load case (``LLC``), all in global axes unless said:

``BGRAV``    the acceleration field; mass times it is the force on the structure.
``BNACCLO``  ``LLC LOTYP COMPLX - / NODENO NDOF A1..Andof``: the body's own acceleration at a node, in the node's own
    frame where ``BNDOF`` gives it one. A node with no record has none.
``BRIGAC``   ``LLC - - - / X Y Z - / A1..A6``: the acceleration of the body turning about the point ``X Y Z``, of which
    ``A4..A6`` is the angular part.
    The force of both is minus mass times the acceleration, so they are kept with their sign turned. Linear between an
    element's corners, they are taken at a beam's nodes (``BNACCLO``) and at its eccentric ends (``BRIGAC``). Measured
    on beams and plates: only so are the sums the solver's own. Not measured, but as adapy writes them: a node's
    frame, and a point that is not the origin; ``RSUMLOAD`` would tell. ``A4..A6`` of ``BNACCLO`` and ``A1..A3`` of
    ``BRIGAC`` are known from neither, and counted as left out. A rotation's speed is in neither record: a deck has
    its acceleration as ``BNACCLO``, and ``BRIGVE`` is no load to Sestra.
``BNLOAD``   nodal force and moment, in the node's own frame where ``BNDOF`` gives it one.
``BELOAD1``  ``LLC LOTYP COMPLX OPT / ELNO L1 L2 NDOF / INTNO R1..R6``: a line load on a beam from ``L1`` past its
    start to ``L2`` before its end. Read with ``OPT`` 1. A record with ``OPT`` 0 can repeat the self-weight ``BGRAV``
    (or ``BNACCLO`` or ``BRIGAC``) already stands for, which Sestra counts once. It is taken for that, and is no load
    of its own, only when it is on a whole beam (``L1`` = ``L2`` = 0) and its force per length is the beam's own mass
    per length times the case's acceleration at that end, by component and at both ends, within 1e-4 of its size; and
    only once for a beam and case. Any
    other with an ``OPT`` that is not 1 is left out by number, unless all its values are zero.
``BELLO2``   a line load on the edge of a linear shell (:data:`_EDGES`), or on a whole beam.
``BEUSLO``   ``LOTYP`` 1 a pressure, positive along a shell's normal whatever its ``SIDE``, or into a solid's side;
    ``LOTYP`` 2 three global components per node.

``BEISTE`` (thermal strain) has no resultant on any element, and ``BNDISPL`` (a prescribed displacement) acts through
the support's reaction, so neither is a load here; a held node without a reaction is counted as left out.

Springs to ground (element type 18): a spring holds the structure with a force that is in no reaction record. It is
minus the stiffness (``MGSPRNG``: ``MATNO NDOF``, then the terms on and below the diagonal, column by column) times
the node's displacement in the case (``RVNODDIS``). The stiffness is in the node's own frame where ``BNDOF`` gives it
one, the displacement where its record says so. Read with ``ELTYAD`` 0. At a node that is held as well the support's reaction is a force of its
own beside it. A spring whose displacement is not in the result is counted as left out of that case.

Reactions: ``RVNODREA``, the supports' force on the structure (measured: a 100 N load gives -100 N), turned from the
node's frame where the record says it is in one.

Cases: a result case with ``RDRESREF`` ``ICALTY`` 0 is static. Eigenvalue, buckling, quasi-static and complex cases are
refused by name. ``RDRESCMB`` combinations are their factors over the basic cases, all of them, stored or not. Where
Sestra wrote its own sums (``RSUMLOAD``, ``RSUMREAC``), they go along for the check to compare with.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from ada.fem.results.artefacts.inertia import Acceleration
from ada.fem.results.artefacts.statics import (
    LeftOut,
    StaticCase,
    StaticCombination,
    Statics,
    corner_pressures,
    count_inexact_inertia,
    element_geometry,
)

if TYPE_CHECKING:
    from ada.fem.results.artefacts.specs import MeshGeometry

#: ELTYP -> slots of a shell's corners in GELMNT1 order, and its node count (SCQS interleaves its mid-side nodes).
_SHELLS = {24: ((0, 1, 2, 3), 4), 25: ((0, 1, 2), 3), 26: ((0, 1, 2), 6), 28: ((0, 2, 4, 6), 8)}
#: ELTYP -> the two corners of each edge of a linear shell, as BELLO2's LINE counts them from 1. A quad's line starts at
#: the node of its number. A triangle's lies opposite that node, so line 2 is from node 3 to node 1 (measured: only then
#: do the edge loads add up to the solver's own sum, in force and in moment).
_EDGES = {24: ((0, 1), (1, 2), (2, 3), (3, 0)), 25: ((1, 2), (2, 0), (0, 1))}
#: A second-order shell's mid-side slots, each with the two corners it lies between.
_MIDSIDES = {
    26: ((3, 0, 1), (4, 1, 2), (5, 2, 0)),
    28: ((1, 0, 2), (3, 2, 4), (5, 4, 6), (7, 6, 0)),
}
_BEAMS = {2: 2, 15: 2, 23: 3}
_SOLIDS = frozenset({20, 21, 30, 31, 32, 33})
_MASS, _GROUND_SPRING = 11, 18

#: B* records that are no load, or whose load needs no record of its own (see the module).
_NO_LOAD = frozenset(
    {"BNBCD", "BNMASS", "BNDOF", "BNTRCOS", "BLDEP", "BELFIX", "BEISTE", "BNDISPL", "BNDAMP", "BNINCO", "BQDP"}
)
_READ = frozenset({"BGRAV", "BNACCLO", "BRIGAC", "BNLOAD", "BELOAD1", "BELLO2", "BEUSLO"})

_ICALTY = {1: "an eigenvalue analysis: a mode has no size of its own", 9: "a buckling mode has no size of its own"}

#: A value that should be the mean of its neighbours may differ this much from it (float32 input).
_SAME = 1.0e-4


# ---------------------------------------------------------------------------------------------------- records
class _Rows:
    """The records of one type as a table: ``n`` data words per record, blank words NaN."""

    def __init__(self, n_data: np.ndarray, words: np.ndarray) -> None:
        self.n = np.asarray(n_data, dtype=np.int64)
        width = int(self.n.max()) if len(self.n) else 0
        self.table = np.full((len(self.n), width), np.nan)
        self.table[np.arange(width)[None, :] < self.n[:, None]] = np.asarray(words, dtype=float)

    def __len__(self) -> int:
        return len(self.n)

    def int(self, column: int) -> np.ndarray:
        """Column ``column`` as integers; -1 where the record is too short for it."""
        if column >= self.table.shape[1]:
            return np.full(len(self), -1, dtype=np.int64)
        return np.where(np.isfinite(self.table[:, column]), self.table[:, column], -1).round().astype(np.int64)

    def take(self, rows: np.ndarray, first: int, count: int) -> np.ndarray:
        """``count`` words from ``first`` of ``rows``; NaN past a record's end."""
        out = np.full((len(rows), count), np.nan)
        have = self.table[rows, first : first + count]
        out[:, : have.shape[1]] = have
        return out


def _symmetric(table: _Rows, rows: np.ndarray, size: int) -> tuple[np.ndarray, np.ndarray]:
    """``(which of rows are whole, their matrices (n, 6, 6))`` of ``MATNO NDOF K..`` records with ``NDOF`` ``size``:
    the terms on and below the diagonal, column by column."""
    column, row = np.triu_indices(size)
    words = table.take(rows, 2, len(row))
    whole = np.isfinite(words).all(axis=1)
    full = np.zeros((int(whole.sum()), 6, 6))
    full[:, row, column] = full[:, column, row] = words[whole]
    return whole, full


def _rows(records, name: str, key: tuple[int, ...] | None = None) -> _Rows:
    """The records of ``name``; with ``key``, also those a keyed table chains behind a slot
    (``SinFile.gather_keyed_records``)."""
    got = None
    if name in records.type_blocks:
        got = records.gather_ragged_records(name) if key is None else records.gather_keyed_records(name, key)
    return _Rows(*(got if got is not None else (np.zeros(0, dtype=np.int64), np.zeros(0))))


class _LeftOut:
    """Counts what is left out, per load case (``None``: of the whole model)."""

    def __init__(self) -> None:
        self.counts: dict[int | None, dict[tuple[str, str, bool], int]] = defaultdict(dict)

    def add(self, kind: str, why: str, cases, *, mass_only: bool = False) -> None:
        """One more for each of ``cases`` (an array of LLC)."""
        self._add((kind, why, mass_only), zip(*np.unique(cases, return_counts=True)))

    def add_to_all(self, kind: str, why: str, count, *, mass_only: bool = False) -> None:
        """``count`` more, of the whole model."""
        if count:
            self._add((kind, why, mass_only), [(None, count)])

    def _add(self, key: tuple[str, str, bool], numbers) -> None:
        for case, n in numbers:
            counts = self.counts[None if case is None else int(case)]
            counts[key] = counts.get(key, 0) + int(n)

    def of(self, case: int | None) -> list[LeftOut]:
        return [LeftOut(kind, n, why, mass) for (kind, why, mass), n in sorted(self.counts.get(case, {}).items())]


class _Lookup:
    """Positions of integer keys in an array, vectorised; -1 for a key that is not there."""

    def __init__(self, keys: np.ndarray) -> None:
        keys = np.asarray(keys, dtype=np.int64)
        self.order = np.argsort(keys, kind="stable")
        self.keys = keys[self.order]

    def __call__(self, wanted) -> np.ndarray:
        wanted = np.asarray(wanted, dtype=np.int64)
        if not len(self.keys):
            return np.full(wanted.shape, -1, dtype=np.int64)
        at = np.clip(np.searchsorted(self.keys, wanted), 0, len(self.keys) - 1)
        return np.where(self.keys[at] == wanted, self.order[at], -1)


# ------------------------------------------------------------------------------------------------------ model
class _References:
    """What the elements refer to, by row of ``GELREF1``: columns, read once."""

    def __init__(self, reader, mesh) -> None:
        self.records = reader.get_gelref() or []
        table = np.array([r[:12] for r in self.records], dtype=float).reshape(-1, 12).astype(np.int64)
        self.element = table[:, 0]
        self.section_per_node = table[:, 8] == -1  # GEONO
        self.eccno, self.transno = table[:, 10], table[:, 11]
        self.row = _Lookup(self.element)
        # Material and section by element, a section per node resolved to the first node's.
        given = mesh.elem_data is not None and len(mesh.elem_data)
        data = np.asarray(mesh.elem_data)[:, :3].astype(np.int64) if given else np.zeros((0, 3), dtype=np.int64)
        self._material, self._section, self._given = data[:, 1], data[:, 2], _Lookup(data[:, 0])

    def material_and_section(self, elements: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Of ``elements`` (internal numbers); -1 where the deck gives none."""
        return _at(self._material, self._given(elements), -1), _at(self._section, self._given(elements), -1)


def _at(values: np.ndarray, rows: np.ndarray, missing) -> np.ndarray:
    """``values[rows]``, and ``missing`` where a row is -1."""
    return np.append(values, missing)[rows]


@dataclass
class _Model:
    """The mesh by internal number: element rows in the bake's order, each with its Sesam type and its nodes in
    GELMNT1 order as point rows."""

    points: np.ndarray
    node: _Lookup
    element: _Lookup
    ids: np.ndarray
    eltyp: np.ndarray
    nodes: np.ndarray
    ends: np.ndarray  # (n line elements, 6)
    axis_of: np.ndarray  # element row -> row of ``ends``, -1 for no line element
    transforms: dict
    references: _References

    @classmethod
    def of(cls, mesh, geom: MeshGeometry, transforms: dict, references: _References) -> _Model:
        from ada.fem.formats.sesam.node_order import SESAM_ORDER
        from ada.fem.shapes.mesh_types import ada_to_str_type

        points = np.asarray(geom.points, dtype=float)
        node = _Lookup(mesh.nodes.identifiers)
        ids, eltyp, nodes = [], [], []
        for block in mesh.elements:
            if ada_to_str_type.get(block.elem_info.type) is None:
                continue  # as FEAResultStreamAdapter.read_mesh_geometry: not in the bake's mesh
            refs = np.asarray(block.node_refs, dtype=np.int64)
            native = node(refs)
            order = [int(i) for i in SESAM_ORDER.nodes_to_format(block.elem_info.type, list(range(refs.shape[1])))]
            padded = np.full((len(refs), 20), -1, dtype=np.int64)
            padded[:, : len(order)] = native[:, order]
            nodes.append(padded)
            ids.append(np.asarray(block.identifiers, dtype=np.int64))
            eltyp.append(np.full(len(refs), int(block.elem_info.source_type), dtype=np.int64))
        ids = np.concatenate(ids) if ids else np.zeros(0, dtype=np.int64)
        if len(ids) != sum(len(b.data) for b in geom.cell_blocks):
            raise ValueError("the mesh the bake draws has other elements than the deck")
        eltyp = np.concatenate(eltyp) if eltyp else np.zeros(0, dtype=np.int64)
        nodes = np.concatenate(nodes) if nodes else np.zeros((0, 20), dtype=np.int64)

        lines = np.flatnonzero(np.isin(eltyp, list(_BEAMS)))
        last = np.where(eltyp[lines] == 23, 2, 1)
        ends = np.concatenate((points[nodes[lines, 0]], points[nodes[lines, last]]), axis=1).reshape(-1, 6)
        axis_of = np.full(len(ids), -1, dtype=np.int64)
        axis_of[lines] = np.arange(len(lines))
        element = _Lookup(ids)
        # An eccentricity is a global offset from the node to the element's end (GECCEN).
        for elno, vectors in (mesh.eccentricities or {}).items():
            row = int(element(elno))
            if row >= 0 and axis_of[row] >= 0:
                for at, vector in ((slice(0, 3), vectors[0]), (slice(3, 6), vectors[-1])):
                    if vector is not None:
                        ends[axis_of[row], at] += np.asarray(vector, dtype=float)
        return cls(points, node, element, ids, eltyp, nodes, ends, axis_of, transforms, references)


def _count_eccentricities(reader, mesh, model: _Model, out: _LeftOut) -> None:
    """Count the elements whose eccentricity is not taken into account: neither their mass nor their loads are then
    known to be where they are."""
    from ada.fem.formats.sesam.results.eccentricity import (
        eccentricity_numbers,
        geccen_vectors,
    )

    vectors = geccen_vectors(reader.get_geccen())
    n_nodes = {int(b.elem_info.source_type or 0): b.node_refs.shape[1] for b in mesh.elements}
    refs = model.references
    rows = model.element(refs.element)
    unread = on_surface = 0
    for i in np.flatnonzero((refs.eccno != 0) & (rows >= 0)):
        eltyp = int(model.eltyp[rows[i]])
        numbers = eccentricity_numbers(refs.records[i], n_nodes[eltyp])
        if numbers is None or any(n and n not in vectors for n in numbers):
            unread += 1
        elif eltyp not in _BEAMS and any(n and vectors[n].any() for n in numbers):
            on_surface += 1
    out.add_to_all("eccentricity", "its vector (GECCEN) or its number for a node is not in the file", unread)
    out.add_to_all("eccentricity", "on a shell or a solid: its mass and loads are taken at its nodes", on_surface)


def _element_mass(records, model: _Model, geom, out: _LeftOut) -> tuple[np.ndarray, np.ndarray]:
    """``(analysis mass per element row, mass per length of a beam's row)``; NaN, and counted, where the deck does not
    say it in a way read here."""
    geometry = element_geometry(geom, model.ends)
    material, section = model.references.material_and_section(model.ids)
    # A section per node (GEONO -1) is a tapered beam or a shell of varying thickness.
    varying = _at(model.references.section_per_node, model.references.row(model.ids), False)

    def by_number(name: str, column: int) -> np.ndarray:
        table = _rows(records, name)
        value = np.full(int(max(material.max(initial=0), section.max(initial=0))) + 2, np.nan)
        keys = table.int(0)
        ok = (keys >= 0) & (keys < len(value) - 1)
        if len(table) and column < table.table.shape[1]:
            value[keys[ok]] = table.table[ok, column]
        return value  # the last entry, which -1 picks, stays NaN

    density = by_number("MISOSEL", 3)[material]
    density = np.where(np.isfinite(density), density, by_number("MORSMEL", 4)[material])
    across = np.where(geometry.kind == 2, by_number("GELTH", 1)[section], 1.0)
    across = np.where(geometry.kind == 1, by_number("GBEAMG", 2)[section], across)
    per_measure = density * across
    for why, rows in (
        ("a section or thickness of its own at each node", varying),
        ("no density read for its material", ~np.isfinite(density) & ~varying),
        ("no thickness (GELTH) or section area (GBEAMG)", np.isfinite(density) & ~np.isfinite(across) & ~varying),
        ("an element type with no mass read", geometry.kind == 0),
    ):
        # No material weighs nothing whatever its section is.
        rows = rows & ~(density == 0.0)
        per_measure[rows] = np.nan
        out.add_to_all("mass of an element", why, int(rows.sum()), mass_only=True)
    weightless = density == 0.0
    per_measure[weightless] = 0.0
    return np.where(weightless, 0.0, per_measure * geometry.measure), per_measure


def _point_masses(records, mesh, model: _Model, out: _LeftOut) -> tuple[np.ndarray, np.ndarray]:
    nodes: list[np.ndarray] = []
    values: list[np.ndarray] = []

    def leave_out(kind: str, why: str, which: np.ndarray) -> None:
        out.add_to_all(kind, why, int(which.sum()), mass_only=True)

    def add(kind: str, internal: np.ndarray, mass: np.ndarray, couples: np.ndarray) -> None:
        """``mass``: ``(n, 3)``, by direction; ``couples``: whether the record has more than that."""
        at = model.node(internal)
        turned = np.isin(internal, list(model.transforms)) & (np.ptp(mass, axis=1) > 0)
        couples = couples | turned
        leave_out(kind, "its node is not in the mesh", at < 0)
        leave_out(kind, "a mass that couples directions", (at >= 0) & couples)
        keep = (at >= 0) & ~couples & mass.any(axis=1)
        nodes.append(at[keep])
        values.append(mass[keep])

    table = _rows(records, "BNMASS")
    given = table.take(np.arange(len(table)), 2, 3)
    fits = (table.int(1) >= 3) & np.isfinite(given).all(axis=1)
    leave_out("BNMASS", "a record of another layout", ~fits)
    add("BNMASS", table.int(0)[fits], given[fits], np.zeros(int(fits.sum()), dtype=bool))

    refs = model.references
    matrices = _rows(records, "MGMASS")
    matrix_of, ndof = _Lookup(matrices.int(0)), matrices.int(1)
    for block in mesh.elements:
        kind = int(block.elem_info.source_type or 0)
        if kind != _MASS:
            continue
        ids = np.asarray(block.identifiers, dtype=np.int64)
        internal = np.asarray(block.node_refs, dtype=np.int64).reshape(len(ids), -1)[:, 0]
        ref = refs.row(ids)
        offset = _at(refs.eccno, ref, 0) != 0
        own_axes = _at(refs.transno, ref, 0) != 0
        leave_out("GMAS", "a mass with an offset from its node", offset)
        record = matrix_of(refs.material_and_section(ids)[0])
        read = np.zeros(len(ids), dtype=bool)
        for size in (3, 6):
            rows = np.flatnonzero(~offset & (_at(ndof, record, 0) == size))
            whole, full = _symmetric(matrices, record[rows], size)
            rows = rows[whole]
            read[rows] = True
            mass = np.diagonal(full, axis1=1, axis2=2)[:, :3].copy()
            full[:, range(3), range(3)] = 0.0
            turned = own_axes[rows] & (np.ptp(mass, axis=1) > 0)
            leave_out("GMAS", "a mass by direction in axes of its own", turned)
            add("GMAS", internal[rows[~turned]], mass[~turned], full[~turned, :, :3].any(axis=(1, 2)))
        leave_out("GMAS", "a mass element with no MGMASS matrix read", ~offset & ~read)
    return np.concatenate(nodes).astype(np.uint32), np.concatenate(values).astype(np.float32)


# ------------------------------------------------------------------------------------------------------ loads
class _Places:
    """The loaded lines and faces, each once, numbered as they come."""

    def __init__(self, model: _Model) -> None:
        self.elements = [np.flatnonzero(model.axis_of >= 0)]
        self.ends = [model.ends]
        self.n_lines = len(model.ends)
        self.line_at: dict[tuple, int] = {}
        self.faces: list[np.ndarray] = []
        self.face_elements: list[np.ndarray] = []
        self.n_faces = 0
        self.face_of: dict[int, np.ndarray] = {}

    def line(self, key: tuple, element: int, ends: np.ndarray) -> int:
        row = self.line_at.get(key)
        if row is None:
            row = self.line_at[key] = self.n_lines
            self.elements.append(np.array([element]))
            self.ends.append(np.asarray(ends, dtype=float).reshape(1, 6))
            self.n_lines += 1
        return row

    def face_rows(self, model: _Model, side: int, elements: np.ndarray, nodes: np.ndarray) -> np.ndarray:
        """Rows of the faces ``side`` (0: the shell itself) of ``elements``, with the corner ``nodes`` ``(n, 3 or 4)``."""
        if side not in self.face_of:
            self.face_of[side] = np.full(len(model.ids), -1, dtype=np.int64)
        row_of = self.face_of[side]
        new, first = np.unique(elements, return_index=True)
        first = first[row_of[new] < 0]
        new = elements[first]
        row_of[new] = self.n_faces + np.arange(len(new))
        self.n_faces += len(new)
        self.face_elements.append(new)
        self.faces.append(nodes[first][:, [0, 1, 2, -1]])
        return row_of[elements]


#: One load table of one load case: the places' rows, and the values.
_Table = dict[int, list[tuple[np.ndarray, np.ndarray]]]


@dataclass
class _Loads:
    """Every load case's tables, by LLC."""

    accel: dict[int, np.ndarray]
    #: Of a rigid body, each record's point and angular part; and at nodes. As the format has them: mass times it is
    #: the force on the structure.
    rigid: dict[int, list[tuple[np.ndarray, np.ndarray]]]
    nodal_accel: _Table
    nodal: _Table
    lines: _Table
    pressures: _Table
    tractions: _Table

    def accelerate(self, case: StaticCase, terms: list[tuple[int, float]], n_points: int) -> StaticCase:
        """Give ``case`` the acceleration of the load cases ``terms``, each times its factor."""
        fields = [factor * self.accel[llc] for llc, factor in terms if llc in self.accel]
        if fields:
            case.acceleration = tuple(float(v) for v in sum(fields))
        turning = [(point, factor * angular) for llc, factor in terms for point, angular in self.rigid.get(llc, ())]
        if turning:
            about = turning[0][0]
            linear = sum(np.cross(angular, about - point) for point, angular in turning)
            parts = (about, linear, sum(angular for _, angular in turning))
            case.rigid_acceleration = tuple(tuple(float(v) for v in part) for part in parts)
        if any(llc in self.nodal_accel for llc, _ in terms):
            total = np.zeros((n_points, 3))
            for llc, factor in terms:
                for at, values in self.nodal_accel.get(llc, ()):
                    np.add.at(total, at, factor * values)
            rows = np.flatnonzero(total.any(axis=1))
            if 16 * len(rows) < 12 * n_points:  # bytes: a node's number and its values, or the values of all
                case.nodal_acceleration_nodes, total = rows.astype(np.uint32), total[rows]
            if len(rows):
                case.nodal_acceleration_values = total.astype(np.float32)
        return case


def _put(table: _Table, llc: np.ndarray, rows: np.ndarray, values: np.ndarray) -> None:
    order = np.argsort(llc, kind="stable")
    cases, first = np.unique(llc[order], return_index=True)
    for case, at in zip(cases, np.split(order, first[1:])):
        table[int(case)].append((rows[at], values[at]))


def _to_global(values: np.ndarray, internal: np.ndarray, transforms: dict) -> np.ndarray:
    """``values`` ``(n, 6)`` in the frames of the nodes ``internal``, turned into global axes."""
    nodes, which = np.unique(internal, return_inverse=True)
    out = values.copy()
    for part, k in ((slice(0, 3), 0), (slice(3, 6), 1)):
        turns = [transforms[n][k] for n in nodes.tolist()]
        turns = np.array([np.eye(3) if turn is None else turn for turn in turns]).reshape(-1, 3, 3)
        out[:, part] = np.einsum("nij,nj->ni", turns[which], values[:, part])
    return out


def _turn_results(values: np.ndarray, internal: np.ndarray, itrans: np.ndarray, transforms: dict) -> None:
    """Turn the nodal results ``values`` ``(n, 6)`` whose ``ITRANS`` says so from their nodes' frames, in place."""
    turned = np.flatnonzero(itrans > 0)
    for node in np.unique(internal[turned]).tolist():
        if all(matrix is None for matrix in transforms.get(node, (None,))):
            raise ValueError(f"transformed nodal result at node {node} has no BNDOF/BNTRCOS definition")
    values[turned] = _to_global(values[turned], internal[turned], transforms)


def _read_loads(records, model: _Model, places: _Places, per_length: np.ndarray, out: _LeftOut) -> _Loads:
    """``per_length``: a beam's own mass per length, by element row."""
    loads = _Loads({}, defaultdict(list), *(defaultdict(list) for _ in range(5)))

    table = _rows(records, "BGRAV")
    accel = table.take(np.arange(len(table)), 4, 3)
    for llc, a in zip(table.int(0), accel):
        if np.isfinite(a).all():
            loads.accel[int(llc)] = loads.accel.get(int(llc), 0.0) + a
        else:
            out.add("BGRAV", "a record of another layout", [llc])
    _read_accelerations(records, model, loads, out)

    table = _rows(records, "BNLOAD", (0, 4))
    llc, internal, ndof = table.int(0), table.int(4), table.int(5)
    at = model.node(internal)
    values = np.nan_to_num(table.take(np.arange(len(table)), 6, 6))
    real = np.isin(table.int(1), (0, 1)) & (table.int(2) == 0) & np.isin(ndof, (3, 6)) & (table.n >= 6 + ndof)
    out.add("BNLOAD", "not a real nodal force", llc[~real])
    out.add("BNLOAD", "its node is not in the mesh", llc[real & (at < 0)])
    keep = np.flatnonzero(real & (at >= 0))
    values[ndof == 3, 3:] = 0.0
    framed = keep[np.isin(internal[keep], list(model.transforms))]
    values[framed] = _to_global(values[framed], internal[framed], model.transforms)
    _put(loads.nodal, llc[keep], at[keep], values[keep])

    _read_beam_lines(_rows(records, "BELOAD1", (0, 4)), model, places, per_length, loads, out)
    _read_edge_lines(_rows(records, "BELLO2", (0, 4)), model, places, loads, out)
    _read_surfaces(_rows(records, "BEUSLO", (0, 4)), model, places, loads, out)
    for name in _unread_types(records):
        table = _rows(records, name)
        out.add(name, "a load record that is not read", table.int(0))
    return loads


def _read_accelerations(records, model: _Model, loads: _Loads, out: _LeftOut) -> None:
    """The accelerations that differ over the model: at nodes (``BNACCLO``) and of a rigid body (``BRIGAC``)."""
    table = _rows(records, "BNACCLO", (0, 4))
    llc, internal, ndof = table.int(0), table.int(4), table.int(5)
    at = model.node(internal)
    values = table.take(np.arange(len(table)), 6, 6)
    values[ndof == 3, 3:] = 0.0
    real = np.isin(table.int(1), (0, 1)) & (table.int(2) == 0) & np.isin(ndof, (3, 6)) & np.isfinite(values).all(axis=1)
    out.add("BNACCLO", "not a real nodal acceleration", llc[~real])
    out.add("BNACCLO", "its node is not in the mesh", llc[real & (at < 0)])
    keep = np.flatnonzero(real & (at >= 0))
    why = "its angular part, which was never compared with a solver's sums"
    out.add("BNACCLO", why, llc[keep[values[keep, 3:].any(axis=1)]])
    framed = keep[np.isin(internal[keep], list(model.transforms))]
    values[framed] = _to_global(values[framed], internal[framed], model.transforms)
    _put(loads.nodal_accel, llc[keep], at[keep], -values[keep, :3])

    table = _rows(records, "BRIGAC")
    words = table.take(np.arange(len(table)), 1, max(table.table.shape[1] - 1, 13))
    words[np.arange(words.shape[1])[None, :] >= np.maximum(table.n - 1, 13)[:, None]] = 0.0  # past the record's end
    # The words between the parts have no meaning here, and past them would be a phase's second set of six.
    unknown = np.delete(words, [3, 4, 5, *range(7, 13)], axis=1).any(axis=1)
    for i, case in enumerate(table.int(0).tolist()):
        if unknown[i] or not np.isfinite(words[i]).all():
            out.add("BRIGAC", "a record of another layout", [case])
            continue
        if words[i, 7:10].any():
            out.add("BRIGAC", "its linear part, which was never compared with a solver's sums", [case])
        if words[i, 10:13].any():
            loads.rigid[case].append((words[i, 3:6], -words[i, 10:13]))


def _unread_types(records) -> list[str]:
    """The deck's B* (boundary condition and load) record types that are neither read here nor known to be no load.
    A type nobody has met yet is taken for a load, so that it is named rather than missed."""
    return sorted(n for n in records.type_blocks if n.startswith("B") and n not in _NO_LOAD and n not in _READ)


def _repeats_self_weight(
    llc: np.ndarray, element: np.ndarray, q: np.ndarray, per_length: np.ndarray, model: _Model, loads: _Loads
) -> np.ndarray:
    """Which line loads ``q`` ``(n, 6)`` on whole beams are the beam's own inertia (see the module, ``BELOAD1``)."""
    weight = np.full((len(q), 2, 3), np.nan)
    order = np.argsort(llc, kind="stable")
    cases, first = np.unique(llc[order], return_index=True)
    for case, rows in zip(cases.tolist(), np.split(order, first[1:])):
        given = loads.accelerate(StaticCase(case), [(case, 1.0)], len(model.points))
        if given.accelerated:
            beams = element[rows]
            last = np.where(model.eltyp[beams] == 23, 2, 1)
            nodes = np.stack((model.nodes[beams, 0], model.nodes[beams, last]), axis=1)
            field = Acceleration(given, len(model.points))
            weight[rows] = field(model.ends[model.axis_of[beams]].reshape(-1, 2, 3), nodes)
    weight *= per_length[element][:, None, None]
    off = np.abs(q.reshape(-1, 2, 3) - weight).max(axis=(1, 2))
    same = np.flatnonzero(off <= _SAME * np.linalg.norm(weight, axis=2).max(axis=1))  # NaN: not the same
    _, first = np.unique(np.stack((llc[same], element[same]), axis=1), axis=0, return_index=True)
    out = np.zeros(len(llc), dtype=bool)
    out[same[first]] = True
    return out


def _read_beam_lines(
    table: _Rows, model: _Model, places: _Places, per_length: np.ndarray, loads: _Loads, out: _LeftOut
) -> None:
    llc, element = table.int(0), model.element(table.int(4))
    l1l2 = table.take(np.arange(len(table)), 5, 2)
    q = table.take(np.arange(len(table)), 9, 6)
    real = np.isin(table.int(1), (1, 2)) & (table.int(2) == 0) & (table.int(7) == 6) & np.isfinite(q).all(axis=1)
    axes = table.int(3) == 1
    axis = np.where(element >= 0, model.axis_of[element], -1) if len(model.ids) else np.full(len(table), -1)
    out.add("BELOAD1", "not a real line load of two times three components", llc[~real])
    other = real & ~axes & np.any(q != 0.0, axis=1)  # all zeros: no load, in whatever axes
    own = np.flatnonzero(other & (table.int(3) == 0) & (axis >= 0) & (l1l2 == 0.0).all(axis=1))
    other[own[_repeats_self_weight(llc[own], element[own], q[own], per_length, model, loads)]] = False
    out.add("BELOAD1", "OPT is not 1: its components are not said to be global", llc[other])
    out.add("BELOAD1", "its element is no beam of the mesh", llc[real & axes & (axis < 0)])
    keep = np.flatnonzero(real & axes & (axis >= 0))
    rows = axis[keep].copy()
    whole = ~np.any(l1l2[keep] != 0.0, axis=1)
    outside = np.zeros(len(keep), dtype=bool)
    for k in np.flatnonzero(~whole):
        ends = model.ends[rows[k]].reshape(2, 3)
        length = float(np.linalg.norm(ends[1] - ends[0]))
        l1, l2 = (float(v) for v in l1l2[keep[k]])
        # GeniE writes a point load on a beam as a load over 5 mm, so a short stretch is a real one.
        if l1 < -_SAME * length or l2 < -_SAME * length or l1 + l2 >= length:
            outside[k] = True
            continue
        along = (ends[1] - ends[0]) / length
        at = np.concatenate((ends[0] + l1 * along, ends[1] - l2 * along))
        rows[k] = places.line((int(element[keep[k]]), l1, l2), int(element[keep[k]]), at)
    out.add("BELOAD1", "its loaded length is not on the beam", llc[keep[outside]])
    _put(loads.lines, llc[keep[~outside]], rows[~outside], q[keep[~outside]])


def _read_edge_lines(table: _Rows, model: _Model, places: _Places, loads: _Loads, out: _LeftOut) -> None:
    real = (table.int(1) == 1) & (table.int(2) == 0)
    out.add("BELLO2", "not a real line load", table.int(0)[~real])
    rows, values, cases = [], [], []
    elements = model.element(table.int(4))
    columns = np.stack((table.int(0), elements, _at(model.eltyp, elements, 0), table.int(5), table.int(7)), axis=1)
    given = table.take(np.arange(len(table)), 9, 9)
    for i in np.flatnonzero(real):
        llc, element, eltyp, ndof, line = columns[i].tolist()
        q = given[i, : max(ndof, 0)]
        why = None
        if element < 0:
            why = "its element is not in the mesh"
        elif line == 0 and eltyp in _BEAMS and ndof == 3 * _BEAMS[eltyp] and np.isfinite(q).all():
            row = int(model.axis_of[element])
            if ndof == 9:
                middle, mean = q[3:6], (q[:3] + q[6:]) / 2
                if np.abs(middle - mean).max() > _SAME * max(np.abs(q).max(), 1e-30):
                    why = "a load that is not linear along a three-node beam"
                q = np.concatenate((q[:3], q[6:]))
        elif eltyp in _EDGES and 1 <= line <= len(_EDGES[eltyp]) and ndof == 6 and np.isfinite(q).all():
            a, b = model.nodes[element, list(_EDGES[eltyp][line - 1])]
            row = places.line((element, "edge", line), element, np.concatenate((model.points[a], model.points[b])))
        else:
            why = "a layout other than a beam's or a linear shell edge's"
        if why is not None:
            out.add("BELLO2", why, [llc])
            continue
        rows.append(row)
        values.append(q)
        cases.append(llc)
    if rows:
        _put(loads.lines, np.array(cases), np.array(rows, dtype=np.int64), np.array(values))


def _read_surfaces(table: _Rows, model: _Model, places: _Places, loads: _Loads, out: _LeftOut) -> None:
    llc, lotyp, ndof, element = table.int(0), table.int(1), table.int(5), model.element(table.int(4))
    real = np.isin(lotyp, (1, 2)) & (table.int(2) == 0) & (table.int(3) == 0)
    out.add("BEUSLO", "not a real surface load of the whole thickness", llc[~real])
    eltyp = np.where(element >= 0, model.eltyp[element], 0) if len(model.ids) else np.zeros(len(table), dtype=np.int64)
    shell, solid = np.isin(eltyp, list(_SHELLS)), np.isin(eltyp, list(_SOLIDS))
    out.add("BEUSLO", "its element is no shell or solid of the mesh", llc[real & ~shell & ~solid])

    for kind, (corners, n_nodes) in _SHELLS.items():
        for lot, components in ((1, 1), (2, 3)):
            rows = np.flatnonzero(real & (eltyp == kind) & (lotyp == lot))
            if not len(rows):
                continue
            values = table.take(rows, 8, n_nodes * components).reshape(len(rows), n_nodes, components)
            fits = (ndof[rows] == n_nodes * components) & np.isfinite(values).all(axis=(1, 2))
            out.add("BEUSLO", "its values do not match the element's nodes", llc[rows[~fits]])
            size = np.maximum(np.abs(values).max(axis=(1, 2)), 1e-30)
            linear = np.ones(len(rows), dtype=bool)
            for middle, a, b in _MIDSIDES.get(kind, ()):
                off = np.abs(values[:, middle] - (values[:, a] + values[:, b]) / 2).max(axis=1)
                linear &= ~(off > _SAME * size)
            out.add("BEUSLO", "a load that is not linear along an element's edges", llc[rows[fits & ~linear]])
            keep = fits & linear
            if not keep.any():
                continue
            nodes = model.nodes[element[rows[keep]]][:, list(corners)]
            at = places.face_rows(model, 0, element[rows[keep]], nodes)
            corner = values[keep][:, list(corners)]
            if lot == 1:
                _put(loads.pressures, llc[rows[keep]], at, corner_pressures(corner[:, :, 0]))
            else:
                if len(corners) == 3:
                    corner = np.concatenate((corner, corner[:, :1]), axis=1)
                _put(loads.tractions, llc[rows[keep]], at, corner)

    out.add("BEUSLO", "a surface load by components on a solid", llc[real & solid & (lotyp == 2)])
    pressed = np.flatnonzero(real & solid & (lotyp == 1))
    kinds, which = np.unique(np.stack((eltyp[pressed], table.int(7)[pressed]), axis=1), axis=0, return_inverse=True)
    for k, (kind, code) in enumerate(kinds.tolist()):
        rows = pressed[which.reshape(-1) == k]
        found = _solid_side(kind, code)
        side, slots, corners = found if found else (0, [], [])
        values = table.take(rows, 8, len(slots))
        fits = (ndof[rows] == len(slots)) & np.isfinite(values).all(axis=1) & bool(found)
        why = "its SIDE names no single side of the solid, or its values do not match it"
        out.add("BEUSLO", why, llc[rows[~fits]])
        rows, values = rows[fits], values[fits]
        if not len(rows):
            continue
        size = np.maximum(np.abs(values).max(axis=1), 1e-30)
        linear = np.ones(len(rows), dtype=bool)
        for middle in (m for m in range(len(slots)) if m not in corners):
            mean = (values[:, middle - 1] + values[:, (middle + 1) % len(slots)]) / 2
            linear &= ~(np.abs(values[:, middle] - mean) > _SAME * size)
        out.add("BEUSLO", "a load that is not linear along an element's edges", llc[rows[~linear]])
        rows, corner = rows[linear], values[linear][:, corners]
        nodes = model.nodes[element[rows]]
        face = nodes[:, [slots[c] for c in corners]]
        # A positive pressure pushes into the solid: the face's nodes run so that their normal points there.
        xyz = model.points[face]
        arms = xyz - xyz[:, :1]
        normal = np.cross(arms, np.roll(arms, -1, axis=1)).sum(axis=1)
        inner = model.points[nodes[:, nodes.max(axis=0, initial=-1) >= 0]].mean(axis=1) - xyz.mean(axis=1)
        outward = np.einsum("nd,nd->n", normal, inner) < 0
        face[outward], corner[outward] = face[outward, ::-1], corner[outward, ::-1]
        _put(loads.pressures, llc[rows], places.face_rows(model, side, element[rows], face), corner_pressures(corner))


def _solid_side(eltyp: int, code: int) -> tuple[int, list[int], list[int]] | None:
    """``(side number, its nodes' slots in GELMNT1 order as RLOAD lists them, which of them are corners)``."""
    from ada.fem.formats.sesam.common import sesam_eltype_2_general
    from ada.fem.formats.sesam.node_order import SESAM_ORDER
    from ada.fem.formats.sesam.write.solid_sides import SESAM_SOLID_SIDES, side_of_code

    shape = sesam_eltype_2_general(eltyp)
    side = side_of_code(shape, code)
    if side is None:
        return None
    n_corners = {20: 8, 21: 8, 30: 6, 31: 4, 32: 6, 33: 4}[eltyp]
    slots = [slot - 1 for slot in SESAM_SOLID_SIDES[shape][side - 1]]
    native = SESAM_ORDER.nodes_to_format(shape, list(range(max(max(s) for s in SESAM_SOLID_SIDES[shape]))))
    return side, slots, [k for k, slot in enumerate(slots) if native[slot] < n_corners]


# -------------------------------------------------------------------------------------------------- reactions
def _read_reactions(records, model: _Model) -> tuple[dict[int, tuple[np.ndarray, np.ndarray]], dict[int, set[int]]]:
    """``({result case: (point rows, six components)}, {result case: internal nodes with a record})``."""
    components = {}
    for record in records.iter_records("RDNODREA") if "RDNODREA" in records.type_blocks else ():
        components[int(record[0])] = [int(c) for c in record[2 : 2 + int(record[1])]]
    table = _rows(records, "RVNODREA")
    ires, internal, irrea, itrans = (table.int(c) for c in (0, 1, 2, 4))
    values = np.zeros((len(table), 6))
    for code in np.unique(irrea):
        if int(code) not in components:
            raise ValueError(f"RVNODREA refers to RDNODREA {int(code)}, which the file does not have")
        rows = np.flatnonzero(irrea == code)
        given = table.take(rows, 5, len(components[int(code)]))
        if not np.isfinite(given).all():
            raise ValueError("an RVNODREA record is shorter than its RDNODREA says")
        for k, component in enumerate(components[int(code)]):
            if 1 <= component <= 6:
                values[rows, component - 1] = given[:, k]
    _turn_results(values, internal, itrans, model.transforms)
    at = model.node(internal)
    out, nodes = {}, {}
    cases = np.unique(ires)
    order = np.argsort(ires, kind="stable")
    for case, rows in zip(cases, np.split(order, np.searchsorted(ires[order], cases[1:]))):
        rows = rows[at[rows] >= 0]
        out[int(case)] = (at[rows], values[rows])
        nodes[int(case)] = set(internal[rows].tolist())
    return out, nodes


@dataclass
class _Springs:
    """The springs to ground that can be read: one row each, its node and its stiffness in global axes."""

    nodes: np.ndarray  # internal numbers
    stiffness: np.ndarray  # (n, 6, 6)

    @classmethod
    def of(cls, records, mesh, model: _Model, out: _LeftOut) -> _Springs:
        refs = model.references
        blocks = [b for b in mesh.elements if int(b.elem_info.source_type or 0) == _GROUND_SPRING]
        ids = [np.asarray(b.identifiers, dtype=np.int64) for b in blocks]
        first = [np.asarray(b.node_refs, dtype=np.int64).reshape(len(b.identifiers), -1)[:, 0] for b in blocks]
        ids, internal = (np.concatenate(v) if v else np.zeros(0, dtype=np.int64) for v in (ids, first))
        if not len(ids):
            return cls(internal, np.zeros((0, 6, 6)))
        ref = refs.row(ids)
        left = np.ones(len(ids), dtype=bool)

        def leave_out(which: np.ndarray, why: str) -> None:
            """Count those of ``which`` that no reason before this one has taken."""
            out.add_to_all("GSPR", why, int((left & which).sum()))
            left[which] = False

        turned = (_at(refs.eccno, ref, 0) != 0) | (_at(refs.transno, ref, 0) != 0)
        leave_out(turned, "a spring with an offset or axes of its own")
        # ELTYAD tells variants of an element type apart. All that was compared with a solver's sums have 0 there, and
        # what another number does to a spring's force is not known: such a spring is not taken for an ordinary one.
        described = _Rows(*records.gather_ragged_records("GELMNT1", where_second_word=set(ids.tolist())))
        variant = _at(described.int(3), _Lookup(described.int(1))(ids), 0) != 0
        leave_out(variant, "ELTYAD is not 0: a variant of the element that is not read")
        leave_out(model.node(internal) < 0, "its node is not in the mesh")
        matrices = _rows(records, "MGSPRNG")
        record = _Lookup(matrices.int(0))(refs.material_and_section(ids)[0])
        stiffness, read = np.zeros((len(ids), 6, 6)), np.zeros(len(ids), dtype=bool)
        for size in (3, 6):
            # A record may be padded to whole lines of four; a longer one is no triangle.
            longest = -(-(2 + size * (size + 1) // 2) // 4) * 4
            fits = (_at(matrices.int(1), record, 0) == size) & (_at(matrices.n, record, 0) <= longest)
            rows = np.flatnonzero(left & fits)
            whole, full = _symmetric(matrices, record[rows], size)
            stiffness[rows[whole]], read[rows[whole]] = full, True
        leave_out(~read, "no MGSPRNG matrix read for it")
        for row in np.flatnonzero(read & np.isin(internal, list(model.transforms))):
            turn = np.eye(6)
            for part, matrix in zip((slice(0, 3), slice(3, 6)), model.transforms[int(internal[row])]):
                if matrix is not None:
                    turn[part, part] = matrix
            stiffness[row] = turn @ stiffness[row] @ turn.T
        return cls(internal[read], stiffness[read])

    def forces(self, records, case: int, model: _Model) -> tuple[np.ndarray, np.ndarray, list[LeftOut]]:
        """``(point rows, forces and moments on the structure, what is left out)`` in result case ``case``."""
        if not len(self.nodes):
            return np.zeros(0, np.uint32), np.zeros((0, 6), np.float32), []
        moved = _displacements(records, case, self.nodes, model.transforms)
        # A component that is not in the file matters where the spring has a stiffness for it.
        known = ~(np.isnan(moved) & (self.stiffness != 0.0).any(axis=1)).any(axis=1)
        force = -np.einsum("nij,nj->ni", self.stiffness[known], np.nan_to_num(moved[known]))
        missing = int((~known).sum())
        left_out = [LeftOut("GSPR", missing, "its node's displacement is not in the result")] if missing else []
        return model.node(self.nodes[known]).astype(np.uint32), force.astype(np.float32), left_out


def _displacements(records, case: int, nodes: np.ndarray, transforms: dict) -> np.ndarray:
    """``(len(nodes), 6)``: what ``nodes`` (internal numbers) move by in result case ``case``, in global axes; NaN for
    what the file does not have. Reads their records only."""
    out = np.full((len(nodes), 6), np.nan)
    wanted = set(nodes.tolist())
    got = records.gather_ragged_records("RVNODDIS", where_first_word=case, where_second_word=wanted)
    if got is None or not len(got[0]):
        return out
    components = {}
    for record in records.iter_records("RDNODRES") if "RDNODRES" in records.type_blocks else ():
        components[int(record[0])] = [int(c) for c in record[2 : 2 + int(record[1])]]
    table = _Rows(*got)
    internal, irdva, itrans = (table.int(c) for c in (1, 2, 3))
    given = table.take(np.arange(len(table)), 4, 6)
    values = np.full((len(table), 6), np.nan)
    for code in np.unique(irdva).tolist():
        rows = np.flatnonzero(irdva == code)
        for k, component in enumerate(components.get(code, range(1, 7))[:6]):
            if 1 <= component <= 6:
                values[rows, component - 1] = given[rows, k]
    _turn_results(values, internal, itrans, transforms)
    at = _Lookup(internal)(nodes)
    out[at >= 0] = values[at[at >= 0]]
    return out


def _held_nodes(records, model: _Model) -> set[int]:
    """Internal numbers of the nodes with a fixed (1) or prescribed (2) degree of freedom that an element uses."""
    table = _rows(records, "BNBCD")
    codes = np.nan_to_num(table.take(np.arange(len(table)), 2, 6))
    codes[np.arange(6)[None, :] >= table.int(1)[:, None]] = 0
    held = np.unique(table.int(0)[np.isin(codes.round(), (1, 2)).any(axis=1)])
    used = np.zeros(len(model.points) + 1, dtype=bool)
    used[model.nodes] = True
    used[-1] = False  # -1: no node
    return set(held[used[model.node(held)]].tolist())


def _sums(records, name: str) -> dict[int, tuple[float, ...]]:
    """RSUMLOAD / RSUMREAC: ``{result case: the solver's own six sums about the origin}``."""
    table = _rows(records, name)
    values = table.take(np.arange(len(table)), 2, 6)
    return {
        int(n): tuple(float(v) for v in row)
        for n, complx, row in zip(table.int(0), table.int(1), values)
        if complx == 0 and np.isfinite(row).all()
    }


# ------------------------------------------------------------------------------------------------------ cases
def _merge(terms: list[tuple[int, float]], table: _Table, width: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray]:
    rows, values = [], []
    for llc, factor in terms:
        for at, v in table.get(llc, ()):
            rows.append(at)
            values.append(factor * v)
    if not rows:
        return np.zeros(0, dtype=np.uint32), np.zeros((0, *width), dtype=np.float32)
    return np.concatenate(rows).astype(np.uint32), np.concatenate(values).astype(np.float32)


def _basic_cases(
    records,
    loads: _Loads,
    springs: _Springs,
    model: _Model,
    names: dict,
    combinations: set[int],
    reactions,
    reacting,
    out: _LeftOut,
):
    """``reactions``, ``reacting``: :func:`_read_reactions`. ``(the static cases, the refused ones)``."""
    from ada.fem.formats.sesam.results.structural import read_load_case_map

    load_case_of, irregular = read_load_case_map(records)
    held = _held_nodes(records, model)
    load_sums, reaction_sums = _sums(records, "RSUMLOAD"), _sums(records, "RSUMREAC")
    cases, refused = [], []
    for record in records.iter_records("RDRESREF"):
        n, ieres, icalty, complx = (int(round(record[i])) for i in (0, 2, 3, 4))
        if n in combinations:
            continue
        name = str(names.get(n, ""))
        recipe = irregular.get(n)
        reason = None
        if complx != 0:
            reason = "a harmonic case: its values have a phase"
        elif icalty != 0:
            reason = _ICALTY.get(icalty, f"not a static case (calculation type {icalty})")
        elif recipe is not None and any(phase != 0.0 for _, _, phase in recipe):
            reason = "its load cases have a phase"
        if reason is not None:
            refused.append({"n": n, "name": name, "reason": reason})
            continue
        terms = [(llc, factor) for llc, factor, _ in recipe] if recipe else [(load_case_of.get(n, ieres), 1.0)]
        case = loads.accelerate(StaticCase(n, name), terms, len(model.points))
        case.load_nodes, case.load_values = _merge(terms, loads.nodal, (6,))
        case.line_rows, case.line_values = _merge(terms, loads.lines, (6,))
        case.pressure_faces, case.pressure_values = _merge(terms, loads.pressures, (4,))
        case.traction_faces, case.traction_values = _merge(terms, loads.tractions, (4, 3))
        case.left_out = [item for llc in dict.fromkeys(llc for llc, _ in terms) for item in out.of(llc)]
        if n in reactions:
            at, values = reactions[n]
            case.reaction_nodes, case.reaction_values = at.astype(np.uint32), values.astype(np.float32)
            missing = len(held - reacting[n])
            if missing:
                case.left_out.append(LeftOut("reaction", missing, "a held node with no reaction in the result"))
        elif not held:
            # Nothing holds the model: there is no reaction to miss.
            case.reaction_nodes, case.reaction_values = np.zeros(0, np.uint32), np.zeros((0, 6), np.float32)
        case.spring_nodes, case.spring_values, missing_springs = springs.forces(records, n, model)
        case.left_out += missing_springs
        case.solver_loads, case.solver_reactions = load_sums.get(n), reaction_sums.get(n)
        cases.append(case)
    return cases, refused


def _combinations(records, names: dict, basic: set[int]) -> tuple[list[StaticCombination], list[dict]]:
    from ada.fem.formats.sesam.results.read_sin import read_result_combination_terms

    recipes = read_result_combination_terms(records)
    out, refused = [], []
    done: dict[int, dict[int, float]] = {n: {n: 1.0} for n in basic}

    def flat(n: int, above: tuple[int, ...]) -> dict[int, float]:
        if n in done:
            return done[n]
        recipe = recipes.get(n)
        if recipe is None or n in above:
            raise ValueError(f"its term {n} is not a static case")
        if recipe.complex or any(phase != 0.0 for _, _, phase in recipe.terms):
            raise ValueError("its terms have a phase")
        total: dict[int, float] = {}
        for term, f, _ in recipe.terms:
            for k, v in flat(int(term), (*above, n)).items():
                total[k] = total.get(k, 0.0) + float(f) * v
        done[n] = total
        return total

    for n in sorted(recipes):
        name = str(names.get(n, ""))
        try:
            out.append(StaticCombination(n, name, sorted(flat(n, ()).items())))
        except ValueError as why:
            refused.append({"n": n, "name": name, "reason": str(why)})
    return out, refused


def _units(reader) -> dict | None:
    from ada.fem.formats.sesam.results.result_units import (
        _FORCE_UNITS,
        _LENGTH_UNITS,
        _symbol,
    )

    factors = reader.get_unit_factors()
    if factors is None:
        return None
    length, force = _symbol(factors[0], _LENGTH_UNITS), _symbol(factors[1], _FORCE_UNITS)
    if not length or not force:
        return None
    return {"length": length, "force": force, "length_to_si": factors[0], "force_to_si": factors[1]}


def read_statics(records, reader, mesh, geom: MeshGeometry) -> Statics:
    """The mass, loads and reactions of the superelement ``records`` has active.

    ``records``: an open :class:`~.sin_reader.SinFile`, or anything with its ``type_blocks``, ``iter_records``,
    ``iter_text_records``, ``gather_ragged_records`` (with its filters) and ``gather_keyed_records``. ``reader``: the
    :class:`~.read_sif.SifReader` over the same file, its step-invariant records read; ``mesh`` the mesh it gave, and
    ``geom`` the one the bake draws, made from it.

    A file with no static case gives ``not_covered`` with the reason. Raises ``ValueError`` for reaction records that
    contradict their description, and for a node frame that is not in the file."""
    from ada.fem.formats.sesam.results.case_names import result_case_names
    from ada.fem.formats.sesam.results.read_sin import read_result_combination_terms

    if "RDRESREF" not in records.type_blocks:
        return Statics(not_covered="the file describes no result case (RDRESREF)")
    out = _LeftOut()
    model = _Model.of(mesh, geom, reader.get_nodal_transforms(), _References(reader, mesh))
    _count_eccentricities(reader, mesh, model, out)
    mass, per_length = _element_mass(records, model, geom, out)
    places = _Places(model)
    loads = _read_loads(records, model, places, per_length, out)
    names = result_case_names(records) or {}
    combined = set(read_result_combination_terms(records))
    reactions, reacting = _read_reactions(records, model)
    springs = _Springs.of(records, mesh, model, out)
    cases, refused = _basic_cases(records, loads, springs, model, names, combined, reactions, reacting, out)
    if not cases:
        reasons = sorted({r["reason"] for r in refused})
        return Statics(not_covered="; ".join(reasons) or "the file has no result case")
    combinations, refused_combinations = _combinations(records, names, {c.n for c in cases})
    for combination in combinations:
        if combination.n in reactions:  # a file may store a combination's own results too
            at, values = reactions[combination.n]
            moments = values[:, 3:] + np.cross(model.points[at], values[:, :3])
            total = np.concatenate((values[:, :3].sum(axis=0), moments.sum(axis=0)))
            combination.stored_reactions = tuple(float(v) for v in total)
    mass_nodes, mass_values = _point_masses(records, mesh, model, out)
    statics = Statics(
        units=_units(reader),
        element_mass=mass.astype(np.float32),
        line_elements=np.concatenate(places.elements).astype(np.uint32),
        line_ends=np.concatenate(places.ends).astype(np.float32),
        n_axes=len(model.ends),
        face_elements=np.concatenate(places.face_elements or [np.zeros(0)]).astype(np.uint32),
        face_nodes=np.concatenate(places.faces or [np.zeros((0, 4))]).astype(np.uint32),
        mass_nodes=mass_nodes,
        mass_values=mass_values,
        cases=cases,
        combinations=combinations,
        refused=refused + refused_combinations,
        left_out=out.of(None),
    )
    count_inexact_inertia(statics, geom)
    return statics


__all__ = ["read_statics"]
