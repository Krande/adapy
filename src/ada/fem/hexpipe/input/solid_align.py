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
import tempfile
from pathlib import Path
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
        # Absorb any trailing/leading straight chord segment whose far vertex also lies on the
        # snapped circle (within tol) in the same angular sweep direction — removes faceted end
        # chords that otherwise create micron-thick 2-edge crescent lenses against the cylinder.
        drop_idx: set[int] = set()
        for i in range(n):
            c = cs[i]
            if len(c) < 3 or c[2] >= 0.0:
                continue
            r_s = abs(float(c[2]))
            c_arr = np.array([float(c[0]), float(c[1])], float)
            i_prev = (i - 1) % n
            i_next = (i + 1) % n
            if (len(cs[i_prev]) > 2 and cs[i_prev][2]) or (len(cs[i_next]) > 2 and cs[i_next][2]):
                continue
            p_prev = np.array(cs[i_prev][:2], float)
            p_next = np.array(cs[i_next][:2], float)
            v_prev = p_prev - c_arr
            v_next = p_next - c_arr
            # Winding sign of arc (p_prev -> p_next around c_arr)
            arc_cross = float(v_prev[0] * v_next[1] - v_prev[1] * v_next[0])
            if abs(arc_cross) < 1e-12:
                continue
            for mid_idx, far_idx, expected_sign in (
                (i_next, (i_next + 1) % n, 1.0 if arc_cross > 0 else -1.0),
                (i_prev, (i_prev - 1) % n, -1.0 if arc_cross > 0 else 1.0),
            ):
                if far_idx in (i, i_prev, i_next) or (len(cs[far_idx]) > 2 and cs[far_idx][2]):
                    continue
                p_mid = np.array(cs[mid_idx][:2], float)
                p_far = np.array(cs[far_idx][:2], float)
                if abs(float(np.linalg.norm(p_far - c_arr)) - r_s) > tol:
                    continue
                chord_len = float(np.linalg.norm(p_far - p_mid))
                if not (1e-4 < chord_len < 0.5 * r_s):
                    continue
                v_m = p_mid - c_arr
                v_f = p_far - c_arr
                step_cross = float(v_m[0] * v_f[1] - v_m[1] * v_f[0])
                if step_cross * expected_sign <= 0.0:
                    continue
                # Verify chord is genuinely curved (sagitta > 1e-5 m) and snap far vertex exactly onto r_s
                sagitta = r_s - float(np.linalg.norm(0.5 * (p_mid + p_far) - c_arr))
                if sagitta <= 1e-5:
                    continue
                q_far = c_arr + (r_s / float(np.linalg.norm(v_f))) * v_f
                cs[far_idx] = (float(q_far[0]), float(q_far[1])) + tuple(cs[far_idx][2:])
                drop_idx.add(mid_idx)
                changed = True
                records.append(
                    {
                        "kind": "coaxial_arc_chord_absorb",
                        "bodies": [short_name(p.name)],
                        "max_move": sagitta,
                        "locator": f.w(float(p_mid[0]), float(p_mid[1]), 0.0).tolist(),
                        "why": (
                            f"absorbed {chord_len * 1e3:.2f} mm trailing chord at corner {mid_idx} of "
                            f"{short_name(p.name)} into coaxial arc (sagitta {sagitta * 1e3:.3f} mm)"
                        ),
                    }
                )
        if drop_idx:
            cs = [c for idx, c in enumerate(cs) if idx not in drop_idx]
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


def trim_solid_sliver_faces(
    kernel: Kernel,
    solid_breps: dict[str, str],
    records: list[dict],
    *,
    edge_tol: float = 5e-4,
    area_max: float = 5e-4,
    area_ratio: float = 10.0,
    angle_tol_deg: float = 3.0,
    max_depth: float = 5e-5,
) -> None:
    """Remove shallow sub-``edge_tol`` planar sliver facets adjacent to a much larger nearly
    coplanar planar face on a conditioned solid via a local in-place box trim (slicing ~2 um off
    the pair without rebuilding the rest of the solid)."""
    bk = kernel.backend
    cos_ang = math.cos(math.radians(angle_tol_deg))
    for nm in sorted(solid_breps):
        try:
            sh = bk.deserialize_brep(solid_breps[nm])
        except Exception:  # noqa: BLE001
            continue
        changed = True
        while changed:
            changed = False
            fs = bk.faces(sh)
            fis = bk.face_infos(sh)
            f0 = len(fs)
            v0 = float(bk.volume(sh))
            t0 = float(bk.max_tolerance(sh))
            # Collect planar faces with outward normals and min straight-edge lengths
            pinfo: list[dict] = []
            for idx, (f, fi) in enumerate(zip(fs, fis)):
                if fi.kind != "plane" or fi.normal is None:
                    continue
                n_out = _outward_face_normal(kernel, sh, f, fi)
                if n_out is None:
                    continue
                vpts = np.asarray(bk.vertex_points(f), float).reshape(-1, 3)
                if len(vpts) < 3:
                    continue
                elens = [float(ei.length) for ei in bk.edge_infos(f) if ei.kind == "line"]
                pinfo.append(
                    {
                        "fi": idx,
                        "f": f,
                        "area": float(fi.area),
                        "n": n_out,
                        "c": np.asarray(fi.centroid, float),
                        "pts": vpts,
                        "min_e": min(elens) if elens else float("inf"),
                    }
                )
            for a in pinfo:
                if a["area"] >= area_max or a["min_e"] >= edge_tol:
                    continue
                best = None
                for b in pinfo:
                    if b["fi"] == a["fi"] or b["area"] < area_ratio * a["area"]:
                        continue
                    if float(a["n"] @ b["n"]) < cos_ang:
                        continue
                    offs = (a["pts"] - b["c"]) @ b["n"]
                    if float(offs.min()) < -max_depth or float(offs.max()) > max_depth:
                        continue
                    try:
                        if float(bk.distance(a["f"], b["f"])) > 1e-5:
                            continue
                    except Exception:  # noqa: BLE001
                        continue
                    if best is None or b["area"] > best[0]:
                        best = (b["area"], b, float(offs.min()))
                if best is None:
                    continue
                _, b, off_min = best
                nb = b["n"]
                cb = b["c"]
                d_shift = min(off_min, 0.0) - 2e-6
                vab = np.vstack([b["pts"], a["pts"]])
                e1 = np.cross(nb, [0.0, 1.0, 0.0] if abs(nb[1]) < 0.9 else [1.0, 0.0, 0.0])
                e1 /= float(np.linalg.norm(e1))
                e2 = np.cross(nb, e1)
                u1 = (vab - cb) @ e1
                u2 = (vab - cb) @ e2
                lo1, hi1 = float(u1.min()) - 0.005, float(u1.max()) + 0.005
                lo2, hi2 = float(u2.min()) - 0.005, float(u2.max()) + 0.005
                lo3, hi3 = d_shift, 0.02
                mat = np.eye(4)
                mat[:3, 0] = e1
                mat[:3, 1] = e2
                mat[:3, 2] = nb
                mat[:3, 3] = cb + 0.5 * (lo1 + hi1) * e1 + 0.5 * (lo2 + hi2) * e2 + 0.5 * (lo3 + hi3) * nb
                tbox = bk.transform(bk.make_box(hi1 - lo1, hi2 - lo2, hi3 - lo3), mat)
                try:
                    res = bk.boolean(BoolOpEnum.DIFFERENCE, sh, tbox)
                    sols = bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else [])
                    if len(sols) != 1:
                        continue
                    cand = sols[0]
                    v1 = float(bk.volume(cand))
                    t1 = float(bk.max_tolerance(cand))
                    f1 = len(bk.faces(cand))
                    if (
                        bk.is_valid(cand)
                        and bk.shell_closed(cand)
                        and f1 < f0
                        and abs(v1 - v0) <= 1e-3 * max(v0, 1e-12)
                        and t1 <= max(5e-6, 2.0 * t0)
                    ):
                        sh = cand
                        solid_breps[nm] = bk.serialize(cand)
                        records.append(
                            {
                                "kind": "solid_sliver_trimmed",
                                "bodies": [short_name(nm)],
                                "max_move": abs(d_shift),
                                "volume_delta": float(v1 - v0),
                                "locator": a["c"].tolist(),
                                "why": (
                                    f"trimmed shallow {a['min_e'] * 1e3:.3f} mm planar sliver face F{a['fi']} "
                                    f"on {short_name(nm)} onto adjacent face F{b['fi']} "
                                    f"(faces {f0} -> {f1}, dV {(v1 - v0) * 1e6:+.4f} cm3)"
                                ),
                            }
                        )
                        changed = True
                        break
                except Exception:  # noqa: BLE001
                    continue


def snap_plate_vertices_to_solids(
    kernel: Kernel,
    plates: list[PlateSpec],
    solid_breps: Mapping[str, str],
    cfg: HexPipeConfig,
    records: list[dict],
    *,
    tol: float = 3e-4,
    angle_tol_deg: float = 0.75,
) -> list[PlateSpec]:
    """Snap sharp plate outline corners within ``tol`` of a solid's vertex (projected into the
    plate plane) when the move keeps adjacent straight-edge directions within ``angle_tol_deg`` and
    preserves exact circular-arc radii for arc endpoints."""
    bk = kernel.backend
    solid_verts: list[tuple[str, np.ndarray]] = []
    for sname, brep in sorted(solid_breps.items()):
        sh = bk.deserialize_brep(brep)
        vpts = np.asarray(bk.vertex_points(sh), float).reshape(-1, 3)
        if not len(vpts):
            continue
        uniq = np.unique(np.round(vpts, 7), axis=0)
        solid_verts.append((sname, uniq))
    if not solid_verts:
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

        # Gather in-band solid vertices projected to plate UV once per plate
        cand_uv: list[tuple[str, np.ndarray, np.ndarray]] = []
        for sname, uniq in solid_verts:
            ns = uniq @ fa.n
            mask = (ns >= p_nlo - 2e-3) & (ns <= p_nhi + 2e-3)
            if not np.any(mask):
                continue
            pts_band = uniq[mask]
            uvs = np.array([fa.uv(q) for q in pts_band], float)
            cand_uv.append((sname, uvs, pts_band))
        if not cand_uv:
            out.append(p)
            continue

        for i in range(nc):
            if len(cs[i]) > 2 and cs[i][2]:
                continue
            ui = np.array(cs[i][:2], float)
            i_prev = (i - 1) % nc
            i_next = (i + 1) % nc
            prev_is_arc = len(cs[i_prev]) > 2 and bool(cs[i_prev][2])
            next_is_arc = len(cs[i_next]) > 2 and bool(cs[i_next][2])
            # Never perturb circular-arc endpoints (already aligned by snap_plate_arcs_to_solids)
            if prev_is_arc or next_is_arc:
                continue

            best = None
            for sname, uvs, pts_band in cand_uv:
                dists = np.linalg.norm(uvs - ui, axis=1)
                idx = int(np.argmin(dists))
                d = float(dists[idx])
                if not (1e-6 < d <= tol):
                    continue
                if best is None or d < best[0]:
                    best = (d, sname, uvs[idx], pts_band[idx])
            if best is None:
                continue
            d, sname, q_uv, q_w = best

            # Validate adjacent edges / arcs
            ok = True
            for nb_idx, is_arc in ((i_prev, prev_is_arc), (i_next, next_is_arc)):
                if is_arc:
                    arc_c = np.array(cs[nb_idx][:2], float)
                    arc_r = abs(float(cs[nb_idx][2]))
                    if abs(float(np.linalg.norm(q_uv - arc_c)) - arc_r) > 2e-5:
                        ok = False
                        break
                else:
                    u_nb = np.array(cs[nb_idx][:2], float)
                    v0 = ui - u_nb
                    v1 = q_uv - u_nb
                    l0, l1 = float(np.linalg.norm(v0)), float(np.linalg.norm(v1))
                    if l0 < 2e-3 or l1 < 2e-3:
                        ok = False
                        break
                    if float((v0 / l0) @ (v1 / l1)) < cos_ang:
                        ok = False
                        break
            if not ok:
                continue

            cs[i] = (float(q_uv[0]), float(q_uv[1])) + tuple(cs[i][2:])
            changed = True
            records.append(
                {
                    "kind": "solid_vertex_snap",
                    "bodies": [short_name(p.name), short_name(sname)],
                    "max_move": d,
                    "locator": q_w.tolist(),
                    "why": (
                        f"outline corner {i} of {short_name(p.name)} snapped {d * 1e3:.4f} mm "
                        f"onto vertex of solid {short_name(sname)}"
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
            overhang_faces: dict[str, list[dict]] = {}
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
                        overhang_faces.setdefault(pf["body"], []).append(pf)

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

            # For tiny exterior jitter (<= 0.1 mm) with no overhanging tilted end faces, prefer
            # snapping off-plane faces onto the largest-area majority plane via replace_face_planes
            # instead of slicing 20 um deeper with a trim box (which shifts adjacent bevel corners).
            if not overhang_bodies and (d_max - d_min) <= 1e-4 and hasattr(bk, "replace_face_planes"):
                # Group face centroids' d values within 1e-6 and pick the majority-area d_target
                d_groups: list[list[float]] = []  # [d_rep, total_area]
                for k in comp:
                    dk = float(pfaces[k]["c"] @ n_mean)
                    ak = float(pfaces[k]["area"])
                    placed = False
                    for dg in d_groups:
                        if abs(dk - dg[0]) <= 1e-6:
                            dg[1] += ak
                            placed = True
                            break
                    if not placed:
                        d_groups.append([dk, ak])
                d_target = max(d_groups, key=lambda dg: dg[1])[0]
                pl_pt = tuple(float(x) for x in (d_target * n_mean))
                pl_n = tuple(float(x) for x in n_mean)
                by_body_comp: dict[str, list[dict]] = {}
                for k in comp:
                    by_body_comp.setdefault(pfaces[k]["body"], []).append(pfaces[k])
                rfp_ok = True
                rfp_updated: dict[str, object] = {}
                rfp_moved: list[str] = []
                for nm, fs_b in sorted(by_body_comp.items()):
                    need = [
                        pf
                        for pf in fs_b
                        if float(np.abs(pf["pts"] @ n_mean - d_target).max()) > 1e-7
                        or float(pf["n"] @ n_mean) < 1.0 - 1e-9
                    ]
                    if not need:
                        continue
                    sh0 = shapes[nm]
                    v0 = float(bk.volume(sh0))
                    t0_ = float(bk.max_tolerance(sh0))
                    moves = [(pf["fi"], (pl_pt, pl_n)) for pf in need]
                    try:
                        cand = bk.replace_face_planes(sh0, moves, 1e-7)
                        v1 = float(bk.volume(cand))
                        if (
                            bk.is_valid(cand)
                            and bk.shell_closed(cand)
                            and abs(v1 - v0) <= 0.01 * max(v0, 1e-12)
                            and float(bk.max_tolerance(cand)) <= max(5e-6, 2.0 * t0_)
                        ):
                            rfp_updated[nm] = cand
                            rfp_moved.append(nm)
                        else:
                            rfp_ok = False
                            break
                    except Exception:  # noqa: BLE001
                        rfp_ok = False
                        break
                if rfp_ok and rfp_moved:
                    for nm, cand in rfp_updated.items():
                        shapes[nm] = cand
                        bodies_map[nm] = bk.serialize(cand)
                    used.update(comp)
                    records.append(
                        {
                            "kind": "boundary_plane_trim",
                            "bodies": [short_name(nm) for nm in rfp_moved],
                            "max_move": float(d_max - d_min),
                            "locator": all_pts.mean(0).tolist(),
                            "why": (
                                f"aligned {len(rfp_moved)} body end(s) onto shared exterior boundary plane "
                                f"n={np.round(n_mean, 4).tolist()}, d={d_target:.6f}"
                            ),
                        }
                    )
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
                    # For an overhanging tilted end face whose inner vertex sits just (<1.5 mm)
                    # inside d_cut, prefer replacing the tilted face plane directly onto d_cut so
                    # no sub-mm sliver remnant of the tilted face survives the boolean trim.
                    ov_fs = overhang_faces.get(nm)
                    if ov_fs and hasattr(bk, "replace_face_planes"):
                        inner_ov = min(float((pf["pts"] @ n_mean).min()) for pf in ov_fs)
                        if 0.0 <= d_cut - inner_ov <= 1.5e-3:
                            pl_pt = (d_cut * n_mean).tolist()
                            pl_n = n_mean.tolist()
                            moves = [(pf["fi"], (tuple(pl_pt), tuple(pl_n))) for pf in ov_fs]
                            try:
                                big = bk.replace_face_planes(sh0, moves, 1e-7)
                                v1 = float(bk.volume(big))
                                if (
                                    bk.is_valid(big)
                                    and bk.shell_closed(big)
                                    and 0.95 * v0 < v1 < v0 + 1e-6
                                    and float(bk.max_tolerance(big)) <= max(1e-5, 2.0 * t0_)
                                ):
                                    shapes[nm] = big
                                    bodies_map[nm] = bk.serialize(big)
                                    trimmed.append(nm)
                                    continue
                            except Exception:  # noqa: BLE001
                                pass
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


def _same_face(bk, shape, info) -> int | None:
    """Index of the planar face of ``shape`` that is ``info``'s (within 3 mm and 5 degrees), or None."""
    c, n = np.asarray(info.centroid, float), np.asarray(info.normal, float)
    near = [
        (float(np.linalg.norm(np.asarray(f.centroid, float) - c)), j)
        for j, f in enumerate(bk.face_infos(shape))
        if f.kind == "plane" and f.normal is not None and abs(float(np.asarray(f.normal, float) @ n)) >= 0.996
    ]
    return min(near)[1] if near and min(near)[0] < 3e-3 else None


def _replace_planes(bk, shape, moves: list[tuple[int, tuple]], tolerance: float = 1e-7) -> tuple[object, list[int]]:
    """``replace_face_planes``, tried once more on a STEP copy of ``shape`` when the kernel refuses it.

    The kernel may refuse a body for how its surfaces are written (left-handed cylinders of a sweep, stale vertex
    data after a cut), and the copy is written afresh. Neither form always works, so the body itself goes first.
    Returns the new shape and the index in it of each moved face. Raises when both attempts fail.
    """
    try:
        return bk.replace_face_planes(shape, moves, tolerance), [i for i, _ in moves]
    except Exception:  # noqa: BLE001
        infos = bk.face_infos(shape)
        with tempfile.TemporaryDirectory() as td:
            st = Path(td) / "norm.step"
            bk.write_step([shape], ["norm"], [(0.7, 0.7, 0.7)], str(st), unit="m", schema="AP214")
            copies = [d.shape for d in bk.read_step_shapes(st.read_bytes(), "M") if bk.faces(d.shape)]
        if len(copies) != 1:
            raise
        if len(bk.faces(copies[0])) != len(infos):
            raise
        found = [_same_face(bk, copies[0], infos[i]) for i, _ in moves]
        if None in found or len(set(found)) != len(found):
            raise
        return bk.replace_face_planes(copies[0], [(j, pl) for j, (_, pl) in zip(found, moves)], tolerance), found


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
    kink_snap_tol: float = 2.5e-4,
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

        def _ok(cand_sh, moves_used, idx) -> bool:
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
            for fi_idx, (_fi, _pl, a, _b, _mv, _lbl) in zip(idx, moves_used):
                if float(fis1[fi_idx].area) < 0.5 * a["area"]:
                    return False
            v1 = float(bk.volume(cand_sh))
            return abs(v1 - v0) <= 0.05 * max(v0, 1e-12)

        applied: list[tuple[int, tuple, dict, dict, float, str]] = []
        try:
            res, idx = _replace_planes(bk, sh0, [(m[0], m[1]) for m in cand_moves])
            if _ok(res, cand_moves, idx):
                shapes[nm] = res
                bodies_map[nm] = bk.serialize(res)
                applied = cand_moves
        except Exception:  # noqa: BLE001
            pass
        if not applied and len(cand_moves) > 1:
            cur = sh0
            for m in cand_moves:
                try:
                    # each on the shape the last one left: found again there, a STEP copy renumbers
                    at = _same_face(bk, cur, fis0[m[0]])
                    if at is None:
                        continue
                    r1, idx = _replace_planes(bk, cur, [(at, m[1])])
                    if _ok(r1, [m], idx):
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
                before = bodies_map[nm]
                _apply_moves(nm, cand_opp)
                if bodies_map[nm] != before:
                    any_changed = True

    # Pass 3: snap coplanar mating end faces onto the exact intersection line of adjacent
    # non-parallel side/broad faces when they meet at a sub-mm kink step (eliminates
    # micron-scale corner ledges imprinted onto neighbouring webs/flanges).
    if kink_snap_tol > 0.0:
        if any_changed:
            pfaces_by_body, max_area_by_body, all_faces = _collect_faces()
        cos_mate = math.cos(math.radians(0.25))

        def _shared_edge_pts(f_end: dict, f_adj: dict) -> np.ndarray | None:
            # Vertices of f_end that lie on f_adj's plane and match a vertex of f_adj
            d_pl = np.abs(f_end["pts"] @ f_adj["n_out"] - f_adj["d"])
            cand = f_end["pts"][d_pl <= 2e-5]
            if len(cand) < 2:
                return None
            # Verify at least 2 vertices match actual vertices of f_adj
            dists = np.linalg.norm(cand[:, None, :] - f_adj["pts"][None, :, :], axis=2).min(axis=1)
            matched = cand[dists <= 2e-5]
            return matched if len(matched) >= 2 else None

        def _validate_single(nm: str, fi_idx: int, plane: tuple, orig_area: float):
            sh0 = shapes[nm]
            v0 = float(bk.volume(sh0))
            t0 = float(bk.max_tolerance(sh0))
            tol_lim = max(5e-6, 2.0 * t0)
            fis0 = bk.face_infos(sh0)
            n_faces0 = len(fis0)
            min_a0 = min((float(fi.area) for fi in fis0), default=0.0)
            try:
                res, (fi_idx,) = _replace_planes(bk, sh0, [(fi_idx, plane)])
            except Exception:  # noqa: BLE001
                return None
            if not (bk.is_valid(res) and bk.shell_closed(res)):
                return None
            if float(bk.max_tolerance(res)) > tol_lim:
                return None
            fis1 = bk.face_infos(res)
            if len(fis1) != n_faces0:
                return None
            if min((float(fi.area) for fi in fis1), default=0.0) < 0.5 * min_a0:
                return None
            if float(fis1[fi_idx].area) < 0.5 * orig_area:
                return None
            v1 = float(bk.volume(res))
            if abs(v1 - v0) > 0.01 * max(v0, 1e-12):
                return None
            return res

        seen_pairs: set[tuple[str, int, str, int]] = set()
        for nm_a in sorted(shapes):
            mx_a = max_area_by_body.get(nm_a, 0.0)
            if mx_a <= 0.0:
                continue
            for a in pfaces_by_body.get(nm_a, ()):
                if a["area"] >= 0.35 * mx_a or a["area"] >= 0.04:
                    continue
                for nm_b in sorted(shapes):
                    if nm_b <= nm_a:
                        continue
                    mx_b = max_area_by_body.get(nm_b, 0.0)
                    if mx_b <= 0.0:
                        continue
                    for b in pfaces_by_body.get(nm_b, ()):
                        if b["area"] >= 0.35 * mx_b or b["area"] >= 0.04:
                            continue
                        pair_key = (nm_a, a["fi"], nm_b, b["fi"])
                        if pair_key in seen_pairs:
                            continue
                        dot_m = float(a["n_out"] @ b["n_out"])
                        if dot_m > -cos_mate:
                            continue
                        if np.any(a["lo"] > b["hi"] + 1e-4) or np.any(b["lo"] > a["hi"] + 1e-4):
                            continue
                        if float(np.abs(a["pts"] @ b["n_out"] - b["d"]).max()) > 1e-4:
                            continue
                        try:
                            if float(bk.distance(a["shape"], b["shape"])) > 1e-4:
                                continue
                        except Exception:  # noqa: BLE001
                            continue
                        seen_pairs.add(pair_key)

                        # Find adjacent non-parallel planar face pairs (g_a, g_b) with a tiny step along the seam
                        n_m = a["n_out"]
                        adj_a = [
                            (ga, pts)
                            for ga in pfaces_by_body.get(nm_a, ())
                            if ga["fi"] != a["fi"]
                            and abs(float(ga["n_out"] @ n_m)) < 0.99
                            and (pts := _shared_edge_pts(a, ga)) is not None
                        ]
                        adj_b = [
                            (gb, pts)
                            for gb in pfaces_by_body.get(nm_b, ())
                            if gb["fi"] != b["fi"]
                            and abs(float(gb["n_out"] @ n_m)) < 0.99
                            and (pts := _shared_edge_pts(b, gb)) is not None
                        ]
                        best_kink = None
                        for ga, pts_a in adj_a:
                            for gb, pts_b in adj_b:
                                cross = np.cross(ga["n_out"], gb["n_out"])
                                cn = float(np.linalg.norm(cross))
                                if not (0.05 <= cn <= 0.99):
                                    continue
                                # Both faces must face roughly the same side of the kink (outer-to-outer or inner-to-inner)
                                if float(ga["n_out"] @ gb["n_out"]) < 0.0:
                                    continue
                                dir_l = cross / cn
                                if abs(float(dir_l @ n_m)) > 1e-3:
                                    continue
                                # Check transverse direction in mating plane
                                t_dir = np.cross(n_m, dir_l)
                                tn = float(np.linalg.norm(t_dir))
                                if tn < 0.5:
                                    continue
                                t_dir /= tn
                                # Check that the two shared edges overlap along dir_l and have a micro-step along t_dir
                                la = pts_a @ dir_l
                                lb = pts_b @ dir_l
                                if min(float(la.max()), float(lb.max())) - max(float(la.min()), float(lb.min())) < 1e-3:
                                    continue
                                ta = float((pts_a @ t_dir).mean())
                                tb = float((pts_b @ t_dir).mean())
                                step = abs(ta - tb)
                                if not (1e-6 < step <= kink_snap_tol):
                                    continue
                                # Exact intersection point p_L of planes ga, gb and mid-plane along dir_l
                                mid_l = 0.5 * (
                                    max(float(la.min()), float(lb.min())) + min(float(la.max()), float(lb.max()))
                                )
                                mat_a = np.vstack([ga["n_out"], gb["n_out"], dir_l])
                                rhs = np.array([ga["d"], gb["d"], mid_l], float)
                                try:
                                    p_l = np.linalg.solve(mat_a, rhs)
                                except np.linalg.LinAlgError:
                                    continue
                                delta = float(n_m @ p_l) - a["d"]
                                if not (1e-6 < abs(delta) <= max(kink_snap_tol, 1e-3)):
                                    continue
                                score = (ga["area"] + gb["area"], -abs(delta))
                                if best_kink is None or score > best_kink[0]:
                                    best_kink = (score, p_l, delta, step, ga, gb, pts_a, pts_b)
                        if best_kink is None:
                            continue
                        _, p_l, delta, step, ga, gb, pts_a, pts_b = best_kink
                        # Check if a 3rd body shares the mating plane near this seam (if so, keep
                        # the mating plane fixed and prefer shifting a small bevel face instead).
                        third_on_seam = any(
                            h["body"] not in (nm_a, nm_b)
                            and abs(float(h["n_out"] @ n_m)) >= cos_mate
                            and float(np.abs(h["pts"] @ n_m - a["d"]).max()) <= 1e-4
                            and not (np.any(h["lo"] > a["hi"] + 5e-3) or np.any(a["lo"] > h["hi"] + 5e-3))
                            for h in all_faces
                        )
                        seam_done = False
                        if not third_on_seam:
                            pl_a = (tuple(float(x) for x in p_l), tuple(float(x) for x in n_m))
                            pl_b = (tuple(float(x) for x in p_l), tuple(float(-x) for x in n_m))
                            res_a = _validate_single(nm_a, a["fi"], pl_a, a["area"])
                            res_b = _validate_single(nm_b, b["fi"], pl_b, b["area"])
                            if res_a is not None and res_b is not None:
                                shapes[nm_a] = res_a
                                shapes[nm_b] = res_b
                                bodies_map[nm_a] = bk.serialize(res_a)
                                bodies_map[nm_b] = bk.serialize(res_b)
                                records.append(
                                    {
                                        "kind": "kink_seam_align",
                                        "bodies": [short_name(nm_a), short_name(nm_b)],
                                        "max_move": abs(delta),
                                        "locator": p_l.tolist(),
                                        "why": (
                                            f"mating seam F{a['fi']}/F{b['fi']} of {short_name(nm_a)}/{short_name(nm_b)} "
                                            f"shifted {abs(delta) * 1e3:.4f} mm onto exact kink intersection "
                                            f"(eliminated {step * 1e3:.4f} mm step)"
                                        ),
                                    }
                                )
                                any_changed = True
                                seam_done = True
                        if not seam_done:
                            # Fallback (or when a 3rd body pins the mating plane): if one kink face
                            # is a small bevel/chamfer (< 25% of its partner and < 0.04 m2), shift it
                            # parallel to itself to meet the larger face's corner on the mating plane.
                            if ga["area"] < 0.25 * gb["area"] and ga["area"] < 0.04:
                                s_nm, s_f, p_tgt = nm_a, ga, pts_b.mean(axis=0)
                                o_nm = nm_b
                            elif gb["area"] < 0.25 * ga["area"] and gb["area"] < 0.04:
                                s_nm, s_f, p_tgt = nm_b, gb, pts_a.mean(axis=0)
                                o_nm = nm_a
                            else:
                                s_nm = None
                            if s_nm is not None:
                                d_bevel = float(s_f["n_out"] @ p_tgt) - s_f["d"]
                                if 1e-6 < abs(d_bevel) <= kink_snap_tol:
                                    pl_s = (
                                        tuple(float(x) for x in p_tgt),
                                        tuple(float(x) for x in s_f["n_out"]),
                                    )
                                    res_s = _validate_single(s_nm, s_f["fi"], pl_s, s_f["area"])
                                    if res_s is not None:
                                        shapes[s_nm] = res_s
                                        bodies_map[s_nm] = bk.serialize(res_s)
                                        records.append(
                                            {
                                                "kind": "kink_bevel_align",
                                                "bodies": [short_name(s_nm), short_name(o_nm)],
                                                "max_move": abs(d_bevel),
                                                "locator": p_tgt.tolist(),
                                                "why": (
                                                    f"bevel face F{s_f['fi']} of {short_name(s_nm)} shifted "
                                                    f"{abs(d_bevel) * 1e3:.4f} mm to meet {short_name(o_nm)} "
                                                    f"(eliminated {step * 1e3:.4f} mm step)"
                                                ),
                                            }
                                        )
                                        any_changed = True

        # Pass 3b: align coplanar butt-joint mating seams onto nearby triple-plane intersections
        # where a third body's non-parallel planar face meets the shared broad face within 0.15 mm
        # (eliminates micron-scale overhang slivers and degenerate micro-triangles at T/Y junctions).
        if any_changed:
            pfaces_by_body, max_area_by_body, all_faces = _collect_faces()
        butt_tol = 1.5e-4
        seen_butt: set[tuple[str, int, str, int]] = set()
        for nm_a in sorted(shapes):
            mx_a = max_area_by_body.get(nm_a, 0.0)
            if mx_a <= 0.0:
                continue
            for a in pfaces_by_body.get(nm_a, ()):
                if a["area"] >= 0.35 * mx_a or a["area"] >= 0.04:
                    continue
                for nm_b in sorted(shapes):
                    if nm_b <= nm_a:
                        continue
                    mx_b = max_area_by_body.get(nm_b, 0.0)
                    if mx_b <= 0.0:
                        continue
                    for b in pfaces_by_body.get(nm_b, ()):
                        if b["area"] >= 0.35 * mx_b or b["area"] >= 0.04:
                            continue
                        pair_key = (nm_a, a["fi"], nm_b, b["fi"])
                        if pair_key in seen_butt:
                            continue
                        if float(a["n_out"] @ b["n_out"]) > -cos_mate:
                            continue
                        if np.any(a["lo"] > b["hi"] + 1e-4) or np.any(b["lo"] > a["hi"] + 1e-4):
                            continue
                        if float(np.abs(a["pts"] @ b["n_out"] - b["d"]).max()) > 1e-4:
                            continue
                        try:
                            if float(bk.distance(a["shape"], b["shape"])) > 1e-4:
                                continue
                        except Exception:  # noqa: BLE001
                            continue
                        seen_butt.add(pair_key)

                        n_m = a["n_out"]
                        adj_a = [
                            (ga, pts)
                            for ga in pfaces_by_body.get(nm_a, ())
                            if ga["fi"] != a["fi"]
                            and abs(float(ga["n_out"] @ n_m)) < 0.99
                            and (pts := _shared_edge_pts(a, ga)) is not None
                        ]
                        adj_b = [
                            (gb, pts)
                            for gb in pfaces_by_body.get(nm_b, ())
                            if gb["fi"] != b["fi"]
                            and abs(float(gb["n_out"] @ n_m)) < 0.99
                            and (pts := _shared_edge_pts(b, gb)) is not None
                        ]
                        # Find coplanar broad face pairs (ga, gb) continuing across the butt seam
                        copl_pairs = []
                        for ga, pts_a in adj_a:
                            for gb, pts_b in adj_b:
                                if float(ga["n_out"] @ gb["n_out"]) < cos_mate:
                                    continue
                                if abs(ga["d"] - gb["d"]) > 1e-4:
                                    continue
                                copl_pairs.append((ga, gb, pts_a, pts_b))
                        if not copl_pairs:
                            continue

                        best_triple = None
                        for ga, _gb, pts_a, pts_b in copl_pairs:
                            for h in all_faces:
                                if h["body"] in (nm_a, nm_b):
                                    continue
                                if np.any(h["lo"] > a["hi"] + 5e-3) or np.any(a["lo"] > h["hi"] + 5e-3):
                                    continue
                                cross = np.cross(ga["n_out"], h["n_out"])
                                cn = float(np.linalg.norm(cross))
                                if cn < 0.15:
                                    continue
                                dir_l = cross / cn
                                if abs(float(dir_l @ n_m)) > 1e-3:
                                    continue
                                # Check overlap or adjacency along dir_l (allow touching within 5 mm)
                                la = pts_a @ dir_l
                                lb = pts_b @ dir_l
                                lh = h["pts"] @ dir_l
                                s_lo = max(float(la.min()), float(lb.min()))
                                s_hi = min(float(la.max()), float(lb.max()))
                                if s_hi - s_lo < 1e-3:
                                    continue
                                if float(lh.max()) < s_lo - 5e-3 or float(lh.min()) > s_hi + 5e-3:
                                    continue
                                mid_l = 0.5 * (s_lo + s_hi)
                                mat_a = np.vstack([ga["n_out"], h["n_out"], dir_l])
                                rhs = np.array([ga["d"], h["d"], mid_l], float)
                                try:
                                    p_l = np.linalg.solve(mat_a, rhs)
                                except np.linalg.LinAlgError:
                                    continue
                                # Check that p_l is actually near h's finite face bounds
                                if np.any(p_l < h["lo"] - 5e-2) or np.any(p_l > h["hi"] + 5e-2):
                                    continue
                                delta = float(n_m @ p_l) - a["d"]
                                if not (1e-6 < abs(delta) <= butt_tol):
                                    continue
                                score = (h["area"], -abs(delta))
                                if best_triple is None or score > best_triple[0]:
                                    best_triple = (score, p_l, delta, h)
                        if best_triple is None:
                            continue
                        _, p_l, delta, h = best_triple
                        pl_a = (tuple(float(x) for x in p_l), tuple(float(x) for x in n_m))
                        pl_b = (tuple(float(x) for x in p_l), tuple(float(-x) for x in n_m))
                        res_a = _validate_single(nm_a, a["fi"], pl_a, a["area"])
                        res_b = _validate_single(nm_b, b["fi"], pl_b, b["area"])
                        if res_a is not None and res_b is not None:
                            shapes[nm_a] = res_a
                            shapes[nm_b] = res_b
                            bodies_map[nm_a] = bk.serialize(res_a)
                            bodies_map[nm_b] = bk.serialize(res_b)
                            records.append(
                                {
                                    "kind": "butt_seam_triple_align",
                                    "bodies": [short_name(nm_a), short_name(nm_b), short_name(h["body"])],
                                    "max_move": abs(delta),
                                    "locator": p_l.tolist(),
                                    "why": (
                                        f"butt seam F{a['fi']}/F{b['fi']} of {short_name(nm_a)}/{short_name(nm_b)} "
                                        f"shifted {abs(delta) * 1e3:.4f} mm onto intersection with "
                                        f"{short_name(h['body'])}"
                                    ),
                                }
                            )

        # Pass 3c: close sub-50 um corner overhang slivers between end faces of two bodies that
        # mate along a shared planar face (e.g. a curved rib end grazing a side plate corner by
        # 8-35 um, creating a 0.00 mm2 exterior micro-triangle).
        pfaces_by_body, max_area_by_body, all_faces = _collect_faces()
        corner_tol = 5e-5
        done_corner: set[tuple[str, int]] = set()
        for nm_a in sorted(shapes):
            mx_a = max_area_by_body.get(nm_a, 0.0)
            if mx_a <= 0.0:
                continue
            for a in pfaces_by_body.get(nm_a, ()):
                for nm_b in sorted(shapes):
                    if nm_b == nm_a:
                        continue
                    for b in pfaces_by_body.get(nm_b, ()):
                        if abs(float(a["n_out"] @ b["n_out"])) < cos_mate:
                            continue
                        if np.any(a["lo"] > b["hi"] + 1e-4) or np.any(b["lo"] > a["hi"] + 1e-4):
                            continue
                        if float(np.abs(b["pts"] @ a["n_out"] - a["d"]).max()) > 1e-4:
                            continue
                        n_m = a["n_out"]
                        # Small end faces of nm_a touching plane a, and non-parallel faces of nm_b touching plane b
                        end_a = [
                            (ga, pts)
                            for ga in pfaces_by_body.get(nm_a, ())
                            if ga["fi"] != a["fi"]
                            and ga["area"] < 0.25 * mx_a
                            and ga["area"] < 0.04
                            and abs(float(ga["n_out"] @ n_m)) < 0.35
                            and (pts := _shared_edge_pts(a, ga)) is not None
                        ]
                        end_b = [
                            (gb, pts)
                            for gb in pfaces_by_body.get(nm_b, ())
                            if gb["fi"] != b["fi"]
                            and gb["area"] < 0.04
                            and abs(float(gb["n_out"] @ n_m)) < 0.35
                            and (pts := _shared_edge_pts(b, gb)) is not None
                        ]
                        if not end_a or not end_b:
                            continue
                        for ga, pts_a in end_a:
                            if (nm_a, ga["fi"]) in done_corner:
                                continue
                            for gb, pts_b in end_b:
                                if abs(float(ga["n_out"] @ gb["n_out"])) > 0.99:
                                    continue
                                dmat = np.linalg.norm(pts_a[:, None, :] - pts_b[None, :, :], axis=2)
                                ia, ib = np.unravel_index(int(np.argmin(dmat)), dmat.shape)
                                md = float(dmat[ia, ib])
                                if not (1e-6 < md <= corner_tol):
                                    continue
                                p_tgt = pts_b[ib]
                                d_sh = float(ga["n_out"] @ p_tgt) - ga["d"]
                                if not (1e-6 < abs(d_sh) <= corner_tol):
                                    continue
                                pl_g = (
                                    tuple(float(x) for x in p_tgt),
                                    tuple(float(x) for x in ga["n_out"]),
                                )
                                res_g = _validate_single(nm_a, ga["fi"], pl_g, ga["area"])
                                if res_g is not None:
                                    shapes[nm_a] = res_g
                                    bodies_map[nm_a] = bk.serialize(res_g)
                                    done_corner.add((nm_a, ga["fi"]))
                                    records.append(
                                        {
                                            "kind": "corner_sliver_align",
                                            "bodies": [short_name(nm_a), short_name(nm_b)],
                                            "max_move": abs(d_sh),
                                            "locator": p_tgt.tolist(),
                                            "why": (
                                                f"end face F{ga['fi']} of {short_name(nm_a)} shifted "
                                                f"{abs(d_sh) * 1e3:.4f} mm onto corner of {short_name(nm_b)} "
                                                f"(closed {md * 1e3:.4f} mm sliver)"
                                            ),
                                        }
                                    )
                                    break


def trim_tangent_micro_facets(
    kernel: Kernel,
    solid_breps: dict[str, str],
    records: list[dict],
    *,
    max_area: float = 1e-4,
    max_width: float = 5e-4,
    angle_tol_deg: float = 1.5,
    plane_tol: float = 2e-5,
) -> None:
    """Eliminate sub-mm planar transition micro-facets sitting nearly coplanar (within
    ``angle_tol_deg`` and ``plane_tol``) between a broad planar face and a tangent curved face
    (e.g. cylinder) on conditioned solids.

    Clips with a bounded half-space box inset 2 um from the broad planar face so the broad plane
    meets the curved face cleanly in one fewer face and zero downstream imprinted sliver faces.
    """
    bk = kernel.backend
    cos_ang = math.cos(math.radians(angle_tol_deg))
    for nm in sorted(solid_breps):
        try:
            raw = bk.deserialize_brep(solid_breps[nm])
        except Exception:  # noqa: BLE001
            continue
        sols = bk.solids(raw) or ([raw] if bk.shape_type(raw) == "solid" else [])
        if len(sols) != 1:
            continue
        sol = sols[0]
        changed_solid = False
        for _pass in range(4):
            faces = bk.faces(sol)
            fis = bk.face_infos(sol)
            n_faces0 = len(faces)
            if n_faces0 < 4:
                break
            v0 = float(bk.volume(sol))
            t0 = float(bk.max_tolerance(sol))
            # Precompute vertex sets for adjacency
            f_pts = [np.asarray(bk.vertex_points(f), float).reshape(-1, 3) for f in faces]
            f_vkeys = [{tuple(round(float(x) * 1e5) for x in p) for p in pts} for pts in f_pts]
            applied_pass = False
            for ti, (ft, fit) in enumerate(zip(faces, fis)):
                if fit.kind != "plane" or fit.normal is None:
                    continue
                if not (0.0 < float(fit.area) < max_area):
                    continue
                e_lens = [float(ei.length) for ei in bk.edge_infos(ft)]
                if not e_lens or min(e_lens) >= max_width:
                    continue
                # Must share at least 2 vertices with a curved face AND 2 vertices with a broad planar face
                has_curved_nbr = any(
                    oi != ti and fis[oi].kind != "plane" and len(f_vkeys[ti] & f_vkeys[oi]) >= 2
                    for oi in range(n_faces0)
                )
                if not has_curved_nbr:
                    continue
                nt = _outward_face_normal(kernel, sol, ft, fit)
                if nt is None:
                    continue
                best_broad = None
                for bi, (fb, fib) in enumerate(zip(faces, fis)):
                    if bi == ti or fib.kind != "plane" or fib.normal is None:
                        continue
                    if float(fib.area) < 20.0 * float(fit.area):
                        continue
                    if len(f_vkeys[ti] & f_vkeys[bi]) < 2:
                        continue
                    nb = _outward_face_normal(kernel, sol, fb, fib)
                    if nb is None or float(nt @ nb) < cos_ang:
                        continue
                    cb = np.asarray(fib.centroid, float)
                    db = float(nb @ cb)
                    if len(f_pts[ti]) and float(np.abs(f_pts[ti] @ nb - db).max()) > plane_tol:
                        continue
                    if best_broad is None or float(fib.area) > best_broad[0]:
                        best_broad = (float(fib.area), bi, nb, cb)
                if best_broad is None:
                    continue
                _, bi, nb, cb = best_broad
                # Build oriented clip box spanning f_broad U f_tiny, inset 2 um along -nb
                union_pts = np.vstack([f_pts[bi], f_pts[ti]])
                # Orthonormal basis (u_ax, v_ax, nb)
                ref = np.array([0.0, 1.0, 0.0]) if abs(float(nb[1])) < 0.9 else np.array([1.0, 0.0, 0.0])
                u_ax = ref - float(ref @ nb) * nb
                u_ax /= float(np.linalg.norm(u_ax))
                v_ax = np.cross(nb, u_ax)
                v_ax /= float(np.linalg.norm(v_ax))
                rel = union_pts - cb
                us = rel @ u_ax
                vs = rel @ v_ax
                u_lo, u_hi = float(us.min()) - 0.02, float(us.max()) + 0.02
                v_lo, v_hi = float(vs.min()) - 0.02, float(vs.max()) + 0.02
                # Inset 2 um into the solid along -nb; box extends 0.05 m outward along +nb
                depth = 0.05
                inset = 2e-6
                center = cb + 0.5 * (u_lo + u_hi) * u_ax + 0.5 * (v_lo + v_hi) * v_ax + (0.5 * depth - inset) * nb
                mat = np.eye(4)
                mat[:3, 0] = u_ax
                mat[:3, 1] = v_ax
                mat[:3, 2] = nb
                mat[:3, 3] = center
                box = bk.transform(bk.make_box(u_hi - u_lo, v_hi - v_lo, depth), mat)
                try:
                    res = bk.boolean(BoolOpEnum.DIFFERENCE, sol, box)
                    cand_sols = bk.solids(res) or ([res] if bk.shape_type(res) == "solid" else [])
                    if not cand_sols:
                        continue
                    cand = max(cand_sols, key=lambda s_: float(bk.volume(s_)))
                    v1 = float(bk.volume(cand))
                    if (
                        bk.is_valid(cand)
                        and bk.shell_closed(cand)
                        and len(bk.faces(cand)) == n_faces0 - 1
                        and float(bk.max_tolerance(cand)) <= max(5e-6, 2.0 * t0)
                        and abs(v1 - v0) <= 1e-4 * max(v0, 1e-12)
                    ):
                        sol = cand
                        changed_solid = True
                        applied_pass = True
                        records.append(
                            {
                                "kind": "tangent_micro_facet_trim",
                                "bodies": [short_name(nm)],
                                "max_move": inset,
                                "volume_delta": v1 - v0,
                                "locator": np.asarray(fit.centroid, float).tolist(),
                                "why": (
                                    f"removed {min(e_lens) * 1e6:.1f} um tangent micro-facet F{ti} "
                                    f"({float(fit.area) * 1e6:.2f} mm2) into broad face F{bi} of {short_name(nm)}"
                                ),
                            }
                        )
                        break
                except Exception:  # noqa: BLE001
                    continue
            if not applied_pass:
                break
        if changed_solid:
            solid_breps[nm] = bk.serialize(sol)
