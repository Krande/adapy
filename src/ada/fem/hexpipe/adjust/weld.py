"""Weld and grind ("clay"): two angled plates that meet at a small gap, step or overlap are
extended into each other, united and scraped back to the envelope of their outer cap planes, so
the joint becomes a clean kink.

All geometry operations run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.
"""

from __future__ import annotations

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel


def _frame(d: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    u = np.cross(d, [1.0, 0.0, 0.0] if abs(d[0]) < 0.9 else [0.0, 1.0, 0.0])
    u /= np.linalg.norm(u)
    return u, np.cross(d, u)


def _parallelepiped(bk, o: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray):
    """A parallelepiped from corner ``o`` along vectors ``a``, ``b``, ``c``."""
    pts = [tuple(float(v) for v in x) for x in (o, o + a, o + a + b, o + b)]
    loop = [(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    face = bk.face_from_loops([loop])
    return bk.extrude(face, tuple(float(v) for v in c))


def halfspace_box(bk, point, normal, big: float):
    """A large box on the ``+normal`` side of the plane ``(point, normal)``."""
    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    u, v = _frame(n)
    o = np.asarray(point, float) - u * big - v * big
    return _parallelepiped(bk, o, 2.0 * big * u, 2.0 * big * v, n * big)


def _solids_of(bk, brep: str) -> list:
    s = bk.deserialize_brep(brep)
    return bk.solids(s) or ([s] if bk.shape_type(s) == "solid" else [])


def _verts(bk, solids: list) -> np.ndarray:
    pts = [np.asarray(bk.vertex_points(s), float).reshape(-1, 3) for s in solids]
    return np.vstack(pts) if pts else np.zeros((0, 3))


def _union_all(bk, shapes: list) -> list:
    if not shapes:
        return []
    acc = shapes[0]
    for s in shapes[1:]:
        u = bk.fuse_unify(acc, s)
        acc = u if u is not None else bk.boolean(BoolOpEnum.UNION, acc, s)
    return bk.solids(acc) or [acc]


def _intersect_all(bk, shapes: list, tool) -> list:
    out = []
    for s in shapes:
        res = bk.boolean(BoolOpEnum.INTERSECTION, s, tool)
        out += [x for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else [])) if bk.volume(x) > 1e-15]
    return out


def weld_grind(kernel: Kernel, brep_a: str, d_a, brep_b: str, d_b, gap: float | None = None) -> tuple[str, dict]:
    """The welded and ground body of plates A and B (sweep directions ``d_a``, ``d_b``) as BREP,
    and a record (volumes before/after, gap filled, scraped)."""
    bk = kernel.backend
    da = np.asarray(d_a, float)
    da /= np.linalg.norm(da)
    db = np.asarray(d_b, float)
    db /= np.linalg.norm(db)
    A = _solids_of(bk, brep_a)
    B = _solids_of(bk, brep_b)
    va = sum(float(bk.volume(s)) for s in A)
    vb = sum(float(bk.volume(s)) for s in B)
    pa = _verts(bk, A)
    pb = _verts(bk, B)
    a0, a1 = float((pa @ da).min()), float((pa @ da).max())
    b0, b1 = float((pb @ db).min()), float((pb @ db).max())
    g = gap if gap is not None else max(a1 - a0, b1 - b0)
    ca, cb = pa.mean(0), pb.mean(0)
    allp = np.vstack([pa, pb])
    big = 4.0 * float(np.linalg.norm(allp.max(0) - allp.min(0))) + 1.0
    fills = []
    for (s0, s1, d), (o0, o1, od), oc in (
        ((a0, a1, da), (b0, b1, db), ca),
        ((b0, b1, db), (a0, a1, da), cb),
    ):
        u, v = _frame(d)
        pu, pv = allp @ u, allp @ v
        slab = _parallelepiped(
            bk,
            u * pu.min() + v * pv.min() + d * s0,
            u * (pu.max() - pu.min()),
            v * (pv.max() - pv.min()),
            d * (s1 - s0),
        )
        side = 1.0 if (oc @ od) > 0.5 * (o0 + o1) else -1.0
        near, far = (o1, o0) if side > 0 else (o0, o1)
        lo, hi = sorted((far, near + side * g))
        ou, ov = _frame(od)
        qu, qv = allp @ ou, allp @ ov
        band = _parallelepiped(
            bk,
            ou * (qu.min() - big / 8.0) + ov * (qv.min() - big / 8.0) + od * lo,
            ou * (float(np.ptp(qu)) + big / 4.0),
            ov * (float(np.ptp(qv)) + big / 4.0),
            od * (hi - lo),
        )
        fills += _intersect_all(bk, [slab], band)
    u_all = _union_all(bk, A + B + fills)
    v_union = sum(float(bk.volume(s)) for s in u_all)
    res = u_all
    for (s0, s1, d), oc in (((a0, a1, da), cb), ((b0, b1, db), ca)):
        inside_pos = (oc @ d) > 0.5 * (s0 + s1)
        far = s0 if inside_pos else s1
        res = _intersect_all(bk, res, halfspace_box(bk, d * far, d if inside_pos else -d, big))
    v1 = sum(float(bk.volume(s)) for s in res)
    rec = {
        "volume_a": va,
        "volume_b": vb,
        "volume_union": v_union,
        "volume_after": v1,
        "filled": v_union - va - vb,
        "scraped": v_union - v1,
        "bodies": len(res),
        "gap": g,
    }
    brep = kernel.cells_to_brep(res) if len(res) > 1 else bk.serialize(res[0])
    return brep, rec


def kink_split(kernel: Kernel, brep: str, d_a, d_b, point_a, point_b) -> list[tuple[str, tuple[float, float, float]]]:
    """Split a welded body into sweepable parts: A's part, B's part, and the corner prism."""
    bk = kernel.backend
    da = np.asarray(d_a, float)
    da /= np.linalg.norm(da)
    db = np.asarray(d_b, float)
    db /= np.linalg.norm(db)
    ca, cb = np.asarray(point_a, float), np.asarray(point_b, float)
    line = np.cross(da, db)
    line /= np.linalg.norm(line)
    U = _solids_of(bk, brep)
    pts = _verts(bk, U)
    big = 4.0 * float(np.linalg.norm(pts.max(0) - pts.min(0))) + 1.0

    def inner_cap(d, c, other):
        far = pts[((pts - c) @ np.cross(d, line)) * ((other - c) @ np.cross(d, line)) < 0]
        far = far if len(far) else pts
        side = 1.0 if (other - c) @ d > 0 else -1.0
        return float(np.max(far @ d)) if side > 0 else float(np.min(far @ d))

    ia, ib = inner_cap(da, ca, cb), inner_cap(db, cb, ca)
    p0 = np.linalg.solve(np.array([da, db, line]), [ia, ib, float(pts.mean(0) @ line)])
    out = []
    for d, c in ((da, ca), (db, cb)):
        n = np.cross(d, line)
        if n @ (c - p0) < 0:
            n = -n
        parts = _intersect_all(bk, U, halfspace_box(bk, p0, n, big))
        if parts:
            pb = kernel.cells_to_brep(parts) if len(parts) > 1 else bk.serialize(parts[0])
            out.append((pb, (float(d[0]), float(d[1]), float(d[2])), n))
    cur = list(U)
    for _, _, n in out:
        cur = _intersect_all(bk, cur, halfspace_box(bk, p0, -n, big))
    result = [(b, d) for b, d, _ in out]
    if cur:
        cb_brep = kernel.cells_to_brep(cur) if len(cur) > 1 else bk.serialize(cur[0])
        result.append((cb_brep, (float(line[0]), float(line[1]), float(line[2]))))
    return result


def angled_pairs(kernel: Kernel, sources: dict, gap: float, min_deg: float = 5.0, max_deg: float = 85.0) -> list[dict]:
    """Candidate angled plate pairs: normals differing by ``min_deg``..``max_deg`` within ``gap``."""
    bk = kernel.backend
    plates = {s: m for s, m in sources.items() if m.get("brep") and m.get("sweep_dir") is not None}
    names = list(plates)
    shapes = {s: _solids_of(bk, plates[s]["brep"]) for s in names}
    out = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            da = np.asarray(plates[a]["sweep_dir"], float)
            db = np.asarray(plates[b]["sweep_dir"], float)
            ang = float(
                np.degrees(np.arccos(min(1.0, abs(float(da @ db)) / (np.linalg.norm(da) * np.linalg.norm(db)))))
            )
            if not (min_deg <= ang <= max_deg):
                continue
            dist = min(float(bk.distance(x, y)) for x in shapes[a] for y in shapes[b])
            if dist <= gap:
                out.append({"a": a, "b": b, "angle_deg": round(ang, 2), "distance": dist})
    return out
