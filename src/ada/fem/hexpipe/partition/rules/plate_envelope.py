"""Localized plate-envelope partitioning.

Cuts directly touching cells of surrounding bodies along the front and back surface planes of
each plate, provided the plate spans a substantial fraction of the touched cell's local extent
perpendicular to the cut normal. Running a few hierarchical passes allows large primary plates to
partition surrounding plates into local zones first, which in turn localizes cuts from smaller
secondary stiffeners so cuts stay confined to directly touching cells and promote structured hex
meshing.

When a plate terminates near a cylindrical cutout on a larger plate without spanning the full cell,
an optional localized stop-plane cut (anchored at the contact end and width-bounded) isolates the
local arm touching the plate so the front/back envelope planes cut only that arm.
"""

from __future__ import annotations

import math

import numpy as np

from .....cad import POINT_ON
from ...geom.facade import Kernel
from ..features import CellGeom
from ..split import ALGORITHMS, crossing, cut_record, plane_section, split

_PERP_SIN = math.sin(math.radians(15.0))


def extract_plate_envelopes(
    kernel: Kernel,
    bodies: dict[str, str],
    dirs: dict[str, tuple | None],
    *,
    min_thickness: float = 5e-3,
) -> dict[str, dict]:
    """Extract each plate body's front/back plane pair ``(o_min, o_max, normal)``, bounding box,
    and deduplicated boundary sample points for exact contact checks."""
    envs: dict[str, dict] = {}
    for b in sorted(bodies):
        d = dirs.get(b)
        if d is None:
            continue
        dn = np.asarray(d, float)
        nrm = float(np.linalg.norm(dn))
        if nrm < 1e-12:
            continue
        dn = dn / nrm
        if dn[int(np.argmax(np.abs(dn)))] < 0:
            dn = -dn
        shs = kernel.cells_from_brep(bodies[b])
        if not shs:
            continue
        mp = kernel.mass_props(shs)
        B = np.asarray(mp.bboxes, float)
        bb = np.concatenate([B[:, :3].min(0), B[:, 3:].max(0)])
        cap_groups: list[list[float]] = []
        pts: list[np.ndarray] = []
        for s in shs:
            for fi in kernel.backend.face_infos(s):
                if fi.kind == "plane" and fi.normal is not None and abs(float(np.asarray(fi.normal) @ dn)) > 0.995:
                    off = float(np.asarray(fi.centroid) @ dn)
                    area = float(fi.area)
                    for g in cap_groups:
                        if abs(g[0] - off) < 5e-4:
                            g[1] += area
                            break
                    else:
                        cap_groups.append([off, area])
            es = kernel.backend.edge_samples(s, 5)
            if len(es):
                pts.append(np.vstack(es))
        if len(cap_groups) < 2 or not pts:
            continue
        max_a = max(g[1] for g in cap_groups)
        major = sorted(g[0] for g in cap_groups if g[1] >= 0.15 * max_a)
        if len(major) < 2:
            continue
        o_min, o_max = float(major[0]), float(major[-1])
        t_p = o_max - o_min
        if t_p < min_thickness:
            continue
        P_raw = np.vstack(pts)
        _, idx = np.unique(np.round(P_raw / 2e-3).astype(np.int64), axis=0, return_index=True)
        envs[b] = {
            "body": b,
            "normal": dn,
            "o_min": o_min,
            "o_max": o_max,
            "thickness": t_p,
            "bbox": bb,
            "pts": P_raw[idx],
            "area": float(max_a),
        }
    return envs


def _cell_touches_plate(
    kernel: Kernel,
    sh,
    cell_bb: np.ndarray,
    cell_pts: np.ndarray,
    env: dict,
    tol: float = 1.5e-3,
) -> tuple[bool, np.ndarray]:
    """Return ``(touches, hit_points)`` for exact ``POINT_ON`` contact between ``sh`` and plate ``env``."""
    pb = env["bbox"]
    if np.any(cell_bb[:3] > pb[3:] + tol) or np.any(cell_bb[3:] < pb[:3] - tol):
        return False, np.zeros((0, 3))
    sd_c = cell_pts @ env["normal"]
    if float(sd_c.max()) < env["o_min"] - tol or float(sd_c.min()) > env["o_max"] + tol:
        return False, np.zeros((0, 3))
    P = env["pts"]
    m = np.all(P >= cell_bb[:3] - tol, axis=1) & np.all(P <= cell_bb[3:] + tol, axis=1)
    if not m.any():
        return False, np.zeros((0, 3))
    P_near = P[m]
    cls = kernel.classify(sh, P_near, tol)
    hit = P_near[cls == POINT_ON]
    return len(hit) >= 2, hit


def _span_ok(pts: np.ndarray, hit: np.ndarray, n_p: np.ndarray, dq_u: np.ndarray | None, span_frac: float) -> bool:
    """Check whether contact ``hit`` spans at least ``span_frac`` of the cell perpendicular to ``n_p``."""
    if dq_u is not None:
        t_v = np.cross(n_p, dq_u)
        tn = float(np.linalg.norm(t_v))
        if tn <= 0.5:
            return False
        t_dir = t_v / tn
        c_span = float(np.ptp(pts @ t_dir))
        p_span = float(np.ptp(hit @ t_dir))
        return c_span > 1e-6 and p_span >= span_frac * c_span
    # Non-plate solid: require substantial contact span on both in-plane axes perpendicular to n_p
    ref = np.array([1.0, 0.0, 0.0]) if abs(n_p[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n_p, ref)
    u = u / np.linalg.norm(u)
    v = np.cross(n_p, u)
    cu, cv = float(np.ptp(pts @ u)), float(np.ptp(pts @ v))
    hu, hv = float(np.ptp(hit @ u)), float(np.ptp(hit @ v))
    fu = hu / max(1e-9, cu)
    fv = hv / max(1e-9, cv)
    return max(fu, fv) >= span_frac and min(fu, fv) >= 0.45


def _try_arc_localize(
    kernel: Kernel,
    state,
    cid: int,
    sh,
    pts: np.ndarray,
    hit: np.ndarray,
    n_p: np.ndarray,
    t_dir: np.ndarray,
    *,
    min_t: float,
    min_rel: float,
    st: dict,
) -> tuple[bool, list, np.ndarray | None, list]:
    """When a plate terminates near a cylindrical arc on a larger plate cell, try a single
    width-bounded, anchored cut normal to ``t_dir`` at the arc-facing contact end to isolate
    the local arm directly touching the plate."""
    ct = pts @ t_dir
    ht = hit @ t_dir
    c_lo, c_hi = float(ct.min()), float(ct.max())
    h_lo, h_hi = float(ht.min()), float(ht.max())
    p_span = h_hi - h_lo
    if p_span < 0.05:
        return False, [], None, []
    cyl_cens = [
        np.asarray(fi.centroid, float)
        for fi in kernel.backend.face_infos(sh)
        if fi.kind == "cylinder" and fi.centroid is not None and float(fi.area) > 1e-3
    ]
    if not cyl_cens:
        return False, [], None, []
    cyl_arr = np.vstack(cyl_cens)
    hit_mid = hit.mean(axis=0)
    # Candidate interior ends of P's contact (where c continues past P)
    ends = []
    if h_lo - c_lo > 0.15 * p_span:
        ends.append((h_lo, -1.0, hit[int(np.argmin(ht))]))
    if c_hi - h_hi > 0.15 * p_span:
        ends.append((h_hi, +1.0, hit[int(np.argmax(ht))]))
    if len(ends) != 1:
        # Only localize when P sits near one end of an arm and stops at an arc on the other end
        # (or pick the end closest to a cylinder face)
        ends.sort(
            key=lambda e: float(np.min(np.linalg.norm(cyl_arr - e[2][None, :], axis=1))),
        )
    max_width = 2.5 * p_span
    for t_stop, side_sign, anchor in ends:
        # Check that a cylindrical face sits close to this contact end on the continuing side
        dists = np.linalg.norm(cyl_arr - anchor[None, :], axis=1)
        cyl_t = cyl_arr @ t_dir
        on_side = (cyl_t - t_stop) * side_sign > -0.25 * p_span
        near_cyl = (dists <= max(0.55, 1.5 * p_span)) & on_side
        if not near_cyl.any():
            continue
        # Also verify the cylinder is reasonably close to the plate's contact region
        if float(np.min(np.linalg.norm(cyl_arr[near_cyl] - hit_mid[None, :], axis=1))) > max(0.8, 2.0 * p_span):
            continue
        p0 = t_stop * t_dir
        cr, th = crossing(pts, p0, t_dir, 1e-6)
        if not cr or th < min_t:
            continue
        sec = plane_section(kernel, sh, p0, t_dir, anchor, st, anchored=True)
        if not sec:
            continue
        # Ensure the localized cut is narrow along n_p (cuts only the arm, not a wide main plate)
        s_mp = kernel.mass_props(sec)
        sB = np.asarray(s_mp.bboxes, float)
        s_lo, s_hi = sB[:, :3].min(0), sB[:, 3:].max(0)
        corners = np.array(
            [[x, y, z] for x in (s_lo[0], s_hi[0]) for y in (s_lo[1], s_hi[1]) for z in (s_lo[2], s_hi[2])],
            float,
        )
        sec_w = float(np.ptp(corners @ n_p))
        if sec_w > max_width:
            continue
        pieces, touched = split(state, cid, sec, st, min_rel)
        if pieces and len(pieces) >= 2:
            return True, list(touched), p0, list(pieces)
    return False, [], None, []


def _transition_consistent_across_neighbours(
    q_name: str,
    eq: dict,
    envs: dict[str, dict],
    n_p: np.ndarray,
    t_dir: np.ndarray,
    x1: float,
    x2: float,
    ov_lo: float,
    ov_hi: float,
) -> bool:
    """Verify that a tapered cut ``(x1 at z_lo -> x2 at z_hi)`` on ``q_name`` does not conflict
    with a continuing coplanar through-plate across a side plate ``S`` (normal parallel to ``t_dir``)
    touching ``q_name`` at either end of ``[ov_lo, ov_hi]``."""
    dq = eq["normal"]
    z_lo, z_hi = eq["o_min"], eq["o_max"]
    x_lo, x_hi = min(x1, x2), max(x1, x2)
    tol = 5e-3

    # Helper: signed [o_min, o_max] of env along an arbitrary unit axis u
    def _proj_rng(e: dict, u: np.ndarray) -> tuple[float, float]:
        pts = e["pts"]
        p = pts @ u
        return float(p.min()), float(p.max())

    # Use Q's full extent along t_dir (where the cut plane actually meets bounding side plates S)
    q_t_lo, q_t_hi = _proj_rng(eq, t_dir)
    q_t_lo = min(q_t_lo, ov_lo)
    q_t_hi = max(q_t_hi, ov_hi)

    # Find side plates S whose normal is parallel to t_dir and which touch Q near q_t_lo or q_t_hi
    for s_name, es in envs.items():
        if s_name == q_name:
            continue
        dot_st = float(es["normal"] @ t_dir)
        if abs(dot_st) < 0.99:
            continue
        s_lo, s_hi = (es["o_min"], es["o_max"]) if dot_st > 0 else (-es["o_max"], -es["o_min"])
        # Does S bound Q at q_t_lo (S sits below q_t_lo, so s_hi ~ q_t_lo) or q_t_hi (s_lo ~ q_t_hi)?
        if abs(s_hi - q_t_lo) < tol:
            far_t, side_sign = s_lo, -1.0
        elif abs(s_lo - q_t_hi) < tol:
            far_t, side_sign = s_hi, +1.0
        else:
            continue
        # Does S overlap the transition region in (n_p, dq)?
        sn_lo, sn_hi = _proj_rng(es, n_p)
        sd_lo, sd_hi = _proj_rng(es, dq)
        if sn_hi < x_lo - tol or sn_lo > x_hi + tol or sd_hi < z_lo - tol or sd_lo > z_hi + tol:
            continue
        # Look for a continuing coplanar through-plate Q' touching S's far side
        for qp_name, eqp in envs.items():
            if qp_name in (q_name, s_name):
                continue
            dot_qq = float(eqp["normal"] @ dq)
            if abs(dot_qq) < 0.995:
                continue
            qz_lo, qz_hi = (eqp["o_min"], eqp["o_max"]) if dot_qq > 0 else (-eqp["o_max"], -eqp["o_min"])
            if abs(qz_lo - z_lo) > tol or abs(qz_hi - z_hi) > tol:
                continue
            qt_lo, qt_hi = _proj_rng(eqp, t_dir)
            touches_far = (
                (qt_hi >= far_t - tol and qt_lo < far_t - tol)
                if side_sign < 0
                else (qt_lo <= far_t + tol and qt_hi > far_t + tol)
            )
            if not touches_far:
                continue
            qn_lo, qn_hi = _proj_rng(eqp, n_p)
            if qn_hi < x_lo - tol or qn_lo > x_hi + tol:
                continue
            # Q' continues across S at this exact transition! Check whether Q' has matching plates
            # at x1 (on z_lo) and x2 (on z_hi) within 1 mm.
            has_x1 = False
            has_x2 = False
            for r_name, er in envs.items():
                if r_name in (q_name, s_name, qp_name):
                    continue
                dot_rn = float(er["normal"] @ n_p)
                if abs(dot_rn) < 0.995:
                    continue
                rt_lo, rt_hi = _proj_rng(er, t_dir)
                if min(rt_hi, qt_hi) - max(rt_lo, qt_lo) < 0.02:
                    continue
                rd_lo, rd_hi = _proj_rng(er, dq)
                rx_lo, rx_hi = (er["o_min"], er["o_max"]) if dot_rn > 0 else (-er["o_max"], -er["o_min"])
                if abs(rd_hi - z_lo) < tol or abs(rd_lo - z_lo) < tol:
                    if abs(rx_lo - x1) < 1e-3 or abs(rx_hi - x1) < 1e-3:
                        has_x1 = True
                if abs(rd_lo - z_hi) < tol or abs(rd_hi - z_hi) < tol:
                    if abs(rx_lo - x2) < 1e-3 or abs(rx_hi - x2) < 1e-3:
                        has_x2 = True
            if not (has_x1 and has_x2):
                return False
    return True


def _apply_transition_cuts(
    kernel: Kernel,
    state,
    q_name: str,
    eq: dict,
    envs: dict[str, dict],
    cands: list[dict],
    cell_info,
    cache: dict,
    body_st: dict,
    *,
    span_frac: float,
    min_t: float,
    max_taper_deg: float,
    min_rel: float,
) -> tuple[int, set[str], list[dict]]:
    """Cut through-plate ``q_name`` with edge-to-edge tapered planes between opposing plates
    welded on its opposite cap faces (``o_min`` vs ``o_max``) when their thicknesses or offsets
    differ by more than 0.5 mm and the taper stays within ``max_taper_deg``.

    Returns ``(n_cuts, handled_plate_bodies, records)``. Any opposing plate pair handled by a
    tapered transition is returned in ``handled_plate_bodies`` so flat cuts do not re-slice it
    into thin slivers.
    """
    dq = eq["normal"]
    z_lo, z_hi = eq["o_min"], eq["o_max"]
    t_q = eq["thickness"]
    if t_q < 5e-3:
        return 0, set(), []

    # Collect candidates touching q's bottom cap (z_lo) vs top cap (z_hi) across current cells
    on_lo: list[tuple[dict, np.ndarray]] = []
    on_hi: list[tuple[dict, np.ndarray]] = []
    ids0 = list(state.ids())
    for env in cands:
        hits = []
        for cid in ids0:
            sh, bb, pts = cell_info(cid)
            if not len(pts):
                continue
            ok_t, hit = _cell_touches_plate(kernel, sh, bb, pts, env)
            if ok_t:
                hits.append(hit)
        if not hits:
            continue
        H = np.vstack(hits)
        hd = H @ dq
        mean_d = float(hd.mean())
        if abs(mean_d - z_lo) < 3e-3:
            on_lo.append((env, H))
        elif abs(mean_d - z_hi) < 3e-3:
            on_hi.append((env, H))

    if not on_lo or not on_hi:
        return 0, set(), []

    n_cuts = 0
    handled: set[str] = set()
    records: list[dict] = []
    max_tan = math.tan(math.radians(max_taper_deg))

    for e1, h1 in on_lo:
        for e2, h2 in on_hi:
            if abs(float(e1["normal"] @ e2["normal"])) < 0.995:
                continue
            n_p = e1["normal"]
            n1_lo, n1_hi = e1["o_min"], e1["o_max"]
            # Orient e2's offsets along e1's normal sign
            if float(e1["normal"] @ e2["normal"]) < 0:
                n2_lo, n2_hi = -e2["o_max"], -e2["o_min"]
            else:
                n2_lo, n2_hi = e2["o_min"], e2["o_max"]
            # Must overlap (or sit within 20 mm) along n_p
            if min(n1_hi, n2_hi) < max(n1_lo, n2_lo) - 0.02:
                continue
            d_lo = abs(n2_lo - n1_lo)
            d_hi = abs(n2_hi - n1_hi)
            # Only a thickness/offset transition (at least one side steps by > 0.5 mm)
            if max(d_lo, d_hi) < 5e-4:
                continue
            if max(d_lo, d_hi) > max_tan * t_q:
                continue
            t_v = np.cross(n_p, dq)
            tn = float(np.linalg.norm(t_v))
            if tn <= 0.5:
                continue
            t_dir = t_v / tn
            t1_lo, t1_hi = float((h1 @ t_dir).min()), float((h1 @ t_dir).max())
            t2_lo, t2_hi = float((h2 @ t_dir).min()), float((h2 @ t_dir).max())
            ov_lo, ov_hi = max(t1_lo, t2_lo), min(t1_hi, t2_hi)
            ov_t = ov_hi - ov_lo
            if ov_t < 0.02:
                continue
            t_mid = 0.5 * (ov_lo + ov_hi)
            # Check cross-interface consistency across side plates bounding [ov_lo, ov_hi]
            if not (
                _transition_consistent_across_neighbours(q_name, eq, envs, n_p, t_dir, n1_lo, n2_lo, ov_lo, ov_hi)
                and _transition_consistent_across_neighbours(q_name, eq, envs, n_p, t_dir, n1_hi, n2_hi, ov_lo, ov_hi)
            ):
                # When a tapered cut conflicts with a flat continuing through-plate across the
                # side wall, check if the wider enclosing plate (e.g. 30 mm enclosing 20 mm)
                # matches that flat continuing joint. Cutting flat along the wider envelope keeps
                # the side wall aligned and lets the mesher sweep the transition bar along t_dir.
                flat_env = None
                if (
                    n2_lo <= n1_lo + 1e-3
                    and n2_hi >= n1_hi - 1e-3
                    and _transition_consistent_across_neighbours(
                        q_name, eq, envs, n_p, t_dir, n2_lo, n2_lo, ov_lo, ov_hi
                    )
                    and _transition_consistent_across_neighbours(
                        q_name, eq, envs, n_p, t_dir, n2_hi, n2_hi, ov_lo, ov_hi
                    )
                ):
                    flat_env = (n2_lo, n2_hi, e2["body"])
                elif (
                    n1_lo <= n2_lo + 1e-3
                    and n1_hi >= n2_hi - 1e-3
                    and _transition_consistent_across_neighbours(
                        q_name, eq, envs, n_p, t_dir, n1_lo, n1_lo, ov_lo, ov_hi
                    )
                    and _transition_consistent_across_neighbours(
                        q_name, eq, envs, n_p, t_dir, n1_hi, n1_hi, ov_lo, ov_hi
                    )
                ):
                    flat_env = (n1_lo, n1_hi, e1["body"])
                if flat_env is not None:
                    f_lo, f_hi, f_body = flat_env
                    bar_cids: set[int] = set()
                    for x_off, side_lbl in ((f_lo, "back"), (f_hi, "front")):
                        p_cut = x_off * n_p + 0.5 * (z_lo + z_hi) * dq + t_mid * t_dir
                        for cid in list(state.ids()):
                            if cid not in state.ids():
                                continue
                            sh, bb, pts = cell_info(cid)
                            if not len(pts):
                                continue
                            ct = pts @ t_dir
                            c_lo, c_hi = float(ct.min()), float(ct.max())
                            c_span = c_hi - c_lo
                            local_ov = min(c_hi, ov_hi) - max(c_lo, ov_lo)
                            if c_span <= 1e-6 or local_ov < span_frac * c_span:
                                continue
                            cr, th = crossing(pts, p_cut, n_p, 1e-6)
                            if not cr or th < min_t:
                                continue
                            sec = plane_section(kernel, sh, p_cut, n_p, p_cut, body_st, anchored=True)
                            if not sec:
                                continue
                            pieces, touched = split(state, cid, sec, body_st, min_rel)
                            if pieces and len(pieces) >= 2:
                                for t_ in touched:
                                    cache.pop(t_, None)
                                for pid_ in pieces:
                                    bar_cids.add(pid_)
                                records.append(
                                    cut_record(
                                        body_st,
                                        "plate_envelope",
                                        q_name,
                                        p_cut,
                                        n_p,
                                        p_cut,
                                        True,
                                        ALGORITHMS["plate_envelope"],
                                        pieces,
                                        source=f"flat_enclosing:{f_body}:{side_lbl}",
                                    )
                                )
                    # Isolate the overlap segment along t_dir inside the [f_lo, f_hi] junction bar
                    # when the narrower plate terminates mid-bar (e.g. a shorter stiffener below).
                    for t_stop, t_lbl in ((ov_lo, "lo"), (ov_hi, "hi")):
                        p_stop = 0.5 * (f_lo + f_hi) * n_p + 0.5 * (z_lo + z_hi) * dq + t_stop * t_dir
                        for cid in sorted(bar_cids):
                            if cid not in state.ids():
                                continue
                            sh, bb, pts = cell_info(cid)
                            if not len(pts):
                                continue
                            cn = pts @ n_p
                            if float(cn.min()) < f_lo - 2e-3 or float(cn.max()) > f_hi + 2e-3:
                                continue
                            cr, th = crossing(pts, p_stop, t_dir, 1e-6)
                            if not cr or th < min_t:
                                continue
                            sec = plane_section(kernel, sh, p_stop, t_dir, p_stop, body_st, anchored=True)
                            if not sec:
                                continue
                            pieces, touched = split(state, cid, sec, body_st, min_rel)
                            if pieces and len(pieces) >= 2:
                                for t_ in touched:
                                    cache.pop(t_, None)
                                bar_cids.update(pieces)
                                records.append(
                                    cut_record(
                                        body_st,
                                        "plate_envelope",
                                        q_name,
                                        p_stop,
                                        t_dir,
                                        p_stop,
                                        True,
                                        ALGORITHMS["plate_envelope"],
                                        pieces,
                                        source=f"flat_enclosing_stop:{f_body}:{t_lbl}",
                                    )
                                )
                handled.add(e1["body"])
                handled.add(e2["body"])
                continue
            pair_made = 0
            for x1, x2, side_lbl in ((n1_lo, n2_lo, "back"), (n1_hi, n2_hi, "front")):
                v_conn = (x2 - x1) * n_p + (z_hi - z_lo) * dq
                n_cut = np.cross(t_dir, v_conn)
                nc_norm = float(np.linalg.norm(n_cut))
                if nc_norm < 1e-12:
                    continue
                n_cut = n_cut / nc_norm
                p_cut = 0.5 * (x1 + x2) * n_p + 0.5 * (z_lo + z_hi) * dq + t_mid * t_dir
                for cid in list(state.ids()):
                    if cid not in state.ids():
                        continue
                    sh, bb, pts = cell_info(cid)
                    if not len(pts):
                        continue
                    # Localization guard: opposing overlap must span >= span_frac of the cell along t_dir
                    ct = pts @ t_dir
                    c_lo, c_hi = float(ct.min()), float(ct.max())
                    c_span = c_hi - c_lo
                    local_ov = min(c_hi, ov_hi) - max(c_lo, ov_lo)
                    if c_span <= 1e-6 or local_ov < span_frac * c_span:
                        continue
                    cr, th = crossing(pts, p_cut, n_cut, 1e-6)
                    if not cr or th < min_t:
                        continue
                    sec = plane_section(kernel, sh, p_cut, n_cut, p_cut, body_st, anchored=True)
                    if not sec:
                        continue
                    pieces, touched = split(state, cid, sec, body_st, min_rel)
                    if pieces and len(pieces) >= 2:
                        for t_ in touched:
                            cache.pop(t_, None)
                        n_cuts += 1
                        pair_made += 1
                        records.append(
                            cut_record(
                                body_st,
                                "plate_envelope_transition",
                                q_name,
                                p_cut,
                                n_cut,
                                p_cut,
                                True,
                                ALGORITHMS["plate_envelope"],
                                pieces,
                                source=f"transition:{e1['body']}<->{e2['body']}:{side_lbl}",
                            )
                        )
            if pair_made:
                handled.add(e1["body"])
                handled.add(e2["body"])

    return n_cuts, handled, records


def _infer_solid_axis(kernel: Kernel, shs: list) -> tuple[np.ndarray | None, float]:
    """Infer an extrusion axis and span for a ``SolidSpec`` without an explicit ``sweep_dir``
    by finding the largest-area pair of opposing parallel planar faces."""
    groups: list[list] = []
    for sh in shs:
        for fi in kernel.backend.face_infos(sh):
            if fi.kind != "plane" or fi.normal is None or fi.centroid is None or float(fi.area) < 1e-4:
                continue
            n = np.asarray(fi.normal, float)
            ln = float(np.linalg.norm(n))
            if ln < 1e-12:
                continue
            n = n / ln
            if n[int(np.argmax(np.abs(n)))] < 0:
                n = -n
            off = float(np.asarray(fi.centroid, float) @ n)
            area = float(fi.area)
            for g in groups:
                if abs(float(g[0] @ n)) > 0.995:
                    g[1] += area
                    g[2].append((off, area))
                    break
            else:
                groups.append([n, area, [(off, area)]])
    best_n = None
    best_score = 0.0
    best_span = 0.0
    for n, total_a, offs in groups:
        # Cluster distinct plane offsets along n
        levels: list[list[float]] = []
        for off, area in offs:
            for lv in levels:
                if abs(lv[0] - off) < 1e-3:
                    lv[1] += area
                    break
            else:
                levels.append([off, area])
        if len(levels) < 2:
            continue
        max_a = max(lv[1] for lv in levels)
        major = [lv[0] for lv in levels if lv[1] >= 0.15 * max_a]
        if len(major) < 2:
            continue
        span = float(max(major) - min(major))
        if span <= 0.15:
            continue
        if total_a > best_score:
            best_score = total_a
            best_n = n
            best_span = span
    return best_n, best_span


def _interval_union_len(intervals: list[tuple[float, float]]) -> float:
    if not intervals:
        return 0.0
    ivs = sorted(intervals)
    tot = 0.0
    lo, hi = ivs[0]
    for a, b in ivs[1:]:
        if a <= hi + 2e-3:
            hi = max(hi, b)
        else:
            tot += max(0.0, hi - lo)
            lo, hi = a, b
    return tot + max(0.0, hi - lo)


def _hits_transverse_side_face(
    kernel: Kernel,
    sh,
    hit: np.ndarray,
    n_p: np.ndarray,
    dq_u: np.ndarray,
    plate_thick: float = 0.0,
    tol: float = 2.5e-3,
) -> bool:
    """Return True when most of ``hit`` lies on a transverse side face of ``sh`` forming a
    T-junction with ``n_p`` — either a planar side face (neither parallel to ``n_p`` nor an end
    cap along ``dq_u``) or a cylindrical side face met end-on radially by the plate."""
    if len(hit) < 2:
        return False
    has_cyl_hit = False
    on_parallel_or_cap = False
    for fi in kernel.backend.face_infos(sh):
        if fi.kind == "plane" and fi.normal is not None and fi.centroid is not None:
            fn = np.asarray(fi.normal, float)
            fn_len = float(np.linalg.norm(fn))
            if fn_len < 1e-12:
                continue
            fn = fn / fn_len
            fc = np.asarray(fi.centroid, float)
            d = np.abs((hit - fc[None, :]) @ fn)
            if float(np.mean(d <= tol)) >= 0.75:
                if abs(float(fn @ n_p)) > 0.90 or abs(float(fn @ dq_u)) > 0.25:
                    on_parallel_or_cap = True
                else:
                    return True
        elif fi.kind == "cylinder":
            has_cyl_hit = True
    if not has_cyl_hit or on_parallel_or_cap:
        return False
    # Radial/transverse contact on a cylindrical side face: contact spans the plate's thickness
    # along n_p while staying narrow along the radial direction t_dir = n_p x dq_u.
    t_v = np.cross(n_p, dq_u)
    tn = float(np.linalg.norm(t_v))
    if tn <= 0.5:
        return False
    t_dir = t_v / tn
    span_n = float(np.ptp(hit @ n_p))
    span_t = float(np.ptp(hit @ t_dir))
    if plate_thick > 1e-6 and span_n < 0.5 * plate_thick - tol:
        return False
    if span_t > max(0.03, 1.5 * max(plate_thick, 0.01)):
        return False
    h_lo, h_hi = hit.min(axis=0), hit.max(axis=0)
    bk = kernel.backend
    for f in bk.faces(sh):
        if str(bk.face_surface_type(f)).lower() != "cylinder":
            continue
        fb = np.asarray(bk.bbox(f), float)
        if not (np.any(h_hi < fb[:3] - tol) or np.any(h_lo > fb[3:] + tol)):
            return True
    return False


def _pick_local_section(
    kernel: Kernel, sec: list, anchor: np.ndarray, t_dir: np.ndarray, h_t_lo: float, h_t_hi: float
) -> list:
    """When an anchored plane section across a concave/C-shaped shell yields multiple faces,
    keep only the single local cross-section face closest to ``anchor`` within the contact band."""
    if len(sec) <= 1:
        return sec
    best_f = None
    best_d = float("inf")
    for f in sec:
        pts_f = np.asarray(kernel.backend.vertex_points(f), float).reshape(-1, 3)
        if not len(pts_f):
            continue
        ft = pts_f @ t_dir
        if float(ft.max()) < h_t_lo - 0.08 or float(ft.min()) > h_t_hi + 0.08:
            continue
        c_f = pts_f.mean(axis=0)
        d = float(np.linalg.norm(c_f - anchor))
        if d < best_d:
            best_d = d
            best_f = f
    return [best_f] if best_f is not None else []


def _apply_beam_perp_cuts(
    kernel: Kernel,
    state,
    q_name: str,
    dq_u: np.ndarray,
    cands: list[dict],
    cell_info,
    cache: dict,
    body_st: dict,
    *,
    span_frac: float,
    min_t: float,
    min_rel: float,
) -> tuple[int, list[dict]]:
    """Cut a thick extruded solid (``q_true_thick > 0.15``) along the front/back planes of thin
    perpendicular plates (or coplanar sister plate pairs) landing on a planar side face of the
    extrusion, whenever the local anchored cross-section cuts cleanly through a thin wall
    (``sec_t <= 0.15``) and the combined planar contact covers ``>= span_frac`` along ``dq_u``."""
    # Group coplanar thin plate candidates sharing (n_p, o_min, o_max) within 2 mm so sister plates
    # flanking a web (e.g. left/right stiffeners on either side of a central gusset) combine cleanly.
    groups: list[dict] = []
    for env in cands:
        if env["thickness"] > 0.15:
            continue
        n_p = env["normal"]
        o_min, o_max = env["o_min"], env["o_max"]
        for g in groups:
            dot = float(g["normal"] @ n_p)
            if abs(dot) > 0.995:
                lo, hi = (o_min, o_max) if dot > 0 else (-o_max, -o_min)
                if abs(lo - g["o_min"]) < 2e-3 and abs(hi - g["o_max"]) < 2e-3:
                    g["envs"].append(env)
                    break
        else:
            groups.append({"normal": n_p, "o_min": o_min, "o_max": o_max, "envs": [env]})

    n_cuts = 0
    records: list[dict] = []
    for grp in groups:
        n_p = grp["normal"]
        o_min, o_max = grp["o_min"], grp["o_max"]
        t_v = np.cross(n_p, dq_u)
        tn = float(np.linalg.norm(t_v))
        if tn <= 0.5:
            continue
        t_dir = t_v / tn

        # Verify that on at least one cell of Q, the combined planar T-junction contact of this
        # coplanar plate group covers >= span_frac of the cell's dq_u extent.
        contact_hits: list[np.ndarray] = []
        for cid in list(state.ids()):
            sh, bb, pts = cell_info(cid)
            if not len(pts):
                continue
            c_dspan = float(np.ptp(pts @ dq_u))
            if c_dspan <= 1e-6:
                continue
            ivs: list[tuple[float, float]] = []
            cell_hits: list[np.ndarray] = []
            for env in grp["envs"]:
                ok_t, hit = _cell_touches_plate(kernel, sh, bb, pts, env)
                if not ok_t:
                    continue
                if not _hits_transverse_side_face(kernel, sh, hit, n_p, dq_u, plate_thick=float(env["thickness"])):
                    continue
                hd = hit @ dq_u
                ivs.append((float(hd.min()), float(hd.max())))
                cell_hits.append(hit)
            if cell_hits and _interval_union_len(ivs) >= span_frac * c_dspan:
                contact_hits.extend(cell_hits)
        if not contact_hits:
            continue
        H_all = np.vstack(contact_hits)
        h_mid = H_all.mean(axis=0)
        h_t_lo = float((H_all @ t_dir).min())
        h_t_hi = float((H_all @ t_dir).max())
        src_lbl = "+".join(e["body"] for e in grp["envs"])

        # Pre-check: every side of this plate group that crosses Q near the contact must yield a
        # clean single thin-wall cross-section (rejects oblique corner plates whose other face
        # slices diagonally through a wide/multi-branch cross-section).
        sides_ok = True
        for off in (o_min, o_max):
            p0 = off * n_p
            for cid in list(state.ids()):
                sh, bb, pts = cell_info(cid)
                if not len(pts):
                    continue
                cr, th = crossing(pts, p0, n_p, 1e-6)
                if not cr or th < min_t:
                    continue
                ct = pts @ t_dir
                if float(ct.max()) < h_t_lo - 0.06 or float(ct.min()) > h_t_hi + 0.06:
                    continue
                cd = pts @ dq_u
                c_mid_d = 0.5 * (float(cd.min()) + float(cd.max()))
                anchor = h_mid + (off - float(h_mid @ n_p)) * n_p + (c_mid_d - float(h_mid @ dq_u)) * dq_u
                sec = plane_section(kernel, sh, p0, n_p, anchor, body_st, anchored=True)
                sec = _pick_local_section(kernel, sec, anchor, t_dir, h_t_lo, h_t_hi)
                if not sec or len(sec) != 1:
                    sides_ok = False
                    break
                sec_pts = np.asarray(kernel.backend.vertex_points(sec[0]), float).reshape(-1, 3)
                if not len(sec_pts) or float(np.ptp(sec_pts @ t_dir)) > 0.15:
                    sides_ok = False
                    break
            if not sides_ok:
                break
        if not sides_ok:
            continue

        for off, side_lbl in ((o_min, "back"), (o_max, "front")):
            p0 = off * n_p
            for cid in list(state.ids()):
                if cid not in state.ids():
                    continue
                sh, bb, pts = cell_info(cid)
                if not len(pts):
                    continue
                cr, th = crossing(pts, p0, n_p, 1e-6)
                if not cr or th < min_t:
                    continue
                ct = pts @ t_dir
                if float(ct.max()) < h_t_lo - 0.06 or float(ct.min()) > h_t_hi + 0.06:
                    continue
                cd = pts @ dq_u
                c_mid_d = 0.5 * (float(cd.min()) + float(cd.max()))
                anchor = h_mid + (off - float(h_mid @ n_p)) * n_p + (c_mid_d - float(h_mid @ dq_u)) * dq_u
                sec = plane_section(kernel, sh, p0, n_p, anchor, body_st, anchored=True)
                sec = _pick_local_section(kernel, sec, anchor, t_dir, h_t_lo, h_t_hi)
                if not sec or len(sec) != 1:
                    continue
                sec_pts = np.asarray(kernel.backend.vertex_points(sec[0]), float).reshape(-1, 3)
                if not len(sec_pts):
                    continue
                sec_t = float(np.ptp(sec_pts @ t_dir))
                if sec_t > 0.15:
                    continue
                st_lo, st_hi = float((sec_pts @ t_dir).min()), float((sec_pts @ t_dir).max())
                if st_hi < h_t_lo - 5e-3 or st_lo > h_t_hi + 5e-3:
                    continue
                sec_area = float(kernel.backend.area(sec[0]))
                if sec_area > 1e-12:
                    tr = state.split(cid, sec, True, min_rel)
                    if not tr.ok or len(tr.shapes) < 2:
                        continue
                    if min(float(kernel.backend.volume(sp)) / sec_area for sp in tr.shapes) < 3.0e-3:
                        continue
                pieces, touched = split(state, cid, sec, body_st, min_rel)
                if pieces and len(pieces) >= 2:
                    for t_ in touched:
                        cache.pop(t_, None)
                    n_cuts += 1
                    records.append(
                        cut_record(
                            body_st,
                            "plate_envelope",
                            q_name,
                            p0,
                            n_p,
                            anchor,
                            True,
                            ALGORITHMS["plate_envelope"],
                            pieces,
                            source=f"beam_perp:{src_lbl}:{side_lbl}",
                        )
                    )
    return n_cuts, records


def apply_plate_envelope_cuts(
    kernel: Kernel,
    bodies: dict[str, str],
    dirs: dict[str, tuple | None],
    cfg,
) -> tuple[dict[str, str], set[str], dict]:
    """Apply localized plate-envelope front/back cuts across ``bodies``.

    Returns ``(updated_bodies, cut_body_names, stats)``.
    """
    pc = cfg.partition
    min_t = max(2.0 * float(pc.min_cut), 0.010)
    span_frac = float(pc.plate_envelope_span)
    max_rounds = max(1, int(pc.plate_envelope_rounds))
    arc_localize = bool(pc.plate_envelope_arc_localize)
    do_transitions = bool(pc.plate_envelope_transitions)
    do_collars = bool(pc.plate_envelope_collars)
    max_taper_deg = float(pc.plate_envelope_max_taper_deg)
    min_rel = 1e-3

    envs = extract_plate_envelopes(kernel, bodies, dirs, min_thickness=float(pc.min_cut))
    if not envs:
        return (
            dict(bodies),
            set(),
            {
                "cuts": 0,
                "transition_cuts": 0,
                "collar_cuts": 0,
                "arc_localizations": 0,
                "skipped_nonlocal": 0,
                "records": [],
            },
        )

    plate_order = sorted(envs.values(), key=lambda e: (-e["thickness"], -e["area"], e["body"]))
    out = dict(bodies)
    changed: set[str] = set()
    records: list[dict] = []
    n_cuts = 0
    n_trans = 0
    n_collar = 0
    n_arc = 0
    n_skip = 0

    for q_name in sorted(bodies):
        dq = dirs.get(q_name)
        dq_u = None
        if dq is not None:
            dq_v = np.asarray(dq, float)
            dn = float(np.linalg.norm(dq_v))
            if dn > 1e-12:
                dq_u = dq_v / dn
        shs_q = kernel.cells_from_brep(out[q_name])
        if not shs_q:
            continue
        mp_q = kernel.mass_props(shs_q)
        v_q0 = float(np.sum(mp_q.volumes))
        Bq = np.asarray(mp_q.bboxes, float)
        bb_q = np.concatenate([Bq[:, :3].min(0), Bq[:, 3:].max(0)])
        q_thick = float(np.abs(dq_u) @ (bb_q[3:] - bb_q[:3])) if dq_u is not None else float("inf")
        # Allow through-thickness propagation across stacked sub-layers of thin plates (e.g.
        # layer-split plates whose inner layer does not directly touch a perpendicular stiffener).
        is_layered_plate = dq_u is not None and len(shs_q) > 1 and q_thick <= 0.15
        is_beam_solid = dq_u is not None and q_thick > 0.15
        do_flat = not (str(pc.plate_envelope_mode) == "layered" and not is_layered_plate)
        do_local_sec = not do_flat and dq_u is not None and q_thick <= 0.15
        eq_q = envs.get(q_name)
        beam_axis = dq_u
        beam_span = eq_q["thickness"] if eq_q is not None else q_thick
        if beam_axis is None and do_collars:
            beam_axis, beam_span = _infer_solid_axis(kernel, shs_q)
        do_beam_perp = bool(
            beam_axis is not None and beam_span > 0.15 and do_collars and pc.plate_envelope_beam_perp
        )
        if (
            not do_flat
            and not do_local_sec
            and not (do_transitions and eq_q is not None)
            and not (do_collars and is_beam_solid)
            and not do_beam_perp
        ):
            continue

        cands = []
        collar_cands = []
        par_cos = math.cos(math.radians(15.0))
        axis_chk = dq_u if dq_u is not None else beam_axis
        for env in plate_order:
            if env["body"] == q_name:
                continue
            pb = env["bbox"]
            if np.any(bb_q[:3] > pb[3:] + 3e-3) or np.any(bb_q[3:] < pb[:3] - 3e-3):
                continue
            n_p = env["normal"]
            if axis_chk is not None:
                dot_nd = abs(float(n_p @ axis_chk))
                if is_beam_solid and do_collars and env["thickness"] <= 0.15 and dot_nd >= par_cos:
                    collar_cands.append(env)
                if dot_nd > _PERP_SIN:
                    continue
            cands.append(env)
        if not cands and not collar_cands:
            continue

        state = kernel.backend.partition_state(shs_q, float(pc.split_fuzzy))
        cache: dict[int, tuple] = {}
        body_st: dict = {}
        body_cut = False

        def cell_info(cid: int):
            if cid not in cache:
                sh = state.shape(cid)
                bb = np.asarray(kernel.mass_props([sh]).bboxes[0], float)
                pts = CellGeom(kernel, sh).samples()
                cache[cid] = (sh, bb, pts)
            return cache[cid]

        if do_collars and collar_cands:
            for env in collar_cands:
                n_p = env["normal"]
                for off, side_lbl in ((env["o_min"], "back"), (env["o_max"], "front")):
                    p0 = off * n_p
                    for cid in list(state.ids()):
                        if cid not in state.ids():
                            continue
                        sh, bb, pts = cell_info(cid)
                        if not len(pts):
                            continue
                        cr, th = crossing(pts, p0, n_p, 1e-6)
                        if not cr or th < min_t:
                            continue
                        ok_t, hit = _cell_touches_plate(kernel, sh, bb, pts, env)
                        if not ok_t:
                            continue
                        anchor = hit.mean(axis=0)
                        anchor = anchor + (off - float(anchor @ n_p)) * n_p
                        sec = plane_section(kernel, sh, p0, n_p, anchor, body_st, anchored=True)
                        if not sec:
                            continue
                        pieces, touched = split(state, cid, sec, body_st, min_rel)
                        if pieces and len(pieces) >= 2:
                            for t_ in touched:
                                cache.pop(t_, None)
                            n_collar += 1
                            n_cuts += 1
                            body_cut = True
                            records.append(
                                cut_record(
                                    body_st,
                                    "plate_envelope_collar",
                                    q_name,
                                    p0,
                                    n_p,
                                    anchor,
                                    True,
                                    ALGORITHMS["plate_envelope"],
                                    pieces,
                                    source=f"collar:{env['body']}:{side_lbl}",
                                )
                            )

        if do_beam_perp and beam_axis is not None and cands:
            bp_made, bp_recs = _apply_beam_perp_cuts(
                kernel,
                state,
                q_name,
                beam_axis,
                cands,
                cell_info,
                cache,
                body_st,
                span_frac=span_frac,
                min_t=min_t,
                min_rel=min_rel,
            )
            if bp_made:
                n_cuts += bp_made
                body_cut = True
                records.extend(bp_recs)

        handled_trans: set[str] = set()
        if do_transitions and eq_q is not None:
            t_made, handled_trans, t_recs = _apply_transition_cuts(
                kernel,
                state,
                q_name,
                eq_q,
                envs,
                cands,
                cell_info,
                cache,
                body_st,
                span_frac=span_frac,
                min_t=min_t,
                max_taper_deg=max_taper_deg,
                min_rel=min_rel,
            )
            if t_made or t_recs:
                n_trans += t_made
                n_cuts += len(t_recs)
                body_cut = True
                records.extend(t_recs)

        for _rd in range(max_rounds if (do_flat or do_local_sec) else 0):
            rd_cuts = 0
            for env in cands:
                if env["body"] in handled_trans:
                    continue
                n_p = env["normal"]
                o_min, o_max = env["o_min"], env["o_max"]
                t_dir = None
                if dq_u is not None:
                    t_v = np.cross(n_p, dq_u)
                    tn = float(np.linalg.norm(t_v))
                    if tn > 0.5:
                        t_dir = t_v / tn

                # Optional localized arc-stop subdivision before front/back cuts
                if do_flat and arc_localize and t_dir is not None:
                    for cid in list(state.ids()):
                        if cid not in state.ids():
                            continue
                        sh, bb, pts = cell_info(cid)
                        if not len(pts):
                            continue
                        ok_t, hit = _cell_touches_plate(kernel, sh, bb, pts, env)
                        if not ok_t:
                            continue
                        if _span_ok(pts, hit, n_p, dq_u, span_frac):
                            continue
                        # Only localize if at least one of P's front/back planes would actually cross this cell
                        if not (crossing(pts, o_min * n_p, n_p, 1e-6)[0] or crossing(pts, o_max * n_p, n_p, 1e-6)[0]):
                            continue
                        did, touched, loc_p0, loc_pieces = _try_arc_localize(
                            kernel,
                            state,
                            cid,
                            sh,
                            pts,
                            hit,
                            n_p,
                            t_dir,
                            min_t=min_t,
                            min_rel=min_rel,
                            st=body_st,
                        )
                        if did:
                            for t_ in touched:
                                cache.pop(t_, None)
                            n_arc += 1
                            rd_cuts += 1
                            body_cut = True
                            records.append(
                                cut_record(
                                    body_st,
                                    "plate_envelope_arc",
                                    q_name,
                                    loc_p0,
                                    t_dir,
                                    hit.mean(axis=0),
                                    True,
                                    ALGORITHMS["plate_envelope"],
                                    loc_pieces,
                                    source=f"arc_localize:{env['body']}",
                                )
                            )

                # For layered plates, collect P's direct contact footprint across all layers so
                # envelope cuts propagate cleanly through stacked inner layers behind the contact.
                layer_hit = np.zeros((0, 3))
                if is_layered_plate and t_dir is not None:
                    hits_all = []
                    for cid in list(state.ids()):
                        sh, bb, pts = cell_info(cid)
                        if not len(pts):
                            continue
                        ok_l, h_l = _cell_touches_plate(kernel, sh, bb, pts, env)
                        if ok_l:
                            hits_all.append(h_l)
                    if hits_all:
                        layer_hit = np.vstack(hits_all)

                for off, side_lbl in ((o_min, "back"), (o_max, "front")):
                    p0 = off * n_p
                    for cid in list(state.ids()):
                        if cid not in state.ids():
                            continue
                        sh, bb, pts = cell_info(cid)
                        if not len(pts):
                            continue
                        cr, th = crossing(pts, p0, n_p, 1e-6)
                        if not cr or th < min_t:
                            continue
                        ok_t, hit = _cell_touches_plate(kernel, sh, bb, pts, env)
                        if (not ok_t or not _span_ok(pts, hit, n_p, dq_u, span_frac)) and (
                            len(layer_hit) >= 2 and t_dir is not None
                        ):
                            # Check 2D in-plane overlap with the direct contact footprint along t_dir
                            ct = pts @ t_dir
                            ht = layer_hit @ t_dir
                            if (
                                float(ct.max()) >= float(ht.min()) - 2.5e-3
                                and float(ct.min()) <= float(ht.max()) + 2.5e-3
                            ):
                                m_in = (ht >= float(ct.min()) - 2.5e-3) & (ht <= float(ct.max()) + 2.5e-3)
                                if int(m_in.sum()) >= 2:
                                    hit = layer_hit[m_in]
                                    ok_t = True
                        if not ok_t:
                            continue
                        if do_flat and not _span_ok(pts, hit, n_p, dq_u, span_frac):
                            n_skip += 1
                            continue
                        anchor = hit.mean(axis=0)
                        # Project anchor onto the cut plane and the cell's mid-plane along dq_u so
                        # the anchored section lies strictly inside the cell (even when hit sits on a cap).
                        anchor = anchor + (off - float(anchor @ n_p)) * n_p
                        if dq_u is not None:
                            cd = pts @ dq_u
                            c_mid = 0.5 * (float(cd.min()) + float(cd.max()))
                            anchor = anchor + (c_mid - float(anchor @ dq_u)) * dq_u
                        sec = plane_section(kernel, sh, p0, n_p, anchor, body_st, anchored=True)
                        if not sec:
                            continue
                        if do_local_sec:
                            if t_dir is None:
                                continue
                            sec_pts = np.vstack(
                                [np.asarray(kernel.backend.vertex_points(f), float).reshape(-1, 3) for f in sec]
                            )
                            sec_span = float(np.ptp(sec_pts @ t_dir)) if len(sec_pts) else 0.0
                            hit_span = float(np.ptp(hit @ t_dir))
                            cov = hit_span / max(sec_span, 1e-9)
                            # Restrict single-layer envelope cuts to compact transverse bridging
                            # plates whose contact spans the full local neck/arm cross-section,
                            # avoiding long flange-to-flange cross-grids that multiply cell count.
                            max_local_span = 0.90 if (0.90 <= cov <= 1.05) else 0.60
                            if sec_span > max_local_span or not (0.85 <= cov <= 1.05):
                                n_skip += 1
                                continue
                            sec_area = sum(float(kernel.backend.area(f)) for f in sec)
                            if sec_area > 1e-12:
                                tr = state.split(cid, sec, True, min_rel)
                                if not tr.ok or len(tr.shapes) < 2:
                                    continue
                                if min(float(kernel.backend.volume(sp)) / sec_area for sp in tr.shapes) < 3.0e-3:
                                    n_skip += 1
                                    continue
                        pieces, touched = split(state, cid, sec, body_st, min_rel)
                        if pieces and len(pieces) >= 2:
                            for t_ in touched:
                                cache.pop(t_, None)
                            n_cuts += 1
                            rd_cuts += 1
                            body_cut = True
                            records.append(
                                cut_record(
                                    body_st,
                                    "plate_envelope",
                                    q_name,
                                    p0,
                                    n_p,
                                    hit.mean(axis=0),
                                    True,
                                    ALGORITHMS["plate_envelope"],
                                    pieces,
                                    source=f"{env['body']}:{side_lbl}",
                                )
                            )
            if rd_cuts == 0:
                break

        if body_cut:
            ids = state.ids()
            new_shs = [state.shape(i) for i in ids]
            v_q1 = float(np.sum(kernel.mass_props(new_shs).volumes)) if new_shs else 0.0
            if new_shs and abs(v_q1 - v_q0) <= float(pc.phase_vol_rtol) * max(v_q0, 1e-12):
                out[q_name] = kernel.cells_to_brep(new_shs)
                changed.add(q_name)

    return (
        out,
        changed,
        {
            "cuts": n_cuts,
            "transition_cuts": n_trans,
            "collar_cuts": n_collar,
            "arc_localizations": n_arc,
            "skipped_nonlocal": n_skip,
            "bodies": len(changed),
            "records": records,
        },
    )
