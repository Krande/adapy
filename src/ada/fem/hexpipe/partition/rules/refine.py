"""The mesher's cut proposals for the cells it refused in the last mesh, applied in priority order.

A proposal (``refine_cuts`` of the mesher) has a ``locator`` inside the cell, a plane ``point`` +
``normal`` containing the sweep direction, a ``priority``, a ``source`` (mesh_quality,
mesh_side_face, mesh_caps, mesh_seed, mesh_other) and an optional ``extent`` (half length of a
local cut along the plane). Once a cell is cut, a later proposal for it goes to the pieces its
plane still crosses. Limits: ``RefineConfig.min_size`` on both sides, ``min_vol`` per cell.
Stats: ``st["refine"]``.
"""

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


def apply_refine_cuts(kernel, state, body: str, cuts: list, st: dict, d=None, cfg=None) -> None:
    """See the module docstring. ``d``: the body's sweep direction (for local cuts) or None;
    ``cfg``: a :class:`~ada.fem.hexpipe.config.RefineConfig` or None."""
    from ...config import RefineConfig

    rc = cfg or RefineConfig()
    min_t, min_v, pad = float(rc.min_size), float(rc.min_vol), float(rc.extent_pad)
    boxes: dict = {}
    rr = {"asked": len(cuts), "cuts": 0, "already": 0, "no_cell": 0, "refused": 0, "small": 0, "by_source": {}}
    groups: dict = {}  # locator -> cells it resolved to (the pieces replace a cut cell)
    cut_ok: dict = {}  # locator -> True once a primary cut succeeded on that cell
    for rec in sorted(cuts, key=lambda r: (bool(r.get("fallback")), r.get("priority", 0))):
        p0, n = np.asarray(rec["point"], float), np.asarray(rec["normal"], float)
        n = n / np.linalg.norm(n)
        key = tuple(round(float(x), 5) for x in rec["locator"])
        if rec.get("fallback") and cut_ok.get(key):
            continue
        if key not in groups:
            groups[key] = find_cells(kernel, state, rec["locator"], boxes)
        cells = [c for c in groups[key] if c in state.ids()]
        if not cells:
            rr["no_cell"] += 1
            continue
        done = hit = False
        for cell in cells:
            if state.volume(cell) < min_v:
                rr["small"] += 1
                continue
            shape = state.shape(cell)
            P = CellGeom(kernel, shape).samples()
            if not len(P):
                continue
            sd = (P - p0) @ n
            if min(-sd.min(), sd.max()) < min_t:
                continue
            hit = True
            rect = None
            if rec.get("extent") and d is not None:
                dd = np.asarray(d, float)
                tdir = np.cross(dd, n)
                tdir /= np.linalg.norm(tdir)
                bb = np.asarray(kernel.mass_props([shape]).bboxes[0], float)
                L = float(np.linalg.norm(bb[3:] - bb[:3])) + 1e-3
                ext = float(rec["extent"]) + pad  # the cut must reach the cell's boundary on both ends
                a, b = p0 - ext * tdir - L * dd, p0 + ext * tdir - L * dd
                rect = [a.tolist(), b.tolist(), (2.0 * L * dd).tolist()]
                sec = rect_section(kernel, shape, *rect)
            else:
                sec = plane_section(kernel, shape, p0, n, None, st)
            if not sec:
                continue
            at_ = kernel.inside_point(shape)
            sps_ = section_points(kernel, sec)
            pieces, _ = split(state, cell, sec, st, 0.0)
            boxes.clear()
            if pieces and len(pieces) >= 2:
                u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
                u /= np.linalg.norm(u)
                src = rec.get("source") or "mesh_other"
                cut_record(
                    st,
                    "plane3",
                    body,
                    p0,
                    n,
                    at_,
                    True,
                    f"{ALGORITHMS['refine']}.{src}",
                    pieces,
                    points=[p0, p0 + u, p0 + np.cross(n, u)],
                    section_points=sps_,
                    rect=rect,
                    why=f"mesher refusal: {str(rec.get('why'))[:80]}",
                )
                rr["cuts"] += 1
                rr["by_source"][src] = rr["by_source"].get(src, 0) + 1
                groups[key] = [c for c in groups[key] if c != cell] + list(pieces)
                if not rec.get("fallback"):
                    cut_ok[key] = True
                done = True
            else:
                rr["refused"] += 1
                rr.setdefault("why", []).append(str(st.pop("last_refusal", "?"))[:160])
        if not done and not hit:
            rr["already"] += 1
    st["refine"] = rr
