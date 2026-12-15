"""Junction resolution: the volume no face pair claimed is handed to one adjacent plate.

At a T-joint, corner or crossing the shared block has no face pair of its own (its faces belong to
the plates around it), so after pairing it is left over. Each round:

1. the slabs are built as plates (the forward builder) and fused with the input; the pieces of
   the input no plate covers are the *leftovers*;
2. every slab whose thickness range cuts a leftover proposes a *claim*: the part of the leftover
   that runs through its whole thickness (the 2D intersection of the leftover's sections just
   inside both faces and at mid-level), next to one of its plates;
3. per leftover the best claim wins, by these rules in order:

   a. **guided**: a claim inside the footprint of the original plate the slab was matched to;
   b. **continuity**: the larger share of the claim's boundary that runs along the slab's own
      outline. A through plate surrounds the block (a hole or notch in its outline: share ~1),
      an abutting plate only touches it on one side (share ~1/2). Shares within
      ``score_tie`` are a tie;
   c. **thicker** plate wins (the forward pipeline's overlap rule);
   d. **larger** slab (outline area) wins;
   e. the order of the slabs (deterministic).

   This mirrors the forward pipeline, where the abutting plate is trimmed at the through plate's
   face (tee projections / kink trim) and overlapping pieces go to the thicker plate.

Rounds repeat until no claim is left; what stays is passed on to the residual pairing, then reported
as remainder.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import Polygon

from ..geom.facade import Kernel
from ..input.build import DefeatureOptions, OutlineOptions, build_plate
from ..models import PlateSpec
from .faces import (
    Frame,
    clean,
    close,
    polygon_to_outline,
    polys,
    rings_to_polygon,
    shared_boundary_fraction,
)

#: build options that keep an outline exactly as given (no de-featuring)
EXACT_BUILD = DefeatureOptions(
    thickness_min=0.0,
    volume_min=1e-15,
    cutter_extent_min=0.0,
    outline=OutlineOptions(
        fillet_min=0.0, edge_min=0.0, hole_min=0.0, negative_radius="center", contact_tol=0.0, gap_min=0.0
    ),
)


def slab_specs(slab, frame: Frame, prefix: str) -> list[PlateSpec]:
    """One PlateSpec per component of a slab (frame origin on the mid-plane, centred thickness)."""
    out = []
    origin = tuple(float(v) for v in frame.axis * slab.mid)
    for k, comp in enumerate(sorted(polys(slab.poly), key=lambda p: -p.area)):
        corners, holes = polygon_to_outline(comp, slab.circles)
        out.append(
            PlateSpec(
                name=f"{prefix}_{k}",
                origin=origin,
                xdir=tuple(float(v) for v in frame.xdir),
                normal=tuple(float(v) for v in frame.axis),
                thickness=float(slab.thickness),
                corners=corners,
                holes=holes,
                z_offset=-0.5 * float(slab.thickness),
            )
        )
    return out


def build_specs(kernel: Kernel, specs: list[PlateSpec]) -> tuple[list, list[dict]]:
    """Plate solids of ``specs`` through the forward builder (exact outlines)."""
    bk = kernel.backend
    items: list[dict] = []
    shapes = []
    for p in specs:
        try:
            br = build_plate(kernel, p, EXACT_BUILD, items, {})
        except Exception as exc:  # noqa: BLE001 - reported, the plate is skipped
            items.append({"body": p.name, "what": "plate failed", "why": f"{type(exc).__name__}: {exc}"[:160]})
            br = None
        if br:
            sh = bk.deserialize_brep(br)
            shapes += bk.solids(sh) or [sh]
    return shapes, items


@dataclass
class Overlay:
    """The input fused with a set of plates: volumes of input-only (missing), shared (filled) and
    plate-only (excess) pieces."""

    missing: list
    filled: float
    excess: float
    excess_pieces: list
    missing_volume: float


def overlay(kernel: Kernel, inputs: list, plates: list, tol: float = 0.0) -> Overlay:
    bk = kernel.backend
    n_in = len(inputs)
    if not plates:
        vols = [float(bk.volume(s)) for s in inputs]
        return Overlay(list(inputs), 0.0, 0.0, [], sum(vols))
    fr = bk.fragment(bk.copy_shapes(list(inputs)) + bk.copy_shapes(list(plates)), tol)
    missing, ex_pieces = [], []
    filled = excess = miss_v = 0.0
    for piece, orig in zip(fr.pieces, fr.origins):
        v = float(bk.volume(piece))
        a = any(i < n_in for i in orig)
        b = any(i >= n_in for i in orig)
        if a and b:
            filled += v
        elif a:
            missing.append(piece)
            miss_v += v
        elif b:
            excess += v
            ex_pieces.append(piece)
    return Overlay(missing, filled, excess, ex_pieces, miss_v)


def _section_2d(kernel: Kernel, piece, frame: Frame, level: float, grid: float):
    sec = kernel.section(piece, tuple(frame.axis * level), tuple(frame.axis))
    out = [rings_to_polygon([frame.to2d(lp) for lp in loops], grid) for loops in sec.loops if len(loops)]
    return shapely.union_all(out, grid_size=grid) if out else Polygon()


def _prism(kernel: Kernel, comp: Polygon, frame: Frame, lo: float, hi: float):
    """The solid ``comp x [lo, hi]`` along the frame's axis."""
    bk = kernel.backend

    def loop(coords):
        P = frame.to3d(np.asarray(coords, float)[:-1], lo)
        return [(tuple(map(float, P[i])), tuple(map(float, P[(i + 1) % len(P)]))) for i in range(len(P))]

    face = bk.face_from_loops([loop(comp.exterior.coords)] + [loop(r.coords) for r in comp.interiors])
    return bk.extrude(face, tuple(frame.axis * (hi - lo)))


def _prismatic(kernel: Kernel, piece, comp: Polygon, frame: Frame, lo: float, hi: float, rtol: float) -> bool:
    """True when the piece fills ``comp x [lo, hi]`` (to ``rtol`` of its volume)."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    try:
        pr = _prism(kernel, comp, frame, lo, hi)
        v = float(bk.volume(pr))
        common = bk.boolean(BoolOpEnum.INTERSECTION, pr, piece)
        vc = float(sum(float(bk.volume(x)) for x in (bk.solids(common) or [common])))
    except Exception:  # noqa: BLE001 - a prism the kernel cannot build is not claimed
        return False
    return v > 0 and vc >= (1.0 - rtol) * v


@dataclass
class Claim:
    slab: int
    piece: int
    region: Polygon
    score: float
    guided: bool


def _claims(
    kernel: Kernel,
    pieces: list,
    slabs: list,
    frames: dict[int, Frame],
    *,
    grid: float,
    eps: float,
    adj_tol: float,
    min_area: float,
    guide_fp,
    prism_rtol: float,
    rejected: list[dict],
) -> list[Claim]:
    out = []
    mp = kernel.mass_props(pieces) if pieces else None
    for pi, piece in enumerate(pieces):
        bb = np.asarray(mp.bboxes[pi], float)
        corners = np.array([[bb[i], bb[j], bb[k]] for i in (0, 3) for j in (1, 4) for k in (2, 5)])
        for si, s in enumerate(slabs):
            fr = frames[s.frame]
            lv = fr.level(corners)
            d = 0.02 * s.gap
            if lv.max() < s.lo + d or lv.min() > s.hi - d:
                continue
            region = None
            for lvl in (s.lo + d, s.mid, s.hi - d):
                sec = _section_2d(kernel, piece, fr, lvl, grid)
                region = sec if region is None else shapely.intersection(region, sec, grid_size=grid)
                if region.is_empty:
                    break
            region = clean(shapely.difference(region, s.poly, grid_size=grid), eps, grid)
            for comp in polys(region):
                if comp.area < min_area or comp.distance(s.poly) > adj_tol:
                    continue
                if not _prismatic(kernel, piece, comp, fr, s.lo, s.hi, prism_rtol):
                    rejected.append({"slab": si, "area": float(comp.area), "why": "not prismatic through the slab"})
                    continue
                score = shared_boundary_fraction(comp, s.poly, adj_tol)
                g = guide_fp(si, comp) if guide_fp is not None else False
                out.append(Claim(si, pi, comp, score, g))
    return out


def resolve_junctions(
    kernel: Kernel,
    inputs: list,
    slabs: list,
    frames: dict[int, Frame],
    *,
    grid: float,
    eps: float,
    adj_tol: float,
    min_area: float,
    score_tie: float,
    max_rounds: int,
    guide_fp=None,
    prism_rtol: float = 1e-4,
    log: list[dict] | None = None,
    rejected: list[dict] | None = None,
) -> Overlay:
    """Hand leftovers to slabs (in place on ``slabs[i].poly``); return the final overlay."""
    log = log if log is not None else []
    rejected = rejected if rejected is not None else []
    for rnd in range(max_rounds + 1):
        specs = [p for i, s in enumerate(slabs) for p in slab_specs(s, frames[s.frame], f"s{i}")]
        shapes, _items = build_specs(kernel, specs)
        ov = overlay(kernel, inputs, shapes)
        if rnd == max_rounds:
            return ov
        pieces = [p for p in ov.missing if float(kernel.backend.volume(p)) > min_area * 1e-3]
        claims = _claims(
            kernel,
            pieces,
            slabs,
            frames,
            grid=grid,
            eps=eps,
            adj_tol=adj_tol,
            min_area=min_area,
            guide_fp=guide_fp,
            prism_rtol=prism_rtol,
            rejected=rejected,
        )
        if not claims:
            return ov
        best: dict[int, Claim] = {}

        def key(c: Claim):
            s = slabs[c.slab]
            return (c.guided, int(np.floor(c.score / score_tie + 1e-9)), round(s.thickness, 9), s.poly.area, -c.slab)

        for c in claims:
            if c.piece not in best or key(c) > key(best[c.piece]):
                best[c.piece] = c
        for c in best.values():
            s = slabs[c.slab]
            s.poly = close(shapely.union(s.poly, c.region, grid_size=grid), eps, grid)
            log.append(
                {
                    "round": rnd,
                    "slab": c.slab,
                    "area": float(c.region.area),
                    "volume": float(c.region.area * s.thickness),
                    "continuity": round(c.score, 4),
                    "guided": c.guided,
                    "bounds": [round(v, 5) for v in c.region.bounds],
                    "competitors": sorted(
                        {(x.slab, round(x.score, 3)) for x in claims if x.piece == c.piece and x.slab != c.slab}
                    ),
                }
            )
    return ov


__all__ = [
    "EXACT_BUILD",
    "Claim",
    "Overlay",
    "build_specs",
    "overlay",
    "resolve_junctions",
    "slab_specs",
]
