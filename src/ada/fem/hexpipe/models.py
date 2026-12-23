"""Typed stage data of the hex partition and mesher: frozen dataclasses with a JSON round trip.

Every model has ``to_dict`` / ``from_dict`` and ``to_json`` / ``from_json``; tuples become JSON
lists, enums their values, nested models dicts. This module imports nothing from the rest of the
package (and no CAD kernel): geometry is held as plain coordinates, BREPs as text.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import types
import typing
from dataclasses import dataclass, field, fields
from typing import Any, Mapping

import numpy as np

Vec3 = tuple[float, float, float]
Corner2D = tuple[float, ...]


def _dump(v):
    if isinstance(v, _Model):
        return v.to_dict()
    if isinstance(v, enum.Enum):
        return v.value
    if isinstance(v, (tuple, list)):
        return [_dump(x) for x in v]
    if isinstance(v, Mapping):
        return {str(k): _dump(x) for k, x in v.items()}
    return v


def _load(tp, v):
    if tp is Any or v is None:
        return v
    origin = typing.get_origin(tp)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return _load(args[0], v)
        for a in args:  # first that loads
            try:
                return _load(a, v)
            except (TypeError, ValueError, KeyError):
                continue
        return v
    if origin is tuple:
        args = typing.get_args(tp)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_load(args[0], x) for x in v)
        if len(args) != len(v):
            raise ValueError(f"expected {len(args)} items, got {len(v)}")
        return tuple(_load(a, x) for a, x in zip(args, v))
    if origin in (dict, Mapping) or tp is dict:
        args = typing.get_args(tp)
        vt = args[1] if len(args) == 2 else Any
        return {k: _load(vt, x) for k, x in v.items()}
    if isinstance(tp, type):
        if issubclass(tp, _Model):
            return tp.from_dict(v)
        if issubclass(tp, enum.Enum):
            return tp(v)
        if tp is float:
            return float(v)
        if tp is int:
            if isinstance(v, bool) or (isinstance(v, float) and not v.is_integer()):
                raise TypeError(f"not an int: {v!r}")
            return int(v)
        if tp in (str, bool):
            if not isinstance(v, tp):
                raise TypeError(f"not a {tp.__name__}: {v!r}")
            return v
    return v


class _Model:
    """JSON round trip for the frozen dataclasses below."""

    def to_dict(self) -> dict[str, Any]:
        return {f.name: _dump(getattr(self, f.name)) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]):
        hints = typing.get_type_hints(cls)
        names = {f.name for f in fields(cls)}
        unknown = set(data) - names
        if unknown:
            raise KeyError(f"{cls.__name__}: unknown keys {sorted(unknown)}")
        return cls(**{k: _load(hints[k], v) for k, v in data.items()})

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), **kwargs)

    @classmethod
    def from_json(cls, text: str):
        return cls.from_dict(json.loads(text))

    def replace(self, **changes):
        return dataclasses.replace(self, **changes)


class CutSource(str, enum.Enum):
    """Which rule proposed a cut."""

    SWEEP = "sweep"
    MIRROR = "mirror"
    SOLID_LEVEL = "solid_level"
    CAP_CORNER = "cap_corner"
    SIDE = "side"
    REFINE = "refine"
    USER = "user"


class AdjustmentStatus(str, enum.Enum):
    APPLIED = "applied"
    SKIPPED = "skipped"
    VETOED = "vetoed"
    FAILED = "failed"


class BodyKind(str, enum.Enum):
    PLATE = "plate"
    SOLID = "solid"


@dataclass(frozen=True)
class PlateSpec(_Model):
    """A plate: a planar outline (with holes) in its own frame, extruded ``thickness`` along
    ``normal`` from ``z_offset`` (so the plate spans ``z_offset``..``z_offset + thickness``).

    ``corners`` are ``(x, y)`` or ``(x, y, r)`` with optional fillet/arc radii; ``holes`` likewise.
    ``cutters`` are solids (BREP text, world coordinates) subtracted from the plate."""

    name: str
    origin: Vec3
    xdir: Vec3
    normal: Vec3
    thickness: float
    corners: tuple[Corner2D, ...]
    holes: tuple[tuple[Corner2D, ...], ...] = ()
    z_offset: float = 0.0
    cutters: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ydir(self) -> np.ndarray:
        n = np.asarray(self.normal, float)
        n = n / np.linalg.norm(n)
        x = np.asarray(self.xdir, float)
        return np.cross(n, x)

    def to_world(self, x: float, y: float, z: float = 0.0) -> np.ndarray:
        n = np.asarray(self.normal, float)
        n = n / np.linalg.norm(n)
        return (
            np.asarray(self.origin, float)
            + float(x) * np.asarray(self.xdir, float)
            + float(y) * np.cross(n, np.asarray(self.xdir, float))
            + (float(z) + float(self.z_offset)) * n
        )


@dataclass(frozen=True)
class SolidSpec(_Model):
    """Any other solid, as BREP text in world coordinates. ``sweep_dir`` is an optional hint."""

    name: str
    brep: str
    sweep_dir: Vec3 | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WeldSpec(_Model):
    """A fillet weld between the end of ``plate`` and the face of ``onto`` it butts against, named by the
    two bodies and its legs: the geometry comes from their faces (``input/welds.py``).

    ``leg_plate`` runs along the plate's cap to the toe; ``leg_onto`` up the face of ``onto`` (None: to
    that face's edge). ``side``: the cap it sits on, +1 along the plate's normal, -1 against it. The weld
    is as long as the plate's end."""

    name: str
    plate: str
    onto: str
    leg_plate: float
    leg_onto: float | None = None
    side: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Body(_Model):
    """One input body: a plate (with its sweep direction and thickness) or a general solid."""

    name: str
    kind: BodyKind = BodyKind.PLATE
    sweep_dir: Vec3 | None = None
    thickness: float | None = None
    shape_brep: str | None = None


@dataclass(frozen=True)
class Cell(_Model):
    """One partition cell; ``locator`` is a point inside it (the stable reference across runs)."""

    id: str
    body: str
    locator: Vec3
    volume: float
    centroid: Vec3
    technique: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class PlateCells(_Model):
    """The cells of one body, with an opaque reference to the backend state that holds them."""

    body: str
    cells: tuple[Cell, ...] = ()
    state_ref: str | None = None


@dataclass(frozen=True)
class Cut(_Model):
    """A proposed plane cut of one cell (``cell_locator``) or of the whole body (None)."""

    body: str
    cell_locator: Vec3 | None
    origin: Vec3
    normal: Vec3
    extent: tuple[float, ...] | None = None
    source: CutSource = CutSource.SWEEP
    rule: str = ""
    priority: int = 0
    confidence: float = 1.0
    why: str = ""


@dataclass(frozen=True)
class Adjustment(_Model):
    """One change made to the input or the partition, by a rule or by the user's journal.
    ``algorithm``: the rule's stable id (a trace group of ``ada.comms.rest.partition_trace``)."""

    kind: str
    stage: str
    bodies: tuple[str, ...] = ()
    locator: Vec3 | None = None
    max_move: float | None = None
    volume_delta: float | None = None
    status: AdjustmentStatus = AdjustmentStatus.APPLIED
    reason: str = ""
    feature: str | None = None
    algorithm: str | None = None


@dataclass(frozen=True)
class Veto(_Model):
    """No snap or adjustment within ``radius`` of ``locator`` (None: the rule's own reach)."""

    locator: Vec3
    radius: float | None = None


@dataclass(frozen=True)
class Interface(_Model):
    """The shared face between two bodies, and whether its two sides match (conformal)."""

    a: str
    b: str
    matched: bool
    detail: str = ""


@dataclass(frozen=True)
class CellOutcome(_Model):
    """How one cell meshed."""

    cell: str
    body: str
    outcome: str
    technique: str | None = None
    elements: int = 0
    reason: str = ""


@dataclass(frozen=True)
class MeshReport(_Model):
    meshed_fraction: float
    cells: tuple[CellOutcome, ...] = ()
    refusals: tuple[CellOutcome, ...] = ()
    refine_proposals: tuple[Cut, ...] = ()
    quality: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class RefineRound(_Model):
    round: int
    meshed_fraction: float
    cells: int
    adopted: bool | None = None
    partition_seconds: float = 0.0
    mesh_seconds: float = 0.0


@dataclass(frozen=True)
class RunResult(_Model):
    """One run: the kept round's cells, interfaces, adjustments and mesh report, and every round."""

    cells: tuple[PlateCells, ...] = ()
    interfaces: tuple[Interface, ...] = ()
    adjustments: tuple[Adjustment, ...] = ()
    mesh: MeshReport | None = None
    rounds: tuple[RefineRound, ...] = ()
    kept_round: int | None = None
    config: dict[str, Any] = field(default_factory=dict)


__all__ = [
    "Vec3",
    "Corner2D",
    "CutSource",
    "AdjustmentStatus",
    "BodyKind",
    "PlateSpec",
    "SolidSpec",
    "WeldSpec",
    "Body",
    "Cell",
    "PlateCells",
    "Cut",
    "Adjustment",
    "Veto",
    "Interface",
    "CellOutcome",
    "MeshReport",
    "RefineRound",
    "RunResult",
]
