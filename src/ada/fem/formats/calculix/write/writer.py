from __future__ import annotations

from dataclasses import dataclass, field
from operator import attrgetter
from typing import TYPE_CHECKING, NamedTuple

from ada.api.containers import Nodes
from ada.config import logger
from ada.core.utils import NewLine, get_current_user
from ada.fem import Bc, FemSection, FemSet, Load
from ada.fem.exceptions import IncompatibleElements
from ada.fem.formats.abaqus.write.write_bc import abaqus_bc_type
from ada.fem.formats.abaqus.write.write_sections import (
    eval_general_properties,
    shell_section_str,
    solid_section_str,
)
from ada.fem.formats.utils import (
    append_suffix,
    get_fem_model_from_assembly,
    report_unwritten_beam_ecc,
)

from ..compatibility import check_compatibility
from .templates import main_header_str
from .write_constraints import constraints_str
from .write_contact import contact_str
from .write_elements import elements_str
from .write_loads import STAGE
from .write_steps import steps_str

if TYPE_CHECKING:
    from ada import Assembly, Part
    from ada.fem import Interaction, Surface


CCX_ECC_WHY = (
    "a beam end offset (a flush stiffener, or an explicit e1/e2) is not written: CalculiX has no beam "
    "section offset and the deck has no MPC for it, so the member sits on its node line"
)


def to_fem(assembly: Assembly, name, analysis_dir, metadata=None, model_data_only=False):
    """Write a Calculix input file stack"""

    from ada.fem.cavities import refuse_fluid_cavities

    check_compatibility(assembly)
    refuse_fluid_cavities(assembly, "calculix")
    report_unwritten_pretension(assembly)
    report_unwritten_beam_ecc(get_fem_model_from_assembly(assembly).fem, "calculix writer", CCX_ECC_WHY)

    inp_file = append_suffix(analysis_dir / name, ".inp")

    p = get_fem_model_from_assembly(assembly)
    steps = all_steps(assembly)
    from ada.fem.frames import in_global_axes_or_refuse

    bcs = in_global_axes_or_refuse(list(p.fem.bcs) + list(assembly.fem.bcs), "calculix")
    check_conflicting_bcs(bcs, steps)
    point_masses = PointMasses.of(p.fem)
    deck = DeckContext.of(p, steps, bcs, point_masses)

    with open(inp_file, "w") as f:
        # Header
        f.write(main_header_str.format(username=get_current_user()))

        # Part level information
        f.write(nodes_str(p.fem.nodes) + "\n")
        f.write(elements_str(p.fem.elements, report_locking=len(steps) > 0).strip() + "\n")
        if point_masses.text:
            f.write(point_masses.text + "\n")
        point_springs = springs_str(p.fem, point_masses.next_id)
        if point_springs:
            f.write(point_springs + "\n")
        if deck.u1_elements:
            f.write("*USER ELEMENT,TYPE=U1,NODES=2,INTEGRATION POINTS=2,MAXDOF=6\n")
        f.write(elsets_str(p.fem.elsets) + "\n")
        f.write(elsets_str(assembly.fem.elsets) + "\n")
        if deck.grav_elset_str:
            f.write(deck.grav_elset_str + "\n")
        f.write(nsets_str(p.fem.nsets) + "\n")
        f.write(nsets_str(assembly.fem.nsets) + "\n")
        f.write(solid_sec_str(p) + "\n")
        f.write(shell_sec_str(p) + "\n")
        f.write(beam_sec_str(p, report=len(steps) > 0) + "\n")

        # Assembly Level information
        u1_materials = {el.fem_sec.material.name for el in p.fem.elements.lines if el.id in deck.u1_elements}
        f.write("\n".join([material_str(mat, mat.name in u1_materials) for mat in deck_materials(p)]) + "\n")
        f.write(constraints_str(p, assembly) + "\n")
        contact = contact_str(p, assembly, steps)
        if contact:
            f.write(contact + "\n")
        ampl = amplitudes_str([p.fem, assembly.fem])
        if ampl:
            f.write(ampl + "\n")
        f.write("\n".join([bc_str(x) for x in bcs]) + "\n")
        if deck.temperature_reference is not None:
            from .write_loads import ccx_number

            have = p.fem.nsets.get(TEMPERATURE_NSET)
            if have is None:
                newline = NewLine(15)
                ids = " ".join(f"{n.id}," + next(newline) for n in p.fem.nodes).rstrip()[:-1]
                f.write(f"*Nset, nset={TEMPERATURE_NSET}\n {ids}\n")
            elif {id(n) for n in have.members} != {id(n) for n in p.fem.nodes}:
                # one read back from a deck this writer wrote is every node, and is written with the model's sets
                raise ValueError(f"calculix writer: the model has a node set {TEMPERATURE_NSET!r} of some nodes only")
            ref = ccx_number(deck.temperature_reference)
            f.write(f"*Initial conditions, type=temperature\n {TEMPERATURE_NSET}, {ref}\n")
        # A model with no analysis step is still a deck worth writing -- it simply has no
        # *STEP block. ``ada convert --to calculix`` produces exactly that (a conversion
        # carries geometry and mesh, not an analysis), and the abaqus writer already guards
        # the same way.
        if len(steps) > 0:
            f.write(steps_str(steps, deck))
        else:
            f.write("** No steps\n")

    logger.info(f'Created a Calculix input deck at "{analysis_dir}"')


class MassElement(NamedTuple):
    """One ccx mass element: its id, its node's, and its mass."""

    id: int
    node_id: int
    mass: float


@dataclass(frozen=True)
class PointMasses:
    """The point masses as the deck holds them."""

    #: Their keyword blocks, or nothing.
    text: str
    #: The first element id the deck has not used.
    next_id: int
    #: Each mass's ccx elements, one a node, by the mass's own id, which its first node's element has.
    elements: dict[int | None, list[MassElement]]

    @staticmethod
    def of(fem) -> PointMasses:
        """The point masses as ccx's mass elements: ``*ELEMENT, TYPE=MASS`` on each node, ``*MASS`` on their element set
        (CalculiX 2.23 manual 6.2.40, 7.75). The first node's element takes the mass's own id, so the mass's element set
        (``<name>_set``) names an element of the deck; the others take ids past the model's. ccx's mass element is
        isotropic and translational only: an anisotropic mass, a rotary inertia or a non-structural mass is refused by
        name, never left out without a word (as the writer used to, with a log line)."""
        from ada.fem.elements import Mass
        from ada.fem.formats import conversion_report
        from ada.fem.utils import report_free_point_masses

        from .write_loads import ccx_number

        taken = {int(el.id) for el in fem.elements if el.id is not None}
        next_id = max(taken, default=0) + 1
        masses = [el for el in fem.elements if isinstance(el, Mass)]
        if not masses:
            return PointMasses("", next_id, {})
        report_free_point_masses(fem, STAGE)
        rows, blocks, elements = [], [], {}
        for m in masses:
            members = [n for n in (m.members or []) if hasattr(n, "id")]
            iso = m.type == Mass.TYPES.MASS and m.point_mass_type in (None, Mass.PTYPES.ISOTROPIC)
            if not iso or not members:
                conversion_report.current().omitted(
                    STAGE,
                    "Mass",
                    m.name,
                    (
                        "ccx's mass element is isotropic and translational only; an anisotropic mass, a rotary inertia or "
                        "a non-structural mass has no CalculiX form"
                        if members
                        else "a mass on no node"
                    ),
                    type=str(m.type),
                    ptype=str(m.point_mass_type),
                )
                continue
            ids = []
            for k, node in enumerate(members):
                if k == 0 and m.id is not None:
                    eid = int(m.id)
                else:
                    eid = next_id
                    next_id += 1
                ids.append(eid)
                rows.append(f" {eid}, {int(node.id)}")
            kg = float(m.mass)
            elements.setdefault(m.id, []).extend(MassElement(i, int(n.id), kg) for i, n in zip(ids, members))
            elset = f"ADA_MASS_{m.name}"[:80]
            newline = NewLine(15)
            listed = " ".join(f"{i}," + next(newline) for i in ids).rstrip()[:-1]
            blocks.append(f"*Elset, elset={elset}\n {listed}\n*Mass, elset={elset}\n {ccx_number(kg)}")
        if not rows:
            return PointMasses("", next_id, {})
        text = "*Element, type=MASS\n" + "\n".join(rows) + "\n" + "\n".join(blocks)
        return PointMasses(text, next_id, elements)


def masses_str(fem) -> tuple[str, int]:
    """The point masses' blocks and the first element id past them (:meth:`PointMasses.of`)."""
    masses = PointMasses.of(fem)
    return masses.text, masses.next_id


def springs_str(fem, next_id: int) -> str:
    """The springs as ccx's spring elements (CalculiX 2.23 manual 6.2.38, 7.115 *SPRING): a grounded spring
    (``SPRING1``) one ``SPRING1`` element per translational stiffness on its diagonal, a two-node one (``SPRING2``) one
    ``SPRING2`` between the nodes' like dofs, each in an element set of its own with ``*SPRING`` giving the dof and the
    stiffness; ids from ``next_id`` on. ccx's springs act on the translations, one dof each: a spring with a rotational
    or a coupling term is refused by name, never written short of them (the writer used to leave every spring out with
    a log line)."""
    import numpy as np

    from ada.fem.formats import conversion_report

    from .write_loads import ccx_number

    out = []
    for spring in sorted(fem.springs.values(), key=lambda s: s.id):
        k = np.atleast_2d(np.asarray(spring.stiff, dtype=float))
        n1, n2 = spring._n1, spring._n2
        n = k.shape[0]
        off = k - np.diag(np.diag(k))
        rotational = n > 3 and np.any(np.abs(np.diag(k)[3:]) > 0.0)
        if k.shape[0] != k.shape[1] or n not in (3, 6) or np.any(np.abs(off) > 0.0) or rotational:
            conversion_report.current().omitted(
                STAGE,
                "Spring",
                spring.name,
                "ccx's spring elements act on the translations, one dof each: a spring with a rotational stiffness or "
                "a coupling term has no CalculiX form",
            )
            continue
        two_node = n2 is not None and n2 is not n1 and int(n2.id) != int(n1.id)
        for dof in range(3):
            stiffness = float(k[dof, dof])
            if stiffness == 0.0:
                continue
            eid = next_id
            next_id += 1
            elset = f"ADA_SPRING_{spring.name}_{dof + 1}"[:80]
            if two_node:
                out.append(
                    f"*Element, type=SPRING2, elset={elset}\n {eid}, {int(n1.id)}, {int(n2.id)}\n"
                    f"*Spring, elset={elset}\n {dof + 1}, {dof + 1}\n {ccx_number(stiffness)}"
                )
            else:
                out.append(
                    f"*Element, type=SPRING1, elset={elset}\n {eid}, {int(n1.id)}\n"
                    f"*Spring, elset={elset}\n {dof + 1}\n {ccx_number(stiffness)}"
                )
    return "\n".join(out)


def deck_materials(part) -> list:
    """The part's materials and every one its sections name, once each by name: a model read from a flat deck holds
    its materials on the assembly, and its sections named them in a deck that then had none ("*SHELL SECTION:
    nonexistent material", ccx 2.23)."""
    out, seen = [], set()
    for mat in [*part.materials, *(sec.material for sec in part.fem.sections if sec.material is not None)]:
        if mat.name not in seen:
            seen.add(mat.name)
            out.append(mat)
    return out


def amplitudes_str(fems) -> str:
    """Every ``Amplitude`` of ``fems`` as ``*AMPLITUDE`` model data (CalculiX manual 7.4): ``time, value`` pairs, four
    to a line, on the step time. A load or boundary condition names one with ``AMPLITUDE=``. CalculiX interpolates
    linearly; an Abaqus ``SMOOTH`` value has no counterpart and is reported as approximated."""
    from ada.fem.formats import conversion_report

    from .write_loads import ccx_number

    blocks, seen = [], set()
    for fem in fems:
        for ampl in fem.amplitudes.values():
            if ampl.name in seen:
                continue
            seen.add(ampl.name)
            if ampl.smooth is not None:
                conversion_report.current().approximated(
                    "calculix writer", "*AMPLITUDE", ampl.name, "SMOOTH is not written; CalculiX interpolates linearly"
                )
            pairs = [f"{ccx_number(x)}, {ccx_number(y)}" for x, y in zip(ampl.x, ampl.y)]
            lines = [", ".join(pairs[i : i + 4]) for i in range(0, len(pairs), 4)]
            blocks.append(f"*Amplitude, name={ampl.name}\n" + "\n".join(lines))
    return "\n".join(blocks)


def report_unwritten_pretension(assembly: Assembly) -> None:
    """A membrane's pretension is not written (CalculiX takes an initial stress per integration point only); nor is a
    cable's, which is written as a truss (``write_elements.truss_element_type`` reports that)."""
    from ada.fem.formats import conversion_report

    for p in assembly.get_all_parts_in_assembly(include_self=True):
        for sec in p.fem.sections.shells:
            if sec.is_membrane and sec.pretension != 0.0:
                conversion_report.current().omitted(
                    "calculix writer",
                    "*MEMBRANE SECTION",
                    sec.name,
                    "a membrane's pretension is not written",
                    pretension=sec.pretension,
                )


def all_steps(assembly: Assembly) -> list:
    """Every step the deck carries, in the Abaqus writer's order
    (:func:`ada.fem.formats.abaqus.write.write_steps.abaqus_steps`): the assembly's, then each part FEM's -- where
    ``Part.to_fem_obj`` puts the step its concept load cases become. adapy keeps no creation order across the
    assembly and its parts, so a step added to the assembly after a part's comes first, in all three writers. Only
    the assembly's first used to be written, so a second step and a part's step were left out.
    """
    from ada.fem.formats.abaqus.write.write_steps import abaqus_steps

    return abaqus_steps(assembly)


def check_conflicting_bcs(bcs, steps) -> None:
    """Refuse by name (:class:`~ada.fem.exceptions.model_definition.ConflictingBoundaryConditions`) a prescribed dof of
    a node another support holds, or another settlement's node set prescribes, in the same dof -- over the model's
    boundary conditions and every step's own, as the Code_Aster writer refuses them
    (:func:`ada.fem.formats.code_aster.write.write_bc.check_overlaps`).

    CalculiX took such a model without a word: the support's hold is model data and the value a ``*BOUNDARY`` in the
    step, which modifies it, so the value won. Measured, ccx 2.23, the plate strip in cylindrical bending with its tip
    edge's dz prescribed -0.01 m and one tip node also in a set whose ``Bc`` holds dz: root reaction 4.508286 N, the
    strip without the hold's 4.508288 N -- the whole edge settled, the hold ignored.
    """
    from ada.fem.formats.code_aster.write.write_bc import check_overlaps
    from ada.fem.formats.prescribed import prescribed_dofs

    every = list(bcs)
    for step in steps:
        every += [bc for bc in step.bcs.values() if all(bc is not b for b in every)]
    check_overlaps(every, prescribed_dofs(every), writer="calculix")


#: The element set the deck's whole-model ``*DLOAD`` ``GRAV`` and ``CENTRIF`` name: every structural element CalculiX
#: takes a body force on, and every mass element, which takes both too -- but not in a deck with U1 beams, where the
#: masses' weight is written as nodal loads (:func:`.write_loads.gravity_load_str`).
GRAV_ELSET = "ADA_GRAV"


def _is_on_grav_elset(load: Load) -> bool:
    """Whether the deck needs :data:`GRAV_ELSET` for ``load``: a gravity field, or a rotation of the whole model."""
    return load.type in (Load.TYPES.GRAVITY, Load.TYPES.ACC) or (
        load.type == Load.TYPES.ACC_ROT and load.fem_set is None
    )


#: The node set of every node the initial temperature is given on, in a deck with temperature loads: ccx 2.23 has no
#: NALL defined while it reads model data ("node set NALL has not yet been defined", measured).
TEMPERATURE_NSET = "ADA_TALL"


@dataclass
class DeckContext:
    """What the step writers need to know about the model the deck is written from."""

    part: Part
    u1_elements: frozenset = frozenset()
    grav_elset: str | None = None
    grav_elset_str: str = ""
    #: The model's boundary conditions, whose prescribed displacements every static step gives a value.
    bcs: tuple = ()
    #: The prescribed dofs ``(set, dof)`` on nodes of U1 beams, held at zero instead (:func:`refuse_on_u1`).
    refused: frozenset = frozenset()
    #: The initial temperature of every node when the deck has temperature loads, else None
    #: (:func:`.write_loads.temperature_reference`).
    temperature_reference: float | None = None
    #: Each point mass's elements, by the mass's id (:attr:`PointMasses.elements`).
    mass_elements: dict = field(default_factory=dict)

    @staticmethod
    def of(part: Part, steps, bcs=(), point_masses: PointMasses = None) -> DeckContext:
        from ada.fem.shapes import definitions as shape_def

        from .write_elements import is_u1

        u1 = frozenset(el.id for el in part.fem.elements.lines if is_u1(el))
        mass_elements = (PointMasses.of(part.fem) if point_masses is None else point_masses).elements
        has_body_force = any(_is_on_grav_elset(ld) for st in steps for ld in st.loads)
        grav, grav_str = None, ""
        if has_body_force:
            # ccx stops at a body force on a U1 element ("*ERROR in e_c3d_u1: no body forces"), so the weight of
            # U1 beams is written as nodal loads (write_loads.gravity_load_str) and the GRAV set holds the rest.
            ids = [
                el.id
                for el in part.fem.elements
                if shape_def.is_structural(el.type) and el.fem_sec is not None and el.id not in u1
            ]
            if not u1:
                ids += [mass.id for masses in mass_elements.values() for mass in masses]
            ids.sort()
            if ids:
                if GRAV_ELSET in part.fem.elsets:
                    raise ValueError(f"calculix writer: the model already has an element set named {GRAV_ELSET!r}")
                grav = GRAV_ELSET
                newline = NewLine(15)
                listed = " ".join(f"{i}," + next(newline) for i in ids).rstrip()[:-1]
                grav_str = f"*Elset, elset={GRAV_ELSET}\n {listed}"
        from .write_loads import temperature_reference

        refused = refuse_on_u1(part, u1, bcs)
        return DeckContext(part, u1, grav, grav_str, tuple(bcs), refused, temperature_reference(steps), mass_elements)


def refuse_on_u1(part: Part, u1_elements: frozenset, bcs) -> frozenset:
    """The prescribed dofs ``(set, dof)`` on a node of a U1 beam, each such settlement reported ``omitted``: those
    dofs are held at zero.

    CalculiX 2.23 does not solve a nonzero prescribed displacement on a U1 beam. Measured on a 4 m IPE300 cantilever
    in eight U1 elements with the tip's dz prescribed -0.01 m: mid-span -0.23375 m against the exact -0.003125 m and
    nodal forces of 3.0e6 N against a tip reaction of 7874 N, linear in the value (-1e-4 m gave -2.3375e-3 m). The
    same -0.01 m prescribed at both ends, a rigid translation, bent the beam to -0.1575 m at mid-span. Tying the tip
    to a node outside the beam (``*EQUATION``) and prescribing that node gave the same numbers, and the shear
    coefficient (1, 100, 1e4, 1e8) did not change them: ccx forms the load of a prescribed displacement from the
    elements' internal forces, and the U1 element's are not its stiffness times its displacements (its nodal forces
    are not reactions either: +500 and -500 N at the two 500 N supports of a simply supported beam).
    """
    from ada.fem.formats import conversion_report
    from ada.fem.formats.prescribed import settlements

    u1_nodes = {n.id for el in part.fem.elements.lines if el.id in u1_elements for n in el.nodes}
    refused = set()
    for bc in settlements(bcs):
        on_u1 = sorted(n.id for n in bc.fem_set.members if getattr(n, "id", None) in u1_nodes)
        if not on_u1:
            continue
        refused.update((bc.fem_set.name, int(d)) for d in bc.dofs if d is not None)
        conversion_report.current().omitted(
            STAGE,
            "*BOUNDARY",
            bc.name,
            "a prescribed displacement on a node of a U1 beam, which CalculiX 2.23 does not solve (measured: a "
            "prescribed rigid translation bent the beam); its dofs are held at zero and the values are not written",
            nodes=on_u1[:10],
            values=", ".join(f"{d}={m}" for d, m in zip(bc.dofs, bc.magnitudes or ()) if m not in (None, 0, 0.0)),
        )
    return frozenset(refused)


class CcxSecTypes:
    GENERAL = "GENERAL"
    BOX = "BOX"
    PIPE = "PIPE"
    RECT = "RECT"
    CIRC = "CIRC"


#: The Timoshenko shear coefficient written on every ``U1`` section: large enough that the element is
#: Euler-Bernoulli.
#:
#: The fifth value of a ``U1`` general section is the shear coefficient (CalculiX 2.23 manual, 6.2.46 and 6.3.3), not
#: the torsion constant adapy wrote there (Abaqus' ``*BEAM GENERAL SECTION`` layout). On an IPE300 that put kappa =
#: 2.0e-7 into the shear stiffness and a simply supported 4 m beam under 1 kN at mid-span deflected 11.79 m. A
#: realistic kappa does not give Timoshenko's answer either: measured on the same beam, U1's shear term is
#: mesh-dependent and below Euler-Bernoulli on a coarse mesh (kappa = 1, 2 elements: 7.32e-5 m against 7.94e-5 m
#: Euler-Bernoulli and 8.18e-5 m Timoshenko; 32 elements: 8.15e-5 m). With kappa = 1e8 the deflection is
#: Euler-Bernoulli's to the 7 digits ccx prints, simply supported and cantilevered, at 8, 64 and 256 elements (1e10
#: starts to lose digits to conditioning at 256). Code_Aster's POU_D_E, which adapy writes, is Euler-Bernoulli too.
U1_SHEAR_COEFFICIENT = 1.0e8


def beam_str(fem_sec: FemSection, report: bool = True):
    """The ``*BEAM SECTION`` of a beam element set: ``SECTION=GENERAL`` on ``U1``, the outline on ``B32R``.

    A ``U1`` section is ``A, I11, I12, I22, kappa`` and a direction, where -- measured, ccx 2.23, an IPE300 4 m simply
    supported under 1 kN at mid-span -- the first inertia carries bending *along* the direction given: with
    ``(0, 1, 0)`` a load along z deflected the beam by ``P L^3 / (48 E I22)`` and a load along y by
    ``P L^3 / (48 E I11)``, each to 7 digits. adapy wrote ``Iy`` first with the section's local y, so a vertical load
    met the weak axis. ``Iy`` (bending along local z) is now written first, with local z.
    """
    from ada.fem.formats import conversion_report

    from .write_elements import B32R, beam_element_type

    top_line = f"** Section: {fem_sec.elset.name}  Profile: {fem_sec.elset.name}"
    lines = fem_sec.elset.members
    el_type = beam_element_type(lines[0].type, fem_sec) if lines else None
    if el_type == B32R:
        sec = fem_sec.section
        n1 = ", ".join(str(float(x)) for x in fem_sec.local_y)
        head = f"*Beam Section, elset={fem_sec.elset.name}, material={fem_sec.material.name}, section="
        if get_section_str(fem_sec) == CcxSecTypes.BOX:
            # a along local 1 (y), b along local 2 (z); t1..t4 the walls on +1, +2, -1, -2.
            if sec.t_w * 2 > min(sec.w_top, sec.w_btn):
                raise ValueError("Web thickness cannot be larger than section width")
            data = f"{sec.w_top}, {sec.h}, {sec.t_w}, {sec.t_ftop}, {sec.t_w}, {sec.t_fbtn}"
            # The BOX card has no torsion constant: ccx expands the beam into C3D20R bricks and the box's torsion is
            # theirs. Measured, ccx 2.23, a 4 m cantilever of a 300 x 200 x 10 box in eight B32R elements under 1 kN m:
            # tip twist 2.98e-4 rad (mean over the expanded section's nodes; 2.95e-4 to 3.00e-4) against
            # T L / (G J) = 3.915e-4 with Bredt's J = 1.265e-4 m^4 -- 24 % stiffer. (A 300 x 10 tube, PIPE: 2.59e-4
            # against 2.582e-4, within the spread of its nodes.)
            conversion_report.current().approximated(
                STAGE,
                "*BEAM SECTION",
                fem_sec.elset.name,
                "a BOX section on B32R takes its torsional stiffness from the expanded C3D20R bricks, not the "
                "section's torsion constant; measured on a 300 x 200 x 10 box, 24 % stiffer in torsion than G J",
                section=sec.name,
                torsion_constant=fem_sec.section.properties.Ix,
            )
            return f"{top_line}\n{head}BOX\n{data}\n {n1}"
        outline = get_section_str(fem_sec)
        if outline in (CcxSecTypes.RECT, CcxSecTypes.CIRC):
            # As for BOX, the torsion is the expanded bricks'. Measured, ccx 2.23, a 4 m cantilever in eight B32R
            # elements under 100 N m: FB100x10 5.6 % stiffer in torsion than G J, CIRC50 2.4 % softer. Bending is
            # within 3 % of Euler-Bernoulli about both axes.
            conversion_report.current().approximated(
                STAGE,
                "*BEAM SECTION",
                fem_sec.elset.name,
                f"a {outline} section on B32R takes its torsional stiffness from the expanded C3D20R bricks, not the "
                "section's torsion constant; measured within 6 % of G J",
                section=sec.name,
                torsion_constant=sec.properties.Ix,
            )
        if outline == CcxSecTypes.RECT:  # the thickness along local 1 (y), then along local 2 (z)
            return f"{top_line}\n{head}RECT\n{sec.w_top}, {sec.h}\n {n1}"
        if outline == CcxSecTypes.CIRC:  # the diameters along local 1 and 2, CalculiX allowing an ellipse
            return f"{top_line}\n{head}CIRC\n{2 * sec.r}, {2 * sec.r}\n {n1}"
        return f"{top_line}\n{head}PIPE\n{sec.r}, {sec.wt}\n {n1}"

    gp = eval_general_properties(fem_sec.section)
    if abs(gp.Iyz) > 1e-9 * (gp.Iy + gp.Iz):
        raise IncompatibleElements(
            f"calculix writer: section {fem_sec.section.name!r} ({fem_sec.elset.name}) has a product of inertia "
            f"Iyz = {gp.Iyz}; a U1 general section takes principal axes only (I12 must be zero, CalculiX 2.23 "
            f"manual 6.3.3)"
        )
    rep = conversion_report.current()
    report_u1_torsion(fem_sec, gp)
    if report:
        rep.note(
            STAGE,
            "*BEAM SECTION",
            fem_sec.elset.name,
            "written as CalculiX U1 beams (Euler-Bernoulli, shear coefficient 1e8); ccx's nodal forces (RF) at U1 nodes "
            "are the elements' end forces and not reactions -- measured on a simply supported beam, +500 and -500 N for "
            "two 500 N reactions",
            section=fem_sec.section.name,
        )
    n3 = ", ".join(str(float(x)) for x in fem_sec.local_z)
    return f"""{top_line}
*Beam Section, elset={fem_sec.elset.name}, material={fem_sec.material.name}, section=GENERAL
 {gp.Ax}, {gp.Iy}, 0.0, {gp.Iz}, {U1_SHEAR_COEFFICIENT}
 {n3}"""


def report_u1_torsion(fem_sec: FemSection, gp) -> None:
    """Name a U1 section whose torsion constant is not its polar moment ``Iy + Iz``: the deck cannot carry it.

    CalculiX's general section is ``A, I11, I12, I22, kappa`` (2.23 manual 6.3.3) -- no torsion constant -- and the U1
    element takes its torsional stiffness from the polar moment: "the 2nd order moment I_T, which is used in the
    torsional stiffness, is ... assumed to be identical to the polar 2nd order moment I_p. This, however, restricts the
    application of this element to beams with circular cross-sections" (6.2.46). Measured, ccx 2.23, a 4 m cantilever
    in eight U1 elements under a tip torque of 1 kN m: IPE300 5.75745e-4 rad = ``T L / (G (Iy + Iz))`` against
    ``T L / (G J)`` = 0.2446 rad (J = 2.025e-7 m^4, 425 times stiffer); a 300 x 200 x 10 box 2.68218e-4 rad against
    3.9149e-4 (J = 1.265e-4 m^4, Bredt; 1.46 times stiffer); a 300 x 10 tube 2.58234e-4 rad = ``T L / (G J)``, its
    ``J = Iy + Iz``. No other value written changes it: scaling the inertias and the material to restore ``G J`` needs a
    Poisson ratio of ``(1 + nu) (Iy + Iz) / J - 1`` (551 for the IPE, 0.9 for the box), and ccx takes none above 0.5.

    The section's torsion constant is ``omitted`` from the deck -- not an approximation: what is written in its place
    is a different stiffness, wrong by the ratio given -- and reported whether or not the deck has a step. It used to be
    an ``approximated`` finding written only with a step, so ``ada convert`` said nothing.
    """
    from ada.fem.formats import conversion_report

    i_p = gp.Iy + gp.Iz
    if abs(i_p - gp.Ix) <= 1e-6 * i_p:
        return
    conversion_report.current().omitted(
        STAGE,
        "*BEAM SECTION",
        fem_sec.elset.name,
        "the section's torsion constant: CalculiX's U1 beam has no field for it and takes its torsional stiffness from "
        "the polar moment Iy + Iz (2.23 manual 6.2.46), so the beam is stiffer (or softer) in torsion by the ratio "
        "given",
        section=fem_sec.section.name,
        torsion_constant=gp.Ix,
        polar_moment=i_p,
        ratio=i_p / gp.Ix if gp.Ix else float("inf"),
    )


def get_section_str(fem_sec: FemSection):
    from ada.sections.categories import BaseTypes

    sec_type = fem_sec.section.type
    if "section_type" in fem_sec.metadata.keys():
        return fem_sec.metadata["section_type"]

    if sec_type == BaseTypes.BOX:
        return CcxSecTypes.BOX
    elif sec_type == BaseTypes.TUBULAR:
        return CcxSecTypes.PIPE
    elif sec_type == BaseTypes.FLATBAR:
        return CcxSecTypes.RECT
    elif sec_type == BaseTypes.CIRCULAR:
        return CcxSecTypes.CIRC
    return CcxSecTypes.GENERAL


def nodes_str(fem_nodes: Nodes) -> str:
    if len(fem_nodes) == 0:
        return "** No Nodes"

    f = "{nid:>7}, {x:>13.6f}, {y:>13.6f}, {z:>13.6f}"
    n_ = (f.format(nid=no.id, x=no[0], y=no[1], z=no[2]) for no in sorted(fem_nodes, key=attrgetter("id")))

    return "*NODE\n" + "\n".join(n_).rstrip()


def gen_set_str(fem_set: FemSet):
    """A ``*NSET`` / ``*ELSET`` (CalculiX 2.23 manual, *NSET and *ELSET): every member once, whatever the order of the parts
    they belong to. An empty set is its keyword line alone: ccx passes over it and defines no set of that name."""
    generate = fem_set.metadata.get("generate", False)
    internal = fem_set.metadata.get("internal", False)
    newline = NewLine(15)

    set_str = "*Elset, elset" if fem_set.type == FemSet.TYPES.ELSET else "*Nset, nset"
    set_str += f"={fem_set.name}"
    if internal is True:
        set_str += ", internal"

    if generate:
        assert len(fem_set.metadata["gen_mem"]) == 3
        return set_str + ", generate\n {},  {},   {}".format(*fem_set.metadata["gen_mem"])

    members = fem_set.members
    if len(members) == 0:
        return set_str
    refuse_shared_ids(fem_set, members)
    return set_str + "\n " + " ".join([f"{no.id}," + next(newline) for no in members]).rstrip()[:-1]


def refuse_shared_ids(fem_set: FemSet, members) -> None:
    """A ccx deck has one numbering and no part instances. ``Assembly.to_fem`` merges the parts and gives each node
    and element an id of its own; a set over parts that were not merged, two of them using the same id, would name one
    member where the model has two."""
    parents = {id(m.parent) for m in members}
    if len(parents) < 2:
        return
    owner: dict[int, int] = {}
    for m in members:
        if owner.setdefault(m.id, id(m.parent)) != id(m.parent):
            raise ValueError(
                f"calculix writer: set {fem_set.name!r} holds id {m.id} of two parts; a CalculiX deck has one "
                "numbering. Write the model through Assembly.to_fem, which renumbers the parts into one"
            )


def elsets_str(fem_elsets):
    if len(fem_elsets) > 0:
        return "\n".join([gen_set_str(el) for el in fem_elsets.values()]).rstrip()
    else:
        return "** No element sets"


def nsets_str(fem_nsets):
    return (
        "\n".join([gen_set_str(no) for no in fem_nsets.values()]).rstrip() if len(fem_nsets) > 0 else "** No node sets"
    )


def solid_sec_str(part):
    solids = part.fem.sections.solids
    return "\n".join([solid_section_str(so) for so in solids]) if len(solids) > 0 else "** No solid sections"


def shell_sec_str(part):
    shells = part.fem.sections.shells
    return "\n".join([shell_section_str(so) for so in shells]) if len(shells) > 0 else "** No shell sections"


def beam_sec_str(part, report: bool = True):
    from ada.fem.formats.abaqus.write.write_sections import truss_section_str

    beam_secs = [
        truss_section_str(sec, sec.material.name) if sec.is_axial_only else beam_str(sec, report)
        for sec in part.fem.sections.lines
    ]
    return "\n".join(beam_secs).rstrip() if len(beam_secs) > 0 else "** No beam sections"


def material_str(material, elastic_only: bool = False):
    """A ``*MATERIAL`` card. ``elastic_only`` for a material of U1 beams: U1 is linear elastic (CalculiX 2.23 manual
    6.2.46) and a ``*PLASTIC`` card on it stops ccx -- measured, "*ERROR in resultsmech_u1: no anisotropic material".
    The plasticity is then left out of the card, which every element of that material shares, and reported; the writer
    used to set the model's own plasticity model to None for that, without a word."""
    if "aba_inp" in material.metadata.keys():
        return material.metadata["aba_inp"]
    if "rayleigh_damping" in material.metadata.keys():
        alpha, beta = material.metadata["rayleigh_damping"]
    else:
        alpha, beta = None, None

    no_compression = material._metadata["no_compression"] if "no_compression" in material._metadata.keys() else False
    compr_str = "\n*No Compression" if no_compression is True else ""

    pl_str = ""
    if elastic_only and material.model.plasticity_model is not None:
        from ada.fem.formats import conversion_report

        conversion_report.current().approximated(
            STAGE,
            "*PLASTIC",
            material.name,
            "the material of U1 beams, which are linear elastic in CalculiX; written elastic, for every element of it",
        )
    elif material.model.plasticity_model is not None:
        pl_model = material.model.plasticity_model
        if pl_model.eps_p is not None and len(pl_model.eps_p) != 0:
            pl_str = "\n*Plastic\n"
            pl_str += "\n".join(
                ["{x:>12.5E}, {y:>10}".format(x=x, y=y) for x, y in zip(pl_model.sig_p, pl_model.eps_p)]
            )

    d_str = ""
    if alpha is not None and beta is not None:
        # the Rayleigh pair from the metadata; this wrote the material's thermal expansion as the mass factor
        d_str = f"\n*Damping, alpha={alpha}, beta={beta}"

    # *Expansion is the thermal expansion coefficient, alpha; it was written from zeta, the material's damping, as the
    # Abaqus writer once did too
    exp_str = ""
    if material.model.alpha is not None and material.model.alpha != 0.0:
        exp_str = f"\n*Expansion\n {material.model.alpha}"

    return f"""*Material, name={material.name}
*Elastic
 {material.model.E:.6E},  {material.model.v}{compr_str}
*Density
 {material.model.rho},{exp_str}{d_str}{pl_str}"""


def bc_str(bc: Bc) -> str:
    """A ``*BOUNDARY`` holding the ``Bc``'s dofs. A prescribed displacement's values go into the static steps
    (:func:`.write_steps.prescribed_str`): model data holds its dofs, each step gives them the value of its case."""
    ampl_ref_str = "" if bc.amplitude is None else ", amplitude=" + bc.amplitude.name

    aba_type = abaqus_bc_type(bc.type)

    dofs_str = ""
    for dof, magn in zip(bc.dofs, bc.magnitudes):
        if dof is None:
            continue
        # magn_str = f", {magn:.4f}" if magn is not None else ""

        if bc.type in ["connector displacement", "connector velocity"] or isinstance(dof, str):
            inst_name = bc.fem_set.name
            dofs_str += f" {inst_name}, {dof}\n"
        else:
            inst_name = bc.fem_set.name
            dofs_str += f" {inst_name}, {dof}\n"

    dofs_str = dofs_str.rstrip()

    if bc.type == "connector displacement":
        bcstr = "*Connector Motion"
        add_str = ", type=DISPLACEMENT"
    elif bc.type == "connector velocity":
        bcstr = "*Connector Motion"
        add_str = ", type=VELOCITY"
    else:
        bcstr = "*Boundary"
        add_str = ""

    return f"""** Name: {bc.name} Type: {aba_type}
{bcstr}{ampl_ref_str}{add_str}
{dofs_str}"""


def surface_str(surface: Surface) -> str:
    """A ``*SURFACE`` of element faces (:func:`.write_contact.surface_rows`) or of nodes, one entry a line."""
    from .write_contact import surface_rows

    if surface.type == surface.TYPES.NODE:
        rows = [str(ref[0]) for ref in surface.id_refs] if surface.id_refs else [surface.fem_set.name]
    else:
        rows = surface_rows(surface)
    return "\n".join([f"*Surface, name={surface.name}, type={surface.type}", *(f" {row}" for row in rows)])


def interactions_str(interaction: Interaction, nsets=None) -> str:
    """A ``*CONTACT PAIR``: the slave surface, then the master. TYPE is required (CalculiX 2.23 manual)."""
    from ada.fem.interactions import ContactTypes

    from .write_contact import pair_options

    if interaction.type != ContactTypes.SURFACE:
        raise NotImplementedError(f'type "{interaction.type}"')
    head = f"*Contact Pair, interaction={interaction.interaction_property.name}, type={interaction.surface_type}"
    return f"""**
** Interaction: {interaction.name}
{head}{pair_options(interaction, nsets)}
 {interaction.surf1.name}, {interaction.surf2.name}"""
