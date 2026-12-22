"""Coplanar snap: planar faces that are almost coplanar are made exactly coplanar.

Bodies modelled apart often carry faces that should share one plane but differ by a fraction of a
milliradian or a few hundredths of a millimetre (a contact pair, a flush row of plates). The fuse
and the imprint then see slivers and mismatched interfaces. This adjustment:

1. **clusters** the planar faces of all bodies: two faces join when their planes are within
   ``coplanar_angle`` (either orientation, so the two faces of a contact pair join) and every vertex
   of each lies within ``coplanar_offset`` of the other's plane (over the face, not only at the
   centroid). Each cluster is then pruned against its own fitted plane, so a chain of small steps
   (a faceted knuckle) does not collapse into one plane. A cluster whose faces lie further than
   ``coplanar_max_move`` from its plane is flagged and left alone;
2. **fits** one plane per cluster: the area-weighted mean normal (orientations aligned) through the
   area-weighted mean of the face centroids;
3. **moves** each vertex of a snapped face onto the plane along the faces that meet at it: the move
   is the smallest one that puts the vertex on the cluster's plane and keeps it on the plane of every
   other face there, so those faces keep their planes exactly. A snapped face is withdrawn (and the
   reason recorded) where that is not possible (more independent faces than the vertex can satisfy),
   where a curved face or a curved edge meets the moving vertex, where a vertex would move more than
   ``coplanar_max_move``, or where its contact partner in another body is withdrawn;
4. **rebuilds** each body (a trial: the input shapes are never modified). Where the backend has
   ``CadBackend.replace_face_plane`` (a kernel face move that re-intersects every neighbour, curved
   ones too), each snapped face is moved with it, and the vertex refusals a kernel move resolves
   (``curved_neighbour``, ``inconsistent_planes``) do not apply; a body the kernel cannot move falls
   back to the vertex path. Elsewhere the vertices move as in 3 and ``CadBackend.rebuild_planar_solid``
   rebuilds the planar faces through them. Every path runs the **validity gate**: kernel validity, one closed shell, no inverted,
   zero-area or self-intersecting face, no degenerate edge, the face count kept, the volume change
   within ``coplanar_volume_rtol`` and within what the moved faces can sweep, and every contact with a
   neighbour kept (face contacts analytically, other contacts by distance) with no vertex moved into
   a neighbour, and no vertex of a face contact moved apart from its partner vertex in the
   other body. A body that fails is reverted as a whole and the refusal recorded.

Every snap, refusal and flag is an :class:`~ada.fem.hexpipe.models.Adjustment` with a stable id in
:data:`ALGORITHMS` (a refusal's id is ``adjust.coplanar_snap.refused.<reason>``, a reason of
:data:`REFUSALS`); they are trace groups of :mod:`ada.comms.rest.partition_trace`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ada.cad import POINT_IN
from ada.cad.partition import polygon_newell

from ..config import AdjustConfig, HexPipeConfig
from ..geom.facade import Kernel
from ..models import Adjustment, AdjustmentStatus

ALGORITHM_FIELD = "algorithm"

#: Stable algorithm ids (a refusal's id is ``refused.<reason>``).
ALGORITHMS = {
    "applied": "adjust.coplanar_snap.applied",
    "refused": "adjust.coplanar_snap.refused",
    "flagged": "adjust.coplanar_snap.flagged",
}

#: Why a face (or a whole body) is not snapped.
REFUSALS = {
    # a face withdrawn
    "curved_neighbour": "a curved face or edge meets a vertex that would move",
    "inconsistent_planes": "a vertex cannot reach the plane and keep every other face there planar",
    "move_limit": "a vertex would move further than coplanar_max_move",
    "coplanar_neighbour": "an almost coplanar face next to it is not snapped (it keeps its own plane)",
    "contact_partner": "its contact partner in another body is not snapped",
    "same_body_opposite": "faces of one body on both sides of the plane (the body would collapse)",
    # a body reverted
    "degenerate_edge": "an edge would shrink to nothing",
    "inverted_face": "a face would turn over",
    "zero_area_face": "a face would lose its area",
    "self_intersection": "a face's boundary would cross itself",
    "rebuild_failed": "the kernel could not rebuild the solid",
    "invalid": "the rebuilt solid is not valid",
    "open_shell": "the rebuilt solid is not one closed shell",
    "face_count": "the rebuilt solid has a different number of faces",
    "volume_change": "the volume changes more than the snap allows",
    "contact_lost": "a contact with a neighbour would open",
    "overlap": "a moved vertex would enter a neighbour",
    "interface_mismatch": "a vertex shared with a neighbour would move apart from it",
}

#: Vertex refusals a kernel face move (``replace_face_plane``) resolves by re-intersecting.
NATIVE_RESOLVES = ("curved_neighbour", "inconsistent_planes")

PLANE_RESIDUAL = 1e-9  # m: how exactly a moved vertex must satisfy the planes of its faces
MIN_EDGE = 1e-9  # m: a shorter edge is degenerate
MOVE_EPS = 1e-12  # m: a smaller vertex move is no move


@dataclass
class _Face:
    body: str
    index: int
    area: float
    centroid: np.ndarray
    normal: np.ndarray  # unit, the surface's own sense
    d: float  # normal . x on the plane
    points: np.ndarray  # (n, 3) vertices
    radius: float  # largest vertex distance from the centroid


@dataclass
class Cluster:
    """One set of almost coplanar faces and its fitted plane."""

    id: int
    faces: list[tuple[str, int]]
    normal: tuple[float, float, float]
    d: float
    area: float
    max_angle: float  # rad, the largest face deviation from the fitted normal
    max_offset: float  # m, the largest vertex distance from the fitted plane before the snap
    status: str = "planned"  # exact | flagged | snapped | partial | refused
    max_move: float = 0.0  # m, the largest vertex move of the snapped bodies
    snapped: list[tuple[str, int]] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)  # "body:face" -> reason
    pruned: list[tuple[str, int]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "faces": [list(f) for f in self.faces],
            "normal": list(self.normal),
            "d": self.d,
            "area": self.area,
            "max_angle": self.max_angle,
            "max_offset": self.max_offset,
            "status": self.status,
            "max_move": self.max_move,
            "snapped": [list(f) for f in self.snapped],
            "refused": dict(self.refused),
            "pruned": [list(f) for f in self.pruned],
        }


@dataclass
class CoplanarResult:
    """The bodies after the snap (``shapes``: every body, snapped or as given), the names of the
    snapped ones, the :class:`Adjustment` records (snaps, refusals, flags) and the clusters."""

    shapes: dict
    changed: list[str]
    adjustments: list[Adjustment]
    clusters: list[Cluster]
    stats: dict = field(default_factory=dict)

    def records(self) -> list[dict]:
        """The adjustments as report rows (``algorithm`` carries the stable id)."""
        return [a.to_dict() for a in self.adjustments]

    def breps(self, kernel: Kernel, only_changed: bool = True) -> dict[str, str]:
        names = self.changed if only_changed else list(self.shapes)
        return {n: kernel.backend.serialize(self.shapes[n]) for n in names}


# ---- geometry helpers (pure numpy)


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _dev(points: np.ndarray, n: np.ndarray, d: float) -> float:
    return float(np.max(np.abs(points @ n - d))) if len(points) else 0.0


def _fit(faces: list[_Face]) -> tuple[np.ndarray, float]:
    """The area-weighted plane of ``faces``: the mean normal (each face's sense aligned with the
    largest face's) through the area-weighted mean centroid."""
    ref = max(faces, key=lambda f: f.area).normal
    w = np.array([f.area for f in faces])
    ns = np.array([f.normal if f.normal @ ref >= 0 else -f.normal for f in faces])
    n = _unit((w[:, None] * ns).sum(0))
    c = (w[:, None] * np.array([f.centroid for f in faces])).sum(0) / w.sum()
    return n, float(n @ c)


def _angle(a: np.ndarray, b: np.ndarray) -> float:
    return float(math.acos(min(1.0, abs(float(a @ b)))))


def _segments_cross(loops: list[np.ndarray], normal: np.ndarray) -> bool:
    """True when two non-adjacent edges of a face's polygon loops (projected along ``normal``) cross."""
    u = _unit(np.cross(normal, np.eye(3)[int(np.argmin(np.abs(normal)))]))
    w = np.cross(normal, u)
    A, B, owner = [], [], []
    for li, lp in enumerate(loops):
        p2 = np.c_[lp @ u, lp @ w]
        for j in range(len(p2)):
            A.append(p2[j])
            B.append(p2[(j + 1) % len(p2)])
            owner.append((li, j, len(p2)))
    A, B = np.array(A), np.array(B)
    D = B - A
    for i in range(len(A)):
        li, j, m = owner[i]
        o1 = D[i, 0] * (A[:, 1] - A[i, 1]) - D[i, 1] * (A[:, 0] - A[i, 0])
        o2 = D[i, 0] * (B[:, 1] - A[i, 1]) - D[i, 1] * (B[:, 0] - A[i, 0])
        o3 = D[:, 0] * (A[i, 1] - A[:, 1]) - D[:, 1] * (A[i, 0] - A[:, 0])
        o4 = D[:, 0] * (B[i, 1] - A[:, 1]) - D[:, 1] * (B[i, 0] - A[:, 0])
        for k in np.nonzero((o1 * o2 < 0) & (o3 * o4 < 0))[0]:
            lk, jk, _ = owner[k]
            if lk == li and (jk == (j + 1) % m or j == (jk + 1) % m or jk == j):
                continue
            return True
    return False


# ---- one body's topology as plain data


class _Body:
    """A body's faces, their vertex ids and planes, and (on demand) their edges."""

    def __init__(self, be, name: str, shape):
        self.be, self.name, self.shape = be, name, shape
        self.faces = be.faces(shape)
        self.infos = be.face_infos(shape)
        self.verts = np.asarray(be.vertex_points(shape), float).reshape(-1, 3)
        self.face_pts = [np.asarray(be.vertex_points(f), float).reshape(-1, 3) for f in self.faces]
        self.tol = 1e-9 * max(1.0, float(np.abs(self.verts).max(initial=1.0)))
        self.face_vids: list[list[int]] = [[self.vid(p) for p in pts] for pts in self.face_pts]
        self.face_vids = [[v for v in ids if v is not None] for ids in self.face_vids]
        self.vert_faces: list[list[int]] = [[] for _ in range(len(self.verts))]
        for fi, ids in enumerate(self.face_vids):
            for v in ids:
                self.vert_faces[v].append(fi)
        self._edges: dict[int, list] = {}

    def vid(self, p) -> int | None:
        if not len(self.verts):
            return None
        dist = np.linalg.norm(self.verts - np.asarray(p, float), axis=1)
        k = int(np.argmin(dist))
        return k if dist[k] <= self.tol else None

    def plane(self, fi: int) -> tuple[np.ndarray, float] | None:
        info = self.infos[fi]
        if info.kind != "plane" or info.normal is None:
            return None
        n = _unit(info.normal)
        return n, float(n @ np.asarray(info.origin if info.origin is not None else info.centroid, float))

    def edges_at(self, fi: int, v: int) -> list[str]:
        """The kinds of face ``fi``'s edges that end at vertex ``v``."""
        if fi not in self._edges:
            try:
                self._edges[fi] = [
                    (self.vid(e.start), self.vid(e.end), e.kind) for e in self.be.edge_infos(self.faces[fi])
                ]
            except NotImplementedError:
                self._edges[fi] = None
        rows = self._edges[fi]
        if rows is None:
            return ["unknown"]
        return [kind for a, b, kind in rows if v in (a, b)]


def _collect(bodies: dict[str, _Body], cfg: AdjustConfig) -> list[_Face]:
    out = []
    for name, b in bodies.items():
        for fi, info in enumerate(b.infos):
            pl = b.plane(fi)
            if pl is None or info.area <= cfg.coplanar_min_area or len(b.face_pts[fi]) == 0:
                continue
            c = np.asarray(info.centroid, float)
            pts = b.face_pts[fi]
            out.append(
                _Face(name, fi, float(info.area), c, pl[0], pl[1], pts, float(np.linalg.norm(pts - c, axis=1).max()))
            )
    return out


# ---- clustering


def _pairs(faces: list[_Face], angle: float, offset: float) -> list[tuple[int, int]]:
    """Face pairs whose planes are within ``angle`` and whose vertices are within ``offset`` of each
    other's plane."""
    if len(faces) < 2:
        return []
    N = np.array([f.normal for f in faces])
    C = np.array([f.centroid for f in faces])
    R = np.array([f.radius for f in faces])
    D = np.array([f.d for f in faces])
    cos_tol, sin_tol = math.cos(angle), math.sin(angle)
    out = []
    for i in range(len(faces) - 1):
        j = np.arange(i + 1, len(faces))
        ok = np.abs(N[j] @ N[i]) >= cos_tol
        ok &= np.abs(C[j] @ N[i] - D[i]) <= offset + R[j] * sin_tol + 1e-12
        for k in j[ok]:
            fi, fk = faces[i], faces[k]
            if _dev(fk.points, fi.normal, fi.d) <= offset and _dev(fi.points, fk.normal, fk.d) <= offset:
                out.append((i, int(k)))
    return out


def _components(n: int, pairs: list[tuple[int, int]]) -> list[list[int]]:
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def find_clusters(faces: list[_Face], cfg: AdjustConfig) -> list[tuple[list[int], list[int]]]:
    """(members, pruned) per cluster of almost coplanar faces (indices into ``faces``): the connected
    groups of close pairs, each pruned (worst first) until every member is within ``coplanar_angle``
    and ``coplanar_offset`` of the group's own fitted plane."""
    out = []
    for comp in _components(len(faces), _pairs(faces, cfg.coplanar_angle, cfg.coplanar_offset)):
        members, pruned = list(comp), []
        while len(members) > 1:
            n, d = _fit([faces[m] for m in members])
            worst, bad = None, 1.0
            for m in members:
                f = faces[m]
                r = max(_angle(f.normal, n) / cfg.coplanar_angle, _dev(f.points, n, d) / cfg.coplanar_offset)
                if r > bad:
                    worst, bad = m, r
            if worst is None:
                break
            members.remove(worst)
            pruned.append(worst)
        if len(members) > 1:
            out.append((sorted(members, key=lambda m: (faces[m].body, faces[m].index)), pruned))
    return out


def _outward(kernel: Kernel, body: _Body, fi: int) -> float:
    """+1 when the face's surface normal points out of the body, -1 when in, 0 when the probes on
    either side of a point on the face do not tell."""
    n, _ = body.plane(fi)
    try:
        p = kernel.face_point(body.faces[fi])
    except NotImplementedError:  # (an edge the backend cannot sample: the centroid)
        p = np.asarray(body.infos[fi].centroid, float)
    h = 1e-5 * max(1.0, float(np.linalg.norm(p)))
    inside = kernel.inside(body.shape, np.array([p + h * n, p - h * n]), tol=h * 1e-2)
    if inside[0] == inside[1]:
        return 0.0
    return -1.0 if inside[0] else 1.0


# ---- the moves


def _solve_moves(body: _Body, planned: dict[int, tuple[np.ndarray, float]], max_move: float, angle: float = 1e-3):
    """``(moves {vertex id: new point}, withdrawn {face: reason})``: each vertex of a planned face
    moves the least that puts it on the planned planes and keeps it on every other face's plane. The
    planned faces at a vertex that cannot do that are withdrawn (``moves`` is then partial)."""
    moves: dict[int, np.ndarray] = {}
    bad: dict[int, str] = {}
    for v in sorted({v for fi in planned for v in body.face_vids[fi]}):
        inc = body.vert_faces[v]
        here = [fi for fi in inc if fi in planned]
        rows, rhs, why = [], [], None
        for fi in inc:
            if fi in planned:
                n, d = planned[fi]
                rows.append(n)
                rhs.append(d - float(n @ body.verts[v]))
                continue
            pl = body.plane(fi)
            if pl is None:
                why = "curved_neighbour"
                break
            if any(abs(float(pl[0] @ planned[f][0])) >= math.cos(angle) for f in here):
                why = "coplanar_neighbour"  # it stays on its own plane: the vertex could only slide far along it
                break
            rows.append(pl[0])
            rhs.append(0.0)  # the vertex stays on this face's plane
        if why is None:
            A, b = np.array(rows), np.array(rhs)
            delta = np.linalg.lstsq(A, b, rcond=None)[0]
            if np.max(np.abs(A @ delta - b)) > PLANE_RESIDUAL:
                why = "inconsistent_planes"
            elif np.linalg.norm(delta) > max_move:
                why = "move_limit"
            elif np.linalg.norm(delta) > MOVE_EPS:
                if any(k != "line" for fi in inc for k in body.edges_at(fi, v)):
                    why = "curved_neighbour"  # a curved edge cannot follow its moved end
                else:
                    moves[v] = body.verts[v] + delta
        if why is not None:
            for fi in here:
                bad.setdefault(fi, why)
    return moves, bad


def _solve_joint_moves(
    info: dict[str, _Body],
    plans_by_body: dict[str, dict[int, tuple[np.ndarray, float]]],
    face_contacts: list,
    max_move: float,
    angle: float,
    contact: float,
) -> tuple[dict[str, dict[int, np.ndarray]], dict[tuple[str, int], str]]:
    """Solve vertex displacements jointly across coincident vertices of touching contact partners
    on the vertex-rebuild path so shared corners move identically with zero inter-body drift."""
    # Collect every body vertex on a planned face or on a contact face of a participating body.
    v_bodies = set(plans_by_body)
    contact_faces: dict[str, set[int]] = {}
    for (ba, fa), (bb, fb) in face_contacts:
        if ba in v_bodies and bb in v_bodies:
            contact_faces.setdefault(ba, set()).add(fa)
            contact_faces.setdefault(bb, set()).add(fb)

    nodes: list[tuple[str, int]] = []
    node_idx: dict[tuple[str, int], int] = {}

    def _add(b: str, v: int) -> int:
        k = (b, v)
        if k not in node_idx:
            node_idx[k] = len(nodes)
            nodes.append(k)
        return node_idx[k]

    for b, plan in plans_by_body.items():
        body = info[b]
        for fi in plan:
            for v in body.face_vids[fi]:
                _add(b, v)
        for fi in contact_faces.get(b, ()):
            for v in body.face_vids[fi]:
                _add(b, v)

    parent = list(range(len(nodes)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: int, y: int) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            parent[max(rx, ry)] = min(rx, ry)

    # Link vertices within `contact` across touching contact face pairs.
    for (ba, fa), (bb, fb) in face_contacts:
        if ba not in v_bodies or bb not in v_bodies:
            continue
        va = info[ba].face_vids[fa]
        vb = info[bb].face_vids[fb]
        if not va or not vb:
            continue
        pa = info[ba].verts[va]
        pb = info[bb].verts[vb]
        dmat = np.linalg.norm(pa[:, None, :] - pb[None, :, :], axis=2)
        ia, ib = np.nonzero(dmat <= contact)
        for i_, j_ in zip(ia, ib):
            _union(_add(ba, va[int(i_)]), _add(bb, vb[int(j_)]))

    groups: dict[int, list[tuple[str, int]]] = {}
    for idx, node in enumerate(nodes):
        groups.setdefault(_find(idx), []).append(node)

    moves_of: dict[str, dict[int, np.ndarray]] = {b: {} for b in plans_by_body}
    bad_all: dict[tuple[str, int], str] = {}

    for grp in groups.values():
        here_all: list[tuple[str, int]] = []
        for b, v in grp:
            plan = plans_by_body[b]
            for fi in info[b].vert_faces[v]:
                if fi in plan:
                    here_all.append((b, v if False else fi))
        if not here_all:
            continue
        rows, rhs, why = [], [], None
        for b, v in grp:
            body = info[b]
            plan = plans_by_body[b]
            inc = body.vert_faces[v]
            here = [fi for fi in inc if fi in plan]
            for fi in inc:
                if fi in plan:
                    n, d = plan[fi]
                    rows.append(n)
                    rhs.append(d - float(n @ body.verts[v]))
                    continue
                pl = body.plane(fi)
                if pl is None:
                    why = "curved_neighbour"
                    break
                if any(abs(float(pl[0] @ plan[f][0])) >= math.cos(angle) for f in here):
                    why = "coplanar_neighbour"
                    break
                rows.append(pl[0])
                rhs.append(0.0)
            if why is not None:
                break
        if why is None:
            A, bvec = np.asarray(rows, float), np.asarray(rhs, float)
            delta = np.linalg.lstsq(A, bvec, rcond=None)[0]
            if float(np.max(np.abs(A @ delta - bvec))) > PLANE_RESIDUAL:
                why = "inconsistent_planes"
            elif float(np.linalg.norm(delta)) > max_move:
                why = "move_limit"
            elif float(np.linalg.norm(delta)) > MOVE_EPS:
                if any(k != "line" for b, v in grp for fi in info[b].vert_faces[v] for k in info[b].edges_at(fi, v)):
                    why = "curved_neighbour"
                else:
                    for b, v in grp:
                        moves_of[b][v] = info[b].verts[v] + delta
        if why is not None:
            for fk in here_all:
                bad_all.setdefault(fk, why)

    return moves_of, bad_all


def _face_loops(be, face) -> list[np.ndarray]:
    loops = [np.asarray(be.wire_points(w), float).reshape(-1, 3) for w in be.wires(face)]
    return [lp[:-1] if len(lp) > 1 and np.linalg.norm(lp[0] - lp[-1]) <= 1e-9 else lp for lp in loops]


def _precheck(be, body: _Body, moves: dict[int, np.ndarray]) -> tuple[str | None, list[int], dict[int, float]]:
    """Refusal reason (or None), the faces that move, and each moved face's largest vertex move."""
    affected = sorted({fi for v in moves for fi in body.vert_faces[v]})
    fmove: dict[int, float] = {}
    for fi in affected:
        loops = _face_loops(be, body.faces[fi])
        new_loops, mv = [], 0.0
        for lp in loops:
            nl = lp.copy()
            for j, p in enumerate(lp):
                v = body.vid(p)
                if v in moves:
                    nl[j] = moves[v]
                    mv = max(mv, float(np.linalg.norm(moves[v] - p)))
            new_loops.append(nl)
        fmove[fi] = mv
        poly = [(lp, nl) for lp, nl in zip(loops, new_loops) if len(lp) >= 3]
        for lp, nl in zip(loops, new_loops):
            if len(nl) > 1 and np.linalg.norm(np.roll(nl, -1, axis=0) - nl, axis=1).min() <= MIN_EDGE:
                return "degenerate_edge", affected, fmove
        if not poly:
            continue
        lp0, nl0 = max(poly, key=lambda p: float(np.linalg.norm(polygon_newell(p[0]))))
        n0, n1 = polygon_newell(lp0), polygon_newell(nl0)
        if float(n0 @ n1) <= 0.0:
            return "inverted_face", affected, fmove
        if np.linalg.norm(n1) <= 1e-6 * np.linalg.norm(n0):
            return "zero_area_face", affected, fmove
        # (the loops as vertex polygons: an arc is its chord, so only a crossing the move makes counts)
        if _segments_cross([nl for _, nl in poly], _unit(n1)) and not _segments_cross(
            [lp for lp, _ in poly], _unit(n0)
        ):
            return "self_intersection", affected, fmove
    return None, affected, fmove


def _gate(be, body: _Body, new, affected: list[int], fmove: dict[int, float], cfg: AdjustConfig):
    """Refusal reason of a rebuilt solid (or None) and its volume change."""
    try:
        chk = be.check_shape(new)
        valid, closed, solids, shells, nfaces = chk.valid, chk.closed, chk.solids, chk.shells, chk.faces
    except NotImplementedError:  # (an older kernel build: BRepCheck covers the shells' closure)
        valid = bool(be.is_valid(new))
        closed, solids, shells, nfaces = valid, len(be.solids(new)), len(be.shells(new)), len(be.faces(new))
    if not valid:
        return "invalid", 0.0
    if not closed or solids != 1 or shells != 1:
        return "open_shell", 0.0
    if nfaces != len(body.faces):
        return "face_count", 0.0
    if min(be.area(f) for f in be.faces(new)) <= 1e-12:
        return "zero_area_face", 0.0
    try:
        tol0 = float(be.max_tolerance(body.shape))
        tol1 = float(be.max_tolerance(new))
        if tol1 > max(5e-6, 2.0 * tol0):
            return "rebuild_failed", 0.0
    except Exception:  # noqa: BLE001
        pass
    v0, v1 = be.volume(body.shape), be.volume(new)
    dv = v1 - v0
    swept = sum(body.infos[fi].area * fmove.get(fi, 0.0) for fi in affected)
    if abs(dv) > cfg.coplanar_volume_rtol * abs(v0) or abs(dv) > 2.0 * swept + 1e-5 * abs(v0):
        return "volume_change", dv
    return None, dv


def _moved_verts(body: _Body, t: dict | None) -> np.ndarray:
    new = body.verts.copy()
    for p, q in (t or {}).get("pairs", []):
        i = body.vid(p)
        if i is not None:
            new[i] = q
    return new


def _drift(
    a: _Body, b: _Body, ta: dict | None, tb: dict | None, contacts: list, contact: float
) -> tuple[set[int], set[int]]:
    """Return ``(drifting_vids_in_a, drifting_vids_in_b)`` where two vertices of a face contact
    between bodies ``a`` and ``b`` that were within ``contact`` of each other end up further apart."""
    fa = {fi for x, y in contacts for (bx, fi), (by, _) in ((x, y), (y, x)) if bx == a.name and by == b.name}
    fb = {fi for x, y in contacts for (bx, fi), (by, _) in ((x, y), (y, x)) if bx == b.name and by == a.name}
    va = sorted({v for fi in fa for v in a.face_vids[fi]})
    vb = sorted({v for fi in fb for v in b.face_vids[fi]})
    if not va or not vb:
        return set(), set()
    before = np.linalg.norm(a.verts[va][:, None, :] - b.verts[vb][None, :, :], axis=2)
    ia, ib = np.nonzero(before <= contact)
    if not len(ia):
        return set(), set()
    after = np.linalg.norm(_moved_verts(a, ta)[va][ia] - _moved_verts(b, tb)[vb][ib], axis=1)
    bad = np.nonzero(after > before[ia, ib] + 1e-7)[0]
    if not len(bad):
        return set(), set()
    return {va[int(ia[k])] for k in bad}, {vb[int(ib[k])] for k in bad}


def _has_replace(be, bodies: dict[str, _Body]) -> bool:
    """Whether the backend moves a face natively: ``replace_face_plane`` of a planar face onto its
    own plane answers (a no-op) instead of raising NotImplementedError."""
    for body in bodies.values():
        for fi in range(len(body.faces)):
            pl = body.plane(fi)
            if pl is None:
                continue
            try:
                be.replace_face_plane(body.shape, fi, (pl[0] * pl[1], pl[0]))
            except NotImplementedError:
                return False
            except Exception:  # noqa: BLE001 (the verb exists; this face is the kernel's problem)
                return True
            return True
    return False


def _native_trial(be, body: _Body, plan: dict[int, tuple[np.ndarray, float]], cfg: AdjustConfig) -> dict:
    """Move each planned face of ``body`` onto its plane with ``replace_face_planes`` and gate the
    result. ``why`` is ``"native_failed"`` when the kernel cannot move a face (the caller falls back
    to the vertex path), else a refusal of :data:`REFUSALS` or None."""
    items = [(fi, (d * n, n)) for fi, (n, d) in sorted(plan.items())]
    try:  # (every face of the body in one kernel rebuild)
        new = be.replace_face_planes(body.shape, items, 1e-7)
    except Exception as e:  # noqa: BLE001 (NotImplementedError, ValueError or a kernel failure)
        if len(items) > 1:
            bad_faces = []
            for fi, pl_arg in items:
                try:
                    be.replace_face_planes(body.shape, [(fi, pl_arg)], 1e-7)
                except Exception:  # noqa: BLE001
                    bad_faces.append(fi)
            if 0 < len(bad_faces) < len(items):
                return {"why": "native_partial", "bad_faces": bad_faces, "error": f"{type(e).__name__}: {e}"[:160]}
        return {"why": "native_failed", "error": f"{type(e).__name__}: {e}"[:160]}
    out = {"why": None, "shape": new, "pairs": [], "max_move": 0.0, "dv": 0.0, "path": "native"}
    try:
        infos = be.face_infos(new)
        verts = np.asarray(be.vertex_points(new), float).reshape(-1, 3)
    except Exception:  # noqa: BLE001
        out["why"] = "rebuild_failed"
        return out
    if len(infos) != len(body.faces):
        out["why"] = "face_count"
        return out
    for fi, (n, d) in plan.items():  # each moved face lies on its plane
        info = infos[fi]
        if info.kind != "plane" or info.normal is None or _angle(_unit(info.normal), n) > 1e-6:
            out["why"] = "rebuild_failed"
            return out
        if abs(float(n @ np.asarray(info.centroid, float)) - d) > 1e-6:
            out["why"] = "rebuild_failed"
            return out
    # the vertex moves: each new vertex against the nearest old one (the topology is kept)
    if len(verts) and len(body.verts):
        dist = np.linalg.norm(verts[:, None, :] - body.verts[None, :, :], axis=2)
        near = dist.argmin(1)
        step = dist[np.arange(len(verts)), near]
        out["pairs"] = [(body.verts[near[i]], verts[i]) for i in np.nonzero(step > MOVE_EPS)[0]]
        out["max_move"] = float(step.max(initial=0.0))
    if out["max_move"] > cfg.coplanar_max_move:
        out["why"] = "move_limit"
        return out
    fmove = {fi: max(_dev(body.face_pts[fi], n, d), out["max_move"]) for fi, (n, d) in plan.items()}
    out["why"], out["dv"] = _gate(be, body, new, sorted(plan), fmove, cfg)
    if out["why"] == "rebuild_failed" and len(items) > 1:
        tol0 = float(be.max_tolerance(body.shape))
        tol_lim = max(5e-6, 2.0 * tol0)
        bad_faces = []
        for fi, pl_arg in items:
            try:
                cand = be.replace_face_planes(body.shape, [(fi, pl_arg)], 1e-7)
                if float(be.max_tolerance(cand)) > tol_lim:
                    bad_faces.append(fi)
            except Exception:  # noqa: BLE001
                bad_faces.append(fi)
        if 0 < len(bad_faces) < len(items):
            return {"why": "native_partial", "bad_faces": bad_faces, "error": "edge tolerance exceeded 5 um"}
    return out


# ---- the adjustment


def snap_coplanar(
    bodies: dict,
    kernel: "Kernel | str | None" = None,
    cfg: "HexPipeConfig | AdjustConfig | None" = None,
) -> CoplanarResult:
    """Snap the almost coplanar faces of ``bodies`` (``{name: shape or BREP text}``) onto one plane
    per cluster. The inputs are not modified; see the module doc for the rules and the gate."""
    k = kernel if isinstance(kernel, Kernel) else Kernel(kernel)
    be = k.backend
    acfg = cfg.adjust if isinstance(cfg, HexPipeConfig) else (cfg or AdjustConfig())
    shapes = {n: (be.deserialize_brep(s) if isinstance(s, str) else s) for n, s in bodies.items()}
    result = CoplanarResult(shapes=dict(shapes), changed=[], adjustments=[], clusters=[])
    if not acfg.coplanar_snap or not shapes:
        return result
    info = {n: _Body(be, n, s) for n, s in shapes.items()}
    faces = _collect(info, acfg)
    fidx = {(f.body, f.index): i for i, f in enumerate(faces)}

    # 1-2. clusters and their planes
    clusters: list[Cluster] = []
    members_of: list[list[int]] = []
    withdrawn: dict[tuple[str, int], str] = {}  # face -> reason
    for members, pruned in find_clusters(faces, acfg):
        n_ref = _fit([faces[m] for m in members])[0]
        by_body: dict[str, list[int]] = {}
        for m in members:
            by_body.setdefault(faces[m].body, []).append(m)
        opposite = []
        for name, ms in by_body.items():  # one body's faces on both sides of the plane: keep the larger side
            if len(ms) < 2:
                continue
            side = {m: _outward(k, info[name], faces[m].index) * float(np.sign(faces[m].normal @ n_ref)) for m in ms}
            pos = sum(faces[m].area for m in ms if side[m] > 0)
            neg = sum(faces[m].area for m in ms if side[m] < 0)
            if pos and neg:
                keep = 1.0 if pos >= neg else -1.0
                opposite += [m for m in ms if side[m] == -keep]
        members = [m for m in members if m not in opposite]
        if len(members) < 2:
            continue
        fs = [faces[m] for m in members]
        n, d = _fit(fs)
        cl = Cluster(
            id=len(clusters),
            faces=[(f.body, f.index) for f in fs],
            normal=tuple(float(x) for x in n),
            d=d,
            area=float(sum(f.area for f in fs)),
            max_angle=max(_angle(f.normal, n) for f in fs),
            max_offset=max(_dev(f.points, n, d) for f in fs),
            pruned=[(faces[m].body, faces[m].index) for m in pruned + opposite],
        )
        for m in opposite:
            cl.refused[f"{faces[m].body}:{faces[m].index}"] = "same_body_opposite"
        if cl.max_offset <= acfg.coplanar_exact:
            cl.status = "exact"
        elif cl.max_offset > acfg.coplanar_max_move:
            cl.status = "flagged"
        clusters.append(cl)
        members_of.append(members)
    result.clusters = clusters

    # 3. the planned faces, withdrawn face by face until every body's moves are consistent, then
    #    the trial rebuilds (a failing body is reverted as a whole) and the contact checks
    planned: dict[tuple[str, int], int] = {}
    for cl, members in zip(clusters, members_of):
        if cl.status == "planned":
            for m in members:
                planned[(faces[m].body, faces[m].index)] = cl.id

    contact = acfg.coplanar_contact
    face_contacts = []
    for i, j in _pairs(faces, acfg.coplanar_angle, contact):
        fi, fj = faces[i], faces[j]
        if fi.body == fj.body:
            continue
        lo = np.maximum(fi.points.min(0), fj.points.min(0)) - contact
        hi = np.minimum(fi.points.max(0), fj.points.max(0)) + contact
        if np.all(lo <= hi):
            face_contacts.append(((fi.body, fi.index), (fj.body, fj.index)))

    def withdraw(key, why):
        planned.pop(key, None)
        withdrawn.setdefault(key, why)

    native = bool(planned) and acfg.coplanar_native and _has_replace(be, info)
    vertex_only: dict[str, str] = {}  # bodies the kernel could not move natively: why
    reverted: dict[str, str] = {}
    trial: dict[str, dict] = {}
    cache: dict[tuple, dict] = {}
    d0: dict[tuple[str, str], float] = {}
    bbox = {n: np.asarray(be.bbox(s), float) for n, s in shapes.items()}
    retargeted: dict[int, tuple[str, int]] = {}  # the plane a cluster was last re-targeted onto
    # The offsets a cluster was nudged to. A nudge plans every member again, so one tried twice would
    # alternate for ever with the plane that follows its refusal. Between two nudges faces are only
    # refused, so the re-targets end, and a cluster whose nudges all fail ends on its anchor's plane.
    nudged: dict[int, set[int]] = {}
    # Every pass refuses one body or face and checks all the contacts again, most of them between
    # shapes no pass has changed: each exact measurement is made once per pair of shapes. The shapes
    # are kept with the answer, so an id is never another shape's.
    measured: dict[tuple[int, int], tuple] = {}
    entered: dict[tuple[int, int], tuple] = {}

    def trial_distance(sa, sb) -> float:
        hit = measured.get((id(sa), id(sb)))
        if hit is None:
            hit = measured[(id(sa), id(sb))] = (float(be.distance(sa, sb)), sa, sb)
        return hit[0]

    def vertex_enters(t: dict, y: str, sy) -> bool:
        """A vertex trial ``t`` moves ends inside body ``y`` (now ``sy``) and was not inside before."""
        hit = entered.get((id(t), id(sy)))
        if hit is None:
            before = k.classify(shapes[y], np.array([p for p, _ in t["pairs"]]))
            after = k.classify(sy, np.array([q for _, q in t["pairs"]]))
            hit = entered[(id(t), id(sy))] = (bool(np.any((after == POINT_IN) & (before != POINT_IN))), t, sy)
        return hit[0]

    while True:
        # a. consistent moves, face by face
        while True:
            changed = False
            moves_of: dict[str, dict] = {}
            plans: dict[str, dict] = {}
            vertex_plans: dict[str, dict[int, tuple[np.ndarray, float]]] = {}
            for name in sorted({b for b, _ in planned}):
                plan = {
                    fi: (np.asarray(clusters[c].normal), clusters[c].d) for (b, fi), c in planned.items() if b == name
                }
                if native and name not in vertex_only:
                    moves, bad = _solve_moves(info[name], plan, acfg.coplanar_max_move, acfg.coplanar_angle)
                    bad = {fi: why for fi, why in bad.items() if why not in NATIVE_RESOLVES}
                    plan = {fi: p for fi, p in plan.items() if fi not in bad}
                    if plan and not bad:
                        plans[name] = plan
                    for fi, why in bad.items():
                        withdraw((name, fi), why)
                        changed = True
                    if not bad:
                        moves_of[name] = moves
                else:
                    vertex_plans[name] = plan
            if vertex_plans:
                j_moves, j_bad = _solve_joint_moves(
                    info, vertex_plans, face_contacts, acfg.coplanar_max_move, acfg.coplanar_angle, contact
                )
                for fk, why in j_bad.items():
                    withdraw(fk, why)
                    changed = True
                bad_bodies = {b for b, _ in j_bad}
                for name, mv in j_moves.items():
                    if name not in bad_bodies:
                        moves_of[name] = mv
            for a, b in face_contacts:
                if (a in planned) != (b in planned):
                    live, dead = (a, b) if a in planned else (b, a)
                    cl_live = clusters[planned[live]]
                    if (
                        cl_live.id in retargeted
                        and dead in fidx
                        and _dev(faces[fidx[dead]].points, np.asarray(cl_live.normal, float), cl_live.d)
                        <= max(3e-5, acfg.coplanar_exact)
                    ):
                        continue
                    withdraw(live, "contact_partner")
                    changed = True
                elif a in planned and planned[a] != planned[b]:
                    withdraw(a, "contact_partner")
                    withdraw(b, "contact_partner")
                    changed = True
            if not changed:
                break
        # b. the trial rebuilds and the validity gate
        failed = False
        trial = {}
        for name, moves in sorted(moves_of.items()):
            if name in plans:  # the kernel moves the faces
                plan = plans[name]
                # (the planes, not the cluster ids: a cluster's plane changes when it is re-targeted)
                key = (
                    name,
                    "native",
                    tuple((fi, tuple(map(float, n)), float(d)) for fi, (n, d) in sorted(plan.items())),
                )
                if key not in cache:
                    cache[key] = _native_trial(be, info[name], plan, acfg)
                t = cache[key]
                if t["why"] == "native_partial":
                    for fi in t["bad_faces"]:
                        withdraw((name, fi), "rebuild_failed")
                    failed = True
                elif t["why"] == "native_failed":
                    vertex_only[name] = t["error"]  # again on the vertex path
                    failed = True
                elif t["why"] is not None:
                    reverted[name] = t["why"]
                    for fk in [fk for fk in planned if fk[0] == name]:
                        withdraw(fk, t["why"])
                    failed = True
                elif t["pairs"]:
                    trial[name] = t
                continue
            if not moves:
                continue
            key = (name, tuple(sorted((v, tuple(np.round(p, 15))) for v, p in moves.items())))
            if key not in cache:
                body = info[name]
                why, affected, fmove = _precheck(be, body, moves)
                new, dv = None, 0.0
                if why is None:
                    try:
                        new = be.rebuild_planar_solid(body.shape, [(body.verts[v], p) for v, p in moves.items()])
                    except ValueError as e:  # (the verb refuses a curved face or edge at a moved vertex)
                        why = "curved_neighbour" if "curved" in str(e) or "not a plane" in str(e) else "rebuild_failed"
                    except Exception:  # noqa: BLE001 (any kernel failure refuses the body)
                        why = "rebuild_failed"
                if why is None:
                    why, dv = _gate(be, body, new, affected, fmove, acfg)
                mv = max(float(np.linalg.norm(p - body.verts[v])) for v, p in moves.items())
                pairs = [(body.verts[v], p) for v, p in moves.items()]
                cache[key] = {"why": why, "shape": new, "pairs": pairs, "max_move": mv, "dv": dv, "path": "vertex"}
            t = cache[key]
            if t["why"] is not None:
                reverted[name] = t["why"]
                for fk in [fk for fk in planned if fk[0] == name]:
                    withdraw(fk, t["why"])
                failed = True
            else:
                trial[name] = t
        if failed:
            continue
        # c. contacts by distance, and no moved vertex inside a neighbour
        victim = None
        names = sorted(shapes)
        for ai, a in enumerate(names):
            for b in names[ai + 1 :]:
                if victim or (a not in trial and b not in trial):
                    continue
                ba, bb = bbox[a], bbox[b]
                if not (np.all(ba[:3] - contact <= bb[3:]) and np.all(bb[:3] - contact <= ba[3:])):
                    continue
                if (a, b) not in d0:
                    try:
                        d0[(a, b)] = float(be.distance(shapes[a], shapes[b]))
                    except NotImplementedError:
                        d0[(a, b)] = math.inf
                sa = trial[a]["shape"] if a in trial else shapes[a]
                sb = trial[b]["shape"] if b in trial else shapes[b]
                if d0[(a, b)] <= contact and trial_distance(sa, sb) > contact:
                    victim = (a if a in trial else b, "contact_lost")
                    break
                for x, y, sy in ((a, b, sb), (b, a, sa)):
                    if x in trial and victim is None and vertex_enters(trial[x], y, sy):
                        victim = (x, "overlap")
                if victim is None:
                    da, db_ = _drift(info[a], info[b], trial.get(a), trial.get(b), face_contacts, contact)
                    if da or db_:
                        ma = _moved_verts(info[a], trial.get(a))
                        mb = _moved_verts(info[b], trial.get(b))
                        sa_mv = max((float(np.linalg.norm(ma[v] - info[a].verts[v])) for v in da), default=0.0)
                        sb_mv = max((float(np.linalg.norm(mb[v] - info[b].verts[v])) for v in db_), default=0.0)
                        vfaces_a = {fi for vid in da for fi in info[a].vert_faces[vid] if (a, fi) in planned}
                        vfaces_b = {fi for vid in db_ for fi in info[b].vert_faces[vid] if (b, fi) in planned}
                        # Blame the body whose vertex actually moved (never an unmoved partner); break
                        # ties by planned faces touching the drifting vertex, then larger movement.
                        if a in trial and b in trial:
                            if (sa_mv > MOVE_EPS) != (sb_mv > MOVE_EPS):
                                vname = a if sa_mv > MOVE_EPS else b
                            elif bool(vfaces_a) != bool(vfaces_b):
                                vname = a if vfaces_a else b
                            else:
                                vname = a if sa_mv >= sb_mv else b
                        else:
                            vname = a if a in trial else b
                        vfaces = vfaces_a if vname == a else vfaces_b
                        victim = (vname, "interface_mismatch", vfaces or None)
        if victim is None:
            # When part of a cluster was refused and stays on its original plane, snapping the
            # remaining movable members to the old area-weighted mean leaves a micron step between
            # the two subsets. Re-target the movable members directly onto the refused anchor plane
            # whenever the refused faces are mutually coplanar and within coplanar_max_move.
            retarget_bodies: set[str] = set()
            for cl, members in zip(clusters, members_of):
                if cl.status != "planned":
                    continue
                hard_refused = [
                    m
                    for m in members
                    if (faces[m].body, faces[m].index) in withdrawn
                    and withdrawn[(faces[m].body, faces[m].index)] != "contact_partner"
                ]
                movable_m = [
                    m
                    for m in members
                    if (faces[m].body, faces[m].index) in planned
                    or withdrawn.get((faces[m].body, faces[m].index)) == "contact_partner"
                ]
                if not movable_m or not hard_refused:
                    continue
                ref_faces = [faces[m] for m in hard_refused]
                # Use the largest refused face's exact plane as anchor if all hard-refused faces lie
                # within 30 um of it (so a tiny 3-21 um vertex residual on a small refused partner
                # does not block snapping the rest of the cluster flush onto the governing refused plane).
                ref_dom = max(ref_faces, key=lambda f: f.area)
                anc_key = (ref_dom.body, ref_dom.index)
                if retargeted.get(cl.id) == anc_key:
                    continue
                n_anc, d_anc = ref_dom.normal, ref_dom.d
                if (
                    max(_dev(f.points, n_anc, d_anc) for f in ref_faces) > max(3e-5, acfg.coplanar_exact)
                    or max(_angle(f.normal, n_anc) for f in ref_faces) > 1e-4
                ):
                    continue
                if max(_dev(faces[m].points, n_anc, d_anc) for m in movable_m) > acfg.coplanar_max_move:
                    continue
                if max(_dev(faces[m].points, n_anc, d_anc) for m in movable_m) <= acfg.coplanar_exact:
                    continue
                cl.normal = tuple(float(x) for x in n_anc)
                cl.d = float(d_anc)
                retargeted[cl.id] = anc_key
                for m in movable_m:
                    fk = (faces[m].body, faces[m].index)
                    if withdrawn.get(fk) == "contact_partner":
                        withdrawn.pop(fk, None)
                        planned[fk] = cl.id
                    retarget_bodies.add(faces[m].body)
            if not retarget_bodies and native:
                # If a cluster still has faces that failed native replace_face_planes (e.g. a planar
                # face tangent to a convex fillet cylinder whose apex sits 1-15 um on one side of
                # the target plane), test nudging the cluster plane by up to 30 um onto the feasible
                # side of the refused face(s) so every member of the cluster can snap flush together.
                for cl, members in zip(clusters, members_of):
                    if cl.status != "planned":
                        continue
                    rf_m = [m for m in members if withdrawn.get((faces[m].body, faces[m].index)) == "rebuild_failed"]
                    if not rf_m:
                        continue
                    n_cl = np.asarray(cl.normal, float)
                    d_cl = float(cl.d)
                    if max(_dev(faces[m].points, n_cl, d_cl) for m in rf_m) > max(3e-5, acfg.coplanar_exact):
                        continue
                    # Candidate feasible offsets just past each unique vertex projection of rf_m
                    # (sorted nearest to d_cl first) so a 1-2 um inward step past a tangent fillet
                    # apex is found even when another vertex on a refused face sits slightly further.
                    projs = np.concatenate([faces[m].points @ n_cl for m in rf_m])
                    uniq_p = sorted({round(float(v), 7) for v in projs})
                    raw_cands = [v + 2e-7 for v in uniq_p] + [v - 2e-7 for v in uniq_p]
                    cands = sorted(raw_cands, key=lambda x: abs(x - d_cl))
                    for d_try in cands:
                        if abs(d_try - d_cl) > max(3e-5, acfg.coplanar_exact) or abs(d_try - d_cl) <= 1e-8:
                            continue
                        nudge_key = ("__nudge__", int(round(d_try * 1e7)))
                        if nudge_key[1] in nudged.get(cl.id, ()):
                            continue
                        if max(_dev(faces[m].points, n_cl, d_try) for m in members) > acfg.coplanar_max_move:
                            continue
                        ok_all = True
                        for m in rf_m:
                            b_m, fi_m = faces[m].body, faces[m].index
                            try:
                                r_m = be.replace_face_planes(info[b_m].shape, [(fi_m, (d_try * n_cl, n_cl))], 1e-7)
                                if not (be.is_valid(r_m) and be.shell_closed(r_m)):
                                    ok_all = False
                                    break
                            except Exception:  # noqa: BLE001
                                ok_all = False
                                break
                        if ok_all:
                            cl.d = float(d_try)
                            retargeted[cl.id] = nudge_key
                            nudged.setdefault(cl.id, set()).add(nudge_key[1])
                            for m in members:
                                fk = (faces[m].body, faces[m].index)
                                if fk in withdrawn:
                                    withdrawn.pop(fk, None)
                                    planned[fk] = cl.id
                                retarget_bodies.add(faces[m].body)
                            break
            if retarget_bodies:
                continue
            break
        name, why = victim[0], victim[1]
        vfaces = victim[2] if len(victim) > 2 else None
        if vfaces:
            for fi in sorted(vfaces):
                withdraw((name, fi), why)
        else:
            reverted[name] = why
            for fk in [fk for fk in planned if fk[0] == name]:
                withdraw(fk, why)

    # 4. records
    for cl, members in zip(clusters, members_of):
        keys = [(faces[m].body, faces[m].index) for m in members]
        if cl.status != "planned":
            continue
        cl.snapped = [fk for fk in keys if fk in planned and fk[0] in trial]
        for fk in keys:
            if fk in withdrawn:
                cl.refused[f"{fk[0]}:{fk[1]}"] = withdrawn[fk]
        moved = {fk[0] for fk in cl.snapped}
        cl.max_move = max((trial[b]["max_move"] for b in moved), default=0.0)
        cl.status = "snapped" if not cl.refused else ("partial" if cl.snapped else "refused")

    def locator(keys):
        fs = [faces[fidx[fk]] for fk in keys if fk in fidx]
        if not fs:
            return None
        c = sum(f.area * f.centroid for f in fs) / sum(f.area for f in fs)
        return tuple(float(x) for x in c)

    def feature_of(keys):
        cids = sorted({c.id for c in clusters for fk in keys if fk in c.faces})
        return ",".join(f"c{c}" for c in cids) or None

    for name in sorted(trial):
        t = trial[name]
        keys = [fk for fk in planned if fk[0] == name]
        result.shapes[name] = t["shape"]
        result.changed.append(name)
        result.adjustments.append(
            Adjustment(
                kind="coplanar_snap",
                stage="adjust",
                bodies=(name,),
                locator=locator(keys),
                max_move=t["max_move"],
                volume_delta=t["dv"],
                status=AdjustmentStatus.APPLIED,
                reason=f"{len(keys)} face(s) snapped onto their cluster's plane ({t['path']} path)",
                feature=feature_of(keys),
                algorithm=ALGORITHMS["applied"],
            )
        )
    by_reason: dict[tuple[str, str], list[tuple[str, int]]] = {}
    for fk, why in withdrawn.items():
        by_reason.setdefault((fk[0], why), []).append(fk)
    for cl in clusters:
        for key, why in cl.refused.items():
            if why == "same_body_opposite":
                b, fi = key.rsplit(":", 1)
                by_reason.setdefault((b, why), []).append((b, int(fi)))
    for (name, why), keys in sorted(by_reason.items()):
        alg = ALGORITHMS["flagged"] if why == "move_limit" else f"{ALGORITHMS['refused']}.{why}"
        result.adjustments.append(
            Adjustment(
                kind="coplanar_snap",
                stage="adjust",
                bodies=(name,),
                locator=locator(keys),
                status=AdjustmentStatus.SKIPPED,
                reason=f"{why}: {REFUSALS[why]} ({len(keys)} face(s))",
                feature=feature_of(keys),
                algorithm=alg,
            )
        )
    for cl, members in zip(clusters, members_of):
        if cl.status == "flagged":
            keys = [(faces[m].body, faces[m].index) for m in members]
            result.adjustments.append(
                Adjustment(
                    kind="coplanar_snap",
                    stage="adjust",
                    bodies=tuple(sorted({b for b, _ in keys})),
                    locator=locator(keys),
                    max_move=cl.max_offset,
                    status=AdjustmentStatus.SKIPPED,
                    reason=f"move_limit: the cluster's faces lie up to {cl.max_offset:.3g} m off its plane",
                    feature=f"c{cl.id}",
                    algorithm=ALGORITHMS["flagged"],
                )
            )
    result.stats = {
        "faces": len(faces),
        "clusters": len(clusters),
        "exact": sum(c.status == "exact" for c in clusters),
        "snapped_clusters": sum(c.status == "snapped" for c in clusters),
        "partial": sum(c.status == "partial" for c in clusters),
        "refused_clusters": sum(c.status == "refused" for c in clusters),
        "flagged": sum(c.status == "flagged" for c in clusters),
        "faces_snapped": sum(len(c.snapped) for c in clusters),
        "faces_refused": len(withdrawn),
        "refusals": _count(withdrawn.values()),
        "bodies_snapped": len(trial),
        "native": native,
        "bodies_native": sum(t["path"] == "native" for t in trial.values()),
        "bodies_vertex_fallback": dict(sorted(vertex_only.items())),
        "bodies_reverted": dict(sorted(reverted.items())),
        "max_move": max((t["max_move"] for t in trial.values()), default=0.0),
        "face_contacts": len(face_contacts),
    }
    return result


def _count(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))
