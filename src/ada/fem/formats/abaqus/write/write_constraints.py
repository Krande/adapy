from __future__ import annotations

from typing import TYPE_CHECKING

from ada.fem import Constraint, FemSet, Surface

from ..grammar import format_number, render_keyword
from .helper_utils import get_instance_name, render_block
from .write_orientations import csys_str
from .write_surfaces import surface_str

if TYPE_CHECKING:
    from ada import FEM

# Coupling definition:
# https://abaqus-docs.mit.edu/2017/English/SIMACAEKEYRefMap/simakey-r-coupling.htm#simakey-r-coupling


def constraints_str(fem: FEM, written_on_assembly_level: bool):
    if len(fem.constraints.keys()) == 0:
        return "** No Constraints"

    node_surfaces = NodeSurfaces(fem)
    return "\n".join([constraint_str(c, written_on_assembly_level, node_surfaces) for c in fem.constraints.values()])


class NodeSurfaces:
    """The node surfaces the couplings of one FEM are written with, each once: a second coupling on the same node set
    names the surface the first one wrote. ``*Surface`` defines a surface of the part or assembly it stands in, and
    its name must be unique there."""

    def __init__(self, fem: FEM = None):
        self._taken = set() if fem is None else {name.lower() for name in fem.surfaces}
        self._written: dict[str, str] = {}

    def surface(self, constraint: Constraint, on_assembly_level: bool) -> tuple[str, str]:
        """The surface over ``constraint.s_set``, as its name and its ``*Surface`` block (``**`` if already written)."""
        fem_set = constraint.s_set
        set_ref = get_instance_name(fem_set, on_assembly_level).lower()
        written = self._written.get(set_ref)
        if written is not None:
            return written, "**"

        # Named as the set (surfaces and sets are separate namespaces in Abaqus), so the name comes back --
        # ``<constraint>_surf`` read back as a different operand -- unless a surface has that name.
        name = fem_set.name
        if (fem_set.parent is not None and name in fem_set.parent.surfaces) or name.lower() in self._taken:
            base = name = f"{constraint.name}_surf"
            number = 2
            while name.lower() in self._taken:
                name = f"{base}_{number}"
                number += 1
        self._taken.add(name.lower())
        self._written[set_ref] = name
        surface = Surface(name, Surface.TYPES.NODE, None, 1.0, parent=fem_set.parent)
        surface.fem_set = fem_set  # set here, not in the constructor: that lists the surface in the set's refs
        return name, surface_str(surface, on_assembly_level)


def constraint_str(constraint: Constraint, on_assembly_level: bool, node_surfaces: NodeSurfaces = None):
    """One constraint. ``node_surfaces``: the node surfaces already written beside it (:class:`NodeSurfaces`)."""
    if constraint.type == Constraint.TYPES.COUPLING:
        return _coupling(constraint, on_assembly_level, node_surfaces or NodeSurfaces())
    elif constraint.type == Constraint.TYPES.TIE:
        return _tie(constraint, on_assembly_level)
    elif constraint.type == Constraint.TYPES.RIGID_BODY:
        rnode = get_instance_name(constraint.m_set, on_assembly_level)
        elset = get_instance_name(constraint.s_set, on_assembly_level)
        # The name has nowhere else to go: *Rigid Body takes none, so CAE writes it as a comment.
        return render_block(
            "Rigid Body", [("ref node", rnode), ("elset", elset)], (), [f"Constraint: {constraint.name}"]
        )
    elif constraint.type == Constraint.TYPES.MPC:
        return _mpc(constraint, on_assembly_level)
    elif constraint.type == Constraint.TYPES.SHELL2SOLID:
        return _shell2solid(constraint, on_assembly_level)
    elif constraint.type == Constraint.TYPES.EQUATION:
        return _equation(constraint, on_assembly_level)
    else:
        raise NotImplementedError(f"{constraint.type}")


def _equation(constraint: Constraint, on_assembly_level: bool) -> str:
    """``*Equation``: the number of terms, then ``node or set, dof, coefficient`` four terms to a
    line, in the constraint's own order -- the first term is the DOF Abaqus eliminates."""
    terms = constraint.equation_terms or ()
    fields = [
        f"{get_instance_name(ref, on_assembly_level)}, {int(dof)}, {format_number(float(coef))}"
        for ref, dof, coef in terms
    ]
    lines = [str(len(terms))] + [", ".join(fields[i : i + 4]) for i in range(0, len(fields), 4)]
    return render_keyword("Equation", (), lines, [f"Constraint: {constraint.name}"]).rstrip()


#: The sub-keyword a coupling's ``metadata["coupling_type"]`` is written back as. A distributing
#: coupling written out as ``*Kinematic`` is a different constraint -- rigid instead of
#: load-spreading -- so the type the reader saw decides which keyword goes here.
_COUPLING_SUBKEYWORD = {"kinematic": "KINEMATIC", "distributing": "DISTRIBUTING"}


def _coupling(constraint: Constraint, on_assembly_level: bool, node_surfaces: NodeSurfaces):
    dofs = [f" {x[0]}, {x[1]}" if not isinstance(x, int) else f" {x}, {x}" for x in constraint.dofs]
    sub = _COUPLING_SUBKEYWORD.get(constraint.metadata.get("coupling_type"), "KINEMATIC")

    if type(constraint.s_set) is FemSet:
        # *Coupling takes a SURFACE; adapy's coupling holds a node set, so a node surface over it is written.
        surface_ref, add_str = node_surfaces.surface(constraint, on_assembly_level)
    else:
        add_str = "**"
        surface_ref = get_instance_name(constraint.s_set, on_assembly_level)

    params = []
    new_csys_str = ""
    if constraint.csys is not None:
        new_csys_str = "\n" + csys_str(constraint.csys, on_assembly_level)
        # The name as *Orientation defines it (upper-casing it made the reference and the
        # definition two different strings to anything that compares names exactly).
        params = [("Orientation", constraint.csys.name)]

    # The reference node's SET when it is a named set of the model (the name then survives), its
    # node id otherwise.
    m_set = constraint.m_set
    named = isinstance(m_set, FemSet) and m_set.parent is not None and m_set.name in m_set.parent.nsets
    rnode = get_instance_name(m_set if named else m_set.members[0], on_assembly_level)
    params = [("CONSTRAINT NAME", constraint.name), ("REF NODE", rnode), ("SURFACE", surface_ref), *params]
    return (
        f"""** ----------------------------------------------------------------
** Coupling element {constraint.name}
** ----------------------------------------------------------------{new_csys_str}
** COUPLING {constraint.name}
{add_str}
"""
        + render_keyword("COUPLING", params)
        + render_keyword(sub, (), dofs)
    ).rstrip()


def _mpc(constraint, on_assembly_level: bool):
    """``*MPC``: the type and two nodes a line, the i-th node of ``m_set`` with the i-th of ``s_set``.

    One master with several slaves is one line a slave, the **slave first**: Abaqus eliminates the dofs of the first
    node on the line, and a node can be eliminated once only, so the master repeated in first place is refused. (A
    line of one master and one slave keeps the order it has always had and the reader takes: for the two-node types
    the relation is the same either way.) Any other two lengths pair no nodes."""
    mpc_type = constraint.mpc_type
    m_members = constraint.m_set.members
    s_members = constraint.s_set.members
    if len(m_members) == 1 and len(s_members) > 1:
        pairs = [(s, m_members[0]) for s in s_members]
    elif len(m_members) == len(s_members):
        pairs = list(zip(m_members, s_members))
    else:
        raise ValueError(
            f"abaqus writer: MPC {constraint.name!r} has {len(m_members)} master and {len(s_members)} slave nodes; "
            "it takes one master, or as many masters as slaves"
        )
    mpc_vars = [
        f" {mpc_type},{get_instance_name(a, on_assembly_level):>8},{get_instance_name(b, on_assembly_level):>8}"
        for a, b in pairs
    ]
    return render_block("MPC", (), mpc_vars or [""], [f"Constraint: {constraint.name}"])


def _shell2solid(constraint, on_assembly_level: bool):
    # by instance at assembly level, as every other constraint names its sides: a bare part set name there names
    # nothing ("'edge'", the reader's KeyError, measured)
    mname = get_instance_name(constraint.m_set, on_assembly_level)
    sname = get_instance_name(constraint.s_set, on_assembly_level)
    params = [("constraint name", constraint.name)]
    if constraint.influence_distance is not None:
        params.append(("influence distance", format_number(constraint.influence_distance)))
    return render_block("Shell to Solid Coupling", params, [f"{mname}, {sname}"], [f"Constraint: {constraint.name}"])


def _tie(constraint: Constraint, on_assembly_level: bool) -> str:
    """``*Tie``. The data line is ``secondary, main`` -- the **dependent** surface first.

    So it is ``s_set`` that goes first, not ``m_set``. Writing ``m_set, s_set`` here (which this
    did) exchanged the two sides of every tie adapy writes, and matched the reader's mirror-image
    mistake exactly, so the round trip agreed with itself and no test could see it. See the note
    on constraint sides in :func:`ada.fem.formats.abaqus.read.reader.get_constraints_from_inp`.

    At assembly level a part's surface is named by its instance (``instance.surface``): its bare name names nothing.
    """
    num = 80
    name = constraint.name
    params = [("name", name), ("adjust", constraint.metadata.get("adjust", "no"))]
    if constraint.pos_tol is not None:
        params.append(("position tolerance", format_number(constraint.pos_tol)))

    coupl_text = "**" + num * "-" + """\n** COUPLING {}\n""".format(name) + "**" + num * "-" + "\n"
    secondary = get_instance_name(constraint.s_set, on_assembly_level)
    main = get_instance_name(constraint.m_set, on_assembly_level)
    return coupl_text + render_block("Tie", params, [f"{secondary}, {main}"], [f"Constraint: {name}"])
