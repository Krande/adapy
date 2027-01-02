"""The inertia of elements whose acceleration is not the same all over them, for :mod:`.statics`.

An element's mass is spread evenly over it, and its acceleration is linear between its corners (as the element's own
shape functions interpolate: bilinear on a quad, trilinear in a hexahedron). Its force is then the integral of the
acceleration over the mass, and its moment that of the arm times the acceleration. Both are linear in the corners'
accelerations ``a``::

    force = mass * sum(share[c] * a[c])        moment = mass * sum(arm[c] x a[c])

with ``share`` and ``arm`` from the element's shape alone (:func:`mass_shares`). The moment is not that of the force
at the element's centre: more of the mass's force acts where the acceleration is larger.

The integrals are exact for a line, a triangle, a flat quad and the solids. A quad that is not flat has an area element
that is no polynomial: up to a lean of :data:`MAX_LEAN` its sums are off by no more than stated there, and beyond it
:func:`inexact_elements` counts it. A folded quad, like a solid turned inside out in part, has no shape to integrate
over and is counted however little it leans. A second-order element is taken by its corners, as its mass is; one whose
mid-side nodes have accelerations that are not the mean of their corners' is counted too.

``elementInertia`` in ``src/frontend/src/services/feaStatics.ts`` does the same sum; both are tested with one fixture.
"""

from __future__ import annotations

from collections.abc import Iterator

import numpy as np

#: Corners of each shape as those of a quad or a hexahedron, some of them more than once: the shape functions of the
#: collapsed quad and hexahedron are those of the triangle, tetrahedron, pyramid and wedge.
AS_QUAD = {"triangle": (0, 1, 2, 2), "quad": (0, 1, 2, 3)}
AS_HEXAHEDRON = {
    "tetra": (0, 1, 2, 2, 3, 3, 3, 3),
    "pyramid": (0, 1, 2, 3, 4, 4, 4, 4),
    "wedge": (0, 1, 2, 2, 3, 4, 5, 5),
    "hexahedron": tuple(range(8)),
}
_SIGN = np.array([(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1), (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)])

#: How far (as a sine) a quad's normal at a corner may lean from its middle's before the quad is counted as warped. At
#: this lean two points a side are off by at most 1e-4 of mass times the largest corner acceleration in force, and by
#: 3e-4 of that times the longer diagonal in moment; at 0.03 by 1e-5 and 2e-5. Measured against 24 points a side, on
#: irregular quads with sides of 1:1 to 1:10 and any accelerations at the corners. Three points would leave less, but
#: take twice the time for every quad, and gain nothing on a flat one.
MAX_LEAN = 0.1
#: A mid-side node's acceleration may be this share of the largest one off the mean of its corners'.
LINEAR = 1.0e-4
#: Elements worked on at a time, so that the points inside them never fill the memory.
_CHUNK = 20_000


def _shape(at: np.ndarray, corners: int) -> tuple[np.ndarray, np.ndarray]:
    """``(shape functions (g, corners), their derivatives (g, corners, d))`` of a quad or hexahedron, at ``at`` (g, d)."""
    sign = _SIGN[:corners, : at.shape[1]]
    factor = (1 + at[:, None, :] * sign[None]) / 2
    slope = np.stack(
        [np.prod(np.where(np.arange(at.shape[1]) == d, sign[None] / 2, factor), axis=2) for d in range(at.shape[1])],
        axis=2,
    )
    return factor.prod(axis=2), slope


def _gauss(n: int, d: int) -> tuple[np.ndarray, np.ndarray]:
    at, weight = np.polynomial.legendre.leggauss(n)
    grid = np.stack(np.meshgrid(*[at] * d, indexing="ij"), axis=-1).reshape(-1, d)
    return grid, np.prod(np.stack(np.meshgrid(*[weight] * d, indexing="ij"), axis=-1), axis=-1).ravel()


#: Two points a side are exact for a flat quad (degree 3 in each direction), three for a hexahedron (degree 4).
_QUAD_AT, _QUAD_W = _gauss(2, 2)
_HEX_AT, _HEX_W = _gauss(3, 3)
_CORNERS_2D, _CORNERS_3D = _SIGN[:4, :2].astype(float), _SIGN.astype(float)


def _density(xyz: np.ndarray, slope: np.ndarray) -> np.ndarray:
    """Per element and point the area vector ``(n, g, 3)`` of quads ``xyz`` (n, 4, 3), or the volume ``(n, g)`` of
    hexahedra (n, 8, 3), per unit of the shape's own coordinates."""
    along = np.einsum("gcd,ncx->ngdx", slope, xyz)
    normal = np.cross(along[:, :, 0], along[:, :, 1])
    return normal if xyz.shape[1] == 4 else np.einsum("ngx,ngx->ng", normal, along[:, :, 2])


def mass_shares(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(share (n, c), arm (n, c, 3))`` of the elements with the corners ``xyz`` ``(n, c, 3)``, for a mass of 1 and
    moments about the origin of ``xyz`` (see the module). ``c`` is 2 for lines, 4 for faces and 8 for solids; other
    shapes by :data:`AS_QUAD` and :data:`AS_HEXAHEDRON`. An element of no size has its mass at the mean of its
    corners."""
    n, corners = xyz.shape[:2]
    if corners == 2:
        return np.full((n, 2), 0.5), (2 * xyz + xyz[:, ::-1]) / 6
    at, weight = (_QUAD_AT, _QUAD_W) if corners == 4 else (_HEX_AT, _HEX_W)
    shape, slope = _shape(at, corners)
    size = _density(xyz, slope)
    if corners == 4:
        size = np.linalg.norm(size, axis=2)
    size = size * weight
    total = size.sum(axis=1, keepdims=True)
    size = np.where(total != 0, size, 1.0) / np.where(total != 0, total, len(at))
    return size @ shape, np.einsum("ng,gc,ngx->ncx", size, shape, np.einsum("gc,ncx->ngx", shape, xyz), optimize=True)


def resultants(mass: np.ndarray, shares, accelerations: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(forces (n, 3), moments (n, 3))`` of elements of mass ``mass`` ``(n,)`` with the :func:`mass_shares`
    ``shares`` and the accelerations ``(n, c, 3)`` at their corners."""
    share, arm = shares
    return (
        mass[:, None] * np.einsum("nc,ncx->nx", share, accelerations),
        mass[:, None] * np.cross(arm, accelerations).sum(axis=1),
    )


def _is_exact(xyz: np.ndarray) -> np.ndarray:
    """``(n,)``: whether :func:`mass_shares` is exact for the elements with the corners ``xyz``, or for a warped quad
    as close as :data:`MAX_LEAN` says."""
    corners = xyz.shape[1]
    if corners == 2:
        return np.ones(len(xyz), dtype=bool)
    at_corners = _density(xyz, _shape(_CORNERS_2D if corners == 4 else _CORNERS_3D, corners)[1])
    if corners == 8:
        # Zero is a corner that several of the hexahedron's share, up to rounding.
        noise = 1e-9 * np.abs(at_corners).max(axis=1, keepdims=True)
        return ~((at_corners > noise).any(axis=1) & (at_corners < -noise).any(axis=1))
    size = np.linalg.norm(at_corners, axis=2)
    middle = at_corners.sum(axis=1)
    middle = middle / np.maximum(np.linalg.norm(middle, axis=1, keepdims=True), 1e-300)
    along = np.einsum("ngx,nx->ng", at_corners, middle)
    lean = np.linalg.norm(at_corners - along[:, :, None] * middle[:, None], axis=2)
    noise = 1e-9 * size.max(axis=1, keepdims=True)
    return ((size <= noise) | ((along > 0) & (lean <= MAX_LEAN * size))).all(axis=1)


class Acceleration:
    """The acceleration of one case anywhere on the model: the sum of a uniform one, a rigid body's (that of a point,
    and an angular part around it) and one given at the nodes."""

    def __init__(self, case, n_points: int) -> None:
        self.uniform = np.zeros(3) if case.acceleration is None else np.asarray(case.acceleration, dtype=float)
        rigid = case.rigid_acceleration
        self.rigid = None if rigid is None else tuple(np.asarray(part, dtype=float) for part in rigid)
        self.nodal = None
        if case.nodal_acceleration_values is not None:
            values = np.asarray(case.nodal_acceleration_values, dtype=np.float32)  # as in the file: no copy
            if case.nodal_acceleration_nodes is None:
                self.nodal = values
            else:
                self.nodal = np.zeros((n_points, 3), dtype=np.float32)
                self.nodal[case.nodal_acceleration_nodes] = values

    def __call__(self, xyz: np.ndarray, nodes: np.ndarray) -> np.ndarray:
        """At the places ``xyz`` ``(.., 3)`` of the point rows ``nodes`` ``(..)``: an end of a beam with an offset has
        its node's own value, and the rigid body's at the end itself."""
        out = np.broadcast_to(self.uniform, xyz.shape)
        if self.rigid is not None:
            point, linear, angular = self.rigid
            out = out + linear + np.cross(angular, xyz - point)
        return out if self.nodal is None else out + self.nodal[nodes]


def _blocks(geom, line_ends: np.ndarray) -> Iterator[tuple[slice, str, np.ndarray, np.ndarray, np.ndarray]]:
    """``(rows, cell type, all nodes, corner nodes, corners)`` of the elements of a ``MeshGeometry``, some at a time,
    lines by their ``line_ends``. Cells that are no line, face or solid are passed over."""
    points = np.asarray(geom.points, dtype=float)
    row = line = 0
    for block in geom.cell_blocks:
        refs, cell_type = np.asarray(block.data, dtype=np.int64), str(block.cell_type)
        base = cell_type.rstrip("0123456789")
        slots = [0, -1] if base == "line" else AS_QUAD.get(base) or AS_HEXAHEDRON.get(base)
        for first in range(0, len(refs) if slots else 0, _CHUNK):
            some = refs[first : first + _CHUNK]
            nodes = some[:, list(slots)]
            if base == "line":
                xyz = line_ends[line + first : line + first + len(some)].reshape(-1, 2, 3)
            else:
                xyz = points[nodes]
            yield slice(row + first, row + first + len(some)), cell_type, some, nodes, xyz
        row += len(refs)
        line += len(refs) if base == "line" else 0


def element_inertia(
    geom, line_ends: np.ndarray, mass: np.ndarray, about: np.ndarray, fields: dict[int, Acceleration]
) -> Iterator[tuple[int, np.ndarray, np.ndarray]]:
    """``(key, forces, moments about "about")`` of the elements, some at a time, under each acceleration of ``fields``.
    An element whose ``mass`` is NaN is left out."""
    for rows, _, _, nodes, xyz in _blocks(geom, line_ends) if fields else ():
        some = np.asarray(mass[rows], dtype=float)
        known = np.isfinite(some) & (some != 0.0)
        if not known.any():
            continue
        nodes, xyz = nodes[known], xyz[known]
        shares = mass_shares(xyz - about)
        for key, field in fields.items():
            yield key, *resultants(some[known], shares, field(xyz, nodes))


def inexact_elements(geom, line_ends: np.ndarray, mass: np.ndarray, fields: dict[int, Acceleration]) -> dict:
    """``{key: (elements warped too far or folded, elements with mid-side accelerations that are not linear)}``: how many
    elements with a mass :func:`element_inertia` does not add up exactly (or closely, :data:`MAX_LEAN`), for each acceleration of ``fields``. An
    element with one acceleration all over it is exact whatever its shape."""
    from ada.fem.shapes.mesh_types import str_to_ada_type
    from ada.fem.shapes.node_order import NATIVE_MIDSIDE_EDGES

    out = {key: [0, 0] for key in fields}
    for rows, cell_type, refs, nodes, xyz in _blocks(geom, line_ends) if fields else ():
        heavy = np.nan_to_num(np.asarray(mass[rows], dtype=float)) != 0.0
        bent = np.flatnonzero(heavy & ~_is_exact(xyz))
        midsides = NATIVE_MIDSIDE_EDGES.get(str_to_ada_type.get(cell_type), {})
        for key, field in fields.items():
            if len(bent):
                out[key][0] += int((np.ptp(field(xyz[bent], nodes[bent]), axis=1) > 0).any(axis=1).sum())
            if midsides and field.nodal is not None:
                a = field.nodal[refs]
                off = [np.abs(a[:, m] - (a[:, i] + a[:, j]) / 2).max(axis=1) for m, (i, j) in midsides.items()]
                out[key][1] += int((heavy & (np.max(off, axis=0) > LINEAR * np.abs(a).max(axis=(1, 2)))).sum())
    return {key: tuple(counts) for key, counts in out.items()}


__all__ = ["Acceleration", "element_inertia", "inexact_elements", "mass_shares", "resultants"]
