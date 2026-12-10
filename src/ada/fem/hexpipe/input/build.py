"""Plate and solid builders behind :class:`~ada.fem.hexpipe.geom.facade.Kernel`.

Plates are built from their planar outline (lines and 3-point arcs) in their own frame, extruded
through their thickness, and cut by their cutters. De-featuring happens where it is cheapest and
exact: fillets/short edges/small holes on the 2D outline, small cuts by the area they remove, thin
plates and tiny bodies dropped whole. Every geometric operation goes through ``ada.cad.CadBackend``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel
from ..geom.outline import Loop, OutlineReport, clean_loop, corners_to_loop
from ..models import Body, BodyKind, PlateSpec, SolidSpec


@dataclass(frozen=True)
class OutlineOptions:
    fillet_min: float = 0.0
    edge_min: float = 0.02
    hole_min: float = 0.0
    negative_radius: str = "center"
    contact_tol: float = 1e-4
    gap_min: float = 0.005


@dataclass(frozen=True)
class DefeatureOptions:
    thickness_min: float = 0.0
    volume_min: float = 1e-7
    cutter_extent_min: float = 0.0
    heal_tolerance: float = 0.0
    sliver_face: float = 0.0
    outline: OutlineOptions = field(default_factory=OutlineOptions)


@dataclass
class BuildResult:
    bodies: list[Body]
    breps: dict[str, str]
    items: list[dict] = field(default_factory=list)
    adjustments: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)


def _loop_3d(plate: PlateSpec, loop: Loop, z: float = 0.0) -> list:
    out = []
    for s in loop.segs:
        a = tuple(float(v) for v in plate.to_world(s.start[0], s.start[1], z))
        b = tuple(float(v) for v in plate.to_world(s.end[0], s.end[1], z))
        if s.mid is None:
            out.append((a, b))
        else:
            m = tuple(float(v) for v in plate.to_world(s.mid[0], s.mid[1], z))
            out.append((a, m, b))
    return out


def plate_loops(
    plate: PlateSpec,
    opts: DefeatureOptions,
    items: list[dict],
    *,
    keep_points: set[tuple[float, float]] | None = None,
) -> tuple[Loop, list[Loop]]:
    o = opts.outline
    rep = OutlineReport()
    outer = corners_to_loop(
        plate.corners,
        fillet_min=o.fillet_min,
        edge_min=o.edge_min,
        negative_radius=o.negative_radius,
        report=rep,
        keep_points=keep_points,
    )
    holes = []
    for h in plate.holes:
        hl = corners_to_loop(
            h,
            fillet_min=o.fillet_min,
            edge_min=o.edge_min,
            negative_radius=o.negative_radius,
            report=rep,
        )
        if hl.extent() < o.hole_min:
            items.append(
                {
                    "body": plate.name,
                    "what": "hole dropped",
                    "value": hl.extent(),
                    "why": f"extent < hole_min {o.hole_min}",
                }
            )
            continue
        holes.append(hl)
    for r in rep.fillets_removed:
        items.append(
            {
                "body": plate.name,
                "what": "fillet made sharp",
                "value": r,
                "why": f"r < fillet_min {o.fillet_min}",
            }
        )
    for d in rep.short_edges_merged:
        items.append(
            {
                "body": plate.name,
                "what": "short edge merged",
                "value": d,
                "why": f"length < edge_min {o.edge_min}",
            }
        )
    if rep.fillets_clamped:
        items.append(
            {
                "body": plate.name,
                "what": "fillet clamped to its edges",
                "value": rep.fillets_clamped,
                "why": "did not fit",
            }
        )
    if o.contact_tol > 0:
        fixes = []
        loops = clean_loop(outer, o.contact_tol, o.gap_min, fixes)
        outer = loops[0]
        holes = loops[1:] + [lp for h in holes for lp in clean_loop(h, o.contact_tol, o.gap_min, fixes)]
        for fx in fixes:
            items.append(
                {
                    "body": plate.name,
                    "what": f"outline: {fx.kind}",
                    "value": round(fx.area_change, 12),
                    "why": (
                        f"gap {fx.gap:.3g} at ({fx.where[0]:.4f}, {fx.where[1]:.4f}); "
                        f"area change {fx.area_change:.3g}"
                    ),
                }
            )
    return outer, holes


def _translate(bk, shape, vec):
    m = np.eye(4)
    m[:3, 3] = np.asarray(vec, float)
    return bk.transform(shape, m)


def _cap_faces(bk, solids: list, n: np.ndarray, level: float, tol: float = 1e-4) -> list:
    caps = []
    for s in solids:
        for f, fi in zip(bk.faces(s), bk.face_infos(s)):
            if fi.kind != "plane":
                continue
            pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if len(pts) and np.all(np.abs(pts @ n - level) <= tol):
                caps.append(f)
    return caps


def _apex_direction(bk, solids: list, n: np.ndarray, level: float, tol: float = 1e-4):
    """Direction ``d`` (``d.n = 1``) inside the one inclined planar face meeting ``n.X = level``."""
    found = []
    for s in solids:
        for f, fi in zip(bk.faces(s), bk.face_infos(s)):
            if fi.kind != "plane" or fi.normal is None:
                continue
            pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if len(pts) < 3 or int((np.abs(pts @ n - level) <= tol).sum()) < 2:
                continue
            nf = np.asarray(fi.normal, float)
            nf = nf / (np.linalg.norm(nf) or 1.0)
            if 1e-3 < abs(float(nf @ n)) < 1 - 1e-6 and not any(abs(abs(float(nf @ m)) - 1) < 1e-9 for m in found):
                found.append(nf)
    if len(found) != 1:
        return None
    d = n - float(n @ found[0]) * found[0]
    return d / float(d @ n)


def _fuse_solids(bk, shapes: list) -> list:
    if len(shapes) <= 1:
        return list(shapes)
    acc = shapes[0]
    for s in shapes[1:]:
        u = bk.fuse_unify(acc, s)
        if u is not None:
            acc = u
        else:
            acc = bk.boolean(BoolOpEnum.UNION, acc, s)
    return bk.solids(acc) or [acc]


def _extend_through(
    kernel: Kernel,
    tool: list,
    host: list,
    n: np.ndarray,
    items: list[dict],
    name: str,
    idx: int,
    tol: float = 1e-4,
    ext: float = 1e-3,
) -> list:
    """Extend a cutter whose end lies within ``tol`` of a host face along ``n`` by ``ext``."""
    bk = kernel.backend
    n = np.asarray(n, float)
    n = n / np.linalg.norm(n)
    h_pts = np.vstack([np.asarray(bk.vertex_points(s), float).reshape(-1, 3) for s in host])
    c_pts = np.vstack([np.asarray(bk.vertex_points(s), float).reshape(-1, 3) for s in tool])
    if not len(h_pts) or not len(c_pts):
        return tool
    h = h_pts @ n
    c = c_pts @ n
    h0, h1, c0, c1 = float(h.min()), float(h.max()), float(c.min()), float(c.max())
    n0, n1 = c0, c1
    if abs(c1 - h1) <= tol or abs(c1 - h0) <= tol:
        n1 = c1 + ext
    if abs(c0 - h0) <= tol or abs(c0 - h1) <= tol:
        n0 = c0 - ext
    if (n0, n1) == (c0, c1) or c1 - c0 <= 0:
        return tool
    copies = []
    how = []
    for level, shift in ((c1, n1 - c1), (c0, n0 - c0)):
        if shift == 0:
            continue
        caps = _cap_faces(bk, tool, n, level, tol)
        if caps:
            ext_parts = []
            for cap in caps:
                try:
                    ext_parts += bk.solids(bk.extrude(cap, n * shift))
                except Exception:  # noqa: BLE001 - fall back to translated copy
                    ext_parts = []
                    break
            if ext_parts:
                copies += ext_parts
                how.append("cap extruded")
                continue
        d = _apex_direction(bk, tool, n, level, tol)
        vec = (n if d is None else d) * shift
        copies += [_translate(bk, s, vec) for s in tool]
        how.append("rigidly" if d is None else "along its inclined face")
    try:
        out = _fuse_solids(bk, list(tool) + copies)
    except Exception:  # noqa: BLE001 - keep unextended tool if union fails
        return tool
    items.append(
        {
            "body": name,
            "what": "cutter extended through a coplanar face",
            "value": idx,
            "why": (
                f"cutter span {c0:.6f}..{c1:.6f} along the normal, host {h0:.6f}..{h1:.6f}; "
                f"extended {' / '.join(how)} by {ext}"
            ),
        }
    )
    return out


def _cut_solids(bk, host: list, tool: list, fuzzy: float = 1e-5) -> list:
    """Boolean difference ``host - tool``; uses ``fragment`` at ``fuzzy`` so micron-off coplanar
    cutter faces do not leave overlapping skins, falling back to exact ``DIFFERENCE``."""
    try:
        fr = bk.fragment(bk.copy_shapes(host) + bk.copy_shapes(tool), fuzzy)
        n_host = len(host)
        kept = [
            fr.pieces[k]
            for k, orig in enumerate(fr.origins)
            if any(i < n_host for i in orig) and not any(i >= n_host for i in orig)
        ]
        # fuse pieces belonging to the same host solid when fragment split a face without splitting volume
        if len(kept) > 1 and len(host) == 1:
            try:
                u = _fuse_solids(bk, kept)
                if u:
                    kept = u
            except Exception:  # noqa: BLE001
                pass
        return [s for s in kept if bk.volume(s) > 1e-15]
    except Exception:  # noqa: BLE001 - fallback to boolean DIFFERENCE
        cur = list(host)
        for t in tool:
            nxt = []
            for h in cur:
                res = bk.boolean(BoolOpEnum.DIFFERENCE, h, t)
                nxt += [
                    s
                    for s in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else []))
                    if bk.volume(s) > 1e-15
                ]
            cur = nxt
        return cur


def _remove_slivers(
    kernel: Kernel,
    vols: list,
    name: str,
    width: float,
    records: list[dict],
    vetoed: Callable[[str, str], bool] | None = None,
) -> list:
    """Remove planar faces narrower than ``width`` (area / longest edge) via ``CadBackend.defeature``."""
    bk = kernel.backend
    sl = []
    for vi, s in enumerate(vols):
        for f, fi in zip(bk.faces(s), bk.face_infos(s)):
            if fi.kind != "plane":
                continue
            es = [ei.length for ei in bk.edge_infos(f)]
            a = float(fi.area)
            if es and max(es) > 0 and a / max(es) < width:
                sl.append((vi, f, a, a / max(es), np.asarray(fi.centroid, float)))
    if not sl:
        return vols
    w = max(s[3] for s in sl)
    rec = {
        "kind": "sliver_face_removed",
        "body": name,
        "max_move": float(w),
        "volume_delta": 0.0,
        "locator": [float(v) for v in sl[0][4]],
        "faces": len(sl),
    }
    what = (
        f"{len(sl)} planar face(s) up to {w * 1e6:.1f} um wide (area {sum(s[2] for s in sl):.3e} m2) left by the cuts"
    )
    if vetoed and vetoed("sliver_face_removed", name):
        records.append({**rec, "max_move": 0.0, "status": "vetoed", "why": "vetoed by the user (not applied): " + what})
        return vols
    v0 = sum(float(bk.volume(s)) for s in vols)
    by_vol: dict[int, list] = {}
    for vi, f, *_ in sl:
        by_vol.setdefault(vi, []).append(f)
    new = list(vols)
    try:
        for vi, fs in by_vol.items():
            res = bk.defeature(vols[vi], fs)
            res_solids = bk.solids(res) or [res]
            if len(res_solids) != 1:
                raise RuntimeError(f"refused: {len(res_solids)} solids")
            new[vi] = res_solids[0]
        v1 = sum(float(bk.volume(s)) for s in new)
        cents = [s[4] for s in sl]
        left = sum(
            1
            for s in new
            for fi in bk.face_infos(s)
            if fi.kind == "plane" and any(np.linalg.norm(np.asarray(fi.centroid) - c) < 1e-9 for c in cents)
        )
        lim = 4.0 * sum(s[2] * s[3] for s in sl) + 1e-12
        if left or abs(v1 - v0) > lim:
            raise RuntimeError(f"refused: {left} slivers left, dV {v1 - v0:.3e} m3 (limit {lim:.3e})")
    except NotImplementedError as exc:
        records.append({**rec, "max_move": 0.0, "status": "skipped", "why": f"{what}; backend lacks defeature ({exc})"})
        return vols
    except Exception as exc:  # noqa: BLE001
        records.append({**rec, "max_move": 0.0, "status": "failed", "why": (what + f"; NOT removed: {exc}")[:200]})
        return vols
    records.append(
        {
            **rec,
            "volume_delta": float(v1 - v0),
            "why": what + f": removed by defeaturing, dV {(v1 - v0) * 1e9:+.4f} mm3",
        }
    )
    return new


def build_plate(
    kernel: Kernel,
    plate: PlateSpec,
    opts: DefeatureOptions,
    items: list[dict],
    stats: dict,
    *,
    sliver_records: list[dict] | None = None,
    vetoed: Callable[[str, str], bool] | None = None,
    keep_points: set[tuple[float, float]] | None = None,
) -> str | None:
    """Build one plate solid as BREP text, or None when dropped."""
    bk = kernel.backend
    if plate.thickness < opts.thickness_min:
        items.append(
            {
                "body": plate.name,
                "what": "plate dropped",
                "value": plate.thickness,
                "why": f"thickness < {opts.thickness_min}",
            }
        )
        return None
    outer, holes = plate_loops(plate, opts, items, keep_points=keep_points)
    loops = [_loop_3d(plate, outer, 0.0)] + [_loop_3d(plate, h, 0.0) for h in holes]
    face = bk.face_from_loops(loops)
    n = np.asarray(plate.normal, float)
    n = n / np.linalg.norm(n)
    solid = bk.extrude(face, n * float(plate.thickness))
    vols = bk.solids(solid) or [solid]
    v0 = sum(float(bk.volume(s)) for s in vols)
    for i, cut_brep in enumerate(plate.cutters):
        t_shape = bk.deserialize_brep(cut_brep)
        tool = bk.solids(t_shape) or ([t_shape] if bk.shape_type(t_shape) == "solid" else [])
        if not tool:
            continue
        tool = _extend_through(kernel, tool, vols, n, items, plate.name, i)
        before = sum(float(bk.volume(s)) for s in vols)
        trial = _cut_solids(bk, vols, tool, fuzzy=1e-5)
        after = sum(float(bk.volume(s)) for s in trial)
        removed_area = max(before - after, 0.0) / float(plate.thickness)
        eq_d = 2.0 * math.sqrt(removed_area / math.pi)
        if removed_area <= 1e-12:
            items.append({"body": plate.name, "what": "cutter misses", "value": i, "why": "removes nothing"})
        elif eq_d < opts.cutter_extent_min:
            items.append(
                {
                    "body": plate.name,
                    "what": "small cut dropped",
                    "value": round(eq_d, 6),
                    "why": f"equivalent diameter < {opts.cutter_extent_min}",
                }
            )
        else:
            vols = trial
            items.append({"body": plate.name, "what": "cut", "value": round(eq_d, 6), "why": "kept"})
    if opts.sliver_face > 0 and plate.cutters and sliver_records is not None:
        vols = _remove_slivers(kernel, vols, plate.name, opts.sliver_face, sliver_records, vetoed=vetoed)
    vol = sum(float(bk.volume(s)) for s in vols)
    if vol < opts.volume_min or vol <= 0:
        items.append(
            {
                "body": plate.name,
                "what": "plate dropped",
                "value": vol,
                "why": f"volume < {opts.volume_min}",
            }
        )
        return None
    stats["volume_removed_by_cuts"] = stats.get("volume_removed_by_cuts", 0.0) + (v0 - vol)
    return kernel.cells_to_brep(vols) if len(vols) > 1 else bk.serialize(vols[0])


def build_solid(
    kernel: Kernel,
    spec: SolidSpec,
    opts: DefeatureOptions,
    items: list[dict],
) -> str | None:
    """Validate, orient outward, optionally heal, and return BREP text for one ``SolidSpec``."""
    bk = kernel.backend
    raw = bk.deserialize_brep(spec.brep)
    dts = bk.solids(raw) or ([raw] if bk.shape_type(raw) == "solid" else [])
    if any(float(bk.volume(s)) < 0 for s in dts):
        rebuilt = []
        for s in dts:
            if float(bk.volume(s)) >= 0:
                rebuilt.append(s)
                continue
            fixed = None
            try:
                cand = bk.heal(s, max(opts.heal_tolerance, 1e-8))
                cs = bk.solids(cand) or [cand]
                if cs and all(float(bk.volume(x)) > 0 for x in cs):
                    fixed = cs
                    items.append(
                        {"body": spec.name, "what": "inside-out solid rebuilt", "value": None, "why": "negative volume"}
                    )
            except (NotImplementedError, Exception):  # noqa: BLE001
                pass
            if fixed is None:
                try:
                    nv = bk.solid_from_faces(bk.faces(s), max(opts.heal_tolerance, 1e-6))
                    if float(bk.volume(nv)) <= 0:
                        raise RuntimeError("still negative volume")
                    fixed = [nv]
                    items.append(
                        {
                            "body": spec.name,
                            "what": "inside-out solid rebuilt from its faces",
                            "value": None,
                            "why": f"volume {bk.volume(nv):.6g}",
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    items.append(
                        {
                            "body": spec.name,
                            "what": "solid FAILED",
                            "value": None,
                            "why": f"inside out; rebuild failed: {exc}",
                        }
                    )
                    raise RuntimeError(f"{spec.name}: inside-out solid could not be rebuilt ({exc})") from exc
            rebuilt += fixed
        dts = rebuilt
    if opts.heal_tolerance > 0 and dts:
        healed = []
        for s in dts:
            try:
                h = bk.heal(s, opts.heal_tolerance)
                healed += bk.solids(h) or [h]
            except NotImplementedError:
                healed.append(s)
        dts = healed
    # Filter degenerate zero-volume sub-solids when a compound solid also holds real volume
    if len(dts) > 1:
        pos = [s for s in dts if float(bk.volume(s)) > max(opts.volume_min, 1e-12)]
        if pos and len(pos) < len(dts):
            items.append(
                {
                    "body": spec.name,
                    "what": "degenerate sub-solid dropped",
                    "value": len(dts) - len(pos),
                    "why": f"removed {len(dts) - len(pos)} zero-volume sub-solid(s) from compound solid",
                }
            )
            dts = pos
    vol = sum(float(bk.volume(s)) for s in dts)
    if vol < max(opts.volume_min, 1e-15):
        items.append(
            {
                "body": spec.name,
                "what": "solid dropped",
                "value": vol,
                "why": f"volume < {opts.volume_min}",
            }
        )
        return None
    return kernel.cells_to_brep(dts) if len(dts) > 1 else bk.serialize(dts[0])


def build_bodies(
    kernel: Kernel,
    plates: list[PlateSpec],
    solids: list[SolidSpec] | None = None,
    opts: DefeatureOptions = DefeatureOptions(),
    *,
    vetoed: Callable[[str, str], bool] | None = None,
    keep_points: set[tuple[float, float]] | None = None,
) -> BuildResult:
    """Plates and other solids -> de-featured bodies, each with its sweep hint."""
    items: list[dict] = []
    sliver_records: list[dict] = []
    stats: dict = {}
    bodies: list[Body] = []
    breps: dict[str, str] = {}
    for p in plates:
        try:
            brep = build_plate(
                kernel, p, opts, items, stats, sliver_records=sliver_records, vetoed=vetoed, keep_points=keep_points
            )
        except Exception as exc:  # noqa: BLE001 - a broken outline is reported, not fatal
            items.append({"body": p.name, "what": "plate failed", "value": None, "why": str(exc)})
            brep = None
        if brep:
            n = np.asarray(p.normal, float)
            n = n / np.linalg.norm(n)
            bodies.append(
                Body(
                    name=p.name,
                    kind=BodyKind.PLATE,
                    sweep_dir=(float(n[0]), float(n[1]), float(n[2])),
                    thickness=float(p.thickness),
                    shape_brep=brep,
                )
            )
            breps[p.name] = brep
    for s in solids or []:
        brep = build_solid(kernel, s, opts, items)
        if brep:
            bodies.append(
                Body(
                    name=s.name,
                    kind=BodyKind.SOLID,
                    sweep_dir=s.sweep_dir,
                    thickness=None,
                    shape_brep=brep,
                )
            )
            breps[s.name] = brep
    stats["bodies"] = len(bodies)
    stats["inputs"] = len(plates) + len(solids or [])
    return BuildResult(bodies=bodies, breps=breps, items=items, adjustments=sliver_records, stats=stats)
