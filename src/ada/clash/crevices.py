"""Crevices between bodies, face by face -- the Python mirror of the viewer's crevice check
(``src/frontend/src/utils/partition/contactCheck.ts``): same definition, same defaults, the same
shared synthetic cases (``__tests__/topo/fixtures/crevice_cases.json``).

The convex-contact check (:mod:`.contacts`, :mod:`.mesh_contacts`) finds the pairs of bodies that
touch or overlap; asked with a security margin of ``max_gap`` it also returns the pairs that are
near but apart -- pass those as ``pairs`` here. Without them every pair whose boxes are within
``max_gap`` is looked at.

A crevice is one of:

* ``"gap"``   -- two faces of different bodies, near-parallel (opposing normals within
  ``parallel_tol_deg``), overlapping in projection, with a mean gap ``0 < g <= max_gap`` over the
  overlap;
* ``"acute"`` -- two faces of different bodies touching along a line and opening from it at an
  angle under ``max_angle_deg``, with no joint (a filled crevice / weld) recorded there. Each
  stretch of the line on both faces is one of its own.

Bodies are triangle soups (``(n, 3, 3)`` or ``(n, 9)`` arrays) in model units: pure numpy, no CAD
kernel (a B-rep body is tessellated through :mod:`ada.cad` by the caller).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import Iterable, Mapping, Sequence

import numpy as np

DEFAULT_MAX_GAP_MM = 3.0
DEFAULT_MAX_ANGLE_DEG = 30.0


@dataclass(frozen=True)
class CreviceOptions:
    max_gap: float
    max_angle_deg: float = DEFAULT_MAX_ANGLE_DEG
    parallel_tol_deg: float = 2.0
    touch_tol: float = 1e-5
    min_area: float = 1e-8

    @classmethod
    def from_mm(cls, mm_per_unit: float = 1000.0, max_gap_mm: float | None = None, max_angle_deg: float | None = None):
        """Options in model units, the user's values in mm (``mm_per_unit`` 1000 for metres)."""
        u = mm_per_unit if mm_per_unit > 0 else 1000.0
        return cls(
            max_gap=(DEFAULT_MAX_GAP_MM if max_gap_mm is None else max_gap_mm) / u,
            max_angle_deg=DEFAULT_MAX_ANGLE_DEG if max_angle_deg is None else max_angle_deg,
            touch_tol=0.01 / u,
            min_area=(0.1 / u) ** 2,
        )


@dataclass
class Crevice:
    kind: str
    bodies: tuple[str, str]
    gap: float
    angle_deg: float
    area: float | None
    length: float | None
    location: tuple[float, float, float]
    segment: list[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "bodies": list(self.bodies),
            "gap": self.gap,
            "angle_deg": self.angle_deg,
            "area": self.area,
            "length": self.length,
            "location": list(self.location),
        }


@dataclass
class _Face:
    n: np.ndarray
    d: float
    tris: list[np.ndarray] = field(default_factory=list)

    @cached_property  # read once the face has all its triangles
    def verts(self) -> np.ndarray:
        return np.concatenate(self.tris).reshape(-1, 3)


def planar_faces(soup: np.ndarray, tol: float) -> list[_Face]:
    """A soup's triangles grouped by plane (normal within 1 degree, offset within ``tol``)."""
    tris = np.asarray(soup, dtype=float).reshape(-1, 3, 3)
    cos_tol = math.cos(math.radians(1.0))
    faces: list[_Face] = []
    for t in tris:
        cr = np.cross(t[1] - t[0], t[2] - t[0])
        a2 = float(np.linalg.norm(cr))
        if a2 <= 1e-18:
            continue
        n = cr / a2
        d = float(n @ t[0])
        f = next((x for x in faces if float(x.n @ n) > cos_tol and abs(x.d - d) <= tol), None)
        if f is None:
            f = _Face(n, d)
            faces.append(f)
        f.tris.append(t)
    return faces


def _basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    t = np.array([1.0, 0, 0]) if abs(n[0]) < 0.9 else np.array([0, 1.0, 0])
    u = np.cross(n, t)
    u /= np.linalg.norm(u)
    return u, np.cross(n, u)


def _area(p: list) -> float:
    return 0.5 * sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))


def _clip(subject: list, clip: list) -> list:
    out = subject
    for i in range(len(clip)):
        if not out:
            break
        a, b = clip[i], clip[(i + 1) % len(clip)]

        def side(p):
            return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])

        inp, out = out, []
        for k in range(len(inp)):
            p, q = inp[k], inp[(k + 1) % len(inp)]
            sp, sq = side(p), side(q)
            if sp >= 0:
                out.append(p)
            if (sp >= 0) != (sq >= 0):
                t = sp / (sp - sq)
                out.append((p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
    return out


def _project(face: _Face, o, u, v) -> list[list]:
    out = []
    for t in face.tris:
        pts = [(float((p - o) @ u), float((p - o) @ v)) for p in t]
        out.append([pts[0], pts[2], pts[1]] if _area(pts) < 0 else pts)
    return out


def gap_between(fa: _Face, fb: _Face, opts: CreviceOptions):
    """``(gap, area, location)`` of the gap crevice between ``fa`` and opposing ``fb``, or None.

    Both faces are seen along the direction halfway between their normals, and the gap is the distance of their
    planes at the middle of the overlap -- its mean over the overlap. So neither face comes first: the answer is
    the same with the two exchanged."""
    if float(fa.n @ fb.n) > -math.cos(math.radians(opts.parallel_tol_deg)):
        return None
    n = fa.n - fb.n
    n /= np.linalg.norm(n)
    # The planes' distance along n where p is seen: linear in p, the same anywhere along n.
    c = float(fa.n @ n)
    slope, offset = (fa.n + fb.n) / c, (fa.d + fb.d) / c
    for f in (fa, fb):
        # The overlap is within both faces, so its gap is between what each one's corners see.
        seen = f.verts @ slope
        if float(seen.max()) - offset <= opts.touch_tol or float(seen.min()) - offset > opts.max_gap:
            return None
    u, v = _basis(n)
    o = np.zeros(3)
    area = cx = cy = 0.0
    for ta in _project(fa, o, u, v):
        for tb in _project(fb, o, u, v):
            poly = _clip(tb, ta)
            if len(poly) < 3:
                continue
            a = _area(poly)
            if a <= 0:
                continue
            area += a
            for k in range(1, len(poly) - 1):
                w = _area([poly[0], poly[k], poly[k + 1]])
                cx += w * (poly[0][0] + poly[k][0] + poly[k + 1][0]) / 3
                cy += w * (poly[0][1] + poly[k][1] + poly[k + 1][1]) / 3
    if area < opts.min_area or area <= 0.0:
        return None
    middle = u * (cx / area) + v * (cy / area)
    g = float(slope @ middle) - offset
    if not (opts.touch_tol < g <= opts.max_gap):
        return None
    loc = middle + n * ((fa.d - float(fa.n @ middle)) / c + g / 2)
    return g, area, tuple(float(x) for x in loc)


def _line_in_face(f: _Face, p0, w, tol) -> list[tuple[float, float]]:
    """The stretches of the line ``p0 + t w`` in the face, in order. Its triangles' stretches are one where they
    meet; a face is every triangle in a plane, so it may be in several pieces, and the line leave it between them."""
    found = []
    for t in f.tris:
        tlo, thi, ok = -math.inf, math.inf, True
        for i in range(3):
            a, b, c = t[i], t[(i + 1) % 3], t[(i + 2) % 3]
            m = np.cross(f.n, b - a)
            m /= np.linalg.norm(m)
            if float(m @ (c - a)) < 0:
                m = -m
            s = float(m @ (p0 - a)) + tol
            r = float(m @ w)
            if abs(r) < 1e-12:
                if s < 0:
                    ok = False
                    break
                continue
            x = -s / r
            if r > 0:
                tlo = max(tlo, x)
            else:
                thi = min(thi, x)
        if ok and tlo <= thi:
            found.append((tlo, thi))
    found.sort()
    out: list[tuple[float, float]] = []
    for lo, hi in found:
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def acute_stretches(fa: _Face, fb: _Face, opts: CreviceOptions) -> list[tuple]:
    """``(angle_deg, length, location, segment)`` for each stretch of the line where ``fa`` and ``fb`` touch and
    open at an acute angle."""
    c = float(fa.n @ fb.n)
    denom = 1 - c * c
    if denom < 1e-9:
        return []
    w = np.cross(fa.n, fb.n)
    w /= np.linalg.norm(w)
    p0 = ((fa.d - fb.d * c) * fa.n + (fb.d - fa.d * c) * fb.n) / denom
    ia = _line_in_face(fa, p0, w, opts.touch_tol)
    ib = _line_in_face(fb, p0, w, opts.touch_tol) if ia else []
    common = [(max(a[0], b[0]), min(a[1], b[1])) for a in ia for b in ib]
    common = [(lo, hi) for lo, hi in common if hi - lo > opts.touch_tol]
    if not common:
        return []

    def side(f: _Face, other: _Face):
        e = np.cross(w, f.n)
        e /= np.linalg.norm(e)
        if float(other.n @ e) < 0:
            e = -e
        s = (f.verts - p0) @ e
        if float(s.max()) <= opts.touch_tol:
            return None
        return e, float(s.min()) >= -opts.touch_tol

    sa, sb = side(fa, fb), side(fb, fa)
    if sa is None or sb is None or (not sa[1] and not sb[1]):
        return []
    angle = math.degrees(math.acos(max(-1.0, min(1.0, float(sa[0] @ sb[0])))))
    if not (opts.parallel_tol_deg < angle < opts.max_angle_deg):
        return []
    out = []
    for lo, hi in common:
        a, b = p0 + w * lo, p0 + w * hi
        out.append((angle, hi - lo, tuple(float(x) for x in (a + b) / 2), [*map(float, a), *map(float, b)]))
    return out


def acute_between(fa: _Face, fb: _Face, opts: CreviceOptions):
    """The longest of the :func:`acute_stretches` of ``fa`` and ``fb``, or None."""
    return max(acute_stretches(fa, fb, opts), key=lambda a: a[1], default=None)


def _box(soup: np.ndarray) -> np.ndarray:
    p = np.asarray(soup, dtype=float).reshape(-1, 3)
    return np.concatenate([p.min(axis=0), p.max(axis=0)])


def near_pairs(soups: Sequence[np.ndarray], margin: float) -> list[tuple[int, int]]:
    """Body pairs whose boxes are within ``margin`` of each other."""
    boxes = [_box(s) for s in soups]
    return [
        (i, j)
        for i in range(len(soups))
        for j in range(i + 1, len(soups))
        if np.all(boxes[i][:3] <= boxes[j][3:] + margin) and np.all(boxes[j][:3] <= boxes[i][3:] + margin)
    ]


def find_crevices(
    bodies: Mapping[str, np.ndarray],
    opts: CreviceOptions | None = None,
    pairs: Iterable[tuple[int, int]] | None = None,
    joints: Iterable[Mapping] = (),
) -> list[Crevice]:
    """The crevices between ``bodies`` (name -> triangle soup), over ``pairs`` (indices in the
    mapping's order) or every pair within ``max_gap``. An acute crevice within reach of a
    ``joints`` entry (``{"bodies": [a, b], "locator": [x, y, z]}``) of the same pair is left out."""
    opts = opts or CreviceOptions.from_mm()
    names = list(bodies)
    soups = [np.asarray(bodies[n], dtype=float) for n in names]
    faces: dict[int, list[_Face]] = {}

    def faces_of(i: int) -> list[_Face]:
        if i not in faces:
            faces[i] = planar_faces(soups[i], opts.touch_tol)
        return faces[i]

    joints_by: dict[frozenset, list[np.ndarray]] = {}
    for j in joints:
        b = list(j.get("bodies") or [])
        if len(b) >= 2:
            joints_by.setdefault(frozenset(b[:2]), []).append(np.asarray(j["locator"], dtype=float))

    out: list[Crevice] = []
    for i0, j0 in pairs if pairs is not None else near_pairs(soups, opts.max_gap + opts.touch_tol):
        i, j = min(i0, j0), max(i0, j0)
        if i == j:
            continue
        pair = (names[i], names[j])
        fi, fj = faces_of(i), faces_of(j)
        if len(fi) * len(fj) > 250_000:
            continue
        near = joints_by.get(frozenset(pair), [])
        for fa in fi:
            for fb in fj:
                g = gap_between(fa, fb, opts)
                if g is not None:
                    out.append(Crevice("gap", pair, g[0], 0.0, g[1], None, g[2]))
                    continue
                for a in acute_stretches(fa, fb, opts):
                    reach = max(a[1] / 2, opts.max_gap * 10)
                    if any(float(np.linalg.norm(p - np.asarray(a[2]))) <= reach for p in near):
                        continue
                    out.append(Crevice("acute", pair, 0.0, a[0], None, a[1], a[2], a[3]))
    return out
