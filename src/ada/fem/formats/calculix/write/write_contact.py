"""Contact in a CalculiX deck: ``*SURFACE``, ``*SURFACE INTERACTION`` and ``*CONTACT PAIR``.

All three are model data (CalculiX 2.23 manual): a pair is active from the first step on, so the model's interactions
and those of the first step are written here, once, and no step holds any. What ccx has no form for is refused by name:
general contact, a pair without two element surfaces, and a pair that begins in a later step. In a deck without a step,
which runs no analysis, it is left out and reported instead.

A pair is face-to-face penalty contact (``TYPE=SURFACE TO SURFACE``), the one type adapy's interactions have. Its
pairing is renewed every increment and kept within it, so the SMALL SLIDING of other types has no meaning here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.fem.exceptions import IncompatibleElements
from ada.fem.interactions import ContactTypes, IntPropTypes

if TYPE_CHECKING:
    from ada import Assembly, Part
    from ada.fem import Interaction, InteractionProperty, Surface

#: The slope of a linear pressure-overclosure curve over the Young's modulus of the bodies in contact: "usually 5 to 50
#: times", and 50 is ccx's own default (CalculiX 2.23 manual, *SURFACE BEHAVIOR). That default takes the modulus of the
#: deck's first material, whichever it is, so the slope is written out.
CONTACT_SLOPE = 50.0

#: The stick slope of friction over the slope above: "about 100 times smaller" (manual, *FRICTION).
STICK_SLOPE = 0.01


def contact_str(part: Part, assembly: Assembly, steps) -> str:
    """The surfaces, interaction properties and contact pairs of the model, or nothing if it has no interaction."""
    from ada.fem.formats import conversion_report

    from .write_loads import STAGE
    from .writer import interactions_str, surface_str

    written: list[Interaction] = []
    for interaction, step in _interactions(part, assembly, steps):
        try:
            _refuse(interaction, step, steps)
            # rendered here as well, so what one surface cannot say is found before its pair is kept
            for surface in (interaction.surf1, interaction.surf2):
                surface_rows(surface)
        except IncompatibleElements as e:
            if steps:
                raise
            conversion_report.current().omitted(STAGE, "Interaction", interaction.name, str(e))
            continue
        written.append(interaction)
    if not written:
        return ""

    blocks: dict[tuple[str, str], tuple[object, str]] = {}

    def once(kind: str, obj, text: str) -> None:
        """Each name once. A name is upper-cased by ccx, and a second surface of it would extend the first."""
        held = blocks.setdefault((kind, obj.name.upper()), (obj, text))
        if held[0] is not obj and held[1] != text:
            raise ValueError(f"calculix writer: two different contact {kind} are named {obj.name!r}")

    for interaction in written:
        for surface in (interaction.surf1, interaction.surf2):
            once("surfaces", surface, surface_str(surface))
    for interaction in written:
        prop = interaction.interaction_property
        pairs = [i for i in written if i.interaction_property.name.upper() == prop.name.upper()]
        once("properties", prop, interaction_property_str(prop, _youngs_modulus(pairs, part)))
    nsets = {name.upper() for fem in (part.fem, assembly.fem) for name in fem.nsets}
    return "\n".join([text for _, text in blocks.values()] + [interactions_str(i, nsets) for i in written])


def _interactions(part: Part, assembly: Assembly, steps):
    """Every interaction of the model and the step that holds it (None: the model), each once."""
    held = [(i, None) for fem in (assembly.fem, part.fem) for i in fem.interactions.values()]
    held += [(i, step) for step in steps for i in step.interactions.values()]
    seen = set()
    for interaction, step in held:
        if id(interaction) not in seen:
            seen.add(id(interaction))
            yield interaction, step


def _refuse(interaction: Interaction, step, steps) -> None:
    if interaction.type != ContactTypes.SURFACE:
        raise IncompatibleElements(
            f'Calculix writer: interaction "{interaction.name}" is of type {interaction.type}; CalculiX has contact '
            "between two surfaces only"
        )
    if interaction.surf1 is None or interaction.surf2 is None:
        raise IncompatibleElements(f'Calculix writer: interaction "{interaction.name}" does not name two surfaces')
    if step is not None and step is not steps[0]:
        raise IncompatibleElements(
            f'Calculix writer: interaction "{interaction.name}" begins in step "{step.name}"; a CalculiX contact pair '
            "is model data, active from the first step on"
        )


def surface_rows(surface: Surface) -> list[str]:
    """The data lines of an element surface: an element set, or an element, and its face.

    The faces of a solid are numbered as in Abaqus (S1 to S6; manual, *SURFACE) and a shell's are SPOS and SNEG. A solid
    entry that names no face is its free faces, as Abaqus reads it, which ccx does not work out."""
    if surface.type != surface.TYPES.ELEMENT:
        raise IncompatibleElements(
            f'Calculix writer: surface "{surface.name}" is made of nodes; face-to-face contact takes element faces'
        )
    fem_sets = surface.fem_set if isinstance(surface.fem_set, list) else [surface.fem_set]
    sides = (
        surface.el_face_index if isinstance(surface.el_face_index, list) else [surface.el_face_index] * len(fem_sets)
    )
    entries = [
        (fs.name, fs.members, side) for fs, side in zip(fem_sets, sides) if fs is not None and not surface.id_refs
    ]
    for ref, side in surface.id_refs or ():
        named = isinstance(ref, str)
        members = (
            surface.parent.sets.get_elset_from_name(ref).members if named else [surface.parent.elements.from_id(ref)]
        )
        entries.append((ref, members, side))

    rows = []
    for ref, members, side in entries:
        rows += _entry_rows(surface, ref, members, side)
    if not rows:
        raise IncompatibleElements(f'Calculix writer: surface "{surface.name}" has no element face')
    return rows


def _entry_rows(surface: Surface, ref, members, side) -> list[str]:
    from ada.fem.formats.abaqus.write.write_surfaces import shell_face_label
    from ada.fem.shapes.definitions import ShellShapes, SolidShapes
    from ada.fem.surfaces import free_face_indices, is_blank_side

    from .write_loads import _solid_face

    types = {getattr(el, "type", None) for el in members}
    no_face = side is None or is_blank_side(side)
    if types and all(isinstance(t, SolidShapes) for t in types):
        if not no_face:
            face = _solid_face(side)
            if face is not None:
                return [f"{ref}, S{face}"]
        else:
            free = free_face_indices(members)
            if free is not None:
                return [f"{el.id}, S{i + 1}" for el, faces in zip(members, free) for i in faces]
    elif types and all(isinstance(t, ShellShapes) for t in types) and not no_face:
        return [f"{ref}, {shell_face_label(side)}"]
    raise IncompatibleElements(
        f'Calculix writer: surface "{surface.name}" on {sorted(map(str, types))} with side {side!r}; contact takes the '
        "faces of solids and one side (SPOS, SNEG) of shells"
    )


def _youngs_modulus(pairs: list[Interaction], part: Part) -> float:
    """The largest Young's modulus of the elements in contact through one property."""
    from ada.fem.surfaces import _region_groups

    sections = {
        id(el.fem_sec): el.fem_sec
        for pair in pairs
        for surface in (pair.surf1, pair.surf2)
        for members, _ in _region_groups(surface)
        for el in members
        if el.fem_sec is not None
    }
    materials = [sec.material for sec in sections.values()] or list(part.materials)
    return max(float(mat.model.E) for mat in materials)


def interaction_property_str(prop: InteractionProperty, youngs_modulus: float) -> str:
    """``*SURFACE INTERACTION`` with its ``*SURFACE BEHAVIOR``, which penalty contact requires, and ``*FRICTION``.

    ccx has no hard penalty contact: it reads HARD as LINEAR with default constants. HARD and PENALTY are written as
    LINEAR with the slope, and reported as approximated: surfaces under pressure ``p`` overlap by ``p / slope``."""
    from ada.fem.formats import conversion_report

    from .write_loads import STAGE, ccx_number

    rep = conversion_report.current()
    slope = CONTACT_SLOPE * youngs_modulus
    out = [f"*Surface Interaction, name={prop.name}"]
    if prop.pressure_overclosure.upper() == IntPropTypes.TABULAR:
        if not prop.tabular:
            raise ValueError(f"calculix writer: interaction property {prop.name!r} is TABULAR and has no table")
        out.append("*Surface Behavior, pressure-overclosure=TABULAR")
        out += [f" {ccx_number(row[0])}, {ccx_number(row[1])}" for row in prop.tabular]
        rep.note(
            STAGE,
            "*SURFACE BEHAVIOR",
            prop.name,
            "CalculiX keeps the pressure constant past the last overclosure of a table",
            last_overclosure=float(prop.tabular[-1][1]),
        )
    else:
        out += ["*Surface Behavior, pressure-overclosure=LINEAR", f" {ccx_number(slope)}"]
        rep.approximated(
            STAGE,
            "*SURFACE BEHAVIOR",
            prop.name,
            "CalculiX has no hard penalty contact; written as a linear pressure-overclosure curve, so surfaces under "
            "pressure overlap by the pressure over its slope",
            pressure_overclosure=prop.pressure_overclosure,
            slope=slope,
        )
    if prop.friction:  # ccx refuses a coefficient of zero; without the card a contact has no friction
        stick = STICK_SLOPE * slope
        out += ["*Friction", f" {ccx_number(prop.friction)}, {ccx_number(stick)}"]
    return "\n".join(out)


def pair_options(interaction: Interaction, nsets=None) -> str:
    """The options of a ``*CONTACT PAIR`` from the interaction's fields, each leading with a comma. ``nsets``: the
    upper-case names of the deck's node sets, one of which ADJUST may name."""
    from ada.fem.formats import conversion_report

    from .write_loads import STAGE

    rep = conversion_report.current()
    correction = interaction.metadata.get("geometric_correction", None)
    if correction is not None and str(correction).upper() != "NONE":
        rep.omitted(
            STAGE, "*CONTACT PAIR", interaction.name, "CalculiX has no geometric correction", correction=correction
        )
    if interaction.constraint is not None and str(interaction.constraint).upper() != "PENALTY":
        rep.approximated(
            STAGE,
            "*CONTACT PAIR",
            interaction.name,
            "the contact constraint is enforced by a penalty",
            constraint=str(interaction.constraint),
        )
    adjust = interaction.metadata.get("adjust", None)
    if adjust is None:
        return ""
    if not isinstance(adjust, str):
        return f", adjust={float(adjust):.10E}"  # ccx reads 18 characters
    if nsets is not None and adjust.upper() not in nsets:
        raise ValueError(
            f"calculix writer: interaction {interaction.name!r} adjusts node set {adjust!r}, which the deck has not"
        )
    return f", adjust={adjust}"
