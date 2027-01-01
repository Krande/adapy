from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:
    from ada import Beam, Plate
    from ada.api.member_frames import MemberFrames


class MemberRole(Enum):
    INCOMING = "incoming"
    LANDING = "landing"


class MemberKind(Enum):
    BEAM = auto()
    PLATE = auto()

    @staticmethod
    def of(elem: Any) -> MemberKind | None:
        """The kind of ``elem``, or None for anything that is no connection member (a primitive, a pipe, ...)."""
        from ada import Beam, Plate

        if isinstance(elem, Beam):
            return MemberKind.BEAM
        if isinstance(elem, Plate):
            return MemberKind.PLATE
        return None

    @staticmethod
    def from_ada_type(elem: Beam | Plate) -> MemberKind:
        """The kind of ``elem``; raises TypeError for anything that is not a beam or a plate (:meth:`of` does not)."""
        kind = MemberKind.of(elem)
        if kind is None:
            raise TypeError(f"Unsupported member type: {type(elem)!r}")
        return kind


@dataclass(frozen=True)
class AngleRange:
    min_deg: float
    max_deg: float

    def contains(self, value_deg: float) -> bool:
        v = ((value_deg + 180.0) % 360.0) - 180.0
        return self.min_deg <= v <= self.max_deg


@dataclass(frozen=True)
class MemberCriteria:
    role: MemberRole
    kind: MemberKind | None = None
    section_in: frozenset[str] | None = None
    #: ``Column`` / ``Girder`` / ``Brace`` -- the member's own axis classification, which a spec
    #: needs when its BUILDER does. A gusset between two girders is not a thing you can make
    #: between a column and a girder, and both are I-family, so ``section_in`` cannot tell them
    #: apart: a spec that declared only the family claimed every column head in the frame and the
    #: builder then refused the joint, which surfaces as a failed job rather than as a detail
    #: nobody was offered. A plate has no axis classification and so matches no such criterion.
    member_types: frozenset[str] | None = None
    angle_to_role: MemberRole | None = None
    angle_range: AngleRange | None = None
    predicate: Callable[[dict[MemberRole, Any]], bool] | None = None

    def matches_single(self, member: Beam | Plate, frames: MemberFrames | None = None) -> bool:
        """Whether ``member`` has the kind, section and axis classification asked for. The classification is how
        the member stands in the world; ``frames`` keeps the placements resolved over many calls."""
        from ada import Beam, Plate

        if self.kind is not None and MemberKind.from_ada_type(member) is not self.kind:
            return False
        if self.section_in is not None:
            allowed = {s.upper() for s in self.section_in}
            if isinstance(member, Beam):
                sec_name = member.section.type.value.upper()
                if sec_name not in allowed:
                    return False
            elif isinstance(member, Plate):
                if "PLATE" not in allowed:
                    return False
        if self.member_types is not None:
            wanted = {t.upper() for t in self.member_types}
            try:
                member_type = _world_member_type(member, frames)
            except Exception:  # noqa: BLE001 - a member whose axis cannot be classified matches no type
                return False
            if member_type is None or str(member_type).upper() not in wanted:
                return False
        return True


def _world_member_type(member: Beam | Plate, frames: MemberFrames | None) -> str:
    from ada.api.member_frames import MemberFrames

    return (frames or MemberFrames()).member_type(member)


SampleSynth = Callable[
    ["ConnectionSpec", dict[str, dict[str, Any]]],
    dict[MemberRole, Any],
]


@dataclass(frozen=True)
class ConnectionSpec:
    name: str
    roles: tuple[MemberCriteria, ...]
    tags: frozenset[str] = frozenset()
    priority: int = 0
    defaults: dict[str, dict[str, Any]] | None = None
    """Optional default inputs for `build_component(spec.name, defaults)`.

    Same shape as the `inputs` arg to `build_sample`/`build_component`.
    Used by the CI bake job to pick representative inputs for each spec
    when generating preview GLBs, and by the frontend to pre-fill the
    configuration form. Specs without defaults are skipped during the
    bake."""
    synth_sample: SampleSynth | None = None
    """Optional spec-level sample-synthesis hook.

    Signature: ``(spec, inputs) -> dict[MemberRole, Beam | Plate]``.
    ``build_sample(spec, inputs)`` calls it first when present; the
    default beam-from-line logic only runs when this is None.

    Used by specs whose sample geometry can't be expressed by the
    default BEAM placement rule — e.g. a spec with a PLATE member,
    or a stub-style spec that needs to fabricate the boolean cuts
    its handler expects. Lives next to the spec declaration so the
    spec, its handler, and its sample synth stay co-located.
    """
    capability: str | None = None
    """The worker pool that serves this spec, when the registering
    package knows it. Left ``None``, the heartbeat attributes it to the
    worker's single non-``base`` capability -- which a worker serving
    several pools cannot answer, so a contributed spec on such a worker
    would otherwise read as a built-in. Naming it here is what lets a
    spec's PROVIDER be told apart, and offered or hidden, by pool."""


ConnectionBuilder = Callable[..., Any]


@dataclass
class RegisteredConnection:
    spec: ConnectionSpec
    fn: ConnectionBuilder


class NotApplicable(Exception):
    """Raised by a builder to DECLINE a joint its spec's criteria matched but its own finer
    prerequisites do not -- "not mine, try the next spec", which is not an error.

    A spec's role criteria (kind, section family, angle) are coarse; a builder may need more (a
    stub detail needs boolean cuts on a member; a gusset needs room). Declining lets the detail run
    fall through to the joint's next applicable spec from the same provider, in priority order, the
    way a provider's own design loop does -- instead of recording the joint as failed.

    A provider on a core older than this class raises its own exception of the same NAME; the
    detail loop recognises that too (by name), so a provider can subclass this when it is present
    and keep working where it is not.
    """


#: The ``Connection.metadata`` key under which a builder lists the seams it could NOT build -- a
#: connection that is built but missing welds. A list of ``{"place", "weld_type", "reason"}`` dicts
#: (all strings: where the seam would have run, e.g. "flange top"; the weld type it would have
#: been; why it was not made). A builder that skips a seam rather than failing the whole joint puts
#: it here, and the detail run (``ada.clash.detail.build_detail``) reports it per joint in
#: ``stats["weld_failures"]`` -- otherwise the seam is silently absent from the model.
WELD_FAILURES_KEY = "weld_failures"


_REGISTRY: dict[str, RegisteredConnection] = {}


def register_connection(spec: ConnectionSpec):
    def deco(fn: ConnectionBuilder) -> ConnectionBuilder:
        if spec.name in _REGISTRY:
            raise ValueError(f"Connection spec already registered: {spec.name!r}")
        _REGISTRY[spec.name] = RegisteredConnection(spec=spec, fn=fn)
        return fn

    return deco


def list_specs() -> list[ConnectionSpec]:
    return [r.spec for r in _REGISTRY.values()]


def get_spec(name: str) -> ConnectionSpec:
    return _REGISTRY[name].spec


def get_registered(name: str) -> RegisteredConnection:
    return _REGISTRY[name]


def all_registered() -> list[RegisteredConnection]:
    return list(_REGISTRY.values())


def _clear_registry() -> None:
    _REGISTRY.clear()


def unregister_modules(prefixes: Iterable[str]) -> list[str]:
    """Drop every spec whose builder was defined in a module under one of ``prefixes``.

    A hot reload re-imports a connection library, and ``register_connection`` refuses a name it
    already holds; removing the library's own entries first lets the re-import register them
    again while specs other packages contributed stay registered. Returns the removed names.
    """
    wanted = tuple(prefixes)

    def _owned(module: str) -> bool:
        return any(module == p or module.startswith(p + ".") for p in wanted)

    removed = [name for name, reg in _REGISTRY.items() if _owned(getattr(reg.fn, "__module__", "") or "")]
    for name in removed:
        del _REGISTRY[name]
    return removed


#: The range a beam role's ``length`` input may take [m]: positive, and no longer than a sample
#: joint has any use for (a stock length).
MEMBER_LENGTH_RANGE_M = (0.0, 12.0)


def role_input_fields(role: MemberCriteria) -> list[str]:
    """The per-role inputs ``build_sample`` reads for ``role``: a section and a length for a beam (and
    its outer and inner corner radii, where the role takes box sections), the thickness and extent
    for a plate, and an angle wherever the role carries an angle criterion."""
    if role.kind is MemberKind.PLATE:
        fields = ["thickness", "width", "height"]
    else:
        fields = ["section", "length"]
        if role.section_in is None or "BOX" in {s.upper() for s in role.section_in}:
            fields += ["corner_radius", "corner_radius_inner"]
    if role.angle_to_role is not None or role.angle_range is not None:
        fields.append("angle_deg")
    return fields


def spec_to_form_schema(spec: ConnectionSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "tags": sorted(spec.tags),
        "priority": spec.priority,
        "defaults": spec.defaults,
        "roles": [
            {
                "role": role.role.value,
                "kind": role.kind.name if role.kind is not None else None,
                "section_in": sorted(role.section_in) if role.section_in is not None else None,
                "angle_to_role": role.angle_to_role.value if role.angle_to_role is not None else None,
                "angle_range": (
                    {"min_deg": role.angle_range.min_deg, "max_deg": role.angle_range.max_deg}
                    if role.angle_range is not None
                    else None
                ),
                "has_predicate": role.predicate is not None,
                "fields": role_input_fields(role),
                **(
                    {"length_range": {"min_m": MEMBER_LENGTH_RANGE_M[0], "max_m": MEMBER_LENGTH_RANGE_M[1]}}
                    if "length" in role_input_fields(role)
                    else {}
                ),
            }
            for role in spec.roles
        ],
    }
