"""Edge alignment, angled/kink projections, and spec/body-level journal geometry ops.

All geometry queries run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.
"""

from __future__ import annotations

import copy
import time

import numpy as np
from shapely.geometry import Point, Polygon

from ..adjust.geomops import apply_geom_ops
from ..config import HexPipeConfig
from ..geom.facade import Kernel
from .snaps import (
    EXACT,
    PlateFrame,
    ReconstructState,
    WorkPlate,
    footprint,
    outline_segments,
    short_name,
)

ANG_MIN_MOVE = 1e-5
ANG_SIN_MIN = 0.05
END_CUT_REACH = 0.12
JTILT = 1e-6


def _proj_part(op: dict, key: str) -> dict:
    prm = op.get("params") or {}
    d = dict(prm.get(key) or op.get(key) or {})
    refs = prm.get("input_refs") or op.get("input_refs") or {}
    if isinstance(refs, dict) and refs.get(key) and not d.get("ref"):
        d["ref"] = refs[key]
    return d


def _body_named(d: dict, names: list[str]) -> str | None:
    for b in (str(d.get("ref") or "").split(":")[0], str(d.get("body") or "")):
        hit = [n for n in names if b and (n == b or short_name(n) == b or n.endswith("_" + b))]
        if len(hit) == 1:
            return hit[0]
    return None


def resolve_outline_edge(d: dict, P0: dict[str, WorkPlate], bodies: list[str], loc_tol: float = 2e-3):
    q = np.asarray(d["locator"], float)
    hits = []
    for n in bodies:
        for i, j, _z, X0, X1 in outline_segments(P0[n]):
            if np.linalg.norm((X0 + X1) / 2.0 - q) <= loc_tol and (
                d.get("length") is None or abs(float(np.linalg.norm(X1 - X0)) - float(d["length"])) <= loc_tol
            ):
                if (n, i, j) not in hits:
                    hits.append((n, i, j))
    return hits


def resolve_projection(op: dict, P0: dict[str, WorkPlate], loc_tol: float = 2e-3):
    """Resolve a ``project_edge`` op by geometry on the input specs."""
    names = list(P0)
    e, o, al = (_proj_part(op, k_) for k_ in ("edge", "onto", "along"))
    a, b = _body_named(e, names), _body_named(o, names)
    if a is None or b is None:
        which = e if a is None else o
        return (
            None,
            f"body of the {'edge' if a is None else 'onto face'} not among the plates ({which.get('ref') or which.get('body')})",
        )
    if not e.get("locator"):
        return None, "edge without a locator (mid point): not resolved by id alone"
    q = np.asarray(e["locator"], float)
    hits = {}
    for i, j, z, X0, X1 in outline_segments(P0[a]):
        if np.linalg.norm((X0 + X1) / 2.0 - q) <= loc_tol and (
            e.get("length") is None or abs(float(np.linalg.norm(X1 - X0)) - float(e["length"])) <= loc_tol
        ):
            hits[(i, j)] = z
    if len(hits) != 1:
        return (
            None,
            f"edge locator {np.round(q, 5).tolist()} matches {len(hits)} outline edges of {short_name(a)} (need exactly 1)",
        )
    ((i, j),) = hits
    fa, fb = PlateFrame(P0[a]), PlateFrame(P0[b])
    if o.get("normal") is None or (o.get("offset") is None and not o.get("locator")):
        return None, "onto face without normal and offset / locator: not resolved by id alone"
    nq = np.asarray(o["normal"], float)
    nq = nq / np.linalg.norm(nq)
    off = float(o["offset"]) if o.get("offset") is not None else float(nq @ np.asarray(o["locator"], float))
    ks = [
        k
        for k, (nb, db) in enumerate(fb.planes())
        if abs(float(nb @ nq)) > 1 - 1e-6 and abs(db * float(np.sign(nb @ nq)) - off) <= loc_tol
    ]
    if len(ks) != 1:
        return (
            None,
            f"onto face (n {np.round(nq, 4).tolist()}, n.x {off:.5f}) matches {len(ks)} main faces of {short_name(b)} (need exactly 1)",
        )
    notes = []
    dirs = []
    c = _body_named(al, names)
    if al.get("locator") is not None:
        qa = np.asarray(al["locator"], float)
        for body in [x for x in (c, a) if x]:
            for _i, _j, _z, X0, X1 in outline_segments(P0[body]):
                L = float(np.linalg.norm(X1 - X0))
                if L < 1e-9:
                    continue
                u = (X1 - X0) / L
                lam = float((qa - X0) @ u)
                if (
                    -loc_tol <= lam <= L + loc_tol
                    and np.linalg.norm(qa - X0 - lam * u) <= loc_tol
                    and not any(abs(float(u @ d_)) > 1 - 1e-6 for d_ in dirs)
                ):
                    dirs.append(u)
            if dirs:
                notes.append(f"axis = the straight outline edge of {short_name(body)} through the along locator")
                break
    dg = None
    if al.get("direction") is not None:
        dg = np.asarray(al["direction"], float)
        dg = dg / np.linalg.norm(dg)
    if len(dirs) > 1:
        dirs = [u for u in dirs if dg is not None and abs(float(u @ dg)) > 0.999]
    if len(dirs) > 1 or (not dirs and dg is None):
        return (
            None,
            f"along axis matches {len(dirs)} straight outline edges at its locator and no direction resolves it (need exactly 1)",
        )
    if dirs and dg is not None and abs(float(dirs[0] @ dg)) < 0.999:
        return (
            None,
            f"along axis: the op's direction is {np.degrees(np.arccos(min(1.0, abs(float(dirs[0] @ dg))))):.2f} deg off the outline edge at its locator",
        )
    d = dirs[0] if dirs else dg
    if not dirs:
        notes.append("axis = the op's direction vector (its edge is not an outline edge of a spec)")
    offp = abs(float(d @ fa.n))
    if offp > 0.02:
        return (
            None,
            f"along axis is {np.degrees(np.arcsin(min(1.0, offp))):.2f} deg out of the plane of {short_name(a)}: its faces cannot be extended along it",
        )
    d = d - float(d @ fa.n) * fa.n
    d /= np.linalg.norm(d)
    return {"a": a, "i": i, "j": j, "b": b, "k": ks[0], "d": d, "notes": notes}, None


def _parallel_contact(state: ReconstructState, x: str, rc) -> str | None:
    P, F, names = state.P, state.F, state.names
    fx = F[x]
    lx = sorted(d for _, d in fx.planes())
    for b in names:
        fb = F[b]
        c = float(fx.n @ fb.n)
        if b == x or 1.0 - abs(c) > rc.par:
            continue
        lb = sorted(d * float(np.sign(c)) for _, d in fb.planes())
        if min(abs(u - v) for u in lx + [sum(lx) / 2.0] for v in lb + [sum(lb) / 2.0]) > 1e-7:
            continue
        if footprint(P[x]).intersects(
            Polygon([tuple(fx.uv(fb.w(cc[0], cc[1]))) for cc in P[b].corners]).buffer(rc.tol)
        ):
            return b
    return None


def edge_align(state: ReconstructState, cfg: HexPipeConfig, projections: list[dict]) -> None:
    """Align straight outline edges onto lines of through-thickness corner edges of larger plates."""
    rc = cfg.reconstruct
    P, F, P0, names, vol0 = state.P, state.F, state.P0, state.names, state.vol0
    state.aligned.clear()
    state.zshift.clear()
    cos_par = float(np.cos(np.radians(0.5)))

    def face_edge(a, i, j, z):
        fa, cs = F[a], P[a].corners
        return fa.w(cs[i][0], cs[i][1], z), fa.w(cs[j][0], cs[j][1], z)

    def do(a, i, j, q, e, refs, source, fid=None, force=False, notes=()):
        fa, cs = F[a], P[a].corners
        n = len(cs)
        e = e - float(e @ fa.n) * fa.n if force else e
        e = e / np.linalg.norm(e)
        best = None
        for z in (0.0, fa.t):
            X0, X1 = face_edge(a, i, j, z)
            m = (X0 + X1) / 2.0
            dl = (q - m) - float((q - m) @ e) * e
            dn = float(dl @ fa.n)
            if best is None or abs(dn) < abs(best[1]):
                best = (z, dn, dl - dn * fa.n, X0, X1)
        z, dn, dp, X0, X1 = best
        mid0 = ((X0 + X1) / 2.0).tolist()
        rec = {
            "kind": "edge_align",
            "bodies": [short_name(a)] + [short_name(r_) for r_ in refs],
            "source": source,
            "edge": {"corners": [i, j], "mid": mid0, "face": int(z > 0), "length": float(np.linalg.norm(X1 - X0))},
            "target_line": {"point": [float(v) for v in q], "direction": [float(v) for v in e]},
            "offset": {"in_plane": float(np.linalg.norm(dp)), "normal": dn},
            "locator": mid0,
            "volume_delta": None,
        }
        if fid is not None:
            rec["feature"] = fid
        what = (
            f"outline edge {i}-{j} of {short_name(a)} (face {int(z > 0)}, {np.linalg.norm(X1 - X0) * 1e3:.1f} mm) is "
            f"{np.linalg.norm(dp) * 1e3:.4f} mm in its plane and {dn * 1e3:+.4f} mm along its normal off the line of "
            f"the through-thickness corner edge(s) of {', '.join(short_name(r_) for r_ in refs)}"
        )
        if np.linalg.norm(dp) <= EXACT and abs(dn) <= EXACT:
            state.aligned[(a, i, j)] = (q, e, source)
            return False
        if not force and state.is_vetoed("edge_align", a, *refs):
            state.record_veto("edge_align", [a] + list(refs), what, mid0)
            state.adj[-1].update(source=source, edge=rec["edge"], target_line=rec["target_line"])
            return False
        why_not = None
        if any(len(cs[x]) > 2 and cs[x][2] for x in (i, j)):
            why_not = "a corner of the edge is rounded"
        elif abs(dn) > (rc.tol if force else 1e-6) and np.linalg.norm(dp) <= EXACT:
            why_not = f"the offset is along the plate's normal ({dn * 1e3:+.4f} mm): the outline cannot absorb it and the plate is not shifted"
        elif not force and abs(dn) > 1e-6:
            why_not = f"the offset has {dn * 1e3:+.4f} mm along the plate's normal that the outline cannot absorb (the plate is not shifted)"
        new = []
        if not why_not:
            q2, e2 = fa.uv(q - (z + fa.z0) * fa.n), np.array([float(e @ fa.x), float(e @ fa.y)])
            e2 = e2 / np.linalg.norm(e2)
            for ci, cn in ((i, (i - 1) % n), (j, (j + 1) % n)):
                u, un = np.array(cs[ci][:2], float), np.array(cs[cn][:2], float)
                s = u - un
                ls = float(np.linalg.norm(s))
                perp = np.array([-e2[1], e2[0]])
                s = s / ls if ls > 1e-9 and abs(float((s / ls) @ perp)) >= 0.3 else perp
                lam = float(((q2 - u) @ perp) / (s @ perp))
                if ls > 1e-9 and lam < -(ls - 1e-6) and abs(float((u - un) @ perp)) / ls >= 0.3:
                    why_not = "the move would consume a side edge"
                new.append(u + lam * s)
        mv = max((float(np.linalg.norm(nw - np.array(cs[ci][:2], float))) for nw, ci in zip(new, (i, j))), default=0.0)
        if not why_not and not force and mv > 2 * rc.align_tol:
            why_not = f"the corners would move {mv * 1e3:.3f} mm (more than twice align_tol)"
        if not why_not:
            off_ = None
            for c_ in names:
                if c_ == a or c_ in refs:
                    continue
                if 1.0 - abs(float(F[c_].n @ fa.n)) < rc.par:
                    fc_ = F[c_]
                    if abs(float(fc_.n @ (fa.w(0, 0, fa.t / 2.0) - fc_.w(0, 0, fc_.t / 2.0)))) < (fa.t + fc_.t) / 2.0:
                        m2 = fc_.uv((face_edge(a, i, j, 0.0)[0] + face_edge(a, i, j, 0.0)[1]) / 2.0)
                        if footprint(P[c_]).exterior.distance(Point(*m2)) < 1e-6:
                            off_ = c_
                    continue
                for nc, dc in F[c_].planes():
                    for ci, nw in zip((i, j), new):
                        for z_ in (0.0, fa.t / 2.0, fa.t):
                            Y0, Y1 = fa.w(cs[ci][0], cs[ci][1], z_), fa.w(nw[0], nw[1], z_)
                            if (
                                abs(float(nc @ Y0 - dc)) < 1e-6
                                and abs(float(nc @ Y1 - dc)) > abs(float(nc @ Y0 - dc)) + 1e-9
                                and footprint(P[c_], rc.tol).contains(Point(*F[c_].uv(Y0)))
                            ):
                                off_ = c_
            dig_ = None
            for c_ in names:
                if c_ == a:
                    continue
                fc_ = F[c_]
                lo_ = float(fc_.n @ fc_.o) + fc_.z0
                fpc_ = None
                for ci, nw in zip((i, j), new):
                    for z_ in (0.0, fa.t / 2.0, fa.t):
                        Y0, Y1 = fa.w(cs[ci][0], cs[ci][1], z_), fa.w(nw[0], nw[1], z_)
                        h0_, h1_ = float(fc_.n @ Y0) - lo_, float(fc_.n @ Y1) - lo_
                        if not (1e-6 < h1_ < fc_.t - 1e-6):
                            continue
                        fpc_ = fpc_ or footprint(P[c_], -1e-6)
                        if fpc_.contains(Point(*fc_.uv(Y1))) and not (
                            2e-6 < h0_ < fc_.t - 2e-6 and footprint(P[c_], -2e-6).contains(Point(*fc_.uv(Y0)))
                        ):
                            dig_ = c_
            if dig_ and not force:
                why_not = f"a corner would enter another plate ({short_name(dig_)})"
            elif off_ and not force:
                why_not = f"the edge lies on a face of {short_name(off_)} (a contact): the move would take it off"
            elif off_:
                notes = list(notes) + [
                    f"NOTE the edge leaves a face of {short_name(off_)} it lay on: forced by the journal"
                ]
        if why_not:
            state.adj.append(
                {
                    **rec,
                    "status": "skipped",
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "needed_move": float(np.linalg.norm(dp)),
                    "why": "not applied (" + why_not + "): " + what,
                }
            )
            return False
        cs = list(cs)
        for ci, nw in zip((i, j), new):
            cs[ci] = (float(nw[0]), float(nw[1])) + tuple(cs[ci][2:])
        P[a].corners = cs
        state.aligned[(a, i, j)] = (q, e, source)
        rec.update(
            max_move=mv,
            normal_residual=dn,
            why=what
            + f": its corners slid {mv * 1e3:.4f} mm along the adjacent side edges onto the line"
            + (
                f"; {dn * 1e3:+.4f} mm along the normal remains (reported, the plate is not shifted)"
                if abs(dn) > EXACT
                else ""
            )
            + "".join("; " + n_ for n_ in notes),
        )
        state.adj.append(rec)
        return True

    def corner_edges(b):
        fb = F[b]
        return [(fb.w(c[0], c[1], fb.t / 2.0), k) for k, c in enumerate(P[b].corners) if not (len(c) > 2 and c[2])]

    forced = set()
    plate_names = [n for n in names if n in P0 and len(P[n].corners) == len(P0[n].corners)]
    for op in [o for o in projections if o.get("op") == "align_edge"]:
        fid = op.get("id") or op.get("feature")
        ee = _proj_part(op, "edge")
        prm = op.get("params") or {}
        tos = prm.get("to") or op.get("to") or []
        tos = [tos] if isinstance(tos, dict) else list(tos)
        refs_ = (prm.get("input_refs") or op.get("input_refs") or {}).get("to") or []
        refs_ = [refs_] if isinstance(refs_, str) else list(refs_)
        err, pts, rb = None, [], []
        a = _body_named(ee, plate_names)
        hits = resolve_outline_edge(ee, P0, [a]) if a and ee.get("locator") else []
        if len(hits) != 1:
            err = f"edge ({ee.get('ref') or ee.get('body')}, locator {ee.get('locator')}) matches {len(hits)} outline edges (need exactly 1)"
        elif not tos:
            err = "no 'to' edge in the op"
        for q_, t_ in enumerate(tos if not err else []):
            t_ = dict(t_)
            if q_ < len(refs_) and not t_.get("ref"):
                t_["ref"] = refs_[q_]
            b = _body_named(t_, names)
            if b is None or not t_.get("locator"):
                err = f"'to' edge {q_} ({t_.get('ref') or t_.get('body')}): body not among the plates or no locator"
                break
            lq = np.asarray(t_["locator"], float)
            hb = [
                m
                for m, _k in corner_edges(b)
                if np.linalg.norm(m - lq) <= 2e-3
                and (t_.get("length") is None or abs(F[b].t - float(t_["length"])) <= 2e-3)
            ]
            if len(hb) != 1:
                err = f"'to' edge {q_} at {t_['locator']} matches {len(hb)} through-thickness corner edges of {short_name(b)} (need exactly 1)"
                break
            pts.append((hb[0], F[b].n))
            rb.append(b)
        if not err:
            _, i, j = hits[0]
            X0, X1 = face_edge(a, i, j, 0.0)
            d = (X1 - X0) / np.linalg.norm(X1 - X0)
            M = np.array([p for p, _ in pts])
            e = M[-1] - M[0] if np.linalg.norm(M[-1] - M[0]) > 1e-6 else pts[0][1]
            e = e / np.linalg.norm(e)
            off = max(float(np.linalg.norm((p - M[0]) - float((p - M[0]) @ e) * e)) for p, _ in pts)
            if abs(float(d @ e)) < 0.996:
                err = f"the edge is {np.degrees(np.arccos(min(1.0, abs(float(d @ e))))):.2f} deg off the line of the 'to' edges (not an alignment)"
            elif off > 1e-5 or any(abs(float(n_ @ e)) < 0.9999 for _, n_ in pts):
                err = f"the 'to' edges do not lie on one line (off {off * 1e3:.4f} mm)"
        if err:
            state.adj.append(
                {
                    "kind": "edge_align",
                    "status": "unresolved",
                    "source": "journal",
                    "feature": fid,
                    "bodies": [short_name(str(ee.get("ref") or ee.get("body") or "?").split(":")[0])],
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": ee.get("locator"),
                    "why": "journal align_edge NOT applied (nothing is guessed): " + err,
                }
            )
            continue
        forced.add((a, i, j))
        do(
            a,
            i,
            j,
            M.mean(axis=0),
            e if float(e @ d) > 0 else -e,
            list(dict.fromkeys(rb)),
            "journal",
            fid,
            force=True,
            notes=[
                f"edge by the op's locator ({ee.get('ref') or 'no ref'}); line through {len(pts)} corner edge(s): "
                + ", ".join(str(r_) for r_ in refs_)
            ],
        )
    if rc.align_tol <= 0:
        return
    order = sorted(plate_names, key=lambda n: (-vol0[n], n))
    for a in order:
        fa = F[a]
        refs = []
        for b in names:
            if b == a or vol0[b] <= vol0[a] or abs(float(fa.n @ F[b].n)) > rc.perp:
                continue
            refs += [(m, F[b].n, b) for m, _ in corner_edges(b)]
        if not refs:
            continue
        n = len(P[a].corners)
        for i in range(n):
            j = (i + 1) % n
            if (a, i, j) in forced or (a, i, j) in state.aligned:
                continue
            cs = P[a].corners
            if any(len(cs[x]) > 2 and cs[x][2] for x in (i, j)):
                continue
            for z in (0.0, fa.t):
                X0, X1 = face_edge(a, i, j, z)
                L = float(np.linalg.norm(X1 - X0))
                if L < 4 * rc.align_tol:
                    continue
                d = (X1 - X0) / L
                hit = []
                for m, nb, b in refs:
                    if abs(float(nb @ d)) < cos_par:
                        continue
                    lam = float((m - X0) @ d)
                    dl = (m - X0) - lam * d
                    tb = F[b].t
                    if (
                        -tb / 2.0 - rc.align_tol <= lam <= L + tb / 2.0 + rc.align_tol
                        and np.linalg.norm(dl) <= rc.align_tol
                    ):
                        hit.append((float(np.linalg.norm(dl)), m, nb if float(nb @ d) > 0 else -nb, b, lam))
                if not hit:
                    continue
                hit.sort(key=lambda t: t[0])
                grp = [
                    h
                    for h in hit
                    if np.linalg.norm((h[1] - hit[0][1]) - float((h[1] - hit[0][1]) @ hit[0][2]) * hit[0][2]) <= 1e-6
                ]
                M = np.array([h[1] for h in grp])
                lo, hi = min(grp, key=lambda h: h[4]), max(grp, key=lambda h: h[4])
                e = hi[1] - lo[1] if np.linalg.norm(hi[1] - lo[1]) > 0.5 * L else hit[0][2]
                e = e / np.linalg.norm(e)
                if hit[0][0] <= EXACT and len(grp) == 1:
                    break
                if do(
                    a,
                    i,
                    j,
                    M.mean(axis=0),
                    e if float(e @ d) > 0 else -e,
                    list(dict.fromkeys(h[3] for h in grp)),
                    "auto",
                ):
                    break
                break


def angled_projections(
    state: ReconstructState, kernel: Kernel | None, cfg: HexPipeConfig, projections: list[dict]
) -> None:
    """Two-sided kink extensions and one-sided angled projections (journal ops first, then auto)."""
    rc = cfg.reconstruct
    P, F, P0, names = state.P, state.F, state.P0, state.names
    done: set[tuple[str, int]] = set()

    def carry(a, i, j, b, k, l):
        ch = False
        for x, y, ey in ((a, b, (k, l)), (b, a, (i, j))):
            if (y,) + tuple(ey) not in state.aligned:
                continue
            q, e, src_ = state.aligned[(y,) + tuple(ey)]
            if src_ != "journal":
                continue
            fx = F[x]
            if abs(float(e @ fx.n)) > 1e-3:
                continue
            d = min((float(q @ nx - dx) for nx, dx in fx.planes()), key=abs)
            if not (EXACT < abs(d) <= rc.tol):
                continue
            rec = {
                "kind": "edge_align",
                "bodies": [short_name(x), short_name(y)],
                "source": "auto",
                "locator": [float(v) for v in q],
                "target_line": {"point": [float(v) for v in q], "direction": [float(v) for v in e]},
                "volume_delta": 0.0,
            }
            what = (
                f"face plane of {short_name(x)} is {d * 1e3:+.4f} mm off the line the end edge of "
                f"{short_name(y)} was aligned to (their kink line)"
            )
            pc = _parallel_contact(state, x, rc)
            if state.is_vetoed("edge_align", x, y):
                state.record_veto("edge_align", [x, y], what, rec["locator"])
            elif pc:
                state.adj.append(
                    {
                        **rec,
                        "status": "skipped",
                        "max_move": 0.0,
                        "needed_move": abs(d),
                        "why": (
                            f"not applied (a parallel plate, {short_name(pc)}, shares a plane level with "
                            f"{short_name(x)}: the shift would break that contact): " + what
                        ),
                    }
                )
            else:
                P[x].z_offset += d
                F[x] = PlateFrame(P[x])
                state.zshift.add(x)
                state.adj.append(
                    {
                        **rec,
                        "max_move": abs(d),
                        "why": what
                        + f": {short_name(x)} shifted {d * 1e3:+.4f} mm along its normal so the kink line is that line",
                    }
                )
                ch = True
        return ch

    def slide(a, ci, d, b, k):
        fa, fb = F[a], F[b]
        nb, db = fb.planes()[k]
        c = P[a].corners[ci]
        X = fa.w(c[0], c[1], fa.t / 2.0)
        den = float(nb @ d)
        s_mid = float((db - nb @ X) / den)
        ext = fa.t / 2.0 * abs(float(nb @ fa.n)) / abs(den)
        return X, s_mid, ext

    def third(a, b, moves):
        fa = F[a]
        for c_ in names:
            if c_ in (a, b):
                continue
            fc = F[c_]
            fpc = footprint(P[c_], -1e-6)
            lo = float(fc.n @ fc.o) + fc.z0

            def inside(Y):
                h_ = float(fc.n @ Y) - lo
                return 1e-6 < h_ < fc.t - 1e-6 and fpc.contains(Point(*fc.uv(Y)))

            for uv0, uv1 in moves:
                for z_ in (0.0, fa.t / 2.0, fa.t):
                    if inside(fa.w(uv0[0], uv0[1], z_)):
                        continue
                    if any(inside(fa.w(*(uv0 + lam * (uv1 - uv0)), z_)) for lam in (0.25, 0.5, 0.75, 1.0)):
                        return c_
        return None

    def end_cutters(a, i, j):
        pa, fa = P[a], F[a]
        if not pa.cutters or kernel is None:
            return list(pa.cutters), []
        bk = kernel.backend
        u0, u1 = np.array(pa.corners[i][:2], float), np.array(pa.corners[j][:2], float)
        e = (u1 - u0) / np.linalg.norm(u1 - u0)
        keep, drop = [], []
        for c in pa.cutters:
            try:
                pts = [fa.uv(p) for p in bk.vertex_points(bk.deserialize_brep(c))]
                far = max(abs(float((q - u0)[0] * e[1] - (q - u0)[1] * e[0])) for q in pts)
            except Exception:  # noqa: BLE001
                far = 1e9
            (drop if far <= END_CUT_REACH else keep).append(c)
        return keep, drop

    def on_face(a, ci, d):
        fa = F[a]
        c = P[a].corners[ci]
        X = fa.w(c[0], c[1], fa.t / 2.0)
        for b in names:
            fb = F[b]
            if b == a or abs(float(fa.n @ fb.n)) > rc.perp or abs(float(fb.n @ d)) > 1e-3:
                continue
            if min(abs(float(nb @ X - db)) for nb, db in fb.planes()) < 1e-7:
                e = np.cross(fa.n, fb.n)
                e /= np.linalg.norm(e)
                return e if float(e @ d) > 0 else -e
        return d

    def sides(a, i, j):
        fa, cs = F[a], P[a].corners
        n = len(cs)
        if n < 4 or any(len(cs[x]) > 2 and cs[x][2] for x in (i, j)):
            return None
        ui, uj = np.array(cs[i][:2], float), np.array(cs[j][:2], float)
        pi_, nj_ = np.array(cs[(i - 1) % n][:2], float), np.array(cs[(j + 1) % n][:2], float)
        if min(float(np.linalg.norm(ui - pi_)), float(np.linalg.norm(uj - nj_)), float(np.linalg.norm(uj - ui))) < 1e-6:
            return None
        d2i = (ui - pi_) / np.linalg.norm(ui - pi_)
        d2j = (uj - nj_) / np.linalg.norm(uj - nj_)
        e2 = (uj - ui) / np.linalg.norm(uj - ui)
        if abs(float(d2i[0] * e2[1] - d2i[1] * e2[0])) < 0.3 or abs(float(d2j[0] * e2[1] - d2j[1] * e2[0])) < 0.3:
            return None
        return on_face(a, i, d2i[0] * fa.x + d2i[1] * fa.y), on_face(a, j, d2j[0] * fa.x + d2j[1] * fa.y)

    def kink(a, i, j, b, k, l):
        sa, sb = sides(a, i, j), sides(b, k, l)
        if sa is None or sb is None:
            return None
        fa, fb = F[a], F[b]
        if min(abs(float(fb.n @ d)) for d in sa) < ANG_SIN_MIN or min(abs(float(fa.n @ d)) for d in sb) < ANG_SIN_MIN:
            return None
        if float(fb.n @ sa[0]) * float(fb.n @ sa[1]) < 0 or float(fa.n @ sb[0]) * float(fa.n @ sb[1]) < 0:
            return None
        oB = 1 if float(fb.n @ sa[0]) > 0 else 0
        oA = 1 if float(fa.n @ sb[0]) > 0 else 0
        nAo, nBo = (fa.n if oA else -fa.n), (fb.n if oB else -fb.n)
        if float(nAo @ nBo) < 0.05:
            return None
        out: dict = {"oA": oA, "oB": oB}
        for key, x, cs_, ds, fx, fy, ox, oy in (
            ("A", a, (i, j), sa, fa, fb, oA, oB),
            ("B", b, (k, l), sb, fb, fa, oB, oA),
        ):
            (ny, dyo), (_, dyi) = fy.planes()[oy], fy.planes()[1 - oy]
            mv, pro, lo, uvs = [], [], [], []
            for ci, d in zip(cs_, ds):
                c = P[x].corners[ci]
                Xo = fx.w(c[0], c[1], fx.t if ox else 0.0)
                Xi = fx.w(c[0], c[1], 0.0 if ox else fx.t)
                den = float(ny @ d)
                s_o, s_i = float((dyo - ny @ Xo) / den), float((dyi - ny @ Xi) / den)
                m = max(s_o, 0.0) if (x,) + tuple(cs_) in state.aligned and abs(s_o) <= 1e-5 else max(s_o, s_i, 0.0)
                mv.append(m)
                pro.append((m - s_o) * abs(den))
                lo.append(Xo + s_o * d)
                uv0 = np.array(c[:2], float)
                uvs.append((uv0, uv0 + m * np.array([float(d @ fx.x), float(d @ fx.y)])))
                out.setdefault("deep" + key, []).append(min(s_o, s_i))
                out.setdefault("deep_n" + key, []).append(min(s_o, s_i) * abs(den))
                out.setdefault("inner" + key, []).append(max(s_i, 0.0))
            out.update({"mv" + key: mv, "pro" + key: pro, "lo" + key: lo, "uv" + key: uvs, "d" + key: ds[0]})
        e = out["loA"][1] - out["loA"][0]
        L = float(np.linalg.norm(e))
        if L < 1e-6:
            return None
        e /= L
        tb = sorted(float((p - out["loA"][0]) @ e) for p in out["loB"])
        off = max(float(np.linalg.norm((p - out["loA"][0]) - float((p - out["loA"][0]) @ e) * e)) for p in out["loB"])
        ov = min(L, tb[1]) - max(0.0, tb[0])
        if off > 1e-6 or ov < 0.5 * min(L, tb[1] - tb[0]):
            return None
        out.update(line={"point": out["loA"][0].tolist(), "direction": e.tolist(), "length": ov}, nAo=nAo, nBo=nBo)
        out["need"] = max(out["mvA"] + out["mvB"])
        out["trim"] = max(out["proA"] + out["proB"])
        out["inner_gap"] = max(out["innerA"] + out["innerB"], default=0.0)
        return out

    def apply_kink(a, i, j, b, k, l, g, source, feature=None, notes=(), force=False):
        fa, fb = F[a], F[b]

        def mid(f_, x_, cs_, o_):
            p0 = f_.w(*P[x_].corners[cs_[0]][:2], f_.t if o_ else 0.0)
            p1 = f_.w(*P[x_].corners[cs_[1]][:2], f_.t if o_ else 0.0)
            return ((p0 + p1) / 2.0).tolist()

        rec = {
            "kind": "kink_extension",
            "bodies": [short_name(a), short_name(b)],
            "source": source,
            "edges": [
                {"body": short_name(a), "corners": [i, j], "mid": mid(fa, a, (i, j), g["oA"])},
                {"body": short_name(b), "corners": [k, l], "mid": mid(fb, b, (k, l), g["oB"])},
            ],
            "kink_line": g["line"],
            "directions": {short_name(a): g["dA"].tolist(), short_name(b): g["dB"].tolist()},
            "moves": {short_name(a): max(g["mvA"]), short_name(b): max(g["mvB"])},
            "max_move": float(g["need"]),
            "end_trim": {short_name(a): max(g["proA"]), short_name(b): max(g["proB"])},
            "locator": (
                np.asarray(g["line"]["point"]) + 0.5 * g["line"]["length"] * np.asarray(g["line"]["direction"])
            ).tolist(),
        }
        if feature is not None:
            rec["feature"] = feature
        ang = float(np.degrees(np.arccos(min(1.0, abs(float(fa.n @ fb.n))))))
        what = (
            f"kink {ang:.1f} deg: end edge {i}-{j} of {short_name(a)} slid {max(g['mvA']) * 1e3:.2f} mm and end edge "
            f"{k}-{l} of {short_name(b)} {max(g['mvB']) * 1e3:.2f} mm along their own directions to the kink line "
            f"(outer face ^ outer face); end overshoot past the other's outer face trimmed at that plane: "
            f"{short_name(a)} {max(g['proA']) * 1e3:.3f} mm, {short_name(b)} {max(g['proB']) * 1e3:.3f} mm; "
            "the overlap goes to one plate (overlap cut): one exact shared face" + "".join("; " + n_ for n_ in notes)
        )
        if g["need"] <= ANG_MIN_MOVE and g["trim"] <= ANG_MIN_MOVE:
            return False
        why_not = None
        if not force:
            if state.is_vetoed("kink_extension", a, b) or state.is_vetoed("kink_extension", b, a):
                state.record_veto("kink_extension", [a, b], what, rec["locator"])
                state.adj[-1].update(source=source, edges=rec["edges"], kink_line=rec["kink_line"])
                return False
            miter_lim = (
                max(rc.angled_tol, min(2.0 * rc.angled_tol, 1.5 * max(fa.t, fb.t)))
                if g.get("inner_gap", g["need"]) <= rc.angled_tol
                else rc.angled_tol
            )
            if g["need"] > miter_lim:
                why_not = f"the slide {g['need'] * 1e3:.2f} mm exceeds angled_tol {miter_lim * 1e3:.1f} mm"
            elif any(
                (x, c) in done
                for x, cs_, mvs in ((a, (i, j), g["mvA"]), (b, (k, l), g["mvB"]))
                if max(mvs) > 1e-6
                for c in cs_
            ):
                why_not = "a corner of an edge is already projected"
            else:
                c_ = third(a, b, g["uvA"]) or third(b, a, g["uvB"])
                if c_:
                    why_not = f"a corner would enter a third plate ({short_name(c_)})"
        if why_not:
            state.adj.append(
                {
                    **rec,
                    "status": "skipped",
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "needed_move": float(g["need"]),
                    "why": "not applied (" + why_not + "): " + what,
                }
            )
            return False
        # Capture pre-slide outer/inner corner positions before moving so any perpendicular web plate
        # sandwiched against a kinked plate can follow the kink extension cleanly.
        pre_kink = []
        for x, cs_, uvs, mvs, ox, other, oy, o_cs, o_uvs in (
            (a, (i, j), g["uvA"], g["mvA"], g["oA"], b, g["oB"], (k, l), g["uvB"]),
            (b, (k, l), g["uvB"], g["mvB"], g["oB"], a, g["oA"], (i, j), g["uvA"]),
        ):
            if max(mvs) > 1e-6:
                fx, fy = F[x], F[other]
                pre_kink.append(
                    (
                        x,
                        other,
                        fx.w(*uvs[0][0], fx.t if ox else 0.0),
                        fx.w(*uvs[1][0], fx.t if ox else 0.0),
                        fx.w(*uvs[0][1], fx.t if ox else 0.0),
                        fx.w(*uvs[1][1], fx.t if ox else 0.0),
                        fy.planes()[1 - oy],
                        fy.w(*o_uvs[0][1], 0.0 if oy else fy.t),
                        fy.w(*o_uvs[1][1], 0.0 if oy else fy.t),
                    )
                )
        for x, cs_, uvs, mvs, pro, n_o, fy, oy, other in (
            (a, (i, j), g["uvA"], g["mvA"], g["proA"], g["nBo"], fb, g["oB"], b),
            (b, (k, l), g["uvB"], g["mvB"], g["proB"], g["nAo"], fa, g["oA"], a),
        ):
            if max(mvs) > 1e-6:
                keep, drop = end_cutters(x, *cs_)
                if drop:
                    P[x].cutters = keep
                    what += f"; {len(drop)} end-preparation cutter(s) of {short_name(x)} at the edge dropped"
                cs = list(P[x].corners)
                for ci, (_uv0, uv1) in zip(cs_, uvs):
                    cs[ci] = (float(uv1[0]), float(uv1[1])) + tuple(cs[ci][2:])
                    done.add((x, ci))
                P[x].corners = cs
            if max(pro) > 1e-7:
                d_o = fy.planes()[oy][1]
                state.kink_trims.append((x, n_o.tolist(), float(d_o if oy else -d_o), other))
        # Carry any perpendicular web plate whose notched corner sat on the pre-slide outer corner
        # of the kinked plate and whose adjacent corner lay on the partner plate's inner face.
        for x, other, p0_old, p1_old, p0_new, p1_new, (ni_y, di_y), qi0_new, qi1_new in pre_kink:
            fx, fy = F[x], F[other]
            e_old = p1_old - p0_old
            L_old = float(np.linalg.norm(e_old))
            if L_old < 1e-6:
                continue
            e_dir = e_old / L_old
            for w in plate_names:
                if w in (a, b):
                    continue
                fw = F[w]
                if abs(float(fw.n @ fx.n)) > rc.perp or abs(float(fw.n @ fy.n)) > rc.perp:
                    continue
                if abs(abs(float(fw.n @ e_dir)) - 1.0) > rc.par:
                    continue
                # Check that web plate w is adjacent along e_dir (within its thickness of x's edge)
                w_lo = float(fw.n @ fw.o) + fw.z0
                w_hi = w_lo + fw.t
                x_s = sorted((float(fw.n @ p0_old), float(fw.n @ p1_old)))
                if w_hi < x_s[0] - 2e-3 or w_lo > x_s[1] + 2e-3:
                    continue
                wcs = list(P[w].corners)
                nw = len(wcs)
                changed_w = False
                for ci in range(nw):
                    if len(wcs[ci]) > 2 and wcs[ci][2]:
                        continue
                    Pw = fw.w(wcs[ci][0], wcs[ci][1], fw.t / 2.0)
                    # Distance in plane perpendicular to fw.n from Pw to pre-slide outer kink line
                    dp_old = Pw - p0_old
                    dp_perp = dp_old - float(dp_old @ fw.n) * fw.n
                    if float(np.linalg.norm(dp_perp)) > 2e-3:
                        continue
                    # Move ci to new outer kink line (projected onto w's plane)
                    uv_outer = fw.uv(p0_new)
                    wcs[ci] = (float(uv_outer[0]), float(uv_outer[1])) + tuple(wcs[ci][2:])
                    changed_w = True
                    # If an adjacent corner sits on the partner's inner face (notched kink corner),
                    # carry it to the partner's new inner kink corner so the web stays flush.
                    for cj in ((ci - 1) % nw, (ci + 1) % nw):
                        if len(wcs[cj]) > 2 and wcs[cj][2]:
                            continue
                        Pj = fw.w(wcs[cj][0], wcs[cj][1], fw.t / 2.0)
                        if (
                            abs(float(ni_y @ Pj - di_y)) <= 2e-3
                            and float(np.linalg.norm(Pj - Pw)) <= max(fx.t, fy.t) * 2.5
                        ):
                            uv_inner = fw.uv(qi0_new)
                            wcs[cj] = (float(uv_inner[0]), float(uv_inner[1])) + tuple(wcs[cj][2:])
                    break
                if changed_w:
                    P[w].corners = wcs
                    state.adj.append(
                        {
                            "kind": "kink_extension",
                            "bodies": [short_name(w), short_name(x), short_name(other)],
                            "source": "auto",
                            "max_move": float(
                                np.linalg.norm((p0_new - p0_old) - float((p0_new - p0_old) @ fw.n) * fw.n)
                            ),
                            "locator": p0_new.tolist(),
                            "why": (
                                f"web plate {short_name(w)} corner carried with kink extension of "
                                f"{short_name(x)} onto {short_name(other)}"
                            ),
                        }
                    )
        rec["why"] = what
        state.adj.append(rec)
        return True

    def apply_one(a, i, j, b, k, di, dj, source, feature=None, notes=(), force=False):
        fa, fb, pa = F[a], F[b], P[a]
        nb, db = fb.planes()[k]
        moves, tot = [], []
        for ci, d in ((i, di), (j, dj)):
            _X, s_mid, ext = slide(a, ci, d, b, k)
            uv0 = np.array(pa.corners[ci][:2], float)
            d2 = np.array([float(d @ fa.x), float(d @ fa.y)])
            moves.append((uv0, uv0 + (s_mid + ext) * d2))
            tot.append(s_mid + ext)
        mid0 = (fa.w(*moves[0][0], fa.t / 2.0) + fa.w(*moves[1][0], fa.t / 2.0)) / 2.0
        ang = float(np.degrees(np.arcsin(min(1.0, abs(float(fa.n @ nb))))))
        rec = {
            "kind": "angled_projection",
            "bodies": [short_name(a), short_name(b)],
            "source": source,
            "edge": {"corners": [i, j], "mid": mid0.tolist()},
            "plane": {"normal": nb.tolist(), "offset": float(db), "face": k},
            "direction": di.tolist(),
            "max_move": float(max(abs(t_) for t_ in tot)),
            "locator": mid0.tolist(),
        }
        if feature is not None:
            rec["feature"] = feature
        what = (
            f"end edge {i}-{j} of {short_name(a)} ({90 - ang:.1f} deg to {short_name(b)}) slid {max(tot) * 1e3:.2f} mm "
            f"along its own direction {np.round(di, 4).tolist()} so that its whole thickness passes {short_name(b)} "
            f"face {k} (n.x = {db:.5f}); {short_name(b)} trims it (exact bevelled end on the face)"
            + "".join("; " + n_ for n_ in notes)
        )
        if max(abs(t_) for t_ in tot) <= ANG_MIN_MOVE:
            return
        why_not = None
        if not force:
            if state.is_vetoed("angled_projection", a, b):
                state.record_veto("angled_projection", [a, b], what, mid0.tolist())
                state.adj[-1].update(source=source, edge=rec["edge"], plane=rec["plane"], direction=rec["direction"])
                return
            if max(tot) > rc.angled_tol:
                why_not = f"the slide {max(tot) * 1e3:.2f} mm exceeds angled_tol {rc.angled_tol * 1e3:.1f} mm"
            elif fa.t * abs(float(fa.n @ nb)) > fb.t + 1e-9:
                why_not = (
                    f"the extended end would pass through {short_name(b)} "
                    f"({fa.t * abs(float(fa.n @ nb)) * 1e3:.1f} mm deep, {short_name(b)} is {fb.t * 1e3:.1f} mm)"
                )
            elif (a, i) in done or (a, j) in done:
                why_not = "a corner of the edge is already projected onto another plate"
            else:
                c_ = third(a, b, moves)
                if c_:
                    why_not = f"a corner would enter a third plate ({short_name(c_)})"
        if why_not:
            state.adj.append(
                {
                    **rec,
                    "status": "skipped",
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "needed_move": rec["max_move"],
                    "why": "not applied (" + why_not + "): " + what,
                }
            )
            return
        if force:
            c_ = third(a, b, moves)
            if c_:
                what += f"; NOTE a corner enters a third plate ({short_name(c_)}): forced by the journal"
        keep_, drop_ = end_cutters(a, i, j)
        if drop_:
            pa.cutters = keep_
            rec["cutters_dropped"] = len(drop_)
            what += f"; {len(drop_)} end-preparation cutter(s) of {short_name(a)} at the edge (weld bevel) dropped: the extension replaces it"
        cs = list(pa.corners)
        for ci, (_uv0, uv1) in zip((i, j), moves):
            cs[ci] = (float(uv1[0]), float(uv1[1])) + tuple(cs[ci][2:])
            done.add((a, ci))
        pa.corners = cs
        state.forced_overlaps.add((a, b))
        rec["locator"] = ((fa.w(*moves[0][1], fa.t / 2.0) + fa.w(*moves[1][1], fa.t / 2.0)) / 2.0).tolist()
        rec["why"] = what
        state.adj.append(rec)

    forced_edges = set()
    plate_names = [n for n in names if n in P0 and len(P[n].corners) == len(P0[n].corners)]

    def kink_candidates(a, i, j, limit, past=None):
        past = limit if past is None else past
        out = []
        for b in plate_names:
            c = abs(float(F[a].n @ F[b].n))
            if b == a or c <= rc.perp or 1.0 - c <= rc.par:
                continue
            nb_ = len(P[b].corners)
            for k in range(nb_):
                l = (k + 1) % nb_
                g = kink(a, i, j, b, k, l)
                if not g or g["need"] > limit or g["trim"] > past:
                    continue
                # If partner edge (b, k, l) already slid to the kink line for a coplanar sibling
                # (so mvB == 0), allow deepB up to -limit so the remaining sibling slides onto it too.
                # Otherwise bound normal penetration (deep_n) by -past so acute-angle kinks are not
                # rejected solely by the 1/sin(theta) projection factor.
                ok_a = min(g["deep_nA"]) >= -past and min(g["deepA"]) >= -limit
                ok_b = (
                    min(g["deepB"]) >= -limit
                    if ((b, k, l) in forced_edges and max(g["mvB"]) <= 1e-6)
                    else (min(g["deep_nB"]) >= -past and min(g["deepB"]) >= -limit)
                )
                if ok_a and ok_b:
                    out.append((g["need"], b, k, l, g))
        return sorted(out, key=lambda t: t[0])

    for op in [o for o in projections if o.get("op") == "extend_and_fuse"]:
        fid = op.get("id") or op.get("feature")
        ee, pp = _proj_part(op, "edge"), _proj_part(op, "partner")
        err, notes = None, []
        a = _body_named(ee, plate_names)
        hits = resolve_outline_edge(ee, P0, [a]) if a and ee.get("locator") else []
        if len(hits) != 1:
            err = f"edge ({ee.get('ref') or ee.get('body')}, locator {ee.get('locator')}) matches {len(hits)} outline edges (need exactly 1)"
        else:
            _, i, j = hits[0]
            ph = resolve_outline_edge(pp, P0, [n for n in plate_names if n != a]) if pp.get("locator") else []
            if len(ph) == 1:
                carry(a, i, j, *ph[0])
            geo = kink_candidates(a, i, j, 4 * max(rc.angled_tol, 0.03))
            if pp.get("locator"):
                if len(ph) != 1:
                    err = f"partner edge at {pp.get('locator')} matches {len(ph)} outline edges of the plates (need exactly 1): {[short_name(h[0]) for h in ph]}"
                else:
                    b, k, l = ph[0]
                    g = kink(a, i, j, b, k, l)
                    if g is None:
                        err = f"partner edge {k}-{l} of {short_name(b)} does not face the edge across a kink"
                    notes.append(
                        f"partner by the op's locator: {short_name(b)} outline edge {k}-{l} ({pp.get('ref') or 'no ref'})"
                    )
            elif len(geo) == 1 or (len(geo) > 1 and geo[0][0] < 0.5 * geo[1][0] - 1e-9):
                _, b, k, l, g = geo[0]
                notes.append(f"NO partner in the op: resolved geometrically to {short_name(b)} outline edge {k}-{l}")
            else:
                err = (
                    f"no partner in the op and the geometric search finds {len(geo)} facing end edges (need exactly 1)"
                )
        if err:
            state.adj.append(
                {
                    "kind": "kink_extension",
                    "status": "unresolved",
                    "source": "journal",
                    "feature": fid,
                    "bodies": [short_name(str(ee.get("ref") or ee.get("body") or "?").split(":")[0])],
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": ee.get("locator"),
                    "why": "journal extend_and_fuse NOT applied (nothing is guessed): " + err,
                }
            )
            continue
        forced_edges.update({(a, i, j), (b, k, l)})
        apply_kink(a, i, j, b, k, l, g, "journal", fid, notes, force=True)

    for op in [o for o in projections if o.get("op") == "project_edge"]:
        fid = op.get("id") or op.get("feature")
        r, err = resolve_projection(op, P0)
        if r is not None and len(P[r["a"]].corners) != len(P0[r["a"]].corners):
            r, err = None, "the outline of the plate changed its vertex count before the projection"
        if r is not None:
            fa = F[r["a"]]
            cs = P[r["a"]].corners
            mid = (np.array(cs[r["i"]][:2], float) + np.array(cs[r["j"]][:2], float)) / 2.0
            cen = np.array(footprint(P[r["a"]]).centroid.coords[0])
            d = r["d"]
            if float((mid - cen) @ np.array([float(d @ fa.x), float(d @ fa.y)])) < 0:
                d = -d
            nb = F[r["b"]].planes()[r["k"]][0]
            if abs(float(nb @ d)) < 1e-3:
                r, err = None, "the along axis is parallel to the onto face: no intersection"
        if r is None:
            ee, oo = _proj_part(op, "edge"), _proj_part(op, "onto")
            state.adj.append(
                {
                    "kind": "angled_projection",
                    "status": "unresolved",
                    "source": "journal",
                    "feature": fid,
                    "bodies": [short_name(str(x.get("ref") or x.get("body") or "?").split(":")[0]) for x in (ee, oo)],
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": ee.get("locator"),
                    "why": "journal project_edge NOT applied (nothing is guessed): " + err,
                }
            )
            continue
        forced_edges.add((r["a"], r["i"], r["j"]))
        apply_one(r["a"], r["i"], r["j"], r["b"], r["k"], d, d, "journal", fid, r["notes"], force=True)

    if rc.angled_tol <= 0:
        return
    for ia, a in enumerate(plate_names):
        for i in range(len(P[a].corners)):
            j = (i + 1) % len(P[a].corners)
            if (a, i, j) in forced_edges:
                continue
            for _need, b, k, l, g in kink_candidates(a, i, j, 2 * rc.angled_tol, rc.overlap)[:1]:
                if (plate_names.index(b) < ia and max(g["mvB"]) > 1e-6) or (
                    (b, k, l) in forced_edges and max(g["mvB"]) > 1e-6
                ):
                    continue
                if carry(a, i, j, b, k, l):
                    g = kink(a, i, j, b, k, l)
                    if g is None:
                        continue
                if apply_kink(a, i, j, b, k, l, g, "auto"):
                    if max(g["mvA"]) > 1e-6:
                        forced_edges.add((a, i, j))
                    if max(g["mvB"]) > 1e-6:
                        forced_edges.add((b, k, l))

    for a in names:
        fa, pa = F[a], P[a]
        cs = pa.corners
        n = len(cs)
        if n < 4:
            continue
        for i in range(n):
            j = (i + 1) % n
            if (a, i, j) in forced_edges or (a, i) in done or (a, j) in done:
                continue
            if any(len(cs[x]) > 2 and cs[x][2] for x in (i, j)):
                continue
            ui, uj = np.array(cs[i][:2], float), np.array(cs[j][:2], float)
            pi_, nj_ = np.array(cs[(i - 1) % n][:2], float), np.array(cs[(j + 1) % n][:2], float)
            if (
                min(float(np.linalg.norm(ui - pi_)), float(np.linalg.norm(uj - nj_)), float(np.linalg.norm(uj - ui)))
                < 1e-6
            ):
                continue
            sd = sides(a, i, j)
            if sd is None:
                continue
            di, dj = sd
            best = None
            for b in names:
                if b == a:
                    continue
                fb = F[b]
                c = abs(float(fa.n @ fb.n))
                if c <= rc.perp or 1.0 - c <= rc.par:
                    continue
                if (
                    min(abs(float(fb.n @ di)), abs(float(fb.n @ dj))) < ANG_SIN_MIN
                    or float(fb.n @ di) * float(fb.n @ dj) < 0
                ):
                    continue
                k = 0 if float(fb.n @ di) > 0 else 1
                nb, db = fb.planes()[k]
                ok, need = True, 0.0
                slides = []
                for ci, d in ((i, di), (j, dj)):
                    X, s_mid, ext = slide(a, ci, d, b, k)
                    tot = s_mid + ext
                    lead = (s_mid - ext) * abs(float(nb @ d))
                    if not (tot > ANG_MIN_MOVE and -fb.t - 1e-9 <= lead <= rc.tol):
                        ok = False
                        break
                    slides.append((X, s_mid, ext, d, tot))
                    need = max(need, tot)
                if not ok:
                    continue
                fpb = footprint(P[b], rc.angled_tol)
                fpb0 = footprint(P[b], 1e-6)
                for X, s_mid, _ext, d, _tot in slides:
                    if not fpb.contains(Point(*fb.uv(X + s_mid * d))) or not all(
                        fpb0.contains(
                            Point(
                                *fb.uv(
                                    X
                                    + sg * fa.t / 2.0 * fa.n
                                    + (s_mid - sg * fa.t / 2.0 * float(nb @ fa.n) / float(nb @ d)) * d
                                )
                            )
                        )
                        for sg in (-1, 1)
                    ):
                        ok = False
                        break
                if ok and (best is None or need < best[0]):
                    best = (need, b, k)
            if best:
                apply_one(a, i, j, best[1], best[2], di, dj, "auto")
            elif pa.cutters and kernel is not None:
                # Even when the raw outline already reaches/penetrates a partner plate face (so no
                # corner slide is needed), drop any weld-preparation bevel cutter sitting directly
                # along that joint edge segment so the plates fuse cleanly over their full thickness.
                bk = kernel.backend
                seg_v = uj - ui
                seg_l = float(np.linalg.norm(seg_v))
                seg_e = seg_v / seg_l
                keep_, drop_ = [], []
                for c_brep in pa.cutters:
                    try:
                        c_pts3 = np.asarray(bk.vertex_points(bk.deserialize_brep(c_brep)), float).reshape(-1, 3)
                        c_uv = np.array([fa.uv(p) for p in c_pts3])
                        rel = c_uv - ui
                        perp = np.abs(rel[:, 0] * seg_e[1] - rel[:, 1] * seg_e[0])
                        along = rel @ seg_e
                        on_seg = (
                            float(perp.max()) <= END_CUT_REACH
                            and float(along.min()) >= -END_CUT_REACH
                            and float(along.max()) <= seg_l + END_CUT_REACH
                            and float(along.max() - along.min()) >= 0.8 * seg_l
                        )
                    except Exception:  # noqa: BLE001
                        on_seg = False
                    (drop_ if on_seg else keep_).append(c_brep)
                if drop_:
                    hit_b = None
                    for b in names:
                        if b == a:
                            continue
                        fb = F[b]
                        c = abs(float(fa.n @ fb.n))
                        if c <= rc.perp or 1.0 - c <= rc.par:
                            continue
                        if (
                            min(abs(float(fb.n @ di)), abs(float(fb.n @ dj))) < ANG_SIN_MIN
                            or float(fb.n @ di) * float(fb.n @ dj) < 0
                        ):
                            continue
                        k = 0 if float(fb.n @ di) > 0 else 1
                        nb, db = fb.planes()[k]
                        fpb0 = footprint(P[b], 1e-4)
                        ok = True
                        min_lead = 1e9
                        for ci, d in ((i, di), (j, dj)):
                            X, s_mid, ext = slide(a, ci, d, b, k)
                            if not all(
                                fpb0.contains(
                                    Point(
                                        *fb.uv(
                                            X
                                            + sg * fa.t / 2.0 * fa.n
                                            + (s_mid - sg * fa.t / 2.0 * float(nb @ fa.n) / float(nb @ d)) * d
                                        )
                                    )
                                )
                                for sg in (-1, 1)
                            ):
                                ok = False
                                break
                            tot = s_mid + ext
                            lead = (s_mid - ext) * abs(float(nb @ d))
                            if not (tot <= ANG_MIN_MOVE and -fb.t - 1e-9 <= lead <= rc.tol):
                                ok = False
                                break
                            min_lead = min(min_lead, lead)
                        if ok:
                            hit_b = (b, k, min_lead)
                            break
                    if hit_b is not None:
                        b, k, min_lead = hit_b
                        if not state.is_vetoed("end_cutter_removed", a, b):
                            pa.cutters = keep_
                            if min_lead < -EXACT:
                                state.forced_overlaps.add((a, b))
                            mid0 = (fa.w(*ui, fa.t / 2.0) + fa.w(*uj, fa.t / 2.0)) / 2.0
                            state.adj.append(
                                {
                                    "kind": "end_cutter_removed",
                                    "source": "auto",
                                    "bodies": [short_name(a), short_name(b)],
                                    "edge": {"corners": [i, j], "mid": mid0.tolist()},
                                    "cutters_dropped": len(drop_),
                                    "max_move": 0.0,
                                    "locator": mid0.tolist(),
                                    "why": (
                                        f"{len(drop_)} end-preparation cutter(s) of {short_name(a)} at edge {i}-{j} "
                                        f"meeting {short_name(b)} face {k} dropped so the plates fuse over full thickness"
                                    ),
                                }
                            )


def _spec_face(p: WorkPlate, loc, normal=None, tol: float = 2e-3):
    f, X = PlateFrame(p), np.asarray(loc, float)
    uv = f.uv(X)
    z = float(f.n @ X) - (float(f.n @ f.o) + f.z0)
    nn = None if normal is None else np.asarray(normal, float) / np.linalg.norm(normal)
    cmin = float(np.cos(np.radians(10.0)))
    best = None
    if (nn is None or abs(float(nn @ f.n)) >= cmin) and footprint(p, tol).contains(Point(*uv)):
        for k, zk in enumerate((0.0, f.t)):
            if abs(z - zk) <= tol and (best is None or abs(z - zk) < best[2]):
                best = ("main", k, abs(z - zk))
    if -tol <= z <= f.t + tol:
        cs = p.corners
        for i in range(len(cs)):
            a, b = np.array(cs[i][:2], float), np.array(cs[(i + 1) % len(cs)][:2], float)
            L = float(np.linalg.norm(b - a))
            if L < 1e-9:
                continue
            e = (b - a) / L
            g = np.array([e[1], -e[0]])
            if nn is not None and abs(float(nn @ (g[0] * f.x + g[1] * f.y))) < cmin:
                continue
            if -tol <= float((uv - a) @ e) <= L + tol and abs(float((uv - a) @ g)) <= tol:
                dist = abs(float((uv - a) @ g))
                if best is None or dist < best[2]:
                    best = ("side", i, dist)
    return best


def _spec_plane(p: WorkPlate, face):
    f = PlateFrame(p)
    if face[0] == "main":
        return f.planes()[face[1]]
    cs = p.corners
    a, b = np.array(cs[face[1]][:2], float), np.array(cs[(face[1] + 1) % len(cs)][:2], float)
    e = (b - a) / np.linalg.norm(b - a)
    n = e[1] * f.x - e[0] * f.y
    n = n / np.linalg.norm(n)
    return n, float(n @ f.w(a[0], a[1], f.t / 2.0))


def _journal_plate(d: dict, P: dict[str, WorkPlate], names: list[str], tol: float, exclude=()):
    loc = d.get("locator")
    if not loc or len(loc) != 3:
        return None, None
    nb = _body_named(d, names)
    if nb is None and (d.get("body") or d.get("ref")):
        return None, None
    hits = [
        (fc[2], n, fc)
        for n in ([nb] if nb else names)
        if n not in exclude
        for fc in [_spec_face(P[n], loc, d.get("normal"), tol)]
        if fc
    ]
    if not hits:
        return None, None
    _, n, fc = min(hits, key=lambda h: h[0])
    return n, fc


def _jrec(state: ReconstructState, key, kind, fid, bodies, mv, loc, why, status=None, dv=None, level="spec"):
    r = state.journal_done.get(key)
    if r is None:
        r = {
            "kind": kind,
            "source": "journal",
            "feature": fid,
            "level": level,
            "bodies": [short_name(b) for b in bodies],
            "max_move": float(mv),
            "locator": None if loc is None else [float(x) for x in loc],
            "why": why,
        }
        if status:
            r["status"] = status
        if dv is not None:
            r["volume_delta"] = float(dv)
        state.adj.append(r)
        state.journal_done[key] = r
    elif mv > EXACT or status:
        r["max_move"] = max(r["max_move"], float(mv))
        r["why"] += "; re-asserted after the automatic adjustments (user journal ops take precedence): " + why
        if dv is not None:
            r["volume_delta"] = (r.get("volume_delta") or 0.0) + float(dv)
        if status and not r.get("status"):
            r["reasserted"] = status
    return r


def _journal_side_line(ft: PlateFrame, n: np.ndarray, d: float):
    g = np.array([float(n @ ft.x), float(n @ ft.y)])
    h = d - float(n @ ft.o) - (ft.z0 + ft.t / 2.0) * float(n @ ft.n)
    L = float(np.linalg.norm(g))
    return (g / L, h / L, abs(float(n @ ft.n)) * ft.t) if L > 1e-9 else (g, h, np.inf)


def _clip_outline(p: WorkPlate, g: np.ndarray, h: float, sgn: float):
    cs = list(p.corners)
    fv = [sgn * float(g @ np.array(c[:2], float) - h) for c in cs]
    if max(fv) <= EXACT:
        return cs, 0.0, 0.0
    if p.holes:
        return None, "the plate has holes", 0.0
    out, cross = [], 0
    for i, c in enumerate(cs):
        j = (i + 1) % len(cs)
        if fv[i] <= EXACT:
            out.append(c)
        elif len(c) > 2 and c[2]:
            return None, "a filleted corner is beyond the plane", 0.0
        if (fv[i] > EXACT) != (fv[j] > EXACT):
            cross += 1
            if (len(c) > 2 and c[2]) or (len(cs[j]) > 2 and cs[j][2]):
                return None, "the plane crosses an outline edge at a filleted corner", 0.0
            if abs(fv[i]) > EXACT and abs(fv[j]) > EXACT:
                q = np.array(c[:2], float) + fv[i] / (fv[i] - fv[j]) * (
                    np.array(cs[j][:2], float) - np.array(c[:2], float)
                )
                out.append((float(q[0]), float(q[1])) + ((0.0,) if len(c) > 2 else ()))
    if cross != 2 or len(out) < 3:
        return None, f"the plane crosses the outline {cross} times", 0.0
    a0, a1 = footprint(p).area, Polygon([(c[0], c[1]) for c in out]).area
    return out, 1.0 - a1 / a0, max(fv)


def journal_spec_ops(
    state: ReconstructState, cfg: HexPipeConfig, final: bool = False, moved: set[str] | None = None
) -> None:
    """Apply journal ``make_coplanar`` / ``trim_by_plane`` ops at spec level; queue anything
    specs cannot express into ``state.journal_body``."""
    rc = cfg.reconstruct
    P, F, names = state.P, state.F, state.names
    tol = max(2e-3, 2 * rc.overlap) if final else 2e-3

    def vet_at(loc) -> bool:
        return loc is not None and any(np.linalg.norm(np.asarray(loc, float) - v) < 1e-3 for v in state.snap_vetoed)

    for op in state.journal_ops:
        kind, prm, fid = op["op"], op.get("params") or {}, op.get("id")
        if kind == "extend_face":
            if final:
                state.journal_body.append(op)
            continue
        ctl = prm.get("control") or {}
        cb, cf = _journal_plate(ctl, P, names, tol)
        if cb is None:
            if final:
                state.journal_body.append(op)
            continue
        nC, dC = _spec_plane(P[cb], cf)
        rest = []
        if kind == "make_coplanar":
            seen = set()
            for ti, t in enumerate(prm.get("targets") or []):
                key = state.journal_done.get(("t", fid, ti))
                tb, tf = _journal_plate(
                    dict(t, normal=nC, **({"body": key[1]} if key else {})), P, names, tol, exclude={cb}
                )
                if tb is None:
                    if key is None or key not in state.journal_done:
                        rest.append((t, "target face not on a plate spec"))
                    continue
                if (fid, tb, tf[:2]) in seen:
                    continue
                seen.add((fid, tb, tf[:2]))
                if key is None:
                    key = state.journal_done[("t", fid, ti)] = (fid, tb, tf[0], tf[1])
                ft, pt = F[tb], P[tb]
                if state.is_vetoed(kind, tb, cb) or vet_at(t.get("locator")):
                    if key not in state.journal_done:
                        _jrec(
                            state,
                            key,
                            kind,
                            fid,
                            [tb, cb],
                            0.0,
                            t.get("locator"),
                            "vetoed by the user (not applied)",
                            status="vetoed",
                            dv=0.0,
                        )
                    continue
                if tf[0] == "main":
                    zk = (0.0, ft.t)[tf[1]]
                    dev = [float(nC @ ft.w(c[0], c[1], zk) - dC) for c in pt.corners]
                    if max(dev) - min(dev) > JTILT:
                        rest.append(
                            (t, f"the faces are not parallel ({(max(dev) - min(dev)) * 1e3:.4f} mm over the plate)")
                        )
                        continue
                    dz = -float(np.mean(dev)) * float(np.sign(nC @ ft.n))
                    if abs(dz) > rc.journal_move:
                        rest.append(
                            (t, f"shift {dz * 1e3:.2f} mm over the spec-level limit {rc.journal_move * 1e3:.0f} mm")
                        )
                        continue
                    if abs(dz) > EXACT:
                        pt.z_offset += dz
                        F[tb] = PlateFrame(pt)
                    if moved is not None:
                        moved.add(tb)
                    if abs(dz) > EXACT or final:
                        _jrec(
                            state,
                            key,
                            kind,
                            fid,
                            [tb, cb],
                            abs(dz),
                            F[tb].w(*footprint(pt).representative_point().coords[0], zk),
                            dv=0.0,
                            why=(
                                f"{short_name(tb)} shifted {dz * 1e3:+.4f} mm along its normal: its face {tf[1]} coplanar with the control face of {short_name(cb)}"
                                if abs(dz) > EXACT
                                else f"face {tf[1]} of {short_name(tb)} already coplanar with the control face of {short_name(cb)}"
                            ),
                        )
                    continue
                g, h, skew = _journal_side_line(ft, nC, dC)
                if skew > JTILT:
                    rest.append(
                        (
                            t,
                            f"the control plane is not perpendicular to {short_name(tb)} ({skew * 1e3:.4f} mm over its thickness)",
                        )
                    )
                    continue
                cs, n_ = list(pt.corners), len(pt.corners)
                i, j = tf[1], (tf[1] + 1) % n_
                new = {}
                for c_, o_ in ((i, (i - 1) % n_), (j, (j + 1) % n_)):
                    q = np.array(cs[c_][:2], float)
                    a_ = q - np.array(cs[o_][:2], float)
                    La = float(np.linalg.norm(a_))
                    new[c_] = (
                        q + a_ * float((h - g @ q) / (g @ a_))
                        if La > 1e-9 and abs(float(g @ a_)) / La > 0.05
                        else q - float(g @ q - h) * g
                    )
                mv = max(float(np.linalg.norm(new[c_] - np.array(cs[c_][:2], float))) for c_ in new)
                if mv > rc.journal_move:
                    rest.append((t, f"move {mv * 1e3:.2f} mm over the spec-level limit {rc.journal_move * 1e3:.0f} mm"))
                    continue
                if mv > EXACT:
                    for c_, q in new.items():
                        cs[c_] = (float(q[0]), float(q[1])) + tuple(cs[c_][2:])
                    pt.corners = cs
                if mv > EXACT or final:
                    mid = 0.5 * (new[i] + new[j])
                    _jrec(
                        state,
                        key,
                        kind,
                        fid,
                        [tb, cb],
                        mv,
                        ft.w(mid[0], mid[1], ft.t / 2.0),
                        why=(
                            f"outline edge {i}-{j} of {short_name(tb)} moved {mv * 1e3:.4f} mm onto the control plane of {short_name(cb)}"
                            if mv > EXACT
                            else f"side face of outline edge {i}-{j} of {short_name(tb)} already coplanar with the control face of {short_name(cb)}"
                        ),
                    )
            if prm.get("input_refs") and final:
                rest.append((None, "input face references"))
            if rest and final:
                o2 = copy.deepcopy(op)
                o2["params"]["targets"] = [t for t, _ in rest if t is not None]
                o2["_why_body"] = sorted({w for _, w in rest})
                state.journal_body.append(o2)
            continue

        # trim_by_plane
        sides = [
            (c.get("body"), np.asarray(c["locator"], float))
            for c in (prm.get("remove_side") or {}).get("cells", [])
            if c.get("locator")
        ]
        tbs = []
        for b in list(prm.get("bodies") or []) + [b for b, _ in sides if b]:
            if b not in tbs:
                tbs.append(b)
        for b in tbs:
            tb = _body_named({"body": b}, names)
            if tb is None or tb == cb:
                rest.append((b, "not a plate spec"))
                continue
            ft, pt = F[tb], P[tb]
            key = (fid, tb)
            mine = [x for sb, x in sides if sb and _body_named({"body": sb}, names) == tb] or [x for _, x in sides]
            if not mine:
                rest.append((b, "no remove-side locator"))
                continue
            sgn = 1.0 if float(nC @ mine[0] - dC) > 0 else -1.0
            loc = mine[0] - float(nC @ mine[0] - dC) * nC
            if state.is_vetoed(kind, tb, cb) or vet_at(loc):
                if key not in state.journal_done:
                    _jrec(
                        state,
                        key,
                        kind,
                        fid,
                        [tb, cb],
                        0.0,
                        loc,
                        "vetoed by the user (not applied)",
                        status="vetoed",
                        dv=0.0,
                    )
                continue
            g, h, skew = _journal_side_line(ft, nC, dC)
            if skew > JTILT:
                rest.append(
                    (b, f"the plane is not perpendicular to {short_name(tb)} ({skew * 1e3:.4f} mm over its thickness)")
                )
                continue
            cs, share, depth = _clip_outline(pt, g, h, sgn)
            if cs is None:
                rest.append((b, share))
                continue
            if share > 0.02:
                if key not in state.journal_done:
                    _jrec(
                        state,
                        key,
                        kind,
                        fid,
                        [tb, cb],
                        0.0,
                        loc,
                        f"would remove {share:.1%} of the plate (limit 2 %)",
                        status="refused",
                        dv=0.0,
                    )
                continue
            if depth > EXACT:
                pt.corners = cs
            if depth > EXACT or final:
                _jrec(
                    state,
                    key,
                    kind,
                    fid,
                    [tb, cb],
                    depth,
                    loc,
                    dv=-share * footprint(P[tb]).area / max(1.0 - share, 1e-9) * pt.thickness,
                    why=(
                        f"outline of {short_name(tb)} clipped at the control plane of {short_name(cb)} "
                        f"(up to {depth * 1e3:.4f} mm, {share:.3%} of the plate ground off)"
                        if depth > EXACT
                        else f"{short_name(tb)} has nothing beyond the control plane of {short_name(cb)}"
                    ),
                )
        if rest and final:
            o2 = copy.deepcopy(op)
            o2["params"]["bodies"] = [b for b, _ in rest]
            o2["params"]["remove_side"] = {
                "cells": [
                    c
                    for c in (prm.get("remove_side") or {}).get("cells", [])
                    if not c.get("body") or c.get("body") in o2["params"]["bodies"]
                ]
            }
            o2["_why_body"] = sorted({w for _, w in rest})
            state.journal_body.append(o2)


def journal_body_ops(state: ReconstructState, kernel: Kernel, bodies: dict[str, str]) -> None:
    """Apply journal ops that could not be realised at spec level on the built bodies."""
    bk = kernel.backend
    t0 = time.perf_counter()
    for r in [r for r in state.journal_done.values() if isinstance(r, dict)]:
        state.journal_recs.append(
            {
                "op": r["kind"],
                "feature": r.get("feature"),
                "kind": r["kind"],
                "stage": "reconstruction (spec)",
                "bodies": r["bodies"],
                "locator": r.get("locator"),
                "width": r.get("max_move"),
                "max_move": r.get("max_move"),
                "added_volume": r.get("volume_delta"),
                "status": r.get("status") or "applied",
                "reason": r["why"],
            }
        )
    ops = []
    for op in state.journal_body:
        op = copy.deepcopy(op)
        prm, kind = op.get("params") or {}, op["op"]
        ref = prm.get("control") or prm.get("face") or {}
        vb: set[str] = set()

        def veto(b_, kind=kind, ref=ref, op=op, vb=vb):
            oth = [str(ref["body"])] if ref.get("body") and ref["body"] != b_ else []
            if not b_ or not state.is_vetoed(kind, str(b_), *oth):
                return False
            if b_ not in vb:
                vb.add(b_)
                rec_a = {
                    "kind": kind,
                    "source": "journal",
                    "feature": op.get("id"),
                    "level": "body",
                    "status": "vetoed",
                    "bodies": [short_name(str(b_))] + oth,
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": ref.get("locator"),
                    "why": "vetoed by the user (not applied)",
                }
                state.adj.append(rec_a)
                state.journal_recs.append(
                    {
                        "op": kind,
                        "feature": op.get("id"),
                        "kind": kind,
                        "stage": "reconstruction (body)",
                        "bodies": rec_a["bodies"],
                        "locator": ref.get("locator"),
                        "width": None,
                        "added_volume": None,
                        "status": "vetoed",
                        "reason": rec_a["why"],
                    }
                )
            return True

        if kind == "make_coplanar":
            prm["targets"] = [t for t in prm.get("targets") or [] if not veto(t.get("body"))]
            if not prm["targets"] and not prm.get("input_refs"):
                continue
        elif kind == "trim_by_plane":
            prm["bodies"] = [b for b in prm.get("bodies") or [] if not veto(b)]
            if not prm["bodies"]:
                continue
        elif veto(ref.get("body")):
            continue
        ops.append(op)

    if ops:

        def locs(x):
            if isinstance(x, dict):
                return (
                    [x["locator"]] if isinstance(x.get("locator"), (list, tuple)) and len(x["locator"]) == 3 else []
                ) + [q for v in x.values() for q in locs(v)]
            return [q for v in x for q in locs(v)] if isinstance(x, list) else []

        bbs: dict[str, np.ndarray] = {}
        for op in ops:
            X = np.asarray(locs(op), float).reshape(-1, 3)
            named = {str(b) for b in (op["params"].get("bodies") or [])}
            sub = {}
            for n, br in bodies.items():
                if n not in bbs:
                    bbs[n] = np.asarray(bk.bbox(bk.deserialize_brep(br)), float).ravel()
                if short_name(n) in named or (
                    len(X) and np.all(bbs[n][:3] <= X.max(0) + 0.25) and np.all(bbs[n][3:] >= X.min(0) - 0.25)
                ):
                    sub[n] = br
            why_ = "; ".join(op.pop("_why_body", []))
            try:
                new, recs, planes = apply_geom_ops(kernel, sub, [op], [v.tolist() for v in state.snap_vetoed])
            except Exception as exc:  # noqa: BLE001
                new, planes = sub, []
                recs = [
                    {
                        "op": op["op"],
                        "feature": op.get("id"),
                        "kind": op["op"],
                        "status": "failed",
                        "reason": f"{type(exc).__name__}: {exc}"[:160],
                        "bodies": [],
                        "locator": None,
                    }
                ]
            for n in sub:
                if new[n] is not sub[n]:
                    bodies[n] = new[n]
                    bbs.pop(n, None)
            ref = op["params"].get("control") or op["params"].get("face") or {}
            for r in recs:
                r["stage"] = "reconstruction (body)"
                st = r.get("status")
                a_rec = {
                    "kind": r.get("kind") or r.get("op"),
                    "source": "journal",
                    "feature": r.get("feature"),
                    "level": "body",
                    "bodies": list(r.get("bodies") or []) or [str(ref.get("body") or "journal")],
                    "max_move": float(r.get("max_move") or r.get("width") or 0.0),
                    "locator": r.get("locator"),
                    "volume_delta": (
                        float(
                            (r.get("added_volume") or 0.0)
                            - (r.get("removed_volume") or 0.0 if r.get("kind") == "make_coplanar" else 0.0)
                        )
                        if st == "applied"
                        else 0.0
                    ),
                    "why": str(r.get("reason") or "")
                    + (f" (body level: {why_})" if why_ else " (body level, before the single-part fuse)"),
                }
                if st != "applied":
                    a_rec["status"] = st or "failed"
                state.adj.append(a_rec)
            state.journal_recs += recs
            state.journal_planes += planes
    state.journal_seconds = round(time.perf_counter() - t0, 2)
