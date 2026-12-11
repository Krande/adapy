"""Planar outlines: corner points with optional fillet radii -> line/arc segments, and the 2D
de-featuring done on them (small fillets made sharp, short edges merged, near-contacts cleaned).

Pure functions on plain data; no CAD kernel needed, so each piece is unit-testable on its own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class Seg:
    """A segment of a closed planar loop: a line (``mid is None``) or a 3-point arc."""

    start: tuple[float, float]
    end: tuple[float, float]
    mid: tuple[float, float] | None = None

    @property
    def is_arc(self) -> bool:
        return self.mid is not None

    def length(self) -> float:
        s, e = np.asarray(self.start), np.asarray(self.end)
        if self.mid is None:
            return float(np.linalg.norm(e - s))
        c, r = arc_center(self.start, self.mid, self.end)
        a0 = math.atan2(s[1] - c[1], s[0] - c[0])
        a1 = math.atan2(self.mid[1] - c[1], self.mid[0] - c[0])
        a2 = math.atan2(e[1] - c[1], e[0] - c[0])
        sweep = (a2 - a0) % (2 * math.pi)
        if not ((a1 - a0) % (2 * math.pi) < sweep):
            sweep = 2 * math.pi - sweep
        return r * sweep


@dataclass
class Loop:
    """A closed loop of segments, in order; the end of each is the start of the next."""

    segs: list[Seg]

    def points(self, arc_pts: int = 8) -> np.ndarray:
        out = []
        for s in self.segs:
            if s.mid is None:
                out.append(s.start)
            else:
                out.extend(sample_arc(s, arc_pts)[:-1])
        return np.asarray(out, float)

    def signed_area(self) -> float:
        p = self.points()
        return 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))

    def extent(self) -> float:
        p = self.points()
        return float(np.max(p.max(0) - p.min(0)))


@dataclass
class OutlineReport:
    fillets_removed: list[float] = field(default_factory=list)
    fillets_clamped: int = 0
    short_edges_merged: list[float] = field(default_factory=list)
    negative_radii: int = 0


def arc_center(s, m, e) -> tuple[np.ndarray, float]:
    s, m, e = (np.asarray(x, float) for x in (s, m, e))
    a = 2 * (s[0] * (m[1] - e[1]) + m[0] * (e[1] - s[1]) + e[0] * (s[1] - m[1]))
    if abs(a) < 1e-18:
        raise ValueError("collinear arc points")
    ss, mm, ee = s @ s, m @ m, e @ e
    ux = (ss * (m[1] - e[1]) + mm * (e[1] - s[1]) + ee * (s[1] - m[1])) / a
    uy = (ss * (e[0] - m[0]) + mm * (s[0] - e[0]) + ee * (m[0] - s[0])) / a
    c = np.array([ux, uy])
    return c, float(np.linalg.norm(s - c))


def sample_arc(seg: Seg, n: int = 8) -> list[tuple[float, float]]:
    c, r = arc_center(seg.start, seg.mid, seg.end)
    a0 = math.atan2(seg.start[1] - c[1], seg.start[0] - c[0])
    am = math.atan2(seg.mid[1] - c[1], seg.mid[0] - c[0])
    a2 = math.atan2(seg.end[1] - c[1], seg.end[0] - c[0])
    ccw = (a2 - a0) % (2 * math.pi)
    sweep = ccw if (am - a0) % (2 * math.pi) < ccw else ccw - 2 * math.pi
    return [(c[0] + r * math.cos(a0 + sweep * k / n), c[1] + r * math.sin(a0 + sweep * k / n)) for k in range(n + 1)]


def _dedupe(pts: list[tuple[float, float, float]], tol: float) -> list[tuple[float, float, float]]:
    out = []
    for p in pts:
        if out and math.dist(p[:2], out[-1][:2]) <= tol:
            out[-1] = (out[-1][0], out[-1][1], out[-1][2] or p[2])
            continue
        out.append(p)
    while len(out) > 1 and math.dist(out[0][:2], out[-1][:2]) <= tol:
        out[0] = (out[0][0], out[0][1], out[0][2] or out[-1][2])
        out.pop()
    return out


def merge_short_edges(pts, edge_min: float, report: OutlineReport | None = None):
    """Merge corners joined by an edge shorter than ``edge_min`` (the corner with a fillet, or the
    later one, survives). Repeats until no such edge is left or 3 corners remain."""
    pts = list(pts)
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            j = (i + 1) % len(pts)
            d = math.dist(pts[i][:2], pts[j][:2])
            if d < edge_min:
                keep = pts[i] if (pts[i][2] and not pts[j][2]) else pts[j]
                mid = ((pts[i][0] + pts[j][0]) / 2, (pts[i][1] + pts[j][1]) / 2, keep[2])
                if report is not None:
                    report.short_edges_merged.append(d)
                pts[i] = mid
                pts.pop(j)
                changed = True
                break
    return pts


def drop_collinear(pts, angle_tol_deg: float = 0.5, keep_points: set[tuple[float, float]] | None = None):
    """Corners whose turn is below ``angle_tol_deg`` and that carry no fillet are removed
    (unless listed in ``keep_points``, rounded to 9 decimals)."""
    out = list(pts)
    i = 0
    while len(out) > 3 and i < len(out):
        if keep_points and (round(out[i][0], 9), round(out[i][1], 9)) in keep_points:
            i += 1
            continue
        p0, p1, p2 = (np.asarray(out[(i + k - 1) % len(out)][:2]) for k in range(3))
        u, w = p1 - p0, p2 - p1
        nu, nw = np.linalg.norm(u), np.linalg.norm(w)
        if nu > 0 and nw > 0 and not out[i][2]:
            ang = math.degrees(math.atan2(abs(u[0] * w[1] - u[1] * w[0]), float(u @ w)))
            if ang < angle_tol_deg:
                out.pop(i)
                continue
        i += 1
    return out


def corners_to_loop(
    corners,
    *,
    fillet_min: float = 0.0,
    edge_min: float = 0.0,
    negative_radius: str = "abs",
    dedupe_tol: float = 1e-6,
    report: OutlineReport | None = None,
    keep_points: set[tuple[float, float]] | None = None,
) -> Loop:
    """A closed loop from corner points ``(x, y)`` or ``(x, y, r)``.

    ``r`` is a corner fillet: an arc tangent to both edges at that corner. Fillets smaller than
    ``fillet_min`` are dropped (the corner made sharp) and edges shorter than ``edge_min`` merged
    (de-featuring). A fillet that does not fit its edges is clamped to the largest that does.

    ``negative_radius``: how a negative ``r`` is read -- ``"center"`` (the corner is the centre of
    an arc of radius ``|r|`` joining its two neighbours, which lie on that circle; the shorter arc
    is taken), ``"abs"`` (a fillet of ``|r|``), or ``"ignore"``.
    """
    rep = report if report is not None else OutlineReport()
    pts = []
    for c in corners:
        r = float(c[2]) if len(c) > 2 and c[2] else 0.0
        if r < 0:
            rep.negative_radii += 1
            if negative_radius == "center":
                pts.append((float(c[0]), float(c[1]), r))
                continue
            r = abs(r) if negative_radius == "abs" else 0.0
        if 0 < r < fillet_min:
            rep.fillets_removed.append(r)
            r = 0.0
        pts.append((float(c[0]), float(c[1]), r))
    if any(p[2] < 0 for p in pts):
        return _loop_with_center_arcs(pts, fillet_min=fillet_min, report=rep, dedupe_tol=dedupe_tol)
    pts = _dedupe(pts, dedupe_tol)
    if edge_min > 0:
        pts = merge_short_edges(pts, edge_min, rep)
    pts = drop_collinear(pts, keep_points=keep_points)
    n = len(pts)
    if n < 3:
        raise ValueError("loop has fewer than 3 corners")
    P = [np.asarray(p[:2]) for p in pts]
    tang = [0.0] * n
    geo = [None] * n
    for i in range(n):
        r = pts[i][2]
        if not r:
            continue
        u = P[i - 1] - P[i]
        w = P[(i + 1) % n] - P[i]
        lu, lw = np.linalg.norm(u), np.linalg.norm(w)
        u, w = u / lu, w / lw
        cos_full = float(np.clip(u @ w, -1, 1))
        half = math.acos(cos_full) / 2
        if half < 1e-6 or abs(half - math.pi / 2) < 1e-6:
            continue
        tang[i] = r / math.tan(half)
        geo[i] = (u, w, half, lu, lw)
    for i in range(n):
        if not geo[i]:
            continue
        u, w, half, lu, lw = geo[i]
        share_prev = 0.5 if tang[i - 1] else 1.0
        share_next = 0.5 if tang[(i + 1) % n] else 1.0
        dmax = min(lu * share_prev, lw * share_next) * (1 - 1e-9)
        if tang[i] > dmax:
            tang[i] = dmax
            rep.fillets_clamped += 1
    segs: list[Seg] = []
    starts, ends = [], []
    for i in range(n):
        if tang[i] and geo[i]:
            u, w, half, _, _ = geo[i]
            d = tang[i]
            r = d * math.tan(half)
            a, b = P[i] + u * d, P[i] + w * d
            bis = (u + w) / np.linalg.norm(u + w)
            c = P[i] + bis * (r / math.sin(half))
            m = c - bis * r
            starts.append(tuple(a))
            ends.append((tuple(b), tuple(m)))
        else:
            starts.append(tuple(P[i]))
            ends.append((tuple(P[i]), None))
    for i in range(n):
        b, m = ends[i]
        if m is not None:
            segs.append(Seg(starts[i], b, m))
        nxt = starts[(i + 1) % n]
        if math.dist(b, nxt) > dedupe_tol:
            segs.append(Seg(b, nxt))
    return Loop(segs)


@dataclass
class OutlineFix:
    kind: str  # "zero-length edge dropped", "notch closed", "gap widened", "near contact left"
    where: tuple[float, float]
    gap: float
    area_change: float


def _seg_dist(p: np.ndarray, s: Seg) -> tuple[float, np.ndarray, float]:
    """Distance from ``p`` to segment ``s``, the closest point, and its parameter (lines: 0..1)."""
    a, b = np.asarray(s.start, float), np.asarray(s.end, float)
    if s.mid is None:
        ab = b - a
        t = float(np.clip((p - a) @ ab / max(ab @ ab, 1e-300), 0.0, 1.0))
        q = a + t * ab
        return float(np.linalg.norm(p - q)), q, t
    pts = np.asarray(sample_arc(s, 64))
    k = int(np.argmin(np.linalg.norm(pts - p, axis=1)))
    c, r = arc_center(s.start, s.mid, s.end)
    q = pts[k]
    if 0 < k < len(pts) - 1:
        u = p - c
        q = c + u / max(np.linalg.norm(u), 1e-300) * r
    return float(np.linalg.norm(p - q)), q, k / (len(pts) - 1)


def _area(loops: list[Loop]) -> float:
    return sum(lp.signed_area() for lp in loops)


def clean_loop(loop: Loop, tol: float, gap_min: float = 0.0, fixes: list | None = None) -> list[Loop]:
    """Make a loop safe for the solid builder and the general fuse."""
    fixes = fixes if fixes is not None else []
    segs = list(loop.segs)
    i = 0
    while len(segs) > 3 and i < len(segs):
        s = segs[i]
        if math.dist(s.start, s.end) < tol and s.length() < tol:
            a0 = abs(Loop(segs).signed_area())
            nxt = segs[(i + 1) % len(segs)]
            new_pt = s.start
            segs[(i + 1) % len(segs)] = Seg(new_pt, nxt.end, nxt.mid)
            segs.pop(i)
            fixes.append(
                OutlineFix(
                    "zero-length edge dropped",
                    tuple(new_pt),
                    math.dist(s.start, s.end),
                    abs(Loop(segs).signed_area()) - a0,
                )
            )
            continue
        i += 1
    out_holes: list[Loop] = []
    changed = True
    guard = 0
    while changed and guard < 4 * len(segs) + 4:
        changed = False
        guard += 1
        n = len(segs)
        for k in range(n):
            v = np.asarray(segs[k].start, float)
            for j in range(n):
                if j in (k, (k - 1) % n):
                    continue
                d, q, t = _seg_dist(v, segs[j])
                if d >= tol:
                    continue
                before = _area([Loop(segs)])
                options = []
                if segs[j].mid is None and 1e-9 < t < 1 - 1e-9:
                    sj = segs[j]
                    qt = tuple(q)
                    if j > k:
                        a_segs = segs[k:j] + [Seg(sj.start, qt), Seg(qt, segs[k].start)]
                        b_segs = [Seg(qt, sj.end)] + segs[j + 1 :] + segs[:k]
                    else:
                        a_segs = segs[k:] + segs[:j] + [Seg(sj.start, qt), Seg(qt, segs[k].start)]
                        b_segs = [Seg(qt, sj.end)] + segs[j + 1 : k]
                    b_segs = b_segs + [Seg(segs[k].start, qt)] if b_segs else []
                    a_segs = [s for s in a_segs if math.dist(s.start, s.end) > 1e-12]
                    b_segs = [s for s in b_segs if math.dist(s.start, s.end) > 1e-12]
                    if len(a_segs) >= 2 and len(b_segs) >= 2:
                        la, lb = Loop(a_segs), Loop(b_segs)
                        sa, sb = la.signed_area(), lb.signed_area()
                        if sa * sb < 0:
                            main, _hole = (la, lb) if abs(sa) >= abs(sb) else (lb, la)
                            ms = list(main.segs)
                            m = next(
                                idx
                                for idx, s in enumerate(ms)
                                if s.mid is None
                                and abs(math.dist(s.start, s.end) - d) < 1e-12
                                and {tuple(np.round(s.start, 12)), tuple(np.round(s.end, 12))}
                                == {tuple(np.round(v, 12)), tuple(np.round(q, 12))}
                            )
                            gone = ms.pop(m)
                            nx = ms[m % len(ms)]
                            ms[m % len(ms)] = Seg(gone.start, nx.end, nx.mid)
                            filled = Loop(ms)
                            options.append((abs(filled.signed_area() - before), "notch closed", filled, []))
                if gap_min > d and segs[k].mid is None and segs[k - 1].mid is None:
                    u = v - q
                    u = u / np.linalg.norm(u) if np.linalg.norm(u) > 1e-15 else None
                    if u is not None:
                        nv = tuple(v + u * (gap_min - d))
                        trial = list(segs)
                        trial[k] = Seg(nv, segs[k].end)
                        trial[k - 1] = Seg(segs[k - 1].start, nv)
                        lt = Loop(trial)
                        options.append((abs(lt.signed_area() - before), "gap widened", lt, []))
                if not options:
                    fixes.append(OutlineFix("near contact left", tuple(v), d, 0.0))
                    continue
                _da, kind, main, holes = min(options, key=lambda o: o[0])
                fixes.append(OutlineFix(kind, tuple(v), d, _area([main, *holes]) - before))
                segs = list(main.segs)
                for h in holes:
                    out_holes += clean_loop(h, tol, gap_min, fixes)
                changed = True
                break
            if changed:
                break
    return [Loop(segs), *out_holes]


def _loop_with_center_arcs(pts, *, fillet_min: float, report: OutlineReport, dedupe_tol: float) -> Loop:
    """Corners with ``r < 0`` are arc centres; the rest may carry a tangent fillet where both
    neighbouring edges are straight."""
    corners = [p for p in pts if p[2] >= 0]
    n = len(corners)
    if n < 2:
        raise ValueError("loop has fewer than 2 corners besides arc centres")
    idx = [i for i, p in enumerate(pts) if p[2] >= 0]
    edge_center: list[tuple[float, float, float] | None] = []
    for k in range(n):
        a, b = idx[k], idx[(k + 1) % n] if k + 1 < n else idx[0] + len(pts)
        between = [pts[j % len(pts)] for j in range(a + 1, b)]
        edge_center.append(between[0] if between else None)
    P = [np.asarray(c[:2], float) for c in corners]

    def arc_mid(k):
        c = edge_center[k]
        C, r = np.asarray(c[:2]), abs(c[2])
        u, w = P[k] - C, P[(k + 1) % n] - C
        bis = u / np.linalg.norm(u) + w / np.linalg.norm(w)
        if np.linalg.norm(bis) < 1e-9:
            bis = np.array([-u[1], u[0]])
        return tuple(C + bis / np.linalg.norm(bis) * r)

    tang = [0.0] * n
    geo = [None] * n
    for i in range(n):
        r = corners[i][2]
        if not r or edge_center[i - 1] is not None or edge_center[i] is not None:
            if r:
                report.fillets_removed.append(r)
            continue
        u, w = P[i - 1] - P[i], P[(i + 1) % n] - P[i]
        lu, lw = np.linalg.norm(u), np.linalg.norm(w)
        u, w = u / lu, w / lw
        half = math.acos(float(np.clip(u @ w, -1, 1))) / 2
        if half < 1e-6 or abs(half - math.pi / 2) < 1e-6:
            continue
        tang[i] = r / math.tan(half)
        geo[i] = (u, w, half, lu, lw)
    for i in range(n):
        if geo[i]:
            u, w, half, lu, lw = geo[i]
            dmax = min(lu * (0.5 if tang[i - 1] else 1.0), lw * (0.5 if tang[(i + 1) % n] else 1.0)) * (1 - 1e-9)
            if tang[i] > dmax:
                tang[i] = dmax
                report.fillets_clamped += 1
            geo[i] = (u, w, half)
    segs: list[Seg] = []
    start_of = []
    end_of = []
    for i in range(n):
        if geo[i]:
            u, w, half = geo[i]
            d = tang[i]
            r = d * math.tan(half)
            bis = (u + w) / np.linalg.norm(u + w)
            c = P[i] + bis * (r / math.sin(half))
            start_of.append(tuple(P[i] + u * d))
            end_of.append((tuple(P[i] + w * d), tuple(c - bis * r)))
        else:
            start_of.append(tuple(P[i]))
            end_of.append((tuple(P[i]), None))
    for i in range(n):
        b, m = end_of[i]
        if m is not None:
            segs.append(Seg(start_of[i], b, m))
        nxt = start_of[(i + 1) % n]
        if edge_center[i] is not None:
            segs.append(Seg(b, nxt, arc_mid(i)))
        elif math.dist(b, nxt) > dedupe_tol:
            segs.append(Seg(b, nxt))
    return Loop(segs)
