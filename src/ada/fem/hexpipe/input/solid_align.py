"""Solid-to-plate geometric alignment helpers for input reconstruction.

All geometry operations run through :class:`~ada.fem.hexpipe.geom.facade.Kernel` (no direct CAD
kernel imports). Provides three general pre-fuse alignment passes:

1. :func:`snap_plate_edges_to_solids`: align straight plate outline edges to nearby perpendicular
   planar faces of conditioned solids (counterpart of plate-to-plate ``edge_snap``).
2. :func:`snap_plate_arcs_to_solids`: align plate outline circular arcs to matching cylindrical
   faces of conditioned solids (eliminates micron-scale concentric crescent slivers).
3. :func:`project_plates_to_solids`: extend angled plate ends that graze a planar face of a solid
   through the plate's full thickness and trim flush against the solid (eliminates grazing-corner
   pinched loops and degenerate micro-edges).
4. :func:`flush_boundary_plane_trim`: trim exterior end-plane face clusters and adjacent
   overhanging tilted plate ends onto one exact shared boundary plane.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..config import HexPipeConfig
from ..geom.facade import Kernel
from ..models import PlateSpec
from .snaps import PlateFrame, ReconstructState, short_name

ANG_MIN_MOVE = 1e-4
ANG_SIN_MIN = 0.15


def _circle_from_3pts(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> tuple[np.ndarray, np.ndarray, float] | None:
    """Return ``(center, unit_axis, radius)`` through three non-collinear 3D points, or None."""
    u = p1 - p0
    v = p2 - p0
    ax = np.cross(u, v)
    ax_n = float(np.linalg.norm(ax))
    if ax_n < 1e-12:
        return None
    ax = ax / ax_n
    lu = float(np.linalg.norm(u))
    if lu < 1e-12:
        return None
    e1 = u / lu
    e2 = np.cross(ax, e1)
    x1, y1 = lu, 0.0
    x2, y2 = float(v @ e1), float(v @ e2)
    den = 2.0 * (x1 * y2 - y1 * x2)
    if abs(den) < 1e-12:
        return None
    cx = (y2 * (x1 * x1 + y1 * y1) - y1 * (x2 * x2 + y2 * y2)) / den
    cy = (x1 * (x2 * x2 + y2 * y2) - x2 * (x1 * x1 + y1 * y1)) / den
    center = p0 + cx * e1 + cy * e2
    radius = math.hypot(cx, cy)
    if not (1e-6 < radius < 1e4):
        return None
    return center, ax, radius


def _solid_cylinders(kernel: Kernel, solid_breps: Mapping[str, str]) -> list[dict]:
    """Extract ``{body, center, axis, radius, t_min, t_max}`` for every cylindrical face in ``solid_breps``."""
    bk = kernel.backend
    out: list[dict] = []
    for name, brep in sorted(solid_breps.items()):
        sh = bk.deserialize_brep(brep)
        for f, fi in zip(bk.faces(sh), bk.face_infos(sh)):
            if fi.kind != "cylinder":
                continue
            pts_f = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if not len(pts_f):
                continue
            cyl = None
            if fi.axis_origin is not None and fi.axis is not None and fi.radius is not None:
                ax = np.asarray(fi.axis, float)
                ax_n = float(np.linalg.norm(ax))
                if ax_n > 1e-9 and fi.radius > 1e-6:
                    cyl = (np.asarray(fi.axis_origin, float), ax / ax_n, float(fi.radius))
            if cyl is None:
                # Backend-independent fallback: fit exact circle from curved edges of the cylinder face.
                for e, ei in zip(bk.edges(f), bk.edge_infos(f)):
                    if ei.kind == "line" or ei.length < 1e-4:
                        continue
                    try:
                        ep = kernel.edge_points(e, 5)
                    except Exception:  # noqa: BLE001
                        continue
                    if len(ep) >= 5:
                        fit = _circle_from_3pts(ep[0], ep[1], ep[3]) or _circle_from_3pts(ep[0], ep[2], ep[4])
                        if fit is not None:
                            # Verify intermediate points lie on the same circle to 1e-5 m
                            c_, ax_, r_ = fit
                            rad_err = max(
                                abs(float(np.linalg.norm((p - c_) - float((p - c_) @ ax_) * ax_)) - r_) for p in ep
                            )
                            if rad_err < 1e-5:
                                cyl = fit
                                break
            if cyl is None:
                continue
            c_, ax_, r_ = cyl
            ts = pts_f @ ax_
            out.append(
                {
                    "body": name,
                    "center": c_,
                    "axis": ax_,
                    "radius": r_,
                    "t_min": float(ts.min()),
                    "t_max": float(ts.max()),
                }
            )
    return out


def _ray_circle_near(pt: np.ndarray, prev_pt: np.ndarray, center: np.ndarray, r: float) -> np.ndarray:
    """Intersect line ``prev_pt -> pt`` with circle ``(center, r)`` choosing the root closest to ``pt``;
    fall back to radial projection onto the circle if there is no nearby intersection."""
    d = pt - prev_pt
    ld = float(np.linalg.norm(d))
    if ld > 1e-9:
        u = d / ld
        m = prev_pt - center
        b = float(m @ u)
        c = float(m @ m) - r * r
        disc = b * b - c
        if disc >= 0.0:
            sq = math.sqrt(disc)
            roots = [prev_pt + (-b - sq) * u, prev_pt + (-b + sq) * u]
            best = min(roots, key=lambda q: float(np.linalg.norm(q - pt)))
            if float(np.linalg.norm(best - pt)) <= 5e-3:
                return best
    v = pt - center
    lv = float(np.linalg.norm(v))
    return center + (r / lv) * v if lv > 1e-12 else pt


def snap_plate_edges_to_solids(
    kernel: Kernel,
    plates: list[PlateSpec],
    solid_breps: Mapping[str, str],
    cfg: HexPipeConfig,
    records: list[dict],
    *,
    tol: float = 2e-3,
    angle_tol_deg: float = 3.5,
) -> list[PlateSpec]:
    """Snap straight plate outline edges onto nearby perpendicular planar faces of conditioned solids.

    This is the plate-to-solid counterpart of plate-to-plate ``edge_snap``: when a straight outline
    edge of a plate runs alongside a planar face of a solid (within ``angle_tol_deg`` and ``tol``),
    both endpoints are aligned onto the solid's exact face plane so no wedge sliver remains.
    """
    bk = kernel.backend
    rc = cfg.reconstruct
    s_faces: list[dict] = []
    for sname, brep in sorted(solid_breps.items()):
        sh = bk.deserialize_brep(brep)
        for f, fi in zip(bk.faces(sh), bk.face_infos(sh)):
            if fi.kind != "plane" or fi.normal is None or fi.area < 5e-4:
                continue
            pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if len(pts) < 3:
                continue
            n_s = np.asarray(fi.normal, float)
            ln = float(np.linalg.norm(n_s))
            if ln < 1e-9:
                continue
            n_s = n_s / ln
            d_s = float(n_s @ np.asarray(fi.centroid, float))
            s_faces.append({"body": sname, "n": n_s, "d": d_s, "lo": pts.min(0), "hi": pts.max(0)})
    if not s_faces:
        return plates

    cos_ang = math.cos(math.radians(angle_tol_deg))
    out: list[PlateSpec] = []
    for p in plates:
        fa = PlateFrame(p)
        cs = list(p.corners)
        nc = len(cs)
        changed = False
        p_n0 = float(fa.n @ fa.w(0.0, 0.0, 0.0))
        p_n1 = float(fa.n @ fa.w(0.0, 0.0, fa.t))
        p_nlo, p_nhi = min(p_n0, p_n1), max(p_n0, p_n1)
        for i in range(nc):
            j = (i + 1) % nc
            if (len(cs[i]) > 2 and cs[i][2]) or (len(cs[j]) > 2 and cs[j][2]):
                continue
            u0 = np.array(cs[i][:2], float)
            u1 = np.array(cs[j][:2], float)
            L = float(np.linalg.norm(u1 - u0))
            if L < 5e-3:
                continue
            P0 = fa.w(u0[0], u0[1], fa.t / 2.0)
            P1 = fa.w(u1[0], u1[1], fa.t / 2.0)
            e3 = (P1 - P0) / L
            en3 = np.cross(fa.n, e3)
            ln_e = float(np.linalg.norm(en3))
            if ln_e < 1e-9:
                continue
            en3 = en3 / ln_e
            mid = 0.5 * (P0 + P1)
            best = None
            for sf in s_faces:
                n_s, d_s = sf["n"], sf["d"]
                if abs(float(fa.n @ n_s)) > rc.perp:
                    continue
                if abs(float(en3 @ n_s)) < cos_ang:
                    continue
                # Plate thickness band must touch/overlap the solid face along fa.n
                sf_n_vals = np.array(
                    [
                        float(fa.n @ np.array([sf["lo"][0], sf["lo"][1], sf["lo"][2]])),
                        float(fa.n @ np.array([sf["hi"][0], sf["hi"][1], sf["hi"][2]])),
                    ]
                )
                if max(sf_n_vals) < p_nlo - 5e-3 or min(sf_n_vals) > p_nhi + 5e-3:
                    continue
                if not (np.all(mid >= sf["lo"] - 0.03) and np.all(mid <= sf["hi"] + 0.03)):
                    continue
                e0 = abs(float(n_s @ P0 - d_s))
                e1 = abs(float(n_s @ P1 - d_s))
                err = max(e0, e1)
                if err > tol or err <= 1e-6:
                    continue
                if best is None or err < best[0]:
                    best = (err, sf)
            if best is None:
                continue
            _, sf = best
            n_s, d_s = sf["n"], sf["d"]
            g_raw = np.array([float(n_s @ fa.x), float(n_s @ fa.y)], float)
            lg = float(np.linalg.norm(g_raw))
            if lg < 0.5:
                continue
            g = g_raw / lg
            h = (d_s - float(n_s @ fa.w(0.0, 0.0, fa.t / 2.0))) / lg
            new_uv = {}
            ok = True
            for ci, adj in ((i, (i - 1) % nc), (j, (j + 1) % nc)):
                uc = np.array(cs[ci][:2], float)
                dist = float(g @ uc - h)
                if abs(dist) <= 1e-7:
                    new_uv[ci] = uc
                    continue
                if not (len(cs[adj]) > 2 and cs[adj][2]):
                    ua = np.array(cs[adj][:2], float)
                    s = uc - ua
                    ls = float(np.linalg.norm(s))
                    if ls > 1e-6 and abs(float(g @ (s / ls))) >= 0.25:
                        q = uc - (dist / float(g @ (s / ls))) * (s / ls)
                    else:
                        q = uc - dist * g
                else:
                    q = uc - dist * g
                if float(np.linalg.norm(q - uc)) > 2.0 * tol:
                    ok = False
                    break
                new_uv[ci] = q
            if not ok:
                continue
            mv = max(float(np.linalg.norm(new_uv[ci] - np.array(cs[ci][:2], float))) for ci in (i, j))
            if mv <= 1e-7:
                continue
            for ci in (i, j):
                cs[ci] = (float(new_uv[ci][0]), float(new_uv[ci][1])) + tuple(cs[ci][2:])
            changed = True
            records.append(
                {
                    "kind": "solid_edge_snap",
                    "bodies": [short_name(p.name), short_name(sf["body"])],
                    "max_move": mv,
                    "locator": mid.tolist(),
                    "why": (
                        f"outline edge {i}-{j} of {short_name(p.name)} snapped {mv * 1e3:.4f} mm "
                        f"onto planar face of solid {short_name(sf['body'])}"
                    ),
                }
            )
        if changed:
            out.append(
                PlateSpec(
                    name=p.name,
                    origin=p.origin,
                    xdir=p.xdir,
                    normal=p.normal,
                    thickness=p.thickness,
                    corners=tuple(tuple(float(v) for v in c) for c in cs),
                    holes=p.holes,
                    z_offset=p.z_offset,
                    cutters=p.cutters,
                    metadata=p.metadata,
                )
            )
        else:
            out.append(p)
    return out


def snap_plate_arcs_to_solids(
    kernel: Kernel,
    plates: list[PlateSpec],
    solid_breps: Mapping[str, str],
    records: list[dict],
    *,
    tol: float = 2e-3,
) -> list[PlateSpec]:
    """Snap negative-radius circular arc corners in ``plates`` to matching cylindrical faces of
    conditioned ``solid_breps`` so concentric arcs share one exact cylinder."""
    cyls = _solid_cylinders(kernel, solid_breps)
    if not cyls:
        return plates
    out: list[PlateSpec] = []
    for p in plates:
        f = PlateFrame(p)
        cs = list(p.corners)
        n = len(cs)
        changed = False
        p_t0 = float(f.n @ f.o) + f.z0
        p_t1 = p_t0 + f.t
        for i in range(n):
            c = cs[i]
            if len(c) < 3 or c[2] >= 0.0:
                continue
            r_p = abs(float(c[2]))
            u_p, v_p = float(c[0]), float(c[1])
            c_world = f.w(u_p, v_p, 0.0)
            best = None
            for cy in cyls:
                dot = abs(float(f.n @ cy["axis"]))
                if dot < 1.0 - 1e-4:
                    continue
                if abs(r_p - cy["radius"]) > tol:
                    continue
                # Check axial overlap (plate thickness near cylinder span)
                sgn = 1.0 if float(f.n @ cy["axis"]) >= 0.0 else -1.0
                a0, a1 = sorted((p_t0 * sgn, p_t1 * sgn))
                if a1 < cy["t_min"] - 0.1 or a0 > cy["t_max"] + 0.1:
                    continue
                c2_s = f.uv(cy["center"])
                dc = math.hypot(u_p - float(c2_s[0]), v_p - float(c2_s[1]))
                if dc > tol:
                    continue
                score = dc + abs(r_p - cy["radius"])
                if best is None or score < best[0]:
                    best = (score, cy, c2_s)
            if best is None:
                continue
            _, cy, c2_s = best
            r_s = float(cy["radius"])
            # Also check actual endpoints against target circle
            i_prev = (i - 1) % n
            i_next = (i + 1) % n
            if (len(cs[i_prev]) > 2 and cs[i_prev][2]) or (len(cs[i_next]) > 2 and cs[i_next][2]):
                continue
            p_prev = np.array(cs[i_prev][:2], float)
            p_next = np.array(cs[i_next][:2], float)
            c_arr = np.array([float(c2_s[0]), float(c2_s[1])], float)
            err_prev = abs(float(np.linalg.norm(p_prev - c_arr)) - r_s)
            err_next = abs(float(np.linalg.norm(p_next - c_arr)) - r_s)
            if max(err_prev, err_next) > tol:
                continue
            if max(err_prev, err_next, math.hypot(u_p - c_arr[0], v_p - c_arr[1]), abs(r_p - r_s)) <= 1e-9:
                continue
            q_prev = _ray_circle_near(p_prev, np.array(cs[(i_prev - 1) % n][:2], float), c_arr, r_s)
            q_next = _ray_circle_near(p_next, np.array(cs[(i_next + 1) % n][:2], float), c_arr, r_s)
            mv = max(
                float(np.linalg.norm(q_prev - p_prev)),
                float(np.linalg.norm(q_next - p_next)),
                math.hypot(u_p - c_arr[0], v_p - c_arr[1]),
            )
            cs[i] = (float(c_arr[0]), float(c_arr[1]), -r_s)
            cs[i_prev] = (float(q_prev[0]), float(q_prev[1])) + tuple(cs[i_prev][2:])
            cs[i_next] = (float(q_next[0]), float(q_next[1])) + tuple(cs[i_next][2:])
            changed = True
            records.append(
                {
                    "kind": "coaxial_arc_snap",
                    "bodies": [short_name(p.name), short_name(cy["body"])],
                    "max_move": mv,
                    "locator": c_world.tolist(),
                    "why": (
                        f"outline arc of {short_name(p.name)} snapped to cylinder of {short_name(cy['body'])} "
                        f"(R {r_p * 1e3:.4f} -> {r_s * 1e3:.4f} mm, max move {mv * 1e3:.4f} mm)"
                    ),
                }
            )
        if changed:
            out.append(
                PlateSpec(
                    name=p.name,
                    origin=p.origin,
                    xdir=p.xdir,
                    normal=p.normal,
                    thickness=p.thickness,
                    corners=tuple(tuple(float(v) for v in c) for c in cs),
                    holes=p.holes,
                    z_offset=p.z_offset,
                    cutters=p.cutters,
                    metadata=p.metadata,
                )
            )
        else:
            out.append(p)
    return out


def project_plates_to_solids(
    kernel: Kernel,
    plates: list[PlateSpec],
    solid_breps: Mapping[str, str],
    cfg: HexPipeConfig,
    state: ReconstructState,
    records: list[dict],
) -> tuple[list[PlateSpec], list[tuple[str, str]]]:
    """Extend angled plate ends that touch/graze a planar face of a solid through the plate's full
    thickness so they intersect cleanly (returning updated plates and ``[(plate, solid)]`` trim pairs)."""
    bk = kernel.backend
    rc = cfg.reconstruct
    # Collect planar faces of solids
    s_faces: list[dict] = []
    for sname, brep in sorted(solid_breps.items()):
        sh = bk.deserialize_brep(brep)
        for f, fi in zip(bk.faces(sh), bk.face_infos(sh)):
            if fi.kind != "plane" or fi.normal is None or fi.area < 1e-4:
                continue
            pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if not len(pts):
                continue
            n_s = np.asarray(fi.normal, float)
            ln = float(np.linalg.norm(n_s))
            if ln < 1e-9:
                continue
            n_s = n_s / ln
            d_s = float(n_s @ np.asarray(fi.centroid, float))
            s_faces.append(
                {
                    "body": sname,
                    "n": n_s,
                    "d": d_s,
                    "lo": pts.min(0),
                    "hi": pts.max(0),
                    "shape": f,
                }
            )
    s_cyls = _solid_cylinders(kernel, solid_breps)
    if not s_faces and not s_cyls:
        return plates, []

    trim_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    out: list[PlateSpec] = []
    for p in plates:
        fa = PlateFrame(p)
        cs = list(p.corners)
        nc = len(cs)
        changed = False
        for i in range(nc):
            j = (i + 1) % nc
            if nc < 4 or (len(cs[i]) > 2 and cs[i][2]) or (len(cs[j]) > 2 and cs[j][2]):
                continue
            ui, uj = np.array(cs[i][:2], float), np.array(cs[j][:2], float)
            pi_, nj_ = np.array(cs[(i - 1) % nc][:2], float), np.array(cs[(j + 1) % nc][:2], float)
            li = float(np.linalg.norm(ui - pi_))
            lj = float(np.linalg.norm(uj - nj_))
            le = float(np.linalg.norm(uj - ui))
            if min(li, lj, le) < 1e-4:
                continue
            d2i = (ui - pi_) / li
            d2j = (uj - nj_) / lj
            e2 = (uj - ui) / le
            if abs(float(d2i[0] * e2[1] - d2i[1] * e2[0])) < 0.3 or abs(float(d2j[0] * e2[1] - d2j[1] * e2[0])) < 0.3:
                continue
            di = d2i[0] * fa.x + d2i[1] * fa.y
            dj = d2j[0] * fa.x + d2j[1] * fa.y
            best = None
            for sf in s_faces:
                n_s, d_s = sf["n"], sf["d"]
                c_ang = abs(float(fa.n @ n_s))
                if c_ang <= rc.perp or 1.0 - c_ang <= rc.par:
                    continue
                den_i, den_j = float(n_s @ di), float(n_s @ dj)
                if abs(den_i) < ANG_SIN_MIN or abs(den_j) < ANG_SIN_MIN or den_i * den_j <= 0.0:
                    continue
                # Orient n_s along di (positive slide moves into the plane)
                sgn = 1.0 if den_i > 0.0 else -1.0
                ns_, ds_ = n_s * sgn, d_s * sgn
                den_i, den_j = den_i * sgn, den_j * sgn
                Xi = fa.w(ui[0], ui[1], fa.t / 2.0)
                Xj = fa.w(uj[0], uj[1], fa.t / 2.0)
                si_mid = float((ds_ - ns_ @ Xi) / den_i)
                sj_mid = float((ds_ - ns_ @ Xj) / den_j)
                ext_i = fa.t / 2.0 * abs(float(ns_ @ fa.n)) / abs(den_i)
                ext_j = fa.t / 2.0 * abs(float(ns_ @ fa.n)) / abs(den_j)
                # Leading face corner must be grazing / touching the solid face within 2 mm,
                # while trailing face corner needs a positive slide <= angled_tol to clear the plane.
                lead_gap = min(si_mid - ext_i, sj_mid - ext_j)
                if not (-2e-3 <= lead_gap <= 2e-3):
                    continue
                slide_i = si_mid + ext_i + 1e-3  # +1 mm past plane so boolean cut against solid is clean
                slide_j = sj_mid + ext_j + 1e-3
                tot = max(slide_i, slide_j)
                if not (ANG_MIN_MOVE < tot <= rc.angled_tol + 2e-3):
                    continue
                # Check midpoint of slid edge falls inside the solid face's bbox
                mid_slid = 0.5 * ((Xi + si_mid * di) + (Xj + sj_mid * dj))
                if np.any(mid_slid < sf["lo"] - 5e-3) or np.any(mid_slid > sf["hi"] + 5e-3):
                    continue
                # Verify actual distance from leading edge midpoint to solid face shape
                lead_mid = 0.5 * ((Xi + (si_mid - ext_i) * di) + (Xj + (sj_mid - ext_j) * dj))
                if np.any(lead_mid < sf["lo"] - 1e-2) or np.any(lead_mid > sf["hi"] + 1e-2):
                    continue
                if best is None or tot < best[0]:
                    best = (tot, sf, slide_i, slide_j, d2i, d2j, mid_slid)
            if best is None:
                # Cylindrical solid-face projection: extend a flat plate end sitting tangent/near a
                # solid cylinder through the plate's full thickness so trim_plates_against_solids
                # carves a clean conformal saddle seat instead of leaving tangent corner gaps.
                Pi_m = fa.w(ui[0], ui[1], fa.t / 2.0)
                Pj_m = fa.w(uj[0], uj[1], fa.t / 2.0)
                e3 = (Pj_m - Pi_m) / float(np.linalg.norm(Pj_m - Pi_m))
                P_mid = 0.5 * (Pi_m + Pj_m)
                d_avg = 0.5 * (di + dj)
                ld_avg = float(np.linalg.norm(d_avg))
                if ld_avg > 1e-6 and s_cyls:
                    d_avg = d_avg / ld_avg
                    best_c = None
                    for cy in s_cyls:
                        ax = cy["axis"]
                        if abs(float(e3 @ ax)) < 0.99 or abs(float(fa.n @ ax)) > 0.05:
                            continue
                        t_lo, t_hi = sorted((float(Pi_m @ ax), float(Pj_m @ ax)))
                        if t_hi < cy["t_min"] - 5e-3 or t_lo > cy["t_max"] + 5e-3:
                            continue
                        rel = P_mid - cy["center"]
                        rv = rel - float(rel @ ax) * ax
                        dist_r = float(np.linalg.norm(rv))
                        if dist_r < 1e-6:
                            continue
                        r_hat = rv / dist_r
                        if float(d_avg @ r_hat) > -0.95:
                            continue
                        R_c = float(cy["radius"])
                        if not (R_c - 1e-3 <= dist_r <= R_c + 3e-3):
                            continue
                        if 0.5 * fa.t >= 0.8 * R_c:
                            continue
                        sag = R_c - math.sqrt(max(R_c * R_c - (0.5 * fa.t) ** 2, 0.0))
                        ext_c = max(0.0, dist_r - R_c) + sag + 4e-3
                        if ext_c <= ANG_MIN_MOVE or ext_c > min(rc.angled_tol + 2e-3, 0.25 * R_c):
                            continue
                        if best_c is None or ext_c < best_c[0]:
                            best_c = (ext_c, cy)
                    if best_c is not None:
                        ext_c, cy = best_c
                        ui_new = ui + ext_c * d2i
                        uj_new = uj + ext_c * d2j
                        cs[i] = (float(ui_new[0]), float(ui_new[1])) + tuple(cs[i][2:])
                        cs[j] = (float(uj_new[0]), float(uj_new[1])) + tuple(cs[j][2:])
                        changed = True
                        state.forced_overlaps.add((p.name, cy["body"]))
                        if (p.name, cy["body"]) not in seen_pairs:
                            seen_pairs.add((p.name, cy["body"]))
                            trim_pairs.append((p.name, cy["body"]))
                        records.append(
                            {
                                "kind": "angled_projection",
                                "bodies": [short_name(p.name), short_name(cy["body"])],
                                "max_move": float(ext_c),
                                "locator": P_mid.tolist(),
                                "why": (
                                    f"end edge {i}-{j} of {short_name(p.name)} extended {ext_c * 1e3:.2f} mm into "
                                    f"cylindrical face of solid {short_name(cy['body'])} and trimmed flush"
                                ),
                            }
                        )
                continue
            tot, sf, slide_i, slide_j, d2i, d2j, mid_slid = best
            ui_new = ui + slide_i * d2i
            uj_new = uj + slide_j * d2j
            cs[i] = (float(ui_new[0]), float(ui_new[1])) + tuple(cs[i][2:])
            cs[j] = (float(uj_new[0]), float(uj_new[1])) + tuple(cs[j][2:])
            changed = True
            state.forced_overlaps.add((p.name, sf["body"]))
            if (p.name, sf["body"]) not in seen_pairs:
                seen_pairs.add((p.name, sf["body"]))
                trim_pairs.append((p.name, sf["body"]))
            records.append(
                {
                    "kind": "angled_projection",
                    "bodies": [short_name(p.name), short_name(sf["body"])],
                    "max_move": float(tot),
                    "locator": mid_slid.tolist(),
                    "why": (
                        f"end edge {i}-{j} of {short_name(p.name)} slid {tot * 1e3:.2f} mm onto planar face of "
                        f"solid {short_name(sf['body'])} and trimmed flush (removes grazing corner)"
                    ),
                }
            )
        # Tilted concave-arc projection: when a plate tilted slightly (>0.25 deg) relative to a solid's
        # cylinder axis has a circular cutout fillet (r > 0) wrapping around that cylinder, the extruded
        # arc pulls away on one face of the plate by ~t*sin(tilt). Extend the arc + adjacent straight
        # legs slightly inside the cylinder and trim cleanly with the exact solid cylinder surface.
        nc = len(cs)
        if s_cyls and nc >= 5:
            cos_tilt_max = math.cos(math.radians(0.25))
            for k in range(nc):
                r_arc = float(cs[k][2]) if len(cs[k]) > 2 else 0.0
                if r_arc <= 1e-3:
                    continue
                i_prev = (k - 1) % nc
                i_next = (k + 1) % nc
                i_pp = (k - 2) % nc
                i_nn = (k + 2) % nc
                if (len(cs[i_prev]) > 2 and abs(cs[i_prev][2]) > 1e-9) or (
                    len(cs[i_next]) > 2 and abs(cs[i_next][2]) > 1e-9
                ):
                    continue
                u_prev = np.array(cs[i_prev][:2], float)
                u_next = np.array(cs[i_next][:2], float)
                u_apex = np.array(cs[k][:2], float)
                u_pp = np.array(cs[i_pp][:2], float)
                u_nn = np.array(cs[i_nn][:2], float)
                d2_prev = u_prev - u_pp
                d2_next = u_next - u_nn
                lp, ln = float(np.linalg.norm(d2_prev)), float(np.linalg.norm(d2_next))
                if lp < 1e-6 or ln < 1e-6:
                    continue
                d2_prev, d2_next = d2_prev / lp, d2_next / ln
                d3_prev = d2_prev[0] * fa.x + d2_prev[1] * fa.y
                d3_next = d2_next[0] * fa.x + d2_next[1] * fa.y
                end_pts = [
                    fa.w(u_prev[0], u_prev[1], 0.0),
                    fa.w(u_prev[0], u_prev[1], fa.t),
                    fa.w(u_next[0], u_next[1], 0.0),
                    fa.w(u_next[0], u_next[1], fa.t),
                ]
                P_apex_m = fa.w(u_apex[0], u_apex[1], 0.5 * fa.t)
                best_arc = None
                for cy in s_cyls:
                    R_c = float(cy["radius"])
                    if abs(r_arc - R_c) > 0.015:
                        continue
                    ax = cy["axis"]
                    cos_t = abs(float(fa.n @ ax))
                    if not (0.85 <= cos_t <= cos_tilt_max):
                        continue
                    ts = [float(pt @ ax) for pt in end_pts]
                    if max(ts) < cy["t_min"] - 0.01 or min(ts) > cy["t_max"] + 0.01:
                        continue
                    rs = []
                    for pt in end_pts:
                        rel = pt - cy["center"]
                        rs.append(float(np.linalg.norm(rel - float(rel @ ax) * ax)))
                    min_r, max_r = min(rs), max(rs)
                    if not (R_c - 3e-3 <= min_r <= R_c + 2e-3 and R_c + 2e-4 <= max_r <= R_c + 1e-2):
                        continue
                    rel_a = P_apex_m - cy["center"]
                    rv_a = rel_a - float(rel_a @ ax) * ax
                    r_apex = float(np.linalg.norm(rv_a))
                    if r_apex <= R_c + 1e-3:
                        continue
                    # Both outer legs must advance inward toward the cylinder axis
                    rel_p = end_pts[0] - cy["center"]
                    rv_p = rel_p - float(rel_p @ ax) * ax
                    rel_n = end_pts[2] - cy["center"]
                    rv_n = rel_n - float(rel_n @ ax) * ax
                    if float(d3_prev @ (rv_p / max(float(np.linalg.norm(rv_p)), 1e-9))) > -0.5:
                        continue
                    if float(d3_next @ (rv_n / max(float(np.linalg.norm(rv_n)), 1e-9))) > -0.5:
                        continue
                    ext_c = min((max_r - R_c) + 4e-3, min(0.015, 0.25 * R_c))
                    if best_arc is None or (max_r - R_c) < best_arc[0]:
                        best_arc = (max_r - R_c, ext_c, cy, rv_a / r_apex)
                if best_arc is not None:
                    gap_r, ext_c, cy, r_hat_a = best_arc
                    # Project inward radial direction into the plate 2D plane for shifting the fillet apex
                    in_2d = np.array([-float(r_hat_a @ fa.x), -float(r_hat_a @ fa.y)], float)
                    in_n = float(np.linalg.norm(in_2d))
                    if in_n < 1e-6:
                        continue
                    in_2d /= in_n
                    u_prev_new = u_prev + ext_c * d2_prev
                    u_next_new = u_next + ext_c * d2_next
                    u_apex_new = u_apex + ext_c * in_2d
                    r_new = max(r_arc - ext_c, 0.5 * r_arc)
                    cs[i_prev] = (float(u_prev_new[0]), float(u_prev_new[1])) + tuple(cs[i_prev][2:])
                    cs[i_next] = (float(u_next_new[0]), float(u_next_new[1])) + tuple(cs[i_next][2:])
                    cs[k] = (float(u_apex_new[0]), float(u_apex_new[1]), float(r_new)) + tuple(cs[k][3:])
                    changed = True
                    state.forced_overlaps.add((p.name, cy["body"]))
                    pair_key = (p.name, cy["body"])
                    if pair_key not in seen_pairs:
                        seen_pairs.add(pair_key)
                        trim_pairs.append((p.name, cy["body"], cy))
                    records.append(
                        {
                            "kind": "angled_projection",
                            "bodies": [short_name(p.name), short_name(cy["body"])],
                            "max_move": float(ext_c),
                            "locator": P_apex_m.tolist(),
                            "why": (
                                f"tilted concave arc corner {k} of {short_name(p.name)} extended {ext_c * 1e3:.2f} mm "
                                f"into cylinder of solid {short_name(cy['body'])} (gap {gap_r * 1e3:.2f} mm) and trimmed flush"
                            ),
                        }
                    )
        if changed:
            out.append(
                PlateSpec(
                    name=p.name,
                    origin=p.origin,
                    xdir=p.xdir,
                    normal=p.normal,
                    thickness=p.thickness,
                    corners=tuple(tuple(float(v) for v in c) for c in cs),
                    holes=p.holes,
                    z_offset=p.z_offset,
                    cutters=p.cutters,
                    metadata=p.metadata,
                )
            )
        else:
            out.append(p)
    return out, trim_pairs


def trim_plates_against_solids(
    kernel: Kernel,
    bodies_map: dict[str, str],
    trim_pairs: Sequence[tuple],
    records: list[dict],
) -> None:
    """Boolean-subtract solid (or exact cylinder tool when provided as 3rd tuple element) from each
    extended plate in ``trim_pairs`` in place on ``bodies_map``."""
    bk = kernel.backend
    for entry in trim_pairs:
        pname, sname = entry[0], entry[1]
        cyl = entry[2] if len(entry) > 2 else None
        if pname not in bodies_map or sname not in bodies_map:
            continue
        try:
            sp = bk.deserialize_brep(bodies_map[pname])
            if cyl is not None:
                from ada.geom import Geometry
                from ada.geom.placement import Axis2Placement3D
                from ada.geom.solids import Cylinder

                ax = np.asarray(cyl["axis"], float)
                ax = ax / float(np.linalg.norm(ax))
                pts_p = np.asarray(bk.vertex_points(sp), float).reshape(-1, 3)
                ts_p = pts_p @ ax
                t_lo = float(ts_p.min()) - 0.05
                t_hi = float(ts_p.max()) + 0.05
                c_proj = np.asarray(cyl["center"], float)
                c_proj = c_proj - float(c_proj @ ax) * ax
                org_lo = c_proj + t_lo * ax
                ref = np.cross(ax, np.array([1.0, 0.0, 0.0]) if abs(ax[0]) < 0.9 else np.array([0.0, 1.0, 0.0]))
                ref = ref / float(np.linalg.norm(ref))
                geom = Geometry(
                    "trim_cyl",
                    Cylinder(
                        Axis2Placement3D(
                            tuple(float(v) for v in org_lo),
                            axis=tuple(float(v) for v in ax),
                            ref_direction=tuple(float(v) for v in ref),
                        ),
                        radius=float(cyl["radius"]),
                        height=float(t_hi - t_lo),
                    ),
                )
                ss = bk.build(geom)
            else:
                ss = bk.deserialize_brep(bodies_map[sname])
            v0 = float(bk.volume(sp))
            cut = bk.boolean(BoolOpEnum.DIFFERENCE, sp, ss)
            sols = bk.solids(cut) or ([cut] if bk.shape_type(cut) == "solid" else [])
            if not sols:
                continue
            big = max(sols, key=lambda x: float(bk.volume(x)))
            v1 = float(bk.volume(big))
            if bk.is_valid(big) and bk.shell_closed(big) and 0.5 * v0 < v1 <= v0 + 1e-6:
                bodies_map[pname] = bk.serialize(big)
                records.append(
                    {
                        "kind": "solid_end_trim",
                        "bodies": [short_name(pname), short_name(sname)],
                        "volume_delta": v1 - v0,
                        "locator": list(map(float, bk.center_of_mass(big))),
                        "why": f"extended end of {short_name(pname)} trimmed flush against {short_name(sname)}",
                    }
                )
        except Exception:  # noqa: BLE001
            continue


def _outward_face_normal(kernel: Kernel, body_shape, face, fi) -> np.ndarray | None:
    """Return unit outward normal of planar ``face`` on ``body_shape``."""
    if fi.kind != "plane" or fi.normal is None or fi.centroid is None:
        return None
    n = np.asarray(fi.normal, float)
    ln = float(np.linalg.norm(n))
    if ln < 1e-9:
        return None
    n = n / ln
    try:
        from ada.cad import POINT_IN

        q = kernel.face_point(face)
        for eps in (1e-5, 1e-4):
            cls = kernel.classify(body_shape, np.array([q + eps * n, q - eps * n], float), 1e-7)
            if cls[0] == POINT_IN and cls[1] != POINT_IN:
                return -n
            if cls[1] == POINT_IN and cls[0] != POINT_IN:
                return n
    except Exception:  # noqa: BLE001
        pass
    return n


def flush_boundary_plane_trim(
    kernel: Kernel,
    bodies_map: dict[str, str],
    records: list[dict],
    *,
    angle_tol_deg: float = 1.0,
    offset_tol: float = 2e-3,
    overhang_angle_max_deg: float = 22.0,
    overhang_max: float = 0.015,
) -> None:
    """Detect exterior end-plane face clusters (>= 2 bodies whose outward planar faces agree within
    ``angle_tol_deg`` and ``offset_tol``, with no assembly geometry extending beyond the plane inside
    their transverse footprint) and slice all cluster faces plus adjacent overhanging tilted plate
    ends onto one exact shared plane via half-space intersection."""
    bk = kernel.backend
    if len(bodies_map) < 2:
        return
    shapes = {n: bk.deserialize_brep(br) for n, br in bodies_map.items()}

    # Collect outward planar faces per body
    pfaces: list[dict] = []
    for nm, sh in sorted(shapes.items()):
        for fi_idx, (f, fi) in enumerate(zip(bk.faces(sh), bk.face_infos(sh))):
            if fi.kind != "plane" or fi.area < 5e-4:
                continue
            pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
            if len(pts) < 3:
                continue
            n_out = _outward_face_normal(kernel, sh, f, fi)
            if n_out is None:
                continue
            ds = pts @ n_out
            pfaces.append(
                {
                    "body": nm,
                    "fi": fi_idx,
                    "area": float(fi.area),
                    "n": n_out,
                    "c": np.asarray(fi.centroid, float),
                    "pts": pts,
                    "d_min": float(ds.min()),
                    "d_max": float(ds.max()),
                    "d_mid": float(np.asarray(fi.centroid, float) @ n_out),
                }
            )
    if len(pfaces) < 2:
        return

    cos_ang = math.cos(math.radians(angle_tol_deg))
    cos_over = math.cos(math.radians(overhang_angle_max_deg))
    used: set[int] = set()
    for i, a in enumerate(pfaces):
        if i in used:
            continue
        # Seed cluster with same-direction faces within angle_tol_deg and offset_tol
        grp = [i]
        for j, b in enumerate(pfaces):
            if j == i or j in used:
                continue
            if float(a["n"] @ b["n"]) < cos_ang:
                continue
            if abs(float(a["n"] @ b["c"]) - a["d_mid"]) > offset_tol:
                continue
            grp.append(j)
        bodies_in = {pfaces[k]["body"] for k in grp}
        if len(bodies_in) < 2:
            continue
        # Require spatial proximity among cluster faces (connected component within 0.35 m)
        adj = [set() for _ in grp]
        for u_i in range(len(grp)):
            pu = pfaces[grp[u_i]]["pts"]
            lo_u, hi_u = pu.min(0) - 0.35, pu.max(0) + 0.35
            for v_i in range(u_i + 1, len(grp)):
                pv = pfaces[grp[v_i]]["pts"]
                if np.all(pv.min(0) <= hi_u) and np.all(pv.max(0) >= lo_u):
                    adj[u_i].add(v_i)
                    adj[v_i].add(u_i)
        seen_l: set[int] = set()
        comps: list[list[int]] = []
        for u_i in range(len(grp)):
            if u_i in seen_l:
                continue
            comp, stack = [], [u_i]
            seen_l.add(u_i)
            while stack:
                cur = stack.pop()
                comp.append(grp[cur])
                for nb in adj[cur]:
                    if nb not in seen_l:
                        seen_l.add(nb)
                        stack.append(nb)
            if len({pfaces[k]["body"] for k in comp}) >= 2:
                comps.append(comp)
        for comp in comps:
            # Area-weighted mean outward normal; snap to cardinal axis if within 0.25 deg
            w = np.array([pfaces[k]["area"] for k in comp])
            n_mean = (w[:, None] * np.array([pfaces[k]["n"] for k in comp])).sum(0)
            n_mean /= float(np.linalg.norm(n_mean))
            for axis_i in range(3):
                e_ax = np.zeros(3)
                e_ax[axis_i] = 1.0 if n_mean[axis_i] >= 0.0 else -1.0
                if float(n_mean @ e_ax) >= math.cos(math.radians(0.25)):
                    n_mean = e_ax
                    break
            all_pts = np.vstack([pfaces[k]["pts"] for k in comp])
            d_vals = all_pts @ n_mean
            d_min = float(d_vals.min())
            d_max = float(d_vals.max())
            # Only act on cardinal-snapped boundary planes (axis-aligned trim box is exact and local)
            dom_ax = int(np.argmax(np.abs(n_mean)))
            if abs(n_mean[dom_ax]) < 1.0 - 1e-9:
                continue
            sgn_ax = 1.0 if n_mean[dom_ax] > 0.0 else -1.0
            lo_c, hi_c = all_pts.min(0), all_pts.max(0)
            comp_bodies = {pfaces[k]["body"] for k in comp}

            # Find overhanging tilted end faces of adjacent bodies straddling this boundary plane
            overhang_bodies: set[str] = set()
            overhang_pts: list[np.ndarray] = []
            for pf in pfaces:
                if pf["body"] in comp_bodies:
                    continue
                dot = float(pf["n"] @ n_mean)
                if not (cos_over <= dot < cos_ang) or pf["area"] > 0.05:
                    continue
                pf_d = pf["pts"] @ n_mean
                if float(pf_d.min()) <= d_max + 2e-3 and d_min + 2e-4 < float(pf_d.max()) <= d_max + overhang_max:
                    if np.all(pf["pts"].min(0) <= hi_c + 0.05) and np.all(pf["pts"].max(0) >= lo_c - 0.05):
                        overhang_bodies.add(pf["body"])
                        overhang_pts.append(pf["pts"])

            # Expand transverse box just enough to include any straddling tilted end faces
            trim_pts = np.vstack([all_pts] + overhang_pts) if overhang_pts else all_pts
            lo_t, hi_t = trim_pts.min(0), trim_pts.max(0)

            # Check this is a free exterior boundary plane (no OTHER body has an opposing face in
            # face-to-face contact with the cluster within 2 mm on the +n_mean side).
            exterior = True
            for pf in pfaces:
                if pf["body"] in comp_bodies or pf["body"] in overhang_bodies:
                    continue
                if float(pf["n"] @ n_mean) > -cos_ang:
                    continue
                pf_d = pf["pts"] @ n_mean
                if float(pf_d.min()) <= d_max + 2e-3 and float(pf_d.max()) >= d_min - 2e-3:
                    # Check transverse overlap with the cluster faces
                    ov_t = True
                    for ax_i in range(3):
                        if ax_i == dom_ax:
                            continue
                        if (
                            float(pf["pts"][:, ax_i].max()) < lo_c[ax_i] + 1e-3
                            or float(pf["pts"][:, ax_i].min()) > hi_c[ax_i] - 1e-3
                        ):
                            ov_t = False
                            break
                    if ov_t:
                        exterior = False
                        break
            if not exterior:
                continue

            # Only trim if faces have a real step (> 0.2 mm), OR there are overhanging tilted end faces,
            # OR a multi-body (>= 3 bodies) / loose-tolerance exterior boundary has sub-mm jitter (> 1 um).
            has_loose_tol = any(float(bk.max_tolerance(shapes[nm])) > 2e-6 for nm in comp_bodies)
            flat_lim = 1e-6 if (len(comp_bodies) >= 3 or has_loose_tol) else 2e-4
            already_flat = (d_max - d_min) <= flat_lim and all(
                float(pfaces[k]["n"] @ n_mean) >= math.cos(math.radians(0.25)) for k in comp
            )
            if already_flat and not overhang_bodies:
                used.update(comp)
                continue

            d_cut = d_min - 2e-5  # clean slice just inside the innermost cluster vertex
            # Local finite trim box: spans [d_cut, d_max + overhang_max + 0.02] along +n_mean
            # and [lo_t - 0.005, hi_t + 0.005] transversely so distant parts of large walls are untouched.
            b_lo = lo_t.copy() - 0.005
            b_hi = hi_t.copy() + 0.005
            if sgn_ax > 0.0:
                b_lo[dom_ax] = d_cut
                b_hi[dom_ax] = d_max + overhang_max + 0.02
            else:
                b_hi[dom_ax] = -d_cut
                b_lo[dom_ax] = -(d_max + overhang_max + 0.02)
            dims = b_hi - b_lo
            if np.any(dims <= 1e-6):
                continue
            mat = np.eye(4)
            mat[:3, 3] = 0.5 * (b_lo + b_hi)
            trim_box = bk.transform(bk.make_box(float(dims[0]), float(dims[1]), float(dims[2])), mat)
            targets = sorted(comp_bodies | overhang_bodies)
            trimmed: list[str] = []
            for nm in targets:
                sh0 = shapes[nm]
                try:
                    v0 = float(bk.volume(sh0))
                    t0_ = float(bk.max_tolerance(sh0))
                    res = bk.boolean(BoolOpEnum.DIFFERENCE, sh0, trim_box)
                    sols = bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else [])
                    if not sols:
                        continue
                    big = max(sols, key=lambda x: float(bk.volume(x)))
                    v1 = float(bk.volume(big))
                    if (
                        bk.is_valid(big)
                        and bk.shell_closed(big)
                        and 0.95 * v0 < v1 < v0 - 1e-12
                        and float(bk.max_tolerance(big)) <= max(5e-6, 2.0 * t0_)
                    ):
                        shapes[nm] = big
                        bodies_map[nm] = bk.serialize(big)
                        trimmed.append(nm)
                except Exception:  # noqa: BLE001
                    continue
            if trimmed:
                used.update(comp)
                records.append(
                    {
                        "kind": "boundary_plane_trim",
                        "bodies": [short_name(nm) for nm in trimmed],
                        "max_move": float(d_max - d_cut),
                        "locator": all_pts.mean(0).tolist(),
                        "why": (
                            f"trimmed {len(trimmed)} body end(s) onto shared exterior boundary plane "
                            f"n={np.round(n_mean, 4).tolist()}, d={d_cut:.5f}"
                        ),
                    }
                )


def align_end_faces_to_neighbors(
    kernel: Kernel,
    bodies_map: dict[str, str],
    records: list[dict],
    *,
    angle_tol_deg: float = 6.0,
    vertex_tol: float = 3e-3,
    area_ratio: float = 4.0,
    opposing_gap_tol: float = 3e-4,
    opposing_angle_deg: float = 1.0,
) -> None:
    """Align small/medium end faces of a body onto a touching larger neighbour's governing planar face
    when the outward normals agree within ``angle_tol_deg`` and every vertex lies within ``vertex_tol``,
    and close tiny opposing face-to-face micro-gaps (up to ``opposing_gap_tol``) between touching
    end faces so downstream manifold fusion leaves no zero-thickness gaps or membranes.

    Uses native ``replace_face_planes`` (when available on the backend) with strict validity, closure,
    volume, and tolerance gates.
    """
    bk = kernel.backend
    if len(bodies_map) < 2 or not hasattr(bk, "replace_face_planes"):
        return
    shapes = {n: bk.deserialize_brep(br) for n, br in bodies_map.items()}
    vols = {n: float(bk.volume(sh)) for n, sh in shapes.items()}

    def _collect_faces() -> tuple[dict[str, list[dict]], dict[str, float], list[dict]]:
        pfaces_by_body: dict[str, list[dict]] = {}
        max_area_by_body: dict[str, float] = {}
        all_faces: list[dict] = []
        for nm, sh in sorted(shapes.items()):
            lst: list[dict] = []
            mx_a = 0.0
            for fi_idx, (f, fi) in enumerate(zip(bk.faces(sh), bk.face_infos(sh))):
                mx_a = max(mx_a, float(fi.area))
                if fi.kind != "plane" or fi.area < 1e-3:
                    continue
                pts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
                if len(pts) < 3:
                    continue
                n_out = _outward_face_normal(kernel, sh, f, fi)
                if n_out is None:
                    continue
                c = np.asarray(fi.centroid, float)
                rec_f = {
                    "body": nm,
                    "fi": fi_idx,
                    "area": float(fi.area),
                    "n_out": n_out,
                    "c": c,
                    "d": float(n_out @ c),
                    "pts": pts,
                    "lo": pts.min(0),
                    "hi": pts.max(0),
                    "shape": f,
                }
                lst.append(rec_f)
                all_faces.append(rec_f)
            pfaces_by_body[nm] = lst
            max_area_by_body[nm] = mx_a
        return pfaces_by_body, max_area_by_body, all_faces

    def _apply_moves(nm: str, cand_moves: list[tuple[int, tuple, dict, dict, float, str]]) -> None:
        if not cand_moves:
            return
        sh0 = shapes[nm]
        v0 = float(bk.volume(sh0))
        t0 = float(bk.max_tolerance(sh0))
        tol_lim = max(5e-6, 2.0 * t0)
        fis0 = bk.face_infos(sh0)
        n_faces0 = len(fis0)
        min_a0 = min((float(fi.area) for fi in fis0), default=0.0)

        def _ok(cand_sh, moves_used) -> bool:
            if not (bk.is_valid(cand_sh) and bk.shell_closed(cand_sh)):
                return False
            if float(bk.max_tolerance(cand_sh)) > tol_lim:
                return False
            fis1 = bk.face_infos(cand_sh)
            if len(fis1) != n_faces0:
                return False
            # Reject moves that collapse any face into a degenerate sliver
            if min((float(fi.area) for fi in fis1), default=0.0) < 0.5 * min_a0:
                return False
            for fi_idx, _pl, a, _b, _mv, _lbl in moves_used:
                if float(fis1[fi_idx].area) < 0.5 * a["area"]:
                    return False
            v1 = float(bk.volume(cand_sh))
            return abs(v1 - v0) <= 0.05 * max(v0, 1e-12)

        applied: list[tuple[int, tuple, dict, dict, float, str]] = []
        try:
            res = bk.replace_face_planes(sh0, [(m[0], m[1]) for m in cand_moves], 1e-7)
            if _ok(res, cand_moves):
                shapes[nm] = res
                bodies_map[nm] = bk.serialize(res)
                applied = cand_moves
        except Exception:  # noqa: BLE001
            pass
        if not applied and len(cand_moves) > 1:
            cur = sh0
            for m in cand_moves:
                try:
                    r1 = bk.replace_face_planes(cur, [(m[0], m[1])], 1e-7)
                    if _ok(r1, [m]):
                        cur = r1
                        applied.append(m)
                except Exception:  # noqa: BLE001
                    continue
            if applied:
                shapes[nm] = cur
                bodies_map[nm] = bk.serialize(cur)
        for _fi, _pl, a, b, mv, label in applied:
            records.append(
                {
                    "kind": "neighbor_face_align",
                    "bodies": [short_name(nm), short_name(b["body"])],
                    "max_move": mv,
                    "locator": a["c"].tolist(),
                    "why": (
                        f"{label} F{a['fi']} of {short_name(nm)} aligned onto face of "
                        f"{short_name(b['body'])} (max vertex move {mv * 1e3:.3f} mm)"
                    ),
                }
            )

    # Pass 1: align small/medium end faces onto touching larger co-oriented neighbour faces
    pfaces_by_body, max_area_by_body, all_faces = _collect_faces()
    cos_ang = math.cos(math.radians(angle_tol_deg))
    cos_exact = math.cos(math.radians(0.02))
    any_changed = False
    for nm in sorted(shapes):
        mx_a = max_area_by_body.get(nm, 0.0)
        if mx_a <= 0.0:
            continue
        cand_moves: list[tuple[int, tuple, dict, dict, float, str]] = []
        for a in pfaces_by_body.get(nm, ()):
            # Only align end/side faces, never tilt a plate's own governing broad face
            if a["area"] >= 0.35 * mx_a or a["area"] >= 0.04:
                continue
            best = None
            for b in all_faces:
                if b["body"] == nm or b["area"] < area_ratio * a["area"]:
                    continue
                dot = float(a["n_out"] @ b["n_out"])
                if dot < cos_ang:
                    continue
                if np.any(a["lo"] > b["hi"] + 5e-3) or np.any(b["lo"] > a["hi"] + 5e-3):
                    continue
                offs = np.abs(a["pts"] @ b["n_out"] - b["d"])
                mv = float(offs.max())
                if mv > vertex_tol:
                    continue
                if dot >= cos_exact and mv <= 2.5e-5:
                    continue
                try:
                    if float(bk.distance(a["shape"], b["shape"])) > 5e-3:
                        continue
                except Exception:  # noqa: BLE001
                    continue
                if best is None or b["area"] > best[0]:
                    best = (b["area"], b, mv)
            if best is not None:
                _, b, mv = best
                plane = (tuple(float(x) for x in b["c"]), tuple(float(x) for x in b["n_out"]))
                cand_moves.append((a["fi"], plane, a, b, mv, "end face"))
        if cand_moves:
            before = bodies_map[nm]
            _apply_moves(nm, cand_moves)
            if bodies_map[nm] != before:
                any_changed = True

    # Pass 2: close tiny opposing planar face-to-face micro-gaps between touching end faces
    if opposing_gap_tol > 0.0:
        if any_changed:
            pfaces_by_body, max_area_by_body, all_faces = _collect_faces()
            vols = {n: float(bk.volume(sh)) for n, sh in shapes.items()}
        cos_opp = math.cos(math.radians(opposing_angle_deg))
        for nm in sorted(shapes):
            mx_a = max_area_by_body.get(nm, 0.0)
            if mx_a <= 0.0:
                continue
            cand_opp: list[tuple[int, tuple, dict, dict, float, str]] = []
            for a in pfaces_by_body.get(nm, ()):
                if a["area"] >= 0.45 * mx_a or a["area"] >= 0.04:
                    continue
                best = None
                for b in all_faces:
                    if b["body"] == nm:
                        continue
                    # Move the face of the smaller-volume body (tie-break by name) so each pair snaps once
                    vb, va = vols[b["body"]], vols[nm]
                    if vb < va - 1e-12 or (abs(vb - va) <= 1e-12 and b["body"] < nm):
                        continue
                    dot = float(a["n_out"] @ b["n_out"])
                    if dot > -cos_opp:
                        continue
                    if np.any(a["lo"] > b["hi"] + opposing_gap_tol) or np.any(b["lo"] > a["hi"] + opposing_gap_tol):
                        continue
                    signed = a["pts"] @ b["n_out"] - b["d"]
                    mv = float(np.abs(signed).max())
                    if mv <= 8e-6 or mv > opposing_gap_tol:
                        continue
                    if float(signed.min()) < -1e-4:
                        continue
                    try:
                        if float(bk.distance(a["shape"], b["shape"])) > opposing_gap_tol:
                            continue
                    except Exception:  # noqa: BLE001
                        continue
                    if best is None or b["area"] > best[0]:
                        best = (b["area"], b, mv)
                if best is not None:
                    _, b, mv = best
                    plane = (tuple(float(x) for x in b["c"]), tuple(float(-x) for x in b["n_out"]))
                    cand_opp.append((a["fi"], plane, a, b, mv, "opposing micro-gap face"))
            if cand_opp:
                _apply_moves(nm, cand_opp)
