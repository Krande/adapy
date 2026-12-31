"""The statics artefact (``fea.statics.bin``, magic ``AFST``): what acts on the model in each static case.

For one side of a plane, the force the other side puts on it is minus the sum of everything outside that acts on it:
mass times the acceleration field, the applied loads, the support reactions and the forces of springs to ground. This
file carries those four, so a viewer can add them up for any plane without the source file:

* once: the analysis mass of every element, the real end points of line elements, the point masses, and the places
  that carry line and surface loads;
* per basic case: the accelerations, the applied loads, the reactions, the spring forces;
* per combination: its factors over the basic cases;
* everywhere: what was left out, by kind and number, and why.

Nothing here is guessed. An element whose mass is not known has ``NaN``, never 0; a case that is no static case is in
``refused`` with the reason; a source this is not made for gives a file that says ``covered: false`` and why. A bake
from before the file existed has no ``statics`` entry in its manifest at all.

Each case holds the check of the whole model (:func:`check_model`): the sum of all four parts must be zero.

An element's mass is taken as spread evenly over it. A face has four nodes; a triangle repeats its last.

A case's acceleration is the sum of up to three parts: one for the whole model, a rigid body's (a point's own and an
angular part, ``linear + angular x (r - point)``) and one per node, linear between an element's corners. A line element
has the rigid body's at its real end points, offsets included, and a node's at the end that belongs to it. With the
last two the force of an element is no longer mass times one acceleration at its centre: :mod:`.inertia` has the exact
sums, and counts what it cannot add up exactly. A point mass takes the acceleration at its node. A rotation at a speed
is no part of its own: its acceleration goes with the square of the speed, so a case holds the acceleration, and a
combination adds up forces.

Layout, little-endian: a 16-byte header (magic, uint32 version, uint32 JSON length, zero pad), the JSON header padded
with blanks to a multiple of 4, then the arrays. The JSON names each array by ``{"offset", "type", "shape"}``: the
offset in bytes from the end of the JSON header, the type ``"u32"`` or ``"f32"``. See ``docs/architecture/fea.md``.

Format-neutral and numpy only: the readers fill a :class:`Statics` (``FEAStreamReader.try_statics``).
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import struct
from dataclasses import dataclass, field

import numpy as np

from .formats import (
    STATICS_HEADER_BYTES,
    STATICS_MAGIC,
    STATICS_VERSION,
    STATICS_VERSIONS_READ,
)
from .inertia import Acceleration, element_inertia, inexact_elements

STATICS_FILENAME = "fea.statics.bin"

#: What is left over may be this share of the single forces' (or moments') sizes, added up, before a case is called
#: incomplete. Not of their total: loads that cancel one another have none, and every rounding would be a fault.
TOLERANCE = 1.0e-3
#: The rounding of float32 values, as a share of the same sum.
ROUNDING = 1.0e-6


@dataclass
class LeftOut:
    """``count`` things of one ``kind`` that are not in the file, and ``why``. ``mass_only``: it matters only to a
    case with an acceleration (an element without a known mass)."""

    kind: str
    count: int
    why: str
    mass_only: bool = False

    def payload(self) -> dict:
        out = {"kind": self.kind, "count": int(self.count), "why": self.why}
        if self.mass_only:
            out["mass_only"] = True
        return out

    def __str__(self) -> str:
        return f"{self.count} x {self.kind}: {self.why}"


def _u32(n: int = 0) -> np.ndarray:
    return np.zeros(n, dtype=np.uint32)


def _f32(*shape: int) -> np.ndarray:
    return np.zeros(shape, dtype=np.float32)


@dataclass
class StaticCase:
    """One basic case. Forces act on the structure, in global axes; a moment is about the node's own position."""

    n: int
    name: str = ""
    #: The whole model's acceleration. The two below add to it: :attr:`accelerated` asks for any of them.
    acceleration: tuple[float, float, float] | None = None
    #: A rigid body's: ``(point, linear, angular)``, the acceleration at ``r`` being ``linear + angular x (r - point)``.
    rigid_acceleration: tuple[tuple[float, float, float], ...] | None = None
    #: Accelerations at nodes: point index, ``[ax, ay, az]``. The nodes ``None``: one for every point, in order; else
    #: a node that is not named has none.
    nodal_acceleration_nodes: np.ndarray | None = None
    nodal_acceleration_values: np.ndarray | None = None
    #: Nodal forces and moments: point index, ``[fx, fy, fz, mx, my, mz]``. A node may appear more than once.
    load_nodes: np.ndarray = field(default_factory=_u32)
    load_values: np.ndarray = field(default_factory=lambda: _f32(0, 6))
    #: Line loads: row of ``Statics.line_ends``, force per length at its first and its second end; linear between.
    line_rows: np.ndarray = field(default_factory=_u32)
    line_values: np.ndarray = field(default_factory=lambda: _f32(0, 6))
    #: Pressures: row of ``Statics.face_nodes``, value at each corner (:func:`corner_pressures`). Positive
    #: pushes along the right-hand normal of the face's nodes in their order.
    pressure_faces: np.ndarray = field(default_factory=_u32)
    pressure_values: np.ndarray = field(default_factory=lambda: _f32(0, 4))
    #: Surface loads by components: row of ``face_nodes``, force per area at each corner.
    traction_faces: np.ndarray = field(default_factory=_u32)
    traction_values: np.ndarray = field(default_factory=lambda: _f32(0, 4, 3))
    #: The supports' forces and moments on the structure; ``None`` when the result holds none for this case.
    reaction_nodes: np.ndarray | None = None
    reaction_values: np.ndarray | None = None
    #: The forces and moments of springs to ground on the structure, one row a spring: they hold it as a support does,
    #: and are in no reaction. A spring whose force is not known is in ``left_out``, not a zero here.
    spring_nodes: np.ndarray = field(default_factory=_u32)
    spring_values: np.ndarray = field(default_factory=lambda: _f32(0, 6))
    left_out: list[LeftOut] = field(default_factory=list)
    #: Where the case's results are, when ``n`` is not the value of the manifest's steps: ``{"fields", "value", "k"}``,
    #: the ``k``-th step (from 0) of value ``value`` in the fields whose names start with ``fields``.
    step: dict | None = None
    #: The solver's own ``(loads incl. inertia, reactions incl. springs to ground)`` sums, about the origin, where the
    #: source has them.
    solver_loads: tuple[float, ...] | None = None
    solver_reactions: tuple[float, ...] | None = None
    check: dict | None = None

    @property
    def varies(self) -> bool:
        """Whether the acceleration differs over the model."""
        return self.rigid_acceleration is not None or self.nodal_acceleration_values is not None

    @property
    def accelerated(self) -> bool:
        """Whether the case has an acceleration of any kind."""
        return self.acceleration is not None or self.varies


@dataclass
class StaticCombination:
    """A combination: ``terms`` are ``(basic case, factor)``, each basic case once. ``stored_reactions``: the sum of the
    reactions the source has for the combination itself, moments about the origin."""

    n: int
    name: str = ""
    terms: list[tuple[int, float]] = field(default_factory=list)
    stored_reactions: tuple[float, ...] | None = None
    check: dict | None = None


@dataclass
class Statics:
    """What the file holds. ``not_covered``: the reason there is nothing else in it."""

    not_covered: str | None = None
    #: ``{"length", "force"}`` names and ``{"length_to_si", "force_to_si"}`` factors, or ``None``: not known.
    units: dict | None = None
    #: One per element, in the order of ``fea.mesh.elements.bin``; NaN: not known.
    element_mass: np.ndarray = field(default_factory=lambda: _f32(0))
    #: Lines: the element (row in the same order) and both end points ``[x0, y0, z0, x1, y1, z1]``. The first
    #: ``n_axes`` are the line elements themselves, offsets included; the rest carry line loads only.
    line_elements: np.ndarray = field(default_factory=_u32)
    line_ends: np.ndarray = field(default_factory=lambda: _f32(0, 6))
    n_axes: int = 0
    face_elements: np.ndarray = field(default_factory=_u32)
    face_nodes: np.ndarray = field(default_factory=lambda: np.zeros((0, 4), dtype=np.uint32))
    #: Point masses: point index, mass in x, y and z.
    mass_nodes: np.ndarray = field(default_factory=_u32)
    mass_values: np.ndarray = field(default_factory=lambda: _f32(0, 3))
    cases: list[StaticCase] = field(default_factory=list)
    combinations: list[StaticCombination] = field(default_factory=list)
    #: Cases and combinations that are not static, or that cannot be added up: ``{"n", "name", "reason"}``.
    refused: list[dict] = field(default_factory=list)
    left_out: list[LeftOut] = field(default_factory=list)

    @property
    def covered(self) -> bool:
        return self.not_covered is None


# ------------------------------------------------------------------------------------------ element geometry
#: Corner faces of the solids, outward, in adapy's node order (corners first).
_SOLID_FACES = {
    "hexahedron": ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)),
    "wedge": ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
    "tetra": ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)),
    "pyramid": ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)),
}
_CORNERS = {"triangle": 3, "quad": 4}
_G = 1.0 / math.sqrt(3.0)
#: Bilinear shape functions at the 2 x 2 Gauss points and their derivatives: exact for a load that is bilinear on a
#: bilinear face, its moment included.
_XI = np.array([(-_G, -_G), (_G, -_G), (_G, _G), (-_G, _G)])
_SIGN = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)], dtype=float)
_Q_N = 0.25 * (1 + _XI[:, None, 0] * _SIGN[None, :, 0]) * (1 + _XI[:, None, 1] * _SIGN[None, :, 1])
_Q_DX = 0.25 * _SIGN[None, :, 0] * (1 + _XI[:, None, 1] * _SIGN[None, :, 1])
_Q_DY = 0.25 * _SIGN[None, :, 1] * (1 + _XI[:, None, 0] * _SIGN[None, :, 0])
#: Three-point triangle rule, exact to the second degree.
_T_N = np.array([(4, 1, 1), (1, 4, 1), (1, 1, 4)], dtype=float) / 6.0


def _base_type(cell_type: str) -> str:
    """``"quad8"`` -> ``"quad"``: a second-order element is taken by its corners."""
    return cell_type.rstrip("0123456789")


@dataclass
class ElementGeometry:
    """Per element of a mesh, in the order the bake lists them: its ``measure`` (length, area or volume) and
    ``centre``; NaN for a cell that has neither. ``kind``: 1 a line, 2 a face, 3 a solid, 0 anything else."""

    measure: np.ndarray
    centre: np.ndarray
    kind: np.ndarray


def element_geometry(geom, line_ends: np.ndarray | None = None) -> ElementGeometry:
    """The :class:`ElementGeometry` of a ``MeshGeometry``. ``line_ends`` ``(n, 6)``: the end points of its line
    elements, in order, where they are not at the nodes."""
    points = np.asarray(geom.points, dtype=float)
    measures, centres, kinds = [], [], []
    line_at = 0
    for block in geom.cell_blocks:
        refs = np.asarray(block.data, dtype=np.int64)
        base = _base_type(str(block.cell_type))
        n = len(refs)
        if base == "line":
            ends = points[refs[:, [0, -1]]] if line_ends is None else line_ends[line_at : line_at + n].reshape(n, 2, 3)
            line_at += n
            measure, centre, kind = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1), ends.mean(axis=1), 1
        elif base in _CORNERS:
            measure, centre = _face_area(points[refs[:, : _CORNERS[base]]])
            kind = 2
        elif base in _SOLID_FACES:
            measure, centre = _solid_volume(points, refs, _SOLID_FACES[base])
            kind = 3
        else:
            measure, centre, kind = np.full(n, np.nan), np.full((n, 3), np.nan), 0
        measures.append(measure)
        centres.append(centre)
        kinds.append(np.full(n, kind, dtype=np.int8))
    if not measures:
        return ElementGeometry(np.zeros(0), np.zeros((0, 3)), np.zeros(0, dtype=np.int8))
    return ElementGeometry(np.concatenate(measures), np.concatenate(centres), np.concatenate(kinds))


def _face_points(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(shape functions (g, corners), points (n, g, 3), area vectors (n, g, 3))`` of faces ``xyz`` (n, 3|4, 3)."""
    if xyz.shape[1] == 3:
        area = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]) / 6.0
        return _T_N, np.einsum("gc,ncd->ngd", _T_N, xyz), np.repeat(area[:, None], 3, axis=1)
    normal = np.cross(np.einsum("gc,ncd->ngd", _Q_DX, xyz), np.einsum("gc,ncd->ngd", _Q_DY, xyz))
    return _Q_N, np.einsum("gc,ncd->ngd", _Q_N, xyz), normal


def _face_area(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    _, at, normal = _face_points(xyz)
    size = np.linalg.norm(normal, axis=2)
    area = size.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        centre = np.einsum("ng,ngd->nd", size, at) / area[:, None]
    return area, np.where(area[:, None] > 0, centre, xyz.mean(axis=1))


def _solid_volume(points: np.ndarray, refs: np.ndarray, faces) -> tuple[np.ndarray, np.ndarray]:
    corners = sorted({i for f in faces for i in f})
    middle = points[refs[:, corners]].mean(axis=1)
    volume, moment = np.zeros(len(refs)), np.zeros((len(refs), 3))
    for face in faces:
        xyz = points[refs[:, face]] - middle[:, None]
        hub = xyz.mean(axis=1)
        for i in range(len(face)):
            a, b = xyz[:, i], xyz[:, (i + 1) % len(face)]
            v = np.einsum("nd,nd->n", hub, np.cross(a, b)) / 6.0
            volume += v
            moment += v[:, None] * (hub + a + b) / 4.0
    with np.errstate(invalid="ignore", divide="ignore"):
        shift = np.where(volume[:, None] != 0, moment / volume[:, None], 0.0)
    return np.abs(volume), middle + shift


# ------------------------------------------------------------------------------------------------ the check
@dataclass
class _Sum:
    """A resultant about one point, and the sum of the sizes of what went into it."""

    total: np.ndarray = field(default_factory=lambda: np.zeros(6))
    gross_force: float = 0.0
    gross_moment: float = 0.0

    def add(self, at: np.ndarray, force: np.ndarray, moment: np.ndarray | None = None) -> None:
        if not len(force):
            return
        m = np.cross(at, force)
        if moment is not None:
            m = m + moment
        self.total += np.concatenate((force.sum(axis=0), m.sum(axis=0)))
        self.gross_force += float(np.linalg.norm(force, axis=1).sum())
        self.gross_moment += float(np.linalg.norm(m, axis=1).sum())

    def scaled_into(self, other: _Sum, factor: float) -> None:
        other.total += factor * self.total
        other.gross_force += abs(factor) * self.gross_force
        other.gross_moment += abs(factor) * self.gross_moment


def _load_sum(statics: Statics, case: StaticCase, points: np.ndarray, about: np.ndarray) -> _Sum:
    out = _Sum()
    values = np.asarray(case.load_values, dtype=float)
    out.add(points[case.load_nodes] - about, values[:, :3], values[:, 3:])

    if len(case.line_rows):
        ends = np.asarray(statics.line_ends[case.line_rows], dtype=float).reshape(-1, 2, 3)
        q = np.asarray(case.line_values, dtype=float).reshape(-1, 2, 3)
        length = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1)[:, None]
        # Simpson: exact for a linear load's moment.
        for w, s in ((1 / 6, 0.0), (4 / 6, 0.5), (1 / 6, 1.0)):
            at = ends[:, 0] + s * (ends[:, 1] - ends[:, 0]) - about
            out.add(at, w * length * (q[:, 0] + s * (q[:, 1] - q[:, 0])))

    for faces, corner_values, scalar in (
        (case.pressure_faces, case.pressure_values, True),
        (case.traction_faces, case.traction_values, False),
    ):
        if not len(faces):
            continue
        nodes = np.asarray(statics.face_nodes)[faces]
        corner_values = np.asarray(corner_values, dtype=float)
        for corners, rows in ((3, nodes[:, 3] == nodes[:, 2]), (4, nodes[:, 3] != nodes[:, 2])):
            if not rows.any():
                continue
            shape, at, area = _face_points(points[nodes[rows][:, :corners].astype(np.int64)])
            if scalar:
                force = np.einsum("gc,nc->ng", shape, corner_values[rows][:, :corners])[:, :, None] * area
            else:
                size = np.linalg.norm(area, axis=2)[:, :, None]
                force = np.einsum("gc,ncd->ngd", shape, corner_values[rows][:, :corners]) * size
            out.add(at.reshape(-1, 3) - about, force.reshape(-1, 3))
    return out


def _round(values) -> list[float]:
    """Nine digits, more than a float32 holds; never ``-0.0``."""
    return [float(f"{v:.9g}") + 0.0 for v in values]


def _resultant(total: np.ndarray, force: float, moment: float) -> list[float]:
    """:func:`_round` of a sum of single ``force`` and ``moment`` sizes, with double precision's own noise as 0."""
    noise = 1.0e-12 * np.array([force] * 3 + [moment] * 3)
    return _round(np.where(np.abs(total) <= noise, 0.0, total))


def _about(points: np.ndarray) -> np.ndarray:
    return (points.min(axis=0) + points.max(axis=0)) / 2.0 if len(points) else np.zeros(3)


def _differs(ours: _Sum, theirs, about: np.ndarray) -> bool:
    """Whether the solver's own sum (about the origin) is another one than ours."""
    theirs = np.asarray(theirs, dtype=float)
    moment = theirs[3:] - np.cross(about, theirs[:3])
    force_limit = max(TOLERANCE * np.linalg.norm(theirs[:3]), ROUNDING * ours.gross_force)
    # The solver's moment is about the origin in float32: far from it, that rounding is what is left.
    lever = ROUNDING * float(np.linalg.norm(theirs[3:]) + np.linalg.norm(about) * np.linalg.norm(theirs[:3]))
    return bool(
        np.linalg.norm(ours.total[:3] - theirs[:3]) > force_limit
        or np.linalg.norm(ours.total[3:] - moment) > TOLERANCE * ours.gross_moment + lever
    )


def _judge(
    inertia: _Sum, loads: _Sum, reactions: _Sum | None, springs: _Sum, about: np.ndarray, reasons: list[str]
) -> dict:
    """The check's entry in the file; appends to ``reasons`` when too much is left over."""
    parts = [inertia, loads, springs] + ([reactions] if reactions is not None else [])
    left = sum(p.total for p in parts)
    force_scale = max(p.gross_force for p in parts)
    moment_scale = max(p.gross_moment for p in parts)
    if reactions is not None:
        force_left, moment_left = float(np.linalg.norm(left[:3])), float(np.linalg.norm(left[3:]))
        if force_left > TOLERANCE * force_scale:
            reasons.append(f"force left over: {force_left:.4g}, with {force_scale:.4g} in all forces")
        if moment_left > TOLERANCE * moment_scale:
            reasons.append(f"moment left over: {moment_left:.4g}, with {moment_scale:.4g} in all moments")
    return {
        "about": _round(about),
        "inertia": _resultant(inertia.total, inertia.gross_force, inertia.gross_moment),
        "loads": _resultant(loads.total, loads.gross_force, loads.gross_moment),
        "reactions": (
            _resultant(reactions.total, reactions.gross_force, reactions.gross_moment)
            if reactions is not None
            else None
        ),
        "springs": _resultant(springs.total, springs.gross_force, springs.gross_moment),
        "left_over": _resultant(left, force_scale, moment_scale),
        "force_scale": _round([force_scale])[0],
        "moment_scale": _round([moment_scale])[0],
        "complete": not reasons,
        "reasons": reasons,
    }


def _varying_inertia(statics: Statics, geom, line_ends, mass, points, about) -> dict[int, _Sum]:
    """The inertia of the cases whose acceleration differs over the model, by their number."""
    out = {case.n: _Sum() for case in statics.cases if case.varies}
    fields = {case.n: Acceleration(case, len(points)) for case in statics.cases if case.varies}
    for n, force, moment in element_inertia(geom, line_ends, mass, about, fields):
        out[n].add(np.zeros(3), force, moment)
    at = points[statics.mass_nodes]
    for n, field_ in fields.items():
        out[n].add(at - about, np.asarray(statics.mass_values, dtype=float) * field_(at, statics.mass_nodes))
    return out


def count_inexact_inertia(statics: Statics, geom) -> None:
    """Add to ``left_out`` of each case how many elements its inertia cannot be added up for exactly (:mod:`.inertia`):
    what a reader of a source calls when its cases are filled."""
    fields = {case.n: Acceleration(case, len(geom.points)) for case in statics.cases if case.varies}
    ends = np.asarray(statics.line_ends[: int(statics.n_axes)], dtype=float)
    counts = inexact_elements(geom, ends, np.asarray(statics.element_mass, dtype=float), fields)
    whys = (
        "its shape is strongly warped or folded, and its acceleration varies over it",
        "the accelerations at its mid-side nodes are not linear between its corners",
    )
    for case in statics.cases:
        for count, why in zip(counts.get(case.n, ()), whys):
            if count:
                case.left_out.append(LeftOut("inertia of an element", count, why, mass_only=True))


def check_model(statics: Statics, geom) -> None:
    """Add up the whole model for every case and combination, and set its ``check``.

    A static model is in balance, so mass times acceleration, applied loads, reactions and the forces of springs to
    ground add up to zero, in force and in moment (about the middle of the mesh's bounding box, ``about``).
    ``left_over`` is what they add up to instead; with no reactions in the result it is what the supports must hold.
    ``complete`` is true only when the reactions are there, nothing that matters to the case was left out, the solver's
    own sums (where the source has them) are the same, and what is left over is at most :data:`TOLERANCE` of the sum
    of the single forces' sizes (``force_scale``: the inertia's, the loads', the reactions' or the springs', whichever is largest), and
    of the single moments' (``moment_scale``). Not of the totals: sideways loads, or a symmetric model's moments,
    cancel. ``reasons`` names what fails.

    A combination is worked out from its basic cases, compared with the reactions the source has for the combination
    itself (``stored_reactions``), and not complete when one of its basic cases is not.
    """
    if not statics.covered:
        return
    points = np.asarray(geom.points, dtype=float)
    about = _about(points)
    n_axes = int(statics.n_axes)
    line_ends = np.asarray(statics.line_ends[:n_axes], dtype=float)
    geometry = element_geometry(geom, line_ends if n_axes else None)
    mass = np.asarray(statics.element_mass, dtype=float)
    known = np.isfinite(mass) & np.isfinite(geometry.centre).all(axis=1)
    n_unknown = int((~known & (mass != 0.0)).sum())  # NaN is not 0 either
    masses = np.concatenate((np.repeat(mass[known][:, None], 3, axis=1), np.asarray(statics.mass_values, dtype=float)))
    places = np.concatenate((geometry.centre[known], points[statics.mass_nodes])) - about

    varying = _varying_inertia(statics, geom, line_ends, np.where(known, mass, np.nan), points, about)
    sums: dict[int, tuple[_Sum, _Sum, _Sum | None, _Sum]] = {}
    for case in statics.cases:
        inertia = varying.get(case.n) or _Sum()
        if case.acceleration is not None and not case.varies:
            inertia.add(places, masses * np.asarray(case.acceleration, dtype=float))
        loads = _load_sum(statics, case, points, about)
        springs = _Sum()
        values = np.asarray(case.spring_values, dtype=float)
        springs.add(points[case.spring_nodes] - about, values[:, :3], values[:, 3:])
        reactions = None
        reasons: list[str] = []
        if case.reaction_nodes is None:
            reasons.append("no reactions in the result")
        else:
            reactions = _Sum()
            values = np.asarray(case.reaction_values, dtype=float)
            reactions.add(points[case.reaction_nodes] - about, values[:, :3], values[:, 3:])
        for item in [*statics.left_out, *case.left_out]:
            if not item.mass_only or case.accelerated:
                reasons.append(f"left out: {item}")
        if n_unknown and case.accelerated:
            reasons.append(f"{n_unknown} elements of unknown mass")
        if case.solver_loads is not None:
            both = _Sum(inertia.total + loads.total, inertia.gross_force + loads.gross_force)
            both.gross_moment = inertia.gross_moment + loads.gross_moment
            if _differs(both, case.solver_loads, about):
                reasons.append("the loads do not add up to the solver's own sum")
        if case.solver_reactions is not None and reactions is not None:
            holding = _Sum()
            reactions.scaled_into(holding, 1.0)
            springs.scaled_into(holding, 1.0)
            # The solver's sum is of all that holds the model, springs to ground too.
            if _differs(holding, case.solver_reactions, about):
                reasons.append("the reactions do not add up to the solver's own sum")
        case.check = _judge(inertia, loads, reactions, springs, about, reasons)
        sums[case.n] = (inertia, loads, reactions, springs)

    complete = {c.n: c.check["complete"] for c in statics.cases}
    for combination in statics.combinations:
        inertia, loads, reactions, springs = _Sum(), _Sum(), _Sum(), _Sum()
        reasons = []
        for n, factor in combination.terms:
            parts = sums[n]
            parts[0].scaled_into(inertia, factor)
            parts[1].scaled_into(loads, factor)
            parts[3].scaled_into(springs, factor)
            if parts[2] is None or reactions is None:
                reactions = None
            else:
                parts[2].scaled_into(reactions, factor)
            if not complete[n]:
                reasons.append(f"case {n} is incomplete")
        if combination.stored_reactions is not None and reactions is not None:
            if _differs(reactions, combination.stored_reactions, about):
                reasons.append("the reactions do not add up to the ones stored for the combination")
        combination.check = _judge(inertia, loads, reactions, springs, about, reasons)


# -------------------------------------------------------------------------------------------------- the file
_TYPES = {"u32": np.dtype("<u4"), "f32": np.dtype("<f4")}


class _Arrays:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.size = 0

    def put(self, values, kind: str) -> dict:
        arr = np.ascontiguousarray(values, dtype=_TYPES[kind])
        ref = {"offset": self.size, "type": kind, "shape": [int(d) for d in arr.shape]}
        data = arr.tobytes()
        self.chunks.append(data)
        self.size += len(data)
        return ref


def _case_payload(case: StaticCase, arrays: _Arrays) -> dict:
    out: dict = {"n": int(case.n), "name": case.name}
    if case.step is not None:
        out["step"] = case.step
    out["acceleration"] = _round(case.acceleration) if case.acceleration is not None else None
    if case.rigid_acceleration is not None:
        out["rigid_acceleration"] = dict(zip(("point", "linear", "angular"), map(_round, case.rigid_acceleration)))
    if case.nodal_acceleration_values is not None:
        out["nodal_accelerations"] = {}
        if case.nodal_acceleration_nodes is not None:
            out["nodal_accelerations"]["nodes"] = arrays.put(case.nodal_acceleration_nodes, "u32")
        out["nodal_accelerations"]["values"] = arrays.put(case.nodal_acceleration_values, "f32")
    if len(case.load_nodes):
        out["nodal_loads"] = {
            "nodes": arrays.put(case.load_nodes, "u32"),
            "values": arrays.put(case.load_values, "f32"),
        }
    if len(case.line_rows):
        out["line_loads"] = {"lines": arrays.put(case.line_rows, "u32"), "values": arrays.put(case.line_values, "f32")}
    if len(case.pressure_faces):
        # One value where it is the same over the face, which most are: 8 bytes a face instead of 20.
        uniform = (np.asarray(case.pressure_values) == np.asarray(case.pressure_values)[:, :1]).all(axis=1)
        out["pressures"] = {}
        for key, rows, values in (
            ("uniform", uniform, case.pressure_values[:, 0]),
            ("varying", ~uniform, case.pressure_values),
        ):
            if rows.any():
                out["pressures"][key] = {
                    "faces": arrays.put(case.pressure_faces[rows], "u32"),
                    "values": arrays.put(values[rows], "f32"),
                }
    if len(case.traction_faces):
        out["tractions"] = {
            "faces": arrays.put(case.traction_faces, "u32"),
            "values": arrays.put(case.traction_values, "f32"),
        }
    out["reactions"] = None
    if case.reaction_nodes is not None:
        out["reactions"] = {
            "nodes": arrays.put(case.reaction_nodes, "u32"),
            "values": arrays.put(case.reaction_values, "f32"),
        }
    if len(case.spring_nodes):
        out["springs"] = {
            "nodes": arrays.put(case.spring_nodes, "u32"),
            "values": arrays.put(case.spring_values, "f32"),
        }
    out["left_out"] = [item.payload() for item in case.left_out]
    solver = {
        key: _round(value)
        for key, value in (("loads", case.solver_loads), ("reactions", case.solver_reactions))
        if value is not None
    }
    if solver:
        out["solver"] = solver
    out["check"] = case.check
    return out


def _combination_payload(c: StaticCombination) -> dict:
    out = {"n": int(c.n), "name": c.name, "terms": [[int(n), float(f)] for n, f in c.terms], "check": c.check}
    if c.stored_reactions is not None:
        out["stored_reactions"] = _round(c.stored_reactions)
    return out


def corner_pressures(values: np.ndarray) -> np.ndarray:
    """``(n, 4)`` corner values of ``(n, 3)`` or ``(n, 4)`` ones: a triangle's fourth repeats its last, so that
    one value on the whole face reads as such; nothing else uses it."""
    values = np.asarray(values, dtype=np.float32)
    return values if values.shape[1] == 4 else np.column_stack((values, values[:, 2]))


def write_statics(statics: Statics, out_path: os.PathLike) -> dict:
    """Write ``statics`` to ``out_path`` and return its manifest entry
    (``{"url", "bytes", "version", "covered"}``, with ``"reason"`` when nothing is covered).

    The file is there whole or not at all: it is written beside and then renamed."""
    arrays = _Arrays()
    header: dict = {"covered": statics.covered}
    if not statics.covered:
        header["reason"] = statics.not_covered
    else:
        header.update(
            units=statics.units,
            element_mass=arrays.put(statics.element_mass, "f32"),
            lines={
                "n_axes": int(statics.n_axes),
                "elements": arrays.put(statics.line_elements, "u32"),
                "ends": arrays.put(statics.line_ends, "f32"),
            },
            faces={
                "elements": arrays.put(statics.face_elements, "u32"),
                "nodes": arrays.put(statics.face_nodes, "u32"),
            },
            point_masses={
                "nodes": arrays.put(statics.mass_nodes, "u32"),
                "values": arrays.put(statics.mass_values, "f32"),
            },
            left_out=[item.payload() for item in statics.left_out],
            cases=[_case_payload(case, arrays) for case in statics.cases],
            combinations=[_combination_payload(c) for c in statics.combinations],
            refused=statics.refused,
        )
    text = json.dumps(header, separators=(",", ":"), allow_nan=False).encode("utf-8")
    text += b" " * (-len(text) % 4)
    out_path = pathlib.Path(out_path)
    part = out_path.with_name(out_path.name + ".part")
    try:
        with open(part, "wb") as f:
            f.write(struct.pack("<4sIII", STATICS_MAGIC, STATICS_VERSION, len(text), 0))
            f.write(text)
            for chunk in arrays.chunks:
                f.write(chunk)
        os.replace(part, out_path)
    finally:
        part.unlink(missing_ok=True)
    entry = {
        "url": out_path.name,
        "bytes": STATICS_HEADER_BYTES + len(text) + arrays.size,
        "version": STATICS_VERSION,
        "covered": statics.covered,
    }
    if not statics.covered:
        entry["reason"] = statics.not_covered
    return entry


def read_statics(path: os.PathLike) -> Statics:
    """The :class:`Statics` in the file at ``path``, its checks as stored.

    A version 1 file has no spring forces, and its checks no ``springs``; one of version 1 or 2 has no acceleration
    that differs over the model. Raises ``ValueError`` for a file that is not one, or of a version this does not
    know."""
    data = pathlib.Path(path).read_bytes()
    if len(data) < STATICS_HEADER_BYTES or data[:4] != STATICS_MAGIC:
        raise ValueError(f"not a statics file: {pathlib.Path(path).name}")
    _, version, json_len, _ = struct.unpack_from("<4sIII", data)
    if version not in STATICS_VERSIONS_READ:
        raise ValueError(f"statics file version {version}, expected {' or '.join(map(str, STATICS_VERSIONS_READ))}")
    start = STATICS_HEADER_BYTES + json_len
    header = json.loads(data[STATICS_HEADER_BYTES:start])
    if not header["covered"]:
        return Statics(not_covered=header["reason"])

    def get(ref: dict) -> np.ndarray:
        count = int(np.prod(ref["shape"], dtype=np.int64))
        return np.frombuffer(data, _TYPES[ref["type"]], count, start + ref["offset"]).reshape(ref["shape"])

    def left(items: list[dict]) -> list[LeftOut]:
        return [LeftOut(i["kind"], i["count"], i["why"], i.get("mass_only", False)) for i in items]

    cases = []
    for c in header["cases"]:
        case = StaticCase(c["n"], c["name"], left_out=left(c["left_out"]), check=c["check"])
        case.step = c.get("step")
        case.acceleration = tuple(c["acceleration"]) if c["acceleration"] is not None else None
        if rigid := c.get("rigid_acceleration"):
            case.rigid_acceleration = tuple(tuple(rigid[part]) for part in ("point", "linear", "angular"))
        if table := c.get("nodal_accelerations"):
            case.nodal_acceleration_nodes = get(table["nodes"]) if "nodes" in table else None
            case.nodal_acceleration_values = get(table["values"])
        if table := c.get("nodal_loads"):
            case.load_nodes, case.load_values = get(table["nodes"]), get(table["values"])
        if table := c.get("line_loads"):
            case.line_rows, case.line_values = get(table["lines"]), get(table["values"])
        if tables := c.get("pressures"):
            faces, values = [], []
            for key, table in tables.items():
                v = get(table["values"])
                faces.append(get(table["faces"]))
                values.append(np.repeat(v[:, None], 4, axis=1) if key == "uniform" else v)
            case.pressure_faces, case.pressure_values = np.concatenate(faces), np.concatenate(values)
        if table := c.get("tractions"):
            case.traction_faces, case.traction_values = get(table["faces"]), get(table["values"])
        if table := c["reactions"]:
            case.reaction_nodes, case.reaction_values = get(table["nodes"]), get(table["values"])
        if table := c.get("springs"):
            case.spring_nodes, case.spring_values = get(table["nodes"]), get(table["values"])
        solver = c.get("solver", {})
        case.solver_loads = tuple(solver["loads"]) if "loads" in solver else None
        case.solver_reactions = tuple(solver["reactions"]) if "reactions" in solver else None
        cases.append(case)
    return Statics(
        units=header["units"],
        element_mass=get(header["element_mass"]),
        line_elements=get(header["lines"]["elements"]),
        line_ends=get(header["lines"]["ends"]),
        n_axes=header["lines"]["n_axes"],
        face_elements=get(header["faces"]["elements"]),
        face_nodes=get(header["faces"]["nodes"]),
        mass_nodes=get(header["point_masses"]["nodes"]),
        mass_values=get(header["point_masses"]["values"]),
        cases=cases,
        combinations=[
            StaticCombination(
                c["n"],
                c["name"],
                [(n, f) for n, f in c["terms"]],
                tuple(c["stored_reactions"]) if "stored_reactions" in c else None,
                c["check"],
            )
            for c in header["combinations"]
        ],
        refused=header["refused"],
        left_out=left(header["left_out"]),
    )


__all__ = [
    "ElementGeometry",
    "LeftOut",
    "ROUNDING",
    "STATICS_FILENAME",
    "StaticCase",
    "StaticCombination",
    "Statics",
    "TOLERANCE",
    "check_model",
    "corner_pressures",
    "count_inexact_inertia",
    "element_geometry",
    "read_statics",
    "write_statics",
]
