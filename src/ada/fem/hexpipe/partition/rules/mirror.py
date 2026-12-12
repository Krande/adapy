"""Mirror twins: bodies that are mirror images of each other take each other's cuts, mirrored, so
both end with the same partition and the mesh is symmetric. Axis-aligned mirror planes only."""

from __future__ import annotations

import numpy as np

from ..features import CellGeom
from ..split import (
    ALGORITHMS,
    cut_record,
    find_cells,
    plane_section,
    rect_section,
    section_points,
    split,
)


def find_mirror_pairs(verts: dict, vols: dict, tol: float = 5e-4, near: float = 0.9, feature: float = 0.05) -> list:
    """Bodies that are mirror images of each other about an axis-aligned plane.

    ``verts``: {body: (n, 3) vertex positions}, ``vols``: {body: volume}. A pair is accepted when the
    volumes agree (1e-3 relative) and at least ``near`` of the vertices of each, mirrored, have a
    vertex of the other within ``tol``, none further off than ``feature``. Each body is in at most
    one pair (the best fit). [{a, b, axis, c, max_dev, matched_fraction, exact}]."""

    def far(A, B):  # largest distance from a point of A to its nearest point of B
        return np.array([float(np.sqrt(((B - a_) ** 2).sum(1).min())) for a_ in A])

    names = sorted(s for s in verts if len(verts[s]) >= 4)
    box = {s: (verts[s].min(0), verts[s].max(0)) for s in names}
    found = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if abs(vols[a] - vols[b]) > 1e-3 * max(vols[a], vols[b]) or abs(len(verts[a]) - len(verts[b])) > 0.1 * len(
                verts[a]
            ):
                continue
            (la, ha), (lb, hb) = box[a], box[b]
            if np.abs((ha - la) - (hb - lb)).max() > 2 * tol:
                continue
            for ax in range(3):
                oth = [k for k in range(3) if k != ax]
                if np.abs(la[oth] - lb[oth]).max() > 2 * tol or np.abs(ha[oth] - hb[oth]).max() > 2 * tol:
                    continue
                c = 0.25 * (la[ax] + ha[ax] + lb[ax] + hb[ax])
                if abs((la[ax] + hb[ax]) - (ha[ax] + lb[ax])) > 4 * tol:
                    continue
                if abs(0.5 * (la[ax] + ha[ax]) - c) < tol:
                    continue  # the same place: a duplicate or a self-symmetric pair, not a twin
                M = verts[a].copy()
                M[:, ax] = 2 * c - M[:, ax]
                d1, d2 = far(M, verts[b]), far(verts[b], M)
                fr = min(float((d1 <= tol).mean()), float((d2 <= tol).mean()))
                if fr >= near and max(d1.max(), d2.max()) <= feature:
                    found.append(
                        {
                            "a": a,
                            "b": b,
                            "axis": ax,
                            "c": float(c),
                            "max_dev": float(max(d1.max(), d2.max())),
                            "matched_fraction": round(fr, 4),
                            "exact": bool(fr == 1.0),
                        }
                    )
    found.sort(key=lambda x: (-x["matched_fraction"], x["max_dev"]))
    used, out = set(), []
    for f in found:
        if f["a"] in used or f["b"] in used:
            continue
        used.update((f["a"], f["b"]))
        out.append(f)
    return out


def mirror_cut(rec: dict, axis: int, c: float, to_body: str) -> dict:
    """The cut record ``rec`` mirrored about the plane x[axis] = c, for the twin ``to_body``."""
    from ..split import ALGORITHM_FIELD

    def mp(p):
        p = [float(x) for x in p]
        p[axis] = 2 * c - p[axis]
        return p

    def mv(v):
        v = [float(x) for x in v]
        v[axis] = -v[axis]
        return v

    out = {
        "mirror_of": {
            "plate": rec.get("plate"),
            "id": rec.get("id"),
            "source": rec.get(ALGORITHM_FIELD) or rec.get("source"),
        },
        "to": to_body,
        "kind": rec.get("kind"),
        "method": rec.get("method"),
    }
    for k in ("points", "section_points"):
        if rec.get(k):
            out[k] = [mp(p) for p in rec[k]]
    for k in ("applied_to", "section_point", "point"):
        if rec.get(k) is not None:
            out[k] = mp(rec[k])
    if rec.get("normal") is not None:
        out["normal"] = mv(rec["normal"])
    pl = rec.get("plane") or {}
    if pl.get("point") is not None and pl.get("normal") is not None:
        out["plane"] = {"point": mp(pl["point"]), "normal": mv(pl["normal"])}
    if rec.get("rect"):  # a local rectangle tool: start, end, extrusion vector
        a, b, v = rec["rect"]
        out["rect"] = [mp(a), mp(b), mv(v)]
    return out


def apply_mirror_cuts(kernel, state, body: str, cuts: list, st: dict, cfg=None) -> None:
    """The twin's cuts (already mirrored, see :func:`mirror_cut`), in their order: every cell that
    holds one of the cut's section points is cut by the same plane (the section piece through that
    point) or the same local rectangle. A plane the cell already ends on (within ``sweep_min``) is
    skipped. Stats: ``st["mirror"]``."""
    from ...config import PartitionConfig

    pc = cfg or PartitionConfig()
    min_t = float(pc.sweep_min)
    boxes: dict = {}
    mm = {"asked": len(cuts), "cuts": 0, "already": 0, "no_cell": 0, "refused": 0}
    for rec in cuts:
        pl = rec.get("plane") or {}
        if pl.get("point") is None or pl.get("normal") is None:
            continue
        p0, n = np.asarray(pl["point"], float), np.asarray(pl["normal"], float)
        n = n / np.linalg.norm(n)
        pts = list(rec.get("section_points") or []) or [
            x for x in (rec.get("section_point"), rec.get("applied_to")) if x is not None
        ]
        done_any = hit_any = False
        for sp in pts:
            for cell in find_cells(kernel, state, sp, boxes):
                if cell not in state.ids():
                    continue
                hit_any = True
                shape = state.shape(cell)
                P = CellGeom(kernel, shape).samples()
                if not len(P):
                    continue
                sd = (P - p0) @ n
                if min(-sd.min(), sd.max()) < min_t:
                    continue
                if rec.get("rect"):
                    sec = rect_section(kernel, shape, *rec["rect"])
                else:
                    sec = plane_section(kernel, shape, p0, n, np.asarray(sp, float), st, anchored=True)
                if not sec:
                    continue
                at_ = kernel.inside_point(shape)
                sps_ = section_points(kernel, sec)
                pieces, _ = split(state, cell, sec, st, 0.0)
                boxes.clear()
                if pieces and len(pieces) >= 2:
                    P3 = rec.get("points") or [p0, p0 + np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))]), p0]
                    r = cut_record(
                        st,
                        rec.get("kind") or "plane3",
                        body,
                        p0,
                        n,
                        at_,
                        True,
                        ALGORITHMS["mirror"],
                        pieces,
                        points=P3,
                        section_points=sps_,
                        rect=rec.get("rect"),
                    )
                    r["mirror_of"] = rec.get("mirror_of")
                    mm["cuts"] += 1
                    done_any = True
                else:
                    mm["refused"] += 1
        if not done_any:
            mm["already" if hit_any else "no_cell"] += 1
    st["mirror"] = mm
