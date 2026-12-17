"""Mesh quality: the scaled Jacobian at the corners (straight-sided serendipity elements share it
with their linear corner element), the edge aspect ratio, the mesh skin and its conformity, and the
strict node check on the faces two meshed cells share. Numpy throughout; :func:`element_quality`
uses adacpp's native metrics instead when ``ada.cad``'s adacpp backend has them."""

from __future__ import annotations

from collections import defaultdict

import numpy as np

# corner-node edges per linear topology (gmsh node order)
_EDGES = {
    "hex": [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)],
    "wedge": [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)],
    "tet": [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)],
    "pyramid": [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)],
}


# for each corner: the three corners its edges run to, ordered so a valid element gives det > 0
_CORNERS = {
    "hex": [(1, 3, 4), (2, 0, 5), (3, 1, 6), (0, 2, 7), (7, 5, 0), (4, 6, 1), (5, 7, 2), (6, 4, 3)],
    "wedge": [(1, 2, 3), (2, 0, 4), (0, 1, 5), (5, 4, 0), (3, 5, 1), (4, 3, 2)],
    "tet": [(1, 2, 3)],
}


def scaled_jacobian(topo: str, P: np.ndarray) -> np.ndarray:
    """Minimum over the corners of det[e1 e2 e3] / (|e1||e2||e3|) with the corner's three edges
    (the Verdict "scaled Jacobian"; 1 for a perfect element, <= 0 inverted). Pyramids: the four
    base corners with the apex as third edge."""
    if topo == "pyramid":
        table = [(1, 3, 4), (2, 0, 4), (3, 1, 4), (0, 2, 4)]
    else:
        table = _CORNERS[topo]
    out = np.full(len(P), np.inf)
    for i, (a, b, c) in enumerate(table):
        e1, e2, e3 = P[:, a] - P[:, i], P[:, b] - P[:, i], P[:, c] - P[:, i]
        det = np.einsum("ij,ij->i", e1, np.cross(e2, e3))
        nrm = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(e3, axis=1)
        out = np.minimum(out, det / np.maximum(nrm, 1e-300))
    return out


def _native_kernel():
    """The adacpp backend behind the pipeline's facade (``geom.facade.Kernel``), built once; None
    when adacpp is not installed. Native work reaches adacpp through ``ada.cad``, never by import."""
    global _NATIVE
    if _NATIVE is _UNSET:
        from ..geom.facade import Kernel

        try:
            _NATIVE = Kernel("adacpp")
        except ImportError:
            _NATIVE = None
    return _NATIVE


_UNSET = object()
_NATIVE: object = _UNSET


def element_quality(nodes: np.ndarray, conn: np.ndarray, etype: str) -> dict[str, np.ndarray]:
    """Per-element ``{sj, ar, inverted}`` of one block (``nodes`` (n, 3), ``conn`` 0-based node
    indices in gmsh order, ``etype`` a mesh-vol type such as ``hex8``): the min corner scaled
    Jacobian, the longest over the shortest corner edge, and ``sj <= 0``.

    adacpp's native ``mesh_quality`` (through ``ada.cad``'s adacpp backend) when it has the element
    type -- the same code as the browser's ``adacpp_meshq`` module -- else the same metrics in numpy
    (pyramids, an adacpp build without it, or no adacpp)."""
    nodes = np.ascontiguousarray(nodes, dtype=np.float64).reshape(-1, 3)
    conn = np.ascontiguousarray(conn, dtype=np.int32)
    if not len(conn):
        return {"sj": np.zeros(0), "ar": np.zeros(0), "inverted": np.zeros(0, dtype=np.uint8)}
    kernel = None if etype.startswith("pyramid") else _native_kernel()
    q = kernel.mesh_quality(nodes, conn, etype) if kernel is not None else None
    if q is not None:
        return {
            "sj": np.asarray(q["sj"], dtype=np.float64),
            "ar": np.asarray(q["ar"], dtype=np.float64),
            "inverted": np.asarray(q["inverted"], dtype=np.uint8),
        }
    topo = next((t for t in _EDGES if etype.startswith(t)), None)
    if topo is None:
        raise ValueError(f"no quality metrics for {etype!r} elements")
    sj = scaled_jacobian(topo, nodes[conn])
    e = np.asarray(_EDGES[topo])
    P = nodes[conn[:, : e.max() + 1]]
    L = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
    ar = L.max(1) / np.maximum(L.min(1), 1e-30)
    return {"sj": sj, "ar": ar, "inverted": (sj <= 0).astype(np.uint8)}


def _stats(a: np.ndarray) -> dict:
    if not len(a):
        return {}
    return {
        "min": float(a.min()),
        "p1": float(np.percentile(a, 1)),
        "p5": float(np.percentile(a, 5)),
        "median": float(np.median(a)),
        "max": float(a.max()),
    }


def _pos(node_ids, nodes) -> np.ndarray:
    pos = np.zeros((int(node_ids.max()) + 1 if len(node_ids) else 1, 3))
    pos[node_ids.astype(int)] = nodes
    return pos


def quality_report(blocks: dict, node_ids: np.ndarray, nodes: np.ndarray) -> dict:
    pos = _pos(node_ids, nodes)
    out = {"elements": {k: int(len(v[0])) for k, v in blocks.items()}}
    total = sum(out["elements"].values()) or 1
    out["hex_fraction"] = sum(n for k, n in out["elements"].items() if k.startswith("hex")) / total
    per = {}
    for name, (ids, conn, _) in blocks.items():
        topo = next((t for t in _EDGES if name.startswith(t)), None)
        q = {}
        sj = scaled_jacobian(topo, pos[conn.astype(int)]) if topo else np.ones(len(ids))
        q["scaled_jacobian"] = _stats(sj)
        q["scaled_jacobian_below_0.2"] = int((sj < 0.2).sum())
        q["inverted"] = int((sj <= 0).sum())
        if topo:
            e = np.asarray(_EDGES[topo])
            P = pos[conn[:, : e.max() + 1].astype(int)]
            L = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
            ar = L.max(1) / np.maximum(L.min(1), 1e-30)
            q["aspect_ratio"] = _stats(ar)
            q["aspect_ratio_above_10"] = int((ar > 10).sum())
        per[name] = q
    out["by_type"] = per
    return out


_FACES = {
    "hex": [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
    "wedge": [(0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)],
    "tet": [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)],
    "pyramid": [(0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)],
}


def skin_groups(blocks: dict, pos: np.ndarray | None = None) -> dict:
    """The mesh's skin by face size: {corners: (faces (m, corners), owner cell ids (m,), owner element
    centres (m, 3) or None)}; a face is skin when exactly one element uses it. ``pos``: node
    positions by node id (for the centres)."""
    acc: dict = defaultdict(lambda: ([], [], []))
    for name, (_, conn, cid) in blocks.items():
        topo = next((t for t in _FACES if name.startswith(t)), None)
        if not topo or not len(conn):
            continue
        conn = np.asarray(conn, np.int64)
        ctr = pos[conn].mean(1) if pos is not None else None
        for fc in _FACES[topo]:
            F, C, X = acc[len(fc)]
            F.append(conn[:, list(fc)])
            C.append(np.asarray(cid))
            X.append(ctr)
    out = {}
    for k, (F, C, X) in acc.items():
        F, C = np.concatenate(F), np.concatenate(C)
        sF = np.ascontiguousarray(np.sort(F, axis=1), dtype=np.int64)
        view = sF.view(np.dtype((np.void, sF.shape[1] * sF.dtype.itemsize))).ravel()
        _, inv, cnt = np.unique(view, return_inverse=True, return_counts=True)
        one = cnt[np.asarray(inv).ravel()] == 1
        out[k] = (F[one], C[one], np.concatenate(X)[one] if pos is not None else None)
    return out


def boundary_faces(blocks: dict) -> list[tuple[int, ...]]:
    """Element faces (corner nodes) used by exactly one element: the mesh's skin. On a conformal
    mesh this is the outer surface only; a face inside the solid here means a crack."""
    return [tuple(int(x) for x in f) for F, _, _ in skin_groups(blocks).values() for f in F]


def skin_area(faces, pos: np.ndarray) -> float:
    by: dict = defaultdict(list)
    for f in faces:
        by[len(f)].append(f)
    return sum(_fan_area(np.asarray(fs, np.int64), pos) for fs in by.values())


def _fan_area(F: np.ndarray, pos: np.ndarray) -> float:
    """Total area of faces F (m, corners): each a triangle fan from its first corner."""
    if not len(F):
        return 0.0
    P = pos[F]
    a = 0.0
    for i in range(1, F.shape[1] - 1):
        a += 0.5 * float(np.linalg.norm(np.cross(P[:, i] - P[:, 0], P[:, i + 1] - P[:, 0]), axis=1).sum())
    return a


def conformity(blocks: dict, node_ids: np.ndarray, nodes: np.ndarray, geo: float) -> dict:
    """Mesh skin area against the geometric outer surface area ``geo`` (faces bounding one
    volume): a mesh with cracks or holes has more skin than its geometry."""
    pos = _pos(node_ids, nodes)
    skin = sum(_fan_area(F, pos) for F, _, _ in skin_groups(blocks).values())
    return {"skin_area": skin, "outer_surface_area": geo, "crack_area": skin - geo}
