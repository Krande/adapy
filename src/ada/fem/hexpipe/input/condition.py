"""Input body conditioning behind :class:`~ada.fem.hexpipe.geom.facade.Kernel`:
tolerance refresh, junk-solid removal, self sketch-fill of left-over tolerances, and uniting a
body's own overlapping solids.
"""

from __future__ import annotations

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..config import HexPipeConfig
from ..conform.slivers import bbox, sketch_fill
from ..geom.facade import Kernel


def _hit(a: np.ndarray, b: np.ndarray, pad: float = 0.0) -> bool:
    return not (np.any(a[:3] > b[3:] + pad) or np.any(a[3:] < b[:3] - pad))


def join_split(kernel: Kernel, solid, tolerance: float = 1e-7):
    """``(solid, joined)``: the solid with the faces and edges a boolean left split joined again (see
    :mod:`ada.cad.unify`), and how many edges fewer it has. The mesher would have to put nodes along every
    such seam, on one end of a body and not on the other. The solid as given when it has none, or when the
    kernel cannot do it."""
    bk = kernel.backend
    try:
        new = bk.unify_same_domain(solid, tolerance)
        if new is solid:
            return solid, 0
        if not (bk.is_valid(new) and bk.shell_closed(new)):
            return solid, 0
        return new, len(bk.edges(solid)) - len(bk.edges(new))
    except (NotImplementedError, ValueError, RuntimeError):
        return solid, 0


def condition_inputs(
    kernel: Kernel,
    breps: dict[str, str],
    cfg: HexPipeConfig | None = None,
    vetoed=(),
) -> tuple[dict[str, str], list[dict]]:
    """Condition input bodies before the fuse: tighten left-over tolerances, drop micro/degenerate
    solids, optionally self-fill bad-tolerance regions, and unite a body's own overlapping solids."""
    cfg = cfg or HexPipeConfig()
    rc, cc = cfg.reconstruct, cfg.conform
    bk = kernel.backend
    tmax = rc.condition_tol_max
    tbad = rc.condition_tol_bad
    micro = rc.condition_micro
    thin = rc.condition_sliver
    out: dict[str, str] = {}
    recs: list[dict] = []

    for s, b in breps.items():
        try:
            sol = kernel.cells_from_brep(b)
        except Exception:  # noqa: BLE001
            try:
                raw = bk.deserialize_brep(b)
                sol = bk.solids(raw) or [raw]
            except Exception:  # noqa: BLE001
                out[s] = b
                continue
        nm = s.split("_")[-1]
        keep: list = []
        changed = False
        for x in sol:
            v = float(bk.volume(x))
            if v > 0:
                loc = [round(float(q), 6) for q in bk.center_of_mass(x)]
            else:
                bb = bbox(kernel, x)
                loc = [round(float(q), 6) for q in 0.5 * (bb[:3] + bb[3:])]
            veto = any(np.linalg.norm(np.asarray(q, float) - loc) < 2e-3 for q in vetoed)
            base = {"bodies": [nm], "locator": loc, "volume": v, "width": None, "added_volume": 0.0, "phase": "inputs"}
            if v < micro and len(sol) > 1:
                if veto:
                    recs.append(
                        {
                            **base,
                            "kind": "sliver_cell_removed",
                            "status": "skipped",
                            "reason": "vetoed (skip_crevice)",
                            "volume_delta": 0.0,
                            "max_move": 0.0,
                        }
                    )
                    keep.append(x)
                else:
                    recs.append(
                        {
                            **base,
                            "kind": "sliver_cell_removed",
                            "status": "applied",
                            "reason": "an input solid below the micro volume",
                            "volume_delta": -v,
                            "max_move": round(max(v, 0.0) ** (1.0 / 3.0), 7),
                        }
                    )
                    changed = True
                continue
            t0 = float(bk.max_tolerance(x))
            if t0 > tmax:
                try:
                    y, t1 = bk.tighten_tolerance(x, 1e-7)
                    ok = (
                        bk.is_valid(y)
                        and bk.shell_closed(y)
                        and abs(float(bk.volume(y)) - v) <= 1e-9 * max(v, 1e-12)
                        and t1 < t0
                    )
                except (NotImplementedError, Exception):  # noqa: BLE001
                    ok, t1, y = False, t0, x
                if ok and t1 > 1e-4 and v < 1e-6 and len(sol) > 1 and not veto:
                    recs.append(
                        {
                            **base,
                            "kind": "sliver_cell_removed",
                            "status": "applied",
                            "volume_delta": -v,
                            "max_move": round(v ** (1.0 / 3.0), 7),
                            "reason": f"a degenerate input solid: tolerance {t1:.3g} on a volume of {v:.3g}",
                            "tolerance": [t0, t1],
                        }
                    )
                    changed = True
                    continue
                if not ok and t0 > 1e-4 and v < 1e-6 and len(sol) > 1 and not veto:
                    recs.append(
                        {
                            **base,
                            "kind": "sliver_cell_removed",
                            "status": "applied",
                            "volume_delta": -v,
                            "max_move": round(v ** (1.0 / 3.0), 7),
                            "reason": f"a degenerate input solid: tolerance {t0:.3g} on a volume of {v:.3g}",
                            "tolerance": [t0, t0],
                        }
                    )
                    changed = True
                    continue
                if ok:
                    x = y
                    changed = True
                tc = t1 if ok else t0
                if tc > tbad and cc.self_fill and not veto:
                    try:
                        thr = min(1e-4, 0.5 * tc)
                        lo_, hi_ = np.full(3, np.inf), np.full(3, -np.inf)
                        for f in bk.faces(x):
                            if float(bk.max_tolerance(f)) > thr:
                                Vf = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
                                if len(Vf):
                                    lo_ = np.minimum(lo_, Vf.min(axis=0))
                                    hi_ = np.maximum(hi_, Vf.max(axis=0))
                        if np.all(np.isfinite(lo_)):
                            na_, _, fr = sketch_fill(
                                kernel,
                                [x],
                                [],
                                True,
                                cc,
                                names=(s, s),
                                vetoed=vetoed,
                                phase="inputs",
                                region=(lo_, hi_),
                            )
                            fr["bodies"] = [nm]
                            if na_ is not None and len(na_) != 1:
                                fr.update(status="failed", fixed=False, reason="the refilled body fell apart")
                            elif na_ is not None:
                                z, t2 = bk.tighten_tolerance(na_[0], 1e-7)
                                okz = bk.is_valid(z) and bk.shell_closed(z)
                                if okz and t2 < 0.5 * tc:
                                    fr.update(
                                        tolerance=[tc, t2],
                                        fixed=True,
                                        reason="the body's own geometry was off there (left-over tolerance): region refilled",
                                    )
                                    x, ok, t1, changed = z, True, t2, True
                                else:
                                    fr.update(
                                        status="failed",
                                        fixed=False,
                                        reason=f"the refilled body is not better (tolerance {tc:.3g} -> {t2:.3g}, valid {okz})",
                                    )
                            recs.append(fr)
                    except Exception as exc:  # noqa: BLE001
                        recs.append(
                            {
                                **base,
                                "kind": "sketch_fill",
                                "status": "failed",
                                "reason": f"{type(exc).__name__}: {exc}"[:160],
                                "volume_delta": 0.0,
                                "max_move": 0.0,
                            }
                        )
                recs.append(
                    {
                        **base,
                        "kind": "tolerance_refresh",
                        "status": "applied" if ok else "failed",
                        "volume_delta": 0.0,
                        "max_move": 0.0,
                        "tolerance": [t0, t1],
                        "reason": (
                            "tolerances recomputed from the geometry"
                            if ok
                            else "the solid does not stay valid with tighter tolerances: kept as it is"
                        ),
                    }
                )
            keep.append(x)

        # optional sliver-solid union
        k = 0
        while thin > 0 and len(keep) > 1 and k < len(keep):
            bk_box = bbox(kernel, keep[k])
            if float(np.min(bk_box[3:] - bk_box[:3])) >= thin:
                k += 1
                continue
            vk = float(bk.volume(keep[k]))
            loc = [round(float(q), 6) for q in bk.center_of_mass(keep[k])]
            done = False
            if not any(np.linalg.norm(np.asarray(q, float) - loc) < 2e-3 for q in vetoed):
                for j in sorted(range(len(keep)), key=lambda idx: -float(bk.volume(keep[idx]))):
                    if j == k or not _hit(bbox(kernel, keep[j]), bk_box, 1e-6):
                        continue
                    u = bk.fuse_unify(keep[j], keep[k])
                    if u is not None and bk.is_valid(u) and bk.shell_closed(u):
                        keep[j] = u
                        keep.pop(k)
                        changed = True
                        done = True
                        recs.append(
                            {
                                "bodies": [nm],
                                "locator": loc,
                                "kind": "sliver_cell_merged",
                                "status": "applied",
                                "volume_delta": 0.0,
                                "max_move": 0.0,
                                "reason": f"thin input solid ({vk:.3g} m3) fused into neighbouring solid",
                            }
                        )
                        break
            if not done:
                k += 1

        # unite a body's own overlapping solids
        if rc.unite_overlaps and len(keep) > 1:
            merged = True
            while merged and len(keep) > 1:
                merged = False
                for i in range(len(keep)):
                    bi = bbox(kernel, keep[i])
                    for j in range(i + 1, len(keep)):
                        if not _hit(bi, bbox(kernel, keep[j]), 1e-7):
                            continue
                        try:
                            cm = bk.boolean(BoolOpEnum.INTERSECTION, keep[i], keep[j])
                            if float(bk.volume(cm)) <= 1e-12:
                                continue
                            u = bk.fuse_unify(keep[i], keep[j])
                            if u is None:
                                u = bk.boolean(BoolOpEnum.UNION, keep[i], keep[j])
                            us = bk.solids(u) or [u]
                            if len(us) == 1 and bk.is_valid(us[0]) and bk.shell_closed(us[0]):
                                keep[i] = us[0]
                                keep.pop(j)
                                changed = True
                                merged = True
                                recs.append(
                                    {
                                        "bodies": [nm],
                                        "kind": "solids_united",
                                        "status": "applied",
                                        "volume_delta": 0.0,
                                        "max_move": 0.0,
                                        "reason": "body's own overlapping solids united",
                                    }
                                )
                                break
                        except Exception:  # noqa: BLE001
                            pass
                    if merged:
                        break

        out[s] = (kernel.cells_to_brep(keep) if len(keep) > 1 else bk.serialize(keep[0])) if (changed and keep) else b
    return out, recs


def condition_solid(
    kernel: Kernel,
    name: str,
    brep: str,
    cfg: HexPipeConfig | None = None,
    *,
    vetoed=(),
    refused: bool = False,
) -> tuple[str, dict | None]:
    """A solid as the partition takes it: ``(brep, record)``. One whose tolerance is above
    ``condition_tol_max`` is conditioned (:func:`condition_inputs`) when that gives a valid body of the
    same volume and a smaller tolerance; the record is None when there was nothing to do. ``refused``: the
    user vetoed it, which is recorded and nothing done."""
    cfg = cfg or HexPipeConfig()
    bk = kernel.backend
    h0 = bk.deserialize_brep(brep)
    if float(bk.max_tolerance(h0)) <= cfg.reconstruct.condition_tol_max:
        return brep, None
    if refused:
        return brep, {
            "kind": "solid_conditioned",
            "status": "vetoed",
            "bodies": [name],
            "max_move": 0.0,
            "volume_delta": 0.0,
            "locator": None,
            "why": "vetoed by the user (not applied): conditioning of the solid",
        }
    new = brep
    try:
        done, recs = condition_inputs(kernel, {name: brep}, cfg, vetoed=vetoed)
        new = done[name]
        h1 = bk.deserialize_brep(new)
        dv = float(bk.volume(h1)) - float(bk.volume(h0))
        ok = (
            bk.is_valid(h1)
            and abs(dv) <= 5e-3 * float(bk.volume(h0))
            and float(bk.max_tolerance(h1)) < float(bk.max_tolerance(h0))
        )
    except Exception as exc:  # noqa: BLE001
        ok, dv, recs, h1 = False, 0.0, [{"kind": "error", "why": f"{type(exc).__name__}: {exc}"[:120]}], h0
    steps = ", ".join(sorted({str(r.get("kind")) + ("/" + str(r["status"]) if r.get("status") else "") for r in recs}))
    record = {
        "kind": "solid_conditioned",
        **({} if ok else {"status": "failed"}),
        "bodies": [name],
        "max_move": 0.0,
        "volume_delta": dv if ok else 0.0,
        "locator": list(map(float, bk.center_of_mass(h0))),
        "why": (
            f"tolerance {bk.max_tolerance(h0):.2e} -> {bk.max_tolerance(h1):.2e}, "
            f"faces {len(bk.faces(h0))} -> {len(bk.faces(h1))}, dV {dv * 1e6:+.3f} cm3; steps: {steps}"
        ),
    }
    return (new if ok else brep), record
