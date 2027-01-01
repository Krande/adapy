from __future__ import annotations

from itertools import groupby
from typing import Dict, List

from ada.api.nodes import Node
from ada.config import logger
from ada.fem import FEM, Bc, Constraint, FemSet
from ada.fem.formats.utils import str_to_int

from ..write.write_bcs import ALL_DOFS, FREE, PRESCRIBED, RETAINED, SUPERNODE_SET_NAME
from . import cards
from .read_loads import SESAM_LOAD_CASE, prescribed_magnitudes


def get_constraints(bulk_str, fem: FEM) -> Dict[str, Constraint]:
    """The BLDEP records -> the equations (see :func:`equations_from_bldep`) and one coupling
    per independent (master) node of the rigid links.

    A coupling is back on the deck's own node sets where it can be: the master on a node set
    holding just that node, the dependent nodes on the set whose TDSETNAM names the coupling
    (``write_sets.CONSTRAINT_TAG``, what adapy's writer puts on it), else on a set holding
    exactly them. Only what no set matches gets a generated ``co<master>_m`` / ``_s`` set.
    The coupling takes its name from that comment too, else ``co<master>``. ``fem.sets``
    must already hold the deck's sets.
    """
    con_map = [m.groupdict() for m in cards.re_bldep.finditer(bulk_str)]
    tagged = _constraint_sets(bulk_str, fem)
    rigid = [d for d in con_map if _is_rigid_link(d, fem)]
    constraints: Dict[str, Constraint] = {}
    for c in equations_from_bldep([d for d in con_map if not _is_rigid_link(d, fem)], fem, tagged, bulk_str):
        constraints[c.name] = c
    if not rigid:
        return constraints
    sets = _SetsByNodes(fem, tagged)
    # A coupling named on its dependent-node set takes the links into that set first: two
    # couplings on one reference node write their links under the same master, and grouping
    # by master alone merged them into one.
    ends = [(str_to_int(d["master"]), str_to_int(d["slave"])) for d in rigid]
    links_into: dict[int, list[int]] = {}
    if tagged:
        for i, (_, slave) in enumerate(ends):
            links_into.setdefault(slave, []).append(i)
    taken: set[int] = set()
    for name, fs in tagged:
        nodes = _set_nodes(fs)
        own = sorted(i for n in nodes for i in links_into.get(n, ()) if i not in taken)
        masters = {ends[i][0] for i in own}
        if name in constraints or len(masters) != 1 or len(own) != len(nodes - masters):
            continue
        constraints[name] = grab_constraint(masters.pop(), [rigid[i] for i in own], fem, sets, (name, fs))
        taken.update(own)
    left = sorted((i for i in range(len(rigid)) if i not in taken), key=lambda i: ends[i][0])
    for m, links in groupby(left, key=lambda i: ends[i][0]):
        c = grab_constraint(m, [rigid[i] for i in links], fem, sets)
        constraints[c.name] = c
    return constraints


class _SetsByNodes:
    """The deck's sets by the nodes they hold: comparing every coupling's nodes with every set's
    took the number of couplings times that of the sets."""

    def __init__(self, fem: FEM, tagged: list[tuple[str, FemSet]]):
        self.fem = fem
        self.tagged = tagged
        self.tagged_by_name: dict[str, list[FemSet]] = {}
        # By the hash of the node ids, and compared on a hit: the ids of every set are a lot to keep.
        self._tagged: dict[int, list[int]] = {}
        for i, (name, fs) in enumerate(tagged):
            self.tagged_by_name.setdefault(name, []).append(fs)
            self._tagged.setdefault(hash(frozenset(_set_nodes(fs))), []).append(i)
        self._index_nsets()

    def _index_nsets(self) -> None:
        self._nsets: dict[int, list[FemSet]] = {}
        for fs in self.fem.sets.sets:
            if fs.type == "nset":
                self._nsets.setdefault(hash(frozenset(_set_nodes(fs))), []).append(fs)

    def nset(self, nodes: set[int]) -> FemSet | None:
        """The first node set that holds exactly ``nodes``."""
        return next((fs for fs in self._nsets.get(hash(frozenset(nodes)), ()) if _set_nodes(fs) == nodes), None)

    def tagged_on(self, dependent: set[int], master: int) -> tuple[str, FemSet] | None:
        """The first set named for a constraint that holds ``dependent``, with or without the master."""
        both = dependent | {master}
        hits = {i for nodes in (both, both - {master}) for i in self._tagged.get(hash(frozenset(nodes)), ())}
        return next((self.tagged[i] for i in sorted(hits) if _set_nodes(self.tagged[i][1]) | {master} == both), None)

    def add(self, fs: FemSet) -> FemSet:
        into_another = fs.name in self.fem.sets.nodes
        self.fem.add_set(fs)
        if into_another:  # its members went into the set of that name
            self._index_nsets()
        else:
            self._nsets.setdefault(hash(frozenset(_set_nodes(fs))), []).append(fs)
        return fs


def _constraint_sets(bulk_str, fem: FEM) -> list[tuple[str, FemSet]]:
    """``(constraint name, set)`` for every TDSETNAM carrying a constraint comment."""
    from ..write.write_sets import CONSTRAINT_TAG
    from .read_sets import text_record

    out = []
    by_name: dict[str, list[FemSet]] = {}
    for fs in fem.sets.sets:
        by_name.setdefault(fs.name, []).append(fs)
    for m in cards.re_setnames.finditer(bulk_str):
        set_name, comments = text_record(m.groupdict(), "set_name")
        names = [c[len(CONSTRAINT_TAG) :].strip() for c in comments if c.startswith(CONSTRAINT_TAG)]
        if not names:
            continue
        out += [(name, fs) for name in names for fs in by_name.get(set_name, ())]
    return out


def _set_nodes(fs: FemSet) -> set[int]:
    if fs.type == "nset":
        return {n.id for n in fs.members}
    return {n.id for el in fs.members for n in el.nodes}


def _dependent_dofs(d: dict) -> list[int]:
    """The s(i) of a BLDEP record's NDEP triplets."""
    return [s for s, _, _ in _bldep_terms(d)]


def grab_constraint(
    master: int, data: list[dict], fem: FEM, sets: _SetsByNodes, named: tuple[str, FemSet] | None = None
) -> Constraint:
    """The coupling of ``master`` that the links ``data`` are, on the sets of ``sets`` that hold its nodes.
    ``named``: the name and dependent set it was found by, if it was."""
    m_node = fem.nodes.from_id(master)
    slaves = [fem.nodes.from_id(str_to_int(d["slave"])) for d in data]
    slave_ids = {n.id for n in slaves}
    dofs = sorted({s for d in data for s in _dependent_dofs(d)})

    # The set may hold the master too: a coupling's reference node can't depend on itself,
    # so the writer leaves it out of BLDEP (write_constraints.coupling_records).
    if named is None or _set_nodes(named[1]) | {master} != slave_ids | {master}:
        named = sets.tagged_on(slave_ids, master)
    name, s_set = named if named is not None else (f"co{master}", None)
    if s_set is None:
        s_set = sets.nset(slave_ids)
    if s_set is None:
        s_set = sets.add(FemSet(f"co{master}_s", slaves, "nset"))
    # The reference-node set the writer named the coupling on, else the first holding just it.
    own = [fs for fs in sets.tagged_by_name.get(name, ()) if fs is not s_set and fs.type == "nset"]
    m_set = next((fs for fs in own if _set_nodes(fs) == {master}), None) or sets.nset({master})
    if m_set is None:
        m_set = sets.add(FemSet(f"co{master}_m", [m_node], "nset"))

    # BLDEP writes a rigid body over an element region exactly as a coupling; the region being
    # elements is what tells them apart (write_constraints.bldep_records).
    con_type = Constraint.TYPES.RIGID_BODY if s_set.type == "elset" else Constraint.TYPES.COUPLING
    return Constraint(name, con_type, m_set, s_set, dofs=dofs or None, parent=fem)


def _bldep_terms(d: dict) -> list[tuple[int, int, float]]:
    """A BLDEP record's ``(slave dof, master dof, beta)`` triplets, each padded to a line of
    four (a "Not Used" field, manual 8.2.1) or not."""
    vals = [float(x) for x in d["bulk"].split()]
    n = str_to_int(d["ndep"])
    k = 4 if len(vals) >= 4 * n else 3
    return [(int(vals[k * i]), int(vals[k * i + 1]), vals[k * i + 2]) for i in range(n)]


def _is_rigid_link(d: dict, fem: FEM) -> bool:
    """Whether a BLDEP record is the rigid arm a coupling writes (``write_constraints._bldep``):
    the slave's three translations following the master's translation plus its rotation
    about the lever arm between them. Anything else is a general linear dependency, which is
    what an ``*Equation`` is."""
    from ada.fem.common import LinDep

    slave = fem.nodes.from_id(str_to_int(d["slave"]))
    master = fem.nodes.from_id(str_to_int(d["master"]))
    got = {(s, m): b for s, m, b in _bldep_terms(d)}
    want = {(s, m): b for s, m, b in LinDep(master.p, slave.p).to_integer_list()}
    # The slave rotations a coupling holds follow the master's one to one (GeniE's 12-term
    # record for a rotation dependent link; ``write_constraints.coupling_records``).
    want.update({(r, r): 1.0 for r in (4, 5, 6) if (r, r) in got})
    if got.keys() != want.keys():
        return False
    # GCOORD holds nine significant digits, so the lever arm read back is the written one
    # to about that; the betas are compared no closer.
    scale = max(1.0, *(abs(b) for b in want.values()))
    return all(abs(got[k] - want[k]) <= 1e-7 * scale for k in want)


def equations_from_bldep(
    records: list[dict], fem: FEM, tagged: list[tuple[str, FemSet]] = (), bulk_str=""
) -> list[Constraint]:
    """General BLDEP records back as ``*Equation`` constraints.

    ``u(s, d) = sum_i beta_i u(m_i, d_i)`` is the equation ``1 u(s, d) - sum_i beta_i u(m_i,
    d_i) = 0`` with the dependent term first, which is the term Abaqus eliminates. The terms
    of one dependent dof are gathered over every record naming it, in file order.

    An equation named on its eliminated node's TDNODE (``write_sets.EQUATION_TAG``) comes back
    as that equation: the dependent dofs carrying one name are one equation over node sets,
    a term being the set named for it (``write_sets.CONSTRAINT_TAG``) whose nodes, in order,
    are that term's nodes. Its operands are what an Abaqus-read equation's are: the first
    two terms, a node term as the one-node set ``<name>_s`` / ``<name>_m``. Anything else
    is one equation per dependent dof on node terms, named ``eq<node>_<dof>``.
    """
    eqs: dict[tuple[int, int], list] = {}
    for d in records:
        slave = fem.nodes.from_id(str_to_int(d["slave"]))
        master = fem.nodes.from_id(str_to_int(d["master"]))
        for s_dof, m_dof, beta in _bldep_terms(d):
            terms = eqs.setdefault((slave.id, s_dof), [(slave, s_dof, 1.0)])
            terms.append((master, m_dof, -beta))

    by_name: dict[str, list[tuple[int, int]]] = {}
    for key, name in _equation_names(bulk_str).items():
        if key in eqs:
            by_name.setdefault(name, []).append(key)
    out = []
    done: set = set()
    for name, keys in by_name.items():
        con = _named_equation(name, [eqs[k] for k in keys], [fs for n, fs in tagged if n == name], fem)
        if con is not None:
            out.append(con)
            done.update(keys)
    for (sid, s_dof), terms in eqs.items():
        if (sid, s_dof) in done:
            continue
        s_set = FemSet(f"eq{sid}_{s_dof}_s", [terms[0][0]], "nset")
        # The operands an Abaqus-read equation carries: the eliminated node and the next one.
        m_set = FemSet(f"eq{sid}_{s_dof}_m", [terms[1][0]], "nset")
        out.append(
            Constraint(f"eq{sid}_{s_dof}", Constraint.TYPES.EQUATION, m_set, s_set, equation_terms=terms, parent=fem)
        )
    return out


def _equation_names(bulk_str: str) -> dict[tuple[int, int], str]:
    """``{(node, dof): equation name}`` from the TDNODE comments the writer leaves."""
    from ..write.write_sets import EQUATION_TAG
    from .read_sets import text_record

    out = {}
    for m in cards.re_tdnode.finditer(bulk_str):
        d = m.groupdict()
        _, comments = text_record(d, "text")
        for c in comments:
            if c.startswith(EQUATION_TAG):
                dof, _, name = c[len(EQUATION_TAG) :].strip().partition(" ")
                out[(str_to_int(d["nodeno"]), int(dof))] = name.strip()
    return out


def _named_equation(name: str, groups: list[list], sets: list[FemSet], fem: FEM) -> Constraint | None:
    """One equation from the dependent-dof ``groups`` it was written as (one per node of its
    set terms), or ``None`` when they do not line up as one."""
    shape = [(dof, coef) for _, dof, coef in groups[0]]
    if any([(dof, coef) for _, dof, coef in g] != shape for g in groups):
        return None
    terms = []
    for k, (dof, coef) in enumerate(shape):
        column = [g[k][0].id for g in groups]
        fs = next((s for s in sets if s.type == "nset" and [n.id for n in s.members] == column), None)
        if fs is not None:
            terms.append((fs, dof, coef))
        elif len(set(column)) == 1:
            terms.append((groups[0][k][0], dof, coef))
        else:
            return None

    def operand(ref, suffix: str) -> FemSet:
        return ref if isinstance(ref, FemSet) else FemSet(f"{name}_{suffix}", [ref], "nset", parent=fem)

    s_set = operand(terms[0][0], "s")
    m_set = operand(terms[1][0], "m") if len(terms) > 1 else s_set
    return Constraint(name, Constraint.TYPES.EQUATION, m_set, s_set, equation_terms=terms, parent=fem)


def get_bcs(bulk_str, fem: FEM) -> List[Bc]:
    """The BNBCD block -> ada ``Bc`` objects, plus the retained (supernode) node set.

    FIX code 4 is not a boundary condition — it declares a DOF part of the superelement's
    external interface, the thing Presel matches against the assembly — so it does not come
    back as a ``Bc``. It comes back as a node set named
    :data:`~ada.fem.formats.sesam.write.write_bcs.SUPERNODE_SET_NAME`, which is exactly the
    name the writer's convention picks up: a Sesam -> ada -> Sesam round trip keeps the
    interface with no caller action. See :func:`add_supernode_set`.

    BNBCD is per node, and a ``Bc`` is on a node set, so the nodes are grouped back: see
    :func:`group_bcs`. ``fem.sets`` must already hold the deck's sets.

    A DOF with FIX code 2 is *prescribed*, and its value is on a BNDISPL record in a load case,
    not on BNBCD: the two cards are one statement, measured against Sestra. So the records are
    paired with the deck's BNDISPL block here (:func:`read_loads.prescribed_magnitudes`) and the
    value lands in ``Bc.magnitudes`` -- without which a settlement read back as a rigid support.
    """
    retained: dict[int, tuple[int, ...]] = {}
    # Once, not per record: a node-by-node scan of every constraint's sets per BNBCD record was
    # 2.4M Node comparisons on a 3200-support superelement.
    constrained = _constrained_node_ids(fem)
    records = [
        nd
        for nd in (grab_bc(m, fem, retained, constrained) for m in cards.re_bnbcd.finditer(bulk_str))
        if nd is not None
    ]
    # At a transformed node (BNDOF) the codes and values are in its frame: the Bc gets that frame as its csys.
    from .node_frames import node_frames

    bcs = group_bcs(fem, prescribed_magnitudes(records, bulk_str), node_frames(bulk_str))
    add_supernode_set(fem, retained)
    return bcs


def group_bcs(fem: FEM, fixed: list[tuple[Node, tuple, tuple, str | None]], frames: dict | None = None) -> List[Bc]:
    """``Bc`` objects for ``(node, constrained dofs, magnitudes, load case)``, one per named node
    set where the deck has one.

    Every BNBCD record used to become a ``Bc`` of its own on a generated one-node set
    (``bc<id>_set``), so a boundary condition on a named set came back as one per node, on
    sets nobody named. Now the nodes sharing a DOF pattern are covered by the deck's own node
    sets: one set holding exactly those nodes if there is one, else the largest sets whose
    members all carry that pattern and no node already covered (ties in file order). Only
    the nodes no named set covers fall back to a ``Bc`` each, as before.

    The pattern is the DOFs *and* their prescribed magnitudes *and* the load case those came
    from (``read_loads.SESAM_LOAD_CASE``): one ``Bc`` carries one magnitude per DOF, so two
    nodes settling by different amounts cannot share one however alike their DOFs are.
    """
    # ``frames``: ``{node id: (TRANSNO, C)}`` of the transformed nodes (BNDOF); their codes are in that frame, so the
    # frame is part of the pattern and the Bc takes it as its csys.
    from .node_frames import csys_of

    frames = frames or {}
    csys_cache: dict = {}
    by_pattern: dict[tuple, list[Node]] = {}
    for node, dofs, magnitudes, load_case in fixed:
        transno = frames[node.id][0] if node.id in frames else 0
        by_pattern.setdefault((dofs, magnitudes, load_case, transno), []).append(node)
    # A node prescribed in several load cases carries one pattern per case.
    patterns_of: dict[int, set] = {}
    for key, nodes in by_pattern.items():
        for node in nodes:
            patterns_of.setdefault(node.id, set()).add(key)

    nsets = [fs for fs in fem.sets.sets if fs.type == "nset" and len(fs) > 0]
    bcs = []
    # Sesam has no name for a boundary condition, so it takes its set's name.
    taken = {b.name for b in fem.bcs}
    for pattern, nodes in by_pattern.items():
        dofs, magnitudes, load_case, transno = pattern
        csys = csys_of(csys_cache, fem, transno, frames[nodes[0].id][1]) if transno else None
        ids = {n.id for n in nodes}
        candidates = [fs for fs in nsets if all(pattern in patterns_of.get(mid, ()) for mid in fs.member_ids)]
        exact = [fs for fs in candidates if set(fs.member_ids) == ids]
        chosen = exact[:1]
        if not chosen:
            covered: set[int] = set()
            for fs in sorted(candidates, key=lambda x: -len(x.members)):
                members = set(fs.member_ids)
                if members & covered:
                    continue
                chosen.append(fs)
                covered |= members
        for fs in chosen:
            name = fs.name if fs.name not in taken else f"{fs.name}_bc{len(taken)}"
            taken.add(name)
            bc = _bc(name, fs, dofs, magnitudes, load_case, fem, csys)
            for m in fs.members:
                m.bc = m.bc if getattr(m, "bc", None) is not None and m.bc in bcs else bc
            bcs.append(bc)
        covered = {m.id for fs in chosen for m in fs.members}
        for node in nodes:
            if node.id in covered:
                continue
            existing = fem.sets.nodes.get(f"bc{node.id}_set")
            fem_set = existing if existing is not None else fem.sets.add(FemSet(f"bc{node.id}_set", [node], "nset"))
            name = f"bc{node.id}" if f"bc{node.id}" not in taken else f"bc{node.id}_{load_case}"
            taken.add(name)
            bc = _bc(name, fem_set, dofs, magnitudes, load_case, fem, csys)
            node.bc = node.bc if getattr(node, "bc", None) is not None and node.bc in bcs else bc
            bcs.append(bc)
    return bcs


def _bc(name: str, fem_set: FemSet, dofs: tuple, magnitudes: tuple, load_case: str | None, fem: FEM, csys=None) -> Bc:
    """One ``Bc``, with the load case a prescribed displacement came from in its metadata.

    ``magnitudes`` is all ``None`` for an ordinary support, which is what ``Bc`` fills in when
    given none at all, so nothing changes for a deck with no BNDISPL record.
    """
    bc = Bc(name, fem_set, list(dofs), magnitudes=list(magnitudes), parent=fem, csys=csys)
    if load_case is not None:
        bc.metadata[SESAM_LOAD_CASE] = load_case
    return bc


def _constrained_node_ids(fem: FEM) -> set[int]:
    """The ids of the nodes in any constraint's master or slave set (a FEM's node ids are unique)."""
    return {
        m.id
        for c in fem.constraints.values()
        for fs in (c.m_set, c.s_set)
        if isinstance(fs, FemSet) and fs.type == "nset"
        for m in fs.members
    }


def grab_bc(
    match, fem: FEM, retained: dict[int, tuple[int, ...]] | None = None, constrained: set[int] | None = None
) -> tuple[Node, tuple[int, ...], tuple[int, ...]] | None:
    """One BNBCD record -> ``(node, constrained dofs, prescribed dofs)``, or ``None`` when the
    record declares no constraint.

    The prescribed DOFs are the subset carrying FIX code 2, i.e. the ones whose *value* is on a
    BNDISPL record; :func:`read_loads.prescribed_magnitudes` pairs the two.

    ``retained``, when given, collects ``{node id: (dof, ...)}`` for the DOFs carrying FIX
    code 4. They are gathered before the constraint check below so that a constraint-attached
    node does not lose the flag: retained and dependent are orthogonal statements about
    different DOFs of the same node, even though this writer never emits both.

    ``None`` is returned for a node attached to a constraint (as before — BLDEP owns it),
    and now also for a node whose record holds nothing but codes 0 (free) and 4 (retained).
    Such a node has no boundary condition at all, and the empty ``Bc`` + one-node
    ``bc<id>_set`` it used to get were pure noise: this project's deck has 58 supernodes,
    a large model would have thousands. The set is therefore created only after that
    decision, never before it.
    """
    d = match.groupdict()
    node = fem.nodes.from_id(str_to_int(d["nodeno"]))

    dofs = []
    retained_dofs = []
    prescribed_dofs = []
    for i, c in enumerate(d["content"].replace("\n", "").split()):
        bc_sestype = str_to_int(c.strip())
        if bc_sestype == RETAINED:
            retained_dofs.append(i + 1)
            continue
        if bc_sestype == FREE:
            continue
        # Codes 1 (fixed), 2 (prescribed) and 3 (linearly dependent) all land as an
        # ordinary dof of the Bc, unchanged from before.
        if bc_sestype == PRESCRIBED:
            prescribed_dofs.append(i + 1)
        dofs.append(i + 1)

    if retained is not None and retained_dofs:
        retained[node.id] = tuple(retained_dofs)

    if constrained is None:
        constrained = _constrained_node_ids(fem)
    if node.id in constrained:
        return None

    if not dofs:
        return None

    return node, tuple(dofs), tuple(prescribed_dofs)


def add_supernode_set(fem: FEM, retained: dict[int, tuple[int, ...]]) -> FemSet | None:
    """Put every node that carried FIX code 4 into a node set named ``SESAM_SUPERNODES``.

    That name is the writer's convention (``write_bcs.retained_dofs_from_convention``), so
    the set alone closes the round trip: read a deck, write it back, and the same nodes come
    out with code 4 again.

    **Partial patterns.** The convention retains *all six* DOFs of every member, so the set
    cannot express a record like ``4 4 4 0 0 0``. The choice made here is to create the set
    regardless and warn, rather than to skip it or to invent an alternative carrier:

    * Dropping the set — the "only use it when every node is all six" option — loses the
      interface entirely for such a deck, which is the very defect this function fixes. A
      widened DOF pattern still gives a deck Presel can connect; no set at all does not.
    * The writer's only per-DOF channel is ``metadata["sesam_retained_dofs"]``, a *to_fem
      argument*, not model state. The reader cannot fill it, so "fall back to something
      explicit" would mean inventing set names the writer does not know about and that
      therefore need caller action anyway.

    So the widening happens, but loudly rather than silently: a warning names the affected
    nodes and the DOFs they actually carried. The per-DOF detail itself is *not* preserved —
    that is the honest limit of this round trip, and the warning says so.

    ``None`` when nothing was retained. An existing set of that name (a deck written by ada
    carries it as GSETMEMB, and ``get_sets`` runs first) is extended with whatever is
    missing rather than duplicated.
    """
    if not retained:
        return None

    partial = {nid: dofs for nid, dofs in sorted(retained.items()) if dofs != ALL_DOFS}
    if partial:
        from ..write.write_bcs import RETAINED_BY_NODE_KEY

        shown = list(partial.items())[:10]
        fem.metadata[RETAINED_BY_NODE_KEY] = {nid: tuple(dofs) for nid, dofs in partial.items()}
        logger.info(
            "sesam reader: %s of %s nodes with BNBCD FIX code 4 are retained on fewer than all six dofs, "
            "e.g. %s. They are put in the node set %s, and their dofs are kept on the model "
            "(metadata %r) so the writer retains exactly those.",
            len(partial),
            len(retained),
            ", ".join(f"node {nid}: dofs {list(dofs)}" for nid, dofs in shown),
            SUPERNODE_SET_NAME,
            RETAINED_BY_NODE_KEY,
        )
    else:
        logger.info(
            "sesam reader: %s nodes carry BNBCD FIX code 4 on all six dofs; they are the "
            "superelement's external interface and come back as the node set %s.",
            len(retained),
            SUPERNODE_SET_NAME,
        )

    nodes = [fem.nodes.from_id(nid) for nid in sorted(retained)]
    try:
        fem_set = fem.sets.get_nset_from_name(SUPERNODE_SET_NAME)
    except ValueError:
        fem_set = fem.sets.add(FemSet(SUPERNODE_SET_NAME, nodes, "nset", parent=fem))
    else:
        existing = {mem.id for mem in fem_set.members}
        missing = [n for n in nodes if n.id not in existing]
        if missing:
            fem_set.add_members(missing)

    return fem_set
