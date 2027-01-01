"""Merge concept objects rebuilt from a FEM mesh.

``create_objects_from_fem`` produces one Plate per shell element and one
Beam per line element. For a real mesh that's tens of thousands of tiny
objects — heavy to export and unpleasant to work with in CAD. These
helpers give fewer:

* coplanar shell plates sharing material + thickness + plane are merged
  into their union polygon (edge-connected groups only), and
* colinear beam elements sharing section + material are merged into a
  single beam spanning the chain, with the end offsets of the chain's
  ends where the elements have offsets that continue along it.

Both are *best-effort and safe*: a group is merged only when it collapses
to a single clean result, otherwise the original objects are kept
untouched. So the worst case is "no merge", never corrupted geometry.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Iterable, NamedTuple, Sequence

import numpy as np

from ada.config import logger

if TYPE_CHECKING:
    from ada import Beam, Part, Plate
    from ada.fem import Elem


def _round_key(p, ndigits: int) -> tuple:
    return (round(float(p[0]), ndigits), round(float(p[1]), ndigits), round(float(p[2]), ndigits))


def _edge_key(a: tuple, b: tuple) -> tuple:
    return (a, b) if a <= b else (b, a)


class _UnionFind:
    def __init__(self, n: int):
        self._p = list(range(n))

    def find(self, i: int) -> int:
        p = self._p
        while p[i] != i:
            p[i] = p[p[i]]
            i = p[i]
        return i

    def union(self, i: int, j: int) -> None:
        ri, rj = self.find(i), self.find(j)
        if ri != rj:
            self._p[ri] = rj

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {}
        for i in range(len(self._p)):
            out.setdefault(self.find(i), []).append(i)
        return out


# ── Plates ──────────────────────────────────────────────────────────────


def _plate_plane_key(plate: "Plate", ndigits: int):
    """(material, thickness, canonical-normal, plane-offset) or None when
    the plate has no usable normal."""
    try:
        n = plate.normal
        nx, ny, nz = float(n[0]), float(n[1]), float(n[2])
    except Exception:
        return None
    comps = (nx, ny, nz)
    # Canonical sign so a face and its flip land in the same plane bucket.
    sign = 1.0
    for c in comps:
        if abs(c) > 10 ** (-ndigits):
            sign = 1.0 if c > 0 else -1.0
            break
    ncanon = tuple(round(sign * c, ndigits) for c in comps)
    p0 = plate.poly.points3d[0]
    offset = round(sign * (nx * p0[0] + ny * p0[1] + nz * p0[2]), ndigits)
    return (plate.material.name, round(float(plate.t), ndigits), ncanon, offset)


def _segments_cross(a1, a2, b1, b2, eps: float) -> bool:
    """True if open segments a1a2 and b1b2 properly cross (share interior point)."""

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1 = orient(b1, b2, a1)
    d2 = orient(b1, b2, a2)
    d3 = orient(a1, a2, b1)
    d4 = orient(a1, a2, b2)
    # Proper crossing only: each segment straddles the other's supporting line.
    # Collinear / endpoint-touching cases are left to the degree-2/edge-length
    # guards so we don't reject a legitimately-shared vertex.
    return ((d1 > eps) != (d2 > eps)) and ((d3 > eps) != (d4 > eps)) and abs(d1) > eps and abs(d2) > eps


def _loop_is_simple_2d(pts2d, tol: float = 1e-6) -> bool:
    """True if a closed 2D polygon is non-degenerate and non-self-intersecting.

    The edge-cancellation merge only guarantees a *topologically* single,
    degree-2 boundary (at the rounding grid). Two edges can still cross
    geometrically without sharing a rounded vertex — a non-simple polygon that
    ``from_3d_points`` accepts but OCC's wire/face builder rejects ("Segments do
    not form a closed loop"). This catches that before it corrupts the export.
    """
    n = len(pts2d)
    if n < 3:
        return False
    xs = [p[0] for p in pts2d]
    ys = [p[1] for p in pts2d]
    scale = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    tol_len = tol * scale

    for i in range(n):
        a = pts2d[i]
        b = pts2d[(i + 1) % n]
        if ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 <= tol_len:
            return False  # near-zero-length edge

    area2 = sum(pts2d[i][0] * pts2d[(i + 1) % n][1] - pts2d[(i + 1) % n][0] * pts2d[i][1] for i in range(n))
    if abs(area2) * 0.5 <= tol_len * scale:
        return False  # degenerate / near-zero area

    eps = (tol_len * scale) * 1e-3
    for i in range(n):
        a1, a2 = pts2d[i], pts2d[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue  # adjacent edges share a vertex by construction
            b1, b2 = pts2d[j], pts2d[(j + 1) % n]
            if _segments_cross(a1, a2, b1, b2, eps):
                return False
    return True


def _merge_coplanar_component(plates: list["Plate"], parent: "Part", ndigits: int) -> list["Plate"]:
    from ada import Plate
    from ada.core.vector_utils import (
        merge_coplanar_loops_by_edge_cancellation,
        project_points_to_local_2d,
    )

    loops = [list(pl.poly.points3d) for pl in plates]
    merged = merge_coplanar_loops_by_edge_cancellation(loops, ndigits=ndigits)
    if merged is None:
        # Hole, non-manifold vertex, or multiple disjoint loops — not a
        # single clean boundary, so keep the originals.
        return list(plates)

    # The topological merge can still yield a geometrically self-intersecting or
    # degenerate boundary. Validate the projected 2D loop before building the
    # plate; a bad merge silently produces geometry that crashes the STEP export
    # downstream, so fall back to the originals instead (best-effort contract).
    try:
        pts2d, _ = project_points_to_local_2d(merged)
    except Exception as exc:
        logger.debug(f"coplanar merge skipped for {plates[0].name!r}: {exc}")
        return list(plates)
    if not _loop_is_simple_2d(pts2d):
        logger.debug(f"coplanar merge skipped for {plates[0].name!r}: non-simple/degenerate merged loop")
        return list(plates)

    ref = plates[0]
    try:
        return [Plate.from_3d_points(f"{ref.name}_m", merged, ref.t, mat=ref.material, parent=parent)]
    except Exception as exc:  # geometry the Plate ctor rejects — keep originals
        logger.debug(f"coplanar merge skipped for {ref.name!r}: {exc}")
        return list(plates)


def merge_coplanar_plates(plates: list["Plate"], parent: "Part", ndigits: int = 6) -> list["Plate"]:
    """Merge edge-adjacent coplanar plates sharing material + thickness."""
    if len(plates) < 2:
        return list(plates)

    by_plane: dict[tuple, list["Plate"]] = {}
    out: list["Plate"] = []
    for pl in plates:
        key = _plate_plane_key(pl, ndigits)
        if key is None:
            out.append(pl)  # un-bucketable; pass through
            continue
        by_plane.setdefault(key, []).append(pl)

    for group in by_plane.values():
        if len(group) < 2:
            out.extend(group)
            continue
        # Split the coplanar group into edge-connected components; only
        # plates that actually share an edge should merge (two disjoint
        # decks in the same plane must stay separate).
        uf = _UnionFind(len(group))
        edge_owner: dict[tuple, int] = {}
        for idx, pl in enumerate(group):
            pts = list(pl.poly.points3d)
            n = len(pts)
            for i in range(n):
                k = _edge_key(_round_key(pts[i], ndigits), _round_key(pts[(i + 1) % n], ndigits))
                if k in edge_owner:
                    uf.union(idx, edge_owner[k])
                else:
                    edge_owner[k] = idx
        for comp in uf.groups().values():
            comp_plates = [group[i] for i in comp]
            if len(comp_plates) < 2:
                out.extend(comp_plates)
            else:
                out.extend(_merge_coplanar_component(comp_plates, parent, ndigits))
    return out


# ── Beams ───────────────────────────────────────────────────────────────


_Vec = tuple[float, float, float]
_ZERO: _Vec = (0.0, 0.0, 0.0)


class _Line(NamedTuple):
    """A straight member for the chain search: its end points, and the offset from each to its axis.
    Plain floats: the search looks at every line element of a mesh, a few numbers at a time."""

    ends: tuple[_Vec, _Vec]
    #: None for a member whose axis is on its end points.
    offsets: tuple[_Vec, _Vec] | None = None

    def offset(self, end: int) -> _Vec:
        return _ZERO if self.offsets is None else self.offsets[end]


class _Chain(NamedTuple):
    """``members`` (indices, ascending) in one line, from ``start`` to ``end``: each ``(member, 0 or 1)``, the
    end of the member that is the end of the chain. A single member has neither."""

    members: list[int]
    start: tuple[int, int] | None = None
    end: tuple[int, int] | None = None


def _sub(a: _Vec, b: _Vec) -> _Vec:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _dot(a: _Vec, b: _Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _opposite(a: _Vec, b: _Vec, ang_tol: float) -> bool:
    """Whether two vectors point in opposite directions."""
    cross = (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    return math.hypot(*cross) < ang_tol * math.hypot(*a) * math.hypot(*b) and _dot(a, b) < 0


def _offset_off_the_line(p0: _Vec, o0: _Vec, p1: _Vec, o1: _Vec, p: _Vec, o: _Vec) -> float:
    """How far the offset ``o`` of the point ``p`` is, across the axis, from the one a single member from ``p0`` to
    ``p1`` with the offsets ``o0`` and ``o1`` has there (it varies linearly along its axis). An offset along the
    axis moves the ends of a member and not its axis, so it doesn't count."""
    if o0 == o1 == o:
        return 0.0
    start = (p0[0] + o0[0], p0[1] + o0[1], p0[2] + o0[2])
    axis = _sub((p1[0] + o1[0], p1[1] + o1[1], p1[2] + o1[2]), start)
    length2 = _dot(axis, axis)
    if length2 == 0.0:
        return math.inf
    t = _dot(_sub((p[0] + o[0], p[1] + o[1], p[2] + o[2]), start), axis) / length2
    off = tuple(o[i] - o0[i] - t * (o1[i] - o0[i]) for i in range(3))
    along = _dot(off, axis) / length2
    return math.hypot(*(off[i] - along * axis[i] for i in range(3)))


def _straight_chains(lines: Sequence[_Line], ndigits: int, ang_tol: float) -> list[_Chain]:
    """``lines`` grouped into chains that are one straight member each, in the order of their first line.

    A chain goes on through a point where exactly two lines meet, when they continue in opposite directions there
    and so do their offsets: both have the same offset at the point, and it varies along both as along one member.
    So one member from the chain's start to its end, with the offsets of those ends, has the axis of all its lines.
    """
    tol = 10.0**-ndigits
    at_point: dict[tuple, list[tuple[int, int]]] = {}
    keys: list[tuple[tuple, tuple]] = []
    for i, line in enumerate(lines):
        k1, k2 = _round_key(line.ends[0], ndigits), _round_key(line.ends[1], ndigits)
        at_point.setdefault(k1, []).append((i, 0))
        at_point.setdefault(k2, []).append((i, 1))
        keys.append((k1, k2))

    def goes_on(a: tuple[int, int], b: tuple[int, int]) -> bool:
        (la, ea), (lb, eb) = (lines[a[0]], a[1]), (lines[b[0]], b[1])
        p, far_a, far_b = la.ends[ea], la.ends[1 - ea], lb.ends[1 - eb]
        if not _opposite(_sub(far_a, p), _sub(far_b, lb.ends[eb]), ang_tol):
            return False
        if la.offsets is None and lb.offsets is None:
            return True
        o = la.offset(ea)
        if math.dist(o, lb.offset(eb)) > tol:
            return False
        return _offset_off_the_line(far_a, la.offset(1 - ea), far_b, lb.offset(1 - eb), p, o) <= tol

    dissolvable = {k for k, m in at_point.items() if len(m) == 2 and m[0][0] != m[1][0] and goes_on(*m)}

    uf = _UnionFind(len(lines))
    for k in dissolvable:
        (i, _), (j, _) = at_point[k]
        uf.union(i, j)

    chains: list[_Chain] = []
    for comp in uf.groups().values():
        if len(comp) == 1:
            chains.append(_Chain(comp))
            continue
        # The ends of the chain are the ends of its lines at a point it doesn't pass through.
        terms: dict[tuple, tuple[int, int]] = {}
        for i in comp:
            for end, k in enumerate(keys[i]):
                if k not in dissolvable:
                    terms.setdefault(k, (i, end))
        if len(terms) != 2:
            chains.extend(_Chain([i]) for i in comp)  # unexpected topology -- keep
            continue
        start, end = terms.values()
        if any(lines[i].offsets is not None for i in comp):
            # Each joint is straight within the tolerance; a long chain of them has to be as well.
            (s, si), (e, ei) = start, end
            whole = (lines[s].ends[si], lines[s].offset(si), lines[e].ends[ei], lines[e].offset(ei))
            if any(
                _offset_off_the_line(*whole, lines[i].ends[j], lines[i].offset(j)) > tol for i in comp for j in (0, 1)
            ):
                chains.extend(_Chain([i]) for i in comp)
                continue
        chains.append(_Chain(comp, start, end))
    return chains


def merged_beams_of_line_elems(
    elems: Iterable["Elem"], parent: "Part", ndigits: int = 6, ang_tol: float = 1e-4
) -> list["Beam"]:
    """The beams of line elements, with each chain of colinear elements that share section and material as one beam.

    A chain is broken at any node that branches (degree != 2) or bends (the two elements are not colinear), and
    where the elements' end offsets don't continue as those of one beam. An element in no chain is the beam
    :func:`~ada.fem.formats.utils.line_elem_to_beam` makes of it. A chain's beam is built once and not from a beam
    per element: most line elements of a mesh are in a chain.

    The elements are taken in the order of their beams' names (``bm10`` before ``bm9``), which is that of the beams
    in a part: a chain is named and oriented by the first of its elements in it, and the beams come by section and
    material in the order these are first met, and then by first element. Elements with no length are left out and reported, as :func:`~ada.fem.formats.utils.iter_line_elems_as_beams` does.
    """
    from ada.fem.formats.utils import iter_line_elems_as_beams, line_elem_to_beam

    lines = sorted(((el, _element_line(el)) for el in elems), key=lambda x: str(x[0].id))
    # An element whose nodes are one point is a beam between its offset ends, if they are two points: it takes part
    # as that beam.
    on_offsets = {bm.name: bm for bm in iter_line_elems_as_beams((el for el, line in lines if line is None), parent)}

    groups: dict[tuple, list[tuple["Elem", _Line, "Beam | None"]]] = {}
    for el, line in lines:
        bm = None
        if line is None:
            bm = on_offsets.get(f"bm{el.id}")
            if bm is None:
                continue
            line = _Line((_vec(bm.n1.p), _vec(bm.n2.p)))
        fem_sec = el.fem_sec
        groups.setdefault((fem_sec.section.name, fem_sec.material.name), []).append((el, line, bm))

    out: list["Beam"] = []
    for group in groups.values():
        for chain in _straight_chains([line for _, line, _ in group], ndigits, ang_tol):
            if chain.start is not None:
                out.append(_beam_of_chain(group, chain, parent))
                continue
            el, _, bm = group[chain.members[0]]
            out.append(line_elem_to_beam(el, parent) if bm is None else bm)
    return out


def _vec(v) -> _Vec:
    return float(v[0]), float(v[1]), float(v[2])


def _element_line(el: "Elem") -> _Line | None:
    """Where a line element is, or None when its nodes are one point."""
    from ada.fem.formats.utils import ZERO_LENGTH_TOL, line_elem_end_offsets

    nodes = el.nodes
    n1, n2 = nodes[0], nodes[-1]
    ends = _vec(n1.p), _vec(n2.p)
    if math.dist(*ends) <= ZERO_LENGTH_TOL:
        return None
    o1, o2 = line_elem_end_offsets(el, n1, n2)
    if o1 is None and o2 is None:
        return _Line(ends)
    return _Line(ends, (_ZERO if o1 is None else _vec(o1), _ZERO if o2 is None else _vec(o2)))


def _beam_of_chain(group: list[tuple["Elem", _Line, "Beam | None"]], chain: _Chain, parent: "Part") -> "Beam":
    """One beam for a chain of line elements, oriented as the first of them, with the offsets of the chain's ends."""
    from ada import Beam, Placement
    from ada.core.vector_transforms import compute_orientation
    from ada.core.vector_utils import unit_vector
    from ada.fem.formats.utils import log_genbeam, state_offsets_to_centroid

    for i in chain.members:
        log_genbeam(group[i][0])
    ref = group[chain.members[0]][0]
    fem_sec = ref.fem_sec
    fem_sec.material.parent = parent
    ends = [(group[i][1], end) for i, end in (chain.start, chain.end)]
    p1, p2 = (line.ends[end] for line, end in ends)
    # As the first element's own beam states it: rounded once here and again by the merged beam, the last digit
    # of the axes can be another than from the section's vector.
    r1, r2 = group[chain.members[0]][1].ends
    axis = unit_vector(np.subtract(r2, r1))
    up, _, _ = compute_orientation(tuple(axis.tolist()), 0.0, tuple(fem_sec.local_z))
    bm = Beam(
        f"bm{ref.id}_m",
        p1,
        p2,
        sec=fem_sec.section,
        mat=fem_sec.material,
        up=Placement(r1, axis, None, up).zdir,
        parent=parent,
    )
    offsets = tuple(None if line.offsets is None else line.offsets[end] for line, end in ends)
    state_offsets_to_centroid(bm, ref, offsets, axis=np.subtract(p2, p1))
    return bm
