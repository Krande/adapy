"""The bodies a face set (:class:`TriangulatedFaceSet`, :class:`PolygonalFaceSet`) bounds, told from its indices.

A set is closed when each edge is used by two faces, which a sort of the edges shows: no kernel, no sewing, and the
time grows as the mesh does. Faces that do not share their points are joined where the coordinates are equal, and only
then where they are closer than the precision the file states (``precision``). What is closed by the indices alone is
never joined to anything else.

:func:`closed_bodies` winds the faces of each body outwards, whichever way the source has them. A shell inside another
one is a cavity of it, a shell inside a cavity a body again: position decides, as the winding may be wrong.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .surfaces import PolygonalFaceSet, TriangulatedFaceSet

#: An angle between two faces at one edge, in radians, below which they lie on each other.
_SAME_ANGLE = 1e-6
#: Of the size of a polygon: how far from its plane its corners may be when the file states no precision.
_FLAT = 1e-6


@dataclass
class ClosedBody:
    """One solid: ``shells[0]`` is its outside and the others are its cavities. A shell is a list of faces, a face a
    list of loops (the outline, then its holes), a loop a list of 0-based indices of points. The normals point away
    from the material."""

    shells: list[list[list[list[int]]]]

    @property
    def is_plain(self) -> bool:
        """Whether it is one shell of faces without holes."""
        return len(self.shells) == 1 and all(len(face) == 1 for face in self.shells[0])


@dataclass
class ClosedBodies:
    """What :func:`closed_bodies` finds: ``bodies`` on ``points``, or none and ``why`` the set bounds no solid."""

    points: np.ndarray
    bodies: list[ClosedBody] = field(default_factory=list)
    why: str | None = None
    split: int = 0  # polygons whose corners are in no plane, made into triangles
    cavities_wound_as_bodies: int = 0  # taken for cavities by their place alone


@dataclass
class _Mesh:
    """Loops one after another: the point of each corner, and of each loop where it starts and its face."""

    corner: np.ndarray
    start: np.ndarray  # one longer than there are loops
    face: np.ndarray
    n_faces: int

    @property
    def loop(self) -> np.ndarray:
        return np.repeat(np.arange(len(self.face)), np.diff(self.start))

    @property
    def following(self) -> np.ndarray:
        """The point after each corner in its loop."""
        last = self.start[1:] - 1
        after = np.arange(1, len(self.corner) + 1)
        after[last] = self.start[:-1]
        return self.corner[after]


def says_closed(face_set) -> bool:
    """Whether a face set is stated to be closed. One that states nothing (None) is not: IFC has no default for it."""
    return face_set.closed is True


def closed_bodies(face_set: TriangulatedFaceSet | PolygonalFaceSet) -> ClosedBodies:
    """The solids ``face_set`` bounds, whatever it says of itself (:func:`says_closed`). All of its faces belong to
    one, or there are none and ``why`` says what is wrong with it."""
    points = np.array([(float(p[0]), float(p[1]), float(p[2])) for p in face_set.coordinates], dtype=float)
    points = points.reshape(-1, 3)
    mesh = _mesh_of(face_set)
    if mesh.n_faces == 0 or len(mesh.corner) == 0:
        return ClosedBodies(points, why="it has no faces")
    if mesh.corner.min() < 0 or mesh.corner.max() >= len(points):
        return ClosedBodies(points, why="a face refers to a point that is not in the list")
    mesh = _holes_against_outlines(points, mesh)
    if mesh.n_faces == 0:
        return ClosedBodies(points, why="its faces have no area")
    mesh = _joined(points, mesh, face_set.precision)
    if mesh.n_faces == 0:
        return ClosedBodies(points, why="its faces have no area")
    mesh, split = _flat_faces(points, mesh, face_set.precision)
    if mesh.n_faces == 0:
        return ClosedBodies(points, why="its faces have no area")

    shells, turned, why = _shells(points, mesh)
    if why is not None:
        return ClosedBodies(points, why=why)
    volume = np.bincount(shells, weights=_face_volumes(points, mesh, turned))
    lo, hi = _boxes(points, mesh, shells, len(volume))
    if (np.abs(volume) <= 1e-12 * np.linalg.norm(hi - lo, axis=1) ** 3).any():
        return ClosedBodies(points, why="its faces lie on each other and enclose no volume")
    inside_of = _containers(points, mesh, shells, np.abs(volume), lo, hi)

    faces = _faces_as_lists(mesh, turned ^ (volume < 0.0)[shells])
    of_shell: list[list] = [[] for _ in volume]
    for shell, face in zip(shells.tolist(), faces):
        of_shell[shell].append(face)
    found = ClosedBodies(points, split=split)
    body_of: dict[int, ClosedBody] = {}
    depth = [len(c) for c in inside_of]
    for shell in sorted(range(len(volume)), key=depth.__getitem__):
        if depth[shell] % 2 == 0:
            body_of[shell] = ClosedBody([of_shell[shell]])
            found.bodies.append(body_of[shell])
            continue
        around = max(inside_of[shell], key=depth.__getitem__)
        body_of[around].shells.append([[loop[::-1] for loop in face] for face in of_shell[shell]])
        found.cavities_wound_as_bodies += bool((volume[shell] < 0.0) == (volume[around] < 0.0))
    return found


# -- the faces as arrays ----------------------------------------------------------------------------- #
def _mesh_of(face_set) -> _Mesh:
    if isinstance(face_set, TriangulatedFaceSet):
        corner = np.asarray(face_set.indices, dtype=np.int64).reshape(-1) - 1
        n = len(corner) // 3
        return _Mesh(corner[: 3 * n], np.arange(n + 1) * 3, np.arange(n), n)
    holes = face_set.holes or {}
    loops, face = [], []
    for i, outline in enumerate(face_set.faces):
        for loop in (outline, *holes.get(i, ())):
            loops.append(loop)
            face.append(i)
    lengths = np.fromiter(map(len, loops), dtype=np.int64, count=len(loops))
    corner = np.fromiter((i for loop in loops for i in loop), dtype=np.int64, count=int(lengths.sum())) - 1
    return _Mesh(
        corner, np.concatenate([[0], np.cumsum(lengths)]), np.asarray(face, dtype=np.int64), len(face_set.faces)
    )


def _without_repeats(mesh: _Mesh) -> _Mesh:
    """Without the corners that repeat the one before them, the loops that have fewer than three left, and the faces
    whose outline is such a loop."""
    keep = mesh.corner != mesh.following
    if keep.all() and (np.diff(mesh.start) >= 3).all():
        return mesh
    lengths = np.bincount(mesh.loop[keep], minlength=len(mesh.face))
    # The outline is the first loop of its face
    outline = np.ones(len(mesh.face), dtype=bool)
    outline[1:] = mesh.face[1:] != mesh.face[:-1]
    lost = np.zeros(mesh.n_faces, dtype=bool)
    lost[mesh.face[outline & (lengths < 3)]] = True
    good = (lengths >= 3) & ~lost[mesh.face]
    corner = mesh.corner[keep & good[mesh.loop]]
    number = np.cumsum(~lost) - 1
    start = np.concatenate([[0], np.cumsum(lengths[good])])
    return _Mesh(corner, start, number[mesh.face[good]], int((~lost).sum()))


def _loop_normals(points: np.ndarray, mesh: _Mesh) -> np.ndarray:
    """Newell's normal of each loop: twice its area long."""
    base = points[mesh.corner[mesh.start[:-1]]][mesh.loop]
    cross = np.cross(points[mesh.corner] - base, points[mesh.following] - base)
    return np.add.reduceat(cross, mesh.start[:-1], axis=0)


def _reversed_loops(mesh: _Mesh, which: np.ndarray) -> _Mesh:
    if not which.any():
        return mesh
    loop = mesh.loop
    at = np.arange(len(mesh.corner))
    mirrored = mesh.start[:-1][loop] + mesh.start[1:][loop] - 1 - at
    return _Mesh(mesh.corner[np.where(which[loop], mirrored, at)], mesh.start, mesh.face, mesh.n_faces)


def _holes_against_outlines(points: np.ndarray, mesh: _Mesh) -> _Mesh:
    """Each hole wound against the outline of its face."""
    mesh = _without_repeats(mesh)
    if len(mesh.face) == mesh.n_faces:
        return mesh
    normals = _loop_normals(points, mesh)
    first = np.searchsorted(mesh.face, mesh.face)  # the outline of the face a loop is in
    same = np.einsum("ij,ij->i", normals, normals[first]) > 0.0
    return _reversed_loops(mesh, same & (first != np.arange(len(first))))


# -- edges and what they join ------------------------------------------------------------------------ #
def _edges(mesh: _Mesh):
    """The corners sorted by the edge that starts at them, the first of each edge, and how many use it."""
    a, b = mesh.corner, mesh.following
    top = int(mesh.corner.max()) + 1 if len(mesh.corner) else 1
    key = np.minimum(a, b) * top + np.maximum(a, b)
    order = np.argsort(key, kind="stable")
    ordered = key[order]
    first = np.flatnonzero(np.concatenate([[True], ordered[1:] != ordered[:-1]]))
    return order, first, np.diff(np.concatenate([first, [len(ordered)]]))


def _components(n: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Of each of ``n`` nodes, the lowest one it hangs together with by the links ``a`` - ``b``."""
    root = np.arange(n)
    while len(a):
        ra, rb = root[a], root[b]
        apart = ra != rb
        a, b, ra, rb = a[apart], b[apart], ra[apart], rb[apart]
        np.minimum.at(root, np.maximum(ra, rb), np.minimum(ra, rb))
        while True:
            further = root[root]
            if np.array_equal(further, root):
                break
            root = further
    return root


def _open_faces(mesh: _Mesh) -> np.ndarray:
    """The faces that hang together, by the points they share, with an edge that an odd number of them uses."""
    order, first, used = _edges(mesh)
    face = mesh.face[mesh.loop]
    along = np.ones(len(order), dtype=bool)
    along[first] = False
    at = np.flatnonzero(along)
    of = _components(mesh.n_faces, face[order[at]], face[order[at - 1]])
    is_open = np.zeros(mesh.n_faces, dtype=bool)
    is_open[of[face[order[first[used % 2 == 1]]]]] = True
    return is_open[of]


def _joined(points: np.ndarray, mesh: _Mesh, precision: float | None) -> _Mesh:
    """``mesh`` with the points of its open parts made one: first those that are equal, then those on edges that are
    still open and closer than ``precision``."""
    is_open = _open_faces(mesh)
    if not is_open.any():
        return mesh
    corners = is_open[mesh.face[mesh.loop]]
    used = np.unique(mesh.corner[corners])
    # + 0.0: -0.0 and 0.0 are one place
    _, first, which = np.unique(points[used] + 0.0, axis=0, return_index=True, return_inverse=True)
    mesh = _renumbered(mesh, corners, used, used[first][which.reshape(-1)])
    if not precision or precision <= 0.0 or mesh.n_faces == 0:
        return mesh
    is_open = _open_faces(mesh)
    if not is_open.any():
        return mesh
    order, first, count = _edges(mesh)
    ends = order[first[count % 2 == 1]]
    used = np.unique(np.concatenate([mesh.corner[ends], mesh.following[ends]]))
    pairs = _closer_than(points[used], float(precision))
    if pairs is None or not len(pairs[0]):
        return mesh
    corners = is_open[mesh.face[mesh.loop]]
    return _renumbered(mesh, corners, used, used[_components(len(used), *pairs)])


def _renumbered(mesh: _Mesh, corners: np.ndarray, old: np.ndarray, new: np.ndarray) -> _Mesh:
    """``mesh`` with the points ``old`` (sorted) replaced by ``new`` at ``corners``."""
    if not len(old):
        return mesh
    at = np.minimum(np.searchsorted(old, mesh.corner), len(old) - 1)
    known = corners & (old[at] == mesh.corner)
    corner = np.where(known, new[at], mesh.corner)
    return _without_repeats(_Mesh(corner, mesh.start, mesh.face, mesh.n_faces))


def _closer_than(points: np.ndarray, distance: float) -> tuple[np.ndarray, np.ndarray] | None:
    """The pairs of points no further apart than ``distance``, by a grid of that size. None when there are so many that
    the distance is no precision of these points but more than the size of their faces."""
    cell = np.floor((points - points.min(axis=0)) / distance).astype(np.int64)
    size = cell.max(axis=0) + 3
    if float(size[0]) * float(size[1]) * float(size[2]) > 2.0**62:
        return None
    step = np.array([size[1] * size[2], size[2], 1])
    key = (cell + 1) @ step
    order = np.argsort(key, kind="stable")
    ordered = key[order]
    found_a, found_b = [], []
    offsets = [(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)]
    for offset in offsets[13:]:  # each pair of cells once, a cell and itself first
        wanted = ordered + int(np.dot(offset, step))
        lo, hi = np.searchsorted(ordered, wanted, "left"), np.searchsorted(ordered, wanted, "right")
        if offset == (0, 0, 0):
            lo = np.arange(1, len(ordered) + 1)
        n = hi - lo
        if n.sum() > 50 * len(points):
            return None
        a = np.repeat(np.arange(len(ordered)), n)
        b = np.repeat(lo - np.concatenate([[0], np.cumsum(n)[:-1]]), n) + np.arange(len(a))
        a, b = order[a], order[b]
        near = np.linalg.norm(points[a] - points[b], axis=1) <= distance
        found_a.append(a[near])
        found_b.append(b[near])
    return np.concatenate(found_a), np.concatenate(found_b)


# -- polygons that are not flat ---------------------------------------------------------------------- #
def _flat_faces(points: np.ndarray, mesh: _Mesh, precision: float | None) -> tuple[_Mesh, int]:
    """``mesh`` with each polygon that is not flat as triangles between its corners, and how many there were. One with
    a hole stays as it is."""
    lengths = np.diff(mesh.start)
    if (lengths == 3).all():
        return mesh, 0
    normals = _loop_normals(points, mesh)
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-300)[:, None]
    loop = mesh.loop
    base = points[mesh.corner[mesh.start[:-1]]][loop]
    away = np.einsum("ij,ij->i", points[mesh.corner] - base, normals[loop])
    off = np.maximum.reduceat(away, mesh.start[:-1]) - np.minimum.reduceat(away, mesh.start[:-1])
    if precision:
        allowed = np.full(len(lengths), float(precision))
    else:
        allowed = _FLAT * np.maximum.reduceat(np.linalg.norm(points[mesh.corner] - base, axis=1), mesh.start[:-1])
    alone = np.bincount(mesh.face, minlength=mesh.n_faces)[mesh.face] == 1
    bent = np.flatnonzero((off > allowed) & (lengths > 3) & alone)
    if not len(bent):
        return mesh, 0
    is_bent = np.zeros(len(lengths), dtype=bool)
    is_bent[bent] = True
    triangles = []
    for i in bent.tolist():
        ring = mesh.corner[mesh.start[i] : mesh.start[i + 1]]
        triangles += [ring[list(t)] for t in _ears(points[ring], normals[i])]
    n = len(triangles)
    corner = np.concatenate([mesh.corner[~is_bent[loop]], *triangles])
    kept = lengths[~is_bent]
    start = np.concatenate([[0], np.cumsum(np.concatenate([kept, np.full(n, 3)]))])
    faces, number = np.unique(mesh.face[~is_bent], return_inverse=True)
    face = np.concatenate([number.reshape(-1), len(faces) + np.arange(n)])
    return _Mesh(corner, start, face, len(faces) + n), len(bent)


def _ears(ring: np.ndarray, normal: np.ndarray) -> list[tuple[int, int, int]]:
    """The triangles of a polygon as seen along its normal, by cutting off ears."""
    x = np.cross(normal, np.eye(3)[int(np.argmin(np.abs(normal)))])
    flat = np.column_stack([ring @ x, ring @ np.cross(normal, x)]).tolist()

    def turn(i, j, k):
        (ax, ay), (bx, by), (cx, cy) = flat[i], flat[j], flat[k]
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)

    left, out = list(range(len(flat))), []
    while len(left) > 3:
        for n, j in enumerate(left):
            i, k = left[n - 1], left[(n + 1) % len(left)]
            if turn(i, j, k) > 0.0 and not any(
                turn(i, j, p) >= 0.0 and turn(j, k, p) >= 0.0 and turn(k, i, p) >= 0.0
                for p in left
                if p not in (i, j, k)
            ):
                break
        else:
            n, i, j, k = 0, left[-1], left[0], left[1]  # it crosses itself: any cut is as good
        out.append((i, j, k))
        del left[n]
    return [*out, tuple(left)]


# -- shells ------------------------------------------------------------------------------------------ #
def _shells(points: np.ndarray, mesh: _Mesh) -> tuple[np.ndarray, np.ndarray, str | None]:
    """The shell of each face, whether the face is turned against the others of its shell, and why there are none."""
    order, first, used = _edges(mesh)
    face, a = mesh.face[mesh.loop], mesh.corner
    none = np.zeros(0, dtype=np.int64)
    if n_open := int((used % 2 == 1).sum()):
        return none, none, f"it is not closed: {n_open} edge(s) belong to one face only, or to an odd number of them"
    pairs = first[used == 2]
    one, other = order[pairs], order[pairs + 1]
    if (used > 2).any():
        linked = _pairs_at_shared_edges(points, mesh, order, first, used)
        if linked is None:
            return none, none, "more than two faces meet at an edge, and they do not say which of them belong together"
        one, other = np.concatenate([one, linked[0]]), np.concatenate([other, linked[1]])
    against = a[one] == a[other]  # both run the edge the same way: one of the faces is turned
    n = mesh.n_faces
    f, g = face[one], face[other]
    if not against.any():
        root, turned = _components(n, f, g), np.zeros(n, dtype=bool)
    else:
        # Two nodes for a face, as it is and turned
        links_a = np.concatenate([2 * f, 2 * f + 1])
        links_b = np.concatenate([2 * g + against, 2 * g + 1 - against])
        both = _components(2 * n, links_a, links_b).reshape(-1, 2)
        if (both[:, 0] == both[:, 1]).any():
            return none, none, "its faces cannot be wound to have one side inside (a one-sided surface)"
        turned = both[:, 0] > both[:, 1]
        root = both.min(axis=1) // 2
    return np.unique(root, return_inverse=True)[1].reshape(-1), turned, None


def _pairs_at_shared_edges(points, mesh, order, first, used) -> tuple[np.ndarray, np.ndarray] | None:
    """At an edge of more than two faces, those that have material between them, by corner. Bodies that touch along an
    edge or a face come apart so. It takes the winding of the source, and None says that this does not tell."""
    groups = np.flatnonzero(used > 2)
    at = np.repeat(first[groups] - np.concatenate([[0], np.cumsum(used[groups])[:-1]]), used[groups])
    corners = order[at + np.arange(int(used[groups].sum()))]
    group = np.repeat(np.arange(len(groups)), used[groups])
    start = np.concatenate([[0], np.cumsum(used[groups])[:-1]])

    a, b = mesh.corner[corners], mesh.following[corners]
    forward = a < b
    edge = points[np.maximum(a, b)] - points[np.minimum(a, b)]
    edge /= np.maximum(np.linalg.norm(edge, axis=1), 1e-300)[:, None]
    normal = _loop_normals(points, mesh)[np.searchsorted(mesh.face, mesh.face)][mesh.loop[corners]]
    if _face_volumes(points, mesh, np.zeros(mesh.n_faces, dtype=bool)).sum() < 0.0:
        normal, forward = -normal, ~forward  # all of it is inside out
    into = np.cross(normal, np.where(forward[:, None], edge, -edge))
    # Turning round the edge, material begins after a face that runs against it and ends at one that runs along it
    begins = ~forward
    if (np.bincount(group, weights=begins) * 2 != used[groups]).any():
        return None
    reference = np.flatnonzero(begins)
    reference = reference[np.unique(group[reference], return_index=True)[1]][group]
    x = into[reference]
    y = np.cross(edge, x)
    angle = np.arctan2(np.einsum("ij,ij->i", into, y), np.einsum("ij,ij->i", into, x)) % (2.0 * np.pi)
    angle[2.0 * np.pi - angle < _SAME_ANGLE] = 0.0
    angle[(angle < _SAME_ANGLE) & ~begins] = 2.0 * np.pi
    by_angle = np.lexsort((angle, group))
    ordered = angle[by_angle]
    # Faces at one angle: what ends there comes before what begins
    step = np.concatenate([[True], (np.diff(ordered) > _SAME_ANGLE) | (np.diff(group[by_angle]) != 0)])
    by_angle = by_angle[np.lexsort((begins[by_angle], np.cumsum(step)))]
    alternating = (np.arange(len(corners)) - start[group]) % 2 == 0
    if (begins[by_angle] != alternating).any():
        return None
    return corners[by_angle[::2]], corners[by_angle[1::2]]


def _face_volumes(points: np.ndarray, mesh: _Mesh, turned: np.ndarray) -> np.ndarray:
    """What each face adds to the volume its shell encloses."""
    centre = points[mesh.corner].mean(axis=0)
    base = points[mesh.corner[mesh.start[:-1]]] - centre
    of_loop = np.einsum("ij,ij->i", base, _loop_normals(points, mesh)) / 6.0
    of_face = np.bincount(mesh.face, weights=of_loop, minlength=mesh.n_faces)
    return np.where(turned, -of_face, of_face)


def _boxes(points, mesh, shells, n) -> tuple[np.ndarray, np.ndarray]:
    lo, hi = np.full((n, 3), np.inf), np.full((n, 3), -np.inf)
    shell = shells[mesh.face[mesh.loop]]
    np.minimum.at(lo, shell, points[mesh.corner])
    np.maximum.at(hi, shell, points[mesh.corner])
    return lo, hi


def _faces_as_lists(mesh: _Mesh, turned: np.ndarray) -> list[list[list[int]]]:
    corner = _reversed_loops(mesh, turned[mesh.face]).corner.tolist()
    start = mesh.start.tolist()
    faces: list[list[list[int]]] = [[] for _ in range(mesh.n_faces)]
    for face, a, b in zip(mesh.face.tolist(), start, start[1:]):
        faces[face].append(corner[a:b])
    return faces


# -- shells inside each other ------------------------------------------------------------------------ #
def _containers(points, mesh, shells, volume, lo, hi) -> list[list[int]]:
    """The shells around each shell."""
    n = len(volume)
    around: list[list[int]] = [[] for _ in range(n)]
    if n == 1:
        return around
    # Along the axis on which the fewest shells begin within the length of another
    best = None
    for axis in range(3):
        order = np.argsort(lo[:, axis], kind="stable")
        begins = lo[order, axis]
        a, b = np.searchsorted(begins, lo[:, axis], "left"), np.searchsorted(begins, hi[:, axis], "right")
        if best is None or (b - a).sum() < best[0]:
            best = ((b - a).sum(), order, a, b)
    _, order, a, b = best
    by_face = np.argsort(shells, kind="stable")
    ends = np.concatenate([[0], np.cumsum(np.bincount(shells))])
    fans = None
    for j in np.flatnonzero(b - a > 1).tolist():
        i = order[a[j] : b[j]]
        i = i[(volume[i] < volume[j]) & (lo[i] >= lo[j]).all(axis=1) & (hi[i] <= hi[j]).all(axis=1)]
        if not len(i):
            continue
        if fans is None:
            fans = _Fans(points, mesh)
        inside = fans.shell(by_face[ends[j] : ends[j + 1]]).hold(
            [fans.middles(by_face[ends[k] : ends[k + 1]]) for k in i.tolist()]
        )
        for k in i[inside].tolist():
            around[k].append(j)
    return around


class _Fans:
    """The faces as triangles, each loop from its first corner. Those of a concave loop lie on each other in part, with
    signs that cancel out."""

    def __init__(self, points: np.ndarray, mesh: _Mesh):
        loop = mesh.loop
        at = np.arange(len(mesh.corner))
        inner = (at != mesh.start[:-1][loop]) & (at != mesh.start[1:][loop] - 1)
        self._a = points[mesh.corner[mesh.start[:-1]][loop[inner]]]
        self._b, self._c = points[mesh.corner[inner]], points[mesh.following[inner]]
        count = np.bincount(mesh.face[loop[inner]], minlength=mesh.n_faces)
        self._start = np.concatenate([[0], np.cumsum(count)])

    def middles(self, faces: np.ndarray) -> np.ndarray:
        """A point inside a triangle of a few faces of a shell."""
        t = self._start[faces[np.linspace(0, len(faces) - 1, min(len(faces), 5)).astype(int)]]
        return 0.41 * self._a[t] + 0.32 * self._b[t] + 0.27 * self._c[t]

    def shell(self, faces: np.ndarray) -> _Inside:
        n = self._start[faces + 1] - self._start[faces]
        t = np.repeat(self._start[faces] - np.concatenate([[0], np.cumsum(n)[:-1]]), n) + np.arange(int(n.sum()))
        return _Inside(self._a[t], self._b[t], self._c[t])


class _Inside:
    """Whether points are inside one closed shell of triangles, by the crossings of a ray upwards from each. The
    triangles are in bands along y, so that a ray is held against a few of them only."""

    def __init__(self, a, b, c):
        self._t = a, b, c
        y = np.stack([a[:, 1], b[:, 1], c[:, 1]])
        lo, hi = y.min(axis=0), y.max(axis=0)
        self._lo = lo.min()
        self._n = int(min(1024, len(a) ** 0.5)) + 1
        self._width = max((hi.max() - self._lo) / self._n, 1e-300)
        first, last = self._band(lo), self._band(hi)
        n = last - first + 1
        band = np.repeat(first - np.concatenate([[0], np.cumsum(n)[:-1]]), n) + np.arange(int(n.sum()))
        order = np.argsort(band, kind="stable")
        self._of_band = np.repeat(np.arange(len(a)), n)[order]
        self._start = np.searchsorted(band[order], np.arange(self._n + 1))

    def _band(self, y):
        return np.clip(((y - self._lo) / self._width).astype(np.int64), 0, self._n - 1)

    def hold(self, probes: list[np.ndarray]) -> np.ndarray:
        """Of each group of points, whether the most of them are inside."""
        out = np.zeros(len(probes), dtype=bool)
        for i, some in enumerate(probes):
            out[i] = 2 * sum(self._holds(p) for p in some) > len(some)
        return out

    def _holds(self, p) -> bool:
        band = int(self._band(p[1]))
        t = self._of_band[self._start[band] : self._start[band + 1]]
        a, b, c = (v[t] for v in self._t)
        # Half-open, and each edge computed from its lower end: a ray through an edge counts one of its two faces
        sides = np.zeros(len(t), dtype=np.int64)
        for u, v in ((a, b), (b, c), (c, a)):
            up = v[:, 1] > u[:, 1]
            low, high = np.where(up[:, None], u, v), np.where(up[:, None], v, u)
            spans = (low[:, 1] <= p[1]) & (p[1] < high[:, 1])
            turn = (high[:, 0] - low[:, 0]) * (p[1] - low[:, 1]) - (high[:, 1] - low[:, 1]) * (p[0] - low[:, 0])
            sides += spans & (turn > 0.0)
        hit = sides % 2 == 1
        if not hit.any():
            return False
        a, b, c = a[hit], b[hit], c[hit]
        n = np.cross(b - a, c - a)
        level = np.einsum("ij,ij->i", a - p, n)
        # Above p along z; a face through p is not above it
        return int((level * n[:, 2] > 0.0).sum()) % 2 == 1


def oriented_face_loops(points: np.ndarray, loops: list[list[int]]) -> tuple[np.ndarray, list[list[int]]]:
    """Newell's unit normal of ``loops[0]`` and ``loops`` with each hole (``loops[1:]``) wound opposite to it.

    ``loops`` uses 0-based indices into ``points``."""

    def _newell(loop: list[int]) -> np.ndarray:
        ring = points[loop]
        return np.cross(ring - ring[0], np.roll(ring, -1, axis=0) - ring[0]).sum(axis=0)

    n = _newell(loops[0])
    length = float(np.linalg.norm(n))
    unit_n = n / length if length > 1e-300 else np.array([0.0, 0.0, 1.0])
    out = [list(loops[0])]
    for hole in loops[1:]:
        hn = _newell(hole)
        out.append(list(reversed(hole)) if float(np.dot(hn, unit_n)) > 0.0 else list(hole))
    return unit_n, out


def polygon_face_loops(loops: list, tolerance: float) -> tuple[np.ndarray, list[list[list[float]]]]:
    """The unit normal and the loops of one polygon face with holes, given as loops of xyz points in any order.

    The outline comes first: the loop with the largest area, as the bounds of a face have no order. Each hole is wound
    opposite to it. ``tolerance`` is the distance below which two points are one: a point that repeats the one before
    it is left out, and so is a hole narrower than that, which takes nothing from the face. Raises ValueError when the
    outline itself has no area."""
    kept = []
    for loop in loops:
        ring = np.asarray(loop, dtype=float).reshape(-1, 3)
        points: list[np.ndarray] = []
        for p in ring:
            if not points or np.linalg.norm(p - points[-1]) > tolerance:
                points.append(p)
        while len(points) > 1 and np.linalg.norm(points[0] - points[-1]) <= tolerance:
            points.pop()
        if len(points) < 3:
            continue
        ring = np.array(points)
        following = np.roll(ring, -1, axis=0)
        normal = np.cross(ring - ring[0], following - ring[0]).sum(axis=0)  # twice the area long
        around = np.linalg.norm(following - ring, axis=1).sum()
        if 2.0 * np.linalg.norm(normal) > tolerance * around:
            kept.append((normal, ring))
    if not kept:
        raise ValueError("a polygon face whose outline has no area")
    outline = max(range(len(kept)), key=lambda i: float(np.linalg.norm(kept[i][0])))
    normal, ring = kept.pop(outline)
    unit = normal / np.linalg.norm(normal)
    return unit, [ring.tolist(), *((r[::-1] if float(n @ unit) > 0.0 else r).tolist() for n, r in kept)]


__all__ = [
    "ClosedBodies",
    "ClosedBody",
    "closed_bodies",
    "oriented_face_loops",
    "polygon_face_loops",
    "says_closed",
]
