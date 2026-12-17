"""Apply a cut to a :class:`ada.cad.PartitionState`: the section, the checked split, the record.

Every change a partition step makes (a cut, a refusal) is recorded with a stable algorithm id in
the field :data:`ALGORITHM_FIELD`, so a trace can say which rule made it.
"""

from __future__ import annotations

import numpy as np

#: The record field that names the algorithm behind a change (stable ids, see ``ALGORITHMS``).
ALGORITHM_FIELD = "algorithm"

#: Stable algorithm ids of the partition steps.
ALGORITHMS = {
    "cusp": "partition.sweep_loop.cusp",
    "arc": "partition.sweep_loop.arc_vertex",
    "cap": "partition.sweep_loop.cap_defect",
    "cap_plan": "partition.cap_plan",
    "side_face": "partition.mesher_loop.side_face",
    "cap_imprint": "partition.mesher_loop.cap_imprint",
    "cap_corner": "partition.mesher_loop.cap_corner",
    "cap_hole": "partition.mesher_loop.cap_hole",
    "solid_levels": "partition.solid_levels",
    "solid_radial": "partition.solid_radial",
    "plate_envelope": "partition.plate_envelope",
    "mirror": "partition.mirror",
    "refine": "partition.refine",  # + "." + the proposal's source (mesh_quality, mesh_side_face, ...)
    "extend_face": "partition.journal.extend_face",
    "user_plane": "partition.journal.plane",
    "refused": "partition.split.refused",
}

SLIVER_REL = 2e-3  # a section face with area below this x its box diagonal squared is a sliver
ANCHOR_TOL = 1e-6


def _is_sliver(kernel, face) -> bool:
    b = np.asarray(kernel.mass_props([face]).bboxes[0], float)
    d2 = float(np.sum((b[3:] - b[:3]) ** 2))
    return d2 > 0 and float(kernel.backend.area(face)) < SLIVER_REL * d2


def _on_loops(p, loops, n) -> bool:
    """Is ``p`` (on the plane) inside or within ANCHOR_TOL of the outer loop and outside the holes?"""
    u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    u /= np.linalg.norm(u)
    w = np.cross(n, u)

    def inside(loop):
        P = np.c_[(loop - p) @ u, (loop - p) @ w]
        Q = np.roll(P, -1, axis=0)
        seg = Q - P
        t = np.clip(-(P * seg).sum(1) / np.maximum((seg * seg).sum(1), 1e-300), 0, 1)
        dmin = float(np.min(np.linalg.norm(P + t[:, None] * seg, axis=1)))
        if dmin <= ANCHOR_TOL:
            return True, True
        cr = (P[:, 1] > 0) != (Q[:, 1] > 0)
        x = P[cr, 0] - P[cr, 1] * (Q[cr, 0] - P[cr, 0]) / (Q[cr, 1] - P[cr, 1])
        return bool(np.sum(x > 0) % 2), False

    if not loops:
        return False
    ins, on = inside(np.asarray(loops[0], float))
    if on:
        return True
    return ins and not any(inside(np.asarray(h, float))[0] for h in loops[1:])


def plane_section(kernel, shape, p0, n, anchor=None, st: dict | None = None, anchored: bool = False) -> list:
    """The faces of the plane (p0, n) clipped to ``shape``. When a face is a sliver (a wedge microns
    wide, which a section of the cell's own edge leaves) the slivers are dropped and only the pieces
    through ``anchor`` are kept. ``anchored``: keep only the pieces through ``anchor`` in any case
    (when one passes through it) - the local cut of the mesher loop and the mirror."""
    sec = kernel.section(shape, p0, n)
    nn = np.asarray(n, float) / np.linalg.norm(n)
    pairs = list(zip(sec.faces, sec.loops))
    if anchored and anchor is not None and len(pairs) > 1:
        on = [(f, lp) for f, lp in pairs if _on_loops(np.asarray(anchor, float), lp, nn)]
        pairs = on or pairs
    faces = [f for f, _ in pairs]
    if not any(_is_sliver(kernel, f) for f in faces):
        return faces
    if st is not None:
        st["sliver_sections"] = st.get("sliver_sections", 0) + 1
    keep = [(f, lp) for f, lp in pairs if not _is_sliver(kernel, f)]
    if anchor is None:
        return [f for f, _ in keep]
    on = [f for f, lp in keep if _on_loops(np.asarray(anchor, float), lp, nn)]
    return on if on else [f for f, _ in keep]


def rect_section(kernel, shape, a, b, v) -> list:
    """The part inside ``shape`` of the rectangle spanned by segment ``a``-``b`` and vector ``v``
    (a local cut tool: a cusp's tip, a refine proposal with an extent, a mirrored local cut)."""
    from ada.geom.booleans import BoolOpEnum

    bk = kernel.backend
    a, b, v = (np.asarray(x, float) for x in (a, b, v))
    try:
        rect = bk.polygon_face([tuple(a), tuple(b), tuple(b + v), tuple(a + v)])
        return list(bk.faces(bk.boolean(BoolOpEnum.INTERSECTION, rect, shape)))
    except Exception:  # noqa: BLE001 - no section: no cut
        return []


def section_points(kernel, faces) -> list:
    """A point on every section face (on the cut plane, inside the cell), before the split consumes
    the faces: the face's centroid, or a point inside it when the centroid falls off the face."""
    out = []
    for f in faces:
        try:
            out.append([float(x) for x in kernel.face_point(f)])
        except Exception:  # noqa: BLE001 - a face without a point is skipped
            pass
    return out


def find_cells(kernel, state, x, boxes: dict | None = None) -> list:
    """The ids of the cells of ``state`` that hold point ``x`` (inside or on the boundary)."""
    from ada.cad import POINT_OUT

    x = np.asarray(x, float)
    hit = []
    for c in state.ids():
        bb = boxes.get(c) if boxes is not None else None
        if bb is None:
            bb = np.asarray(kernel.mass_props([state.shape(c)]).bboxes[0], float)
            if boxes is not None:
                boxes[c] = bb
        if np.any(x < bb[:3] - 1e-6) or np.any(x > bb[3:] + 1e-6):
            continue
        if kernel.classify(state.shape(c), x[None], 1e-7)[0] != POINT_OUT:
            hit.append(c)
    return hit


def crossing(P, p0, n, eps: float):
    """(crosses, thinnest side) of the plane (p0, n) over sample points ``P``."""
    sd = (np.asarray(P) - p0) @ n if len(P) else np.zeros(1)
    return bool(sd.min() < -eps and sd.max() > eps), float(min(-sd.min(), sd.max()))


def split(state, cid: int, faces: list, st: dict, min_rel: float = 0.0, together: bool = False):
    """Split cell ``cid`` of ``state`` by section ``faces``. Returns (pieces, touched): pieces None
    when the tool misses the cell, [] when the split was refused (recorded); touched = the ids whose
    shapes changed (the cell, its neighbours, the pieces). ``together``: the faces divide the cell only
    together (a ring around a piece); such a tool goes through the reference split (the fragment of
    the cell, its neighbours and the tool), as a backend's own split takes one dividing face after
    the other."""
    if not faces:
        return None, set()
    nbs = state.neighbours(cid)
    r = None
    if together:
        from ada.cad.partition import GenericPartitionState

        if isinstance(state, GenericPartitionState):
            r = GenericPartitionState.split(state, cid, faces, False, min_rel)
    if r is None:
        r = state.split(cid, faces, False, min_rel)
    if r.status == "nosec":
        return None, set()
    if not r.ok:
        st["splits_refused"] = st.get("splits_refused", 0) + 1
        rec = {"why": f"{r.status}: {r.why}"[:160], ALGORITHM_FIELD: ALGORITHMS["refused"], "cell": int(cid)}
        st["last_refusal"] = rec["why"]
        if len(st.setdefault("refusals", [])) < 12:
            st["refusals"].append(rec)
        return [], set()
    if r.volume_err > 0:
        st.setdefault("volume_err", []).append(round(float(r.volume_err), 12))
    if len(r.pieces) < 2:
        st["splits_no_effect"] = st.get("splits_no_effect", 0) + 1
    return list(r.pieces), {cid, *nbs, *r.pieces}


def cut_record(
    st: dict, kind: str, body: str, point, normal, applied_to, clipped: bool, algorithm: str, pieces, **extra
):
    """One applied cut, at full precision (the partition's cut list, replayable). ``extra``: the
    cut's ``points`` (3-point plane), ``section_points`` (a point on each section piece, where a
    mirror twin finds its cells), ``rect`` (a local rectangle tool: start, end, extrusion), ``why``."""
    p = [float(x) for x in point]
    nn = np.asarray(normal, float)
    nn = (nn / np.linalg.norm(nn)).tolist() if np.linalg.norm(nn) > 0 else None
    rec = {
        "id": len(st.get("cuts", [])),
        "plate": body,
        "kind": kind,
        "plane": {"point": p, "normal": nn},
        "applied_to": [float(x) for x in applied_to],
        "section_clipped": bool(clipped),
        "pieces": len(pieces),
        ALGORITHM_FIELD: algorithm,
    }
    for k, v in extra.items():
        if v is not None:
            rec[k] = np.asarray(v, float).tolist() if k in ("points", "section_points", "rect") else v
    st.setdefault("cuts", []).append(rec)
    return rec
