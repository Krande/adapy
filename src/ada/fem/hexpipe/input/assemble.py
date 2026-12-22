"""One-part assembly: exact general fuse of all reconstructed bodies into one shared-face part,
with pre-fuse tolerance tightening, kink trim, layer split, overlap resolution, degenerate-cell
removal, ownership assignment, and manifold/contact checks.

All geometry operations run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.
"""

from __future__ import annotations

import time

import numpy as np

from ..config import HexPipeConfig
from ..geom.facade import Kernel
from .condition import join_split
from .overlaps import drop_degenerate_cells, kink_trim, layer_split, resolve_overlaps
from .snaps import ReconstructState, short_name
from .solid_align import align_end_faces_to_neighbors


def _micro_edges(bk, cell, lim: float) -> list:
    if lim <= 0:
        return []
    return [ei for ei in bk.edge_infos(cell) if ei.length < lim]


def single_part(
    kernel: Kernel,
    bodies: dict[str, str],
    cfg: HexPipeConfig | None = None,
    *,
    meta: dict | None = None,
    state: ReconstructState | None = None,
    resolve: bool | None = None,
    resolved_out: dict[str, str] | None = None,
) -> tuple[list, dict[str, list[int]], dict[str, str], dict, list[dict]]:
    """Fuse all bodies into one shared-face part.

    Returns ``(cells, by_body_indices, cell_breps, checks, overlap_adjustments)``.
    """
    cfg = cfg or HexPipeConfig()
    rc = cfg.reconstruct
    bk = kernel.backend
    do_resolve = rc.resolve_overlaps if resolve is None else resolve
    meta = meta or {}
    names = list(bodies)
    shp: list = []
    argn: list[str] = []
    tight: list[dict] = []
    ovcut: list[dict] = []

    for n in names:
        raw = bk.deserialize_brep(bodies[n])
        for s0 in bk.solids(raw) or ([raw] if bk.shape_type(raw) == "solid" else []):
            t0_ = float(bk.max_tolerance(s0))
            if t0_ > rc.condition_tol_max:
                try:
                    s1, t1_ = bk.tighten_tolerance(s0, 1e-7)
                    ok = bk.is_valid(s1) and bk.shell_closed(s1)
                    tight.append(
                        {
                            "body": short_name(n),
                            "tol_before": t0_,
                            "tol_after": float(t1_),
                            "valid": bool(ok),
                            "dv": float(bk.volume(s1)) - float(bk.volume(s0)),
                        }
                    )
                    if ok:
                        s0 = s1
                except (NotImplementedError, Exception):  # noqa: BLE001
                    pass
            shp.append(s0)
            argn.append(n)

    if do_resolve and state is not None and state.kink_trims:
        kink_trim(kernel, shp, argn, state, ovcut)

    v_in = {n: 0.0 for n in names}
    for n, s in zip(argn, shp):
        v_in[n] += float(bk.volume(s))

    # faces and edges a boolean left split: joined before the bodies imprint each other
    split_joined: dict[str, int] = {}

    def _join_split(shapes: list, owners: list[str]) -> list:
        out = []
        for s_, n_ in zip(shapes, owners):
            s_, k_ = join_split(kernel, s_)
            if k_:
                split_joined[short_name(n_)] = split_joined.get(short_name(n_), 0) + k_
            out.append(s_)
        return out

    if do_resolve:
        shp = _join_split(shp, argn)

    t0 = time.perf_counter()
    if do_resolve and rc.layers:
        shp, argn = layer_split(kernel, shp, argn, meta, cfg, state, ovcut)

    fr = bk.fragment(shp, rc.fuse_fuzzy)
    cells = list(fr.pieces)
    per_arg = [fr.image_ids(i) for i in range(len(argn))]

    if do_resolve:
        shp, argn, changed = resolve_overlaps(kernel, shp, argn, cells, per_arg, v_in, meta, cfg, state, ovcut)
        if changed:
            # Unify coplanar/coaxial split faces left behind by overlap boolean cuts so phantom
            # seam edges (e.g. an 8 um split seam adjacent to another body) do not enter partitioning.
            unify_fn = getattr(bk, "unify_coplanar_faces", None)
            if unify_fn is not None:
                for i_u, s_u in enumerate(shp):
                    try:
                        n_f0 = len(bk.faces(s_u))
                        su = unify_fn(s_u)
                        if (
                            len(bk.faces(su)) < n_f0
                            and bk.is_valid(su)
                            and bk.shell_closed(su)
                            and abs(float(bk.volume(su)) - float(bk.volume(s_u)))
                            <= 1e-7 * max(float(bk.volume(s_u)), 1e-12)
                        ):
                            shp[i_u] = su
                    except Exception:  # noqa: BLE001
                        pass
            shp = _join_split(shp, argn)
            # Align any kink/butt seams newly exposed after overlap trimming (e.g. plate-to-solid kinks).
            by_cnt: dict[str, int] = {}
            for n_ in argn:
                by_cnt[n_] = by_cnt.get(n_, 0) + 1
            single_idx = {n_: i for i, n_ in enumerate(argn) if by_cnt[n_] == 1}
            if len(single_idx) >= 2:
                post_map = {n_: bk.serialize(shp[i]) for n_, i in single_idx.items()}
                post_before = dict(post_map)
                post_recs: list[dict] = []
                align_end_faces_to_neighbors(kernel, post_map, post_recs)
                if post_recs:
                    for n_, br_ in post_map.items():
                        if br_ != post_before[n_]:
                            shp[single_idx[n_]] = bk.deserialize_brep(br_)
                    ovcut.extend(post_recs)
        if resolved_out is not None:
            by_res: dict[str, list] = {}
            for s_, n_ in zip(shp, argn):
                by_res.setdefault(n_, []).append(s_)
            for n_, sols_ in by_res.items():
                resolved_out[n_] = kernel.cells_to_brep(sols_) if len(sols_) > 1 else bk.serialize(sols_[0])
        if changed:
            fr = bk.fragment(shp, rc.fuse_fuzzy)
            cells = list(fr.pieces)
            per_arg = [fr.image_ids(i) for i in range(len(argn))]
        cells, per_arg = drop_degenerate_cells(kernel, cells, per_arg, argn, state, ovcut)

    tf = time.perf_counter() - t0
    owner: dict[int, str] = {}
    shared_pieces: list[tuple[int, str, str]] = []
    for i, n in enumerate(argn):
        for j in per_arg[i]:
            if j in owner and owner[j] != n:
                o = owner[j]
                shared_pieces.append((j, o, n))
                ma, mb = meta.get(n), meta.get(o)
                if ma and mb and abs(abs(float(np.dot(ma[0], mb[0]))) - 1.0) < rc.par and abs(ma[1] - mb[1]) > 1e-6:
                    if ma[1] > mb[1]:
                        owner[j] = n
                elif v_in[n] > v_in[o]:
                    owner[j] = n
            else:
                owner.setdefault(j, n)

    by: dict[str, list[int]] = {n: [] for n in names}
    for j, n in owner.items():
        by[n].append(j)

    micro_count = sum(len(_micro_edges(bk, c, rc.micro_edge)) for c in cells) if rc.micro_edge > 0 else 0
    vol = [float(bk.volume(c)) for c in cells]
    chk: dict = {
        "micro_edges": {"limit": rc.micro_edge, "after_fuse": micro_count, "in_part": micro_count},
        "fuse_seconds": round(tf, 2),
        "cells": len(cells),
        "inputs": len(names),
        "tolerance_refresh": tight,
        "split_edges_joined": split_joined,
        "open_shells": [[j, short_name(owner.get(j, "?"))] for j, c in enumerate(cells) if not bk.shell_closed(c)],
        "invalid_cells": [
            [j, short_name(owner.get(j, "?")), float(bk.max_tolerance(c))]
            for j, c in enumerate(cells)
            if not bk.is_valid(c)
        ],
        "negative_or_tiny": [[j, short_name(owner.get(j, "?")), v] for j, v in enumerate(vol) if v < 1e-9],
        "max_tolerance": max((float(bk.max_tolerance(c)) for c in cells), default=0.0),
        "overlap_pieces": [
            {"cell": j, "bodies": [short_name(a), short_name(b)], "volume": vol[j]} for j, a, b in shared_pieces
        ],
        "volume_sum_inputs": sum(v_in.values()),
        "volume_part": sum(vol),
    }
    ov = sum(vol[j] for j, _, _ in shared_pieces) - sum(o_.get("volume_delta") or 0.0 for o_ in ovcut)
    chk["overlap_cuts"] = list(ovcut)
    chk["volume_expected"] = chk["volume_sum_inputs"] - ov
    chk["volume_error"] = chk["volume_part"] - chk["volume_expected"]

    def ekey(e):
        pts = sorted(tuple(round(float(v) * 1e6) for v in p) for p in bk.vertex_points(e))
        cm = bk.center_of_mass(e)
        return tuple(pts) + (round(float(cm[0]) * 1e6), round(float(cm[2]) * 1e6))

    fs: dict[int, set[int]] = {}
    es: dict[tuple, set[int]] = {}
    fcnt: dict[int, int] = {}
    fobj: dict[int, object] = {}
    for j, c in enumerate(cells):
        for f in bk.faces(c):
            fid = bk.face_id(f)
            if fid is None:
                fid = id(f)
            fs.setdefault(fid, set()).add(j)
            fcnt[fid] = fcnt.get(fid, 0) + 1
            fobj[fid] = f
        for e in bk.edges(c):
            es.setdefault(ekey(e), set()).add(j)

    fpairs = {tuple(sorted((a, b))) for s in fs.values() for a in s for b in s if a != b}
    epairs = {tuple(sorted((a, b))) for s in es.values() for a in s for b in s if a != b}
    chk["shared_faces"] = sum(1 for s in fs.values() if len(s) == 2)
    chk["faces_in_3plus_cells"] = sum(1 for s in fs.values() if len(s) > 2)
    chk["cell_pairs_edge_without_face"] = len(epairs - fpairs)
    chk["faces_twice_in_one_cell"] = [
        {"cell": next(iter(s)), "body": short_name(owner[next(iter(s))])}
        for fid, s in fs.items()
        if len(s) == 1 and fcnt[fid] > 1
    ]

    ecount: dict[tuple, int] = {}
    eobj: dict[tuple, tuple] = {}
    for fid, s in fs.items():
        if fcnt[fid] == 1:
            for e in bk.edges(fobj[fid]):
                k = ekey(e)
                ecount[k] = ecount.get(k, 0) + 1
                eobj[k] = (e, s)
    nm = []
    for k, n_ in ecount.items():
        if n_ not in (0, 2):
            e, _ = eobj[k]
            cs_ = sorted(es.get(k, []))
            nm.append(
                {
                    "faces": n_,
                    "points": [list(map(float, p)) for p in bk.vertex_points(e)],
                    "cells": cs_,
                    "bodies": sorted({short_name(owner[j]) for j in cs_}),
                }
            )
    bc: dict[str, list] = {}
    for fid, s in fs.items():
        ow = sorted({short_name(owner[j]) for j in s})
        if len(ow) == 2:
            d = bc.setdefault("|".join(ow), [0, 0.0])
            d[0] += 1
            d[1] += float(bk.area(fobj[fid]))
    chk["body_contacts"] = bc
    chk["seam_edges"] = sum(1 for d in nm if d["faces"] == 1 and len(d["cells"]) == 1)
    chk["non_manifold_edges"] = [d for d in nm if not (d["faces"] == 1 and len(d["cells"]) == 1)]
    try:
        comp = bk.non_manifold_merge(cells, 1e-7, True) if cells else None
        chk["compound_valid"] = bool(bk.is_valid(comp)) if comp is not None else True
    except Exception as exc:  # noqa: BLE001
        chk["compound_valid"] = f"{type(exc).__name__}: {exc}"[:120]
    chk["by_plate"] = {
        short_name(n): [len(by[n]), round(sum(vol[j] for j in by[n]), 7), round(v_in[n], 7)] for n in names
    }

    cellbreps: dict[str, str] = {}
    for n, js in by.items():
        if not js:
            continue
        cellbreps[n] = kernel.cells_to_brep([cells[j] for j in js]) if len(js) > 1 else bk.serialize(cells[js[0]])

    return cells, by, cellbreps, chk, ovcut
