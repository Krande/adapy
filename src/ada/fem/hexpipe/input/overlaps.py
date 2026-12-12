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
