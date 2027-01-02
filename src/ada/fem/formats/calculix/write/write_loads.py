from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.fem import Load, LoadLine
from ada.fem.exceptions.model_definition import UnsupportedLoadType
from ada.fem.shell_sides import (
    SHELL_SIDE_NEGATIVE,
    SHELL_SIDE_POSITIVE,
    UnsupportedShellSide,
    normalise_shell_side,
)

if TYPE_CHECKING:
    from .writer import DeckContext

#: The conversion report's stage for this writer.
STAGE = "calculix writer"


def load_str(load: Load, deck: DeckContext) -> str:
    """One load's keyword block. Every kind adapy's FE loads come in has a form here or is refused by name."""
    if load.type in (Load.TYPES.GRAVITY, Load.TYPES.ACC):
        return gravity_load_str(load, deck)
    if load.type == Load.TYPES.PRESSURE:
        return pressure_load_str(load)
    if load.type == Load.TYPES.LINE:
        return line_load_str(load, deck)
    if load.type == Load.TYPES.FORCE:
        return point_load_str(load)
    if load.type == Load.TYPES.ACC_ROT:
        return rotation_load_str(load, deck)
    if load.type == Load.TYPES.TEMPERATURE:
        return temperature_load_str(load, deck)
    if load.type == Load.TYPES.TRACTION:
        return traction_load_str(load)
    raise UnsupportedLoadType(f'calculix writer: load {load.name!r} of type "{load.type}" has no Calculix form')


def traction_load_str(load) -> str:
    """A surface traction (:class:`~ada.fem.LoadSurfaceTraction`) as the consistent nodal forces of the faces it acts
    on (*CLOAD; :func:`ada.fem.face_loads.face_weights`): CalculiX's *DLOAD has a normal pressure only. A shell is its
    own face; a solid's face is the one its surface side names. Exact for the element, as a line load's forces are."""
    from ada.fem.face_loads import face_weights
    from ada.fem.formats import conversion_report
    from ada.fem.shapes.definitions import ShellShapes, SolidShapes
    from ada.fem.surfaces import pressure_elsets, side_node_indices

    try:
        groups = pressure_elsets(load.surface)
    except ValueError as e:
        raise UnsupportedLoadType(f"calculix writer: traction {load.name!r}: {e}") from e
    t = np.asarray(load.traction, dtype=float)
    forces: dict[int, np.ndarray] = {}
    for fem_set, side in groups:
        for el in fem_set.members:
            if isinstance(el.type, ShellShapes):
                face = list(el.nodes)
            elif isinstance(el.type, SolidShapes):
                try:
                    face = [el.nodes[i] for i in side_node_indices(el.type, side)]
                except (ValueError, TypeError) as e:
                    raise UnsupportedLoadType(
                        f"calculix writer: traction {load.name!r} on solid {el.id} names no face ({side!r})"
                    ) from e
            else:
                raise UnsupportedLoadType(
                    f"calculix writer: traction {load.name!r} on {el.type} element {el.id}; it loads shells and solid "
                    "faces"
                )
            for node, w in zip(face, face_weights([n.p for n in face])):
                forces.setdefault(int(node.id), np.zeros(3))
                forces[int(node.id)] += w * t
    rows = [(nid, dof + 1, float(f[dof])) for nid, f in sorted(forces.items()) for dof in range(3) if f[dof] != 0.0]
    conversion_report.current().note(
        STAGE,
        "LoadSurfaceTraction",
        load.name,
        "a surface traction is written as the consistent nodal forces of the faces it acts on (*CLOAD): CalculiX's "
        "*DLOAD has a normal pressure only",
        n_nodes=len(forces),
    )
    return "** Name: {0}   Type: Traction as nodal loads\n*Cload{1}\n{2}".format(
        load.name, _amplitude_param(load), _cload_lines(rows)
    )


def temperature_reference(steps) -> float | None:
    from ada.fem.formats.carried_loads import temperature_reference as shared

    return shared(steps, STAGE)


def temperature_load_str(load: Load, deck: DeckContext) -> str:
    """A uniform temperature (:class:`~ada.fem.LoadTemperature`) as ``*TEMPERATURE`` on its nodes (the writer's set of
    every node, :data:`.writer.TEMPERATURE_NSET`, for the whole model); the initial conditions hold the reference (:func:`temperature_reference`).
    U1 beams are linear elastic with no thermal strain (CalculiX 2.23 manual 6.2.46), so a temperature reaching one is
    refused by name rather than left without effect."""
    fem = deck.part.fem
    els = load.elements(fem)
    if any(el.id in deck.u1_elements for el in els):
        raise UnsupportedLoadType(
            f"calculix writer: temperature load {load.name!r} reaches U1 beams, which take no thermal strain"
        )
    t = ccx_number(load.temperature)
    if load.fem_set is None:
        from .writer import TEMPERATURE_NSET

        return f"*Temperature\n {TEMPERATURE_NSET}, {t}"
    nodes = sorted({int(n.id) for el in els for n in el.nodes})
    return "*Temperature\n" + "\n".join(f" {nid}, {t}" for nid in nodes)


def rotation_load_str(load: Load, deck: DeckContext) -> str:
    """A rotating frame (:class:`~ada.fem.LoadRotation`) as ``*DLOAD CENTRIF``: ``w^2``, a point on the axis and its
    direction (CalculiX 2.23 manual, 7.36). CalculiX has no rotary-acceleration load, and its ``U1`` beams take no
    body force ("no body forces", as for GRAV), so a load with an angular acceleration, or one that reaches U1 beams,
    is refused by name."""
    from ada.fem import FemSet
    from ada.fem.loads import LoadRotation

    if not isinstance(load, LoadRotation):
        raise UnsupportedLoadType(
            f"calculix writer: load {load.name!r} of type acc_rot is not a LoadRotation; no axis given"
        )

    if load.angular_acceleration != 0.0:
        raise UnsupportedLoadType(
            f"calculix writer: rotation load {load.name!r} has an angular acceleration; *DLOAD has CENTRIF only"
        )
    if load.fem_set is not None:
        if load.fem_set.type != FemSet.TYPES.ELSET:
            raise UnsupportedLoadType(
                f"calculix writer: rotation load {load.name!r} is on a node set; CENTRIF takes elements"
            )
        members, targets = load.fem_set.members, _set_targets(load, deck)
    else:
        members, targets = deck.part.fem.elements.lines, [deck.grav_elset] if deck.grav_elset else []
    if any(el.id in deck.u1_elements for el in members):
        raise UnsupportedLoadType(
            f"calculix writer: rotation load {load.name!r} reaches U1 beams, which take no body force in CalculiX"
        )
    if not targets:
        raise UnsupportedLoadType(f"calculix writer: rotation load {load.name!r} has no element to act on")
    where = ", ".join(ccx_number(float(c)) for c in (*load.origin, *load.axis))
    w2 = ccx_number(load.angular_velocity**2)
    return f"*Dload{_amplitude_param(load)}\n" + "\n".join(f"{t}, CENTRIF, {w2}, {where}" for t in targets)


def _set_targets(load: Load, deck: DeckContext) -> list:
    """What a body force on ``load.fem_set`` is written on: the set, and the elements of its point masses the set does
    not name. A mass on several nodes is one element of the model and of its sets, and one ccx element a node."""
    return [load.fem_set.name] + [e.id for masses in _masses_of(load.fem_set.members, deck) for e in masses[1:]]


def _masses_of(members, deck: DeckContext) -> list:
    """The ccx elements of each point mass among ``members``."""
    from ada.fem import Mass

    return [masses for el in members if isinstance(el, Mass) and (masses := deck.mass_elements.get(el.id))]


def _amplitude_param(load: Load) -> str:
    """``, AMPLITUDE=<name>`` for a load that has an amplitude (written as model data by
    :func:`.writer.amplitudes_str`), else nothing."""
    amplitude = getattr(load, "amplitude", None)
    if amplitude is None:
        return ""
    name = amplitude if isinstance(amplitude, str) else amplitude.name
    return f", AMPLITUDE={name}"


def ccx_number(value: float) -> str:
    """A real as ccx reads it: at most 20 characters. Measured, ccx 2.23: "*ERROR reading *CLOAD" on
    ``5,5,-1.7763568394002505E-15`` (Python's ``repr``, 23 characters); ``%.13E`` is 20 at most, 14 digits."""
    return f"{float(value):.13E}"


def _cload_lines(rows, keep_zeros: bool = False) -> str:
    """``*CLOAD`` data lines from ``(node or set, dof, value)``, zero values left out unless ``keep_zeros``."""
    return "\n".join(
        f"{target}, {dof}, {ccx_number(value)}" for target, dof, value in rows if keep_zeros or value != 0.0
    )


def point_load_str(load: Load) -> str:
    """A point load as ``*CLOAD`` on its node set, one line per non-zero component, moments on dofs 4-6.

    The writer raised on every ordinary point load ("Calculix does not accept Loads without reference to a fem_set"),
    so a model with one did not write at all. ``*CLOAD`` takes a node set (CalculiX 2.23 manual, 7.10); a load given in
    a local system is written in global components (``Load.forces_global``).
    """
    from ada.fem import FemSet

    fem_set = load.fem_set
    if fem_set is None or fem_set.type != FemSet.TYPES.NSET:
        raise UnsupportedLoadType(f"calculix writer: point load {load.name!r} is not on a node set; *CLOAD names one")
    forces = load.forces_global
    if forces is None:
        raise UnsupportedLoadType(f"calculix writer: point load {load.name!r} has no global components")
    rows = [(fem_set.name, dof, f) for dof, f in enumerate(forces, start=1)]
    if not any(rows_f != 0.0 for _, _, rows_f in rows):
        # A zero load is written as explicit zeros on the three forces: an empty *CLOAD is not a load at all, and a
        # coupling adapter (preCICE's CalculiX adapter) writes its forces into the *CLOAD entries the step has.
        rows = [(fem_set.name, dof, 0.0) for dof in (1, 2, 3)]
        return "** Name: {0}   Type: Concentrated force (zero)\n*Cload{1}\n{2}".format(
            load.name, _amplitude_param(load), _cload_lines(rows, keep_zeros=True)
        )
    return "** Name: {0}   Type: Concentrated force\n*Cload{1}\n{2}".format(
        load.name, _amplitude_param(load), _cload_lines(rows)
    )


def gravity_load_str(load: Load, deck: DeckContext) -> str:
    """A gravity or acceleration field: ``*DLOAD GRAV`` on the elements CalculiX takes a body force on, and on the
    ``U1`` beams, which take none ("*ERROR in e_c3d_u1: no body forces", ccx 2.23), their weight per unit length
    ``rho A a`` as the consistent nodal loads of an Euler-Bernoulli element (:meth:`LoadLine.hermite_nodal_loads`) --
    exact at the nodes, like the beam's own bending.

    A point mass's element takes ``GRAV`` too: measured, ccx 2.23, a mass on a block's node and one on the reference
    node of a coupling to the block each add their weight once to the reaction. In a deck with ``U1`` beams its weight is
    a nodal load, as theirs: ccx stops at the first ``U1`` element as soon as the step has a body force, on whichever
    elements it is.

    ``GRAV`` is a magnitude and a unit direction (CalculiX 2.23 manual, 7.36), written from the load's acceleration
    vector so a concept acceleration field (``|a|`` along a unit ``dof``) and a ``LoadGravity`` (``-9.81`` along
    ``[0, 0, 1]``) both say which way the weight acts. The writer used to fail on the former and set every gravity
    load's element set to a set it added to the model.
    """
    from ada.fem import FemSet, Mass
    from ada.fem.formats.abaqus.write.write_sections import eval_general_properties
    from ada.fem.loads import LineLoadSegment, acceleration_vector

    acc = np.asarray(acceleration_vector(load), dtype=float)
    magnitude = float(np.linalg.norm(acc))
    if magnitude == 0.0:
        return f"** Name: {load.name}   Type: Gravity (zero)"
    direction = acc / magnitude
    masses = []  # those whose weight is a nodal load
    if load.fem_set is not None:
        if load.fem_set.type != FemSet.TYPES.ELSET:
            raise UnsupportedLoadType(
                f"calculix writer: gravity load {load.name!r} is on a node set; GRAV takes elements"
            )
        members = load.fem_set.members
        u1 = [el for el in members if el.id in deck.u1_elements]
        others = any(el.id not in deck.u1_elements and not isinstance(el, Mass) for el in members)
        if u1 and others:
            raise UnsupportedLoadType(
                f"calculix writer: gravity load {load.name!r} acts on a set mixing U1 beams and other elements"
            )
        if deck.u1_elements and not others:
            targets, masses = [], _masses_of(members, deck)
        else:
            targets = _set_targets(load, deck)
    else:
        targets = [deck.grav_elset] if deck.grav_elset else []
        u1 = [el for el in deck.part.fem.elements.lines if el.id in deck.u1_elements]
        if deck.u1_elements:
            masses = list(deck.mass_elements.values())
    blocks = []
    if targets:
        dirs = ", ".join(ccx_number(d) for d in direction)
        rows = "\n".join(f"{target}, GRAV, {ccx_number(magnitude)}, {dirs}" for target in targets)
        blocks.append(f"*Dload{_amplitude_param(load)}\n{rows}")
    if u1 or masses:
        segments = []
        for el in sorted(u1, key=lambda e: e.id):
            rho = float(el.fem_sec.material.model.rho)
            area = float(eval_general_properties(el.fem_sec.section).Ax)
            q = tuple(float(x) for x in rho * area * acc)
            segments.append(LineLoadSegment(el, q, q))
        nodal = {node.id: np.array(f) for node, f in LoadLine.summed_beam_nodal_loads(segments, lambda el: True)}
        for mass in (e for elements in masses for e in elements):
            nodal.setdefault(mass.node_id, np.zeros(6))[:3] += mass.mass * acc
        rows = [(nid, dof + 1, f[dof]) for nid, f in nodal.items() for dof in range(6)]
        blocks.append(f"*Cload{_amplitude_param(load)}\n" + _cload_lines(rows))
    return "** Name: {0}   Type: Gravity\n{1}".format(load.name, "\n".join(blocks))


#: CalculiX's ``*DLOAD`` label for a pressure on a shell element.
#:
#: The label carries no face information here, and that is measured rather than assumed: on one S4
#: whose nodes run counter-clockwise in the x-y plane, ``EALL, P, 1000.``, ``EALL, P1, 1000.`` and
#: ``EALL, P2, 1000.`` returned the **bit-identical** displacement field from ccx 2.23. CalculiX
#: expands a shell into a solid before solving, so the face number does not reach the shell's own
#: two sides; the sign of the magnitude is the only thing that can say which way a pressure pushes.
#: See :data:`PRESSURE_SIGN`.
PRESSURE_LABEL = "P"

#: The factor adapy's pressure magnitude is written with, per surface side.
#:
#: adapy's convention is Abaqus': a positive pressure pushes **into** the face it names. Measured on
#: one S4R with its normal along +z, Abaqus 2025 puts ``*Dsload P, 1000.`` at U3 = -3.2004021e-03 on
#: ``SPOS`` and +3.2004021e-03 on ``SNEG`` (the same measurement the Sesam BEUSLO writer's sign flip
#: rests on -- ``ada.fem.formats.sesam.write.write_loads``).
#:
#: CalculiX is the other way round. Measured on one S4 with its normal along +z, three corners
#: clamped, ``EALL, P, 1000.`` from ccx 2.23 moves the free corner to U3 = **+6.02369e-06** -- along
#: the positive normal, i.e. *away* from the positive face. So a positive-face pressure is written
#: negated and a negative-face one as it stands, and a model solved through Calculix then deflects
#: the same way it does through Abaqus, Code_Aster and Sestra instead of the opposite way.
PRESSURE_SIGN = {"positive": -1.0, "negative": +1.0}


def _pressure_region(load: Load):
    """The region a pressure acts on: its ``Surface`` if it has one, else its ``FemSet``.

    ``LoadPressure`` (what the Abaqus reader builds from ``*Dsload``) carries a ``Surface`` and no
    ``fem_set``; a bare ``Load`` of type ``pressure`` carries an element set. Both reach this writer.
    """
    surface = getattr(load, "surface", None)
    return load.fem_set if surface is None else surface


def _pressure_sign(side) -> float:
    """The factor for one surface side, or raise -- a side that is not a shell face is not guessed."""
    # Sides are read by ``ada.fem.shell_sides``, so every deck reads one model identically.
    try:
        normalised = normalise_shell_side(side)
    except UnsupportedShellSide:
        normalised = None
    if normalised == SHELL_SIDE_POSITIVE:
        return PRESSURE_SIGN["positive"]
    if normalised == SHELL_SIDE_NEGATIVE:
        return PRESSURE_SIGN["negative"]
    raise UnsupportedLoadType(
        f"a pressure on surface side {side!r} has no Calculix form; *DLOAD on a shell names one of "
        f"its two faces (SPOS / SNEG), and which way the load pushes is carried by the sign"
    )


def pressure_load_str(load: Load) -> str:
    """A uniform pressure as ``*DLOAD``, one line per element set of the load's region.

    CalculiX takes a pressure on an element set directly, so the set the surface was built over is
    what is named -- a ccx deck carries no ``*SURFACE`` (the writer does not emit one) and the
    element sets are all written out already.

    Verified against ccx 2.23 on the 4.0 x 0.5 m, 10 mm S355 strip in cylindrical bending under
    1000 Pa that the Sesam BEUSLO writer was verified on: three mesh densities converging at second
    order on the closed form ``5 q L^4 / (384 D)``, deflecting the same way Sestra and Abaqus do,
    and a summed reaction of ``q L b``. See ``tests/fem/test_calculix_pressure_load.py``.

    Refused rather than approximated, each by name: a pressure whose magnitude is a total force
    rather than an intensity, a pressure on a node-based surface or a bare element id (``*DLOAD``
    names a set), and a pressure on a non-shell element -- CalculiX numbers a *solid*'s six faces
    individually, and which one a given surface side means is not established here, so writing one
    would be a guess at the face.
    """
    from ada.fem.loads import LoadPressure
    from ada.fem.shapes.definitions import ShellShapes
    from ada.fem.surfaces import pressure_elsets

    distribution = getattr(load, "distribution", None)
    if distribution is not None and distribution != LoadPressure.P_DIST_TYPES.UNIFORM:
        raise UnsupportedLoadType(f'a "{distribution}" pressure is not a pressure intensity; Calculix *DLOAD takes one')
    if getattr(load, "gradient", None) is not None:
        raise UnsupportedLoadType(
            f"pressure load {load.name!r} varies over the model; Calculix *DLOAD P takes one value"
        )

    region = _pressure_region(load)
    if region is None:
        raise UnsupportedLoadType(f"pressure load {load.name!r} names neither a surface nor an element set")
    try:
        groups = pressure_elsets(region)
    except ValueError as e:
        raise UnsupportedLoadType(f"pressure load {load.name!r} has no Calculix *DLOAD form: {e}") from e

    from ada.fem.shapes.definitions import SolidShapes

    data = []
    for fem_set, side in groups:
        types = {getattr(el, "type", None) for el in fem_set.members}
        if types and all(isinstance(t, SolidShapes) for t in types):
            # a solid face: ccx numbers a solid's faces as Abaqus does (P1..P6 for C3D8, the same faces as S1..S6;
            # CalculiX manual 6.2), and a solid surface's side is its Abaqus face ("S3", or the reader's 0-based
            # int); a positive pressure pushes into the face, as in Abaqus
            face = _solid_face(side)
            if face is None:
                raise UnsupportedLoadType(
                    f"pressure load {load.name!r} on solids names no face ({side!r}); *DLOAD P<n> needs one"
                )
            data.append(f"{fem_set.name}, P{face}, {float(load.magnitude)}")
            continue
        if not all(isinstance(t, ShellShapes) for t in types):
            raise UnsupportedLoadType(
                f"pressure load {load.name!r} acts on {sorted(map(str, types))}; *DLOAD loads shells or solid faces"
            )
        data.append(f"{fem_set.name}, {PRESSURE_LABEL}, {_pressure_sign(side) * load.magnitude}")

    return "** Name: {0}   Type: Pressure\n*Dload{1}\n{2}".format(load.name, _amplitude_param(load), "\n".join(data))


def _solid_face(side) -> int | None:
    """The 1-based Abaqus face number a solid surface's side names: ``"S3"`` -> 3, the reader's 0-based ``2`` -> 3."""
    if isinstance(side, (int, float)) and not isinstance(side, bool):
        return int(side) + 1
    s = str(side).strip().upper()
    if s.startswith("S") and s[1:].isdigit():
        return int(s[1:])
    return None


def line_load_str(load: LoadLine, deck: DeckContext) -> str:
    """A distributed line load as ``*CLOAD``: consistent nodal forces and moments on a ``U1`` beam, consistent nodal
    forces elsewhere.

    CalculiX 2.23 has no line load this writer could use instead -- measured on a 4 m U1 beam: ``*DLOAD`` with ``PZ``
    stops ccx at "*ERROR reading *DLOAD" (there is no load in global components), and ``P1`` / ``P2`` (along the
    section's own axes) are read but load nothing, the displacements coming out 0. On a ``U1`` element, which bends as
    an Euler-Bernoulli beam, the load is shared by its cubic shape functions with the end moments that go with them
    (:meth:`LoadLine.hermite_nodal_loads`), so the nodal displacements are the exact ones; forces alone (what this
    wrote before) leave a simply supported beam's mid-span short by ``0.8 (h / L)^2``. A shell edge or an expanded
    beam takes the forces of a linear element (:meth:`LoadLine.nodal_loads`): exact in the resultant and its moment,
    reported as a note.
    """
    from ada.fem.formats import conversion_report

    nodal = LoadLine.summed_beam_nodal_loads(load.segments, lambda el: el.id in deck.u1_elements)
    rows = [(node.id, dof + 1, f[dof]) for node, f in nodal for dof in range(6)]
    if any(seg.edge is not None or seg.elem.id not in deck.u1_elements for seg in load.segments):
        conversion_report.current().note(
            STAGE,
            "LoadLine",
            load.name,
            "a line load on a shell edge or an expanded beam is written as the consistent nodal forces of the elements "
            "it acts on, linear or quadratic (*CLOAD): CalculiX has no line load in global components and this writer "
            "has no shell edge form",
            n_nodes=len(nodal),
        )
    return "** Name: {0}   Type: Line load as nodal loads\n*Cload{1}\n{2}".format(
        load.name, _amplitude_param(load), _cload_lines(rows)
    )
