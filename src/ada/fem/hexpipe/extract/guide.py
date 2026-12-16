"""Guided mode: match the extracted plates to the original PlateSpecs they came from.

An original matches an extracted plate when their normals are parallel (same direction frame), their
mid-planes are within half the larger thickness (plus ``offset_tol``) and their outlines overlap by at
least ``min_overlap`` of the smaller one. Assignment is one-to-one by overlap area (largest first).
A component that covers several originals (coplanar plates of one thickness butt-welded show no
seam in the solid) is first split along the originals' footprints.

A matched plate keeps the original's name, frame (origin, xdir, normal sign), metadata and, when the
measured thickness is within ``thickness_tol``, its exact thickness; its outline is re-expressed in
the original's frame. Only real differences are reported: ``thickness``, ``offset`` (mid-plane
moved), ``outline`` (area change or symmetric difference above ``outline_rtol``). An extracted plate
that matches nothing is ``new``; an original no plate matched is ``removed``; a second plate matching
an already-taken original is a ``split`` of it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import Polygon

from ..models import PlateSpec
from .faces import Frame, frame_for, outline_polygon, polys


@dataclass
class GuideRef:
    """One original plate seen in the extraction's frames."""

    spec: PlateSpec
    frame: int
    sign: int  # original normal = sign * frame axis
    lo: float
    hi: float
    footprint: Polygon

    @property
    def mid(self) -> float:
        return 0.5 * (self.lo + self.hi)


def guide_refs(guide: list[PlateSpec], frames: list[Frame], angle_tol: float, grid: float) -> list[GuideRef]:
    out = []
    for p in guide:
        n0 = np.asarray(p.normal, float)
        n0 /= np.linalg.norm(n0)
        fr = frame_for(frames, n0, angle_tol)
        sign = 1 if float(n0 @ fr.axis) > 0 else -1
        a = float(fr.level(p.to_world(0.0, 0.0, 0.0))[0])
        b = float(fr.level(p.to_world(0.0, 0.0, p.thickness))[0])
        poly2 = outline_polygon(p.corners, p.holes)
        fp = shapely.transform(poly2, lambda uv: fr.to2d(np.array([p.to_world(u, v, 0.0) for u, v in uv])))
        out.append(GuideRef(p, fr.id, sign, min(a, b), max(a, b), shapely.set_precision(fp.buffer(0), grid)))
    return out


def candidates(refs: list[GuideRef], frame: int, mid: float, thickness: float, offset_tol: float) -> list[int]:
    return [
        k
        for k, r in enumerate(refs)
        if r.frame == frame and abs(r.mid - mid) <= 0.5 * max(thickness, r.hi - r.lo) + offset_tol
    ]


def split_by_guide(comp: Polygon, refs: list[GuideRef], cand: list[int], min_overlap: float, grid: float):
    """``[(part, ref index or None)]``: ``comp`` split along the footprints of the originals it covers."""
    hits = [k for k in cand if comp.intersection(refs[k].footprint).area >= min_overlap * refs[k].footprint.area]
    if len(hits) < 2:
        return [(comp, None)]
    parts: list[tuple[Polygon, int | None]] = []
    used = Polygon()
    for k in sorted(hits, key=lambda k: -comp.intersection(refs[k].footprint).area):
        part = shapely.difference(shapely.intersection(comp, refs[k].footprint, grid_size=grid), used, grid_size=grid)
        used = shapely.union(used, part, grid_size=grid)
        for q in polys(part):
            parts.append((q, k))
    rest = shapely.difference(comp, used, grid_size=grid)
    for q in polys(rest):
        # leftovers of the split (junction blocks outside every footprint) join the part they touch most
        best, best_len = None, 0.0
        for j, (pp, _) in enumerate(parts):
            L = q.boundary.intersection(pp.buffer(1e-7)).length
            if L > best_len:
                best, best_len = j, L
        if best is None:
            parts.append((q, None))
        else:
            pp, kk = parts[best]
            parts[best] = (shapely.union(pp, q, grid_size=grid), kk)
    return parts


def reframe(spec: PlateSpec, ref: GuideRef, frame: Frame, mid: float, thickness: float) -> PlateSpec:
    """``spec`` (in the extraction frame) re-expressed in the original's frame and name."""
    o = ref.spec
    x0 = np.asarray(o.xdir, float)
    n0 = np.asarray(o.normal, float)
    n0 /= np.linalg.norm(n0)
    y0 = np.cross(n0, x0)
    O = np.asarray(o.origin, float)

    def tr(c):
        W = frame.to3d(np.array(c[:2]), 0.0)[0]
        uv = ((W - O) @ x0, (W - O) @ y0)
        return (float(uv[0]), float(uv[1]), *c[2:])

    lo = ref.sign * mid - 0.5 * thickness
    return PlateSpec(
        name=o.name,
        origin=o.origin,
        xdir=o.xdir,
        normal=o.normal,
        thickness=float(thickness),
        corners=tuple(tr(c) for c in spec.corners),
        holes=tuple(tuple(tr(c) for c in h) for h in spec.holes),
        z_offset=float(lo - O @ n0),
        cutters=(),
        metadata=dict(o.metadata),
    )


__all__ = ["GuideRef", "candidates", "guide_refs", "reframe", "split_by_guide"]
