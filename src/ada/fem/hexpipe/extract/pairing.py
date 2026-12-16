"""Face pairing: anti-parallel planar faces with overlapping projections -> plate slabs.

Per direction, the planar faces are merged into *sheets* (all faces on one plane with one outward
side). A plate along the direction is a bottom sheet (outward normal against the axis) at level
``lo`` facing a top sheet at ``hi > lo``: its region is where the two sheets' projections overlap.
Pairs are taken nearest first (smallest gap, then largest overlap), and a region one pair takes is
no longer available to any farther pair of the same sheets -- the nearest opposing face is the
plate's other face. A region is kept as a plate only if

* it is at least ``min_plate_area``,
* it is wider than ``min_aspect`` x the gap (``2 x`` the largest inscribed circle radius): a region
  narrower than its gap is a plate seen edge-on (a side face facing the far side of a junction),
* the solid holds material at its mid-level (inside probes), so an air gap between two plates is
  never taken as a plate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Polygon

from ..geom.facade import Kernel
from .faces import (
    Catalogue,
    Frame,
    clean,
    close,
    polys,
    sample_points,
    shared_boundary_fraction,
    width,
)

#: standard plate thicknesses (m): the measured gap snaps to one within ``thickness_tol``
STANDARD_THICKNESSES: tuple[float, ...] = (
    0.004,
    0.005,
    0.006,
    0.008,
    0.010,
    0.012,
    0.014,
    0.015,
    0.016,
    0.018,
    0.020,
    0.022,
    0.025,
    0.028,
    0.030,
    0.032,
    0.035,
    0.040,
    0.045,
    0.050,
    0.055,
    0.060,
    0.065,
    0.070,
    0.075,
    0.080,
    0.090,
    0.100,
)


def snap_thickness(gap: float, thicknesses, tol: float) -> tuple[float, bool]:
    """``(thickness, snapped)``: the nearest listed thickness within ``tol`` of ``gap``, else ``gap``."""
    if thicknesses:
        t = min(thicknesses, key=lambda x: abs(x - gap))
        if abs(t - gap) <= tol:
            return float(t), True
    return float(gap), False


@dataclass
class Sheet:
    frame: int
    side: int
    level: float
    poly: Polygon | MultiPolygon
    faces: list[int]
    circles: list[tuple[float, float, float]]


@dataclass
class Slab:
    """Plates along one direction between two levels: ``poly`` may hold several components (each a
    plate); ``paired`` is the part found by face pairing (the rest came from junctions)."""

    frame: int
    lo: float
    hi: float
    thickness: float
    snapped: bool
    poly: Polygon | MultiPolygon
    paired: Polygon | MultiPolygon
    faces: list[int] = field(default_factory=list)
    circles: list[tuple[float, float, float]] = field(default_factory=list)
    source: str = "pair"

    @property
    def gap(self) -> float:
        return self.hi - self.lo

    @property
    def mid(self) -> float:
        return 0.5 * (self.lo + self.hi)


def sheets(cat: Catalogue, plane_tol: float, grid: float) -> list[Sheet]:
    """Faces merged per (direction, side, plane level)."""
    out: list[Sheet] = []
    by: dict[tuple[int, int], list] = {}
    for f in cat.faces:
        by.setdefault((f.frame, f.side), []).append(f)
    for (fr, side), fs in sorted(by.items()):
        fs.sort(key=lambda f: f.level)
        groups: list[list] = []
        for f in fs:
            if groups and abs(f.level - groups[-1][-1].level) <= plane_tol:
                groups[-1].append(f)
            else:
                groups.append([f])
        for g in groups:
            lvl = float(np.average([f.level for f in g], weights=[max(f.area, 1e-30) for f in g]))
            u = shapely.union_all([f.poly for f in g], grid_size=grid)
            out.append(Sheet(fr, side, lvl, u, [f.index for f in g], [c for f in g for c in f.circles]))
    return out


def _material(kernel: Kernel, solids: list, frame: Frame, comp: Polygon, level: float) -> bool:
    pts = frame.to3d(sample_points(comp, 5), level)
    ins = np.zeros(len(pts), bool)
    for s in solids:
        ins |= kernel.inside(s, pts)
    return bool(ins.all())


def pair_faces(
    kernel: Kernel,
    solids: list,
    cat: Catalogue,
    *,
    thicknesses,
    thickness_tol: float,
    plane_tol: float,
    min_plate_area: float,
    min_aspect: float,
    max_thickness: float | None,
    min_thickness: float,
    grid: float,
    eps: float,
    source: str = "pair",
) -> tuple[list[Slab], list[dict]]:
    """Slabs found by pairing the faces of ``cat``; and a log of the rejected candidates."""
    sh = sheets(cat, plane_tol, grid)
    frames = {f.id: f for f in cat.frames}
    avail = {i: s.poly for i, s in enumerate(sh)}
    cands = []
    for i, b in enumerate(sh):
        if b.side != -1:
            continue
        for j, t in enumerate(sh):
            if t.side != 1 or t.frame != b.frame or t.level - b.level <= plane_tol:
                continue
            gap = t.level - b.level
            if (max_thickness is not None and gap > max_thickness) or gap < min_thickness:
                continue
            if not b.poly.intersects(t.poly):
                continue
            cands.append((gap, i, j))
    cands.sort(key=lambda c: (round(c[0] / plane_tol), -shapely.intersection(sh[c[1]].poly, sh[c[2]].poly).area))
    slabs: dict[tuple[int, int, int], Slab] = {}
    rejected: list[dict] = []
    for gap, i, j in cands:
        b, t = sh[i], sh[j]
        region = shapely.intersection(avail[i], avail[j], grid_size=grid)
        region = clean(region, eps, grid)
        took = []
        for comp in polys(region):
            if comp.area < min_plate_area:
                continue
            w = width(comp)
            if w < min_aspect * gap:
                rejected.append({"why": "narrower than its gap", "gap": gap, "width": w, "area": comp.area})
                continue
            if not _material(kernel, solids, frames[b.frame], comp, 0.5 * (b.level + t.level)):
                rejected.append({"why": "no material between the faces", "gap": gap, "area": comp.area})
                continue
            took.append(comp)
        if not took:
            continue
        got = shapely.union_all(took, grid_size=grid)
        avail[i] = shapely.difference(avail[i], got, grid_size=grid)
        avail[j] = shapely.difference(avail[j], got, grid_size=grid)
        th, snapped = snap_thickness(gap, thicknesses, thickness_tol)
        key = (b.frame, round(b.level / plane_tol), round(t.level / plane_tol))
        s = slabs.get(key)
        if s is None:
            slabs[key] = Slab(
                b.frame,
                b.level,
                t.level,
                th,
                snapped,
                got,
                got,
                faces=sorted(set(b.faces + t.faces)),
                circles=list(b.circles + t.circles),
                source=source,
            )
        else:
            s.poly = shapely.union(s.poly, got, grid_size=grid)
            s.paired = shapely.union(s.paired, got, grid_size=grid)
    return list(slabs.values()), rejected


def split_stacked(
    slabs: list[Slab],
    *,
    plane_tol: float,
    thicknesses,
    thickness_tol: float,
    grid: float,
    eps: float,
    min_share: float = 0.75,
    decide=None,
) -> list[dict]:
    """Split stacked plates (a doubler / lap on a plate) in place.

    A thick region B that shares one face level with a thinner slab A of the same direction and is
    bordered (``>= min_share`` of its boundary) by A or by the slab that would continue it on the
    other side, is read as A running through plus a plate on top of it: A takes the region, a new
    (or existing) slab between A's free face and B's far face takes the rest. This mirrors the
    forward pipeline's layer split. A thick insert plate set into a thinner one looks the same in a
    fused solid; ``decide(A, B, region) -> bool`` (guided mode) can keep it whole."""
    log: list[dict] = []
    for _ in range(4 * len(slabs) + 4):
        done = True
        for B in sorted(slabs, key=lambda x: -x.gap):
            for A in slabs:
                if A is B or A.frame != B.frame or A.gap >= B.gap - plane_tol:
                    continue
                lo_shared = abs(A.lo - B.lo) <= plane_tol
                if not (lo_shared or abs(A.hi - B.hi) <= plane_tol):
                    continue
                rng = (A.hi, B.hi) if lo_shared else (B.lo, A.lo)
                D = next(
                    (
                        x
                        for x in slabs
                        if x.frame == A.frame and abs(x.lo - rng[0]) <= plane_tol and abs(x.hi - rng[1]) <= plane_tol
                    ),
                    None,
                )
                near = A.poly if D is None else shapely.union(A.poly, D.poly, grid_size=grid)
                for c in polys(B.poly):
                    share = shared_boundary_fraction(c, near, 10 * eps)
                    if share < min_share or (decide is not None and not decide(A, B, c)):
                        continue
                    A.poly = close(shapely.union(A.poly, c, grid_size=grid), eps, grid)
                    B.poly = shapely.difference(B.poly, c, grid_size=grid)
                    B.paired = shapely.difference(B.paired, c, grid_size=grid)
                    if D is None:
                        th, sn = snap_thickness(rng[1] - rng[0], thicknesses, thickness_tol)
                        D = Slab(A.frame, rng[0], rng[1], th, sn, c, c, faces=list(B.faces), circles=list(B.circles))
                        slabs.append(D)
                    else:
                        D.poly = close(shapely.union(D.poly, c, grid_size=grid), eps, grid)
                        D.paired = shapely.union(D.paired, c, grid_size=grid)
                    log.append(
                        {
                            "kind": "stacked_split",
                            "area": float(c.area),
                            "through": [A.lo, A.hi],
                            "stacked": [rng[0], rng[1]],
                            "was": [B.lo, B.hi],
                            "share": round(share, 4),
                        }
                    )
                    done = False
                    break
                if not done:
                    break
            if not done:
                break
        slabs[:] = [x for x in slabs if not x.poly.is_empty and x.poly.area > 0]
        if done:
            break
    return log


__all__ = ["STANDARD_THICKNESSES", "Sheet", "Slab", "pair_faces", "sheets", "snap_thickness", "split_stacked"]
