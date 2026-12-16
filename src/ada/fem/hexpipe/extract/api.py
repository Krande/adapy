"""``extract_plates``: a solid B-rep -> the thin planar plates (PlateSpecs) that fill it.

See the package docstring (:mod:`ada.fem.hexpipe.extract`) for the algorithm, rules and limits.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal, Sequence

import numpy as np
import shapely

from ..config import HexPipeConfig
from ..geom.facade import Kernel
from ..input.assemble import single_part
from ..input.build import build_bodies
from ..models import PlateSpec
from .faces import Frame, catalogue, polys
from .guide import GuideRef, candidates, guide_refs, reframe, split_by_guide
from .junctions import EXACT_BUILD, overlay, resolve_junctions, slab_specs
from .pairing import STANDARD_THICKNESSES, Slab, pair_faces, split_stacked

PlateStatus = Literal["new", "kept", "changed", "split"]
PlateSource = Literal["pair", "residual"]
RebuildMode = Literal["build", "reconstruct"]
StackedMode = Literal["split", "merge"]


@dataclass(frozen=True)
class ExtractedPlate:
    """One recovered plate and where it came from.

    ``paired_fraction``: share of its outline area bounded by a face pair on both sides (the rest
    was handed to it at junctions). ``confidence``: ``paired_fraction``, halved when the thickness
    did not snap to a listed one. Guided mode: ``original`` (name), ``status`` and ``changes``
    (``thickness`` / ``offset`` / ``outline``)."""

    spec: PlateSpec
    source: PlateSource
    measured_gap: float
    snapped: bool
    paired_fraction: float
    junction_area: float
    confidence: float
    original: str | None = None
    status: PlateStatus = "new"
    changes: tuple[str, ...] = ()
    overlap: float | None = None


@dataclass
class ExtractionResult:
    """Plates, the volume they leave (``remainder``, BREP text, never dropped) and the fill check
    (the plates rebuilt by the forward pipeline, compared with the input)."""

    plates: list[ExtractedPlate]
    remainder: list[str]
    input_volume: float
    filled_volume: float
    excess_volume: float
    remainder_volume: float
    sliver_volume: float
    warnings: list[str] = field(default_factory=list)
    junctions: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    seconds: dict = field(default_factory=dict)

    @property
    def specs(self) -> list[PlateSpec]:
        return [p.spec for p in self.plates]

    @property
    def fill_ratio(self) -> float:
        """vol(rebuilt ∩ input) / vol(input)."""
        return self.filled_volume / self.input_volume if self.input_volume > 0 else 0.0

    @property
    def excess_ratio(self) -> float:
        """vol(rebuilt − input) / vol(input)."""
        return self.excess_volume / self.input_volume if self.input_volume > 0 else 0.0

    def by_name(self) -> dict[str, ExtractedPlate]:
        return {p.spec.name: p for p in self.plates}


def _input_solids(kernel: Kernel, solid) -> list:
    bk = kernel.backend
    items = solid if isinstance(solid, (list, tuple)) else [solid]
    out = []
    for it in items:
        if isinstance(it, str):
            sh = bk.deserialize_brep(it)
        else:
            sh = it
        out += bk.solids(sh) or ([sh] if bk.shape_type(sh) == "solid" else [])
    if not out:
        raise ValueError("extract_plates: the input holds no solid")
    return out


def fuse_solids(kernel: Kernel, shapes: Sequence) -> list:
    """Shapes (handles or BREP text, cells included) fused into as few solids as they touch, with
    coplanar faces unified -- what an external CAD editor returns for an assembly made one part."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    sols = []
    for s in shapes:
        if isinstance(s, str):
            try:
                sols += kernel.cells_from_brep(s)
            except Exception:  # noqa: BLE001 - not a cells text: one shape
                sh = bk.deserialize_brep(s)
                sols += bk.solids(sh) or [sh]
        else:
            sols += bk.solids(s) or [s]
    if not sols:
        return []
    acc = sols[0]
    for s in sols[1:]:
        u = bk.fuse_unify(acc, s)
        acc = u if u is not None else bk.boolean(BoolOpEnum.UNION, acc, s)
    return bk.solids(acc) or [acc]


def _merge_slabs(slabs: list[Slab], new: list[Slab], plane_tol: float, grid: float) -> int:
    added = 0
    for n in new:
        for s in slabs:
            if s.frame == n.frame and abs(s.lo - n.lo) <= plane_tol and abs(s.hi - n.hi) <= plane_tol:
                s.poly = shapely.union(s.poly, n.poly, grid_size=grid)
                s.paired = shapely.union(s.paired, n.paired, grid_size=grid)
                break
        else:
            slabs.append(n)
        added += 1
    return added


def rebuild(
    kernel: Kernel,
    specs: list[PlateSpec],
    mode: RebuildMode = "build",
    cfg: HexPipeConfig | None = None,
) -> list:
    """The plates through the forward pipeline -> the cells of the one-part solid.

    ``build``: forward builder (exact outlines) + one-part fuse (``single_part``, no overlap
    resolution). ``reconstruct``: the full input reconstruction (snaps, projections, kink trim, ...)."""
    bk = kernel.backend
    if not specs:
        return []
    if mode == "reconstruct":
        from ..input.reconstruct import reconstruct_input

        res = reconstruct_input(specs, [], kernel, cfg)
        cells = res.cell_breps
    else:
        b = build_bodies(kernel, list(specs), [], EXACT_BUILD)
        if not b.breps:
            return []
        _c, _by, cells, _chk, _ov = single_part(kernel, b.breps, cfg or HexPipeConfig(), resolve=False)
    out = []
    for br in cells.values():
        out += kernel.cells_from_brep(br)
    return [s for s in out if float(bk.volume(s)) > 0]


def extract_plates(
    solid,
    *,
    kernel: Kernel | None = None,
    thicknesses: Sequence[float] = STANDARD_THICKNESSES,
    thickness_tol: float = 5e-4,
    min_plate_area: float = 1e-4,
    min_aspect: float = 2.0,
    max_thickness: float | None = None,
    min_thickness: float = 2e-3,
    guide: Sequence[PlateSpec] | None = None,
    rebuild_mode: RebuildMode = "build",
    stacked: StackedMode = "split",
    angle_tol: float = 1e-4,
    plane_tol: float = 1e-5,
    sliver: float = 1e-5,
    score_tie: float = 0.1,
    max_rounds: int = 8,
    residual: bool = True,
    guide_offset_tol: float = 2e-3,
    guide_min_overlap: float = 0.25,
    outline_rtol: float = 1e-3,
    grid: float = 1e-9,
) -> ExtractionResult:
    """Recover planar plates from a solid B-rep (metres, like the rest of hexpipe).

    ``solid``: a backend shape, BREP text, or a list of them. ``thicknesses``: the list the measured
    gaps snap to (within ``thickness_tol``; empty: keep the measured gap). ``min_plate_area``:
    smallest plate outline area. ``min_aspect``: smallest in-plane width / thickness of a plate.
    ``max_thickness`` / ``min_thickness``: ignore face pairs farther apart / closer (a skin left by a
    snapped thickness is remainder, not a plate). ``guide``: the original PlateSpecs; matched
    plates keep their identity (see :mod:`.guide`). ``rebuild_mode``: how the fill check rebuilds the
    plates (``build``: forward builder + one-part fuse; ``reconstruct``: full input reconstruction).
    ``sliver``: 2D slivers narrower than ``2 x sliver`` are dropped. ``score_tie``: continuity shares
    closer than this tie at junctions. ``residual``: pair the faces of the leftovers once more.
    """
    kernel = kernel if kernel is not None else Kernel()
    bk = kernel.backend
    t0 = time.perf_counter()
    inputs = _input_solids(kernel, solid)
    vol_in = float(sum(float(bk.volume(s)) for s in inputs))
    warnings: list[str] = []

    cat = catalogue(kernel, inputs, angle_tol=angle_tol, grid=grid)
    if cat.curved_faces:
        warnings.append(
            f"{cat.curved_faces} non-planar face(s) ({cat.curved_area:.4g} m2) not paired: curved shells are not "
            "extracted (planar plates only); arcs on planar faces are kept"
        )
    frames: dict[int, Frame] = {f.id: f for f in cat.frames}
    common = dict(
        thicknesses=tuple(thicknesses),
        thickness_tol=thickness_tol,
        plane_tol=plane_tol,
        min_plate_area=min_plate_area,
        min_aspect=min_aspect,
        max_thickness=max_thickness,
        min_thickness=min_thickness,
        grid=grid,
        eps=sliver,
    )
    slabs, rejected = pair_faces(kernel, inputs, cat, **common)
    t1 = time.perf_counter()

    refs: list[GuideRef] = []
    if guide:
        refs = guide_refs(list(guide), cat.frames, angle_tol, grid)
        frames = {f.id: f for f in cat.frames}

    def guide_fp(si: int, comp) -> bool:
        s = slabs[si]
        for k in candidates(refs, s.frame, s.mid, s.thickness, guide_offset_tol):
            if comp.intersection(refs[k].footprint).area >= 0.5 * comp.area:
                return True
        return False

    jlog: list[dict] = []
    if stacked == "split":

        def decide(A, B, c) -> bool:
            # guided: keep B whole when an original of B's range covers the region (an insert plate)
            for k in candidates(refs, B.frame, B.mid, B.gap, guide_offset_tol):
                r = refs[k]
                if abs(r.lo - B.lo) <= guide_offset_tol and abs(r.hi - B.hi) <= guide_offset_tol:
                    if c.intersection(r.footprint).area >= 0.5 * c.area:
                        return False
            return True

        jlog += split_stacked(
            slabs,
            plane_tol=plane_tol,
            thicknesses=tuple(thicknesses),
            thickness_tol=thickness_tol,
            grid=grid,
            eps=sliver,
            decide=decide if refs else None,
        )
    jkw = dict(
        grid=grid,
        eps=sliver,
        adj_tol=10 * sliver,
        min_area=min(min_plate_area, 1e-6),
        score_tie=score_tie,
        max_rounds=max_rounds,
        guide_fp=guide_fp if refs else None,
        log=jlog,
        rejected=rejected,
    )
    ov = resolve_junctions(kernel, inputs, slabs, frames, **jkw)
    t2 = time.perf_counter()
    if residual and ov.missing:
        big = [p for p in ov.missing if float(bk.volume(p)) > min_plate_area * sliver]
        if big:
            rcat = catalogue(kernel, big, angle_tol=angle_tol, grid=grid, frames=cat.frames)
            frames = {f.id: f for f in cat.frames}
            new, rej2 = pair_faces(kernel, big, rcat, source="residual", **common)
            rejected += rej2
            if new and _merge_slabs(slabs, new, plane_tol, grid):
                ov = resolve_junctions(kernel, inputs, slabs, frames, **jkw)
    t3 = time.perf_counter()

    vol_tol = max(1e-12, min_plate_area * sliver)
    remainder, rem_v, sliver_v = [], 0.0, 0.0
    for p in ov.missing:
        v = float(bk.volume(p))
        if v > vol_tol:
            remainder.append(bk.serialize(p))
            rem_v += v
        else:
            sliver_v += v
    if remainder:
        warnings.append(f"{len(remainder)} non-plate remainder solid(s), {rem_v:.4g} m3 ({rem_v / vol_in:.2%})")
    if ov.excess > 1e-9 * vol_in:
        warnings.append(f"plates stick out of the input by {ov.excess:.4g} m3 (non-prismatic junction claims)")

    plates = _plates(
        slabs, frames, refs, guide_offset_tol, guide_min_overlap, thickness_tol, outline_rtol, grid, plane_tol
    )
    removed = []
    if refs:
        got = {p.original for p in plates if p.original}
        removed = [r.spec.name for r in refs if r.spec.name not in got]
        if removed:
            warnings.append(f"{len(removed)} original plate(s) not found: {', '.join(removed)}")
    t4 = time.perf_counter()

    cells = rebuild(kernel, [p.spec for p in plates], rebuild_mode)
    fov = overlay(kernel, inputs, cells)
    t5 = time.perf_counter()
    return ExtractionResult(
        plates=plates,
        remainder=remainder,
        input_volume=vol_in,
        filled_volume=fov.filled,
        excess_volume=fov.excess,
        remainder_volume=rem_v,
        sliver_volume=sliver_v,
        warnings=warnings,
        junctions=jlog,
        rejected=rejected,
        removed=removed,
        seconds={
            "pairing": round(t1 - t0, 3),
            "junctions": round(t2 - t1, 3),
            "residual": round(t3 - t2, 3),
            "plates": round(t4 - t3, 3),
            "fill_check": round(t5 - t4, 3),
        },
    )


def _plates(
    slabs: list[Slab],
    frames: dict[int, Frame],
    refs: list[GuideRef],
    offset_tol: float,
    min_overlap: float,
    thickness_tol: float,
    outline_rtol: float,
    grid: float,
    plane_tol: float,
) -> list[ExtractedPlate]:
    # components of every slab, split along the originals' footprints in guided mode
    parts = []  # (slab, comp, hint ref)
    for s in slabs:
        cand = candidates(refs, s.frame, s.mid, s.thickness, offset_tol) if refs else []
        for comp in polys(s.poly):
            for part, k in split_by_guide(comp, refs, cand, min_overlap, grid) if cand else [(comp, None)]:
                parts.append((s, part, k, cand))
    # one-to-one assignment by overlap area
    pairs = []
    for pi, (s, part, hint, cand) in enumerate(parts):
        for k in cand:
            fp = refs[k].footprint
            a = part.intersection(fp).area
            if a >= min_overlap * min(part.area, fp.area) and a > 0:
                same_t = abs(refs[k].spec.thickness - s.gap) <= thickness_tol
                pairs.append((k == hint, same_t, a, pi, k))
    # the footprint split's own original first, then one of the same thickness, then the larger overlap
    pairs.sort(key=lambda x: (not x[0], not x[1], -x[2]))
    assign: dict[int, int] = {}
    taken: set[int] = set()
    for _h, _t, _a, pi, k in pairs:
        if pi in assign or k in taken:
            continue
        assign[pi] = k
        taken.add(k)
    split_of: dict[int, int] = {}
    for _h, _t, _a, pi, k in pairs:
        if pi not in assign and pi not in split_of:
            split_of[pi] = k

    order = sorted(range(len(parts)), key=lambda i: -parts[i][1].area * parts[i][0].thickness)
    out: list[ExtractedPlate] = []
    n_new = 0
    n_split: dict[int, int] = {}
    for pi in order:
        s, part, _hint, _cand = parts[pi]
        fr = frames[s.frame]
        tmp = Slab(s.frame, s.lo, s.hi, s.thickness, s.snapped, part, part, circles=s.circles)
        spec = slab_specs(tmp, fr, "tmp")[0]
        pf = float(part.intersection(s.paired).area / part.area) if part.area else 0.0
        common = dict(
            source=s.source,
            measured_gap=float(s.gap),
            snapped=bool(s.snapped),
            paired_fraction=round(pf, 6),
            junction_area=float(max(part.area - part.intersection(s.paired).area, 0.0)),
            confidence=round(pf * (1.0 if s.snapped else 0.5), 6),
        )
        if pi in assign:
            r = refs[assign[pi]]
            t0 = float(r.spec.thickness)
            th = t0 if abs(t0 - s.gap) <= thickness_tol else s.thickness
            ch = []
            if th != t0:
                ch.append("thickness")
            if abs(s.mid - r.mid) > plane_tol:
                ch.append("offset")
            sd = shapely.symmetric_difference(part, r.footprint).area
            if sd > outline_rtol * max(r.footprint.area, part.area):
                ch.append("outline")
            spec = reframe(spec, r, fr, s.mid, th)
            iou = part.intersection(r.footprint).area / max(part.union(r.footprint).area, 1e-30)
            out.append(
                ExtractedPlate(
                    spec,
                    **common,
                    original=r.spec.name,
                    status="changed" if ch else "kept",
                    changes=tuple(ch),
                    overlap=round(float(iou), 6),
                )
            )
        elif pi in split_of:
            k = split_of[pi]
            r = refs[k]
            n_split[k] = n_split.get(k, 0) + 1
            spec = reframe(spec, r, fr, s.mid, s.thickness).replace(name=f"{r.spec.name}_split{n_split[k]}")
            out.append(ExtractedPlate(spec, **common, original=r.spec.name, status="split"))
        else:
            spec = spec.replace(name=f"plate_{n_new:03d}")
            n_new += 1
            out.append(ExtractedPlate(spec, **common))
    return out


def plate_slab(spec: PlateSpec) -> tuple[np.ndarray, float, float]:
    """``(canonical axis, lo, hi)`` of a PlateSpec's thickness range (for comparisons)."""
    from .faces import canonical_axis

    a = canonical_axis(spec.normal)
    x = float(spec.to_world(0, 0, 0) @ a)
    y = float(spec.to_world(0, 0, spec.thickness) @ a)
    return a, min(x, y), max(x, y)


def plate_area(spec: PlateSpec) -> float:
    """Outline area of a PlateSpec (holes subtracted, arcs sampled)."""
    from .faces import outline_polygon

    return float(outline_polygon(spec.corners, spec.holes).area)


__all__ = [
    "ExtractedPlate",
    "ExtractionResult",
    "PlateSource",
    "PlateStatus",
    "RebuildMode",
    "StackedMode",
    "extract_plates",
    "fuse_solids",
    "plate_area",
    "plate_slab",
    "rebuild",
]
