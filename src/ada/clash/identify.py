"""Find the joints in a model, group them by type, and say who could detail each group.

INPUT IS THE MODEL'S SOURCE, NEVER THE GLB. The GLB is triangles: it has no members, no sections
and no axes, and every primitive below takes a ``Beam`` or a ``Plate``. So a check runs on the
source the scene was loaded from -- an IFC file, a Sesam/Genie XML, a FEM, a compiled procedural
model -- and a source whose reader yields only shapes is answered with ``counts.members == 0`` and
a sentence, rather than with a mesh pass core does not have.

THREE PASSES, ONE JOINT PER CONTACT NODE:

* beam-to-beam -- ``Connections.find``, which already folds the pairwise clash results into one
  joint per node (its ``nmap``). Core does not re-do that grouping.
* plate-to-beam -- ``find_beams_connected_to_plate`` per plate.
* plate-to-plate -- ``find_edge_connected_perpendicular_plates``.

The passes are kept separate because their primitives are, and because a deployment without an
OCC-capable backend can still run the first: the plate passes reach the CAD backend for distances,
the beam pass does not. A pass that cannot run is reported in ``warnings`` and leaves its joints
uncounted rather than silently contributing none -- "no plate joints" and "plate joints were never
looked for" are different answers, and only one of them is a reason to trust the number.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ada.api.connections.spec import RegisteredConnection
from ada.api.member_frames import MemberFrames
from ada.base.units import Units
from ada.clash import convex_contact, native_joints
from ada.clash.builtin_names import CORE_PASS_NAMES  # noqa: F401 - re-exported
from ada.clash.classify import describe_member, type_key_for, type_label_for
from ada.clash.joint_ids import JointIds, joint_ids
from ada.clash.lengths import metres_per_unit, units_of
from ada.clash.match import _angle_between, applicable_specs
from ada.clash.options import ClashOptions
from ada.clash.passes import (
    BUILTIN_CHECKER,
    ClashPass,
    get_checker,
    passes_for,
    register_pass,
    selected_passes,
)
from ada.clash.result import (
    ClashContact,
    ClashResult,
    JointMember,
    JointRecord,
    group_joints,
)
from ada.config import logger

__all__ = ["ClashOptions", "identify_joints", "ids_of", "run_clash_check"]


@dataclass
class _Found:
    """One contact, before it is classified."""

    members: list[Any]
    centre: tuple[float, float, float]
    landing: Any | None = None
    #: The PASS that found it. Part of the joint's id, so it is a wire constant. Left empty, the
    #: registry stamps the name of the pass that returned it -- a default naming core's beam pass
    #: would credit every contributed pass's joints to core.
    origin: str = ""
    #: What the pass measured, where it measured anything -- contact normal, penetration depth,
    #: patch area. Core carries it and never reads it; a connection builder receives it as its
    #: ``clash`` argument, which is what a generator sizes its output from. A plain mapping is
    #: read into a :class:`ClashContact` when the joint is recorded.
    contact: ClashContact | Mapping[str, Any] | None = None
    #: Which member is ``incoming`` and which ``landing``, by member name, where the pass resolved
    #: it. Left empty, the roles follow ``landing``: that member lands, the others are incoming.
    roles: Mapping[str, str] | None = None
    #: Which end of each member is at the contact (``start`` | ``end``), by member name.
    ends: Mapping[str, str] | None = None


@dataclass
class IdentifyOutcome:
    joints: list[_Found] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    #: Per pass: whether it ran and what it found, INCLUDING the ones that were available and not
    #: selected. "Not run" and "found nothing" are different answers.
    passes: list[dict] = field(default_factory=list)


def _part_for(model, root: str | None):
    """The subtree a check is scoped to, or the whole model."""
    if not root:
        return model
    for part in model.get_all_subparts(include_self=True):
        if part.name == root:
            return part
    raise ValueError(f"no part named {root!r} in this model to scope the check to")


def _centre_of(node) -> tuple[float, float, float]:
    point = getattr(node, "p", node)
    return (float(point[0]), float(point[1]), float(point[2]))


def identify_joints(model, options: ClashOptions | None = None) -> IdentifyOutcome:
    """Run the three passes over ``model`` and return the raw contacts."""

    options = options or ClashOptions()
    outcome = IdentifyOutcome()
    part = _part_for(model, options.root)

    beams = list(part.get_all_physical_objects(by_type=_beam_type()))
    plates = list(part.get_all_physical_objects(by_type=_plate_type()))
    outcome.counts["members"] = len(beams) + len(plates)
    outcome.counts["beams"] = len(beams)
    outcome.counts["plates"] = len(plates)

    if not beams and not plates:
        # Not a failure: a STEP or a shape-only IFC read yields no members at all, and the honest
        # answer is that this source cannot be checked -- not that it has no joints.
        outcome.warnings.append(
            "this source yielded no beams or plates, so there is nothing to find joints between. "
            "A clash check runs on a source adapy reads into members; a shapes-only read has none."
        )
        return outcome

    checker = get_checker(options.checker)
    if checker is None:
        # Named but not registered HERE: the check was routed to a pool that does not carry the
        # checker's code. Said in words rather than run as core's -- a result labelled with one
        # engine and produced by another is the one answer nobody could explain afterwards.
        outcome.warnings.append(
            f"clash checker {options.checker!r} is not registered in this process, so nothing was checked"
        )
        outcome.passes = []
        return outcome

    ran: list[dict] = []
    for clash_pass in _passes_to_run(checker.name, options.passes):
        if clash_pass.fn is None:
            ran.append({"name": clash_pass.name, "ran": False, "reason": "registered without an implementation"})
            continue
        try:
            found = list(clash_pass.fn(part, options, beams=beams, plates=plates))
        except Exception as exc:  # noqa: BLE001 - a pass that cannot run must SAY so, not vanish
            # Reported per pass rather than aborting the check: the passes answer different
            # questions, and one that cannot run is no reason to withhold the answers of the
            # others. "This pass failed" and "this pass found nothing" stay distinguishable.
            logger.exception(f"clash: the {clash_pass.name} pass failed")
            outcome.warnings.append(f"{clash_pass.name} pass failed: {exc}")
            ran.append({"name": clash_pass.name, "ran": False, "reason": str(exc)})
            continue
        for item in found:
            item.origin = item.origin or clash_pass.name
            # Typed here rather than when the joint is recorded: a detail job reuses these very
            # objects and hands `contact` to a builder, which must get what a result reader gets.
            item.contact = ClashContact.from_dict(item.contact)
        outcome.joints.extend(found)
        # Counted in `passes`, not in `counts`: `counts` OMITS what was not measured rather than
        # zeroing it, and a per-pass tally that wrote 0 for a pass that never ran would be exactly
        # the confusion that rule exists to prevent.
        ran.append({"name": clash_pass.name, "ran": True, "found": len(found)})

    # Passes that exist and were NOT asked for are reported too: a panel offers the difference as
    # a checkbox, and a reader who sees no plate joints deserves to know whether any were sought.
    selected_names = {entry["name"] for entry in ran}
    # Core's checker reports every registered pass, as it always has -- an explicit list may name any
    # of them. A contributed checker reports only its own: another engine's passes are not "not
    # selected", they belong to a check that was not run.
    from ada.clash.passes import all_passes

    reportable = all_passes() if checker.name == BUILTIN_CHECKER else passes_for(checker.name)
    for clash_pass in reportable:
        if clash_pass.name not in selected_names:
            ran.append(
                {
                    "name": clash_pass.name,
                    "ran": False,
                    "reason": "not selected",
                    "capability": clash_pass.capability,
                }
            )
    outcome.passes = ran
    return outcome


def _passes_to_run(checker_name: str, names) -> tuple[ClashPass, ...]:
    """The checker's passes, narrowed by an explicit ``passes`` list where one was sent.

    Core's checker keeps its older reading of an explicit list -- any registered pass by name --
    so a request written before checkers existed runs what it always ran.
    """
    if checker_name == BUILTIN_CHECKER:
        return selected_passes(names)
    owned = passes_for(checker_name)
    if names is None:
        return owned
    wanted = {str(n) for n in names}
    return tuple(p for p in owned if p.name in wanted)


# ── core's own passes ────────────────────────────────────────────────────────────────────────
#
# Registered, not hard-coded, so core's passes and a plugin's are the same kind of thing and are
# selected, reported and filtered by the same machinery. A plugin contributing a mesh-level
# interference pass does not extend a special case; it adds an entry beside these.


def _beam_beam_pass(part, options: ClashOptions, *, beams, plates) -> list[_Found]:
    """Members meeting at a shared node -- axes only, no CAD kernel."""
    if not beams:
        return []
    if native_joints.available():
        # The compiled pass (adacpp), which is also the one the BROWSER runs -- see
        # `clash/native_joints.py` for why that matters and why this is not merely an optimisation.
        out = []
        for joint in native_joints.find_beam_joints(beams, options.out_of_plane_tol, options.point_tol):
            members = [beams[i] for i in joint["members"]]
            if len(members) < 2:
                continue
            # BY NAME, not in the order the backend returned them. A joint of three or more
            # members has no single angle and the classifier takes the one between its FIRST TWO,
            # so member order decides the angle bucket and with it the type key. Sorting here
            # means the key does not depend on which backend produced the joint, nor on which
            # release of it -- a dependence that is invisible until a backend changes its walk
            # order and a group silently re-types. The compiled pass sorts too; this is not
            # trusting it to.
            members.sort(key=lambda m: str(getattr(m, "name", "") or ""))
            out.append(
                _Found(
                    members=members,
                    centre=tuple(float(v) for v in joint["centre"]),
                    # `main_mem` is the Python pass's notion of which member the others land ON.
                    # The compiled pass does not rank them, and a spec that needs a landing
                    # resolves one itself (`match.bindings_for_spec`), so this stays None rather
                    # than guessing at an order the geometry does not state.
                    landing=None,
                    origin="beam-beam",
                )
            )
        return out

    from ada.api.containers.connections import Connections

    connections = Connections(parent=part)
    # Asked in metres, compared in the beams' own unit.
    per_metre = 1.0 / metres_per_unit(units_of(beams))
    connections.find(out_of_plane_tol=options.out_of_plane_tol * per_metre, point_tol=options.point_tol * per_metre)
    out = []
    for joint in connections:
        # `beams`, not `members`: JointBase names its own accessor after what a beam-to-beam
        # joint holds.
        members = list(joint.beams)
        if len(members) < 2:
            continue
        out.append(
            _Found(
                members=members,
                centre=_centre_of(joint.centre),
                landing=getattr(joint, "main_mem", None),
                origin="beam-beam",
            )
        )
    return out


def _plate_beam_pass(part, options: ClashOptions, *, beams, plates) -> list[_Found]:
    """Beams landing on a plate. Reaches the CAD backend for distances."""
    if not plates or not options.include_plate_joints:
        return []
    from ada.core.clash_check import BeamMidspanIndex, find_beams_connected_to_plate

    out = []
    index = BeamMidspanIndex(beams)
    for plate in plates:
        for beam in find_beams_connected_to_plate(plate, beams, index=index):
            out.append(
                _Found(
                    members=[plate, beam],
                    centre=_centre_of(index.frames.point(plate, plate.poly.origin)),
                    landing=beam,
                    origin="plate-beam",
                )
            )
    return out


def _plate_plate_pass(part, options: ClashOptions, *, beams, plates) -> list[_Found]:
    """Plates meeting edge-on or mid-span. Reaches the CAD backend for distances."""
    if not plates or not options.include_plate_joints:
        return []
    from ada.api.member_frames import MemberFrames
    from ada.core.clash_check import find_edge_connected_perpendicular_plates

    # PlateConnections has no `.edges` -- it carries two dicts, `edge_connected` and
    # `mid_span_connected`, each `Plate -> [Plate, ...]` and each recorded from BOTH sides of a
    # pair (`test_plate_checking.py` pins this). Dedup by the unordered pair, or every touching
    # pair would be reported twice.
    frames = MemberFrames()
    connections = find_edge_connected_perpendicular_plates(plates, frames, tolerances_in_metres=True)
    seen: set[frozenset] = set()
    out = []
    for mapping in (connections.edge_connected, connections.mid_span_connected):
        for pl1, others in mapping.items():
            for pl2 in others:
                key = frozenset((pl1.guid, pl2.guid))
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    _Found(
                        members=[pl1, pl2],
                        centre=_centre_of(frames.point(pl1, pl1.poly.origin)),
                        landing=None,
                        origin="plate-plate",
                    )
                )
    return out


# ``CORE_PASS_NAMES`` (core's own passes, by name) lives in ``builtin_names`` and is re-exported
# from here, where it always was.


register_pass(
    ClashPass(
        name="beam-beam",
        label="Beams meeting at a shared node",
        fn=_beam_beam_pass,
        priority=0,
    )
)
register_pass(
    ClashPass(
        name="plate-beam",
        label="Beams landing on a plate",
        fn=_plate_beam_pass,
        needs_backend=True,
        priority=10,
    )
)
register_pass(
    ClashPass(
        name="plate-plate",
        label="Plates meeting edge-on or mid-span",
        fn=_plate_plate_pass,
        needs_backend=True,
        priority=20,
    )
)

# Core's convex-contact checker and its pass, where adacpp carries the pass (see convex_contact).
convex_contact.register()


def _beam_type():
    from ada import Beam

    return Beam


def _plate_type():
    from ada import Plate

    return Plate


def _plate_passes(part, beams, plates, outcome: IdentifyOutcome) -> None:
    """The two plate passes. Kept apart from the beam pass because they need the CAD backend and
    it does not -- a deployment without one still gets beam joints rather than nothing."""
    from ada.core.clash_check import BeamMidspanIndex, find_beams_connected_to_plate

    try:
        index = BeamMidspanIndex(beams)
        for plate in plates:
            attached = find_beams_connected_to_plate(plate, beams, index=index)
            for beam in attached:
                outcome.joints.append(
                    _Found(
                        members=[plate, beam],
                        centre=_centre_of(index.frames.point(plate, plate.poly.origin)),
                        landing=beam,
                        origin="plate-beam",
                    )
                )
    except Exception as exc:  # noqa: BLE001
        logger.exception("clash: the plate-to-beam pass failed")
        outcome.warnings.append(f"plate-to-beam pass failed: {exc}")

    try:
        from ada.api.member_frames import MemberFrames
        from ada.core.clash_check import find_edge_connected_perpendicular_plates

        # PlateConnections has no `.edges` -- it carries two dicts, `edge_connected` and
        # `mid_span_connected`, each `Plate -> [Plate, ...]` and each recorded from BOTH sides
        # of a pair (`test_plate_checking.py` pins this). Dedup by the unordered pair, or every
        # touching pair would be reported twice.
        frames = MemberFrames()
        connections = find_edge_connected_perpendicular_plates(plates, frames)
        seen: set[frozenset] = set()
        for mapping in (connections.edge_connected, connections.mid_span_connected):
            for pl1, others in mapping.items():
                for pl2 in others:
                    key = frozenset((pl1.guid, pl2.guid))
                    if key in seen:
                        continue
                    seen.add(key)
                    outcome.joints.append(
                        _Found(
                            members=[pl1, pl2],
                            centre=_centre_of(frames.point(pl1, pl1.poly.origin)),
                            landing=None,
                            origin="plate-plate",
                        )
                    )
    except Exception as exc:  # noqa: BLE001
        logger.exception("clash: the plate-to-plate pass failed")
        outcome.warnings.append(f"plate-to-plate pass failed: {exc}")


def ids_of(model, found: Sequence[_Found]) -> JointIds:
    """The ids of ``found``, every contact :func:`identify_joints` gave for ``model``
    (``ada.clash.joint_ids``): what the check stamps and what a detail job finds a joint by."""
    return joint_ids(
        ((f.origin, (str(getattr(m, "name", "") or "") for m in f.members), f.centre) for f in found),
        mm_per_unit=Units.get_scale_factor(model.units, Units.MM),
    )


def run_clash_check(
    model,
    *,
    source_key: str,
    options: ClashOptions | None = None,
    capability_of: Callable[[RegisteredConnection], str | None] | None = None,
    source_sha256: str | None = None,
    provenance: Mapping[str, Any] | None = None,
) -> ClashResult:
    """Identify, classify, match and group -- the whole check, as one document.

    The joint ids are deterministic for a given (source, options) -- a hash of the contact's member
    names and its origin pass, and of its place where several joints share those
    (``ada.clash.joint_ids``). That is what lets a ``clash_detail`` job re-derive exactly the
    joints a user selected from a CACHED result, without the ids having to be stored anywhere
    between the two calls.
    """
    options = options or ClashOptions()
    outcome = identify_joints(model, options)

    joints: list[JointRecord] = []
    frames = MemberFrames()
    for found, ident in zip(outcome.joints, ids_of(model, outcome.joints).ids):
        described = _with_roles(found, [describe_member(m, frames) for m in found.members])
        angle = _angle_between(found.members[0], found.members[1], frames) if len(found.members) >= 2 else None
        joints.append(
            JointRecord(
                id=ident,
                centre=found.centre,
                origin=found.origin,
                contact=found.contact,
                members=tuple(described),
                type_key=type_key_for(described, angle),
                type_label=type_label_for(described, angle),
                applicable=applicable_specs(
                    found.members, landing=found.landing, capability_of=capability_of, frames=frames
                ),
            )
        )

    checker = get_checker(options.checker)
    counts = dict(outcome.counts)
    counts["joints"] = len(joints)
    matched = sum(1 for j in joints if j.applicable)
    counts["joints_with_a_generator"] = matched
    # NOT zero-filled: a pass that did not run leaves its count absent, so "no plate joints" and
    # "plate joints were never looked for" stay different answers (see the module docstring).
    return ClashResult(
        source_key=source_key,
        source_sha256=source_sha256,
        options=options.to_dict(),
        joints=tuple(joints),
        groups=group_joints(joints),
        counts=counts,
        provenance=dict(provenance or {}),
        warnings=tuple(outcome.warnings),
        passes=tuple(outcome.passes),
        checker=options.checker or BUILTIN_CHECKER,
        checker_capability=checker.capability if checker is not None else None,
        units=model.units.value,
    )


def _with_roles(found: _Found, described: list[JointMember]) -> list[JointMember]:
    """Stamp each member's ``role`` and ``end`` from what the pass resolved.

    A pass that names roles explicitly wins. Otherwise ``landing`` decides: that member lands, the
    rest are incoming. A pass that resolved neither leaves both unset -- three columns meeting at a
    node have no landing, and inventing one would be the classifier's guess presented as geometry.
    """
    from dataclasses import replace

    roles = dict(found.roles or {})
    if not roles and found.landing is not None:
        landing_name = getattr(found.landing, "name", None)
        for member in found.members:
            name = getattr(member, "name", None)
            roles[name] = "landing" if member is found.landing or name == landing_name else "incoming"
    ends = dict(found.ends or {})
    if not roles and not ends:
        return described
    return [replace(d, role=roles.get(d.name), end=ends.get(d.name)) for d in described]
