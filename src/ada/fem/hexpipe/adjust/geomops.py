"""The user's geometry ops from the journal, applied to the built input bodies through
:class:`~ada.fem.hexpipe.geom.facade.Kernel`.

Supported ops:
- ``make_coplanar``: weld fill plus grind of target faces (and coplanar runs on the same body) onto
  a control face's plane;
- ``extend_face``: extracts the face's outline edges and outward normal for partition cutting,
  finds an optional mirror face, and (in ``fill*`` modes) fills the gap between the face and the
  target body;
- ``trim_by_plane``: trims a body on one side of a control face's plane (2 % volume guard and no
  split guard).
"""

from __future__ import annotations

import numpy as np

from ada.cad import POINT_IN
from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel
from .weld import halfspace_box

FACE_TOL = 1e-4
NEAR = 2e-3
MAX_TILT_DEG = 10.0
RUN_DEG = 0.5
RUN_OFF = 1e-4
MIRROR_TOL = 1e-3


def _solids_of(bk, brep: str) -> list:
    s = bk.deserialize_brep(brep)
    return bk.solids(s) or ([s] if bk.shape_type(s) == "solid" else [])


def _point_probe(bk, p: np.ndarray):
    m = np.eye(4)
    m[:3, 3] = np.asarray(p, float)
    return bk.transform(bk.make_box(1e-6, 1e-6, 1e-6), m)


def _face_plane_info(kernel: Kernel, solid, face):
    """(point, outward_unit_normal, vertices) for a face, or None if no normal can be found."""
    bk = kernel.backend
    V = np.asarray(bk.vertex_points(face), float).reshape(-1, 3)
    pl = bk.face_plane(face)
    if pl is not None:
        o, n = np.asarray(pl[0], float), np.asarray(pl[1], float)
        n = n / (np.linalg.norm(n) or 1.0)
    elif len(V) >= 3:
        o = V.mean(axis=0)
        n = np.linalg.svd(V - o, full_matrices=False)[2][-1]
        n = n / (np.linalg.norm(n) or 1.0)
    else:
        return None
    q = kernel.face_point(face)
    if kernel.classify(solid, (q + 1e-5 * n)[None], 1e-7)[0] == POINT_IN:
        n = -n
    return q, n, V


def _locate(kernel: Kernel, solids_of: dict[str, list], loc, normal=None, exclude=(), min_cos=None):
    """[(dist, body, solid, face, point, normal)] of input faces near ``loc``, nearest first."""
    bk = kernel.backend
    x = np.asarray(loc, float)
    probe = _point_probe(bk, x)
    nn = None if normal is None else np.asarray(normal, float) / (np.linalg.norm(normal) or 1.0)
    cmin = min_cos if min_cos is not None else 0.9999
    hits = []
    for s, sols in solids_of.items():
        if s in exclude:
            continue
        for sol in sols:
            bb = np.asarray(bk.bbox(sol), float)
            if np.any(x < bb[:3] - NEAR) or np.any(x > bb[3:] + NEAR):
                continue
            for f in bk.faces(sol):
                fb = np.asarray(bk.bbox(f), float)
                if np.any(x < fb[:3] - NEAR) or np.any(x > fb[3:] + NEAR):
                    continue
                d = float(bk.distance(probe, f))
                if d > NEAR:
                    continue
                info = _face_plane_info(kernel, sol, f)
                if info is None:
                    continue
                q, nf, _ = info
                if nn is not None and abs(float(nf @ nn)) < cmin:
                    continue
                # project x onto the face plane for the closest point on planar faces
                p_proj = x - float((x - q) @ nf) * nf
                hits.append((d, s, sol, f, p_proj, nf))
    hits.sort(key=lambda h: h[0])
    return hits


def _body_of_ref(ref: str, names: list[str]) -> str | None:
    b = ref.split(":")[0]
    for s in names:
        if s == b or s.endswith("_" + b) or s.split("_")[-1] == b:
            return s
    return None


def _short(name: str) -> str:
    return name.split("_")[-1]


def _serialize_solids(kernel: Kernel, sols: list) -> str:
    return kernel.cells_to_brep(sols) if len(sols) > 1 else kernel.backend.serialize(sols[0])


def _union_all(bk, shapes: list) -> list:
    if not shapes:
        return []
    acc = shapes[0]
    for s in shapes[1:]:
        u = bk.fuse_unify(acc, s)
        acc = u if u is not None else bk.boolean(BoolOpEnum.UNION, acc, s)
    return bk.solids(acc) or [acc]


def _move(kernel: Kernel, A: list, faces: list, cP: np.ndarray, nP_out: np.ndarray, max_dev: float):
    """Weld fill plus grind onto plane ``(cP, nP_out)``."""
    bk = kernel.backend
    v0 = sum(float(bk.volume(s)) for s in A)
    dlt = max_dev + 2e-4
    slabs = []
    for f, n_out in faces:
        slabs += bk.solids(bk.extrude(f, n_out * dlt))
        slabs += bk.solids(bk.extrude(f, -n_out * dlt))
    R = _union_all(bk, slabs)
    big = 10.0
    hs_in = halfspace_box(bk, cP, -nP_out, big)
    hs_out = halfspace_box(bk, cP, nP_out, big)
    Rin = []
    Rout = []
    for r in R:
        ci = bk.boolean(BoolOpEnum.INTERSECTION, r, hs_in)
        Rin += [x for x in (bk.solids(ci) or ([ci] if bk.shape_type(ci) == "solid" else [])) if bk.volume(x) > 1e-15]
        co = bk.boolean(BoolOpEnum.INTERSECTION, r, hs_out)
        Rout += [x for x in (bk.solids(co) or ([co] if bk.shape_type(co) == "solid" else [])) if bk.volume(x) > 1e-15]
    A1 = list(A)
    for t in Rout:
        nxt = []
        for a in A1:
            res = bk.boolean(BoolOpEnum.DIFFERENCE, a, t)
            nxt += [
                x for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else [])) if bk.volume(x) > 1e-15
            ]
        A1 = nxt
    v1 = sum(float(bk.volume(s)) for s in A1)
    A2 = _union_all(bk, A1 + Rin) if Rin else A1
    v2 = sum(float(bk.volume(s)) for s in A2)
    return A2, v2 - v1, v0 - v1


def _mirror_of(kernel: Kernel, solids_of: dict[str, list], fb: str, p0: np.ndarray, n0: np.ndarray, mir) -> dict:
    bk = kernel.backend

    def bbox(s):
        bbs = np.array([bk.bbox(x) for x in solids_of[s]], float).reshape(-1, 6)
        return np.r_[bbs[:, :3].min(0), bbs[:, 3:].max(0)]

    def vol(s):
        return sum(float(bk.volume(x)) for x in solids_of[s])

    ba, va = bbox(fb), vol(fb)
    cands = []
    if isinstance(mir, dict) and isinstance(mir.get("plane"), (list, tuple)):
        mp, mn = np.asarray(mir["plane"][0], float), np.asarray(mir["plane"][1], float)
        mn = mn / np.linalg.norm(mn)
        cands = [(mp, mn)]
    else:
        for s in solids_of:
            if s == fb or abs(vol(s) - va) > 2e-2 * va:
                continue
            bs = bbox(s)
            for k in range(3):
                o = [j for j in range(3) if j != k]
                if np.all(np.abs(bs[o] - ba[o]) < MIRROR_TOL) and np.all(
                    np.abs(bs[[j + 3 for j in o]] - ba[[j + 3 for j in o]]) < MIRROR_TOL
                ):
                    m1, m2 = 0.5 * (ba[k + 3] + bs[k]), 0.5 * (ba[k] + bs[k + 3])
                    if abs(m1 - m2) < MIRROR_TOL and abs(ba[k] - bs[k]) > MIRROR_TOL:
                        e = np.eye(3)[k]
                        cands.append((e * 0.5 * (m1 + m2), e))
    for mp, mn in cands:
        loc = p0 - 2.0 * float((p0 - mp) @ mn) * mn
        nm = n0 - 2.0 * float(n0 @ mn) * mn
        h = _locate(kernel, solids_of, loc, nm, exclude={fb}, min_cos=float(np.cos(np.radians(1.0))))
        if h and h[0][0] <= MIRROR_TOL:
            d, s, sol, f, q, nf = h[0]
            return {
                "found": True,
                "body": s,
                "sol": sol,
                "face": f,
                "plane": (mp.tolist(), mn.tolist()),
                "face_point": q.tolist(),
                "face_normal": nf.tolist(),
                "locator_dev": round(d, 7),
                "angle_dev_deg": round(float(np.degrees(np.arccos(min(1.0, abs(float(nf @ nm)))))), 4),
                "why": (
                    f"mirror about {np.round(mp, 4).tolist()} n {np.round(mn, 3).tolist()}: "
                    f"face on {_short(s)} {d * 1e3:.3f} mm from the mirrored locator"
                ),
            }
    return {"found": False, "why": "no mirror body/face within tolerance"}


def _extend_one(
    kernel: Kernel, solids_of: dict[str, list], out: dict[str, str], fb: str, sol, ff, into, mode, fid, side, recs, vet
):
    bk = kernel.backend
    info = _face_plane_info(kernel, sol, ff)
    n = info[1] if info is not None else np.array([0.0, 0.0, 1.0])
    c = np.asarray(bk.center_of_mass(ff), float)
    edges = []
    for e in bk.edges(ff):
        ends = [np.asarray(p, float) for p in bk.vertex_points(e)]
        if len(ends) == 2 and np.linalg.norm(ends[1] - ends[0]) > 1e-6:
            edges.append([ends[0].tolist(), ends[1].tolist()])
    V = np.asarray([x for e in edges for x in e], float).reshape(-1, 3)
    diag = float(np.linalg.norm(V.max(0) - V.min(0))) if len(V) else 0.0
    rec = {
        "feature": fid,
        "side": side,
        "body": fb,
        "face_normal": n.tolist(),
        "face_centre": c.tolist(),
        "edges": edges,
        "into": into,
        "mode": mode,
        "fills": [],
    }
    targets = []
    for x in into:
        px = np.asarray(x, float).reshape(1, 3)
        for s, sols in solids_of.items():
            if s != fb and s not in targets and any(kernel.inside(v, px, 1e-6)[0] for v in sols):
                targets.append(s)
    rec["into_bodies"] = [_short(s) for s in targets]
    ds = {tb: float(min(bk.distance(ff, v) for v in solids_of[tb])) for tb in targets}
    rec["gaps"] = {_short(tb): round(d, 8) for tb, d in ds.items()}
    for tb in sorted(targets, key=lambda t: ds[t])[:1] if "fill" in mode else []:
        d = ds[tb]
        fr = {
            "op": "extend_face",
            "feature": fid,
            "kind": "extend_face_fill",
            "stage": "journal",
            "side": side,
            "bodies": [_short(fb), _short(tb)],
            "locator": np.round(c, 5).tolist(),
            "width": round(d, 7),
        }
        if d <= 1e-5:
            recs.append(
                {
                    **fr,
                    "status": "not needed",
                    "added_volume": 0.0,
                    "reason": "touching" if d <= 1e-9 else "closed by the fuse's fuzzy tolerance (1e-5)",
                }
            )
            continue
        if d > 5e-3:
            recs.append({**fr, "status": "skipped", "added_volume": None, "reason": "gap over 5 mm: not filled"})
            continue
        if any(np.linalg.norm(c - v) < 1e-3 for v in vet):
            recs.append({**fr, "status": "skipped", "added_volume": None, "reason": "vetoed (skip_crevice)"})
            continue
        thin = d <= 1e-4
        L = 2e-4 if thin else min(d + 0.2 * diag + 1e-4, 2e-2)
        try:
            P = bk.solids(bk.extrude(ff, n * L))
            if not P:
                raise RuntimeError("extrude produced no solid")
            pb = np.asarray(bk.bbox(P[0]), float)
            others = []
            for s, sols in solids_of.items():
                if s == fb:
                    continue
                for v in sols:
                    bb = np.asarray(bk.bbox(v), float)
                    if not (np.any(bb[:3] > pb[3:]) or np.any(bb[3:] < pb[:3])):
                        others.append(v)
            Pc = list(P)
            for o in others:
                nxt = []
                for p_ in Pc:
                    res = bk.boolean(BoolOpEnum.DIFFERENCE, p_, o)
                    nxt += [
                        x
                        for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else []))
                        if bk.volume(x) > 1e-15
                    ]
                Pc = nxt
            keep = [x for x in Pc if float(bk.distance(x, ff)) <= 1e-7]
            if not keep:
                recs.append({**fr, "status": "failed", "added_volume": None, "reason": "no fill piece on the face"})
                continue
            KV = np.vstack([np.asarray(bk.vertex_points(x), float).reshape(-1, 3) for x in keep])
            height = float(((KV - c) @ n).max())
            add = sum(float(bk.volume(x)) for x in keep)
            if height > 0.95 * L and not thin:
                recs.append(
                    {
                        **fr,
                        "status": "rejected",
                        "added_volume": round(add, 10),
                        "reason": f"fill not capped by {_short(tb)} (height {height * 1e3:.2f} mm of {L * 1e3:.2f})",
                    }
                )
                continue
            A2 = _union_all(bk, solids_of[fb] + keep)
            solids_of[fb] = A2
            out[fb] = _serialize_solids(kernel, A2)
            recs.append(
                {
                    **fr,
                    "status": "applied",
                    "added_volume": round(add, 10),
                    "max_fill_height": round(height, 7),
                    "reason": "weld fill between the face and the body it is extended into",
                }
            )
        except Exception as exc:  # noqa: BLE001
            recs.append({**fr, "status": "failed", "added_volume": None, "reason": str(exc)[:100]})
    return rec


def apply_geom_ops(
    kernel: Kernel, breps: dict[str, str], ops: list[dict], vetoed=()
) -> tuple[dict[str, str], list[dict], list[dict]]:
    """Apply journal geometry ops on built bodies.

    Returns ``(updated breps, records, extend_planes)``.
    """
    bk = kernel.backend
    out = dict(breps)
    recs: list[dict] = []
    planes: list[dict] = []
    vet = [np.asarray(v, float) for v in vetoed]
    names = list(breps)
    solids_of = {s: _solids_of(bk, out[s]) for s in names}

    for op in ops:
        kind = op.get("op")
        prm = op.get("params") or {}
        fid = op.get("id")
        if kind == "make_coplanar":
            ctl = prm.get("control") or {}
            h = _locate(kernel, solids_of, ctl.get("locator"), ctl.get("normal")) if ctl.get("locator") else []
            h = [x for x in h if x[0] <= FACE_TOL] or h[:1]
            if not h:
                recs.append(
                    {
                        "op": kind,
                        "feature": fid,
                        "status": "failed",
                        "reason": "control face not found on the input bodies",
                        "bodies": [],
                        "locator": ctl.get("locator"),
                        "width": None,
                        "added_volume": None,
                    }
                )
                continue
            _, cb, _cv, _cf, cP, nC = h[0]
            cos_ = float(np.cos(np.radians(MAX_TILT_DEG)))
            per_body: dict[str, list[tuple]] = {}
            for t in prm.get("targets") or []:
                if not t.get("locator"):
                    continue
                th = _locate(kernel, solids_of, t.get("locator"), nC, exclude={cb}, min_cos=cos_)
                th = [x for x in th if x[0] <= FACE_TOL] or th[:1]
                if not th:
                    recs.append(
                        {
                            "op": kind,
                            "feature": fid,
                            "status": "failed",
                            "reason": f"target {t.get('face')} not found",
                            "bodies": [],
                            "locator": t.get("locator"),
                            "width": None,
                            "added_volume": None,
                        }
                    )
                    continue
                _, tb, tv, tf, _, _ = th[0]
                per_body.setdefault(tb, []).append((tv, tf, str(t.get("face") or "")))
            for r in prm.get("input_refs") or []:
                tb = _body_of_ref(r, names)
                if tb is None or tb == cb or not solids_of.get(tb):
                    continue
                try:
                    k = int(r.split(":F")[-1])
                except ValueError:
                    continue
                fs = [f for sol in solids_of[tb] for f in bk.faces(sol)]
                if 1 <= k <= len(fs):
                    per_body.setdefault(tb, []).append((solids_of[tb][0], fs[k - 1], r))
            for tb, flist in sorted(per_body.items()):
                A = solids_of[tb]
                chosen: dict[int, tuple] = {}
                for tv, tf, who in flist:
                    info0 = _face_plane_info(kernel, tv, tf)
                    if info0 is None:
                        continue
                    q0, n0, P0 = info0
                    for sol in A:
                        for idx, f in enumerate(bk.faces(sol)):
                            key = (id(sol), idx)
                            if key in chosen:
                                continue
                            info = _face_plane_info(kernel, sol, f)
                            if info is None:
                                continue
                            qf, nf, Pf = info
                            if f is tf:
                                chosen[key] = (f, nf, Pf, {who})
                                continue
                            if float(nf @ n0) < float(np.cos(np.radians(RUN_DEG))):
                                continue
                            if len(Pf) and float(np.max(np.abs((Pf - q0) @ n0))) <= RUN_OFF:
                                chosen[key] = (f, nf, Pf, {"(same plane)"})
                if not chosen:
                    continue
                first = next(iter(chosen.values()))
                nP = nC if float(nC @ first[1]) > 0 else -nC
                devs = [float(np.max(np.abs((v[2] - cP) @ nC))) for v in chosen.values() if len(v[2])]
                max_dev = max(devs) if devs else 0.0
                loc = np.mean([np.asarray(bk.center_of_mass(v[0]), float) for v in chosen.values()], axis=0)
                loc = loc - float((loc - cP) @ nC) * nC
                tilt = float(np.degrees(np.arccos(min(1.0, abs(float(nC @ first[1]))))))
                rec = {
                    "op": kind,
                    "feature": fid,
                    "kind": "make_coplanar",
                    "stage": "journal",
                    "bodies": [_short(tb), _short(cb)],
                    "locator": np.round(loc, 5).tolist(),
                    "faces": len(chosen),
                    "max_move": round(max_dev, 7),
                    "width": round(max_dev, 7),
                    "tilt_deg": round(tilt, 4),
                    "targets": sorted({w for v in chosen.values() for w in v[3] if w}),
                }
                if any(np.linalg.norm(loc - v) < 1e-3 for v in vet):
                    recs.append({**rec, "status": "skipped", "reason": "vetoed (skip_crevice)", "added_volume": None})
                    continue
                try:
                    A2, add, rem = _move(kernel, A, [(v[0], v[1]) for v in chosen.values()], cP, nP, max_dev)
                    solids_of[tb] = A2
                    out[tb] = _serialize_solids(kernel, A2)
                    recs.append(
                        {
                            **rec,
                            "status": "applied",
                            "reason": "weld fill plus grind onto the control plane",
                            "added_volume": round(add, 10),
                            "removed_volume": round(rem, 10),
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    recs.append({**rec, "status": "failed", "reason": str(exc)[:100], "added_volume": None})

        elif kind == "extend_face":
            fc = prm.get("face") or {}
            h = _locate(kernel, solids_of, fc.get("locator"), fc.get("normal")) if fc.get("locator") else []
            h = [x for x in h if x[0] <= FACE_TOL] or h[:1]
            if not h:
                recs.append(
                    {
                        "op": kind,
                        "feature": fid,
                        "status": "failed",
                        "reason": "face not found on the input bodies",
                        "bodies": [],
                        "locator": fc.get("locator"),
                        "width": None,
                        "added_volume": None,
                    }
                )
                continue
            _, fb, fv, ff, p0, n0 = h[0]
            into = [list(map(float, t["locator"])) for t in prm.get("into") or [] if t.get("locator")]
            mode = prm.get("mode", "partition")
            mir = prm.get("mirror")
            m = _mirror_of(kernel, solids_of, fb, p0, n0, mir) if mir else {}
            jobs = [("as given", fb, fv, ff, into)]
            if m.get("found"):
                mp, mn = np.asarray(m["plane"][0]), np.asarray(m["plane"][1])
                extra = [
                    list(map(float, t["locator"]))
                    for t in (mir.get("into") or [] if isinstance(mir, dict) else [])
                    if t.get("locator")
                ]
                mir_into = [(np.asarray(x) - 2.0 * float((np.asarray(x) - mp) @ mn) * mn).tolist() for x in into]
                jobs.append(("mirror", m["body"], m["sol"], m["face"], mir_into + extra))
            if mir:
                recs.append(
                    {
                        "op": kind,
                        "feature": fid,
                        "kind": "extend_face_mirror",
                        "stage": "journal",
                        "status": "matched" if m.get("found") else "not found",
                        "bodies": [_short(fb), _short(m.get("body") or "?")],
                        "locator": np.round(p0, 5).tolist(),
                        "width": None,
                        "added_volume": None,
                        "reason": m.get("why", ""),
                        **{k: m[k] for k in ("locator_dev", "angle_dev_deg") if k in m},
                    }
                )
            for side, b_, v_, f_, pts in jobs:
                planes.append(_extend_one(kernel, solids_of, out, b_, v_, f_, pts, mode, fid, side, recs, vet))

        elif kind == "trim_by_plane":
            ctl = prm.get("control") or {}
            h = _locate(kernel, solids_of, ctl.get("locator"), ctl.get("normal")) if ctl.get("locator") else []
            h = [x for x in h if x[0] <= FACE_TOL] or h[:1]
            if not h:
                recs.append(
                    {
                        "op": kind,
                        "feature": fid,
                        "kind": "trim_by_plane",
                        "stage": "journal",
                        "status": "failed",
                        "reason": "control face not found on the input bodies",
                        "bodies": [],
                        "locator": ctl.get("locator"),
                        "width": None,
                        "added_volume": None,
                    }
                )
                continue
            _, cb, _cv, _cf, p0, n0 = h[0]
            sides = [
                np.asarray(c["locator"], float)
                for c in (prm.get("remove_side") or {}).get("cells", [])
                if c.get("locator")
            ]
            targets = [b for b in (_body_of_ref(x, names) for x in prm.get("bodies") or []) if b]
            targets += [
                b for b in (_body_of_ref(r, names) for r in prm.get("input_refs") or []) if b and b not in targets
            ]
            for x in sides:
                px = x.reshape(1, 3)
                for s_, sols in solids_of.items():
                    if s_ not in targets and s_ != cb and any(kernel.inside(v, px, 1e-6)[0] for v in sols):
                        targets.append(s_)
            for tb in targets:
                mine = [
                    x for x in sides if any(kernel.inside(v, x.reshape(1, 3), 1e-6)[0] for v in solids_of[tb])
                ] or sides
                if not mine:
                    recs.append(
                        {
                            "op": kind,
                            "feature": fid,
                            "kind": "trim_by_plane",
                            "stage": "journal",
                            "status": "failed",
                            "reason": "no remove-side locator",
                            "bodies": [_short(tb)],
                            "locator": None,
                            "width": None,
                            "added_volume": None,
                        }
                    )
                    continue
                sgn = 1.0 if float((mine[0] - p0) @ n0) > 0 else -1.0
                loc = mine[0] - float((mine[0] - p0) @ n0) * n0
                rec = {
                    "op": kind,
                    "feature": fid,
                    "kind": "trim_by_plane",
                    "stage": "journal",
                    "bodies": [_short(tb), _short(cb)],
                    "locator": np.round(loc, 5).tolist(),
                }
                if any(np.linalg.norm(loc - v) < 1e-3 for v in vet):
                    recs.append(
                        {
                            **rec,
                            "status": "skipped",
                            "reason": "vetoed (skip_crevice)",
                            "width": None,
                            "added_volume": None,
                        }
                    )
                    continue
                try:
                    A = solids_of[tb]
                    v0 = sum(float(bk.volume(x)) for x in A)
                    H = halfspace_box(bk, p0, sgn * n0, 10.0)
                    cut_ = []
                    for a in A:
                        res = bk.boolean(BoolOpEnum.INTERSECTION, a, H)
                        cut_ += [
                            x
                            for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else []))
                            if bk.volume(x) > 1e-15
                        ]
                    rem = sum(float(bk.volume(x)) for x in cut_)
                    V = (
                        np.vstack([np.asarray(bk.vertex_points(x), float).reshape(-1, 3) for x in cut_])
                        if cut_
                        else np.zeros((0, 3))
                    )
                    dev = float(np.abs((V - p0) @ n0).max()) if len(V) else 0.0
                    if rem > 0.02 * v0:
                        recs.append(
                            {
                                **rec,
                                "status": "refused",
                                "width": round(dev, 7),
                                "added_volume": round(-rem, 10),
                                "removed_volume": round(rem, 10),
                                "reason": f"would remove {rem / v0:.1%} of the body (limit 2 %)",
                            }
                        )
                        continue
                    A2 = []
                    for a in A:
                        res = bk.boolean(BoolOpEnum.DIFFERENCE, a, H)
                        A2 += [
                            x
                            for x in (bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else []))
                            if bk.volume(x) > 1e-15
                        ]
                    if len(A2) != len(A):
                        recs.append(
                            {
                                **rec,
                                "status": "refused",
                                "width": round(dev, 7),
                                "added_volume": None,
                                "removed_volume": round(rem, 10),
                                "reason": f"the trim splits the body into {len(A2)} pieces",
                            }
                        )
                        continue
                    solids_of[tb] = A2
                    out[tb] = _serialize_solids(kernel, A2)
                    recs.append(
                        {
                            **rec,
                            "status": "applied",
                            "width": round(dev, 7),
                            "added_volume": round(-rem, 10),
                            "removed_volume": round(rem, 10),
                            "max_deviation": round(dev, 7),
                            "reason": "ground off at the control plane",
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    recs.append(
                        {**rec, "status": "failed", "reason": str(exc)[:100], "width": None, "added_volume": None}
                    )
    return out, recs, planes
