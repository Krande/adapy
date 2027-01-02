"""Area and centroid of triangles and quadrilaterals in space, for many faces at a time.

A face is given by its corners alone. It needs no plane to be turned into: the area vector at each integration point
comes from the face's own edges, so faces of any direction go in one call.

A quadrilateral is the bilinear surface through its four corners. When flat, that is the polygon, and its area and
centroid are exact. When warped, the area is the surface's own (not that of a projection), integrated at 2 x 2 points.

A second-order face is taken by its corners, which is exact as long as its edges are straight, wherever on them the
mid-side nodes are. With curved edges it is the area between the chords: too small by about ``angle**2 / 24`` of
itself on a cylinder, ``angle`` (radians) being what one element spans: 0.3 % at 15 degrees, 1.1 % at 30, 2.6 % at 45.
"""

from __future__ import annotations

import math

import numpy as np

_G = 1.0 / math.sqrt(3.0)
#: Bilinear shape functions at the 2 x 2 Gauss points and their derivatives: exact for a load that is bilinear on a
#: bilinear face, its moment included.
_XI = np.array([(-_G, -_G), (_G, -_G), (_G, _G), (-_G, _G)])
_SIGN = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)], dtype=float)
_Q_N = 0.25 * (1 + _XI[:, None, 0] * _SIGN[None, :, 0]) * (1 + _XI[:, None, 1] * _SIGN[None, :, 1])
_Q_DX = 0.25 * _SIGN[None, :, 0] * (1 + _XI[:, None, 1] * _SIGN[None, :, 1])
_Q_DY = 0.25 * _SIGN[None, :, 1] * (1 + _XI[:, None, 0] * _SIGN[None, :, 0])
#: Three-point triangle rule, exact to the second degree.
_T_N = np.array([(4, 1, 1), (1, 4, 1), (1, 1, 4)], dtype=float) / 6.0


def face_points(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(shape functions (g, corners), points (n, g, 3), area vectors (n, g, 3))`` of faces ``xyz`` (n, 3|4, 3)."""
    if xyz.shape[1] == 3:
        area = np.cross(xyz[:, 1] - xyz[:, 0], xyz[:, 2] - xyz[:, 0]) / 6.0
        return _T_N, _T_N @ xyz, np.repeat(area[:, None], 3, axis=1)
    normal = np.cross(_Q_DX @ xyz, _Q_DY @ xyz)
    return _Q_N, _Q_N @ xyz, normal


def face_area(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(areas (n,), centroids (n, 3))`` of faces with the corners ``xyz`` (n, 3|4, 3), in order around each face.

    A face without an area has the mean of its corners as its centroid."""
    _, at, normal = face_points(xyz)
    size = np.linalg.norm(normal, axis=2)
    # At a re-entrant corner the surface folds back over itself: that part counts against the rest, as in the polygon.
    size = np.where(np.einsum("ngd,nd->ng", normal, normal.sum(axis=1)) < 0.0, -size, size)
    area = size.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        centre = np.einsum("ng,ngd->nd", size, at) / area[:, None]
    return area, np.where(area[:, None] > 0, centre, xyz.mean(axis=1))
