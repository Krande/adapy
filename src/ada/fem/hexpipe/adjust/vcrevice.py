"""V-shaped crevices between bodies, filled with weld material behind
:class:`~ada.fem.hexpipe.geom.facade.Kernel`.

Two planar faces of different bodies facing each other (outward normals opposed within
``MAX_OPEN_DEG``), not parallel (at least ``MIN_OPEN_DEG``), meeting at a root line (face distance
within ``ROOT_TOL``) and opening to a mouth no wider than ``MAX_MOUTH``. The crevice is the 2D
hull, across the root line, of the two faces' parts inside the V, swept over the stretch of the
root line both faces cover, minus every body, kept when it touches both faces. The fill goes to
the smaller body.
"""

from __future__ import annotations

import numpy as np

from ada.cad import POINT_IN
from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel

MAX_OPEN_DEG = 30.0
MIN_OPEN_DEG = 2.0
ROOT_TOL = 1e-4
MAX_MOUTH = 1e-2
MIN_MOUTH = 7e-4


def _solids_of(bk, brep: str) -> list:
    s = bk.deserialize_brep(brep)
    return bk.solids(s) or ([s] if bk.shape_type(s) == "solid" else [])


def _planar(kernel: Kernel, sol) -> list[dict]:
    bk = kernel.backend
    out = []
    for f, fi in zip(bk.faces(sol), bk.face_infos(sol)):
        if fi.kind != "plane" or fi.normal is None:
            continue
        n = np.asarray(fi.normal, float)
        n = n / (np.linalg.norm(n) or 1.0)
        q = kernel.face_point(f)
        if kernel.classify(sol, (q + 1e-5 * n)[None], 1e-7)[0] == POINT_IN:
            n = -n
        V = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
        if not len(V):
            continue
        out.append({"f": f, "n": n, "V": V, "lo": V.min(0), "hi": V.max(0), "area": float(fi.area)})
    return out


def _wedge(a: dict, b: dict, mouth: float):
    """(polygon points in 3D at the low end, root direction, length, width) of the V between a, b."""
    from shapely.geometry import MultiPoint

    r = np.cross(a["n"], b["n"])
    rn = float(np.linalg.norm(r))
    if rn < 1e-12:
        return None
    r /= rn
    pa = [p for p in a["V"] if -ROOT_TOL <= float((p - b["V"][0]) @ b["n"]) <= mouth]
    pb = [p for p in b["V"] if -ROOT_TOL <= float((p - a["V"][0]) @ a["n"]) <= mouth]
    if not pa or not pb:
        return None
    ia = float((a["V"] @ r).min()), float((a["V"] @ r).max())
    ib = float((b["V"] @ r).min()), float((b["V"] @ r).max())
    lo, hi = max(ia[0], ib[0]), min(ia[1], ib[1])
    if hi - lo < 1e-4:
        return None
    u = a["n"] - float(a["n"] @ r) * r
    u /= np.linalg.norm(u)
    w = np.cross(r, u)
    pts = np.asarray(pa + pb)
    P2 = np.c_[pts @ u, pts @ w]
    hull = MultiPoint([tuple(p) for p in P2]).convex_hull
    if hull.geom_type != "Polygon" or hull.area < 1e-9:
        return None
    ring = []
    for q in np.asarray(hull.exterior.coords)[:-1]:
        if not ring or np.linalg.norm(q - ring[-1]) > 1e-6:
            ring.append(q)
    if len(ring) > 1 and np.linalg.norm(ring[0] - ring[-1]) <= 1e-6:
        ring.pop()
    if len(ring) < 3:
        return None
    poly = [x * u + y * w + lo * r for x, y in ring]
    width = max(
        max(abs(float((p - b["V"][0]) @ b["n"])) for p in pa),
        max(abs(float((p - a["V"][0]) @ a["n"])) for p in pb),
    )
    return poly, r, hi - lo, width


def _union_all(bk, shapes: list) -> list:
    if not shapes:
        return []
    acc = shapes[0]
    for s in shapes[1:]:
        u = bk.fuse_unify(acc, s)
        acc = u if u is not None else bk.boolean(BoolOpEnum.UNION, acc, s)
    return bk.solids(acc) or [acc]


def fill_vcrevices(
    kernel: Kernel, breps: dict[str, str], forced=(), vetoed=(), auto: bool = True
) -> tuple[dict[str, str], list[dict]]:
    """Fill V-crevices between bodies. Returns ``(updated breps, records)``."""
    bk = kernel.backend
    names = sorted(breps)
    out = dict(breps)
    recs: list[dict] = []
    forced_pts = [np.asarray(x, float) for x in forced]
    vet_pts = [np.asarray(x, float) for x in vetoed]
    sols = {s: _solids_of(bk, breps[s]) for s in names}
    vol = {s: sum(float(bk.volume(x)) for x in sols[s]) for s in names}
    bb = {}
    for s in names:
        if sols[s]:
            bbs = np.array([bk.bbox(x) for x in sols[s]], float).reshape(-1, 6)
            bb[s] = np.r_[bbs[:, :3].min(0), bbs[:, 3:].max(0)]
    faces = {s: [x for v in sols[s] for x in _planar(kernel, v)] for s in names}
    cands = []
    for i, sa in enumerate(names):
        for sb in names[i + 1 :]:
            if (
                sa not in bb
                or sb not in bb
                or np.any(bb[sa][:3] > bb[sb][3:] + MAX_MOUTH)
                or np.any(bb[sb][:3] > bb[sa][3:] + MAX_MOUTH)
            ):
                continue
            for a in faces[sa]:
                for b in faces[sb]:
                    if np.any(a["lo"] > b["hi"] + MAX_MOUTH * 3) or np.any(b["lo"] > a["hi"] + MAX_MOUTH * 3):
                        continue
                    cs = float(a["n"] @ b["n"])
                    ang = float(np.degrees(np.arccos(np.clip(-cs, -1.0, 1.0))))
                    if ang > 45.0 or ang < MIN_OPEN_DEG:
                        continue
                    if float(bk.distance(a["f"], b["f"])) > ROOT_TOL:
                        continue
                    cands.append((sa, sb, a, b, ang))

    changed: set[str] = set()

    def refresh(x: dict, s: str):
        if s not in changed:
            return x
        m = [
            y
            for y in faces[s]
            if float(y["n"] @ x["n"]) > 1 - 1e-9
            and abs(float((y["V"][0] - x["V"][0]) @ x["n"])) < 1e-7
            and not (np.any(y["lo"] > x["hi"] + 1e-6) or np.any(x["lo"] > y["hi"] + 1e-6))
        ]
        return max(m, key=lambda y: y["area"]) if m else None

    for sa, sb, a, b, ang in cands:
        a, b = refresh(a, sa), refresh(b, sb)
        if a is None or b is None:
            continue
        w = _wedge(a, b, MAX_MOUTH * 3)
        if w is None:
            continue
        poly, r, length, width = w
        loc = np.mean(poly, axis=0) + 0.5 * length * r
        force = any(np.linalg.norm(loc - x) < 1e-2 for x in forced_pts)
        ok_auto = auto and ang <= MAX_OPEN_DEG and MIN_MOUTH <= width <= MAX_MOUTH
        if not (force or ok_auto):
            continue
        small, big = (sa, sb) if vol[sa] <= vol[sb] else (sb, sa)
        rec = {
            "kind": "v_crevice",
            "stage": "vcrevice",
            "bodies": [small.split("_")[-1], big.split("_")[-1]],
            "locator": np.round(loc, 5).tolist(),
            "width": round(float(width), 7),
            "opening_deg": round(ang, 3),
            "length": round(float(length), 5),
            "forced": bool(force),
        }
        if any(np.linalg.norm(loc - v) < 1e-2 for v in vet_pts):
            recs.append({**rec, "status": "skipped", "reason": "vetoed (skip_crevice)", "added_volume": None})
            continue
        try:
            pts = [tuple(float(v) for v in p) for p in poly]
            loop = [(pts[k], pts[(k + 1) % len(pts)]) for k in range(len(pts))]
            face = bk.face_from_loops([loop])
            W = bk.solids(bk.extrude(face, tuple(float(v) for v in r * length)))
            if not W:
                raise RuntimeError("extrude gave no solid")
            v_w = sum(float(bk.volume(x)) for x in W)
            wbs = np.array([bk.bbox(x) for x in W], float).reshape(-1, 6)
            wb = np.r_[wbs[:, :3].min(0), wbs[:, 3:].max(0)]
            others = [
                x
                for s in names
                for x in sols[s]
                if s in bb and not (np.any(bb[s][:3] > wb[3:] + 1e-6) or np.any(bb[s][3:] < wb[:3] - 1e-6))
            ]
            Wc = list(W)
            for o in others:
                nxt = []
                for w_ in Wc:
                    res = bk.boolean(BoolOpEnum.DIFFERENCE, w_, o)
                    nxt += [
                        x
                        for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else []))
                        if bk.volume(x) > 1e-15
                    ]
                Wc = nxt
            keep = [x for x in Wc if float(bk.distance(x, a["f"])) <= 1e-6 and float(bk.distance(x, b["f"])) <= 1e-6]
            add = sum(float(bk.volume(x)) for x in keep)
            if not keep or add < 0.5 * v_w:
                recs.append(
                    {
                        **rec,
                        "status": "skipped",
                        "reason": f"not open: {add / max(v_w, 1e-30):.0%} of the V is free",
                        "added_volume": round(add, 10),
                    }
                )
                continue
            A2 = _union_all(bk, sols[small] + keep)
            sols[small] = A2
            out[small] = kernel.cells_to_brep(A2) if len(A2) > 1 else bk.serialize(A2[0])
            faces[small] = [x for v in A2 for x in _planar(kernel, v)]
            changed.add(small)
            recs.append(
                {
                    **rec,
                    "status": "filled",
                    "reason": "V-crevice filled with weld material (to the smaller body)",
                    "added_volume": round(add, 10),
                }
            )
        except Exception as exc:  # noqa: BLE001
            recs.append({**rec, "status": "failed", "reason": str(exc)[:100], "added_volume": None})
    return out, recs
