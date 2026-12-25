from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from ada.config import logger

if TYPE_CHECKING:
    from ada.api.nodes import Node
    from ada.fem import FEM, Elem


class NonConformalMeshError(Exception):
    """Raised when a mesh contains hanging (T-junction) nodes and the meshing config
    is set to escalate (Config().meshing_raise_on_hanging_nodes)."""


class HangingNode(NamedTuple):
    node: Node
    elem: Elem
    edge: tuple[Node, Node]


def find_hanging_nodes(fem: FEM, tol: float = 1e-4) -> list[HangingNode]:
    """Detect hanging (non-conformal) nodes in the shell mesh.

    A hanging node lies on the *interior* of a shell element edge without being one of
    that element's nodes — the topological signature of a T-junction where two adjacent
    plates failed to imprint their shared edge, leaving the mesh disconnected. A
    conformal mesh has none: every shared-edge node belongs to the elements on both
    sides. Pure numpy (no scipy dependency in the meshing hot path).

    Returns a list of ``(node, elem, (edge_n0, edge_n1))`` incidences.
    """
    shells = list(fem.elements.shell)
    if len(shells) < 2:
        return []

    # Distinct mesh nodes referenced by shell elements, and the corner edges of each element.
    row_of: dict[int, int] = {}
    nodes: list[Node] = []
    edge_rows: list[int] = []  # flat [a0, b0, a1, b1, ...] rows into ``nodes``
    edge_elem: list[int] = []
    for i, el in enumerate(shells):
        for n in el.nodes:
            if n.id not in row_of:
                row_of[n.id] = len(nodes)
                nodes.append(n)
        try:
            edge_nodes = el.shape.edges  # flat [n0, n1, n1, n2, ...] corner edges
        except ValueError:
            continue  # element type without a defined edge sequence — skip
        rows = [row_of[n.id] for n in edge_nodes]
        edge_rows.extend(rows)
        edge_elem.extend([i] * (len(rows) // 2))
    if not edge_elem:
        return []
    coords = np.array([n.p for n in nodes], dtype=float)
    ends = np.array(edge_rows, dtype=np.int64).reshape(-1, 2)

    # Each edge is shared by two or more elements: test it once.
    n_nodes = len(nodes)
    lo_hi = np.sort(ends, axis=1)
    _, first, inverse = np.unique(lo_hi[:, 0] * n_nodes + lo_hi[:, 1], return_index=True, return_inverse=True)
    uniq_edge, uniq_node = _nodes_inside_edges(coords, lo_hi[first], tol)
    if len(uniq_edge) == 0:
        return []

    # Back to the elements, in element order; a node of the element itself (a mid-side node) is not hanging, and
    # an incidence is reported once, for the first element that has it.
    inside: dict[int, list[int]] = {}
    for e, q in zip(uniq_edge.tolist(), uniq_node.tolist()):
        inside.setdefault(e, []).append(q)
    hit = np.zeros(len(first), dtype=bool)
    hit[uniq_edge] = True

    hanging: list[HangingNode] = []
    seen: set[tuple[int, int]] = set()
    for k in np.flatnonzero(hit[inverse]).tolist():
        u = int(inverse[k])
        el = shells[edge_elem[k]]
        own = {n.id for n in el.nodes}
        for q in inside[u]:
            if nodes[q].id in own or (q, u) in seen:
                continue
            seen.add((q, u))
            hanging.append(HangingNode(nodes[q], el, (nodes[ends[k, 0]], nodes[ends[k, 1]])))

    return hanging


def _nodes_inside_edges(coords: np.ndarray, edges: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    """``(edge, node)`` index pairs, sorted, for every node within ``tol`` of the line of an edge and further than
    ``tol`` from both its ends (along the edge).

    The nodes are binned in cells of the size of a typical edge, so a cell holds a handful of nodes whatever the
    size and the shape of the model; cells are looked up by a binary search in the sorted cell numbers.
    """
    pa, pb = coords[edges[:, 0]], coords[edges[:, 1]]
    d = pb - pa
    l2 = np.einsum("ij,ij->i", d, d)
    keep = np.flatnonzero(l2 > 0.0)
    none = np.empty(0, dtype=np.int64)
    if len(keep) == 0:
        return none, none
    cell = max(float(np.median(np.sqrt(l2[keep]))), 4 * tol)

    origin = coords.min(axis=0) - 2 * cell
    # At most 2**20 cells a side, so three cell numbers fit in one int64.
    cell = max(cell, float((coords.max(axis=0) - origin).max()) / (2**20 - 4))
    cells = np.floor((coords - origin) / cell).astype(np.int64)
    code = (cells[:, 0] << 40) | (cells[:, 1] << 20) | cells[:, 2]
    order = np.argsort(code, kind="stable")
    code = code[order]

    lo = np.floor((np.minimum(pa, pb)[keep] - origin - tol) / cell).astype(np.int64)
    hi = np.floor((np.maximum(pa, pb)[keep] - origin + tol) / cell).astype(np.int64)
    span = hi - lo + 1

    out_e: list[np.ndarray] = []
    out_n: list[np.ndarray] = []
    batch = 200_000  # edge-cell rows at a time, to bound the memory of a mesh with a few very long edges
    n_cells = span[:, 1] * span[:, 0]  # runs of cells along z: the cell numbers of a run are consecutive
    stop = np.cumsum(n_cells)
    start = 0
    while start < len(keep):
        end = max(int(np.searchsorted(stop, (stop[start - 1] if start else 0) + batch, side="right")), start + 1)
        sel = np.arange(start, end)
        start = end
        e = np.repeat(sel, n_cells[sel])
        local = np.arange(len(e)) - np.repeat(np.cumsum(n_cells[sel]) - n_cells[sel], n_cells[sel])
        cx = lo[e, 0] + local // span[e, 1]
        cy = lo[e, 1] + local % span[e, 1]
        run = (cx << 40) | (cy << 20)
        i0 = np.searchsorted(code, run | lo[e, 2], side="left")
        i1 = np.searchsorted(code, run | hi[e, 2], side="right")
        count = i1 - i0
        e = np.repeat(e, count)
        q = order[np.arange(len(e)) - np.repeat(np.cumsum(count) - count, count) + np.repeat(i0, count)]

        edge = keep[e]
        rel = coords[q] - pa[edge]
        t = np.einsum("ij,ij->i", rel, d[edge]) / l2[edge]
        t_eps = tol / np.sqrt(l2[edge])  # exclude the endpoint neighbourhoods
        inside = (t > t_eps) & (t < 1.0 - t_eps)
        off = np.linalg.norm(rel - t[:, None] * d[edge], axis=1)
        inside &= off <= tol
        out_e.append(edge[inside])
        out_n.append(q[inside])
    e, q = np.concatenate(out_e), np.concatenate(out_n)
    order = np.lexsort((q, e))
    return e[order], q[order]


def check_conformal_mesh(fem: FEM, raise_on_fail: bool = False, tol: float = 1e-4) -> list[HangingNode]:
    """Run :func:`find_hanging_nodes` and report. Warns by default; raises
    :class:`NonConformalMeshError` when ``raise_on_fail`` is set."""
    hanging = find_hanging_nodes(fem, tol=tol)
    if not hanging:
        return hanging

    sample = ", ".join(str(tuple(round(float(x), 4) for x in h.node.p)) for h in hanging[:10])
    msg = (
        f"Non-conformal mesh: {len(hanging)} hanging node(s) on shared shell edges "
        f"(T-junctions — adjacent plates not imprinted). First coords: {sample}"
    )
    if raise_on_fail:
        raise NonConformalMeshError(msg)
    logger.warning(msg)
    return hanging
