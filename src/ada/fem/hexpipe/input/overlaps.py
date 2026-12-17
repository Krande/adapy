"""Pre-fuse body operations: kink overshoot trim, parallel plate layer split, design-overlap
boolean resolution, and degenerate zero-volume cell removal.

All geometry operations run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`.
"""

from __future__ import annotations

import numpy as np

from ada.geom.booleans import BoolOpEnum

from ..config import HexPipeConfig
from ..geom.facade import Kernel
from .snaps import ReconstructState, short_name


def kink_trim(kernel: Kernel, shp: list, argn: list[str], state: ReconstructState, ovcut: list[dict]) -> None:
    """Trim kink overshoots past the partner plate's outer face plane (in place on ``shp``)."""
    bk = kernel.backend
    for n, nrm, off, other in state.kink_trims:
        nrm_ = np.asarray(nrm, float)
        for q, (s0, n0) in enumerate(zip(shp, argn)):
            if n0 != n:
                continue
            try:
                ps = []
                for fl in (False, True):
                    p_ = bk.boolean(
                        BoolOpEnum.INTERSECTION, s0, bk.make_halfspace((off * nrm_).tolist(), nrm_.tolist(), fl)
                    )
                    ps += bk.solids(p_) or ([p_] if bk.shape_type(p_) == "solid" else [])
                big = max(ps, key=lambda x: float(bk.volume(x)))
                dv_ = float(bk.volume(big)) - float(bk.volume(s0))
                if not bk.is_valid(big) or dv_ < -0.05 * float(bk.volume(s0)):
                    raise RuntimeError(f"trim removed {-dv_:.3e} m3 (valid {bk.is_valid(big)})")
                shp[q] = big
                ovcut.append(
                    {
                        "kind": "kink_trim",
                        "bodies": [short_name(n), short_name(other)],
                        "max_move": 0.0,
                        "volume_delta": dv_,
                        "locator": list(map(float, bk.center_of_mass(big))),
                        "why": f"end of {short_name(n)} trimmed at the outer face plane of {short_name(other)} ({-dv_ * 1e6:.4f} cm3)",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                ovcut.append(
                    {
                        "kind": "kink_trim",
                        "status": "failed",
                        "bodies": [short_name(n), short_name(other)],
                        "why": str(exc)[:120],
                    }
                )


def layer_split(
    kernel: Kernel,
    shp: list,
    argn: list[str],
    meta: dict,
    cfg: HexPipeConfig,
    state: ReconstructState | None,
    ovcut: list[dict],
) -> tuple[list, list[str]]:
    """Split the thicker of two centred parallel touching plates at the thinner plate's face planes."""
    bk = kernel.backend
    rc = cfg.reconstruct
    out_s, out_n = list(shp), list(argn)
    names = list(dict.fromkeys(argn))
    for a in names:
        for b in names:
            ma, mb = meta.get(a), meta.get(b)
            if a == b or not ma or not mb or len(ma) < 3 or len(mb) < 3:
                continue
            c = float(np.dot(ma[0], mb[0]))
            if 1.0 - abs(c) > rc.par or ma[1] <= mb[1] + 1e-6 or abs(ma[2] - mb[2] * float(np.sign(c))) > 1e-7:
                continue
            # Do not slice a thicker plate into razor-thin (< 4.5 mm) outer skins across its entire
            # body; small thickness steps (e.g. 25 mm vs 20 mm = 2.5 mm skin) are better handled
            # locally at the joint transition than by propagating sliver layers into neighbours.
            if 0.5 * (ma[1] - mb[1]) < 4.5e-3:
                continue
            sa = [s for s, n in zip(out_s, out_n) if n == a]
            sb = [s for s, n in zip(out_s, out_n) if n == b]
            if not sa or not sb or min(float(bk.distance(x, y)) for x in sa for y in sb) > 1e-6:
                continue
            if state is not None and state.is_vetoed("layer_split", a, b):
                ovcut.append(
                    {
                        "kind": "layer_split",
                        "status": "vetoed",
                        "bodies": [short_name(a), short_name(b)],
                        "max_move": 0.0,
                        "volume_delta": 0.0,
                        "locator": None,
                        "why": f"vetoed by the user (not applied): {short_name(a)} split into layers at the faces of {short_name(b)}",
                    }
                )
                continue
            n_ = np.asarray(ma[0], float)
            levels = [ma[2] - mb[1] / 2.0, ma[2] + mb[1] / 2.0]
            pieces = sa
            for lev in levels:
                nxt = []
                for s in pieces:
                    o_ = (lev * n_).tolist()
                    for flip in (False, True):
                        try:
                            p_ = bk.boolean(BoolOpEnum.INTERSECTION, s, bk.make_halfspace(o_, n_.tolist(), flip))
                        except Exception:  # noqa: BLE001
                            continue
                        sols = bk.solids(p_) or ([p_] if bk.shape_type(p_) == "solid" else [])
                        nxt += [q for q in sols if float(bk.volume(q)) > 1e-12]
                pieces = nxt
            v0_ = sum(float(bk.volume(s)) for s in sa)
            v1_ = sum(float(bk.volume(s)) for s in pieces)
            if abs(v1_ - v0_) > 1e-10 + 1e-7 * v0_ or not all(bk.is_valid(p) for p in pieces):
                ovcut.append(
                    {
                        "kind": "layer_split",
                        "status": "failed",
                        "bodies": [short_name(a), short_name(b)],
                        "why": f"volume {v0_:.6e} -> {v1_:.6e}",
                    }
                )
                continue
            keep = [(s, n) for s, n in zip(out_s, out_n) if n != a]
            out_s = [s for s, _ in keep] + pieces
            out_n = [n for _, n in keep] + [a] * len(pieces)
            ovcut.append(
                {
                    "kind": "layer_split",
                    "bodies": [short_name(a), short_name(b)],
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": list(map(float, bk.center_of_mass(sb[0]))),
                    "why": (
                        f"{short_name(a)} ({ma[1] * 1e3:.1f} mm) split into {len(pieces)} layers at the faces of "
                        f"{short_name(b)} ({mb[1] * 1e3:.1f} mm)"
                    ),
                }
            )
    return out_s, out_n


def kink_miter_plane(ma, mb, verts, max_tilt_deg: float, tol: float = 2e-5):
    """The mitre plane of two plates that overlap at a kink: through the line where their outer faces
    meet and the line where their inner faces meet. ``ma``, ``mb``: ``(normal, thickness, mid offset)``
    of the plates; ``verts``: the vertices of their overlap. Returns ``(point, normal, tilt_a, tilt_b)``
    (tilts in degrees: how far the plane leans from each plate's normal), or None when the overlap is
    not a kink's (it must reach exactly two of the four lines where a face plane of one plate meets one
    of the other, a pair on opposite faces of both plates) or a tilt exceeds ``max_tilt_deg``."""
    na, nb = np.asarray(ma[0], float), np.asarray(mb[0], float)
    na, nb = na / np.linalg.norm(na), nb / np.linalg.norm(nb)
    c = float(na @ nb)
    if abs(c) > 1.0 - 1e-6:
        return None
    V = np.asarray(verts, float).reshape(-1, 3)
    if not len(V):
        return None
    lines = set()
    for sa in (-1, 1):
        for sb in (-1, 1):
            on_a = np.abs(V @ na - (ma[2] + sa * ma[1] / 2.0)) <= tol
            on_b = np.abs(V @ nb - (mb[2] + sb * mb[1] / 2.0)) <= tol
            if (on_a & on_b).any():
                lines.add((sa, sb))
    if len(lines) != 2:
        return None
    (sa1, sb1), (sa2, sb2) = sorted(lines)
    if sa1 != -sa2 or sb1 != -sb2:
        return None

    def point(sa, sb):  # (the point of the line in the plane spanned by the two normals)
        ca, cb = ma[2] + sa * ma[1] / 2.0, mb[2] + sb * mb[1] / 2.0
        al, be = np.linalg.solve(np.array([[1.0, c], [c, 1.0]]), np.array([ca, cb]))
        return al * na + be * nb

    p1, p2 = point(sa1, sb1), point(sa2, sb2)
    w = p2 - p1
    lw = float(np.linalg.norm(w))
    if lw < 1e-9:
        return None
    w /= lw
    e = np.cross(na, nb)
    e /= np.linalg.norm(e)
    m = np.cross(e, w)
    m /= np.linalg.norm(m)
    ta = float(np.degrees(np.arccos(min(1.0, abs(float(w @ na))))))
    tb = float(np.degrees(np.arccos(min(1.0, abs(float(w @ nb))))))
    if max(ta, tb) > max_tilt_deg:
        return None
    p0 = p1 + float((V.mean(0) - p1) @ e) * e  # (on the plane, at the overlap)
    return p0, m, ta, tb


def _kink_miter(kernel: Kernel, shp, new_shp, a_: int, b_: int, ma, mb, max_tilt_deg: float):
    """Divide the overlap of the kinked plates ``a_`` and ``b_`` along their mitre plane: each plate
    loses the half on the other's side. Returns ``((new a, dv), (new b, dv), info)`` or None (no kink,
    or a cut that does not check out: the caller gives the overlap to one plate as before)."""
    bk = kernel.backend
    if new_shp[a_] is None or new_shp[b_] is None:
        return None

    def solids(s, vmin):
        return [q for q in (bk.solids(s) or ([s] if bk.shape_type(s) == "solid" else [])) if float(bk.volume(q)) > vmin]

    sols = solids(bk.boolean(BoolOpEnum.INTERSECTION, shp[a_], shp[b_]), 1e-12)
    if len(sols) != 1:
        return None
    ov = sols[0]
    mp = kink_miter_plane(ma, mb, np.asarray(bk.vertex_points(ov), float).reshape(-1, 3), max_tilt_deg)
    if mp is None:
        return None
    p0, m, ta, tb = mp
    side_a = float((np.asarray(bk.center_of_mass(shp[a_]), float) - p0) @ m)
    side_b = float((np.asarray(bk.center_of_mass(shp[b_]), float) - p0) @ m)
    if side_a * side_b >= 0:
        return None
    halves, flips = {}, {}
    for flip in (False, True):
        hs = solids(bk.boolean(BoolOpEnum.INTERSECTION, ov, bk.make_halfspace(p0.tolist(), m.tolist(), flip)), 1e-13)
        if len(hs) != 1:
            return None
        s = float((np.asarray(bk.center_of_mass(hs[0]), float) - p0) @ m)
        halves["a" if s * side_a > 0 else "b"] = hs[0]
        flips["a" if s * side_a > 0 else "b"] = flip
    if len(halves) != 2:
        return None
    out = []
    for i, other in ((a_, "b"), (b_, "a")):
        v0 = float(bk.volume(new_shp[i]))
        cut = bk.boolean(BoolOpEnum.DIFFERENCE, new_shp[i], halves[other])
        rem = v0 - float(bk.volume(cut))
        sl = 1e-9 + 2e-6 * v0
        if not (
            bk.is_valid(cut)
            and len(solids(cut, 1e-12)) == 1
            and -sl <= rem <= 1.02 * float(bk.volume(halves[other])) + sl
        ):
            return None
        out.append((cut, -rem))
    info = {"tilts": [ta, tb], "locator": [float(x) for x in bk.center_of_mass(ov)], "plane": (p0, m), "flips": flips}
    return out[0], out[1], info


def _miter_end(kernel: Kernel, new_shp: list, i: int, p0, m, flip: bool, mo, tol: float = 2e-5):
    """What plate ``i`` still has beyond the mitre plane after its kink overlap was divided there (its
    end where no partner plate lies, between two partner plates say) goes to the body it shares most
    face with, so that the plate's end is one plane over its whole width. ``flip``: the half space
    beyond the plane; ``mo``: the partner plate's ``(normal, thickness, mid offset)`` (a piece must lie
    within its faces). Returns ``[(receiver index, volume)]``; ``new_shp`` is updated in place."""
    bk = kernel.backend

    def solids(s, vmin):
        return [q for q in (bk.solids(s) or ([s] if bk.shape_type(s) == "solid" else [])) if float(bk.volume(q)) > vmin]

    def area(s):
        return float(sum(fi.area for fi in bk.face_infos(s)))

    moved = []
    no = np.asarray(mo[0], float)
    far = solids(bk.boolean(BoolOpEnum.INTERSECTION, new_shp[i], bk.make_halfspace(list(p0), list(m), flip)), 1e-13)
    for nub in far:
        V = np.asarray(bk.vertex_points(nub), float).reshape(-1, 3)
        vn = float(bk.volume(nub))
        if not len(V) or float(np.abs(V @ no - mo[2]).max()) > mo[1] / 2.0 + tol:
            continue  # (not the plate's end at this kink)
        if vn > 0.05 * float(bk.volume(new_shp[i])):
            continue
        bn = np.asarray(bk.bbox(nub), float)
        best = None
        for j, s in enumerate(new_shp):
            if j == i or s is None:
                continue
            bj = np.asarray(bk.bbox(s), float)
            if np.any(bj[:3] > bn[3:] + tol) or np.any(bj[3:] < bn[:3] - tol):
                continue
            try:
                un = solids(bk.boolean(BoolOpEnum.UNION, s, nub), 1e-13)
            except Exception:  # noqa: BLE001 - no union: not this body
                continue
            vj = float(bk.volume(s))
            if len(un) != 1 or not bk.is_valid(un[0]) or abs(float(bk.volume(un[0])) - vj - vn) > 1e-9 + 2e-6 * vj:
                continue
            shared = 0.5 * (area(s) + area(nub) - area(un[0]))
            if shared > 1e-8 and (best is None or shared > best[0] + 1e-10):
                best = (shared, j, un[0])
        if best is None:
            continue
        v0 = float(bk.volume(new_shp[i]))
        rest = solids(bk.boolean(BoolOpEnum.DIFFERENCE, new_shp[i], nub), 1e-12)
        if len(rest) != 1 or not bk.is_valid(rest[0]) or abs(v0 - vn - float(bk.volume(rest[0]))) > 1e-9 + 2e-6 * v0:
            continue
        _sh, j, un = best
        unify = getattr(bk, "unify_coplanar_faces", None)
        if unify is not None:
            try:
                uu = unify(un)
                if bk.is_valid(uu) and abs(float(bk.volume(uu)) - float(bk.volume(un))) <= 1e-9 + 2e-6 * float(
                    bk.volume(un)
                ):
                    un = uu
            except Exception:  # noqa: BLE001 - the union as it is
                pass
        new_shp[i], new_shp[j] = rest[0], un
        moved.append((j, vn))
    return moved


def resolve_overlaps(
    kernel: Kernel,
    shp: list,
    argn: list[str],
    cells: list,
    per_arg: list[list[int]],
    v_in: dict[str, float],
    meta: dict,
    cfg: HexPipeConfig,
    state: ReconstructState | None,
    ovcut: list[dict],
) -> tuple[list, list[str], bool]:
    """Cut losing bodies by winning bodies on design overlaps before the final fuse."""
    bk = kernel.backend
    rc = cfg.reconstruct
    seen: dict[int, list[int]] = {}
    for i in range(len(argn)):
        for j in per_arg[i]:
            seen.setdefault(j, []).append(i)
    pairs = set()
    expect: dict[tuple[int, int], float] = {}
    for j, args in seen.items():
        for a_ in args:
            for b_ in args:
                if a_ < b_ and argn[a_] != argn[b_]:
                    pairs.add((a_, b_))
                    expect[(a_, b_)] = expect.get((a_, b_), 0.0) + float(bk.volume(cells[j]))
    if not pairs:
        return shp, argn, False

    forced = state.forced_overlaps if state is not None else set()

    def wins(a_, b_) -> bool:
        if (argn[b_], argn[a_]) in forced or (argn[a_], argn[b_]) in forced:
            return (argn[b_], argn[a_]) in forced
        ma, mb = meta.get(argn[a_]), meta.get(argn[b_])
        if (
            rc.overlap_rule == "thicker"
            and ma
            and mb
            and abs(abs(float(np.dot(ma[0], mb[0]))) - 1.0) < rc.par
            and abs(ma[1] - mb[1]) > 1e-6
        ):
            return ma[1] > mb[1]
        return v_in[argn[a_]] > v_in[argn[b_]]

    new_shp, new_argn = list(shp), list(argn)
    miters = []
    for a_, b_ in sorted(pairs):
        w, l_ = (a_, b_) if wins(a_, b_) else (b_, a_)
        v0_ = float(bk.volume(new_shp[l_])) if new_shp[l_] is not None else 0.0
        if state is not None and state.is_vetoed("overlap_cut", argn[l_], argn[w]):
            ovcut.append(
                {
                    "kind": "overlap_cut",
                    "status": "vetoed",
                    "bodies": [short_name(argn[l_]), short_name(argn[w])],
                    "max_move": 0.0,
                    "volume_delta": 0.0,
                    "locator": None,
                    "why": f"vetoed by the user (not applied): design overlap {expect[(a_, b_)]:.3e} m3",
                }
            )
            continue
        ma_, mb_ = meta.get(argn[a_]), meta.get(argn[b_])
        if (
            rc.kink_miter_deg > 0
            and ma_
            and mb_
            and not (state is not None and state.is_vetoed("kink_miter", argn[a_], argn[b_]))
        ):
            try:
                km = _kink_miter(kernel, shp, new_shp, a_, b_, ma_, mb_, float(rc.kink_miter_deg))
            except Exception:  # noqa: BLE001 - no mitre: the overlap goes to one plate
                km = None
            if km is not None:
                (new_shp[a_], dva), (new_shp[b_], dvb), info = km
                miters.append((a_, b_, info["plane"], info["flips"]))
                ovcut.append(
                    {
                        "kind": "kink_miter",
                        "bodies": [short_name(argn[a_]), short_name(argn[b_])],
                        "volume_delta": dva,
                        "volume_deltas": {short_name(argn[a_]): dva, short_name(argn[b_]): dvb},
                        "max_move": None,
                        "locator": info["locator"],
                        "why": (
                            f"kink overlap {expect[(a_, b_)]:.3e} m3 divided at the mitre plane (outer line to inner "
                            f"line): the ends lean {info['tilts'][0]:.1f} and {info['tilts'][1]:.1f} deg"
                        ),
                    }
                )
                continue
        try:
            cut_ = bk.boolean(BoolOpEnum.DIFFERENCE, new_shp[l_], shp[w])
            rem_ = v0_ - float(bk.volume(cut_))
            ex_ = expect[(a_, b_)]
            sl_ = 1e-9 + 2e-6 * v0_
            if not (bk.is_valid(cut_) and -sl_ <= rem_ <= 1.02 * ex_ + sl_):
                raise RuntimeError(f"cut removed {rem_:.3e} m3, the overlap is {ex_:.3e} (valid {bk.is_valid(cut_)})")
            ovcut.append(
                {
                    "kind": "overlap_cut",
                    "bodies": [short_name(argn[l_]), short_name(argn[w])],
                    "volume_delta": float(bk.volume(cut_)) - v0_,
                    "max_move": None,
                    "locator": list(map(float, bk.center_of_mass(shp[w]))),
                    "why": f"design overlap {rem_:.3e} m3: {short_name(argn[l_])} cut by {short_name(argn[w])}",
                }
            )
            new_shp[l_] = cut_
        except Exception as exc:  # noqa: BLE001
            done_ = False
            if expect[(a_, b_)] < 1e-9 and new_shp[w] is not None:
                try:
                    v0w = float(bk.volume(new_shp[w]))
                    cut_ = bk.boolean(BoolOpEnum.DIFFERENCE, new_shp[w], shp[l_])
                    rem_ = v0w - float(bk.volume(cut_))
                    if bk.is_valid(cut_) and abs(rem_) <= 1.02 * expect[(a_, b_)] + 1e-9 + 2e-6 * v0w:
                        ovcut.append(
                            {
                                "kind": "overlap_cut",
                                "bodies": [short_name(argn[w]), short_name(argn[l_])],
                                "volume_delta": -rem_,
                                "max_move": None,
                                "locator": list(map(float, bk.center_of_mass(shp[l_]))),
                                "why": (
                                    f"contact sliver {expect[(a_, b_)]:.3e} m3: {short_name(argn[w])} cut by "
                                    f"{short_name(argn[l_])} (the cut of {short_name(argn[l_])} failed: {str(exc)[:60]})"
                                ),
                            }
                        )
                        new_shp[w] = cut_
                        done_ = True
                except Exception:  # noqa: BLE001
                    pass
            if not done_:
                ovcut.append(
                    {
                        "kind": "overlap_cut",
                        "status": "failed",
                        "bodies": [short_name(argn[l_]), short_name(argn[w])],
                        "why": str(exc)[:120],
                    }
                )
    for a_, b_, (p0_, m_), flips_ in miters:  # (a plate's end beyond its mitre plane where no partner lies)
        for i_, o_, far_ in ((a_, b_, "b"), (b_, a_, "a")):
            try:
                moved = _miter_end(kernel, new_shp, i_, p0_, m_, flips_[far_], meta[argn[o_]])
            except Exception:  # noqa: BLE001 - the end stays as it is
                moved = []
            for j_, vol_ in moved:
                ovcut.append(
                    {
                        "kind": "kink_miter",
                        "bodies": [short_name(argn[i_]), short_name(argn[j_])],
                        "volume_delta": -vol_,
                        "volume_deltas": {short_name(argn[i_]): -vol_, short_name(argn[j_]): vol_},
                        "max_move": None,
                        "locator": [float(x) for x in p0_],
                        "why": (
                            f"end of {short_name(argn[i_])} beyond its mitre plane with {short_name(argn[o_])} "
                            f"({vol_ * 1e6:.4f} cm3) given to {short_name(argn[j_])}: the end is one plane"
                        ),
                    }
                )
    out_shp, out_argn = [], []
    for s_, n_ in zip(new_shp, new_argn):
        sols = bk.solids(s_) or ([s_] if bk.shape_type(s_) == "solid" else [])
        for so in sols:
            if float(bk.volume(so)) > 1e-12:
                out_shp.append(so)
                out_argn.append(n_)
    return out_shp, out_argn, True


def drop_degenerate_cells(
    kernel: Kernel,
    cells: list,
    per_arg: list[list[int]],
    argn: list[str],
    state: ReconstructState | None,
    ovcut: list[dict],
) -> tuple[list, list[list[int]]]:
    """Drop zero-volume lens cells (<= 4 faces, |volume| < 1e-15) produced by the fuse."""
    bk = kernel.backend
    dead: dict[int, str | None] = {}
    for i, n in enumerate(argn):
        for j in per_arg[i]:
            if j not in dead and abs(float(bk.volume(cells[j]))) < 1e-15 and len(bk.faces(cells[j])) <= 4:
                if state is not None and state.is_vetoed("degenerate_cell_removed", n):
                    ovcut.append(
                        {
                            "kind": "degenerate_cell_removed",
                            "status": "vetoed",
                            "bodies": [short_name(n)],
                            "max_move": 0.0,
                            "volume_delta": 0.0,
                            "locator": list(map(float, bk.center_of_mass(cells[j]))),
                            "why": "vetoed by the user (not applied): zero-volume cell of the fuse",
                        }
                    )
                    dead[j] = None
                else:
                    dead[j] = n
    dead_clean = {j: n for j, n in dead.items() if n is not None}
    if not dead_clean:
        return cells, per_arg
    for j, n in dead_clean.items():
        ovcut.append(
            {
                "kind": "degenerate_cell_removed",
                "bodies": [short_name(n)],
                "max_move": 0.0,
                "volume_delta": 0.0,
                "locator": list(map(float, bk.center_of_mass(cells[j]))),
                "why": f"zero-volume cell of the fuse ({bk.volume(cells[j]):.1e} m3, {len(bk.faces(cells[j]))} faces) dropped from the part",
            }
        )
    remap: dict[int, int] = {}
    keep_ = []
    for j, c in enumerate(cells):
        if j not in dead_clean:
            remap[j] = len(keep_)
            keep_.append(c)
    new_per_arg = [[remap[j] for j in im if j in remap] for im in per_arg]
    return keep_, new_per_arg
