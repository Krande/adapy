"""Welds as input: a fillet between the end of one plate and the face of the body it butts against,
built on the exact faces of the two bodies after every input adjustment.

The section of :class:`~ada.fem.hexpipe.models.WeldSpec` is the triangle A-B-C: A where the plate's
cap meets the contact face, B up the contact face, C (the toe) along the cap. A triangle this flat has
no hex mesh worth having, so the weld body also takes the strip of the plate under it, up to a plane
through the toe square to the plate: together they are a four-sided section swept along the weld.
The strip's volume moves from the plate to the weld body; nothing else changes shape.

A side edge of the plate that turns within the weld's width puts a line across the weld's end face.
The weld is cut there over its whole length, so that every part has the same section from end to end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..adjust.weld import halfspace_box
from ..geom.facade import Kernel
from ..models import PlateSpec, WeldSpec
from .snaps import short_name

COPLANAR = 1e-5  # the plate's end and the contact face are one plane (m)
PARALLEL = 1e-6  # 1 - cos of the angle between two normals taken as parallel
EDGE_SNAP = 1e-3  # a leg this close to the edge of the contact face ends on that edge (m)
CORNER_SNAP = 5e-4  # a cut this close to a corner of the section goes through the corner (m)
MIN_VOLUME = 1e-12


class WeldError(ValueError):
    """A weld that cannot be built from the bodies as they are."""


@dataclass
class BuiltWeld:
    """The parts of one weld (one body per section part) and what was done to the other bodies."""

    parts: dict[str, str]
    direction: tuple[float, float, float]
    records: list[dict] = field(default_factory=list)


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _polygon(bk, pts):
    pts = [tuple(float(x) for x in p) for p in pts]
    return bk.face_from_loops([[(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]])


def _verts(bk, shape) -> np.ndarray:
    return np.asarray(bk.vertex_points(shape), float).reshape(-1, 3)


def _one_solid(bk, shape, what: str):
    sols = [s for s in (bk.solids(shape) or [shape]) if bk.volume(s) > MIN_VOLUME]
    if len(sols) != 1 or not bk.is_valid(sols[0]):
        raise WeldError(f"{what}: {len(sols)} solids")
    return sols[0]


def _planar_faces(bk, shape) -> list[tuple]:
    out = []
    for f, fi in zip(bk.faces(shape), bk.face_infos(shape)):
        if fi.kind == "plane" and fi.normal is not None:
            out.append((f, _unit(fi.normal), _verts(bk, f), float(fi.area)))
    return out


def _contact(bk, plate, onto, n: np.ndarray, label: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The plane both bodies meet in: ``(point, normal out of onto, vertices of onto's face)``."""
    best = None
    ends = [x for x in _planar_faces(bk, plate) if abs(float(x[1] @ n)) < 0.95]
    for fo, no, vo, _ao in _planar_faces(bk, onto):
        for fp, np_, vp, ap in ends:
            if 1.0 - abs(float(no @ np_)) > PARALLEL or np.abs((vp - vo[0]) @ no).max() > COPLANAR:
                continue
            if float(bk.distance(fo, fp)) > COPLANAR:
                continue
            if best is None or ap > best[0]:
                best = (ap, no, vo, vp)
    if best is None:
        raise WeldError(f"{label}: the two bodies have no common contact plane")
    _, nc, vo, vp = best
    inside = _verts(bk, plate).mean(0)
    if float((inside - vo[0]) @ nc) < 0:
        nc = -nc
    return vp[0], nc, vo


def _outline_chain(bk, cap, start: np.ndarray, u: np.ndarray, reach: float, line_pts: np.ndarray, label: str) -> list:
    """The corners of the plate's outline from ``start`` (on the end edge) until past ``reach`` along ``u``."""
    chain = [start]
    edges = list(bk.edge_infos(cap))
    prev = None
    while float((chain[-1] - start) @ u) < reach:
        cur = chain[-1]
        nxt = None
        for e in edges:
            a, b = np.asarray(e.start, float), np.asarray(e.end, float)
            for p, q in ((a, b), (b, a)):
                if np.linalg.norm(p - cur) > 1e-7 or (prev is not None and np.linalg.norm(q - prev) < 1e-7):
                    continue
                if np.linalg.norm(line_pts - q, axis=1).min() < 1e-7:
                    continue  # the end edge itself
                nxt = (q, e.kind)
        if nxt is None or nxt[1] != "line" or float((nxt[0] - cur) @ u) <= 1e-9:
            raise WeldError(f"{label}: the plate's side edge does not run straight past the weld toe")
        prev = cur
        chain.append(nxt[0])
    return chain


def build_weld(
    kernel: Kernel, weld: WeldSpec, plate: PlateSpec, breps: Mapping[str, str]
) -> tuple[BuiltWeld, dict[str, str]]:
    """The weld's bodies, and the BREPs of the bodies that gave way to it (the plate, and any body the
    weld runs through). Raises :class:`WeldError` when the weld cannot be built exactly."""
    bk = kernel.backend
    label = f"weld {weld.name}"
    if weld.leg_plate <= 0 or (weld.leg_onto is not None and weld.leg_onto <= 0):
        raise WeldError(f"{label}: legs must be positive")
    shp = {
        n: _one_solid(bk, bk.deserialize_brep(breps[n]), f"{label}: {short_name(n)}") for n in (weld.plate, weld.onto)
    }
    solid = shp[weld.plate]
    n = _unit(plate.normal) * (1.0 if weld.side >= 0 else -1.0)
    pc, nc, v_onto = _contact(bk, solid, shp[weld.onto], n, label)

    caps = [x for x in _planar_faces(bk, solid) if 1.0 - abs(float(x[1] @ n)) < PARALLEL]
    top = max(float((x[2] @ n).max()) for x in caps)
    on_line = [
        x for x in caps if abs(float((x[2] @ n).max()) - top) < COPLANAR and np.abs((x[2] - pc) @ nc).min() < COPLANAR
    ]
    if len(on_line) != 1:
        raise WeldError(f"{label}: {len(on_line)} cap faces of the plate reach the contact face")
    cap, _, v_cap, _ = on_line[0]

    t = _unit(np.cross(n, nc))
    u = _unit(nc - float(nc @ n) * n)  # along the cap, away from the contact face
    v = _unit(n - float(n @ nc) * nc)  # up the contact face
    ends = v_cap[np.abs((v_cap - pc) @ nc) < COPLANAR]
    ends = ends[np.argsort(ends @ t)]
    if len(ends) < 2:
        raise WeldError(f"{label}: the plate's cap does not meet the contact face along an edge")
    a0, a1 = ends[0], ends[-1]

    records: list[dict] = []
    edge = float(((v_onto - a0) @ v).max())
    leg_onto = edge if weld.leg_onto is None else float(weld.leg_onto)
    if leg_onto > edge + EDGE_SNAP or edge <= 0:
        raise WeldError(
            f"{label}: the leg on {short_name(weld.onto)} ({leg_onto:.4f} m) is past its edge ({edge:.4f} m)"
        )
    snapped = abs(leg_onto - edge) <= EDGE_SNAP
    move = abs(leg_onto - edge) if snapped else 0.0
    leg_onto = edge if snapped else leg_onto

    chains = [_outline_chain(bk, cap, p, u, weld.leg_plate, ends, label) for p in (a0, a1)]

    # The section A-B-C with the strip under it: corners B, C, the toe's foot and the plate's lower
    # corner at the contact face (``foot`` along u; 0 when the end is square to the cap).
    depth = float(((v_cap[0] - _verts(bk, solid)) @ n).max())
    low = a0 - v * (depth / float(v @ n))
    foot = float((low - a0) @ u)
    toe = a0 + weld.leg_plate * u
    section = [low, toe - depth * n, toe, a0 + leg_onto * v]

    # The outline over the weld's width. A turn of the side edge is put on the nearest turn of the other
    # side, and on the plate's lower corner, when it is within CORNER_SNAP: a cut that close to a corner
    # leaves an edge no element fits.
    marks: list[float] = [foot] if foot > CORNER_SNAP and foot < weld.leg_plate - CORNER_SNAP else []
    n_corner = len(marks)
    used = [False] * n_corner
    outline = []
    back = abs(foot) + 2.0 * leg_onto + 1e-3
    for c in chains:
        side = []
        for p in c[1:]:
            s_ = float((p - a0) @ u)
            if s_ >= weld.leg_plate - 1e-9:
                break
            near = min(range(len(marks)), key=lambda i: abs(marks[i] - s_), default=None)
            if near is None or abs(marks[near] - s_) > CORNER_SNAP:
                marks.append(s_)
                used.append(True)
                near = len(marks) - 1
            used[near] = True
            side.append((marks[near], p))
        q0, q1 = c[len(side)], c[len(side) + 1]
        at_toe = q0 + (q1 - q0) * ((weld.leg_plate - float((q0 - a0) @ u)) / float((q1 - q0) @ u))
        pts = []
        d0 = (c[1] - c[0]) / float((c[1] - c[0]) @ u)
        pts.append(c[0] - d0 * back)
        prev_d = d0
        prev_p = c[0]
        for i, (m_, p) in enumerate(side):  # the turn slides along the edge before it
            moved = prev_p + prev_d * (m_ - float((prev_p - a0) @ u))
            pts.append(moved)
            nxt = c[i + 2]
            old = prev_p + prev_d * (float((p - a0) @ u) - float((prev_p - a0) @ u))
            new_line = (
                moved + (at_toe - moved) * ((float((p - a0) @ u) - m_) / (weld.leg_plate - m_))
                if i == len(side) - 1
                else moved
            )
            move = max(move, float(np.linalg.norm((old - new_line) if i == len(side) - 1 else (old - moved))))
            prev_d = (nxt - p) / float((nxt - p) @ u)
            prev_p = moved
        pts.append(at_toe)
        pts.append(at_toe + prev_d * 1e-3)
        outline.append(pts)
    loop = outline[0] + outline[1][::-1]
    height = depth + 2.0 * leg_onto + 1e-3
    base = [p - (depth + 1e-3) * n for p in loop]
    prism = bk.extrude(_polygon(bk, base), tuple((height + 1e-3) * n))
    far = 0.1 + max(abs(float((p - a0) @ t)) for p in loop)
    bar = bk.extrude(_polygon(bk, [p - far * t for p in section]), tuple(2.0 * far * t))
    body = _one_solid(bk, bk.boolean(BoolOpEnum.INTERSECTION, bar, prism), label)

    size = 4.0 * float(np.linalg.norm(np.ptp(_verts(bk, solid), axis=0))) + 1.0
    under = halfspace_box(bk, toe, -u, size)
    strip = _one_solid(bk, bk.boolean(BoolOpEnum.INTERSECTION, solid, under), f"{label}: strip")
    rest = _one_solid(bk, bk.boolean(BoolOpEnum.DIFFERENCE, solid, under), f"{label}: plate")
    v_strip, v_body = float(bk.volume(strip)), float(bk.volume(body))
    taken = sum(float(bk.volume(x)) for x in bk.solids(bk.boolean(BoolOpEnum.INTERSECTION, strip, body)))
    if abs(taken - v_strip) > 2e-4 * v_strip:  # a hole, a notch or a bevel the section does not know of
        raise WeldError(f"{label}: the plate under the weld is not a plain strip ({taken:.6e} of {v_strip:.6e} m3)")
    v_bead = v_body - taken

    changed = {weld.plate: bk.serialize(rest)}
    for name, brep in breps.items():
        if name == weld.plate:
            continue
        s = shp.get(name) or bk.deserialize_brep(brep)
        if float(bk.distance(s, body)) > COPLANAR:
            continue
        common = bk.boolean(BoolOpEnum.INTERSECTION, s, body)
        lost = sum(float(bk.volume(x)) for x in bk.solids(common))
        if lost <= MIN_VOLUME:
            continue
        if name == weld.onto:
            raise WeldError(f"{label}: the weld runs into {short_name(name)} ({lost:.3e} m3)")
        cut = _one_solid(bk, bk.boolean(BoolOpEnum.DIFFERENCE, s, body), f"{label}: {short_name(name)} cut by the weld")
        changed[name] = bk.serialize(cut)
        records.append(
            {
                "kind": "weld_through",
                "bodies": [short_name(name), weld.name],
                "max_move": 0.0,
                "volume_delta": float(bk.volume(cut)) - float(bk.volume(s)),
                "locator": list(map(float, bk.center_of_mass(common))),
                "why": f"the weld runs through {short_name(name)}: the weld takes that part",
            }
        )

    # where a side edge turns inside the weld's width: one cut over the whole length
    kinks = [m_ for m_, on in zip(marks, used) if on]
    parts = [body]
    for s_ in sorted(kinks):
        parts = [q for p in parts for q in bk.split_by_plane(p, tuple(a0 + s_ * u), tuple(u))]
    if len(parts) != len(kinks) + 1 or abs(sum(float(bk.volume(p)) for p in parts) - v_body) > 1e-6 * v_body:
        raise WeldError(f"{label}: {len(kinks)} cuts gave {len(parts)} parts")
    parts.sort(key=lambda p: float(np.asarray(bk.center_of_mass(p), float) @ u))
    names = [weld.name] if len(parts) == 1 else [f"{weld.name}-{i}" for i in range(1, len(parts) + 1)]

    records.insert(
        0,
        {
            "kind": "weld_built",
            "bodies": [weld.name, short_name(weld.plate), short_name(weld.onto)],
            "max_move": move,
            "volume_delta": v_bead,
            "locator": list(map(float, bk.center_of_mass(body))),
            "why": (
                f"legs {leg_onto * 1e3:.3f} x {weld.leg_plate * 1e3:.3f} mm"
                f"{' (to the edge)' if snapped else ''}, bead {v_bead * 1e6:.3f} cm3, "
                f"strip of the plate {v_strip * 1e6:.3f} cm3, {len(parts)} part(s) across"
            ),
        },
    )
    built = BuiltWeld(
        parts={nm: bk.serialize(p) for nm, p in zip(names, parts)},
        direction=(float(t[0]), float(t[1]), float(t[2])),
        records=records,
    )
    return built, changed


def build_welds(
    kernel: Kernel, welds: Sequence[WeldSpec], plates: Sequence[PlateSpec], breps: Mapping[str, str]
) -> tuple[list[BuiltWeld], dict[str, str]]:
    """Every weld in turn, each on the bodies the one before left. Returns the welds and all bodies."""
    out = dict(breps)
    specs = {p.name: p for p in plates}
    built = []
    for w in welds:
        for role, name in (("plate", w.plate), ("onto", w.onto)):
            if name not in out or (role == "plate" and name not in specs):
                raise WeldError(f"weld {w.name}: no {'plate' if role == 'plate' else 'body'} named {name!r}")
        b, changed = build_weld(kernel, w, specs[w.plate], out)
        taken = set(b.parts) & set(out)
        if taken:
            raise WeldError(f"weld {w.name}: the name {sorted(taken)[0]!r} is taken by another body")
        out.update(changed)
        out.update(b.parts)
        built.append(b)
    return built, out
