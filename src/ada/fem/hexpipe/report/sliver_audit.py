"""A cross-body audit of sliver features in a partition, and where each one came from.

:func:`audit_cells` reads every planar face of every cell through the kernel facade and lists the
features no good element fits in:

``near_parallel``
    two straight edges of one face, within ``angle_deg`` of parallel, closer than ``tol`` over a
    length longer than ``tol`` (a strip between two imprint lines or cuts);
``short_edge``
    an edge shorter than ``short``;
``narrow_face``
    a face whose width (that of the rectangle with its area and perimeter) is below ``tol``;
``sharp_angle``
    two edges of one face leaving a common vertex within ``angle_deg`` of each other.

A finding is a segment ``a``-``b`` (a point for a corner), a ``size`` (gap, edge length, width or
angle), a ``length`` and the bodies whose faces carry it. The same feature seen from two cells or
two bodies (a face they share, or coplanar faces in contact) is one finding.

:func:`attribute` compares the audits of successive states of one run (the input bodies, the fused
model, after the envelope cuts, after the sweep rounds, the final partition) and names for each
finding of the last state the first state that has it, and the cut of that stage whose plane holds
one of its edges. :func:`origin_table` sums that per origin, with the bad elements near each.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

KINDS = ("near_parallel", "short_edge", "narrow_face", "sharp_angle")
VERTEX_TOL = 1e-6  # two edge ends this close are one vertex
MERGE_TOL = 1e-4  # two findings whose ends agree within this are one
CAP_COS = 0.99  # |face normal . sweep direction| above this: a cap
SIDE_SIN = 0.10  # ... below this: a side face
PLANE_TOL = 1e-4  # an edge this close to a cut's plane lies in it


@dataclass
class Finding:
    """One sliver feature. ``where``: ``"cap"``, ``"side"`` or ``"face"`` (a body without a sweep
    direction, or a face that is neither)."""

    kind: str
    a: tuple
    b: tuple
    size: float
    length: float
    bodies: tuple = ()
    where: str = "face"
    edges: tuple = field(default=(), repr=False)  # the straight edges that define it: ((start, end), ...)

    @property
    def mid(self) -> np.ndarray:
        return 0.5 * (np.asarray(self.a, float) + np.asarray(self.b, float))

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "a": [float(x) for x in self.a],
            "b": [float(x) for x in self.b],
            "size": float(self.size),
            "length": float(self.length),
            "bodies": list(self.bodies),
            "where": self.where,
        }


def seg_dist(p, a, b) -> float:
    """The distance from point ``p`` to segment ``a``-``b``."""
    p, a, b = (np.asarray(x, float) for x in (p, a, b))
    v = b - a
    vv = float(v @ v)
    t = 0.0 if vv <= 0 else min(1.0, max(0.0, float((p - a) @ v) / vv))
    return float(np.linalg.norm(p - (a + t * v)))


def _rect_width(area: float, perimeter: float) -> float:
    """The short side of the rectangle with this area and perimeter (the square's when rounder)."""
    h = 0.5 * perimeter
    disc = h * h - 4.0 * area
    if disc <= 0:
        return math.sqrt(max(area, 0.0))
    return 0.5 * (h - math.sqrt(disc))


def _end_tangent(e, at_start: bool):
    """The unit tangent into edge ``e`` from one of its ends (line or circle; None otherwise)."""
    a, b = (e["start"], e["end"]) if at_start else (e["end"], e["start"])
    if e["kind"] == "line":
        t = b - a
    elif e["kind"] == "circle" and e["centre"] is not None:
        c = e["centre"]
        ax = np.cross(a - c, e["mid"] - c)
        if np.linalg.norm(ax) < 1e-15:
            return None
        t = np.cross(ax, a - c)
    else:
        return None
    n = float(np.linalg.norm(t))
    return None if n < 1e-15 else t / n


def _strip(ea, eb, tol: float, cos_min: float):
    """The stretch over which two straight edges run closer than ``tol``: ``(a, b, gap, length)`` on
    the line midway between them, or None."""
    a0, a1 = ea["start"], ea["end"]
    la = float(np.linalg.norm(a1 - a0))
    lb = float(np.linalg.norm(eb["end"] - eb["start"]))
    if la < 1e-12 or lb < 1e-12:
        return None
    ta = (a1 - a0) / la
    tb = (eb["end"] - eb["start"]) / lb
    if abs(float(ta @ tb)) < cos_min:
        return None
    # edge B over A's parameter s: its offset from A is linear in s
    s0, s1 = float((eb["start"] - a0) @ ta), float((eb["end"] - a0) @ ta)
    o0 = eb["start"] - a0 - s0 * ta
    o1 = eb["end"] - a0 - s1 * ta
    if s1 < s0:
        s0, s1, o0, o1 = s1, s0, o1, o0
    lo, hi = max(0.0, s0), min(la, s1)
    if hi - lo <= 0 or s1 - s0 < 1e-12:
        return None

    def off(s):
        return o0 + (o1 - o0) * ((s - s0) / (s1 - s0))

    # |off|^2 is quadratic over [lo, hi]: the part below tol
    p, w = off(lo), off(hi) - off(lo)
    qa, qb, qc = float(w @ w), 2.0 * float(p @ w), float(p @ p) - tol * tol
    if qa < 1e-24:
        if qc >= 0:
            return None
        u0, u1 = 0.0, 1.0
    else:
        disc = qb * qb - 4.0 * qa * qc
        if disc <= 0:
            return None
        r = math.sqrt(disc)
        u0, u1 = max(0.0, (-qb - r) / (2 * qa)), min(1.0, (-qb + r) / (2 * qa))
        if u1 <= u0:
            return None
    length = (u1 - u0) * (hi - lo)
    if length <= tol:
        return None
    um = min(u1, max(u0, -qb / (2 * qa))) if qa >= 1e-24 else u0
    gap = float(np.linalg.norm(p + um * w))
    pa = a0 + (lo + u0 * (hi - lo)) * ta + 0.5 * (p + u0 * w)
    pb = a0 + (lo + u1 * (hi - lo)) * ta + 0.5 * (p + u1 * w)
    return pa, pb, gap, length


def _face_edges(bk, face) -> list[dict]:
    out = []
    for ei in bk.edge_infos(face):
        out.append(
            {
                "kind": ei.kind,
                "start": np.asarray(ei.start, float),
                "end": np.asarray(ei.end, float),
                "mid": np.asarray(ei.mid, float),
                "length": float(ei.length),
                "centre": None if ei.centre is None else np.asarray(ei.centre, float),
            }
        )
    return out


def audit_face(edges: list[dict], area: float, *, tol: float, short: float, angle_deg: float, along=None) -> list:
    """The findings of one planar face from its edges (dicts with ``kind``, ``start``, ``end``,
    ``mid``, ``length``, ``centre``) and area: ``[(kind, a, b, size, length, edges)]``. ``along``: on a
    side face, the sweep direction; only edges along it pair up (the face's height is the body's
    thickness, not a sliver)."""
    out = []
    cos_min = math.cos(math.radians(angle_deg))
    closed = [bool(np.linalg.norm(e["start"] - e["end"]) <= VERTEX_TOL) for e in edges]
    for e in edges:
        if e["length"] < short:
            out.append(("short_edge", e["start"], e["end"], e["length"], e["length"], ((e["start"], e["end"]),)))
    lines = [i for i, e in enumerate(edges) if e["kind"] == "line" and e["length"] >= short]

    def is_along(e):
        t = e["end"] - e["start"]
        return abs(float(t @ along)) > 0.9 * float(np.linalg.norm(t))

    if along is not None:
        lines = [i for i in lines if is_along(edges[i])]

    # corners: two edges leaving one vertex nearly along each other
    corner_pairs = set()
    for i, e1 in enumerate(edges):
        for j in range(i + 1, len(edges)):
            e2 = edges[j]
            if closed[i] or closed[j] or min(e1["length"], e2["length"]) < short:
                continue
            for s1 in (True, False):
                for s2 in (True, False):
                    p = e1["start"] if s1 else e1["end"]
                    q = e2["start"] if s2 else e2["end"]
                    if np.linalg.norm(p - q) > VERTEX_TOL:
                        continue
                    t1, t2 = _end_tangent(e1, s1), _end_tangent(e2, s2)
                    if t1 is None or t2 is None:
                        continue
                    c = float(t1 @ t2)
                    if c >= cos_min:
                        if along is not None and not (
                            e1["kind"] == "line" and e2["kind"] == "line" and is_along(e1) and is_along(e2)
                        ):
                            continue
                        ang = math.degrees(math.acos(min(1.0, c)))
                        defs = tuple((e["start"], e["end"]) for e in (e1, e2) if e["kind"] == "line")
                        out.append(("sharp_angle", p, p, ang, 0.0, defs))
                        corner_pairs.add((i, j))
    # strips: two straight edges close to each other over a length
    for x, i in enumerate(lines):
        for j in lines[x + 1 :]:
            if (i, j) in corner_pairs:
                continue
            s = _strip(edges[i], edges[j], tol, cos_min)
            if s is None:
                continue
            pa, pb, gap, ln = s
            defs = ((edges[i]["start"], edges[i]["end"]), (edges[j]["start"], edges[j]["end"]))
            out.append(("near_parallel", pa, pb, gap, ln, defs))
    # the face as a whole
    if along is None and area > 0 and edges:
        per = sum(e["length"] for e in edges)
        w = _rect_width(area, per)
        if w < tol:
            P = np.vstack([np.vstack([e["start"], e["mid"], e["end"]]) for e in edges])
            c = P.mean(0)
            _u, _s, vt = np.linalg.svd(P - c, full_matrices=False)
            t = (P - c) @ vt[0]
            pa, pb = c + float(t.min()) * vt[0], c + float(t.max()) * vt[0]
            defs = tuple((e["start"], e["end"]) for e in edges if e["kind"] == "line")
            out.append(("narrow_face", pa, pb, w, float(t.max() - t.min()), defs))
    return out


def audit_cells(
    kernel,
    cells: dict,
    dirs: dict | None = None,
    *,
    tol: float = 0.015,
    short: float = 1e-3,
    angle_deg: float = 20.0,
) -> list[Finding]:
    """Every sliver feature on the planar faces of ``cells`` (``{body: cells BREP text or shapes}``).
    ``dirs``: the sweep direction per body (None: every face is audited whole); ``tol``: the strip
    and face width below which a feature counts (about 0.3 x the element size); ``short``: the edge
    length below which an edge counts; ``angle_deg``: the corner angle below which a corner counts,
    and how far from parallel two edges of a strip may be."""
    bk = kernel.backend
    dirs = dirs or {}
    found: list[Finding] = []
    index: dict = {}

    def add(kind, a, b, size, length, body, where, defs):
        a, b = np.asarray(a, float), np.asarray(b, float)
        if tuple(a) > tuple(b):
            a, b = b, a
        ka = tuple(np.round(a / MERGE_TOL).astype(np.int64))
        kb = tuple(np.round(b / MERGE_TOL).astype(np.int64))
        for da in _NEIGH if kind != "narrow_face" else ((0, 0, 0),):
            k = (kind, tuple(x + y for x, y in zip(ka, da)), kb)
            hit = index.get(k)
            if hit is not None and np.linalg.norm(np.asarray(hit.b) - b) <= 2 * MERGE_TOL:
                if body not in hit.bodies:
                    hit.bodies = tuple(sorted((*hit.bodies, body)))
                if where == "cap" and hit.where != "cap":
                    hit.where = "cap"
                return
        f = Finding(kind, tuple(a.tolist()), tuple(b.tolist()), float(size), float(length), (body,), where, defs)
        index[(kind, ka, kb)] = f
        found.append(f)

    for body in sorted(cells):
        cs = cells[body]
        shapes = kernel.cells_from_brep(cs) if isinstance(cs, str) else list(cs)
        d = dirs.get(body)
        du = None
        if d is not None and float(np.linalg.norm(d)) > 1e-12:
            du = np.asarray(d, float) / float(np.linalg.norm(d))
        for sh in shapes:
            for f, fi in zip(bk.faces(sh), bk.face_infos(sh)):
                if fi.kind != "plane" or fi.normal is None:
                    continue
                where, along = "face", None
                if du is not None:
                    nd = abs(float(np.asarray(fi.normal, float) @ du))
                    if nd >= CAP_COS:
                        where = "cap"
                    elif nd <= SIDE_SIN:
                        where, along = "side", du
                edges = _face_edges(bk, f)
                for kind, a, b, size, length, defs in audit_face(
                    edges, float(fi.area), tol=tol, short=short, angle_deg=angle_deg, along=along
                ):
                    add(kind, a, b, size, length, body, where, defs)
    return found


_NEIGH = tuple((i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1))


# ---- where a finding came from


def same_feature(f: Finding, g: Finding, tol: float) -> bool:
    """Is ``f`` (a later state) the feature ``g`` (an earlier state), or a part of it? Later cuts
    divide a strip, so a part matches the whole: same kind, ``f``'s middle on ``g``'s segment and a
    size that agrees."""
    if f.kind != g.kind:
        return False
    if f.kind == "sharp_angle":
        return seg_dist(f.mid, g.a, g.b) <= 0.1 * tol and abs(f.size - g.size) <= 1.0
    if f.kind == "short_edge":
        return seg_dist(f.mid, g.a, g.b) <= max(f.size, g.size) and abs(f.size - g.size) <= 0.1 * max(f.size, g.size)
    return seg_dist(f.mid, g.a, g.b) <= 0.1 * tol and abs(f.size - g.size) <= 0.05 * tol


def _cut_holds(cut: dict, f: Finding) -> bool:
    """Does the cut's plane hold one of the finding's defining edges (or, for a short edge, pass
    through one of its ends)?"""
    pl = cut.get("plane") or {}
    if pl.get("normal") is None:
        return False
    n = np.asarray(pl["normal"], float)
    p0 = np.asarray(pl["point"], float)
    for s, e in f.edges:
        ds, de = abs(float((s - p0) @ n)), abs(float((e - p0) @ n))
        if ds <= PLANE_TOL and de <= PLANE_TOL:
            return True
        if f.kind == "short_edge" and min(ds, de) <= PLANE_TOL:
            return True
    return False


def _cut_dist(cut: dict, f: Finding) -> float:
    pts = list(cut.get("section_points") or []) + [cut.get("applied_to") or cut["plane"]["point"]]
    return min(seg_dist(p, f.a, f.b) for p in pts)


def attribute(states: list, cuts: dict | None = None, *, tol: float = 0.015, reach: float = 0.5) -> list[dict]:
    """The findings of the last state with their origin. ``states``: ``[(label, findings)]`` in the
    run's order; ``cuts``: ``{label: the cut records made on the way into that state}``. Each row:
    ``finding``, ``origin`` (the first state that has the feature), and ``algorithm`` / ``body`` of
    the cut of that stage whose plane holds one of the finding's edges (the nearest within ``reach``;
    None when no cut does: an imprint of the neighbours' outlines, or the input itself)."""
    cuts = cuts or {}
    rows = []
    for f in states[-1][1]:
        origin = states[-1][0]
        for label, fs in states[:-1]:
            if any(same_feature(f, g, tol) for g in fs):
                origin = label
                break
        best = None
        for c in cuts.get(origin) or ():
            if not _cut_holds(c, f):
                continue
            dist = _cut_dist(c, f)
            if dist <= reach and (best is None or dist < best[0]):
                best = (dist, c)
        rows.append(
            {
                "finding": f,
                "origin": origin,
                "algorithm": None if best is None else best[1].get("algorithm"),
                "body": None if best is None else best[1].get("plate"),
                "source": None if best is None else best[1].get("source"),
            }
        )
    return rows


def near(findings: list, points, radius: float = 0.03) -> np.ndarray:
    """Per point: is it within ``radius`` of one of the findings?"""
    P = np.asarray(points, float).reshape(-1, 3)
    out = np.zeros(len(P), bool)
    for f in findings:
        a, b = np.asarray(f.a, float), np.asarray(f.b, float)
        v = b - a
        vv = float(v @ v)
        t = np.zeros(len(P)) if vv <= 0 else np.clip((P - a) @ v / vv, 0.0, 1.0)
        out |= np.linalg.norm(P - (a + t[:, None] * v), axis=1) <= radius
    return out


def origin_table(rows: list[dict], bad=None, radius: float = 0.03, by: tuple = ("origin",)) -> list[dict]:
    """Per origin (the row fields in ``by``): the number of findings per kind, their total length,
    and how many of the points ``bad`` lie within ``radius`` of one of them. A last row ``none``
    counts the points near no finding."""
    groups: dict = {}
    for r in rows:
        groups.setdefault(tuple(r.get(k) for k in by), []).append(r["finding"])
    P = np.zeros((0, 3)) if bad is None else np.asarray(bad, float).reshape(-1, 3)
    out = []
    anyhit = np.zeros(len(P), bool)
    for key in sorted(groups, key=lambda k: tuple(str(x) for x in k)):
        fs = groups[key]
        hit = near(fs, P, radius)
        anyhit |= hit
        out.append(
            {
                **dict(zip(by, key)),
                "findings": len(fs),
                "by_kind": {k: sum(1 for f in fs if f.kind == k) for k in KINDS if any(f.kind == k for f in fs)},
                "length": float(sum(f.length for f in fs)),
                "bad_near": int(hit.sum()),
            }
        )
    if len(P):
        out.append(
            {**{k: "none" for k in by}, "findings": 0, "by_kind": {}, "length": 0.0, "bad_near": int((~anyhit).sum())}
        )
    return out
