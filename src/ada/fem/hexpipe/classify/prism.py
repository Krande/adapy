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
            )
        except Exception as exc:  # the exact verdict stands
            tp = None
            pr.reason = (pr.reason + "; topo: analysis failed: " + str(exc)[:60])[:160]
        if tp is not None and tp.ok:
            pr = tp.prism
            pr.topo, pr.ok, pr.reason = True, True, ""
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
    0 = all). A refused cell with hundreds of faces has dozens of distinct normals."""
    dirs = [np.asarray(g, float) for g in given if g is not None]
    planar = [(topo.face_area(f), f) for f in topo.faces_of(vol) if topo.faces[f].planar]
    for _, f in sorted(planar, reverse=True):
        nn = topo.faces[f].normal if topo.faces[f].normal is not None else topo.faces[f].samples()[0]
        dirs.append(np.asarray(nn, float))
    uniq = []
    for d in dirs:
        d = d / np.linalg.norm(d)
        if not any(abs(d @ u) > 0.9999 for u in uniq):
            uniq.append(d)
    g_ = len([g for g in given if g is not None])
    if face_dirs > 0:
        uniq = uniq[: max(1, min(len(uniq), g_)) + face_dirs] if g_ else uniq[:face_dirs]
    return uniq


def best_prism(
    topo: CellTopology,
    vol: int,
    given=(),
    angle_tol_deg: float = 1.0,
    max_shear_deg: float = 60.0,
    face_dirs: int = 3,
    **kw,
) -> Prism:
    """The first direction whose prism test passes, else the first that was at least a prism."""
    first = None
    for d in candidate_dirs(topo, vol, given, face_dirs):
        pr = analyse(topo, vol, d, angle_tol_deg, max_shear_deg, **kw)
        if pr.caps_match:
            return pr
        if first is None or (pr.ok and not first.ok):
            first = pr
    return first or Prism(vol, np.zeros(3), ok=False, reason="no candidate direction")
