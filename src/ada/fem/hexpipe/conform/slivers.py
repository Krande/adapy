"""Micro cells left by an imprint, and the sketch fill of a pair whose imprint failed.

**Micro cells.** An imprint can leave cells below ``partition.sliver_cell`` (1e-9 m3). Each is fused
into the face neighbour it shares the most area with (``sliver_cell_merged``), else removed
(``sliver_cell_removed``); a journal ``skip_crevice`` locator within 2 mm keeps it.

**Sketch fill** (the fallback when the boolean of two touching bodies fails at every fuzzy value,
as done by hand in a CAD system):

1. the contact region is where the cells of the two bodies meet (the union of their box
   intersections); an axis-aligned block is drawn ``conform.fill_pad`` larger and nudged
   (``conform.fill_clear`` steps) until none of its sides lies on a vertex of the cells;
2. the block is partitioned at the planes of the cells' planar faces that cross it. Planes that
   nearly coincide inside the block (``conform.fill_tol``) are ONE plane -- the better-ranked
   body's -- which closes a gap of microns or removes an overlap. Curved faces in the block cut its
   pieces as they are;
3. a piece belongs to the cell its centre lies in (the original cells are the oracle; the
   better-ranked body first); pieces in no cell are excess and go;
4. each cell of the lower-ranked body is rebuilt from its part outside the block and its pieces
   (fused, same domains unified). The better-ranked body's cells stay as they are.

The result is checked (one closed solid per cell, the volume change within
``conform.fill_max_rel``) and recorded (kind ``sketch_fill``); a ``skip_crevice`` locator inside the
block vetoes it. The caller then runs its imprint again on the filled cells.
"""

from __future__ import annotations

import time

import numpy as np

from ada.cad import POINT_IN

from ..geom.facade import Kernel
from . import ALGORITHM_FIELD, ALGORITHMS


def _hit(a, b, pad=0.0) -> bool:
    return not (np.any(a[:3] > b[3:] + pad) or np.any(a[3:] < b[:3] - pad))


def bbox(kernel: Kernel, shape) -> np.ndarray:
    return np.asarray([float(x) for x in kernel.backend.bbox(shape)], float)


def contact_region(kernel: Kernel, own: list, nb: list, reach: float = 1e-4):
    """Union of the box intersections of every (own cell, neighbour cell) pair whose boxes meet, or None."""
    A = [bbox(kernel, x) for x in own]
    B = [bbox(kernel, x) for x in nb]
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    for a in A:
        for b in B:
            if _hit(a, b, reach):
                lo = np.minimum(lo, np.maximum(a[:3], b[:3]) - reach)
                hi = np.maximum(hi, np.minimum(a[3:], b[3:]) + reach)
    if not np.all(np.isfinite(lo)):
        return None
    return lo, np.maximum(hi, lo)


def _nudged_box(kernel: Kernel, lo, hi, cells, pad, clear):
    lo, hi = lo - pad, hi + pad
    coords = [[], [], []]
    for c in cells:
        for p in np.asarray(kernel.backend.vertex_points(c), float).reshape(-1, 3):
            for k in range(3):
                coords[k].append(p[k])
    coords = [np.unique(np.round(np.asarray(v), 7)) for v in coords]
    moved = 0.0
    for k in range(3):
        for side, arr in ((0, lo), (1, hi)):
            for _ in range(12):
                if len(coords[k]) and np.min(np.abs(coords[k] - arr[k])) < clear:
                    arr[k] += (-1.7 if side == 0 else 1.7) * clear
                    moved = max(moved, 1.7 * clear)
                else:
                    break
    return lo, hi, moved


def _canon(n, o):
    n = np.asarray(n, float)
    n = n / np.linalg.norm(n)
    if n[int(np.argmax(np.abs(n)))] < 0:
        n = -n
    return n, float(n @ np.asarray(o, float))


def _plane_of(kernel: Kernel, f):
    """(origin, normal) of a planar face -- also a flat spline face (its vertices and centroid in one
    plane within 1e-6) -- else None."""
    bk = kernel.backend
    pl = bk.face_plane(f)
    if pl is not None:
        return [float(x) for x in pl[0]], [float(x) for x in pl[1]]
    try:
        V = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
        if len(V) < 3:
            return None
        c = V.mean(axis=0)
        n = np.linalg.svd(V - c, full_matrices=False)[2][-1]
        cm = np.asarray([float(x) for x in bk.center_of_mass(f)], float)
        if np.max(np.abs((V - c) @ n)) > 1e-6 or abs((cm - c) @ n) > 1e-6:
            return None
        if str(bk.face_surface_type(f)).lower() in ("cylinder", "cone", "sphere", "torus"):
            return None
        return [float(x) for x in c], [float(x) for x in n]
    except Exception:  # noqa: BLE001 - a face the kernel cannot answer is not a plane
        return None


def _box(kernel: Kernel, lo, hi):
    m = np.eye(4)
    m[:3, 3] = 0.5 * (lo + hi)
    d = hi - lo
    return kernel.backend.transform(kernel.backend.make_box(float(d[0]), float(d[1]), float(d[2])), m)


def sketch_fill(
    kernel: Kernel, own: list, nb: list, own_better: bool, cfg, names=("own", "nb"), vetoed=(), phase="", region=None
):
    """(new own cells, new neighbour cells, record). A cell the block does not reach comes back as it
    is; a cell can come back as more than one solid (``rec["split_cells"]``). On a refusal the new
    cells are None and the record says why. ``cfg``: the :class:`~ada.fem.hexpipe.config.ConformConfig`."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    t0 = time.perf_counter()
    pad, clear, ftol = cfg.fill_pad, cfg.fill_clear, cfg.fill_tol
    t_max = cfg.fill_seconds
    rec = {
        "kind": "sketch_fill",
        ALGORITHM_FIELD: ALGORITHMS["sketch_fill"],
        "bodies": list(names),
        "status": "failed",
        "phase": phase,
        "volume_added": 0.0,
        "volume_removed": 0.0,
        "volume_delta": 0.0,
        "max_move": 0.0,
        "width": None,
    }

    def tick(what):
        rec.setdefault("stages", []).append([what, round(time.perf_counter() - t0, 2)])

    def fail(why, status="failed"):
        rec.update(status=status, reason=why, seconds=round(time.perf_counter() - t0, 2))
        return None, None, rec

    reg = (
        contact_region(kernel, own, nb)
        if region is None
        else (np.asarray(region[0], float), np.asarray(region[1], float))
    )
    if reg is None:
        return fail("the bodies' cells do not meet", "skipped")
    cells = list(own) + list(nb)
    lo, hi, moved = _nudged_box(kernel, reg[0].copy(), reg[1].copy(), cells, pad, clear)
    pb = np.concatenate([lo, hi])
    rec["locator"] = [round(float(x), 6) for x in 0.5 * (lo + hi)]
    rec["box"] = [round(float(x), 6) for x in pb]
    rec["nudged"] = round(float(moved), 6)
    if any(np.all(np.asarray(v, float) >= lo - 2e-3) and np.all(np.asarray(v, float) <= hi + 2e-3) for v in vetoed):
        return fail("vetoed (skip_crevice)", "skipped")
    try:
        P = _box(kernel, lo, hi)
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
        better = [own_better] * len(own) + [not own_better] * len(nb)
        boxes = [bbox(kernel, c) for c in cells]
        inP = [i for i, b in enumerate(boxes) if _hit(b, pb)]
        if not inP:
            return fail("no cell reaches the block", "skipped")
        planes, curved, cfaces = [], set(), []
        for i in sorted(inP, key=lambda i: (0 if better[i] else 1, i)):
            for f in bk.faces(cells[i]):
                fb = bbox(kernel, f)
                if not _hit(fb, pb):
                    continue
                pl = _plane_of(kernel, f)
                if pl is None:
                    curved.add(i)
                    # (a curved face of the lower-ranked body on one of the better-ranked body's, within the
                    # fill tolerance, is that face: left out)
                    if not better[i] and any(
                        b_
                        and np.all(fb[:3] >= ob[:3] - ftol)
                        and np.all(fb[3:] <= ob[3:] + ftol)
                        and bk.distance(f, of) < ftol
                        for of, ob, b_ in cfaces
                    ):
                        rec["curved_merged"] = rec.get("curved_merged", 0) + 1
                        continue
                    if not any(
                        np.max(np.abs(fb - ob)) < 1e-7 and abs(bk.area(f) - bk.area(of)) < 1e-9 for of, ob, _ in cfaces
                    ):
                        cfaces.append((f, fb, better[i]))
                    continue
                n, d = _canon(pl[1], pl[0])
                dist = corners @ n - d
                if dist.min() > -1e-9 or dist.max() < 1e-9:
                    continue  # (the plane does not cross the block)
                planes.append((0 if better[i] else 1, -float(bk.area(f)), n, d, i))
        planes.sort(key=lambda x: (x[0], x[1]))
        reps = []  # [n, d, max move of a member]
        for _, _, n, d, _i in planes:
            for r in reps:
                gap = np.max(np.abs((corners @ n - d) - (corners @ r[0] - r[1])))
                if r[0] @ n > 0.99 and gap < ftol:
                    r[2] = max(r[2], float(gap))
                    break
            else:
                reps.append([n, d, 0.0])
        rec["planes"] = [len(planes), len(reps)]
        tick(f"planes {len(planes)} -> {len(reps)}, curved faces {len(cfaces)}, cells in the block {len(inP)}")
        rec["max_move"] = round(max([r[2] for r in reps] + [0.0]), 7)
        secs = []
        for n, d, _ in reps:
            secs += list(bk.plane_section(P, n * d, n).faces)
        vP = float(bk.volume(P))
        try:
            pcs = list(bk.make_volumes_from_faces(list(bk.faces(P)) + secs, 1e-7)) if secs else [P]
            vpc = [float(bk.volume(x)) for x in pcs]
        except Exception:  # noqa: BLE001 - the volume maker failed: plane by plane below
            pcs, vpc = [], [0.0]
        if not pcs or min(vpc) <= 0 or abs(sum(vpc) - vP) > 1e-6 * vP:
            # (the volume maker lost pieces - planes that nearly meet in a line: one plane at a time)
            pcs = [P]
            for n, d, _ in reps:
                nxt = []
                for x in pcs:
                    sc = list(bk.plane_section(x, n * d, n).faces)
                    if not sc:
                        nxt.append(x)
                        continue
                    got = kernel.backend.fragment([x] + sc, 0.0).images(0)
                    vx = float(bk.volume(x))
                    nxt += got if got and abs(sum(bk.volume(g) for g in got) - vx) <= 1e-9 * vP else [x]
                    if len(nxt) > cfg.fill_max_cells:
                        return fail(f"the block falls into more than {cfg.fill_max_cells} pieces")
                pcs = nxt
            vpc = [float(bk.volume(x)) for x in pcs]
            rec["block_split"] = "plane by plane"
        rec["block_cells"] = len(pcs)
        if len(pcs) > cfg.fill_max_cells:
            return fail(f"the block falls into {len(pcs)} pieces (limit {cfg.fill_max_cells})")
        if min(vpc) <= 0 or abs(sum(vpc) - vP) > 1e-6 * vP:
            return fail(f"the block's partition does not keep its volume ({sum(vpc) - vP:+.3g})")
        tick(f"block cut by the planes: {len(pcs)} pieces")
        if len(cfaces) > cfg.fill_max_curved or len(cfaces) * len(pcs) > cfg.fill_max_work:
            return fail(f"{len(cfaces)} curved faces against {len(pcs)} pieces of the block: too much for a fill")
        if cfaces:
            got = None
            for fz_ in (0.0, 1e-6, 1e-5):
                if time.perf_counter() - t0 > 0.4 * t_max:
                    break
                try:
                    fr = bk.fragment(bk.copy_shapes(pcs) + bk.copy_shapes([x[0] for x in cfaces]), fz_)
                    ks = list(dict.fromkeys(k for i in range(len(pcs)) for k in fr.image_ids(i)))
                    g_ = [fr.pieces[k] for k in ks]
                    vg = [float(bk.volume(x)) for x in g_]
                    if g_ and min(vg) > 0 and abs(sum(vg) - vP) <= 1e-6 * vP:
                        got = g_
                        break
                except Exception:  # noqa: BLE001 - the next fuzzy value
                    pass
            if got is None:
                return fail("the curved faces in the block do not cut its pieces cleanly")
            pcs = got
            rec["block_cells"] = len(pcs)
            rec["curved_faces"] = len(cfaces)
        tick(f"curved cuts: {len(pcs)} pieces")
        cen = np.asarray(kernel.mass_props(pcs).centroids, float).reshape(-1, 3)
        owner = np.full(len(pcs), -1)
        for i in sorted(inP, key=lambda i: (0 if better[i] else 1, i)):
            m = (owner < 0) & np.all(cen >= boxes[i][:3] - 1e-9, axis=1) & np.all(cen <= boxes[i][3:] + 1e-9, axis=1)
            if not m.any():
                continue
            idx = np.nonzero(m)[0]
            for k, s_ in zip(idx, kernel.classify(cells[i], cen[idx], 1e-7)):
                if s_ == POINT_IN:
                    owner[k] = i
        rec["excess_cells"] = int((owner < 0).sum())
        tick("owners")
        new = list(cells)
        added = removed = 0.0
        if time.perf_counter() - t0 > t_max:
            return fail(f"over its {t_max:g} s budget after the block's partition")
        for i in sorted(inP, key=lambda i: (0 if better[i] else 1, i)):
            if better[i] and region is None and not cfg.fill_both:
                continue  # (the better-ranked body's planes are the reference the other is rebuilt onto)
            v0 = float(bk.volume(cells[i]))
            out = [x for x in bk.solids(bk.boolean(BoolOpEnum.DIFFERENCE, cells[i], P)) if bk.volume(x) > 1e-14]
            ins = [pcs[k] for k in np.nonzero(owner == i)[0]]
            parts = out + ins
            nm = names[0 if i < len(own) else 1]
            if not parts:
                if v0 <= cfg.fill_lost and not better[i]:
                    removed += v0
                    rec["lost_cells"] = rec.get("lost_cells", 0) + 1
                    new[i] = []
                    continue
                return fail(f"cell {i} of {nm} is lost in the block")
            acc, rest = parts[0], parts[1:]
            guard = 0
            while rest and guard < 4 * len(parts) + 8:  # (fuse what touches first; a part that shares nothing waits)
                guard += 1
                if time.perf_counter() - t0 > t_max:
                    return fail(f"over its {t_max:g} s budget while fusing the cells back")
                p_ = rest.pop(0)
                u = bk.fuse_unify(acc, p_)
                if u is None:
                    rest.append(p_)
                    if guard > 2 * len(parts) + 4 and len(rest) == 1:
                        break
                    continue
                acc = u
            extra = []
            for p_ in rest:  # (a part that does not fuse back: a crumb goes, a real part stays a cell of its own)
                vp = float(bk.volume(p_))
                if vp < max(1e-9, 1e-4 * v0):
                    rec["crumbs"] = rec.get("crumbs", 0) + 1
                elif bk.shell_closed(p_):
                    extra.append(p_)
                else:
                    return fail(f"cell {i} of {nm}: a part does not fuse back and is not a closed solid")
            v1 = float(bk.volume(acc)) + sum(float(bk.volume(p_)) for p_ in extra)
            if v1 <= 0 or not bk.shell_closed(acc) or float(bk.volume(acc)) <= 0 or not bk.is_valid(acc):
                return fail(f"cell {i}: the refilled cell is not a valid closed solid")
            if extra:
                rec["split_cells"] = rec.get("split_cells", 0) + len(extra)
            if abs(v1 - v0) > cfg.fill_max_rel * v0 + ftol * float(bk.area(cells[i])) + 1e-12:
                return fail(f"cell {i}: volume {v0:.6g} -> {v1:.6g} (more than {cfg.fill_max_rel:g})")
            added += max(v1 - v0, 0.0)
            removed += max(v0 - v1, 0.0)
            new[i] = [acc] + extra
        rec.update(
            status="applied",
            volume_added=round(added, 12),
            volume_removed=round(removed, 12),
            volume_delta=round(added - removed, 12),
            added_volume=round(added, 12),
            cells=len(inP),
            curved_cells=len(curved),
            seconds=round(time.perf_counter() - t0, 2),
            reason="the boolean of the two bodies failed at every fuzzy value",
        )

        def flat(L):
            return [y for x in L for y in (x if isinstance(x, list) else [x])]

        return flat(new[: len(own)]), flat(new[len(own) :]), rec
    except Exception as exc:  # noqa: BLE001 - a kernel failure is a refusal, recorded
        return fail(f"{type(exc).__name__}: {exc}"[:200])


def remove_micro_cells(kernel: Kernel, state, cur: list, body: str, phase: str, cfg, vetoed=(), st=None) -> list:
    """The micro cells (volume below ``cfg.partition.sliver_cell``) of ``cur`` merged into the face
    neighbour sharing the most area with them, or removed; a ``skip_crevice`` locator within 2 mm keeps
    one. Returns the cells left (ids). Records go to ``st["sliver_cells"]``."""
    pc = cfg.partition
    st = {} if st is None else st
    mass = {t: state.volume(t) for t in cur}
    micro = [t for t in cur if mass[t] < pc.sliver_cell]
    normal = [t for t in cur if mass[t] >= pc.sliver_cell]
    for t in micro if normal else []:
        m_ = mass[t]
        loc = [float(x) for x in state.centroid(t)]
        base = {"bodies": [body], "locator": [round(x, 6) for x in loc], "volume": float(m_), "phase": phase}
        if any(np.linalg.norm(np.asarray(v, float) - loc) < 2e-3 for v in vetoed):
            normal.append(t)
            st.setdefault("sliver_cells", []).append(
                dict(
                    base,
                    kind="sliver_cell_removed",
                    **{ALGORITHM_FIELD: ALGORITHMS["sliver_cell_removed"]},
                    volume_delta=0.0,
                    max_move=0.0,
                    status="skipped",
                    reason="vetoed (skip_crevice)",
                )
            )
            continue
        kind = "sliver_cell_removed"
        if pc.sliver_merge:
            try:
                nset = set(normal)
                area = {v: a for v, a in state.shared_face_area(t).items() if v in nset}
                if area:
                    nb = max(area, key=area.get)
                    vn = state.volume(nb)
                    fu = kernel.backend.fuse_unify(state.shape(nb), state.shape(t))
                    if fu is not None and abs(kernel.backend.volume(fu) - vn - m_) <= 1e-6 * vn + 1e-12:
                        nid = state.add(fu)  # (the fused copy is a new cell, numbered after the others)
                        state.remove(t)
                        state.remove(nb)
                        normal = [nid if x == nb else x for x in normal]
                        kind = "sliver_cell_merged"
            except Exception:  # noqa: BLE001 - not merged: removed below
                pass
        st.setdefault("sliver_cells", []).append(
            dict(
                base,
                kind=kind,
                **{ALGORITHM_FIELD: ALGORITHMS[kind]},
                volume_delta=0.0 if kind == "sliver_cell_merged" else -float(m_),
                max_move=round(float(m_) ** (1.0 / 3.0), 7),
                status="applied",
            )
        )
    if normal:
        keep = set(normal)
        for t in cur:
            if t not in keep and state.has(t):
                state.remove(t)
        return normal
    return list(cur)


def merge_wafer_cells(
    kernel: Kernel,
    state,
    body: str,
    d,
    cfg,
    st: dict | None = None,
    *,
    wafer_thickness: float = 1.0e-3,
    capless_thickness: float = 3.0e-3,
    capless_max_vol: float = 1.0e-5,
) -> int:
    """Merge razor-thin grazing wafers (``vol / max_shared_area < wafer_thickness``) and tiny
    capless wedges along ``d`` back into their largest-shared-face same-body neighbour whenever
    ``fuse_unify`` preserves volume and yields a valid sweepable cell. Returns the number merged."""
    from ..classify.prism import analyse
    from ..classify.topology import from_shapes

    pc = cfg.partition
    if not pc.sliver_merge or len(state.ids()) < 2:
        return 0
    bk = kernel.backend
    st = {} if st is None else st
    m2o = int(getattr(pc, "many_to_one_cap", 0))
    du = None if d is None else np.asarray(d, float)
    if du is not None:
        dn = float(np.linalg.norm(du))
        du = du / dn if dn > 1e-12 else None

    merged = 0
    for _pass in range(4):
        ids = sorted(state.ids(), key=lambda c: state.volume(c))
        if len(ids) < 2:
            break
        progress = False
        for cid in ids:
            if not state.has(cid):
                continue
            vol = float(state.volume(cid))
            areas = state.shared_face_area(cid)
            if not areas:
                continue
            nb = max(areas, key=areas.get)
            max_a = float(areas[nb])
            if max_a <= 1e-12 or not state.has(nb):
                continue
            mean_t = vol / max_a
            is_wafer = mean_t < wafer_thickness
            is_capless = False
            if not is_wafer and du is not None and mean_t < capless_thickness and vol < capless_max_vol:
                try:
                    pr = analyse(from_shapes(kernel, [state.shape(cid)], [0]), 0, du, many_to_one_cap=m2o)
                    is_capless = not pr.bottom or not pr.top
                except Exception:  # noqa: BLE001
                    is_capless = False
            if not is_wafer and not is_capless:
                continue
            vnb = float(state.volume(nb))
            try:
                fu = bk.fuse_unify(state.shape(nb), state.shape(cid))
            except Exception:  # noqa: BLE001
                continue
            if fu is None:
                continue
            try:
                vfu = float(bk.volume(fu))
                if not bk.is_valid(fu) or abs(vfu - vnb - vol) > 1e-6 * max(vnb, vol) + 1e-12:
                    continue
                if du is not None:
                    pr_fu = analyse(from_shapes(kernel, [fu], [0]), 0, du, many_to_one_cap=m2o)
                    if not pr_fu.caps_match:
                        continue
            except Exception:  # noqa: BLE001
                continue
            loc = [round(float(x), 6) for x in state.centroid(cid)]
            state.add(fu)
            state.remove(cid)
            state.remove(nb)
            merged += 1
            progress = True
            st.setdefault("sliver_cells", []).append(
                {
                    "bodies": [body],
                    "locator": loc,
                    "volume": vol,
                    "phase": "sweep",
                    "kind": "sliver_cell_merged",
                    ALGORITHM_FIELD: ALGORITHMS["sliver_cell_merged"],
                    "volume_delta": 0.0,
                    "max_move": round(float(mean_t), 7),
                    "status": "applied",
                    "reason": "wafer" if is_wafer else "capless_wedge",
                }
            )
            break
        if not progress:
            break
    return merged
