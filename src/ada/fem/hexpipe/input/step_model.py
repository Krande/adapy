"""Members out to STEP and back in: the way through an external CAD program.

:func:`write_model` writes the bodies as they were GIVEN, one named product each, with their member data
(:mod:`ada.cad.step_members`). As given, and not as the partition adjusted them: the
descriptions build exactly these bodies, and the partition makes its adjustments again, in the same way, on
what comes back.

:func:`read_model` turns a STEP file into the partition's input. Each body becomes, in this order,

1. what its member data in the file says it is;
2. what the ``source`` model says the member of that name or id is (a CAD program may drop the properties),
   or, for a renamed body, the member that has exactly this geometry;
3. what its own faces say: a plate (:func:`~ada.fem.hexpipe.extract.body.plate_of_solid`);
4. the exact solid, with the direction its profile runs along when it has one.

A description from 1 or 2 is used only when the body it builds is the body in the file, compared by
:func:`~ada.fem.hexpipe.extract.body.compare_solids`. So a member that was edited in the CAD program keeps its
name, type and id and comes in with its new shape. Every body is in the report with how it was read, and why
when it stayed a plain solid.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from ada.cad.step_members import StepText, is_name

from ..config import HexPipeConfig
from ..extract.body import (
    NotRecognised,
    built_solids,
    compare_solids,
    plate_of_solid,
    sweep_of_solid,
)
from ..geom.facade import Kernel
from ..models import PlateSpec, SolidSpec
from ..report.step import export_bodies_step
from .condition import condition_solid

#: Solids of less than this (m3) are what a boolean left behind, no bodies.
MICRO = 1e-10
#: A description is compared with a body whose centre is this near (m) and whose volume is this near (relative).
_NEAR, _NEAR_VOLUME = 1e-4, 1e-3

_WAS_SOLID = "a solid in the source model too"


@dataclass
class StepModel:
    """A STEP file as the partition's input. ``rows``: one per body, ``{"name", "in_file", "how", "kind",
    "edited", "why", ...}``. ``missing``: members of the source with no body in the file."""

    plates: list[PlateSpec] = field(default_factory=list)
    solids: list[SolidSpec] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        how: dict[str, int] = {}
        for r in self.rows:
            how[r["how"]] = how.get(r["how"], 0) + 1
        return {
            "bodies": len(self.rows),
            "plates": len(self.plates),
            "solids": len(self.solids),
            "how": how,
            "edited": [r["name"] for r in self.rows if r["edited"]],
            "plain_solids": [{"name": r["name"], "why": r["why"]} for r in self.rows if r["kind"] == "solid"],
            "missing": self.missing,
            "warnings": self.warnings,
            "rows": self.rows,
        }


def given_bodies(
    kernel: Kernel, plates: Sequence[PlateSpec], solids: Sequence[SolidSpec], cfg: HexPipeConfig | None = None
) -> tuple[dict[str, list], list[dict]]:
    """``({name: its solids}, notes)`` as given: plates built from their description without clean-up, and a
    solid with a bad tolerance in the form the partition itself conditions it to, because a STEP reader
    rebuilds such a body as another one."""
    bk = kernel.backend
    out: dict[str, list] = {}
    notes: list[dict] = []
    for p in plates:
        out[p.name] = built_solids(kernel, p)
    for s in solids:
        brep, rec = condition_solid(kernel, s.name, s.brep, cfg)
        if rec is not None:
            notes.append(rec)
        out[s.name] = [x for x in bk.solids(bk.deserialize_brep(brep)) if abs(float(bk.volume(x))) > MICRO]
    return out, notes


def write_model(
    kernel: Kernel,
    plates: Sequence[PlateSpec],
    solids: Sequence[SolidSpec],
    out: str | Path,
    *,
    unit: str = "m",
    cfg: HexPipeConfig | None = None,
) -> dict[str, Any]:
    """Write the members to the STEP file ``out`` and return the writer's record, with the solids that were
    conditioned in ``conditioned`` and the members that build no body in ``failed``."""
    bodies, notes = given_bodies(kernel, plates, solids, cfg)
    breps = {
        n: (kernel.cells_to_brep(b) if len(b) > 1 else kernel.backend.serialize(b[0])) if b else ""
        for n, b in bodies.items()
    }
    members = {s.name: s for s in (*plates, *solids)}
    rec = export_bodies_step(kernel, breps, out, unit=unit, names_mode="full", solids_only=True, members=members)
    rec["conditioned"] = notes
    return rec


# ---- the bodies of a file -----------------------------------------------------------------------


@dataclass
class _Body:
    solid: Any
    names: tuple[str, ...]
    volume: float
    centre: np.ndarray


def _file_bodies(kernel: Kernel, data: bytes, step: StepText) -> tuple[list[_Body], list[str]]:
    """The solids of the file in metres, each once, with the names the file has for it."""
    bk = kernel.backend
    stated = step.solids()
    of_product: dict[str, list] = {}
    for s in stated:
        of_product.setdefault(s.product, []).append(s)
    bodies: list[_Body] = []
    micro = 0
    # A reader gives a body more than once: in its assembly, on its own, and face by face.
    for item in bk.read_step_shapes(data, "M"):
        solids = bk.solids(item.shape) or []
        entries = of_product.get(item.name, [])
        for k, solid in enumerate(solids):
            names: tuple[str, ...] = ()
            if len(entries) == len(solids):
                names = entries[k].names
            elif len(solids) == 1 and is_name(item.name):
                names = (item.name,)
            volume = abs(float(bk.volume(solid)))
            if volume <= MICRO:
                micro += 1
                continue
            centre = np.asarray(bk.center_of_mass(solid), float)
            same = next(
                (
                    b
                    for b in bodies
                    if abs(b.volume - volume) <= 1e-9 * volume and np.linalg.norm(b.centre - centre) <= 1e-7
                ),
                None,
            )
            if same is None:
                bodies.append(_Body(solid, names, volume, centre))
            elif names and not same.names:
                same.names = names
    warnings = []
    if micro:
        warnings.append(f"{micro} solid(s) smaller than {MICRO * 1e9:g} mm3 left out")
    if len(bodies) < len(stated):
        warnings.append(f"the file states {len(stated)} solids and {len(bodies)} different ones were read")
    # Bodies without a name take the file's, in its order, when their faces confirm that order.
    if any(not b.names for b in bodies) and len(bodies) == len(stated):
        if all(len(bk.faces(b.solid)) == s.faces for b, s in zip(bodies, stated)):
            for b, s in zip(bodies, stated):
                b.names = b.names or s.names
    return bodies, warnings


# ---- the descriptions they may have -------------------------------------------------------------


@dataclass
class _Member:
    """A member as described in the file or the source model. ``pieces`` are the solids its description
    builds, made when first needed; ``found`` which body of the file each of them is."""

    name: str
    keys: frozenset[str]
    spec: PlateSpec | SolidSpec | None
    metadata: dict[str, Any]
    origin: str
    pieces: list | None = None
    size: list[tuple[float, np.ndarray]] = field(default_factory=list)
    found: dict[int, tuple[int, Any]] = field(default_factory=dict)
    stated: tuple[float, np.ndarray] | None = None  # volume and centre the file says its body had

    @property
    def described(self) -> bool:
        """Whether its geometry is described (the member data of a plain solid only says what it is)."""
        return isinstance(self.spec, PlateSpec) or bool(self.spec is not None and self.spec.brep)

    def still(self, body: _Body) -> bool:
        """Whether ``body`` has the volume and centre its member data was written with."""
        volume, centre = self.stated
        return abs(volume - body.volume) <= 1e-6 * volume and float(np.linalg.norm(centre - body.centre)) <= 1e-5

    def build(self, kernel: Kernel, cfg: HexPipeConfig | None) -> list:
        if self.pieces is None:
            bk = kernel.backend
            plates, solids = ([self.spec], []) if isinstance(self.spec, PlateSpec) else ([], [self.spec])
            try:
                self.pieces = given_bodies(kernel, plates, solids, cfg)[0][self.spec.name]
            except Exception:  # noqa: BLE001 - a description that builds nothing fits nothing
                self.pieces = []
            self.size = [(abs(float(bk.volume(p))), np.asarray(bk.center_of_mass(p), float)) for p in self.pieces]
        return self.pieces


def _short(name: str) -> str:
    return name.split("_")[-1]


def _member(name: str, spec, metadata: Mapping[str, Any], origin: str, *more: str | None) -> _Member:
    keys = {name, metadata.get("source_name"), metadata.get("guid"), *more}
    return _Member(name, frozenset(str(k) for k in keys if k), spec, dict(metadata), origin)


def _file_members(step: StepText) -> tuple[list[_Member], list[str]]:
    """The descriptions in the file, one per member (a member in pieces has it on each)."""
    out: dict[str, _Member] = {}
    warnings = []
    for doc in step.members():
        name = str(doc.get("name") or doc["product"])
        if name in out:
            out[name].keys |= {doc["product"]}
            continue
        spec = None
        metadata = {key: doc[label] for key, label in (("type", "type"), ("guid", "id")) if doc.get(label)}
        raw = doc.get("spec")
        if isinstance(raw, dict):
            try:
                spec = PlateSpec.from_dict(raw) if "corners" in raw else SolidSpec.from_dict({**raw, "brep": ""})
                metadata = dict(spec.metadata)
            except (KeyError, TypeError, ValueError) as exc:
                warnings.append(f"{name}: its member data is not readable ({exc})")
        out[name] = _member(name, spec, metadata, "member data in the file", doc["product"], doc.get("id"))
        if isinstance(spec, SolidSpec) and "piece" not in doc:
            try:
                centre = np.array([float(v) for v in doc["centre [m]"].split()]).reshape(3)
                out[name].stated = float(doc["volume [m3]"]), centre
            except (KeyError, ValueError):
                pass  # it says what the solid is, and nothing to know it by
    return list(out.values()), warnings


def _lookup(members: list[_Member]) -> dict[str, _Member]:
    """The members by name, then by id, then by the short name the partition's own exports use; a key that
    several members share names none of them."""
    out: dict[str, _Member] = {}
    for keys_of in (lambda m: {m.name}, lambda m: m.keys, lambda m: {_short(m.name)}):
        count: dict[str, int] = {}
        for m in members:
            for k in keys_of(m):
                count[k] = count.get(k, 0) + 1
        for m in members:
            for k in keys_of(m):
                if count[k] == 1:
                    out.setdefault(k, m)
    return out


class _Matcher:
    """Which description, if any, builds which body of the file."""

    def __init__(self, kernel: Kernel, bodies: list[_Body], groups: list[list[_Member]], cfg: HexPipeConfig | None):
        self.kernel, self.bodies, self.cfg = kernel, bodies, cfg
        self.members = [m for group in groups for m in group]
        self.lookups = [_lookup(group) for group in groups]
        self.whole: dict[int, _Member] = {}
        for i in range(len(bodies)):
            self._match(i, self.called(i))
        for i in range(len(bodies)):  # renamed: the member that has this very geometry
            if i not in self.whole:
                self._match(i, [m for m in self.members if not m.found])
        # a member that lost a piece is not that member any more
        self.whole = {i: m for i, m in self.whole.items() if len(m.found) == len(m.pieces)}

    def called(self, i: int) -> list[_Member]:
        """The members body ``i`` is named after, the file's own first."""
        found: list[_Member] = []
        for keys in self.lookups:
            for n in self.bodies[i].names:
                m = keys.get(n) or keys.get(n.rpartition("_")[0])  # the second piece of X is written as X_2
                if m is not None and m not in found:
                    found.append(m)
        return found

    def _match(self, i: int, members: list[_Member]) -> None:
        body = self.bodies[i]
        for m in members:
            if not m.described:
                continue
            m.build(self.kernel, self.cfg)
            for k, (volume, centre) in enumerate(m.size):
                near = np.linalg.norm(centre - body.centre) <= _NEAR
                if k in m.found or not near or abs(volume - body.volume) > _NEAR_VOLUME * body.volume:
                    continue
                fit = compare_solids(self.kernel, body.solid, m.pieces[k])
                if fit.ok:
                    m.found[k] = (i, fit)
                    self.whole[i] = m
                    return

    def why_not(self, i: int, m: _Member) -> str:
        """Why the description of ``m`` is not body ``i``."""
        pieces = m.build(self.kernel, self.cfg)
        if not pieces:
            return "its description builds no body"
        k = min(range(len(pieces)), key=lambda j: float(np.linalg.norm(m.size[j][1] - self.bodies[i].centre)))
        return compare_solids(self.kernel, self.bodies[i].solid, pieces[k]).why or "a piece of the member is gone"


def read_model(
    kernel: Kernel,
    step: str | Path | bytes,
    source: tuple[Sequence[PlateSpec], Sequence[SolidSpec]] | None = None,
    cfg: HexPipeConfig | None = None,
) -> StepModel:
    """The bodies of a STEP file (any length unit, any placement) as the partition's input; see the module's
    docstring. ``source``: the ``(plates, solids)`` the file was once written from."""
    bk = kernel.backend
    data = step if isinstance(step, bytes) else Path(step).read_bytes()
    text = StepText(data.decode("utf-8", errors="surrogateescape"))
    out = StepModel()
    bodies, warnings = _file_bodies(kernel, data, text)
    in_file, more = _file_members(text)
    out.warnings = warnings + more
    given = [_member(s.name, s, s.metadata, "source model") for group in source or () for s in group]
    matcher = _Matcher(kernel, bodies, [in_file, given], cfg)

    names: dict[str, int] = {}

    def unique(name: str) -> str:
        names[name] = names.get(name, 0) + 1
        return name if names[name] == 1 else f"{name}#{names[name]}"

    def in_file_name(i: int) -> str:
        return bodies[i].names[0] if bodies[i].names else ""

    # 1 and 2: the description builds the body in the file
    used: set[str] = set()
    for i, m in sorted(matcher.whole.items()):
        if m.name in used:
            continue  # another piece of it
        used.add(m.name)
        fits = [fit for _, fit in m.found.values()]
        spec = m.spec.replace(name=unique(m.name))
        plate = isinstance(spec, PlateSpec)
        if plate:
            out.plates.append(spec)
        else:
            own = [bodies[k].solid for k, _ in m.found.values()]
            brep = kernel.cells_to_brep(own) if len(own) > 1 else bk.serialize(own[0])
            out.solids.append(spec.replace(brep=brep))
        out.rows.append(
            {
                "name": spec.name,
                "in_file": in_file_name(i),
                "how": m.origin,
                "kind": "plate" if plate else "solid",
                "edited": False,
                "why": "" if plate else _WAS_SOLID,
                "deviation": max(f.deviation for f in fits),
                "volume_delta": sum(f.volume_delta for f in fits),
            }
        )

    # 3 and 4: new and edited bodies, from their own faces
    for i, body in enumerate(bodies):
        if i in matcher.whole:
            continue
        called = [m for m in matcher.called(i) if m.name not in used]
        m = called[0] if called else None
        described = next((x for x in called if x.described), None)
        name = unique(m.name if m else in_file_name(i) or f"body_{i + 1}")
        metadata = {"source_name": name, **(m.metadata if m else {})}
        notes = []
        if m is not None:
            used.add(m.name)
        if described is not None:
            notes.append(f"not as described: {matcher.why_not(i, described)}")
            metadata["edited_in_step"] = True
        row: dict[str, Any] = {"name": name, "in_file": in_file_name(i), "edited": described is not None}
        solid = next((x for x in called if x.stated is not None), None) if described is None else None
        if solid is not None and solid.still(body):  # its data and the body beside it are the whole member
            out.solids.append(solid.spec.replace(name=name, brep=bk.serialize(body.solid)))
            row.update(how=solid.origin, kind="solid", sweep_dir=solid.spec.sweep_dir, why=_WAS_SOLID)
            out.rows.append(row)
            continue
        if solid is not None:
            row["edited"] = metadata["edited_in_step"] = True
            notes.append("not the volume or place its member data was written with")
        try:
            plate, fit = plate_of_solid(kernel, body.solid, name, metadata)
            out.plates.append(plate)
            row.update(how="recognised", kind="plate", deviation=fit.deviation, volume_delta=fit.volume_delta)
            row.update(thickness=plate.thickness, holes=len(plate.holes), cutters=len(plate.cutters))
        except NotRecognised as exc:
            notes.append(f"no plate: {exc}")
            swept = sweep_of_solid(kernel, body.solid)
            direction = swept[0] if swept else None
            out.solids.append(SolidSpec(name, bk.serialize(body.solid), direction, metadata))
            row.update(how="solid", kind="solid", sweep_dir=direction)
        row["why"] = "; ".join(notes)
        out.rows.append(row)
    out.missing = [m.name for m in (given if source is not None else in_file) if m.name not in used]
    return out


__all__ = ["StepModel", "given_bodies", "read_model", "write_model"]
