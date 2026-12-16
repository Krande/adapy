"""Contact preservation check between the unmodified input bodies and the reconstructed part.

Every pair of input bodies touching or within ``reconstruct.tol`` must not open into a wider gap
after reconstruction (checked globally and, for bodies moved rigidly, locally at up to
``reconstruct.contact_sites`` farthest-point edge vertices).

All geometry queries run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.
"""

from __future__ import annotations

import numpy as np

from ada.cad import POINT_IN
from ada.geom.booleans import BoolOpEnum

from ..config import HexPipeConfig
from ..geom.facade import Kernel
from .snaps import short_name


def _edge_ends(bk, shape) -> list[tuple[object, np.ndarray]]:
    return [(e, np.asarray(bk.vertex_points(e), float).reshape(-1, 3)) for e in bk.edges(shape)]


def _contact_sites(
    bk, ha: list, hb: list, ea: list, eb: list, box_a: np.ndarray, box_b: np.ndarray, reach: float, n: int
):
    cand = []
    for es, hs, bx in ((ea, hb, box_b), (eb, ha, box_a)):
        lo, hi = bx[:3] - reach, bx[3:] + reach
        for e, ps in es:
            if not len(ps) or np.any(ps.max(0) < lo) or np.any(ps.min(0) > hi):
                continue
            near = [x for x in ps if np.all(x >= lo) and np.all(x <= hi)]
            if near and min(float(bk.distance(e, h)) for h in hs) <= reach:
                cand += near
    if not cand:
        return []
    cand_arr = np.unique(np.round(np.array(cand), 6), axis=0)
    sel = [int(np.argmax(np.linalg.norm(cand_arr - cand_arr.mean(0), axis=1)))]
    while len(sel) < min(n, len(cand_arr)):
        d = np.min([np.linalg.norm(cand_arr - cand_arr[i], axis=1) for i in sel], axis=0)
        if float(d.max()) < 1e-4:
            break
        sel.append(int(np.argmax(d)))
    return [cand_arr[i] for i in sel]


def _local_gap(bk, sa: list, sb: list, X: np.ndarray, r: float) -> float | None:
    lo, hi = np.asarray(X, float) - r, np.asarray(X, float) + r
    m = np.eye(4)
    m[:3, 3] = np.asarray(X, float)
    box = bk.transform(bk.make_box(2.0 * r, 2.0 * r, 2.0 * r), m)
    clips = []
    for ss in (sa, sb):
        cl = []
        for s, bb in ss:
            if np.any(bb[:3] > hi) or np.any(bb[3:] < lo):
                continue
            try:
                c = bk.boolean(BoolOpEnum.INTERSECTION, s, box)
                if float(bk.volume(c)) > 1e-15:
                    cl.append(c)
            except Exception:  # noqa: BLE001
                pass
        if not cl:
            return None
        clips.append(cl)
    return min(float(bk.distance(x, y)) for x in clips[0] for y in clips[1])


def contact_check(
    kernel: Kernel,
    b_in: dict[str, str],
    b_out: dict[str, str],
    adjustments: list[dict],
    cfg: HexPipeConfig | None = None,
    *,
    shared_in: dict | None = None,
    shared_out: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """Return ``(contacts_lost, contacts_still_open)`` between unmodified input and reconstructed output."""
    cfg = cfg or HexPipeConfig()
    rc = cfg.reconstruct
    bk = kernel.backend
    tol = rc.tol
    eps = rc.contact_eps
    sites = rc.contact_sites
    rigid_kinds = set(rc.contact_rigid)

    def solids(brep: str):
        raw = bk.deserialize_brep(brep)
        sols = bk.solids(raw) or ([raw] if bk.shape_type(raw) == "solid" else [])
        return [(s, np.asarray(bk.bbox(s), float)) for s in sols]

    S0 = {short_name(n): solids(b) for n, b in b_in.items()}
    S1 = {short_name(n): solids(b) for n, b in b_out.items()}
    names = sorted(n for n in S0 if S0[n] and S1.get(n))

    def box(ss):
        return np.concatenate([np.min([bb[:3] for _, bb in ss], axis=0), np.max([bb[3:] for _, bb in ss], axis=0)])

    faces: dict[tuple[int, str], tuple[list, np.ndarray]] = {}

    def near_faces(k: int, n: str):
        if (k, n) not in faces:
            fs = [f for s, _ in (S0, S1)[k][n] for f in bk.faces(s)]
            faces[(k, n)] = (fs, np.array([bk.bbox(f) for f in fs], float).reshape(-1, 6))
        return faces[(k, n)]

    def dist(k: int, a: str, b: str, exact: bool = False) -> float:
        (fa, ba), (fb, bb) = near_faces(k, a), near_faces(k, b)
        if not len(ba) or not len(bb):
            return float(np.inf)
        d = float(np.inf) if exact else tol * (1.0 + 1e-9)
        A = np.concatenate([ba[:, :3].min(0), ba[:, 3:].max(0)])
        B = np.concatenate([bb[:, :3].min(0), bb[:, 3:].max(0)])
        ia, ib = np.arange(len(ba)), np.arange(len(bb))
        if not exact:
            ia = ia[~(np.any(ba[:, :3] > B[3:] + tol, axis=1) | np.any(ba[:, 3:] < B[:3] - tol, axis=1))]
            ib = ib[~(np.any(bb[:, :3] > A[3:] + tol, axis=1) | np.any(bb[:, 3:] < A[:3] - tol, axis=1))]
        if len(ia) and len(ib):
            gap = np.linalg.norm(
                np.maximum(0.0, np.maximum(ba[ia, None, :3] - bb[None, ib, 3:], bb[None, ib, :3] - ba[ia, None, 3:])),
                axis=2,
            )
            for q in np.argsort(gap, axis=None):
                i_, j_ = divmod(int(q), len(ib))
                if gap[i_, j_] >= d:
                    break
                d = min(d, float(bk.distance(fa[ia[i_]], fb[ib[j_]])))
                if d <= 0.0:
                    return 0.0
        if d > tol:
            for (p, P_), (q_, Q_) in (((a, A), (b, B)), ((b, B), (a, A))):
                if np.all(P_[:3] >= Q_[:3]) and np.all(P_[3:] <= Q_[3:]):
                    pts = bk.vertex_points((S0, S1)[k][p][0][0])
                    if pts:
                        x = np.asarray(pts[0], float).reshape(1, 3)
                        if any(kernel.classify(y, x, 1e-6)[0] == POINT_IN for y, _ in (S0, S1)[k][q_]):
                            return 0.0
        return d if d <= tol or exact else float(np.inf)

    def key(p: str, q: str) -> str:
        return "|".join(sorted((p, q)))

    shared_in = shared_in or {}
    shared_out = shared_out or {}
    bx = {n: box(S0[n]) for n in names}
    by: dict[str, set[str]] = {}
    rigid: set[str] = set()
    won: dict[str, set[str]] = {}
    for x in adjustments:
        if x.get("status") or not x.get("bodies"):
            continue
        for b in x["bodies"]:
            by.setdefault(b, set()).add(x["kind"])
        if x["kind"] in rigid_kinds:
            rigid.add(x["bodies"][0])
        if x["kind"] == "overlap_cut" and len(x["bodies"]) > 1:
            won.setdefault(x["bodies"][0], set()).add(x["bodies"][1])

    ends: dict[str, list] = {}
    r0 = tol + rc.overlap
    lost: list[dict] = []
    still: list[dict] = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if np.any(bx[a][:3] > bx[b][3:] + tol) or np.any(bx[b][:3] > bx[a][3:] + tol):
                continue
            if not (by.get(a) or by.get(b)):
                continue
            d0 = 0.0 if key(a, b) in shared_in or key(a, b) in shared_out else dist(0, a, b)
            if d0 > tol:
                continue
            wa = [c for c in won.get(a, ()) if c != b and c in S1]
            wb = [c for c in won.get(b, ()) if c != a and c in S1]
            d1 = 0.0 if key(a, b) in shared_out else dist(1, a, b)
            if d1 > eps and d1 > d0 + eps:
                if any(key(a, c) in shared_out for c in wb) or any(key(c, b) in shared_out for c in wa):
                    d1 = min(d1, d0)
                for c in wb:
                    if d1 > d0 + eps:
                        d1 = min(d1, max(d0, dist(1, a, c)))
                for c in wa:
                    if d1 > d0 + eps:
                        d1 = min(d1, max(d0, dist(1, c, b)))
                if not np.isfinite(d1):
                    d1 = dist(1, a, b, exact=True)
            rec = {
                "a": a,
                "b": b,
                "gap_before": d0,
                "gap_after": d1,
                "where": None,
                "caused_by": sorted(by.get(a, set()) | by.get(b, set())),
                "level": "pair",
            }
            bad = d1 > eps and d1 > d0 + eps
            if sites > 0 and not bad and d1 <= eps and (a in rigid or b in rigid):
                for n_ in (a, b):
                    if n_ not in ends:
                        ends[n_] = [t for s, _ in S0[n_] for t in _edge_ends(bk, s)]
                sa1 = S1[a] + [s for c in wa for s in S1[c]]
                sb1 = S1[b] + [s for c in wb for s in S1[c]]
                worst = None
                for X in _contact_sites(
                    bk, [s for s, _ in S0[a]], [s for s, _ in S0[b]], ends[a], ends[b], bx[a], bx[b], tol, sites
                ):
                    # If one body won an overlap_cut against the other and X lies inside the
                    # winning body, the losing body was intentionally trimmed back there (no gap).
                    if a in won.get(b, ()) and any(
                        kernel.classify(s, np.asarray(X, float)[None], 1e-6)[0] == POINT_IN for s, _ in S1[a]
                    ):
                        continue
                    if b in won.get(a, ()) and any(
                        kernel.classify(s, np.asarray(X, float)[None], 1e-6)[0] == POINT_IN for s, _ in S1[b]
                    ):
                        continue
                    g1 = _local_gap(bk, sa1, sb1, X, r0)
                    if g1 is not None and g1 <= eps:
                        continue
                    g0 = _local_gap(bk, S0[a], S0[b], X, r0)
                    if g0 is None or g0 > tol:
                        continue
                    if g1 is None:
                        g1 = _local_gap(bk, sa1, sb1, X, 4.0 * r0)
                        if g1 is None:
                            g1 = 4.0 * r0
                    if g1 > g0 + eps and g1 > eps and (worst is None or g1 - g0 > worst[1] - worst[0]):
                        worst = (g0, g1, X)
                if worst is not None:
                    rec.update(
                        gap_before=worst[0], gap_after=worst[1], level="site", where=[float(v) for v in worst[2]]
                    )
                    bad = True
            if bad or (d0 > eps and d1 > eps):
                if rec["where"] is None:
                    lo, hi = np.maximum(bx[a][:3], bx[b][:3]), np.minimum(bx[a][3:], bx[b][3:])
                    rec["where"] = [float(v) for v in (lo + hi) / 2.0]
                (lost if bad else still).append(rec)
    return lost, still
