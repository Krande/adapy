"""Convex-contact runs on a viewer GLB, and the hand-off from a run's clashes to a connection builder.

THE CHECK. :func:`check_glb` measures the members of a viewer GLB with adacpp
(``adacpp.clash.find_glb_contacts``) and returns the run as a sidecar (``ada.clash.sidecar``). A
browser runs the same C++ on the same bytes through adacpp's wasm module and posts the same document,
so a run is a run whichever engine made it.

THE HAND-OFF. A run names its members as the GLB does. A builder needs the members themselves, so a
detail job rebuilds the model from the run's target, BINDS each clash's two members by name
(:func:`bind_members`), and turns the stored clash into exactly what a clash pass hands a builder
(:func:`found_for`): the members incoming-first, the landing member, the end, and the contact in
core's vocabulary -- the measured contact from the run, patch polygons included, never re-measured.
Which member is incoming is decided here, from the rebuilt members' axes, because the GLB has none.

ROLES ON THE RUN. Annotating a run (:func:`annotate_applicable`) writes each clash's ``roles`` --
``{"incoming": k, "landing": l}``, member indices -- so a viewer can tell the two apart without
rebuilding anything. From the bound members where they resolve them; where they do not (a model whose
provider cannot be read into members in this process, a name that does not bind), from the members'
MESHES in the GLB (:func:`mesh_anchors`: a beam-like mesh's two ends on its principal axis, a plate's
centroid), judged by the same nearest-anchor rule.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from functools import cache
from typing import Any, Callable, Mapping, Sequence

from ada.clash.contact_criteria import (  # noqa: F401 - re-exported, from where it was
    ELONGATED,
)
from ada.clash.lengths import metres_per_unit, units_of
from ada.clash.sidecar import ContactRecord, ContactRun, run_from_glb_contacts
from ada.config import logger

__all__ = [
    "MemberBinding",
    "annotate_applicable",
    "available",
    "bind_members",
    "check_glb",
    "found_for",
    "founds_by_id",
    "member_vertices",
    "mesh_anchors",
    "roles_from_meshes",
]


def available() -> bool:
    """Whether the installed adacpp can measure a viewer GLB."""
    try:
        import adacpp.clash  # noqa: PLC0415 - probing an optional backend

        return hasattr(adacpp.clash, "find_glb_contacts")
    except Exception:  # noqa: BLE001 - an adacpp that cannot import is one that cannot answer
        return False


def _adacpp_version() -> str:
    try:
        from importlib.metadata import version  # noqa: PLC0415

        return str(version("ada-cpp"))
    except Exception:  # noqa: BLE001 - not installed, or installed without metadata
        return "unknown"


def check_glb(
    glb: bytes,
    *,
    target: Mapping[str, Any],
    glb_key: str,
    up_axis: str = "z",
    options: Mapping[str, Any] | None = None,
    engine: str = "worker",
    run_id: str | None = None,
) -> ContactRun:
    """Measure the members of the viewer GLB ``glb`` (the bytes stored at ``glb_key``).

    The contacts are judged here, at detection time, by ``min_contact_area``,
    ``min_contact_width_ratio`` and ``keep_penetration_depth`` (each defaulting to the checker's,
    ``ada.clash.contact_criteria``): a run is complete without an annotate. The width is judged by
    the members' meshes in the GLB (it carries no sections); an annotate judges it again by the
    rebuilt members, where their walls are known."""
    import adacpp.clash  # noqa: PLC0415 - guarded by available()

    from ada.clash.contact_criteria import ContactCriteria

    raw = dict(options or {})
    criteria = ContactCriteria.from_options(raw)
    opts = {
        "security_margin": float(raw.get("security_margin", adacpp.clash.DEFAULT_SECURITY_MARGIN)),
        "min_contact_area": criteria.min_contact_area,
        "line_contact_thickness": float(raw.get("line_contact_thickness", adacpp.clash.DEFAULT_LINE_CONTACT_THICKNESS)),
    }
    found = adacpp.clash.find_glb_contacts(
        glb,
        up_axis=up_axis,
        security_margin=opts["security_margin"],
        min_contact_area=criteria.engine_min_contact_area,
        line_contact_thickness=opts["line_contact_thickness"],
    )
    opts.update(criteria.to_options())
    for i, j, reason in found["failures"]:
        logger.warning(f"clash: no contact measured between members {i} and {j}: {reason}")
    run = run_from_glb_contacts(
        found,
        run_id=run_id or uuid.uuid4().hex,
        created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        engine=engine,
        target=target,
        geometry={"key": glb_key, "sha256": hashlib.sha256(glb).hexdigest(), "up_axis": up_axis},
        options=opts,
        provenance={
            "adacpp": _adacpp_version(),
            "candidate_pairs": int(found["candidate_pairs"]),
            "below_min_area": int(found["below_min_area"]),
            "degenerate": [int(k) for k in found["degenerate"]],
        },
    )
    return _judged(run, None, lambda: member_vertices(run, lambda _key: glb))


def _judged(run: ContactRun, binding: MemberBinding | None, mesh_of: Callable[[], Mapping[int, Any]]) -> ContactRun:
    """``run`` without the contacts its criteria drop (``ContactCriteria.from_options(run.options,
    of_run=True)``: a rule a run's options do not name is off for it), counted in its provenance
    (``below_min_area``, ``below_min_width``). The members' thicknesses and ends come from the bound
    members where ``binding`` binds them, else from their meshes (``ada.clash.contact_criteria``).
    ``mesh_of`` reads every member's mesh, so it is asked at most once, when the first is needed."""
    from ada.clash.contact_criteria import ContactCriteria, member_shape, mesh_shape

    criteria = ContactCriteria.from_options(run.options, of_run=True)
    shapes: dict[int, Any] = {}
    mesh_of = cache(mesh_of)

    def shape_of(k: int):
        if k not in shapes:
            member = binding.member(k) if binding is not None else None
            found = member_shape(member, binding.frames) if member is not None else None
            if found is not None:
                found = found.scaled(metres_per_unit(units_of([member])))
            if found is None and k in mesh_of():
                found = mesh_shape(mesh_of()[k])
            shapes[k] = found
        return shapes[k]

    kept, below_area, below_width = criteria.judge(run.contacts, shape_of)
    if not below_area and not below_width:
        return run
    provenance = dict(run.provenance)
    for key, n in (("below_min_area", below_area), ("below_min_width", below_width)):
        if n:
            provenance[key] = int(provenance.get(key) or 0) + n
    return replace(run, contacts=tuple(kept), provenance=provenance)


class MemberBinding:
    """A run's members bound to a rebuilt model by name: ``member(k)`` or why not.

    A GROUP run spans several models: ``model`` is then a sequence, one rebuilt model per part of the
    run (``None`` for a part that did not rebuild), and each member binds by name inside its own
    part's model only -- the same name in two models is two members."""

    def __init__(self, run: ContactRun, model) -> None:
        from ada.api.member_frames import MemberFrames
        from ada.clash.geometry_source import normalise_label

        #: The bound members' placements, resolved once for all the clashes of the run.
        self.frames = MemberFrames()
        models = list(model) if isinstance(model, (list, tuple)) else None
        indices: list[dict[str, list[Any]] | None] = []
        # The same index by normalised name (one leading ``/`` optional), asked only on an exact miss:
        # a model read through ANOTHER provider's publish (a geometry provider) may spell a full name
        # without it.
        folded: list[dict[str, list[Any]] | None] = []
        for m in models if models is not None else [model]:
            if m is None:
                indices.append(None)
                folded.append(None)
                continue
            by_name: dict[str, list[Any]] = {}
            by_norm: dict[str, list[Any]] = {}
            for obj in m.get_all_physical_objects():
                name = str(getattr(obj, "name", "") or "")
                by_name.setdefault(name, []).append(obj)
                by_norm.setdefault(normalise_label(name), []).append(obj)
            indices.append(by_name)
            folded.append(by_norm)
        self._objects: list[Any] = []
        self._why: list[str | None] = []
        for m in run.members:
            part = int(m.get("part", 0)) if models is not None else 0
            by_name = indices[part] if 0 <= part < len(indices) else None
            if by_name is None:
                self._objects.append(None)
                self._why.append(f"the model of part {part} did not rebuild, so {m['name']!r} cannot be bound")
                continue
            hits = by_name.get(m["name"], []) or (folded[part] or {}).get(normalise_label(m["name"]), [])
            if len(hits) == 1:
                self._objects.append(hits[0])
                self._why.append(None)
            else:
                self._objects.append(None)
                self._why.append(
                    f"no member named {m['name']!r} in the rebuilt model"
                    if not hits
                    else f"{len(hits)} members are named {m['name']!r} in the rebuilt model; the clash cannot say which"
                )

    def member(self, k: int):
        return self._objects[k]

    def reason(self, k: int) -> str | None:
        return self._why[k]


def bind_members(run: ContactRun, model) -> MemberBinding:
    return MemberBinding(run, model)


def found_for(run: ContactRun, record: ContactRecord, binding: MemberBinding):
    """The stored clash as the ``_Found`` a clash pass returns -- incoming-first, landing resolved,
    the contact typed, its points in the members' unit, its patch polygons in ``contact.extras["patches"]``. Raises
    ``LookupError`` when either member does not bind, or the two are in different units."""
    from ada.clash.convex_contact import found_from_contact
    from ada.clash.result import ClashContact

    i, j = record.members
    for k in (i, j):
        if binding.member(k) is None:
            raise LookupError(binding.reason(k))
    members = [binding.member(i), binding.member(j)]
    try:
        # A run is in metres, as its GLB is. The members may not be, and a contact's points are in their unit.
        per_metre = 1.0 / metres_per_unit(units_of(members))
    except ValueError as exc:
        raise LookupError(str(exc)) from exc
    found = found_from_contact(
        members,
        {
            "i": 0,
            "j": 1,
            "near1": [v * per_metre for v in record.near_points[0]],
            "near2": [v * per_metre for v in record.near_points[1]],
            "normal": record.normal,
            "penetration_depth": record.distance,
            "contact_area": record.contact_area,
            # The patch decides which member's end is at the contact, where it can (`pick_incoming`).
            "patches": record.patches if per_metre == 1.0 else [p.scaled(per_metre) for p in record.patches],
        },
        float(run.options.get("security_margin", 0.0)),
        binding.frames,
    )
    # The patches are restated incoming-first there, like the near points and the normal.
    contact = dict(found.contact)
    extras = dict(contact.get("extras") or {})
    extras.update({"clash_id": record.id, "run_id": run.run_id})
    contact["extras"] = extras
    found.origin = "convex-contact"
    found.contact = ClashContact.from_dict(contact)
    return found


def founds_by_id(run: ContactRun, model, ids: Sequence[str]) -> tuple[dict[str, Any], dict[str, str]]:
    """``(by_id, problems)`` for the clashes ``ids`` of ``run``, against the rebuilt ``model``: the
    ``_Found`` of every clash whose members bind, and why for every one that does not."""
    binding = bind_members(run, model)
    by_id: dict[str, Any] = {}
    problems: dict[str, str] = {}
    for cid in ids:
        record = run.contact(cid)
        if record is None:
            problems[cid] = "not a clash of this run"
            continue
        try:
            by_id[cid] = found_for(run, record, binding)
        except LookupError as exc:
            problems[cid] = str(exc)
    return by_id, problems


def mesh_anchors(vertices) -> list[tuple[Any, str | None]] | None:
    """Where a member can be met, read off its MESH (``(n, 3)`` vertices, any frame): a body's two ends on its
    principal axis (through its centroid), however short it is, else -- a plate, a body with no axis -- its
    centroid twice (``contact_criteria.mesh_body``): the two anchor kinds ``ada.clash.convex_contact`` gives a
    rebuilt beam and plate, and the stand-in for the axes a GLB does not carry. ``None`` for fewer than two
    distinct points."""
    from ada.clash.contact_criteria import mesh_body

    body = mesh_body(vertices)
    if body is None:
        return None
    if not body.ends:
        return [(body.centroid, None), (body.centroid, None)]
    return [(body.ends[0], "start"), (body.ends[1], "end")]


def roles_from_found(record: ContactRecord, found, binding: MemberBinding) -> dict | None:
    """``{"incoming", "landing"}`` member indices of ``record`` from its bound ``_Found``, or None
    where the rebuilt members did not resolve them."""
    if found.landing is None:
        return None
    i, j = record.members
    incoming = j if found.members[0] is binding.member(j) else i
    return {"incoming": incoming, "landing": j if incoming == i else i}


def roles_from_meshes(record: ContactRecord, vertices: Mapping[int, Any]) -> dict | None:
    """``{"incoming", "landing"}`` from the two members' meshes (:func:`mesh_anchors`), by the rule a
    rebuilt member is judged by (``convex_contact.pick_incoming``); None without both meshes."""
    from ada.clash.convex_contact import pick_incoming

    i, j = record.members
    if i not in vertices or j not in vertices:
        return None
    picked = pick_incoming(
        mesh_anchors(vertices[i]), mesh_anchors(vertices[j]), record.near_points[0], patches=record.patches
    )
    if picked is None:
        return None
    incoming = i if picked[0] == 0 else j
    return {"incoming": incoming, "landing": j if incoming == i else i}


def member_vertices(
    run: ContactRun,
    get_bytes: Callable[[str], bytes],
    read_members: Callable[[bytes, str], Sequence[tuple[str, str, Any]]] | None = None,
) -> dict[int, Any]:
    """Each run member's vertices (Z-up model frame), by member index, read from the GLB(s) the run
    measured (``adacpp.clash.glb_members``, or ``read_members(glb, up_axis)``). A GLB whose sha256 no
    longer matches the run is skipped -- its element ids may name other members now -- and so is
    everything when adacpp cannot read a GLB here: those roles are then left unresolved."""
    if read_members is None:
        try:
            import adacpp.clash  # noqa: PLC0415 - optional backend
        except Exception:  # noqa: BLE001
            return {}
        if not hasattr(adacpp.clash, "glb_members"):
            return {}
        read_members = adacpp.clash.glb_members
    up_axis = str(run.geometry.get("up_axis") or "z")
    parts = run.parts or ({"key": run.geometry.get("key"), "sha256": run.geometry.get("sha256")},)
    # Which member each GLB element is: a group run's by (part, element), a one-GLB run's by its id.
    wanted: list[dict[str, int]] = [{} for _ in parts]
    for k, m in enumerate(run.members):
        p = int(m.get("part", 0)) if run.parts else 0
        if 0 <= p < len(wanted):
            wanted[p][str(m.get("element", m["id"])) if run.parts else str(m["id"])] = k
    out: dict[int, Any] = {}
    for p, part in enumerate(parts):
        if not wanted[p] or not part.get("key"):
            continue
        try:
            glb = get_bytes(str(part["key"]))
        except Exception as exc:  # noqa: BLE001 - one unreadable GLB leaves its roles unresolved
            logger.warning(f"clash: roles: could not read {part.get('key')}: {exc}")
            continue
        if hashlib.sha256(glb).hexdigest() != part.get("sha256"):
            logger.warning(f"clash: roles: {part.get('key')} changed since run {run.run_id}; its roles stay unresolved")
            continue
        for element, _name, verts in read_members(glb, up_axis):
            k = wanted[p].get(str(element))
            if k is not None:
                out[k] = verts
    return out


def annotate_applicable(
    run: ContactRun,
    model,
    capability_of: Callable[[Any], str | None] | None = None,
    *,
    vertices: Mapping[int, Any] | Callable[[], Mapping[int, Any]] | None = None,
) -> tuple[ContactRun, int]:
    """``run`` with each clash's ``applicable`` specs resolved against the rebuilt ``model`` (``None``:
    nothing rebuilt), and how many clashes could not be bound (left without specs).

    Each clash's ``roles`` too: from the bound members where they resolve them, else from the two
    members' meshes -- ``vertices`` by member index (:func:`member_vertices`), or a callable asked for
    them the first time one is needed -- so a run whose model cannot be rebuilt here still says which
    member is incoming. ``provenance["roles"]`` counts how each clash's roles were resolved.

    The run's criteria are applied first (``min_contact_area`` with ``keep_penetration_depth``, and
    ``min_contact_width_ratio``; ``ada.clash.contact_criteria``) -- again for a run measured by
    :func:`check_glb`, now with the rebuilt members' walls, and for the first time for a run a
    browser measured. ``provenance["below_min_area"]`` / ``["below_min_width"]`` count what they drop."""
    from ada.api.connections.spec import MemberKind
    from ada.clash.builtin_specs import register_builtin_specs
    from ada.clash.match import applicable_specs

    register_builtin_specs()
    binding = bind_members(run, model)
    meshes: Mapping[int, Any] | None = vertices if isinstance(vertices, Mapping) else None

    def mesh_of() -> Mapping[int, Any]:
        nonlocal meshes
        if meshes is None:
            meshes = (vertices() if callable(vertices) else None) or {}
        return meshes

    def mesh_roles(record: ContactRecord) -> dict | None:
        return roles_from_meshes(record, mesh_of())

    # The criteria go first: what is dropped gets no specs (``ada.clash.contact_criteria``).
    run = _judged(run, binding, mesh_of)

    unbound = 0
    counts = {"members": 0, "mesh": 0, "unresolved": 0}
    records = []
    for record in run.contacts:
        try:
            found = found_for(run, record, binding)
        except LookupError:
            found = None
        roles = roles_from_found(record, found, binding) if found is not None else None
        if roles is not None:
            counts["members"] += 1
        else:
            roles = mesh_roles(record)
            counts["mesh" if roles is not None else "unresolved"] += 1
        if found is None or any(MemberKind.of(m) is None for m in found.members):
            # A member that does not bind, or one that is no beam or plate (a primitive, a pipe, ...): no
            # connection spec binds to it, so the clash is left without specs and counted unbound.
            unbound += 1
            records.append(replace(record, applicable=(), roles=roles))
            continue
        specs = applicable_specs(
            found.members, landing=found.landing, capability_of=capability_of, frames=binding.frames
        )
        records.append(replace(record, applicable=tuple(s.to_dict() for s in specs), roles=roles))
    provenance = dict(run.provenance)
    provenance["applicability"] = {"resolved": len(records) - unbound, "unbound": unbound}
    provenance["roles"] = counts
    return replace(run, contacts=tuple(records), provenance=provenance), unbound
