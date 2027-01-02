"""Triangle meshes as the CAD adapters hand them out, whichever kernel made them. Loads no kernel."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ada.deprecation import lazy_reexport

#: Meshing internals of the OCC adapter that used to live in ``ada.visit.tessellate``, which still hands
#: them out through here. Resolved on first use, so nothing of the adapter is loaded before.
OCC_MESHING_NAMES = (
    "_drop_runaway_triangles",
    "_edge_hull_box",
    "_has_meshable_extent",
    "_tessellate_brepmesh",
    "tessellate_advanced_face",
)
__getattr__, __dir__ = lazy_reexport(__name__, "ada.occ.meshing", OCC_MESHING_NAMES, warn=False)


@dataclass
class TriangleMesh:
    """An ``ada.cad.Mesh`` with normals. ``edges``, when asked for, has an (n, 3) array per edge.

    ``repaired`` says what had to be added to the shape before it could be meshed, or is None."""

    positions: np.ndarray
    faces: np.ndarray
    edges: list[np.ndarray] | None = None
    normals: np.ndarray = None
    repaired: str | None = None

    @property
    def indices(self) -> np.ndarray:
        """``faces`` under the name ``ada.cad.Mesh`` has for it."""
        return self.faces


def vertex_normals(positions: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Per-vertex normals (flat float32, len == len(positions)) from triangle
    faces by area-weighted accumulation + normalization. Used for backend
    tessellators that return positions + indices but no normals."""
    verts = positions.reshape(-1, 3)
    tris = faces.reshape(-1, 3).astype(np.int64)
    normals = np.zeros_like(verts)
    fn = np.cross(verts[tris[:, 1]] - verts[tris[:, 0]], verts[tris[:, 2]] - verts[tris[:, 0]])
    for k in range(3):
        np.add.at(normals, tris[:, k], fn)
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    return (normals / lengths).reshape(-1).astype("float32")


def check_density_options(
    linear_deflection: float, angular_deflection: float | None, relative: bool, quality: float
) -> None:
    """Raise ValueError for options of ``CadBackend.tessellate`` that say nothing together."""
    if linear_deflection > 0.0:
        if quality != 1.0:
            raise ValueError("tessellate: quality scales the default density, so it can't go with a linear_deflection")
    elif angular_deflection is not None or relative:
        raise ValueError("tessellate: angular_deflection and relative need a linear_deflection above 0")


def empty_triangle_mesh() -> TriangleMesh:
    e = np.empty(0, dtype="float32")
    return TriangleMesh(e, np.empty(0, dtype="uint32"), None, e)
