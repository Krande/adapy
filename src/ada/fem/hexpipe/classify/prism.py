"""The geometric prism test: a cell as a (possibly sheared) extrusion along a direction d.

A cell can be hex-swept along d when its faces are *sides* (every normal sample perpendicular to d)
or planar *ends*, and every bottom end face maps onto a top end face by sliding along d (a
translation for a plain plate, a shear where the top is a taper or bevel: a "sheared sweep").
When that exact test fails, :func:`analyse` falls back to the topological sweep test
(:func:`.topo_sweep.local_check`).

Works on a :class:`.topology.CellTopology`; no kernel calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .topology import CellTopology


def shear_map(d, nb, cb, nt, ct) -> np.ndarray:
    """4x4 affine that slides a point of the plane nb.x = cb along d onto the plane nt.x = ct. It is
    a shear (determinant 1), so it can be inverted and chained."""
    d, nb, nt = (np.asarray(x, float) for x in (d, nb, nt))
    a = nb / (nb @ d) - nt / (nt @ d)
    m = np.eye(4)
    m[:3, :3] += np.outer(d, a)
    m[:3, 3] = d * (ct / (nt @ d) - cb / (nb @ d))
    return m


def apply(m: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return pts @ m[:3, :3].T + m[:3, 3]


@dataclass
class Prism:
    """A cell seen as a (possibly sheared) prism along ``d``."""

    vol: int
    d: np.ndarray
    bottom: list = field(default_factory=list)
    top: list = field(default_factory=list)
    sides: list = field(default_factory=list)
    planes: dict = field(default_factory=dict)  # end face -> (n, c), n pointing out of the cell
    matched: dict = field(default_factory=dict)  # bottom face -> top face
    maps: dict = field(default_factory=dict)  # bottom face -> 4x4 map onto its top
    extent: float = 0.0  # largest length along d
    ok: bool = True
    reason: str = ""
    bad: list = field(default_factory=list)
    topo: bool = False  # accepted by the topological sweep test, not as an exact extrusion
    partial_count: int = 0  # number of stacked partial side faces (0 = clean full-height sides)

    @property
    def thickness(self) -> float:
        return self.extent

    @property
    def caps_match(self) -> bool:
        if self.topo:
            return self.ok
        return self.ok and bool(self.bottom) and len(self.matched) == len(self.bottom) == len(self.top)

    @property
    def sheared(self) -> bool:
        return any(not np.allclose(m[:3, :3], np.eye(3), atol=1e-9) for m in self.maps.values())


def _same_points(a: np.ndarray, b: np.ndarray, tol: float) -> bool:
    if len(a) != len(b):
        return False
    return all(np.min(np.linalg.norm(b - p, axis=1)) <= tol for p in a)


def analyse(
    topo: CellTopology,
    vol: int,
    d,
    angle_tol_deg: float = 1.0,
    max_shear_deg: float = 60.0,
    rel_tol: float = 1e-6,
    collapsed=None,
    match: bool = True,
    side_tilt_deg: float | None = None,
    topo_fallback: bool = True,
    fallback_vt: float = 1e-3,
    max_source_faces: int = 8,
    rule=None,
    many_to_one_cap: int = 0,
) -> Prism:
    """``collapsed``: faces to ignore (virtual topology); ``match=False``: roles only, no cap matching.
    With ``topo_fallback`` a cell that fails the exact (extrusion) test gets the topological sweep test
    (caps equivalent after virtual topology, side faces mappable) on its own vertices, merge distance
    ``fallback_vt``."""
    pr = _analyse(
        topo,
        vol,
        d,
        angle_tol_deg if side_tilt_deg is None else side_tilt_deg,
        max_shear_deg,
        rel_tol,
        collapsed or frozenset(),
        match,
    )
    if match and collapsed is None and not pr.caps_match and topo_fallback:
        from .topo_sweep import local_check

        try:
            tp = local_check(
                topo,
                vol,
                d,
                angle_tol_deg,
                max_shear_deg,
                vt_tol=fallback_vt,
                max_source_faces=max_source_faces,
                rule=rule,
                many_to_one_cap=many_to_one_cap,
            )
        except Exception as exc:  # the exact verdict stands
            tp = None
            pr.reason = (pr.reason + "; topo: analysis failed: " + str(exc)[:60])[:160]
        if tp is not None and tp.ok:
            pr = tp.prism
            pr.topo, pr.ok, pr.reason = True, True, ""
            pr.partial_count = len(tp.partial)
        elif tp is not None and tp.reason:
            pr.reason = (pr.reason + "; topo: " + tp.reason)[:160]
    return pr


def _analyse(topo, vol, d, angle_tol_deg, max_shear_deg, rel_tol, collapsed, match) -> Prism:
    d = np.asarray(d, float)
    d = d / np.linalg.norm(d)
    sin_tol = np.sin(np.radians(angle_tol_deg))
    cos_shear = np.cos(np.radians(max_shear_deg))
    bb = topo.bbox(vol)
    size = float(np.linalg.norm(bb[3:] - bb[:3]))
    tol = max(rel_tol * size, 1e-7)
    pr = Prism(vol, d)
    centre = topo.centre(vol)
    probes = topo.cells[vol].probes
    for f in topo.faces_of(vol):
        if f in collapsed:
            continue
        face = topo.faces[f]
        nn = face.samples()
        if not len(nn):  # (no normal known: neither side nor end)
            pr.bad.append(f)
            continue
        dots = np.abs(nn @ d)
        if dots.max() <= sin_tol:
            pr.sides.append(f)
        elif (face.planar or np.ptp(nn @ nn[0]) < 1e-9) and dots.min() >= cos_shear:  # a flat face of any kind
            # an end face: below or above the cell's centre along d
            n = nn[0] / np.linalg.norm(nn[0])
            fv = topo.face_vertices(f)
            cf = topo.face_centroid(f)
            p = fv[0] if len(fv) else cf
            ins_plus, ins_minus = probes.get(f, (False, False))
            if ins_plus != ins_minus:  # the probe through the face's centre decides
                if ins_plus:
                    n = -n
                below = n @ d < 0
            else:  # centre of mass off the face (a ring, an L) or no probe: its side of the cell
                below = (cf - centre) @ d < 0
                if (n @ d > 0) == below:
                    n = -n
            pr.planes[f] = (n, float(n @ p))
            (pr.bottom if below else pr.top).append(f)
        else:
            pr.bad.append(f)
    if pr.bad:
        pr.ok, pr.reason = False, f"{len(pr.bad)} face(s) neither end nor side along d (curved end or steep bevel)"
        return pr
    if not pr.bottom or not pr.top:
        pr.ok, pr.reason = False, "no end faces along d"
        return pr
    verts = {f: topo.face_vertices(f) for f in pr.bottom + pr.top}
    sb = min(float((verts[f] @ d).min()) for f in pr.bottom if len(verts[f]))
    st = max(float((verts[f] @ d).max()) for f in pr.top if len(verts[f]))
    pr.extent = st - sb
    if not match:
        return pr
    for b in pr.bottom:
        nb, cb = pr.planes[b]
        for t in pr.top:
            if t in pr.matched.values():
                continue
            nt, ct = pr.planes[t]
            m = shear_map(d, nb, cb, nt, ct)
            if _same_points(apply(m, verts[b]), verts[t], tol * 10):
                pr.matched[b], pr.maps[b] = t, m
                break
    if not pr.caps_match:
        pr.reason = "end faces differ top to bottom"
    return pr


def candidate_dirs(topo: CellTopology, vol: int, given=(), face_dirs: int = 3) -> list[np.ndarray]:
    """The directions to try: ``given`` (the cell's, then its sources' sweep directions) first, then
    the normals of the cell's largest planar faces (``face_dirs`` of them after the given ones;
    0 = all), plus any extrusion/cylinder axis inferred from curved side-face normals (smallest
    singular vector when the normal samples lie in one plane) and intersections of the largest
    planar faces (handles beveled cylinders/prisms whose caps tilt off the true sweep axis)."""
    dirs = [np.asarray(g, float) for g in given if g is not None]
    fids = list(topo.faces_of(vol))
    planar = sorted(
        ((topo.face_area(f), f) for f in fids if topo.faces[f].planar),
        reverse=True,
    )
    for _, f in planar:
        nn = topo.faces[f].normal if topo.faces[f].normal is not None else topo.faces[f].samples()[0]
        dirs.append(np.asarray(nn, float))
    # Inferred axis of curved (e.g. cylindrical/extruded) faces: all normals of a prism/cylinder
    # side are perpendicular to the sweep axis, so the smallest singular vector of stacked curved
    # normal samples recovers the exact sweep axis even when the end caps are beveled.
    curved_ns = [
        topo.faces[f].samples() for f in fids if not topo.faces[f].planar and len(topo.faces[f].samples()) >= 2
    ]
    inferred = []
    if curved_ns:
        M = np.vstack(curved_ns)
        if len(M) >= 3:
            _u, s, vt = np.linalg.svd(M, full_matrices=False)
            if s[0] > 1e-6 and s[-1] < 0.05 * s[0]:
                inferred.append(vt[-1])
    # Also cross-products of the top 3 largest non-parallel planar faces (recover the edge/prism
    # axis of a beveled prism whose largest faces are its sides).
    top_pns = []
    for _, f in planar[:6]:
        nn = topo.faces[f].normal if topo.faces[f].normal is not None else topo.faces[f].samples()[0]
        v = np.asarray(nn, float)
        ln = float(np.linalg.norm(v))
        if ln > 1e-9:
            v = v / ln
            if not any(abs(float(v @ w)) > 0.999 for w in top_pns):
                top_pns.append(v)
        if len(top_pns) >= 3:
            break
    for i in range(len(top_pns)):
        for j in range(i + 1, len(top_pns)):
            cr = np.cross(top_pns[i], top_pns[j])
            cn = float(np.linalg.norm(cr))
            if cn > 0.05:
                inferred.append(cr / cn)
    uniq = []
    for d in dirs:
        ln = float(np.linalg.norm(d))
        if ln <= 1e-12:
            continue
        d = d / ln
        if not any(abs(d @ u) > 0.9999 for u in uniq):
            uniq.append(d)
    g_ = len([g for g in given if g is not None])
    if face_dirs > 0:
        uniq = uniq[: max(1, min(len(uniq), g_)) + face_dirs] if g_ else uniq[:face_dirs]
    for d in inferred:
        ln = float(np.linalg.norm(d))
        if ln <= 1e-12:
            continue
        d = d / ln
        if not any(abs(d @ u) > 0.9999 for u in uniq):
            uniq.append(d)
    return uniq


def _max_side_tilt(topo: CellTopology, pr: Prism) -> float:
    """Largest ``|n · d|`` over all normal samples of ``pr.sides`` (0 for exact zero-tilt sides)."""
    d = np.asarray(pr.d, float)
    dn = float(np.linalg.norm(d))
    if dn <= 1e-12 or not pr.sides:
        return 0.0
    d = d / dn
    worst = 0.0
    for f in pr.sides:
        nn = topo.faces[f].samples()
        if len(nn):
            worst = max(worst, float(np.max(np.abs(nn @ d))))
    return worst


def best_prism(
    topo: CellTopology,
    vol: int,
    given=(),
    angle_tol_deg: float = 1.0,
    max_shear_deg: float = 60.0,
    face_dirs: int = 3,
    **kw,
) -> Prism:
    """The best sweep direction among :func:`candidate_dirs`: prefers ``caps_match`` with the
    smallest side-face tilt (so a beveled cylinder/prism picks its true zero-tilt extrusion axis
    over a tilted end-cap normal), breaking ties by exact prism (``not pr.topo``) and candidate
    order; otherwise the first direction that was at least a prism."""
    first = None
    best = None
    best_key = None
    for idx, d in enumerate(candidate_dirs(topo, vol, given, face_dirs)):
        pr = analyse(topo, vol, d, angle_tol_deg, max_shear_deg, **kw)
        if pr.caps_match:
            tilt = _max_side_tilt(topo, pr)
            # Short-circuit on an exact zero-tilt non-topo prism (the common plate case).
            if not pr.topo and tilt <= 1e-6 and pr.partial_count == 0:
                return pr
            key = (round(tilt, 4), 1 if pr.partial_count else 0, 1 if pr.topo else 0, idx)
            if best_key is None or key < best_key:
                best = pr
                best_key = key
        if first is None or (pr.ok and not first.ok):
            first = pr
    return best or first or Prism(vol, np.zeros(3), ok=False, reason="no candidate direction")
